"""Tests for the access-token gate that sits in front of the HTTP endpoint."""

import anyio
import pytest

from voice_crossword_mcp.server import PLAYER_HEADER, PlayerGate, load_tokens

MOM = "m" * 24
TESTER = "t" * 24


class Recorder:
    """Stands in for the MCP app: remembers the request it was handed."""

    def __init__(self) -> None:
        self.scope = None

    async def __call__(self, scope, receive, send) -> None:
        self.scope = scope
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def call(gate: PlayerGate, path: str, headers: dict[str, str] | None = None) -> int:
    sent = []

    async def go() -> None:
        async def send(message) -> None:
            sent.append(message)

        async def receive():
            return {"type": "http.request", "body": b""}

        scope = {"type": "http", "path": path, "raw_path": path.encode(),
                 "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]}
        await gate(scope, receive, send)

    anyio.run(go)
    return sent[0]["status"]


def player_seen(app: Recorder) -> str | None:
    values = [v.decode() for k, v in app.scope["headers"] if k == PLAYER_HEADER.encode()]
    assert len(values) <= 1
    return values[0] if values else None


@pytest.fixture
def gated():
    app = Recorder()
    return app, PlayerGate(app, load_tokens(f"mom={MOM}, tester={TESTER}"), "/mcp")


def test_token_in_url_names_the_player_and_is_stripped_from_the_path(gated):
    app, gate = gated
    assert call(gate, f"/mcp/{MOM}") == 200
    assert player_seen(app) == "mom" and app.scope["path"] == "/mcp"


def test_bearer_token_names_the_player(gated):
    app, gate = gated
    assert call(gate, "/mcp", {"Authorization": f"Bearer {TESTER}"}) == 200
    assert player_seen(app) == "tester"


@pytest.mark.parametrize("path, headers", [
    ("/mcp", None),
    ("/mcp/", None),
    ("/mcp/" + "x" * 24, None),
    ("/mcp", {"Authorization": "Bearer " + "x" * 24}),
    ("/mcp", {"Authorization": f"Basic {MOM}"}),
    ("/mcp", {PLAYER_HEADER: "mom"}),
])
def test_requests_without_a_valid_token_are_refused(gated, path, headers):
    app, gate = gated
    assert call(gate, path, headers) == 401
    assert app.scope is None  # the MCP app never saw the request


def test_a_client_cannot_choose_its_own_player(gated):
    app, gate = gated
    assert call(gate, f"/mcp/{TESTER}", {PLAYER_HEADER: "mom"}) == 200
    assert player_seen(app) == "tester"


def test_other_routes_pass_through_without_a_player(gated):
    app, gate = gated
    assert call(gate, "/health", {PLAYER_HEADER: "mom"}) == 200
    assert player_seen(app) is None and app.scope["path"] == "/health"


def test_without_tokens_everyone_is_the_local_player():
    app = Recorder()
    assert call(PlayerGate(app, {}, "/mcp"), "/mcp", {PLAYER_HEADER: "someone-else"}) == 200
    assert player_seen(app) == "default"


@pytest.mark.parametrize("spec", [
    "mom=short", "default=" + MOM, "Bad Name=" + MOM, f"a={MOM},b={MOM}", "mom=" + "!" * 24,
])
def test_weak_or_malformed_token_settings_stop_the_server(spec):
    with pytest.raises(SystemExit):
        load_tokens(spec)


def test_token_settings_parse():
    assert load_tokens(None) == {} and load_tokens(" ") == {}
    assert load_tokens(f"Mom={MOM}") == {MOM: "mom"}
