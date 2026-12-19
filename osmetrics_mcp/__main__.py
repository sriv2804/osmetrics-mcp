"""Entry point: ``python -m osmetrics_mcp`` (stdio) or ``python -m osmetrics_mcp --http --port 8765``."""

from __future__ import annotations

import argparse
import sys

from .auth import TOKEN_ENV, StaticTokenVerifier, auth_settings, token_from_env
from .server import build_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="osmetrics_mcp", description="Read-only MCP server for synthetic OS metrics.")
    parser.add_argument("--http", action="store_true", help=f"serve Streamable HTTP (needs {TOKEN_ENV}) instead of stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port (default 8765)")
    args = parser.parse_args(argv)

    if not args.http:
        build_server().run("stdio")  # no auth on stdio: the client launched this process
        return 0

    token = token_from_env()
    if token is None:
        print(f"error: set {TOKEN_ENV} to the bearer token clients must send (see .env.example)", file=sys.stderr)
        return 2
    server = build_server(
        token_verifier=StaticTokenVerifier(token),
        auth=auth_settings(args.host, args.port),
        log_level="INFO",
    )
    print(f"osmetrics MCP over Streamable HTTP at http://{args.host}:{args.port}/mcp (bearer auth on)", file=sys.stderr)
    server.run("streamable-http", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
