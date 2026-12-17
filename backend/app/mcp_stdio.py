"""Optional stdio bridge to the authenticated Workbench loopback API."""
from __future__ import annotations

from argparse import ArgumentParser
from contextlib import contextmanager
import os
import re
from urllib.parse import urlsplit

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
import httpx


def local_base(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use an explicit local Workbench URL: http://127.0.0.1:<port>")
    return f"http://127.0.0.1:{parsed.port}"


def make_server(base_url: str, password: str) -> FastMCP:
    base_url = local_base(base_url)
    mcp = FastMCP("Workbench CSV import receipts")

    @contextmanager
    def signed_session():
        # Deliberately no remote addresses, inherited HTTP proxy, redirects, or logged credentials.
        try:
            with httpx.Client(base_url=base_url, timeout=12, trust_env=False, follow_redirects=False) as c:
                if c.post("/auth/login", json={"password": password}).status_code != 200:
                    raise ToolError("WORKBENCH_AUTH_FAILED")
                yield c
        except httpx.RequestError:
            raise ToolError("WORKBENCH_UNAVAILABLE: check the request ID before resubmitting.") from None

    def checked(resp: httpx.Response) -> dict:
        if resp.status_code == 409:
            raise ToolError("KEY_CONFLICT")
        if resp.status_code == 404:
            raise ToolError("UNKNOWN_REQUEST")
        if resp.status_code != 200:
            raise ToolError(f"WORKBENCH_HTTP_{resp.status_code}")
        return resp.json()

    def path_key(request_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", request_id):
            raise ToolError("BAD_REQUEST_ID")
        return request_id

    @mcp.tool
    def submit_workbench_import(request_id: str, csv_text: str) -> dict:
        """Submit demo CSV through the canonical Workbench CSV import endpoint."""
        with signed_session() as c:
            return checked(c.post("/imports/csv", headers={"X-Import-Request-Key": path_key(request_id)},
                                  json={"is_demo": True, "csv_text": csv_text}))

    @mcp.tool
    def get_workbench_import_receipt(request_id: str) -> dict:
        """Read an import receipt from the exact Workbench DB used by the HTTP API."""
        key = path_key(request_id)
        with signed_session() as c:
            return checked(c.get("/imports/receipts/" + key))

    return mcp


def main() -> None:
    parser = ArgumentParser()
    parser.add_argument("--workbench-url", required=True)
    args = parser.parse_args()
    password = os.environ.get("WORKBENCH_MCP_PASSWORD")
    if not password:
        parser.error("WORKBENCH_MCP_PASSWORD for this local test deployment is required")
    try:
        server = make_server(args.workbench_url, password)
    except ValueError as exc:
        parser.error(str(exc))
    server.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
