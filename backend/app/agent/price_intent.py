"""Resolve explicit withdrawals against scoped, persisted price cards only."""
import json
import re

from app.agent.tools.interaction_tools import build_interaction_tools

from app.entity.db_models import AgentPendingOperation
from app.services.agent_confirmation_service import AgentConfirmationError, agent_confirmation_service


def price_form_target(message: str) -> dict | None:
    """Only shortcut a standalone, explicitly requested blank price form."""
    if not (re.search("表单|填单界面", message) and
            re.search("改价|调价|修改价格|修改售价|新价|目标单价|改.{0,24}价格", message)):
        return None
    if re.search("不|别|禁止|无需|勿|什么|如何|怎么|为什么|是否|能否|解释|示例|查|读取|核对|现价|原价|先看|再看|以及|顺便|帮助|指南|"
                 "撤|取消|预览|确认|改为|改成|调到|调至|元|角|执行|提交|清除|删除|冻结|训练|检测|同时|另|也要|一起|并且|样品|冲突|未选|如果|假如|块|¥|￥|批量", message):
        return None
    version = re.search(r"(?:数据集(?:版本)?|版本)\s*(?:号|ID|编号)?\s*[:：#]?\s*([1-9]\d{0,8})(?![\w.-])",
                        message, re.I | re.ASCII)
    product = re.search(r"(?:商品|货品)\s*(?:ID|编号)?\s*[:：#]?\s*([1-9]\d{0,8})(?![\w.-])", message,
                        re.I | re.ASCII) or re.search(r"(?<![\d.-])([1-9]\d{0,8})号(?:商品|货品)?", message)
    if not version or not product or version.start(1) == product.start(1) or len(re.findall(r"\d+", message)) != 2:
        return None
    return {"dataset_version_id": int(version[1]), "product_id": int(product[1])}


def needs_price_choice(message: str) -> bool:
    return bool(re.search("改价|调价|改为|调至|改成|调到|(?:价格|单价).{0,4}(?:改|设|调整)", message) and re.search(
        r"冲突|未定|待选|没定|尚未选|还没选|不确定|没说用哪|暂未明确|未确定|待确认版本|"
        r"都不能优先|先澄清|先问我|先向我核对|让我.{0,12}选|还没有选|下一轮选择|"
        r"尚未决定|未指定|拿不准|没选好|尚未确定|还没决定|待选择|尚未明确|待我选|版本没选|版本未选", message
    ))


async def price_choice_form(message: str):
    # Never use a price or an ID from a read result as a write default.
    prices = re.findall(r"(?:改价|调价|调至|改为|目标价|目标价格|目标金额|金额)(?:为|到|至|是)?\s*(\d+(?:\.\d{1,2})?)\s*元", message)
    defaults = {"unit_price": float(prices[0])} if len(prices) == 1 else {}
    tool, = build_interaction_tools("catalog", choose_version=True)
    return json.loads(await tool.ainvoke({"purpose": "catalog.update_price", "known_values": defaults}))


def withdrawal(message: str) -> bool:
    if re.search(r"订单|训练|标注|归档|删除草稿|样品|派生|冻结", message) and not re.search("改价|调价", message):
        return False
    if re.search(r"不要(?:撤|取消|作废)|不(?:用|必|要)取消|保留(?:原|旧|上)|如何|怎么|能否|是否|假如|如果", message):
        return False
    return bool(re.search(
        r"(?:撤回|撤销|取消|作废|不要执行|停止执行)(?:掉)?(?:上一?张|上次|上一笔|刚才|原卡|原请求|旧|前一|先前|之前|这张|版本?\s*\d|\d)|"
        r"(?:上一?张|刚才|原来|旧|之前|先前)(?:的)?(?:卡片?|预览卡?|操作|请求|报价|改价|那笔).{0,3}(?:作废|撤销|撤回|取消|不要了)|"
        r"(?:改价对象|改价版本)(?:由\d+)?(?:改为|换为|换成|改成|更正为)", message
    ))


def withdraw_price_card(db, session, message):
    """Return only backend-verified status. Do not guess between parallel cards."""
    if not withdrawal(message):
        return None

    last = next((m for m in reversed(session.messages) if m.role == "assistant"), None)
    meta = (last.tool_calls or {}) if last else {}
    previous = meta.get("confirmations") or [meta.get("confirmation") or {}]
    keys = {c.get("operation_uuid") for c in previous if c.get("action") == "catalog.update_price"}
    query = db.query(AgentPendingOperation).filter_by(
        session_uuid=session.session_uuid, user_id=session.user_id, action="catalog.update_price",
    )
    explicit = re.search(r"(?:取消|撤回|撤销|作废)(?:版本|编号)?\s*(\d+)", message)
    if explicit:
        candidates = [op for op in query.filter_by(status="pending").all()
                      if op.parameters.get("dataset_version_id") == int(explicit[1])]
    else:
        candidates = query.filter(AgentPendingOperation.operation_uuid.in_(keys)).all()
    if not candidates and not keys and not re.search("价|卡|预览", message):
        return None
    if len(candidates) != 1:
        return False, "未能唯一定位旧改价卡，未撤销任何操作。请核对待确认列表并指定旧版本和商品。"
    op = candidates[0]
    label = f"版本 {op.parameters['dataset_version_id']}、商品 ID {op.parameters['product_id']}"
    try:
        agent_confirmation_service.cancel(db, operation_uuid=op.operation_uuid, user_id=session.user_id, username=None)
    except AgentConfirmationError as exc:
        if exc.code != "conflict":
            raise
        db.refresh(op)
    if op.status == "cancelled":
        return True, f"{label} 的旧改价卡已取消，不能再确认。"
    return False, f"{label} 的旧卡状态为 {op.status}，本次未撤销。请核对实际价格。"
