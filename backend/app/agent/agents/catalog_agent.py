"""Product catalog and price specialist."""

from app.agent.prompts import CATALOG_PROMPT
from app.agent.scoped_agent import ScopedToolAgent
from app.agent.tools import build_catalog_tools, build_interaction_tools, build_knowledge_tools


class CatalogAgent(ScopedToolAgent):
    def __init__(self, *, user_id: int, session_uuid: str, read_version: int | None = None,
                 choose_version: bool = False) -> None:
        scope = (f"\n本轮只查询数据集版本 {read_version}，调用 list_product_prices 时显式传入该 ID。"
                 if read_version is not None else "")
        tools = build_catalog_tools(user_id, session_uuid, read_version=read_version)
        if choose_version:
            scope += "\n改价版本未确定。先完成独立的只读请求，再用 catalog.update_price 表单让用户选择版本，不预填版本或商品 ID。"
            tools = [tool for tool in tools if not tool.name.startswith("preview_")]
        super().__init__(
            name="catalog",
            system_prompt=CATALOG_PROMPT + scope,
            tools=tools + build_interaction_tools("catalog", choose_version=choose_version)
            + build_knowledge_tools(user_id, session_uuid),
        )
