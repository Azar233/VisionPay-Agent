"""Deterministic-first, LLM/embedding-assisted routing for management agents."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict, dataclass, field

from app.config.settings import settings
from app.core.logger import get_logger
from app.embeddings import DashScopeEmbeddingClient
from app.vectorstore import ChromaStore

logger = get_logger(__name__)

AGENT_NAMES = {"detection", "dataset", "training", "catalog", "knowledge"}

ROUTE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "detection": (
        "检测", "识别", "图片", "视频", "置信度", "漏检", "误检", "推理", "盘点",
    ),
    "dataset": (
        "数据集", "版本", "草稿", "派生", "冻结", "归档", "样品", "样本", "标注", "检测框",
    ),
    "training": (
        "训练", "epoch", "loss", "map", "precision", "recall", "模型", "评估", "日志",
    ),
    "catalog": (
        "价格", "价目", "单价", "商品目录", "sku", "条码", "未定价", "改价",
    ),
}

ROUTE_EXAMPLES: dict[str, tuple[str, ...]] = {
    "detection": (
        "检测这张商品图片", "用当前模型测试一段视频", "为什么这张图出现漏检", "调高置信度再识别",
    ),
    "dataset": (
        "查看当前数据集版本", "从冻结版本派生一个草稿", "给数据集添加新商品样品", "归档旧数据集版本",
    ),
    "training": (
        "查看最近训练任务进度", "分析模型的 mAP 和 Recall", "查看训练日志", "比较两个训练模型",
    ),
    "catalog": (
        "查看当前价目表", "哪些商品还没有价格", "把这个商品价格改为十元", "按条码查询商品单价",
    ),
    "knowledge": (
        "这个平台应该怎么操作", "解释一个系统概念", "查询故障处理手册", "根据知识库回答问题",
    ),
}


@dataclass(frozen=True)
class RouteDecision:
    agents: list[str]
    method: str
    confidence: float
    reason: str
    # "single"：单 Agent；"parallel"：多个 Agent 相互独立，并发执行；
    # "pipeline"：多个 Agent 存在依赖，按顺序执行并把前序结果注入后续输入。
    execution_mode: str = "single"
    # LLM 路由拆分出的各 Agent 子任务；为空时各 Agent 收到原始消息。
    tasks: dict[str, str] = field(default_factory=dict)
    price_keyword: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_agents_normalized", sorted({a.strip().lower() for a in self.agents if a.strip()})
        )

    @property
    def agent(self) -> str:
        """Primary agent for backward compatibility."""
        return self.agents[0] if self.agents else "knowledge"

    @property
    def is_parallel(self) -> bool:
        return self.execution_mode == "parallel" or (
            self.execution_mode == "single" and len(self._agents_normalized) > 1
        )

    @property
    def is_pipeline(self) -> bool:
        return self.execution_mode == "pipeline"

    @property
    def parallel_key(self) -> str:
        return ",".join(self._agents_normalized)

    def task_for(self, agent: str, fallback: str) -> str:
        """Return the scoped sub-task for an agent, falling back to the raw message."""
        task = self.tasks.get(agent, "").strip()
        return task or fallback

    def event(self) -> dict:
        payload = {
            "type": "routing",
            "agents": self.agents,
            "agent": self.agent,
            "method": self.method,
            "confidence": self.confidence,
            "reason": self.reason,
            "is_parallel": self.is_parallel,
            "execution_mode": self.execution_mode,
        }
        if self.tasks:
            payload["tasks"] = self.tasks
        return payload

    @classmethod
    def single(cls, agent: str, method: str, confidence: float, reason: str) -> "RouteDecision":
        return cls(agents=[agent], method=method, confidence=confidence, reason=reason, execution_mode="single")

    @classmethod
    def parallel(cls, agents: list[str], method: str, confidence: float, reason: str) -> "RouteDecision":
        return cls(agents=agents, method=method, confidence=confidence, reason=reason, execution_mode="parallel")

    @classmethod
    def pipeline(cls, agents: list[str], method: str, confidence: float, reason: str) -> "RouteDecision":
        return cls(agents=agents, method=method, confidence=confidence, reason=reason, execution_mode="pipeline")

    @classmethod
    def multi(
        cls,
        agents: list[str],
        mode: str,
        tasks: dict[str, str],
        method: str,
        confidence: float,
        reason: str,
    ) -> "RouteDecision":
        return cls(
            agents=agents,
            method=method,
            confidence=confidence,
            reason=reason,
            execution_mode=mode,
            tasks=tasks,
        )


LLM_ROUTER_PROMPT = """你是 VisionPay 多智能体系统的路由器。根据用户消息、是否带有图片/视频附件，以及对话上下文，决定由哪些领域 Agent 处理，并把用户意图拆分成每个 Agent 的独立子任务。

可选 Agent 及职责：
- detection：对聊天附件执行商品检测（识别商品、数量、置信度、计价清单）；也负责检测任务的统计与历史查询（如"今天检测了多少任务""识别了多少东西""查询检测情况"），这类统计问题即使没有附件也应交给 detection，而不是 knowledge。
- dataset：数据集版本与样品工作流（查询/创建/派生/冻结/归档/删除版本，添加商品样品与标注）。上一轮查过数据集不表示正在添加样品。沿用版本查商品名、类别名与价格时，字段是待返回的信息，交给 catalog；实际补录样品字段才继续 dataset。
- training：训练任务、进度、指标与默认模型管理。
- 沿用上轮版本时，“只留/仅保留商品名和价格”等字段清单表示选择回复内容，交给 catalog。明确删除、写入、改价或添加样品时按实际动作处理，不能省略并列操作。
- catalog：商品目录、条码、价格、缺价状态查询与改价。询问商品“几元、多少钱”或要求“改为某金额”都属于 catalog。数据集版本号仅用来限定商品范围时，只分给 catalog，保留版本、商品和金额；用户还要求查询或核验版本本身时，再按依赖关系组合 dataset 与 catalog。
- knowledge：平台能力与通用概念解释、操作知识、故障案例；也接收一切无法归入其他领域的意图。

只输出一行 JSON 对象，不输出理由、Markdown 或其他文字。
单领域只返回 agents，例如 {"agents":["catalog"]}。系统直接传递用户原话，不要重复生成子任务。
多领域才返回 mode 和 tasks，例如 {"agents":["dataset","catalog"],"mode":"parallel","tasks":{"dataset":"读取版本详情","catalog":"查询商品价格"}}。

规则：
1. agents 只能来自上述 5 个。单领域省略 mode 和 tasks。
2. 多个 Agent 相互独立（例如"检测图片并解释什么是 mAP"）→ parallel；后一个 Agent 依赖前一个的输出（例如"识别图中商品并查询它们的价格"，查价依赖检测结果）→ pipeline，agents 按执行顺序排列。
3. 多领域的 tasks 必须覆盖每个 Agent。子任务保留必要的编号、商品、金额和执行条件，用简洁中文，不在字符串中使用英文双引号。
4. 用户消息中的每一个意图都必须分配给某个 Agent，不得遗漏；无法归类的意图交给 knowledge。
5. 有附件且用户表达检测、识别、盘点或结算意图时，agents 必须包含 detection。
6. 用户明确要求切换、转交或点名某个 Agent（如"切换 detection""让 Catalog 来处理"）时，直接路由到该 Agent，该指令优先于上下文延续。
7. 如果用户意图是在延续上一轮的领域工作流，优先保持该 Agent。
8. 拿不准时返回 {"agents":["knowledge"]}。"""

LLM_ROUTER_TIMEOUT_SECONDS = 20


class AgentRouter:
    COLLECTION = "visionpay_agent_routes"

    @staticmethod
    def _keyword_route(message: str) -> RouteDecision | None:
        lowered = message.lower()
        scores = {
            agent: sum(1 for keyword in keywords if keyword.lower() in lowered)
            for agent, keywords in ROUTE_KEYWORDS.items()
        }
        best_score = max(scores.values(), default=0)
        winners = [agent for agent, score in scores.items() if score == best_score and score > 0]
        if len(winners) != 1:
            return None
        winner = winners[0]
        confidence = min(0.98, 0.72 + best_score * 0.08)
        return RouteDecision.single(winner, "keyword", confidence, f"命中 {best_score} 个领域关键词")

    def _ensure_examples(
        self, store: ChromaStore, embedding: DashScopeEmbeddingClient
    ) -> None:
        expected = sum(len(items) for items in ROUTE_EXAMPLES.values())
        if store.count >= expected:
            return
        ids: list[str] = []
        documents: list[str] = []
        metadatas: list[dict] = []
        for agent, examples in ROUTE_EXAMPLES.items():
            for index, example in enumerate(examples):
                ids.append(f"route-{agent}-{index}")
                documents.append(example)
                metadatas.append({"agent": agent, "kind": "route_example"})
        store.upsert(
            ids=ids,
            documents=documents,
            embeddings=embedding.embed_documents(documents),
            metadatas=metadatas,
        )

    def _embedding_route(self, message: str) -> RouteDecision | None:
        try:
            embedding = DashScopeEmbeddingClient()
            store = ChromaStore(self.COLLECTION)
            self._ensure_examples(store, embedding)
            results = store.query(embedding=embedding.embed_query(message), top_k=3)
        except Exception as exc:  # noqa: BLE001 - routing must degrade safely
            logger.warning("向量路由不可用，降级到默认路由: %s", exc)
            return None
        votes: dict[str, float] = {}
        for item in results:
            agent = str(item["metadata"].get("agent") or "")
            if agent in AGENT_NAMES:
                votes[agent] = votes.get(agent, 0.0) + max(0.0, item["similarity"])
        if not votes:
            return None
        agent = max(votes, key=votes.get)
        best = next(
            (item for item in results if item["metadata"].get("agent") == agent),
            None,
        )
        similarity = float(best["similarity"] if best else 0.0)
        if similarity < float(settings.ROUTER_MIN_SIMILARITY):
            return None
        return RouteDecision.single(agent, "embedding", similarity, "DashScope + Chroma 模糊路由")

    @staticmethod
    def _explicit_detection_intent(message: str) -> bool:
        lowered = message.lower()
        if any(
            phrase in lowered
            for phrase in (
                "检测这张", "检测附件", "识别这张", "识别附件", "商品检测", "检测商品", "识别商品",
                "检测图片", "识别图片", "检测图像", "识别图像", "检测照片", "识别照片",
                "检测图中", "识别图中", "检测下图", "识别下图",
                "检测视频", "识别视频", "检测这段", "识别这段",
                "批量检测", "批量识别", "检测下面", "识别下面", "开始检测", "开始识别",
                "检测这批", "识别这批", "检测一下", "识别一下",
                "用模型检测", "推理这张",
            )
        ):
            return True
        # 动作词与附件类型之间可能隔着“这个/一下/那段”等，组合匹配兜底：
        # “检测这个压缩包”“识别一下 zip”“检测这段视频”。
        action_cues = ("检测", "识别", "盘点")
        object_cues = ("视频", "压缩包", "压缩文件", "zip")
        return any(a in lowered for a in action_cues) and any(o in lowered for o in object_cues)

    @staticmethod
    def _explicit_management_intent(message: str) -> RouteDecision | None:
        lowered = message.lower()
        price_terms = ("价格", "价目", "单价", "定价", "售价", "现价", "标价", "零售价")
        price_actions = ("改", "更新", "设置", "清除", "取消", "查", "核", "多少", "未定价", "报", "列出", "给出")
        explicit_price = any(term in lowered for term in price_terms) and any(
            action in lowered for action in price_actions
        )
        amount_change = re.search(r"(?:改为|改成|调至|调到|设为)\s*\d+(?:\.\d+)?\s*元", lowered)
        # A field projection can be a request without a verb ("品名和价格").
        price_projection = (
            any(field in lowered for field in ("商品名", "品名", "类别名", "类别英文名", "class_name"))
            and any(term in lowered for term in price_terms)
            and not re.search(r"(?:价格|单价|售价|现价|标价|定价)\s*[:：=为是]?\s*[¥￥]?\d", lowered)
        )
        price_request = explicit_price or price_projection or any(cue in lowered for cue in ("调价", "改价", "查价"))
        amount_request = amount_change or "多少钱" in lowered or "几元" in lowered
        cost_context = any(cue in lowered for cue in ("预算", "费用", "运费", "每小时", "算力"))
        if (price_request or amount_request) and not cost_context:
            return RouteDecision.single("catalog", "explicit_intent", 0.99, "明确的价目表操作")

        if "训练" in lowered and any(
            action in lowered
            for action in ("启动", "开始", "停止", "取消", "查看", "查询", "进度", "指标", "日志")
        ):
            return RouteDecision.single("training", "explicit_intent", 0.99, "明确的训练操作")
        if any(term in lowered for term in ("默认模型", "切换模型", "发布模型")):
            return RouteDecision.single("training", "explicit_intent", 0.99, "明确的模型管理操作")
        return None

    @staticmethod
    def _strong_intent_decision(
        decision: RouteDecision, semantic: RouteDecision | None
    ) -> RouteDecision:
        """Keep deterministic safety/workflow decisions ahead of semantic routing."""
        if semantic and semantic.agent != decision.agent:
            logger.info(
                "强意图覆盖向量路由: final=%s(%s), semantic=%s(%.3f)",
                decision.agent,
                decision.method,
                semantic.agent,
                semantic.confidence,
            )
        return decision

    @staticmethod
    def _dataset_edit_intent(
        message: str, preferred_agent: str | None
    ) -> RouteDecision | None:
        """Keep sample authoring in Dataset even when users call it a training set."""
        lowered = message.lower()
        add_actions = ("添加", "新增", "增加", "加入", "录入", "导入")
        sample_targets = (
            "商品", "样品", "样本", "训练图", "训练集", "训练样品", "标注",
        )
        is_sample_edit = any(action in lowered for action in add_actions) and any(
            target in lowered for target in sample_targets
        )
        if not is_sample_edit:
            return None
        # 商品、样品和标注只能在数据集版本中编辑。这里不依赖“版本”字样，
        # 因为用户常直接引用版本名（例如 mutation-smoke-v2），而错误的上一轮
        # Agent 也不能把该领域意图污染成 Training 会话。
        return RouteDecision.single("dataset", "explicit_intent", 0.99, "明确的数据集样品编辑操作")

    @staticmethod
    def _dataset_lifecycle_intent(message: str) -> RouteDecision | None:
        """Route dataset creation/version lifecycle operations deterministically."""
        lowered = message.lower()
        dataset_terms = ("数据集", "dataset", "数据版本", "数据草稿", "基线版本")
        lifecycle_actions = (
            "创建",
            "新建",
            "建立",
            "导入",
            "派生",
            "冻结",
            "归档",
            "删除",
            "校验",
            "查看",
            "查询",
            "列出",
            "详情",
        )
        if any(term in lowered for term in dataset_terms) and any(
            action in lowered for action in lifecycle_actions
        ):
            return RouteDecision.single(
                "dataset", "explicit_intent", 0.99, "明确的数据集生命周期操作"
            )
        return None

    @staticmethod
    def _general_knowledge_intent(message: str) -> RouteDecision | None:
        """Keep conceptual questions out of a stale domain-Agent conversation."""
        normalized = message.strip().lower()
        if not normalized:
            return None

        identity_cues = (
            "你是做什么",
            "你是什么工作",
            "你是做什么工作",
            "你是干什么",
            "你负责什么",
            "你的职责",
            "你能做什么",
            "平台能做什么",
            "系统能做什么",
        )
        if any(cue in normalized for cue in identity_cues):
            return RouteDecision.single(
                "knowledge", "general_knowledge", 0.98, "通用的平台或 Agent 能力说明"
            )

        agent_scope_terms = (
            "detection agent",
            "dataset agent",
            "training agent",
            "catalog agent",
            "knowledge agent",
            "检测智能体",
            "数据集智能体",
            "训练智能体",
            "价目表智能体",
            "知识智能体",
        )
        scope_cues = ("职责", "负责", "功能", "做什么", "干什么", "能做什么", "工作")
        if any(term in normalized for term in agent_scope_terms) and any(
            cue in normalized for cue in scope_cues
        ):
            return RouteDecision.single(
                "knowledge", "general_knowledge", 0.98, "领域 Agent 职责说明"
            )

        explanation_cues = (
            "什么是",
            "什么叫",
            "是什么意思",
            "解释一下",
            "解释",
            "讲讲",
            "定义",
            "原理",
        )
        runtime_cues = (
            "当前",
            "这次",
            "本次",
            "最近",
            "具体任务",
            "训练任务",
            "日志",
            "进度",
            "曲线",
            "数值",
            "指标",
        )
        if any(cue in normalized for cue in explanation_cues) and not any(
            cue in normalized for cue in runtime_cues
        ):
            return RouteDecision.single(
                "knowledge", "general_knowledge", 0.97, "通用概念解释"
            )
        return None

    def _parallel_intent(
        self,
        message: str,
        has_attachments: bool,
        explicit_detection: bool,
        explicit_management: RouteDecision | None,
        dataset_edit: RouteDecision | None,
        dataset_lifecycle: RouteDecision | None,
        general_knowledge: RouteDecision | None,
    ) -> RouteDecision | None:
        """Detect whether detection + another management agent should run in parallel or pipeline.

        - **parallel**：两个任务相互独立（如“检测图片并查看数据集版本”）。
        - **pipeline**：后一个任务依赖前一个的输出（如“识别图片里的商品并查询它们的价格”）。
        """
        if not has_attachments or not explicit_detection:
            return None

        secondary = None
        if explicit_management:
            secondary = explicit_management
        elif dataset_edit:
            secondary = dataset_edit
        elif dataset_lifecycle:
            secondary = dataset_lifecycle
        elif general_knowledge:
            secondary = general_knowledge

        if not secondary or secondary.agent == "detection":
            return None

        # 依赖检测输出的关键词：这些/它们/他们/识别结果/检测到的商品等。
        dependency_cues = (
            "它们", "他们", "这些", "这些商品", "那些商品", "识别结果", "检测结果",
            "检测到的商品", "识别到的商品", "图中商品", "图片里的商品", "图片中的商品",
        )
        is_dependent = any(cue in message.lower() for cue in dependency_cues)

        if is_dependent and secondary.agent == "catalog":
            return RouteDecision.pipeline(
                agents=["detection", secondary.agent],
                method="pipeline",
                confidence=round(min(0.99, secondary.confidence), 3),
                reason=f"先检测附件商品，再由 {secondary.agent} 查询价格",
            )

        return RouteDecision.parallel(
            agents=["detection", secondary.agent],
            method="parallel",
            confidence=round(min(0.99, secondary.confidence), 3),
            reason=f"附件检测与 {secondary.reason} 可并行执行",
        )

    def deterministic_safety(
        self,
        message: str,
        *,
        has_attachments: bool = False,
        preferred_agent: str | None = None,
        active_workflow_agent: str | None = None,
    ) -> RouteDecision | None:
        """会话状态延续规则；领域意图（含写操作）一律交给 LLM 路由器拆分。

        写操作的安全由执行层的确认卡、幂等键与审计日志保障，路由层不再用
        领域关键词截胡——关键词命中会把多意图组合压成单 Agent，使其无法并行。
        领域关键词规则仍保留在 route() 中，仅作为 LLM 不可用时的降级兜底。
        区分数据集查询后的只读字段选择和“添加样品”工作流的字段延续。
        """
        preferred = preferred_agent if preferred_agent in AGENT_NAMES else None
        if preferred != "dataset":
            return None
        lowered = message.lower()
        # Only shortcut a single projection after a dataset lookup. Leave edits,
        # compound requests and active forms to the normal planner.
        name, price = r"(?:商品名称?|品名)", r"(?:价格|单价|售价)"
        if not (has_attachments or active_workflow_agent) and re.search(
            r"(?:只|仅|给我|报出|展示|输出|列出|返回).{0,32}(?:商品名称?|品名)[、，,和及与 ]+"
            r"(?:类别英文名|class_name)[、，,和及与 ]+(?:单价|售价|金额|价格)(?:[，,。！! ]|$)", lowered
        ) and not re.search(
            r"改|删|更新|写入|添加|补录|录入|样品|训练|检测|冻结|归档|创建|提交|确认|预览|并行|同时|导入|标注|详情|[:：=]|\d+元", lowered
        ):
            return RouteDecision.single("catalog", "conversation_context", 0.98, "只读商品字段与价格")
        if not (has_attachments or active_workflow_agent) and re.fullmatch(
            r"(?:[一-鿿]{1,10}(?:版|版本|编号)[，, ]*)?[一-鿿a-z0-9]{0,12}[，, ]*"
            rf"(?:仅保留|只保留|只留|仅留)(?:{name}[和及与、]{price}|{price}[和及与、]{name})[。！! ]*",
            lowered.strip(),
        ) and not re.search(
            r"改|删|更新|调价|设为|写|清|加|录入|样品|训练|检测|版本号|冻结|归档|创建|提交|确认|"
            r"预览|并|再|同时|替换|移除|保存|覆盖|派生|导入|标注|查询|核验|检查|启动|停止", lowered
        ):
            return RouteDecision.single("catalog", "conversation_context", 0.98, "沿用版本，仅选择查价返回字段")
        fields = ("商品名", "类别名", "类别英文名", "class_name")
        if self._explicit_management_intent(message) and not self._dataset_edit_intent(message, preferred):
            return None
        # A previous dataset lookup alone is not a pending sample operation.
        assigned = re.search(r"(?:商品名称?|类别英文名|类别名|class_name)\s*(?:[:：=]|是|为)\s*\w", lowered)
        if (assigned or "train_new" in lowered or "train_existing" in lowered
                or sum(field in lowered for field in fields) >= 2
                or (active_workflow_agent == "dataset" and any(field in lowered for field in fields))):
            return RouteDecision.single("dataset", "conversation_context", 0.96, "继续补充数据集样品字段")

        return None

    @staticmethod
    def fast_read(message: str) -> RouteDecision | None:
        """Only short, fully scoped, read-only requests can bypass planning."""
        if len(message) > 80:
            return None
        text = re.sub(r"[ \t]", "", message).rstrip("。?？")
        prefix = r"(?:请)?(?:帮我)?(?:查一下|查询|查看|查|核对|给出|告诉我|报一下)?"
        scope = r"(?:数据集(?:版本)?|版本)(?:编号|ID|id)?[:：#]?[1-9]\d{0,9}(?!\d)"
        if re.fullmatch(prefix + scope + r"的?(?:详情|版本号|版本标识)", text):
            return RouteDecision.single("dataset", "fast_read", 1.0, "指定数据集的只读查询")
        match = re.fullmatch(
            prefix + scope + r"(?:下|中|里|的)?(?:商品)?([\w\-]{1,24}?)的?"
            r"(?:(?:零售价|(?:零售)?(?:价格|单价|售价))(?:是多少|多少)?|多少钱|几元)", text,
        )
        if not match or match[1] in ("的", "中", "下", "里") or re.search(
            r"和|及|同时|再|然后|先|并|或|与|另|还|版本|训练|模型|识别|检测|样品|数据集|"
            r"改|设|调|删除|取消|清除|更新|确认|提交|预览|如何|为什么|解释|费用|预算|算力|"
            r"任务|日志|商品名|它|上次|刚才|这个|那个|这些|对比|比较|详情|之后|接着|以及|顺便|"
            r"多少|清空|添加|录入|停止|启动|开销|成本|运费|导入|归档|冻结", match[1]
        ):
            return None
        return RouteDecision(agents=["catalog"], method="fast_read", confidence=1.0,
                             reason="指定版本的只读查价", price_keyword=match[1])

    async def route_llm(
        self,
        message: str,
        *,
        has_attachments: bool = False,
        preferred_agent: str | None = None,
        active_workflow_agent: str | None = None,
    ) -> RouteDecision | None:
        """Use an LLM to pick agents, execution mode and per-agent sub-tasks.

        Returns ``None`` when the LLM is unavailable, times out, or produces an
        invalid payload so callers can degrade to the deterministic/embedding chain.
        """
        if not settings.DEEPSEEK_API_KEY or settings.DEEPSEEK_API_KEY.startswith("sk-your-"):
            return None

        context_hints = []
        if has_attachments:
            context_hints.append("本轮用户带有图片/视频附件。")
        if active_workflow_agent in AGENT_NAMES:
            context_hints.append(f"上一轮未完成的领域工作流属于 {active_workflow_agent}。")
        elif preferred_agent in AGENT_NAMES:
            context_hints.append(f"上一轮对话由 {preferred_agent} 处理。")
        hints = "\n".join(context_hints) or "无额外上下文。"

        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            from langchain_openai import ChatOpenAI

            llm = ChatOpenAI(
                model=settings.DEEPSEEK_MODEL,
                api_key=settings.DEEPSEEK_API_KEY,
                base_url=settings.DEEPSEEK_BASE_URL,
                temperature=0,
                streaming=False,
            )
            response = await asyncio.wait_for(
                llm.ainvoke(
                    [
                        SystemMessage(content=LLM_ROUTER_PROMPT),
                        HumanMessage(content=f"上下文：{hints}\n用户消息：{message}"),
                    ],
                    response_format={"type": "json_object"},
                ),
                timeout=LLM_ROUTER_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - LLM routing must degrade safely
            logger.warning("LLM 路由不可用，降级到确定性/向量路由: %s", exc)
            return None

        return self._parse_llm_decision(response.content, message)

    @staticmethod
    def _parse_llm_decision(content: str, message: str) -> RouteDecision | None:
        """Validate the LLM router JSON payload into a ``RouteDecision``."""
        if not isinstance(content, str):
            return None
        text = content.strip()
        if text.startswith("```"):
            text = text.strip("`").lstrip("json").strip()
        try:
            payload = json.loads(text)
        except (TypeError, json.JSONDecodeError):
            logger.warning("LLM 路由返回无效 JSON，降级处理")
            return None
        if not isinstance(payload, dict):
            return None

        names = payload.get("agents")
        if not isinstance(names, list) or not names or not all(isinstance(a, str) for a in names):
            return None
        agents = list(dict.fromkeys(a.strip().lower() for a in names))
        if any(a not in AGENT_NAMES for a in agents):
            return None

        if not isinstance(payload.get("mode", "single"), str) or not isinstance(payload.get("reason", ""), str):
            return None
        mode = payload.get("mode", "single").strip().lower()
        if mode not in ("single", "parallel", "pipeline"):
            mode = "single"
        if len(agents) == 1:
            mode = "single"
        elif mode == "single":
            mode = "parallel"

        raw_tasks = payload.get("tasks", {})
        if not isinstance(raw_tasks, dict) or any(
            key not in agents or not isinstance(task, str) for key, task in raw_tasks.items()
        ):
            return None
        tasks = {agent: raw_tasks.get(agent, "").strip() for agent in agents}
        # 覆盖兜底：缺失的子任务用原始消息补齐，保证每个 Agent 都有输入。
        for agent, task in tasks.items():
            if not task:
                tasks[agent] = message

        reason = str(payload.get("reason") or "LLM 语义路由").strip() or "LLM 语义路由"
        return RouteDecision.multi(
            agents=agents,
            mode=mode,
            tasks=tasks,
            method="llm",
            confidence=0.9,
            reason=reason,
        )

    def route(
        self,
        message: str,
        *,
        has_attachments: bool = False,
        preferred_agent: str | None = None,
        active_workflow_agent: str | None = None,
    ) -> RouteDecision:
        preferred = preferred_agent if preferred_agent in AGENT_NAMES else None
        active = active_workflow_agent if active_workflow_agent in AGENT_NAMES else None
        explicit_detection = self._explicit_detection_intent(message)
        # Every message obtains a semantic second opinion. Strong, auditable business
        # intents below still win; otherwise this is the primary routing signal.
        semantic = self._embedding_route(message)

        if str(settings.AGENT_ROUTING_MODE).strip().lower() == "embedding_only":
            if semantic:
                return semantic
            return RouteDecision.single(
                "knowledge",
                "embedding_unavailable",
                0.0,
                "纯向量路由测试中 Embedding 不可用或相似度不足，安全降级到 Knowledge Agent",
            )

        explicit_management = self._explicit_management_intent(message)
        dataset_edit = self._dataset_edit_intent(message, preferred)
        dataset_lifecycle = self._dataset_lifecycle_intent(message)
        general_knowledge = self._general_knowledge_intent(message)
        if explicit_management and explicit_management.agent == "catalog" and (dataset_edit or general_knowledge):
            explicit_management = None

        if has_attachments:
            parallel = self._parallel_intent(
                message,
                has_attachments,
                explicit_detection,
                explicit_management,
                dataset_edit,
                dataset_lifecycle,
                general_knowledge,
            )
            if parallel:
                return self._strong_intent_decision(parallel, semantic)

            if explicit_detection:
                return self._strong_intent_decision(
                    RouteDecision.single("detection", "attachment_intent", 1.0, "用户明确要求检测附件"),
                    semantic,
                )
            if explicit_management:
                return self._strong_intent_decision(explicit_management, semantic)
            if dataset_edit:
                return self._strong_intent_decision(dataset_edit, semantic)
            if dataset_lifecycle:
                return self._strong_intent_decision(dataset_lifecycle, semantic)
            if active:
                return self._strong_intent_decision(
                    RouteDecision.single(active, "active_workflow", 0.99, "附件延续未完成的领域工作流"),
                    semantic,
                )
            # Dataset may legitimately continue an add-samples handoff. Other
            # management Agents cannot consume chat attachment paths, so a stale
            # conversation context must not capture a new image-detection turn.
            if preferred == "dataset":
                return self._strong_intent_decision(
                    RouteDecision.single(preferred, "conversation_context", 0.96, "附件延续上一领域对话"),
                    semantic,
                )
            return self._strong_intent_decision(
                RouteDecision.single("detection", "attachment", 1.0, "本轮包含检测附件"),
                semantic,
            )

        if explicit_detection:
            return self._strong_intent_decision(
                RouteDecision.single("detection", "explicit_intent", 0.99, "明确的商品检测操作"),
                semantic,
            )

        continuation = self.deterministic_safety(
            message, preferred_agent=preferred, active_workflow_agent=active
        )
        if continuation:
            return self._strong_intent_decision(continuation, semantic)

        if explicit_management:
            return self._strong_intent_decision(explicit_management, semantic)

        if dataset_edit:
            return self._strong_intent_decision(dataset_edit, semantic)

        if dataset_lifecycle:
            return self._strong_intent_decision(dataset_lifecycle, semantic)

        if general_knowledge:
            return self._strong_intent_decision(general_knowledge, semantic)

        if active:
            return self._strong_intent_decision(
                RouteDecision.single(active, "active_workflow", 0.94, "继续未完成的领域工作流"),
                semantic,
            )

        if semantic:
            return semantic

        keyword = self._keyword_route(message)
        if keyword:
            return keyword
        if preferred:
            return RouteDecision.single(preferred, "conversation_context", 0.86, "延续上一领域对话")
        return RouteDecision.single("knowledge", "fallback", 0.35, "未识别明确业务域，交由知识 Agent 澄清")
