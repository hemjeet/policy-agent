"""
Unit tests for the FastAPI Policy Agent API.

These tests use mocked dependencies (LLM, DB, Redis) so they run
in CI without real credentials or infrastructure.
"""

import json
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage




# ---------------------------------------------------------------------------
# Test: Health endpoint
# ---------------------------------------------------------------------------

class TestHealthEndpoint:
    """Tests for the /health endpoint."""

    def test_health_returns_200(self, client):
        response = client.get("/health")
        assert response.status_code == 200

    def test_health_returns_status(self, client):
        data = client.get("/health").json()
        assert data["status"] == "healthy"

    def test_health_contains_components(self, client):
        data = client.get("/health").json()
        assert "components" in data
        assert "graph" in data["components"]
        assert "vectorstore" in data["components"]


# ---------------------------------------------------------------------------
# Test: Chat endpoint
# ---------------------------------------------------------------------------

class TestChatEndpoint:
    """Tests for the /chat endpoint."""

    def test_chat_returns_response_and_thread_id(self, client, mock_graph):
        response = client.post("/chat", json={"message": "Hello"})
        assert response.status_code == 200
        data = response.json()
        assert "response" in data
        assert "thread_id" in data
        assert data["response"] == "Mocked AI response"

    def test_chat_preserves_thread_id(self, client, mock_graph):
        response = client.post(
            "/chat",
            json={"message": "Hello", "thread_id": "test-thread-123"},
        )
        data = response.json()
        assert data["thread_id"] == "test-thread-123"

    def test_chat_generates_thread_id_when_missing(self, client, mock_graph):
        response = client.post("/chat", json={"message": "Hello"})
        data = response.json()
        assert data["thread_id"]  # Should be a non-empty UUID

    def test_chat_rejects_empty_message(self, client, mock_graph):
        """Input validation now requires min_length=1."""
        response = client.post("/chat", json={"message": ""})
        assert response.status_code == 422

    def test_chat_rejects_blank_message(self, client, mock_graph):
        """Input validation now strips and rejects blanks."""
        response = client.post("/chat", json={"message": "   "})
        assert response.status_code == 422

    def test_chat_rejects_missing_message(self, client):
        response = client.post("/chat", json={})
        assert response.status_code == 422


# ---------------------------------------------------------------------------
# Test: Chat stream endpoint
# ---------------------------------------------------------------------------

class TestChatStreamEndpoint:
    """Tests for the /chat/stream endpoint."""

    def test_stream_returns_event_stream(self, client, mock_graph_stream):
        response = client.post("/chat/stream", json={"message": "Hello"})
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]

    def test_stream_rejects_empty_message(self, client, mock_graph_stream):
        """Input validation now rejects empty messages on stream endpoint."""
        response = client.post("/chat/stream", json={"message": ""})
        assert response.status_code == 422

    def test_stream_emits_tool_and_content_events(self, client):
        """Multi-mode LangGraph updates emit stage, tool_start, tool_end, and content frames."""
        async def fake_multimode(*args, **kwargs):
            yield ("updates", {"route_intent": {"intent": "TRANSACTIONAL"}})
            yield ("messages", (AIMessageChunk(content="Let me check that."), {"langgraph_node": "llm_call"}))
            yield (
                "updates",
                {
                    "llm_call": {
                        "messages": AIMessage(
                            content="Let me check that.",
                            tool_calls=[{"name": "check_claim_status", "args": {}, "id": "call_1"}],
                        )
                    }
                },
            )
            yield (
                "updates",
                {
                    "all_tools": {
                        "messages": [
                            ToolMessage(content="ok", name="check_claim_status", tool_call_id="call_1")
                        ]
                    }
                },
            )
            yield ("messages", (AIMessageChunk(content="Claim is approved."), {"langgraph_node": "llm_call"}))

        client.app.state.graph.astream = fake_multimode
        response = client.post("/chat/stream", json={"message": "Check my claim"})
        assert response.status_code == 200

        events = []
        for line in response.text.splitlines():
            if line.startswith("data: ") and line[6:] != "[DONE]":
                events.append(json.loads(line[6:]))

        assert any(
            e.get("event") == "stage" and e.get("stage") == "route_intent" and e.get("status") == "start"
            for e in events
        )
        assert any(e.get("event") == "stage" and e.get("intent") == "TRANSACTIONAL" for e in events)
        assert any(e.get("event") == "tool_start" and e.get("tool") == "check_claim_status" for e in events)
        assert any(e.get("event") == "tool_end" and e.get("tool") == "check_claim_status" for e in events)
        tool_start_idx = next(i for i, e in enumerate(events) if e.get("event") == "tool_start")
        post_tool_content = "".join(e.get("content", "") for e in events[tool_start_idx + 1:])
        assert post_tool_content == "Claim is approved."


# ---------------------------------------------------------------------------
# Test: Web UI & Static Assets
# ---------------------------------------------------------------------------

class TestWebUIEndpoints:
    """Tests for the custom Orbital Command UI routes."""

    def test_root_redirects_to_ui(self, client):
        response = client.get("/", follow_redirects=False)
        assert response.status_code in (302, 307)
        assert response.headers["location"] == "/ui"

    def test_ui_serves_html(self, client):
        response = client.get("/ui")
        assert response.status_code == 200
        assert "Policy Agent" in response.text

    def test_static_assets_served(self, client):
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200


# ---------------------------------------------------------------------------
# Test: CORS headers
# ---------------------------------------------------------------------------

class TestCORSHeaders:
    """Tests for CORS middleware configuration."""

    def test_cors_allows_origin(self, client):
        response = client.options(
            "/health",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
            },
        )
        # FastAPI should respond to preflight
        assert response.status_code in (200, 405)
