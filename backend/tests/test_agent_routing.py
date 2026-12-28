import pytest

from app.agent.routing import AgentRouter, RouteDecision
from app.config.settings import settings


@pytest.fixture(autouse=True)
def disable_external_embedding(monkeypatch):
    """Route unit tests must not call DashScope or require an API key."""
    monkeypatch.setattr(settings, "AGENT_ROUTING_MODE", "hybrid")
    monkeypatch.setattr(AgentRouter, "_embedding_route", lambda self, message: None)


def test_keyword_routes_cover_management_domains():
    router = AgentRouter()

    assert router.route("查看当前数据集版本").agent == "dataset"
    assert router.route("最近训练到第几轮了").agent == "training"
    assert router.route("查询可乐的价格").agent == "catalog"
    assert router.route("检测这张商品图").agent == "detection"


def test_attachment_always_routes_to_detection():
    decision = AgentRouter().route("帮我处理一下", has_attachments=True)

    assert decision.agent == "detection"
    assert decision.method == "attachment"
    assert decision.confidence == 1.0


def test_dataset_conversation_keeps_attachment_in_dataset_agent():
    decision = AgentRouter().route(
        "我把样品图发来了",
        has_attachments=True,
        preferred_agent="dataset",
    )

    assert decision.agent == "dataset"
    assert decision.method == "conversation_context"


def test_active_dataset_handoff_keeps_attachment_in_dataset_agent():
    decision = AgentRouter().route(
        "继续处理",
        has_attachments=True,
        active_workflow_agent="dataset",
    )

    assert decision.agent == "dataset"
    assert decision.method == "active_workflow"


def test_explicit_detection_request_overrides_dataset_context():
    decision = AgentRouter().route(
        "请检测这张图片",
        has_attachments=True,
        preferred_agent="dataset",
        active_workflow_agent="dataset",
    )

    assert decision.agent == "detection"
    assert decision.method == "attachment_intent"


@pytest.mark.parametrize(
    "message",
    ["识别图片", "检测图片", "批量识别这些照片", "识别图像中的商品"],
)
def test_short_detection_command_overrides_knowledge_context(message):
    decision = AgentRouter().route(
        message,
        has_attachments=True,
        preferred_agent="knowledge",
    )

    assert decision.agent == "detection"
    assert decision.method == "attachment_intent"
    assert decision.confidence == 1.0


def test_ambiguous_image_attachment_is_not_captured_by_knowledge_context():
    decision = AgentRouter().route(
        "帮我看一下",
        has_attachments=True,
        preferred_agent="knowledge",
    )

    assert decision.agent == "detection"
    assert decision.method == "attachment"


def test_detection_attachment_overrides_knowledge_embedding(monkeypatch):
    monkeypatch.setattr(
        AgentRouter,
        "_embedding_route",
        lambda self, message: RouteDecision.single(
            "knowledge", "embedding", 0.82, "test semantic candidate"
        ),
    )

    decision = AgentRouter().route("检测下面的商品", has_attachments=True)

    assert decision.agent == "detection"
    assert decision.method == "attachment_intent"


def test_dataset_field_reply_keeps_conversation_context():
    decision = AgentRouter().route(
        "商品名称可乐，类别英文名 cola，价格 3.5 元",
        preferred_agent="dataset",
    )

    assert decision.agent == "dataset"
    assert decision.method == "conversation_context"


def test_explicit_price_change_overrides_dataset_conversation():
    decision = AgentRouter().route(
        "把数据集 1 中商品 ID 1 的价格改为 4 元",
        preferred_agent="dataset",
    )

    assert decision.agent == "catalog"
    assert decision.method == "explicit_intent"


@pytest.mark.parametrize("message", [
    "这个版本可乐多少钱？",
    "版本26的可乐现在一瓶几元？只读查询",
    "把数据集版本1的商品1可乐改为4.4元",
])
def test_price_fallback_with_dataset_context(message):
    decision = AgentRouter().route(message, preferred_agent="dataset")
    assert decision.agent == "catalog"


def test_changing_dataset_name_is_not_a_price_change():
    decision = AgentRouter().route("把数据集版本1改为可乐试验版", preferred_agent="dataset")
    assert decision.agent == "dataset"


@pytest.mark.parametrize("message", [
    "版本381商品123的乌龙茶准备调价，金额我还在算。发个调价表单让我补。",
    "我在核账，只报版本ID 220下燕麦片的商品名和含币种的单价。",
    "交班前要核一下纯牛奶的零售单价，限定数据集编号248。",
    "用你刚查到的ID去查无糖豆浆的单位售价。",
    "请把版本409的商品135（苹果汁）单价调到3.16元，先给我确认卡。",
    "请将原味酸奶每件价格设为5.38元，版本ID 451，产品ID 153，生成确认预览。",
])
def test_catalog_fallback_after_invalid_router_json(message):
    assert AgentRouter().deterministic_safety(message, preferred_agent="dataset") is None
    decision = AgentRouter().route(message, preferred_agent="dataset")
    assert decision.agent == "catalog"
    assert decision.method == "explicit_intent"


@pytest.mark.parametrize("message, expected", [
    ("什么是商品调价表单？", "knowledge"),
    ("什么是零售单价？", "knowledge"),
    ("训练任务每小时多少钱？", "training"),
    ("给数据集新增样品，商品名牛奶，零售单价3元", "dataset"),
    ("把训练预算改成500元", "training"),
])
def test_catalog_fallback_does_not_capture_other_domains(message, expected):
    assert AgentRouter().route(message).agent == expected


@pytest.mark.parametrize("content", [
    ['catalog'], '{"agents":1}', '{"agents":{"catalog":1}}',
    '{"agents":["catalog","other"]}', '{"agents":["catalog"],"tasks":{"catalog":42}}',
    '{"agents":["catalog"],"tasks":{"catalog":"改为4元"}", "reason":"调价"}',
])
def test_router_rejects_malformed_decisions(content):
    assert AgentRouter._parse_llm_decision(content, "查价") is None


def test_compact_single_preserves_user_message():
    message = '请查“牛奶”的价格'
    result = AgentRouter._parse_llm_decision('{"agents":["catalog"]}', message)
    assert result.execution_mode == "single"
    assert result.task_for("catalog", "") == message


def test_explicit_training_start_overrides_dataset_conversation():
    decision = AgentRouter().route(
        "使用数据集 2 启动训练",
        preferred_agent="dataset",
    )

    assert decision.agent == "training"
    assert decision.method == "explicit_intent"


def test_dataset_sample_edit_overrides_training_keywords_in_dataset_context():
    decision = AgentRouter().route(
        "我现在要向这个新的模型中添加一个新的商品的训练集",
        preferred_agent="dataset",
    )

    assert decision.agent == "dataset"
    assert decision.method == "explicit_intent"


def test_dataset_sample_edit_with_version_context_routes_to_dataset():
    decision = AgentRouter().route("向新派生版本添加一个新商品的训练集")

    assert decision.agent == "dataset"
    assert decision.method == "explicit_intent"


def test_dataset_creation_overrides_knowledge_embedding(monkeypatch):
    monkeypatch.setattr(
        AgentRouter,
        "_embedding_route",
        lambda self, message: RouteDecision.single(
            "knowledge", "embedding", 0.79, "test semantic candidate"
        ),
    )

    decision = AgentRouter().route("帮我创建新的数据集")

    assert decision.agent == "dataset"
    assert decision.method == "explicit_intent"


def test_named_dataset_product_addition_overrides_stale_training_context():
    decision = AgentRouter().route(
        "我现在要向 mutation-smoke-v2 中添加新的商品",
        preferred_agent="training",
        active_workflow_agent="training",
    )

    assert decision.agent == "dataset"
    assert decision.method == "explicit_intent"


def test_dataset_sample_attachment_overrides_stale_training_context():
    decision = AgentRouter().route(
        "添加新的商品训练图",
        has_attachments=True,
        preferred_agent="training",
    )

    assert decision.agent == "dataset"
    assert decision.method == "explicit_intent"


def test_embedding_is_consulted_but_cannot_override_dataset_edit(monkeypatch):
    observed = []
    semantic = RouteDecision.single("training", "embedding", 0.91, "test semantic candidate")
    monkeypatch.setattr(
        AgentRouter,
        "_embedding_route",
        lambda self, message: observed.append(message) or semantic,
    )

    decision = AgentRouter().route("向 mutation-smoke-v2 中添加新的商品")

    assert observed == ["向 mutation-smoke-v2 中添加新的商品"]
    assert decision.agent == "dataset"
    assert decision.method == "explicit_intent"


def test_embedding_is_primary_when_no_strong_intent(monkeypatch):
    semantic = RouteDecision.single("knowledge", "embedding", 0.81, "test semantic candidate")
    monkeypatch.setattr(AgentRouter, "_embedding_route", lambda self, message: semantic)

    assert AgentRouter().route("帮我梳理一下最近的经营资料") == semantic


def test_embedding_only_mode_skips_all_deterministic_routing(monkeypatch):
    semantic = RouteDecision.single("catalog", "embedding", 0.88, "test semantic candidate")
    monkeypatch.setattr(settings, "AGENT_ROUTING_MODE", "embedding_only")
    monkeypatch.setattr(AgentRouter, "_embedding_route", lambda self, message: semantic)

    decision = AgentRouter().route(
        "请检测这张图片并添加一个新商品",
        has_attachments=True,
        preferred_agent="dataset",
        active_workflow_agent="dataset",
    )

    assert decision == semantic


def test_embedding_only_mode_safely_falls_back_when_embedding_is_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_ROUTING_MODE", "embedding_only")
    monkeypatch.setattr(AgentRouter, "_embedding_route", lambda self, message: None)

    decision = AgentRouter().route("请检测这张图片", has_attachments=True)

    assert decision.agent == "knowledge"
    assert decision.method == "embedding_unavailable"


@pytest.mark.parametrize("message", ["你是什么工作的？", "什么是 loss？"])
def test_general_explanations_override_stale_domain_context(message):
    decision = AgentRouter().route(
        message,
        preferred_agent="training",
        active_workflow_agent="dataset",
    )

    assert decision.agent == "knowledge"
    assert decision.method == "general_knowledge"


def test_general_explanation_still_consults_embedding(monkeypatch):
    observed = []
    monkeypatch.setattr(
        AgentRouter,
        "_embedding_route",
        lambda self, message: observed.append(message)
        or RouteDecision.single("training", "embedding", 0.9, "test semantic candidate"),
    )

    decision = AgentRouter().route("什么是 loss？", preferred_agent="training")

    assert observed == ["什么是 loss？"]
    assert decision.agent == "knowledge"
    assert decision.method == "general_knowledge"


@pytest.mark.parametrize(
    ("message", "semantic_agent"),
    [
        ("Training agent 的主要职责是什么？", "training"),
        ("Catalog agent 的职责是什么？", "catalog"),
    ],
)
def test_agent_capability_questions_override_domain_embedding(
    monkeypatch, message, semantic_agent
):
    monkeypatch.setattr(
        AgentRouter,
        "_embedding_route",
        lambda self, text: RouteDecision.single(
            semantic_agent, "embedding", 0.91, "test semantic candidate"
        ),
    )

    decision = AgentRouter().route(message)

    assert decision.agent == "knowledge"
    assert decision.method == "general_knowledge"


def test_actual_training_status_stays_with_training_agent():
    decision = AgentRouter().route("查看这次训练任务的 loss 曲线")

    assert decision.agent == "training"
    assert decision.method == "explicit_intent"


def test_ambiguous_message_uses_embedding_route(monkeypatch):
    expected = RouteDecision.single("dataset", "embedding", 0.83, "test")
    monkeypatch.setattr(AgentRouter, "_embedding_route", lambda self, message: expected)

    assert AgentRouter().route("帮我处理一下新一批资料") == expected


def test_parallel_intent_routes_detection_and_knowledge():
    decision = AgentRouter().route(
        "检测这张商品图片并解释一下什么是 mAP",
        has_attachments=True,
    )

    assert decision.is_parallel
    assert "detection" in decision.agents
    assert "knowledge" in decision.agents
    assert decision.agent == "detection"


def test_dependent_price_query_routes_detection_and_catalog_pipeline():
    decision = AgentRouter().route(
        "识别这张图片里的商品并查询它们的价格",
        has_attachments=True,
    )

    assert decision.is_pipeline
    assert not decision.is_parallel
    assert decision.execution_mode == "pipeline"
    assert decision.agents == ["detection", "catalog"]


def test_dependent_price_query_with_them_routes_to_pipeline():
    decision = AgentRouter().route(
        "识别图片中的商品，并查询他们的价格",
        has_attachments=True,
    )

    assert decision.is_pipeline
    assert decision.execution_mode == "pipeline"
    assert decision.agents == ["detection", "catalog"]


def test_detect_in_image_phrase_triggers_explicit_detection():
    decision = AgentRouter().route(
        "识别图中的商品并告诉我什么是mAP",
        has_attachments=True,
    )

    assert "detection" in decision.agents
    assert "knowledge" in decision.agents
    assert decision.is_parallel


def test_independent_parallel_intent_routes_detection_and_catalog():
    decision = AgentRouter().route(
        "检测这张商品图片并查看当前价目表",
        has_attachments=True,
    )

    assert decision.is_parallel
    assert not decision.is_pipeline
    assert "detection" in decision.agents
    assert "catalog" in decision.agents


def test_pure_detection_intent_stays_single():
    decision = AgentRouter().route(
        "请检测这张图片",
        has_attachments=True,
    )

    assert not decision.is_parallel
    assert decision.agent == "detection"


def test_ambiguous_message_falls_back_to_knowledge(monkeypatch):
    monkeypatch.setattr(AgentRouter, "_embedding_route", lambda self, message: None)

    decision = AgentRouter().route("你好")

    assert decision.agent == "knowledge"
    assert decision.method == "fallback"


# ── LLM 路由 ──────────────────────────────────────────────


def test_parse_llm_decision_builds_pipeline_with_tasks():
    payload = (
        '{"agents": ["detection", "catalog"], "mode": "pipeline",'
        ' "tasks": {"detection": "识别图片中的商品", "catalog": "查询这些商品的价格"},'
        ' "reason": "查价依赖检测结果"}'
    )

    decision = AgentRouter._parse_llm_decision(payload, "识别图片中的商品并查询它们的价格")

    assert decision is not None
    assert decision.execution_mode == "pipeline"
    assert decision.is_pipeline
    assert decision.agents == ["detection", "catalog"]
    assert decision.task_for("catalog", "fallback") == "查询这些商品的价格"


def test_parse_llm_decision_rejects_invalid_payload():
    assert AgentRouter._parse_llm_decision("not json", "msg") is None
    assert AgentRouter._parse_llm_decision('{"agents": []}', "msg") is None
    assert AgentRouter._parse_llm_decision('{"agents": ["unknown"]}', "msg") is None


def test_parse_llm_decision_normalizes_mode_and_fills_missing_tasks():
    payload = '{"agents": ["detection", "knowledge"], "mode": "weird", "tasks": {"detection": "检测"}}'

    decision = AgentRouter._parse_llm_decision(payload, "检测图片并解释概念")

    assert decision is not None
    assert decision.execution_mode == "parallel"
    # 缺失的子任务用原始消息兜底，保证每个 Agent 都有输入。
    assert decision.task_for("knowledge", "") == "检测图片并解释概念"


def test_parse_llm_decision_forces_single_mode_for_one_agent():
    payload = '{"agents": ["knowledge"], "mode": "parallel", "tasks": {"knowledge": "解释"}}'

    decision = AgentRouter._parse_llm_decision(payload, "什么是 mAP")

    assert decision is not None
    assert decision.execution_mode == "single"
    assert not decision.is_parallel


@pytest.mark.asyncio
async def test_route_llm_returns_none_without_api_key(monkeypatch):
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "")

    assert await AgentRouter().route_llm("你好") is None


def test_deterministic_safety_defers_domain_intents_to_llm():
    """领域意图（含写操作）不再走第 1 关确定性规则，统一交给 LLM 路由拆分；
    route() 中的领域关键词仅作为 LLM 不可用时的降级兜底。"""
    router = AgentRouter()

    # 写操作、查询、多意图组合全部放行给 LLM。
    assert router.deterministic_safety("把可乐的价格改为 5 元") is None
    assert router.deterministic_safety("帮我创建新的数据集") is None
    assert router.deterministic_safety("查看所有数据集版本") is None
    assert router.deterministic_safety("查看训练任务情况") is None

    # 降级路径（LLM 不可用）仍能正确路由写操作与查询。
    assert router.route("把可乐的价格改为 5 元").agent == "catalog"
    assert router.route("帮我创建新的数据集").agent == "dataset"
    assert router.route("查看所有数据集版本").agent == "dataset"


def test_deterministic_safety_defers_attachment_detection_combo():
    router = AgentRouter()

    # 附件 + 检测/写操作组合都交给 LLM 决定 single/parallel/pipeline。
    assert (
        router.deterministic_safety("识别图片中的商品并查询它们的价格", has_attachments=True)
        is None
    )
    assert (
        router.deterministic_safety("把这个商品的价格改为 5 元", has_attachments=True)
        is None
    )
    assert (
        router.deterministic_safety("检测视频告知总数，查看当前的数据集情况", has_attachments=True)
        is None
    )
    assert (
        router.deterministic_safety("检测这个压缩包并查看训练任务情况", has_attachments=True)
        is None
    )


def test_deterministic_safety_defers_dataset_combo_to_llm():
    router = AgentRouter()

    # 三意图组合：检测 + 知识 + 数据集查询，任何单领域规则都不应截胡。
    assert (
        router.deterministic_safety(
            "检测图中商品，并告诉我mAP是什么，并查看所有数据集的使用状态",
            has_attachments=True,
        )
        is None
    )
    # 检测 + 添加样品组合同样交给 LLM 拆分。
    assert (
        router.deterministic_safety("检测这张图片并添加新商品样品", has_attachments=True)
        is None
    )
    # 纯数据集查询（无附件）也交给 LLM；降级路径才用关键词兜底。
    assert router.deterministic_safety("查看所有数据集版本", has_attachments=True) is None
    assert router.deterministic_safety("归档旧的数据集版本") is None
    assert router.route("查看所有数据集版本", has_attachments=True).agent == "dataset"
    assert router.route("归档旧的数据集版本").agent == "dataset"


@pytest.mark.parametrize("message", [
    "版本123多少钱", "版本12的售价", "版本42的训练费用多少钱", "版本7详情和咖啡单价",
    "版本21先查商品再改价格", "把版本21的牛奶改价", "查询两个版本咖啡的价格",
    "版本12中咖啡的单价？另请查数据集", "查看版本8的模型价格", "版本2按上次的单价",
])
def test_fast_read_leaves_complex_or_underspecified_requests_to_planner(message):
    assert AgentRouter.fast_read(message) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("message,agent", [
    ("查版本 27 的瓶装水单价", "catalog"), ("请查看数据集#501的详情", "dataset"),
])
async def test_scoped_read_skips_only_fresh_planning(monkeypatch, message, agent):
    from unittest.mock import AsyncMock
    from app.agent.orchestrator import MultiAgentOrchestrator

    o = MultiAgentOrchestrator(user_id=1, scene_id=1, session_uuid="test")
    planner = AsyncMock(return_value=RouteDecision.single(agent, "llm", 1.0, "test"))
    monkeypatch.setattr(o.router, "route_llm", planner)
    direct = await o.aroute(message)
    assert direct.method == "fast_read" and direct.agents == [agent]
    planner.assert_not_awaited()
    for kw in (dict(preferred_agent="catalog"), dict(active_workflow_agent="training"), dict(has_attachments=True)):
        assert (await o.aroute(message, **kw)).method == "llm"
    monkeypatch.setattr(settings, "AGENT_ROUTING_MODE", "embedding_only")
    assert (await o.aroute(message)).method != "fast_read"


@pytest.mark.parametrize("message", [
    "沿用它。黑芝麻糊只取这个编号对应的商品名和价格，不看同名项。",
    "给我豆浆的类别名及零售单价",
    "沿用刚才的版本，输出巧克力的 class_name 和售价",
    "只需苹果的商品名称与现价",
])
def test_price_fields_are_not_sample_inputs(message):
    router = AgentRouter()
    for active in (None, "dataset"):
        context = dict(preferred_agent="dataset", active_workflow_agent=active)
        assert router.deterministic_safety(message, **context) is None
        assert router.route(message, **context).agent == "catalog"


@pytest.mark.parametrize("message", [
    "商品名称：柠檬片，类别英文名 lemon，单价 8.5 元",
    "train_existing，商品名苹果，价格3元",
    "类别名：果汁，class_name: juice",
    "商品名是青梅干",
])
def test_sample_values_preserve_dataset_workflow(message):
    context = dict(preferred_agent="dataset", active_workflow_agent="dataset")
    decision = AgentRouter().deterministic_safety(message, **context)
    assert decision and decision.agent == "dataset"


def test_previous_dataset_alone_cannot_start_sample_form():
    assert AgentRouter().deterministic_safety("只展示商品名", preferred_agent="dataset") is None


def test_retain_fields_after_lookup_is_read_only():
    router = AgentRouter()
    query = "按更正后的那一版，雪梨膏这一项仅保留价格及商品名。"
    decide = router.deterministic_safety
    assert decide(query, preferred_agent="dataset").agent == "catalog"
    assert not decide(query, preferred_agent="dataset", has_attachments=True)
    assert not decide(query, preferred_agent="dataset", active_workflow_agent="dataset")
    for message in (
        "删除其它字段，仅保留价格及商品名",
        "先改价再只保留商品名和价格",
        "冻结数据集并仅保留价格及商品名",
        "添加样品，只保留商品名和价格",
        "查询训练进度，另外只保留商品名和价格",
        "仅保留价格及商品名，再核对版本",
    ):
        result = decide(message, preferred_agent="dataset")
        assert result is None or result.agent != "catalog"


def test_three_price_fields_are_not_sample_assignments():
    decide = AgentRouter().deterministic_safety
    text = "给我这批商品的商品名、类别英文名和金额，不要其他列。"
    assert decide(text, preferred_agent="dataset").agent == "catalog"
    for prefix in ("先添加样品，", "先改价，", "查询训练进度，"):
        result = decide(prefix + text, preferred_agent="dataset")
        assert result is None or result.agent != "catalog"
