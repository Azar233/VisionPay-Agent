"""Deterministic model responses for exercising the real LangChain tool loop."""

import json
import re

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk


async def router(self, messages, **kwargs):
    question = messages[-1].content.split("用户消息：")[-1]
    mode = "single"
    agents = ["catalog"]
    if "数据集" in question and "可乐" not in question:
        agents = ["dataset"]
    elif "数据集" in question and any(k in question for k in ("版本号", "详情", "先核验", "什么版本")):
        agents = ["dataset", "catalog"]
        mode = "pipeline" if "先" in question or "再" in question or "后" in question else "parallel"
    return AIMessage(content=json.dumps({"agents": agents, "mode": mode}))


async def stream(self, messages, **kwargs):
    names = {tool["function"]["name"] for tool in kwargs.get("tools", [])}
    last = messages[-1]
    if not names:  # Supervisor
        drafts = re.findall(r"的回复草稿\]\n([^\n]+)", last.content)
        reply = "数据集查询失败，已停止。" if "评测故障" in last.content else "，".join(drafts)
    elif isinstance(last, ToolMessage):
        result = json.loads(last.content)
        if last.tool_call_id == "call_list_product_prices":
            reply = f"可乐{result['items'][0]['unit_price']}元"
        elif last.tool_call_id == "call_get_dataset_version_detail":
            reply = f"版本 {result['version']}"
        else:
            reply = "请核对信息。"
    else:
        question = last.content
        history = " ".join(m.content for m in messages if m.type == "human")
        ids = re.findall(r"(?:数据集|版本)(\d+)|(\d+)号数据集", history)
        dataset = int("".join(ids[-1]))
        if "get_dataset_version_detail" in names:
            name, args = "get_dataset_version_detail", {"dataset_id": dataset}
        elif "表单" in question:
            name, args = "request_user_input_form", {"purpose": "catalog.update_price"}
        elif "改为" in question:
            price = float(re.search(r"改为([\d.]+)元", question)[1])
            name = "preview_update_product_price"
            args = {"dataset_version_id": dataset, "product_id": 1, "unit_price": price}
        else:
            name, args = "list_product_prices", {"dataset_version_id": dataset}
        yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[
            {"name": name, "args": json.dumps(args), "id": "call_" + name, "index": 0}
        ]))
        return
    yield ChatGenerationChunk(message=AIMessageChunk(content=reply))
