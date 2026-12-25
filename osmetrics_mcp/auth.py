"""Static bearer-token check for the Streamable HTTP transport.

The SDK's own bearer middleware does the HTTP side (reading the
``Authorization`` header and returning 401). This module only supplies the
``TokenVerifier`` it calls. The expected token comes from ``OSMETRICS_TOKEN``
and is compared in constant time. It is never logged, and it never appears
in a repr or an error message.
"""

from __future__ import annotations

import hmac
import os

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings

TOKEN_ENV = "OSMETRICS_TOKEN"


class StaticTokenVerifier:
    """Accepts exactly one shared token."""

    def __init__(self, expected: str):
        if not expected:
            raise ValueError(f"{TOKEN_ENV} is empty")
        self._expected = expected.encode("utf-8")

    def __repr__(self) -> str:  # never show the token
        return "StaticTokenVerifier(<redacted>)"

    async def verify_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode("utf-8"), self._expected):
            # The SDK carries this object on the request; it must not hold the secret.
            return AccessToken(token="<redacted>", client_id="osmetrics-client", scopes=[])
        return None


def token_from_env() -> str | None:
    value = os.environ.get(TOKEN_ENV, "").strip()
    return value or None


def auth_settings(host: str, port: int) -> AuthSettings:
    """Resource-server-only settings: bearer check, no OAuth endpoints are served.

    The SDK requires an ``issuer_url``. With no auth server provider and no
    ``resource_server_url``, it is not advertised or used.
    """
    return AuthSettings(issuer_url=f"http://{host}:{port}", resource_server_url=None)
