# Demo CSV import recovery over local MCP

This optional integration connects FastMCP to the Workbench's existing authenticated CSV import service over loopback. A stable application request key links the receipt to the existing import job. If normalization fails, its writes roll back, but the failed receipt remains queryable. A retry uses the existing import-job retry endpoint.

- Existing clients that do not send `X-Import-Request-Key` retain the original CSV behavior.
- The optional keyed path accepts demonstration CSV data with SQLite only. The MCP bridge accepts only an explicit HTTP address at `127.0.0.1`. This is not a production deployment recipe or a throughput claim.
- Restore an existing database copy with the usual backup process before trying a migration; for this demo use an empty temporary database and synthetic credentials.
- Reproduction: install `backend/requirements-mcp.txt` in an isolated Python 3.12 environment. From the patched `backend/`, run `python tests/verify_mcp_receipts.py /path/to/clean-baseline/backend`, using the clean baseline commit `8f7007d79f49b7fa499eafd093540345973ada98`. The runner launches temporary loopback processes, creates temporary SQLite files, and uses synthetic CSV only.
- The integration test exercises real Workbench migration, authentication, normalization, rollback, restart and concurrent explicit retry. Existing API behavior is covered by the original regression suite. No real user data, production logs, or credentials are included in this branch.

This integration was prepared with AI assistance and independently replayable. Workbench repository ownership is unchanged. FastMCP is an external dependency, not copied into this repository; see [FastMCP v4.2.10 Apache-2.0 license](https://github.com/PrefectHQ/fastmcp/blob/v4.2.10/LICENSE). The pinned version is in `backend/requirements-mcp.txt`.
