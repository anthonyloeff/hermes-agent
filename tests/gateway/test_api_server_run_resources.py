"""``/v1/runs`` releases the per-request agent's LLM clients (Anthony-local; port of 6d91a52fc2).

Runs builds a fresh, uncached ``AIAgent`` per request. Its memory manager is parked by
``ApiServerMemorySessions`` (upstream continuity), but its LLM clients must be released when the
run ends or they leak for the gateway's life.
"""

from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from tests.waiting import async_wait_until

AUTH = {"Authorization": "Bearer sk-secret"}


@pytest.fixture
def adapter():
    return APIServerAdapter(PlatformConfig(enabled=True, extra={"key": "sk-secret"}))


def _app(adapter):
    app = web.Application()
    app["api_server_adapter"] = adapter
    app.router.add_post("/v1/runs", adapter._handle_runs)
    return app


def _agent(result):
    agent = MagicMock()
    agent.session_id = "sess-resources"
    agent._memory_manager = None
    agent.session_prompt_tokens = 0
    agent.session_completion_tokens = 0
    agent.session_total_tokens = 0
    if isinstance(result, Exception):
        agent.run_conversation.side_effect = result
    else:
        agent.run_conversation.return_value = result
    return agent


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [{"final_response": "done"}, RuntimeError("boom")])
async def test_finished_run_releases_agent_clients_but_keeps_session(adapter, result):
    agent = _agent(result)
    async with TestClient(TestServer(_app(adapter))) as cli:
        with patch.object(adapter, "_create_agent", return_value=agent):
            resp = await cli.post("/v1/runs", json={"input": "hello"}, headers=AUTH)
            assert resp.status == 202
            run_id = (await resp.json())["run_id"]
            await async_wait_until(lambda: run_id not in adapter._active_run_tasks, timeout=5)

    agent.release_clients.assert_called_once_with()
    # Session-ending teardown would kill memory continuity and session tool state.
    agent.close.assert_not_called()
    agent.shutdown_memory_provider.assert_not_called()


@pytest.mark.asyncio
async def test_the_parked_memory_manager_survives_the_client_release(adapter):
    # Codex review of anthony/v0.23.6: release_clients() soft-releases the agent's memory manager,
    # and that manager was just parked for the next request of the session.
    agent = _agent({"final_response": "done"})
    manager = MagicMock()

    def converse(**_kwargs):
        agent._memory_manager = manager  # built during the turn, as the real agent does
        return {"final_response": "done"}

    agent.run_conversation.side_effect = converse

    def release_like_v0236():
        if agent._memory_manager is not None:
            agent._memory_manager.release_soft()

    agent.release_clients.side_effect = release_like_v0236
    # Fixed bounds: the default reads gateway config through the bootstrap.
    adapter._memory_sessions._bounds = lambda: (8, 3600.0)
    async with TestClient(TestServer(_app(adapter))) as cli:
        with patch.object(adapter, "_create_agent", return_value=agent):
            resp = await cli.post("/v1/runs", json={"input": "hello"}, headers=AUTH)
            assert resp.status == 202
            run_id = (await resp.json())["run_id"]
            await async_wait_until(lambda: run_id not in adapter._active_run_tasks, timeout=5)

    agent.release_clients.assert_called_once_with()
    manager.release_soft.assert_not_called()
    assert any(entry[0] is manager for entry in adapter._memory_sessions._entries.values()), "still parked for the next request"


@pytest.mark.asyncio
async def test_an_unparked_memory_manager_is_still_released(adapter):
    agent = _agent({"final_response": "done"})
    agent.session_id = ""
    manager = MagicMock()

    def converse(**_kwargs):
        agent._memory_manager = manager
        return {"final_response": "done"}

    agent.run_conversation.side_effect = converse
    agent.release_clients.side_effect = lambda: agent._memory_manager and agent._memory_manager.release_soft()
    adapter._memory_sessions._bounds = lambda: (8, 3600.0)
    async with TestClient(TestServer(_app(adapter))) as cli:
        with patch.object(adapter, "_create_agent", return_value=agent):
            resp = await cli.post("/v1/runs", json={"input": "hello"}, headers=AUTH)
            run_id = (await resp.json())["run_id"]
            await async_wait_until(lambda: run_id not in adapter._active_run_tasks, timeout=5)
    manager.release_soft.assert_called_once_with()
