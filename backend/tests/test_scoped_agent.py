import pytest

from app.agent.scoped_agent import ScopedToolAgent


class _FakeExecutor:
    async def astream_events(self, payload, version):
        yield {
            "event": "on_tool_end",
            "name": "prepare_add_samples_handoff",
            "data": {
                "output": (
                    '{"handoff_uuid":"handoff-1","page_url":"/datasets?handoff_id=handoff-1",'
                    '"status":"ready_for_handoff","context":{"dataset_id":7}}'
                )
            },
        }


class _FakeConfirmationExecutor:
    async def astream_events(self, payload, version):
        yield {
            "event": "on_tool_end",
            "name": "preview_update_product_price",
            "data": {
                "output": (
                    '{"operation_uuid":"operation-1","status":"pending","risk_level":"R2",'
                    '"confirmation_token":"secret-token","impact":{"title":"更新商品价格"}}'
                )
            },
        }


class _FakeInputFormExecutor:
    async def astream_events(self, payload, version):
        yield {
            "event": "on_tool_end",
            "name": "request_user_input_form",
            "data": {
                "output": (
                    '{"form_type":"dynamic_parameters","form_id":"form-1",'
                    '"agent":"training","title":"补充训练参数",'
                    '"fields":[{"name":"epochs","label":"训练轮数","type":"integer"}]}'
                )
            },
        }


@pytest.mark.asyncio
async def test_dataset_handoff_tool_emits_structured_event():
    agent = ScopedToolAgent.__new__(ScopedToolAgent)
    agent.name = "dataset"
    agent.executor = _FakeExecutor()

    events = [event async for event in agent.stream("继续")]

    handoff = next(event for event in events if event["type"] == "handoff_required")
    assert handoff["agent"] == "dataset"
    assert handoff["handoff_id"] == "handoff-1"
    assert handoff["page_url"].endswith("handoff-1")
    assert handoff["context"]["dataset_id"] == 7


@pytest.mark.asyncio
async def test_preview_tool_emits_confirmation_required_event():
    agent = ScopedToolAgent.__new__(ScopedToolAgent)
    agent.name = "catalog"
    agent.executor = _FakeConfirmationExecutor()

    events = [event async for event in agent.stream("把价格改为 4.2")]

    confirmation = next(
        event for event in events if event["type"] == "confirmation_required"
    )
    assert confirmation["agent"] == "catalog"
    assert confirmation["operation"]["operation_uuid"] == "operation-1"
    assert confirmation["operation"]["confirmation_token"] == "secret-token"


@pytest.mark.asyncio
async def test_shared_form_tool_emits_structured_input_form_event():
    agent = ScopedToolAgent.__new__(ScopedToolAgent)
    agent.name = "training"
    agent.executor = _FakeInputFormExecutor()

    events = [event async for event in agent.stream("启动训练")]

    form_event = next(event for event in events if event["type"] == "input_form")
    assert form_event["agent"] == "training"
    assert form_event["form"]["form_type"] == "dynamic_parameters"
    assert form_event["form"]["form_id"] == "form-1"


@pytest.mark.asyncio
async def test_dataset_form_recovery_in_tool_loop(monkeypatch):
    import json
    from langchain_core.messages import AIMessageChunk, ToolMessage
    from langchain_core.outputs import ChatGenerationChunk
    from langchain_openai import ChatOpenAI

    from app.agent.tools.interaction_tools import build_interaction_tools
    from app.config.settings import settings

    async def respond(self, messages, **kwargs):
        results = [json.loads(m.content) for m in messages if isinstance(m, ToolMessage)]
        if len(results) == 2:
            assert results[-1]["form_type"] == "dynamic_parameters"
            yield ChatGenerationChunk(message=AIMessageChunk(content="请填写样品信息"))
            return
        args = {"purpose": "dataset.add_samples"}
        if not results:
            args["option_overrides"] = {"dataset_id": [{"label": "门店", "value": 81}]}
        else:
            assert "known_values" in results[0]["error"]
            args["known_values"] = {"dataset_id": 81}
        yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[
            {"name": "request_user_input_form", "args": json.dumps(args), "id": f"call_{len(results)}", "index": 0}
        ]))

    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "offline")
    monkeypatch.setattr(settings, "DEEPSEEK_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(ChatOpenAI, "_astream", respond)
    agent = ScopedToolAgent(name="dataset", system_prompt="补录样品", tools=build_interaction_tools("dataset"))
    events = [e async for e in agent.stream("给门店草稿81添加样品")]
    form, = [e["form"] for e in events if e["type"] == "input_form"]
    assert form["known_values"] == {"dataset_id": 81}
    assert [e["content"] for e in events if e["type"] == "text_chunk"] == ["请填写样品信息"]
