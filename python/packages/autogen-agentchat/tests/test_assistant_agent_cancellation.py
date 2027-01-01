import asyncio
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock

import pytest
from autogen_agentchat.agents import AssistantAgent
from autogen_agentchat.messages import TextMessage, ToolCallSummaryMessage
from autogen_core import CancellationToken, FunctionCall
from autogen_core.models import CreateResult, ModelFamily, RequestUsage
from autogen_core.tools import BaseTool, FunctionTool, StaticStreamWorkbench


def _make_mock_model_client(calls: List[FunctionCall]) -> MagicMock:
    model_client = MagicMock()
    model_client.model_info = {
        "function_calling": True,
        "vision": False,
        "json_output": False,
        "family": ModelFamily.GPT_4O,
        "structured_output": False,
    }
    model_client.create = AsyncMock(
        return_value=CreateResult(
            finish_reason="function_calls",
            content=calls,
            usage=RequestUsage(prompt_tokens=1, completion_tokens=1),
            cached=False,
        )
    )
    return model_client


@pytest.mark.asyncio
async def test_on_messages_raises_cancelled_error_when_tool_cancelled() -> None:
    """Cancelling the token during a blocked FunctionTool must raise CancelledError."""
    started = asyncio.Event()
    never = asyncio.Event()

    async def blocked_tool() -> str:
        started.set()
        await never.wait()
        return "done"

    agent = AssistantAgent(
        name="test_agent",
        model_client=_make_mock_model_client([FunctionCall(id="1", arguments="{}", name="blocked_tool")]),
        tools=[FunctionTool(blocked_tool, description="blocks until cancelled")],
    )
    token = CancellationToken()

    task = asyncio.create_task(
        asyncio.wait_for(
            agent.on_messages([TextMessage(content="run", source="user")], token),
            timeout=2.0,
        )
    )
    await started.wait()
    token.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_on_messages_stream_raises_cancelled_error_without_hanging() -> None:
    """Cancelling the token during streaming tool execution must terminate the stream with CancelledError."""
    started = asyncio.Event()
    never = asyncio.Event()

    async def blocked_tool() -> str:
        started.set()
        await never.wait()
        return "done"

    tools: List[BaseTool[Any, Any]] = [FunctionTool(blocked_tool, description="blocks until cancelled")]
    agent = AssistantAgent(
        name="test_agent",
        model_client=_make_mock_model_client([FunctionCall(id="1", arguments="{}", name="blocked_tool")]),
        workbench=[StaticStreamWorkbench(tools=tools)],
    )
    token = CancellationToken()

    async def consume() -> None:
        async for _ in agent.on_messages_stream([TextMessage(content="run", source="user")], token):
            pass

    task = asyncio.create_task(asyncio.wait_for(consume(), timeout=2.0))
    await started.wait()
    token.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_direct_cancelled_error_from_workbench_propagates() -> None:
    """A CancelledError raised by a workbench must propagate even if the token is not cancelled."""
    workbench = MagicMock()
    workbench.list_tools = AsyncMock(return_value=[{"name": "tool", "description": "test tool"}])
    workbench.call_tool = AsyncMock(side_effect=asyncio.CancelledError("cancelled directly"))

    agent = AssistantAgent(
        name="test_agent",
        model_client=_make_mock_model_client([FunctionCall(id="1", arguments="{}", name="tool")]),
        workbench=[workbench],
    )

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            agent.on_messages([TextMessage(content="run", source="user")], CancellationToken()),
            timeout=2.0,
        )


@pytest.mark.asyncio
async def test_non_exception_base_exception_propagates() -> None:
    """Non-Exception BaseExceptions must propagate instead of becoming tool error results."""

    class CustomBaseError(BaseException):
        pass

    async def raises_base() -> str:
        raise CustomBaseError("fatal")

    agent = AssistantAgent(
        name="test_agent",
        model_client=_make_mock_model_client([FunctionCall(id="1", arguments="{}", name="raises_base")]),
        tools=[FunctionTool(raises_base, description="raises BaseException")],
    )

    with pytest.raises(CustomBaseError, match="fatal"):
        await agent.on_messages([TextMessage(content="run", source="user")], CancellationToken())


@pytest.mark.asyncio
async def test_parallel_tool_cancellation_wins_over_ordinary_error() -> None:
    """When one parallel tool fails with Exception and another is cancelled, CancelledError propagates."""
    started = asyncio.Event()
    never = asyncio.Event()

    async def fail_tool() -> str:
        raise RuntimeError("ordinary failure")

    async def blocked_tool() -> str:
        started.set()
        await never.wait()
        return "done"

    agent = AssistantAgent(
        name="test_agent",
        model_client=_make_mock_model_client(
            [
                FunctionCall(id="1", arguments="{}", name="fail_tool"),
                FunctionCall(id="2", arguments="{}", name="blocked_tool"),
            ]
        ),
        tools=[
            FunctionTool(fail_tool, description="raises RuntimeError"),
            FunctionTool(blocked_tool, description="blocks until cancelled"),
        ],
    )
    token = CancellationToken()

    task = asyncio.create_task(
        asyncio.wait_for(
            agent.on_messages([TextMessage(content="run", source="user")], token),
            timeout=2.0,
        )
    )
    await started.wait()
    token.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_parallel_tool_ordinary_exception_normalized() -> None:
    """Ordinary Exceptions in parallel tool calls are normalized to error results without aborting siblings."""
    workbench = MagicMock()
    workbench.list_tools = AsyncMock(
        return_value=[
            {"name": "ok_tool", "description": "succeeds"},
            {"name": "fail_tool", "description": "fails"},
        ]
    )

    async def fake_call_tool(
        name: str,
        arguments: Any,
        cancellation_token: CancellationToken,
        call_id: str,
    ) -> Any:
        if name == "fail_tool":
            raise RuntimeError("ordinary failure")
        mock_result = MagicMock()
        mock_result.to_text.return_value = "ok"
        mock_result.is_error = False
        return mock_result

    workbench.call_tool = AsyncMock(side_effect=fake_call_tool)

    agent = AssistantAgent(
        name="test_agent",
        model_client=_make_mock_model_client(
            [
                FunctionCall(id="1", arguments="{}", name="ok_tool"),
                FunctionCall(id="2", arguments="{}", name="fail_tool"),
            ]
        ),
        workbench=[workbench],
    )

    response = await agent.on_messages([TextMessage(content="run", source="user")], CancellationToken())
    assert isinstance(response.chat_message, ToolCallSummaryMessage)
    assert [(r.name, r.is_error, r.content) for r in response.chat_message.results] == [
        ("ok_tool", False, "ok"),
        ("fail_tool", True, "Error: ordinary failure"),
    ]
