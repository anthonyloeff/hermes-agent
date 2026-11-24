"""The PWA answers a run's clarify prompt, so the API server toolset keeps the clarify tool."""
from tools.toolsets import resolve_toolset


def test_api_server_toolset_offers_clarify():
    tools = set(resolve_toolset("hermes-api-server"))
    assert "clarify" in tools
    assert "send_message" not in tools
    assert "text_to_speech" not in tools
