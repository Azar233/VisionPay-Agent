"""Supervisor that routes a request to one or more scoped domain Agents."""

from __future__ import annotations

import asyncio
import json
import math
import re
from dataclasses import replace
from typing import AsyncGenerator, Callable

from app.agent.agents import CatalogAgent, DatasetAgent, KnowledgeAgent, TrainingAgent
from app.agent.custom_instructions import (
    CUSTOM_INSTRUCTIONS_PROMPT,
    render_custom_instructions,
)
from app.agent.detection_agent import DetectionAgent
from app.agent.price_intent import (
    mixed_price_target, parallel_product, price_choice_args, price_form_target, referenced_product,
)
from app.agent.tools.catalog_tools import build_catalog_tools
from app.agent.tools.interaction_tools import build_interaction_tools
from app.agent.prompts import SUPERVISOR_SUMMARY_PROMPT
from app.agent.routing import AgentRouter, RouteDecision
from app.agent.usage import usage_metadata
from app.config.settings import settings
from app.core.logger import get_logger
from app.memory import LongTermMemoryStore
from app.rag.query_rewriter import retrieval_query_rewriter

logger = get_logger(__name__)

# 单个 Agent 在并行/流水线执行中的最大等待时间（秒）。
PARALLEL_AGENT_TIMEOUT_SECONDS = 120

# 执行阶段产生的交互类事件：流水线中出现时中断下游执行；汇总不受其影响，
# 卡片与其余 Agent 的文字回答会同时呈现。
_INTERACTIVE_EVENT_TYPES = {"input_form", "handoff_required", "confirmation_required"}

# 检测结果中携带二进制图片的字段：仅供前端卡片展示，绝不能作为文本喂给 LLM。
_BINARY_RESULT_KEYS = {"annotated_image", "annotated_frame", "annotated_frames"}
# 喂给 LLM 的单个字符串字段的最大长度，超出部分截断。
_MAX_MATERIAL_FIELD_CHARS = 4000

# 多 Agent 协作时注入管理类 Agent 的运行上下文：表单/确认卡会中断整条
# 并行/流水线，协作模式下一律改用文字说明，由 Supervisor 统一向用户解释。
COLLABORATION_CONTEXT = (
    "本次为多 Agent 协作执行：你只负责分配给你的子任务。"
    "禁止调用 request_user_input_form 生成参数表单；缺少参数时直接在回复中用文字说明缺口，"
    "由 Supervisor 汇总时统一向用户解释。上游 Agent 的结果中已经包含的信息（例如检测结果"
    "及其价格清单）直接使用，不要重复调用工具查询。"
)


def sanitize_result_payload(value):
    """Recursively strip binary image fields and cap long strings before LLM use.

    The raw detection result keeps its ``annotated_image`` data URL for the
    frontend card and the database; only the copy sent to the LLM is sanitized.
    """
    if isinstance(value, dict):
        return {
            key: sanitize_result_payload(item)
            for key, item in value.items()
            if key not in _BINARY_RESULT_KEYS
        }
    if isinstance(value, list):
        return [sanitize_result_payload(item) for item in value]
    if isinstance(value, str):
        if value.startswith("data:image"):
            return "[图片数据已省略]"
        if len(value) > _MAX_MATERIAL_FIELD_CHARS:
            return value[:_MAX_MATERIAL_FIELD_CHARS] + "...[截断]"
    return value


class MultiAgentOrchestrator:
    """Route user requests to domain agents and run them in single, parallel or pipeline mode."""

    summary_strategy = "hybrid"

    def __init__(
        self,
        *,
        user_id: int,
        scene_id: int | None,
        session_uuid: str,
        context_state: dict | None = None,
        custom_instructions: str = "",
        detection_agent_factory: Callable = DetectionAgent,
        catalog_read_version: int | None = None,
    ) -> None:
        self.user_id = user_id
        self.scene_id = scene_id
        self.session_uuid = session_uuid
        self.context_state = context_state or {}
        self.custom_instructions = str(custom_instructions or "")
        self.detection_agent_factory = detection_agent_factory
        self.router = AgentRouter()
        self.catalog_read_version = catalog_read_version
        self.choose_price_version = False
        self.previous_detail_id: int | None = None

    def route(
        self,
        message: str,
        *,
        has_attachments: bool = False,
        preferred_agent: str | None = None,
        active_workflow_agent: str | None = None,
    ) -> RouteDecision:
        return self.router.route(
            message,
            has_attachments=has_attachments,
            preferred_agent=preferred_agent,
            active_workflow_agent=active_workflow_agent,
        )

    async def aroute(
        self,
        message: str,
        *,
        has_attachments: bool = False,
        preferred_agent: str | None = None,
        active_workflow_agent: str | None = None,
    ) -> RouteDecision:
        """Session continuation, scoped reads, LLM planning, then hybrid fallback."""
        if not has_attachments and not self.choose_price_version and price_form_target(message):
            return RouteDecision.single("catalog", "price_form", 1.0, "明确请求填写改价金额")
        decision = self.router.deterministic_safety(
            message,
            has_attachments=has_attachments,
            preferred_agent=preferred_agent,
            active_workflow_agent=active_workflow_agent,
        )
        use_planner = str(settings.AGENT_ROUTING_MODE).strip().lower() != "embedding_only"
        # A field-only catalog continuation can use verified evidence too. Never displace a workflow.
        if (use_planner and not (has_attachments or active_workflow_agent or self.custom_instructions)
                and (not decision or (decision.method == "conversation_context" and decision.agents == ["catalog"]
                                      and not self.choose_price_version))):
            scoped = self._scoped_read(message)
            if scoped:
                return scoped
        if decision:
            logger.info(
                "会话延续路由: agents=%s method=%s reason=%s",
                decision.agents,
                decision.method,
                decision.reason,
            )
            return decision

        if use_planner:
            if not (has_attachments or preferred_agent or active_workflow_agent):
                direct = self.router.fast_read(message)
                if direct:
                    return direct
                projection = self._projection_route(message)
                if projection:
                    return projection
            # Never let a reference batch become a second lookup via a rewritten task.
            # Only handle independent detail + price reads, leaving dependencies to the planner.
            if (self.catalog_read_version and not (has_attachments or active_workflow_agent)
                    and len(set(re.findall(r"\d+", message))) == 2
                    and re.search("并行|独立查询|互不依赖|分头|同时", message)
                    and re.search("详情|版本标识", message)
                    and not re.search("先|再|成功|之后|才能|如果|依赖于|不要并行|不能并行|不是独立|"
                                      "改|调价|删除|预览|确认|表单|冻结|样品|新增|训练|检测|识别|解释|为什么|如何", message)):
                return RouteDecision.parallel(["dataset", "catalog"], "scoped_parallel", 1.0,
                                              "同一明确版本上的独立详情与查价请求")
            llm_decision = await self.router.route_llm(
                message,
                has_attachments=has_attachments,
                preferred_agent=preferred_agent,
                active_workflow_agent=active_workflow_agent,
            )
            if llm_decision:
                if (self.catalog_read_version and llm_decision.is_pipeline
                        and set(llm_decision.agents) == {"dataset", "catalog"}
                        and re.search("并行|独立查询|互不依赖|分头", message)
                        and not re.search("先|再|成功|之后|才能|依赖于|不要并行|不能并行|不是独立", message)):
                    llm_decision = replace(llm_decision, execution_mode="parallel", method="scoped_parallel",
                                           reason="同一明确版本上的独立只读查询")
                logger.info(
                    "LLM 路由: agents=%s mode=%s reason=%s",
                    llm_decision.agents,
                    llm_decision.execution_mode,
                    llm_decision.reason,
                )
                return llm_decision

        fallback = self.router.route(
            message,
            has_attachments=has_attachments,
            preferred_agent=preferred_agent,
            active_workflow_agent=active_workflow_agent,
        )
        logger.info(
            "降级路由: agents=%s mode=%s method=%s reason=%s",
            fallback.agents,
            fallback.execution_mode,
            fallback.method,
            fallback.reason,
        )
        return fallback

    def _runtime_context(self, message: str) -> str:
        try:
            rewritten = retrieval_query_rewriter.rewrite(
                message,
                context_state=self.context_state,
            )
            items = LongTermMemoryStore().recall(
                user_id=self.user_id,
                query=rewritten.rewritten_query,
            )
        except Exception as exc:  # noqa: BLE001 - memory must not block a request
            logger.info("长期记忆未注入: %s", exc)
            return "无"
        if not items:
            return "无"
        return "\n".join(f"- {item['content']}" for item in items)

    def _management_agent(self, agent: str):
        kwargs = {"user_id": self.user_id, "session_uuid": self.session_uuid}
        if agent == "dataset":
            return DatasetAgent(**kwargs)
        if agent == "training":
            return TrainingAgent(**kwargs)
        if agent == "catalog":
            return CatalogAgent(**kwargs, read_version=self.catalog_read_version,
                                choose_version=self.choose_price_version)
        return KnowledgeAgent(**kwargs)

    def _agent_stream(
        self,
        agent_name: str,
        message: str,
        attachment_paths: list[str],
        history: list[dict[str, str]] | None,
        extra_context: str | None = None,
    ) -> AsyncGenerator[dict, None]:
        """Return the async event stream for a single agent.

        User-scoped custom instructions (from main) are forwarded to agents that
        support them, in both single and multi-agent paths.
        """
        if agent_name == "detection":
            agent = self.detection_agent_factory(user_id=self.user_id, scene_id=self.scene_id)
            if self.custom_instructions:
                return agent.stream(
                    message, attachment_paths, history, self.custom_instructions
                )
            return agent.stream(message, attachment_paths, history)
        agent = self._management_agent(agent_name)
        context = self._runtime_context(message)
        if extra_context:
            context = f"{context}\n\n{extra_context}" if context != "无" else extra_context
        if self.custom_instructions:
            return agent.stream(message, history, context, self.custom_instructions)
        return agent.stream(message, history, context)

    def _scoped_read(self, message: str) -> RouteDecision | None:
        if self.choose_price_version:
            target = mixed_price_target(message)
            if not target:
                return None
            self.catalog_read_version, name = target
            method = "read_and_choose"
        elif self.previous_detail_id and (name := referenced_product(message)):
            self.catalog_read_version = self.previous_detail_id
            method = "referenced_price"
        else:
            return None
        return RouteDecision(agents=["catalog"], method=method, confidence=1.0,
                             reason="限定版本只读查价，写入目标独立选择", price_keyword=name)

    def _price_lookup(self, keyword):
        tools = build_catalog_tools(self.user_id, self.session_uuid, read_version=self.catalog_read_version)
        lookup = next(tool for tool in tools if tool.name == "list_product_prices")
        return lookup, {"dataset_version_id": self.catalog_read_version, "keyword": keyword}

    async def _read_events(self, keyword, message):
        """One exact lookup. Never guess an item from partial or duplicate matches."""
        tool, args = self._price_lookup(keyword)
        yield {"type": "tool_call", "agent": "catalog", "tool": tool.name, "input": args}
        result = await tool.ainvoke(args)
        yield {"type": "tool_result", "agent": "catalog", "tool": tool.name, "content": result}
        data = json.loads(result)
        reply = self._price_reply(data, args)
        if reply and re.search("class_name|类别英文名", message):
            label = data["items"][0].get("class_name")
            if isinstance(label, str) and re.fullmatch(r"[\w.\-]{1,100}", label):
                reply = f"{keyword}，{label}，{reply.split('：', 1)[1]}"
            else:
                reply = None
        if not reply:
            reply = "未能核实该版本中唯一匹配的商品及其价格，请核对商品全名和版本。"
        yield {"type": "text_chunk", "agent": "catalog", "content": reply}

    def _direct_price(self, decision: RouteDecision):
        """Use the same version-bound tool as the specialist, never the default dataset."""
        if (decision.method != "fast_read" or decision.agents != ["catalog"]
                or not decision.price_keyword or not self.catalog_read_version or self.custom_instructions):
            return None
        return self._price_lookup(decision.price_keyword)

    @staticmethod
    def _price_reply(payload: dict, args: dict) -> str | None:
        if payload.get("error") or payload.get("dataset_version_id") != args["dataset_version_id"]:
            return None
        rows = payload.get("items") or []
        if len(rows) != 1 or rows[0].get("name") != args["keyword"]:
            return None
        item = rows[0]
        price = item.get("unit_price")
        currency = item.get("currency")
        if (not item.get("has_price") or type(price) not in (int, float) or not math.isfinite(price)
                or price < 0 or not re.fullmatch("[A-Z]{3}", currency or "")):
            return None
        return f"{item['name']}：{price} {currency}"

    async def stream(
        self,
        message: str,
        attachment_paths: list[str],
        history: list[dict[str, str]] | None = None,
        decision: RouteDecision | None = None,
    ) -> AsyncGenerator[dict, None]:
        selected = decision or await self.aroute(message, has_attachments=bool(attachment_paths))
        yield selected.event()

        # prepare_history always includes one system state, even on the first turn.
        prior_turns = history and (len(history) > 1 or history[0].get("role") != "system")
        if selected.method in ("referenced_price", "read_and_choose"):
            async for event in self._read_events(selected.price_keyword, message):
                yield event
            if selected.method == "read_and_choose":
                tool, = build_interaction_tools("catalog", choose_version=True)
                args = price_choice_args(message)
                yield {"type": "tool_call", "agent": "catalog", "tool": tool.name, "input": args}
                result = await tool.ainvoke(args)
                yield {"type": "tool_result", "agent": "catalog", "tool": tool.name, "content": result}
                yield {"type": "input_form", "agent": "catalog", "form": json.loads(result)}
                yield {"type": "text_chunk", "agent": "catalog",
                       "content": "。改价目标尚未确定，请在表单中选择版本和商品。未生成预览或改价。"}
            return
        direct = None if prior_turns or attachment_paths else self._direct_price(selected)
        if direct:
            tool, args = direct
            yield {"type": "tool_call", "agent": "catalog", "tool": tool.name, "input": args}
            result = await tool.ainvoke(args)
            yield {"type": "tool_result", "agent": "catalog", "tool": tool.name, "content": result}
            reply = self._price_reply(json.loads(result), args)
            if reply:
                yield {"type": "text_chunk", "agent": "catalog", "content": reply}
                return
            # Ambiguous, missing or unpriced products need contextual handling.

        if selected.method == "price_form" and (target := price_form_target(message)):
            tool, = build_interaction_tools("catalog")
            args = {"purpose": "catalog.update_price", "known_values": target}
            yield {"type": "tool_call", "agent": "catalog", "tool": tool.name, "input": args}
            result = await tool.ainvoke(args)
            yield {"type": "tool_result", "agent": "catalog", "tool": tool.name, "content": result}
            yield {"type": "input_form", "agent": "catalog", "form": json.loads(result)}
            yield {"type": "text_chunk", "agent": "catalog", "content": "请核对版本和商品 ID，填写目标单价。提交后生成预览，确认前不会改价。"}
            return

        if selected.is_pipeline:
            async for event in self._pipeline_stream(message, attachment_paths, history, selected):
                yield event
            return

        if selected.is_parallel:
            async for event in self._parallel_stream(message, attachment_paths, history, selected):
                yield event
            return

        async for event in self._agent_stream(selected.agent, message, attachment_paths, history):
            event.setdefault("agent", selected.agent)
            yield event

    async def _pipeline_stream(
        self,
        message: str,
        attachment_paths: list[str],
        history: list[dict[str, str]] | None,
        decision: RouteDecision,
    ) -> AsyncGenerator[dict, None]:
        """Execute agents sequentially, feeding upstream results downstream, then summarize."""
        agents = list(dict.fromkeys(a.strip().lower() for a in decision.agents if a.strip()))
        if len(agents) < 2:
            async for event in self._agent_stream(agents[0], message, attachment_paths, history):
                event.setdefault("agent", agents[0])
                yield event
            return

        yield {
            "type": "parallel_progress",
            "agent": "supervisor",
            "status": "pipeline_started",
            "agents": agents,
            "content": f"开始执行流水线：{' → '.join(agents)}",
        }

        drafts: dict[str, str] = {name: "" for name in agents}
        structural: dict[str, list[dict]] = {name: [] for name in agents}
        interactive = False
        upstream_context = ""

        for index, agent_name in enumerate(agents):
            sub_message = decision.task_for(agent_name, message)
            if index > 0:
                yield {
                    "type": "parallel_progress",
                    "agent": "supervisor",
                    "status": "pipeline_step",
                    "agents": agents,
                    "current": agent_name,
                    "completed": agents[:index],
                    "content": f"{agents[index - 1]} 完成，正在执行 {agent_name}...",
                }
            step_context = COLLABORATION_CONTEXT
            if upstream_context:
                step_context = f"{COLLABORATION_CONTEXT}\n\n{upstream_context}"
            try:
                async for event in self._agent_stream(
                    agent_name,
                    sub_message,
                    attachment_paths,
                    history,
                    extra_context=step_context,
                ):
                    event.setdefault("agent", agent_name)
                    event_type = event.get("type")
                    if event_type == "text_chunk":
                        drafts[agent_name] += event.get("content", "")
                        continue
                    if event_type in ("tool_result", "detection_result", "error") or event_type in _INTERACTIVE_EVENT_TYPES:
                        structural[agent_name].append(dict(event))
                    if event_type in _INTERACTIVE_EVENT_TYPES:
                        interactive = True
                    yield event
            except Exception as exc:  # noqa: BLE001
                logger.exception("流水线 Agent %s 执行失败: %s", agent_name, exc)
                structural[agent_name].append(
                    {"type": "error", "agent": agent_name, "content": f"{agent_name} Agent 执行失败：{exc}"}
                )
                yield {
                    "type": "error",
                    "agent": agent_name,
                    "content": f"{agent_name} Agent 执行失败：{exc}",
                }
                # 主 Agent 失败时不再继续下游，交由汇总说明情况。
                break

            # 出现表单/确认卡等交互事件时，本轮以卡片收尾，不再继续下游 Agent；
            # 已完成 Agent 的结果仍会在下方汇总呈现。
            if interactive:
                break

            upstream_context = self._upstream_context(agent_name, drafts[agent_name], structural[agent_name])

        async for event in self._supervisor_summary(drafts, structural, agents, message, history):
            yield event

        yield {
            "type": "parallel_progress",
            "agent": "supervisor",
            "status": "completed",
            "agents": agents,
            "completed": agents,
            "failed": [],
            "content": "流水线执行完成。",
        }

    async def _parallel_stream(
        self,
        message: str,
        attachment_paths: list[str],
        history: list[dict[str, str]] | None,
        decision: RouteDecision,
    ) -> AsyncGenerator[dict, None]:
        """Execute agents concurrently, stream structural events live, then summarize.

        Free-text chunks are collected as drafts and merged by the supervisor into a
        single voice instead of being shown per agent.
        """
        agents = list(dict.fromkeys(a.strip().lower() for a in decision.agents if a.strip()))
        if not agents:
            agents = ["knowledge"]

        yield {
            "type": "parallel_progress",
            "agent": "supervisor",
            "status": "started",
            "agents": agents,
            "content": f"正在协调 {', '.join(agents)} Agent 并行执行...",
        }

        queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()
        drafts: dict[str, str] = {name: "" for name in agents}
        structural: dict[str, list[dict]] = {name: [] for name in agents}

        async def run_agent(agent_name: str) -> None:
            sub_message = decision.task_for(agent_name, message)
            if self.catalog_read_version and set(agents) == {"catalog", "dataset"}:
                # Discard a planner rewrite that reintroduces a reference version.
                references = set(re.findall(r"\d+", message)) - {str(self.catalog_read_version)}
                if references.intersection(re.findall(r"\d+", sub_message)):
                    sub_message = message
                tool = ("list_product_prices，参数 dataset_version_id" if agent_name == "catalog"
                        else "get_dataset_version_detail，参数 dataset_id")
                sub_message += f"\n本轮限定版本。请调用 {tool}={self.catalog_read_version}，不能省略或改用默认版本。"
            try:
                if (agent_name == "catalog" and decision.method == "projection"
                        and not attachment_paths and self.catalog_read_version
                        and (not history or (len(history) == 1 and history[0].get("role") == "system"))
                        and (name := parallel_product(message))):
                    async for event in self._read_events(name, message):
                        await queue.put((agent_name, event))
                    return
                async for event in self._agent_stream(
                    agent_name,
                    sub_message,
                    attachment_paths,
                    history,
                    extra_context=COLLABORATION_CONTEXT,
                ):
                    await queue.put((agent_name, dict(event)))
            except Exception as exc:  # noqa: BLE001
                logger.exception("并行 Agent %s 执行异常: %s", agent_name, exc)
                await queue.put(
                    (
                        agent_name,
                        {
                            "type": "error",
                            "agent": agent_name,
                            "content": f"{agent_name} Agent 执行出错：{exc}",
                        },
                    )
                )
            finally:
                await queue.put((agent_name, {"type": "__agent_done__"}))

        tasks = [asyncio.create_task(run_agent(agent_name)) for agent_name in agents]
        done_count = 0
        while done_count < len(agents):
            agent_name, event = await queue.get()
            event_type = event.get("type")
            if event_type == "__agent_done__":
                done_count += 1
                continue
            event.setdefault("agent", agent_name)
            if event_type == "text_chunk":
                drafts[agent_name] += event.get("content", "")
                continue
            if event_type in ("tool_result", "detection_result", "error") or event_type in _INTERACTIVE_EVENT_TYPES:
                structural[agent_name].append(dict(event))
            yield event

        await asyncio.gather(*tasks, return_exceptions=True)

        # 确认卡/表单等交互卡片已实时推给前端；其余 Agent 的结果照常汇总，
        # 卡片与文字汇总在界面上共存，不再因出现卡片而丢弃其他 Agent 的回答。
        async for event in self._supervisor_summary(drafts, structural, agents, message, history):
            yield event

        yield {
            "type": "parallel_progress",
            "agent": "supervisor",
            "status": "completed",
            "agents": agents,
            "completed": agents,
            "failed": [],
            "content": f"并行执行完成：{len(agents)} 个 Agent 全部返回。",
        }

    @staticmethod
    def _upstream_context(agent_name: str, draft: str, events: list[dict]) -> str:
        """Build the context injected into downstream pipeline agents."""
        parts = []
        for event in events:
            if event.get("type") == "detection_result":
                parts.append(
                    f"上一步 {agent_name} Agent 的检测结果：\n"
                    f"{json.dumps(sanitize_result_payload(event.get('result') or {}), ensure_ascii=False, default=str)}"
                )
        if draft:
            parts.append(f"上一步 {agent_name} Agent 的回复：\n{draft}")
        return "\n\n".join(parts)

    def _projection_fields(self, message):
        """Shared eligibility for routing and summarizing a single-version price projection."""
        version_id = self.catalog_read_version
        fields = re.search(
            r"(?:只|仅)?(?:返回|列出|给出|输出|报|列|要求)(?:完整)?版本(?:号|标识)[、，,]"
            r"(?:品名|商品名称?)[、和与及，,]"
            r"(?P<extra>商品 *ID[、，,](?:class_name|类别英文名)[、和与及，, ]+)?"
            r"(?:单价|价格|售价|金额)[。！! ]*$", message, re.I)
        if (not fields or not version_id or self.custom_instructions or self.choose_price_version
                or (not fields["extra"] and not fields[0].startswith(("只", "仅")))
                or set(re.findall(r"\d+", message)) != {str(version_id)}
                or len(re.findall(r"单价|售价|价格|标价|现价|价目", message[:fields.start()])) != 1
                or re.search("类别|状态|条码|解释|原因|换算|合计|比较|分析|是否|表单|改价|调价|预览|确认|样品|"
                             "修改|删除|另外|顺便|训练|检测|识别|翻译|英文|JSON|表格|为什么|以及其他|还是|分别|"
                             "以及|还有|、|和.+和|或|也查|不要|除了|不含|折扣|汇率|批量|[+&/]",
                             message[:fields.start()], re.I)):
            return None

        return fields

    def _projection_route(self, message: str) -> RouteDecision | None:
        fields = self._projection_fields(message)
        if not fields:
            return None
        query = message[:fields.start()]
        if ("详情" not in query or re.search(
                "改|调价|写|添加|新增|更新|设为|设置|下架|移除|撤|取消|冻结|补录|提交|保存|执行|清空|"
                "不并行|不可|不能|禁止|别|并非|不是|如果|失败|否则|默认|跨版|上次|刚才|继续|之前|推荐|"
                "库存|销量|统计|搜索|其他|其它|[?？]", query)):
            return None
        parallel = re.search("并行|分头|同时|互不依赖|独立查询", query)
        ordered = re.search("依次|先|再|然后|之后|成功|才能|取到|拿到", query)
        agents = ["dataset", "catalog"]
        if parallel and not ordered:
            return RouteDecision.parallel(agents, "projection", 1.0, "同版详情和价格独立读取")
        if (ordered and not parallel and re.search("详情.*(?:再|然后|才能|成功后)", query)
                and not re.search("单价|售价|价格|标价|现价|价目", query.split("详情")[0])):
            return RouteDecision.pipeline(agents, "projection", 1.0, "先查版本详情再读取同版价格")
        return None

    def _structured_summary(self, structural, message, history):
        """Answer only a scoped field projection backed by both live tools."""
        if history and (len(history) != 1 or history[0].get("role") != "system"):
            return None
        fields = self._projection_fields(message)
        if not fields:
            return None
        version_id = self.catalog_read_version
        results = {}
        for agent, name in (("dataset", "get_dataset_version_detail"), ("catalog", "list_product_prices")):
            events = structural.get(agent, [])
            if len(events) != 1 or events[0].get("type") != "tool_result" or events[0].get("tool") != name:
                return None
            try:
                data = json.loads(events[0]["content"])
            except (KeyError, TypeError, ValueError):
                return None
            if not isinstance(data, dict) or data.get("error"):
                return None
            results[agent] = data
        detail, prices = results["dataset"], results["catalog"]
        version = detail.get("version")
        if (detail.get("id") != version_id or not isinstance(version, str)
                or not version.strip() or prices.get("version") != version or prices.get("is_default_scope")):
            return None
        rows = prices.get("items")
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return None
        matches = [r for r in rows if isinstance(r.get("name"), str) and r["name"] and r["name"] in message]
        if len(matches) != 1:
            return None
        row, = matches
        # Avoid suffix hits (e.g. 茶 inside 红茶) and partial answers to multi-item requests.
        if (not re.search(r"(?:和|与|及|查询|查|获取|读取|读|取)(?:同版|同一版本的)?" + re.escape(row["name"])
                          + r"的?(?:单价|售价|价格|标价|现价|价目)", message)
                or not isinstance(row.get("currency"), str)
                or not re.fullmatch(r"[\w.\-]{1,100}", version)):
            return None
        reply = self._price_reply({**prices, "items": matches},
                                  {"dataset_version_id": version_id, "keyword": row["name"]})
        if not reply:
            return None
        if fields["extra"]:
            pid, label = row.get("product_id"), row.get("class_name")
            if (type(pid) is not int or pid <= 0 or not isinstance(label, str)
                    or not re.fullmatch(r"[\w.\-]{1,100}", label)):
                return None
            return f"{version} · {reply} · 商品 ID {pid} · class_name {label}"
        return f"{version} · {reply}"

    async def _supervisor_summary(
        self,
        drafts: dict[str, str],
        structural: dict[str, list[dict]],
        agents: list[str],
        message: str,
        history: list[dict[str, str]] | None,
    ) -> AsyncGenerator[dict, None]:
        """Merge agent drafts and structural results into one streamed supervisor reply.

        The summary receives the original user message, so intents that no agent
        covered can be honestly flagged instead of silently dropped. On LLM failure
        the raw drafts are concatenated as a fallback.
        """
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_openai import ChatOpenAI

        from app.agent.history import build_chat_history

        if set(agents) == {"dataset", "catalog"}:
            if self.summary_strategy == "direct":
                # Experimental control. Never concatenate raw tool payloads.
                reply = "\n\n".join(f"【{a}】\n{drafts[a]}" for a in agents if drafts.get(a))
                if reply:
                    yield {"type": "text_chunk", "agent": "supervisor", "content": reply, "merge": "direct"}
                return
            if self.summary_strategy == "hybrid":
                reply = self._structured_summary(structural, message, history)
                if reply:
                    yield {"type": "text_chunk", "agent": "supervisor", "content": reply, "merge": "structured"}
                    return

        material: list[str] = []
        for agent_name in agents:
            draft = drafts.get(agent_name, "")
            if draft:
                material.append(f"[{agent_name} 的回复草稿]\n{draft}")
            for event in structural.get(agent_name, []):
                event_type = event.get("type")
                if event_type == "detection_result":
                    material.append(
                        f"[{agent_name} 检测结果]\n"
                        f"{json.dumps(sanitize_result_payload(event.get('result') or {}), ensure_ascii=False, default=str)}"
                    )
                elif event_type == "tool_result":
                    content = str(sanitize_result_payload(event.get("content", "")))
                    material.append(
                        f"[{agent_name} 工具 {event.get('tool', 'tool')} 结果]\n{content}"
                    )
                elif event_type == "error":
                    material.append(f"[{agent_name} 执行错误]\n{event.get('content', '')}")

        if not material:
            yield {
                "type": "text_chunk",
                "agent": "supervisor",
                "content": "各 Agent 未返回可汇总的内容，请稍后重试。",
            }
            return

        yield {
            "type": "parallel_progress",
            "agent": "supervisor",
            "status": "summarizing",
            "agents": agents,
            "content": "各 Agent 执行完毕，正在汇总结果...",
        }

        chat_history = build_chat_history(history)

        prompt = SUPERVISOR_SUMMARY_PROMPT.format(
            user_message=message,
            context="\n\n".join(material),
        )
        system_content = (
            "你是 VisionPay 的多智能体调度中枢。请根据用户问题以及各 Agent 的执行结果，"
            "整合成一段简洁、连贯、专业的中文回复。不要编造数据中不存在的信息。"
            "请求版本号或版本标识时，使用详情工具的完整 version 字段，不以数字 ID 代替。"
        )
        if self.custom_instructions:
            # 与各 Agent 相同的安全渲染：用户偏好只影响表达风格，不改变事实与安全边界。
            system_content += CUSTOM_INSTRUCTIONS_PROMPT.format(
                custom_instructions=render_custom_instructions(self.custom_instructions)
            )
        messages = [
            SystemMessage(content=system_content),
            *chat_history,
            HumanMessage(content=prompt),
        ]

        try:
            llm = ChatOpenAI(
                model=settings.DEEPSEEK_MODEL,
                api_key=settings.DEEPSEEK_API_KEY,
                base_url=settings.DEEPSEEK_BASE_URL,
                temperature=settings.DEEPSEEK_TEMPERATURE,
                streaming=True,
                stream_usage=True,
            )
            async for event in llm.astream_events(messages, version="v2"):
                if event.get("event") != "on_chat_model_stream":
                    continue
                chunk = event.get("data", {}).get("chunk")
                usage = usage_metadata(chunk)
                if usage:
                    yield {
                        "type": "model_usage",
                        "agent": "supervisor",
                        "run_id": str(event.get("run_id") or ""),
                        "usage": usage,
                    }
                content = getattr(chunk, "content", "")
                if isinstance(content, list):
                    content = "".join(
                        part.get("text", "") if isinstance(part, dict) else str(part)
                        for part in content
                    )
                if content:
                    yield {"type": "text_chunk", "agent": "supervisor", "content": content}
        except Exception as exc:  # noqa: BLE001 - summary failure must not kill the stream
            logger.exception("Supervisor 汇总失败，降级为直接拼接结果: %s", exc)
            yield {
                "type": "text_chunk",
                "agent": "supervisor",
                "content": self._fallback_summary(drafts, structural, agents),
            }

    @staticmethod
    def _fallback_summary(
        drafts: dict[str, str],
        structural: dict[str, list[dict]],
        agents: list[str],
    ) -> str:
        """Concatenate raw agent outputs when the summary LLM is unavailable."""
        parts = ["当前各 Agent 执行结果如下："]
        for agent_name in agents:
            draft = drafts.get(agent_name, "")
            if draft:
                parts.append(f"\n【{agent_name}】\n{draft}")
            for event in structural.get(agent_name, []):
                event_type = event.get("type")
                if event_type == "detection_result":
                    parts.append(
                        f"\n【{agent_name} 检测结果】\n"
                        f"{json.dumps(sanitize_result_payload(event.get('result') or {}), ensure_ascii=False, default=str)}"
                    )
                elif event_type == "tool_result":
                    content = str(sanitize_result_payload(event.get("content", "")))
                    parts.append(
                        f"\n【{agent_name} 工具 {event.get('tool', 'tool')}】\n{content}"
                    )
                elif event_type == "error":
                    parts.append(f"\n【{agent_name} 错误】\n{event.get('content', '')}")
        if len(parts) == 1:
            return "各 Agent 未返回可汇总的内容，请稍后重试。"
        return "\n".join(parts)

    async def _execute_parallel_agents(
        self,
        message: str,
        attachment_paths: list[str],
        history: list[dict[str, str]] | None,
        agents: list[str],
    ) -> list[tuple[str, list[dict], str]]:
        """Run each agent concurrently and collect their raw events and produced text.

        Kept for unit tests and potential batch use; the streaming path uses
        ``_parallel_stream`` instead.
        """

        async def run_one(agent_name: str) -> tuple[str, list[dict], str]:
            events: list[dict] = []
            text = ""
            async for event in self._agent_stream(agent_name, message, attachment_paths, history):
                events.append(dict(event))
                if event.get("type") == "text_chunk":
                    text += event.get("content", "")
            return agent_name, events, text

        async def run_one_safe(agent_name: str) -> tuple[str, list[dict], str]:
            try:
                return await asyncio.wait_for(
                    run_one(agent_name),
                    timeout=PARALLEL_AGENT_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning("并行 Agent %s 执行超时（>%ss）", agent_name, PARALLEL_AGENT_TIMEOUT_SECONDS)
                return (
                    agent_name,
                    [
                        {
                            "type": "error",
                            "agent": agent_name,
                            "content": f"{agent_name} Agent 执行超时，未能在 {PARALLEL_AGENT_TIMEOUT_SECONDS} 秒内返回结果。",
                        }
                    ],
                    "",
                )
            except Exception as exc:  # noqa: BLE001 - must not break parallel pipeline
                logger.exception("并行 Agent %s 执行异常: %s", agent_name, exc)
                return (
                    agent_name,
                    [
                        {
                            "type": "error",
                            "agent": agent_name,
                            "content": f"{agent_name} Agent 执行出错：{exc}",
                        }
                    ],
                    "",
                )

        tasks = [asyncio.create_task(run_one_safe(agent_name)) for agent_name in agents]
        return list(await asyncio.gather(*tasks))
