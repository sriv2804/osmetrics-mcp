"""Streamable HTTP with bearer auth, against a real uvicorn server on a free local port.

The token is a random value made for the test run. It is never printed.
"""

import secrets
import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import Client

from osmetrics_mcp.auth import StaticTokenVerifier, auth_settings
from osmetrics_mcp.server import build_server

TOKEN = secrets.token_urlsafe(24)
INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


class _Bearer(httpx2.Auth):
    def __init__(self, token: str):
        self._token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server_url(ds):
    port = _free_port()
    mcp = build_server(ds, token_verifier=StaticTokenVerifier(TOKEN), auth=auth_settings("127.0.0.1", port))
    app = mcp.streamable_http_app(host="127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=5)


def _post(url: str, auth_header: str | None) -> httpx2.Response:
    headers = dict(HEADERS)
    if auth_header is not None:
        headers["Authorization"] = auth_header
    with httpx2.Client() as http:
        return http.post(url, json=INIT_BODY, headers=headers)


def test_missing_token_is_401(server_url):
    response = _post(server_url, None)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")


@pytest.mark.parametrize(
    "header",
    ["Bearer wrong-token", f"Bearer {TOKEN}x", f"Bearer {TOKEN[:-1]}", "Bearer", "Basic abc"],
    ids=["wrong", "token-plus-suffix", "token-prefix", "empty-bearer", "basic-scheme"],  # ids never show the token
)
def test_wrong_token_is_401(server_url, header):
    response = _post(server_url, header)
    assert response.status_code == 401
    assert TOKEN not in response.text


def test_right_token_is_accepted(server_url):
    assert _post(server_url, f"Bearer {TOKEN}").status_code == 200


@pytest.mark.anyio
async def test_sdk_client_with_token_can_call_tools(server_url):
    async with Client(server_url, auth=_Bearer(TOKEN)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert "detect_cpu_hog" in names
        result = await client.call_tool("detect_cpu_hog", {"window": "last 24h"})
        assert result.is_error is not True
        assert result.structured_content["episodes"][0]["responsible_process"]["name"] == "backup_compress"


def test_verifier_repr_hides_token():
    assert TOKEN not in repr(StaticTokenVerifier(TOKEN))


@pytest.mark.anyio
async def test_verifier_does_not_carry_the_token():
    access = await StaticTokenVerifier(TOKEN).verify_token(TOKEN)
    assert access is not None and TOKEN not in access.model_dump_json()
    assert await StaticTokenVerifier(TOKEN).verify_token("nope") is None
