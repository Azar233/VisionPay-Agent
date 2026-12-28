"""Single tool-calling agent for the isolated text benchmark only."""

from langchain_core.tools import StructuredTool

from app.agent.orchestrator import MultiAgentOrchestrator
from app.agent.prompts import (
    CATALOG_PROMPT, COMMON_RULES, DATASET_PROMPT, KNOWLEDGE_PROMPT, TRAINING_PROMPT,
)
from app.agent.routing import RouteDecision
from app.agent.scoped_agent import ScopedToolAgent
from app.agent.tools import (
    build_catalog_tools, build_dataset_tools, build_interaction_tools,
    build_knowledge_tools, build_training_tools,
)
from app.agent.tools.interaction_tools import FORM_VALIDATION_ERROR, RequestUserInputFormArgs


def shared_form():
    def request_user_input_form(purpose, **kwargs):
        """缺少参数时按固定 purpose 展示标准表单；只能预填值或覆盖动态选项，不能自定义字段。"""
        domain = purpose.split(".", 1)[0]
        tool, = build_interaction_tools(domain)
        # The outer StructuredTool already validated the input and emitted its tool event.
        return tool.func(purpose=purpose, **kwargs)

    return StructuredTool.from_function(
        request_user_input_form, args_schema=RequestUserInputFormArgs,
        handle_validation_error=FORM_VALIDATION_ERROR,
    )


class SingleAgentOrchestrator(MultiAgentOrchestrator):
    async def stream(self, *args, **kwargs):
        try:
            async for event in super().stream(*args, **kwargs):
                yield event
        except Exception:
            # Preserve the API's error event while giving the user a readable reply.
            yield {"type": "text_chunk", "agent": "general",
                   "content": "\n本次处理失败，后续步骤已停止。请核对当前状态后再重试。"}
            raise

    async def aroute(self, message, **kwargs):
        return RouteDecision.single("general", "fixed", 1.0, "单 Agent 对照")

    def _management_agent(self, agent):
        tools = [shared_form()]
        for build in (build_dataset_tools, build_training_tools, build_catalog_tools, build_knowledge_tools):
            tools.extend(build(self.user_id, self.session_uuid))
        detection = self.detection_agent_factory(user_id=self.user_id, scene_id=self.scene_id)
        tools.extend(t for t in detection.executor.tools if t.name != "request_user_input_form")

        # Keep domain policies once, removing the specialist identities and delegation instruction.
        policies = [p.removesuffix(COMMON_RULES).partition("\n")[2] for p in
                    (DATASET_PROMPT, TRAINING_PROMPT, CATALOG_PROMPT, KNOWLEDGE_PROMPT)]
        common = "\n".join(line for line in COMMON_RULES.splitlines() if not line.startswith("13."))
        policies = ["\n".join(line for line in policy.splitlines() if "建议转交" not in line)
                    for policy in policies]
        prompt = "你是 VisionPay 综合助手，独立处理检测、数据集、训练、商品价格与知识任务。\n"
        return ScopedToolAgent(name=agent, system_prompt=prompt + "\n".join(policies) + common, tools=tools)
