"""Offline fixtures for actual Workbench loopback + real MCP stdio integration."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import importlib.metadata as md
import json
import os
import secrets
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import httpx
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError

HERE = Path(__file__).resolve()
BACKEND = HERE.parents[1]
FIXTURE_PASSWORD = secrets.token_urlsafe(24)
FIXTURE_SESSION = secrets.token_urlsafe(40)
HEADER = "platform,external_id,title,source_url,collected_at,views,comment_id,comment_text\n"
CSV = HEADER + "douyin,fixture-post,Fixture post,https://fixture.invalid/post,2026-11-20T09:00:00Z,5,comment-001,Synthetic comment\n"
CHANGED = CSV.replace("Fixture post", "Changed fixture post")
KEY = "mcp-interrupted-import-01"


def sterile_env(source: Path, db_file: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "LANG", "LC_ALL", "TZ", "SYSTEMROOT"}}
    env.update({
        "PYTHONPATH": str(source),
        "DATABASE_URL": f"sqlite:///{db_file}",
        "ADMIN_PASSWORD": FIXTURE_PASSWORD,
        "SESSION_SECRET": FIXTURE_SESSION,
        "COOKIE_SECURE": "false",
        "FASTMCP_LOG_LEVEL": "ERROR",
        "WORKBENCH_MCP_PASSWORD": FIXTURE_PASSWORD,
    })
    return env


def counts(db_path: Path, with_receipts: bool = True) -> dict[str, int]:
    names = {
        "jobs": "import_jobs", "videos": "videos", "comments": "comments", "snapshots": "metric_snapshots",
    }
    if with_receipts:
        names["receipts"] = "import_receipts"
    with sqlite3.connect(db_path) as db:
        return {alias: db.execute("SELECT count(*) FROM " + table).fetchone()[0] for alias, table in names.items()}


def peer(boot: Path, failure_record: Path | None) -> None:
    import uvicorn
    from sqlalchemy import func, select
    from app import main as api
    from app.models import Video, Comment, MetricSnapshot

    if failure_record:
        initial = api.process_import

        def fail_after_real_mutation(db, job):
            initial(db, job)
            db.flush()
            # Prove actual normalized rows existed in the transaction before the injected failure.
            inside = {
                name: db.scalar(select(func.count()).select_from(cls))
                for name, cls in (("videos", Video), ("comments", Comment), ("snapshots", MetricSnapshot))
            }
            if not failure_record.exists():
                failure_record.write_text(json.dumps({"job_id": job.id, "before_rollback": inside, "pid": os.getpid()}))
                raise RuntimeError("fixture failure after writes, before normalization commit")
        api.process_import = fail_after_real_mutation

    # An ephemeral loopback-only port, created by this test peer and never made public.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(32)
        forthcoming = boot.with_suffix(".tmp")
        forthcoming.write_text(json.dumps({"pid": os.getpid(), "port": sock.getsockname()[1]}))
        forthcoming.replace(boot)
        server = uvicorn.Server(uvicorn.Config(api.app, host="127.0.0.1", lifespan="off",
                                               access_log=False, log_level="warning"))
        server.run(sockets=[sock])


@contextmanager
def backend(source: Path, db_file: Path, boot: Path, fault: Path | None = None):
    args = [sys.executable, str(HERE), "--backend-peer", str(boot)]
    if fault:
        args.append(str(fault))
    with boot.with_suffix(".log").open("w") as lg:
        proc = subprocess.Popen(args, cwd=source, env=sterile_env(source, db_file), stdout=lg, stderr=lg)
        try:
            limit = time.monotonic() + 12
            with httpx.Client(trust_env=False, timeout=0.5) as c:
                while time.monotonic() < limit:
                    if proc.poll() is not None:
                        raise RuntimeError(f"Backend exited: {boot.with_suffix('.log').read_text()[-1400:]}")
                    if boot.exists():
                        launch = json.loads(boot.read_text())
                        base = f"http://127.0.0.1:{launch['port']}"
                        try:
                            alive = c.get(base + "/health").status_code == 200
                        except httpx.RequestError:
                            alive = False
                        if alive:
                            break
                    time.sleep(0.04)
                else:
                    raise TimeoutError(f"Backend not ready: {boot.with_suffix('.log').read_text()[-1400:]}")
            yield base, launch["pid"]
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=4)


def migrated(source: Path, db_file: Path, rev: str = "head") -> None:
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", rev], cwd=source,
                            env=sterile_env(source, db_file), capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise RuntimeError(result.stderr[-2500:])


@contextmanager
def rest(base: str):
    with httpx.Client(base_url=base, timeout=6, trust_env=False) as c:
        assert c.post("/auth/login", json={"password": FIXTURE_PASSWORD}).status_code == 200
        yield c


def mcp(base: str, db_file: Path, debug_file: Path) -> Client:
    args = ["-m", "app.mcp_stdio", "--workbench-url", base]
    t = StdioTransport(command=sys.executable, args=args, cwd=str(BACKEND),
                       env=sterile_env(BACKEND, db_file), keep_alive=False, log_file=debug_file)
    return Client(t, timeout=12)


def row(name: str, **data):
    print(json.dumps({"case":name, "result":"PASS", **data}, ensure_ascii=False), flush=True)


def old_baseline(source: Path, temp: Path):
    ver = subprocess.check_output(["git", "-C", str(source.parent), "rev-parse", "HEAD"], text=True).strip()
    assert ver == "8f7007d79f49b7fa499eafd093540345973ada98"
    db = temp / "old.sqlite"
    migrated(source, db)
    with backend(source, db, temp / "old.json") as (base, _), rest(base) as c:
        one = c.post("/imports/csv", headers={"X-Import-Request-Key": KEY}, json={"is_demo":True, "csv_text":CSV})
        retry = c.post("/imports/csv", headers={"X-Import-Request-Key": KEY}, json={"is_demo":True, "csv_text":CSV})
        assert one.status_code == retry.status_code == 200
        assert one.json()["id"] == retry.json()["id"]
        lookup = c.get("/imports/receipts/" + KEY)
        assert lookup.status_code == 404
        assert counts(db, False) == {"jobs":1, "videos":1, "comments":1, "snapshots":1}
        row("exact_base_already_dedupes_but_has_no_business_receipt", body_dedup=True, by_key_http=lookup.status_code)


async def patched(temp: Path):
    db, fault = temp / "shared.sqlite", temp / "after-writes.json"
    migrated(BACKEND, db, "0002")
    # Test an existing migrated demo DB upgrade in place (not only create_all).
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0002"
    migrated(BACKEND, db)
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0003_import_receipts"
        assert con.execute("PRAGMA table_info(import_receipts)").fetchall()
    row("real_sqlite_migration_0002_to_0003")

    with backend(BACKEND, db, temp / "first.json", fault) as (base, old_pid):
        with httpx.Client(base_url=base, trust_env=False) as anon:
            assert anon.get("/imports/receipts/" + KEY).status_code == 401
            assert anon.post("/imports/csv", headers={"X-Import-Request-Key":KEY},
                             json={"is_demo": True, "csv_text": CSV}).status_code == 401
        row("receipt_routes_keep_original_auth")
        async with mcp(base, db, temp/"first-mcp.log") as c:
            assert {t.name for t in await c.list_tools()} == {"get_workbench_import_receipt", "submit_workbench_import"}
            failed = (await c.call_tool("submit_workbench_import", {"request_id":KEY, "csv_text":CSV})).data
            assert failed["status"] == "failed" and failed["error"]
            fid = failed["job_id"]
            by_key = (await c.call_tool("get_workbench_import_receipt", {"request_id":KEY})).data
            assert by_key == failed
        with rest(base) as api:
            lookup = api.get("/imports/receipts/" + KEY)
            assert lookup.status_code == 200 and lookup.json() == failed
        injected=json.loads(fault.read_text())
        assert injected["job_id"] == fid and injected["pid"] == old_pid
        assert injected["before_rollback"] == {"videos":1, "comments":1, "snapshots":1}
        after_rollback = counts(db)
        assert after_rollback == {"jobs":1, "receipts":1, "videos":0, "comments":0, "snapshots":0}
        row("real_mcp_http_normalizer_partial_writes_rolled_back", job_id=fid,
            real_db_inside_transaction=injected["before_rollback"], database_after=after_rollback,
            mcp_and_rest_agree=True, job_status="failed")

    with backend(BACKEND, db, temp / "restarted.json", fault) as (base, next_pid):
        assert old_pid != next_pid
        async with mcp(base, db, temp/"next-mcp.log") as c:
            read = (await c.call_tool("get_workbench_import_receipt", {"request_id":KEY})).data
            assert read["job_id"] == fid and read["status"] == "failed"
            repeat = (await c.call_tool("submit_workbench_import", {"request_id":KEY, "csv_text":CSV})).data
            assert repeat == read and counts(db) == after_rollback
            row("full_backend_and_mcp_restart_keeps_failed_receipt_no_double_run",
                old_backend_pid=old_pid, new_backend_pid=next_pid, job_id=fid, **counts(db))
            with rest(base) as api:
                async def retry_once():
                    async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=8) as c:
                        auth = await c.post("/auth/login", json={"password": FIXTURE_PASSWORD})
                        assert auth.status_code == 200
                        return await c.post("/imports/" + fid + "/retry")
                retries = await asyncio.gather(retry_once(), retry_once())
                assert all(retry.status_code == 200 and retry.json()["status"] == "succeeded"
                           and retry.json()["id"] == fid for retry in retries)
                from_tool = (await c.call_tool("get_workbench_import_receipt", {"request_id":KEY})).data
                assert api.get("/imports/receipts/" + KEY).json() == from_tool
                assert from_tool["status"]=="succeeded" and from_tool["job_id"]==fid
                again = (await c.call_tool("submit_workbench_import", {"request_id":KEY, "csv_text":CSV})).data
                assert again == from_tool
                final = counts(db)
                assert final == {"jobs":1, "receipts":1, "videos":1, "comments":1, "snapshots":1}
                row("explicit_original_rest_retry_final_mcp_confirmation_no_duplicates", job_id=fid,
                    mcp_and_rest_agree=True, parallel_explicit_retries=len(retries), final_database=final)
                try:
                    await c.call_tool("submit_workbench_import", {"request_id":KEY, "csv_text":CHANGED})
                except ToolError as exc:
                    assert "KEY_CONFLICT" in str(exc)
                else:
                    raise AssertionError("Different payload accepted under same key")
                assert counts(db)==final
                row("key_rebind_refused_without_mutation", **final)
                assert api.delete("/library", params={"is_demo":True}).status_code==200
                assert api.get("/imports/receipts/" + KEY).status_code==404
                assert counts(db)=={k:0 for k in final}
                row("legacy_demo_data_purge_cleans_corresponding_receipts")


if __name__ == "__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--backend-peer":
        peer(Path(sys.argv[2]),Path(sys.argv[3]) if len(sys.argv)>3 else None)
    else:
        if len(sys.argv)!=2: raise SystemExit("Usage: python verify_mcp_receipts.py clean-baseline/backend")
        assert md.version("fastmcp") == "4.2.10"
        with TemporaryDirectory(prefix="workbench-integration-") as scratch:
            tmp=Path(scratch)
            old_baseline(Path(sys.argv[1]).resolve(),tmp)
            asyncio.run(patched(tmp))
        print(json.dumps({"result":"PASS","scenarios":8,"fastmcp":md.version("fastmcp"),
                          "path":"real stdio MCP > authenticated loopback HTTP > real Workbench normalization > same migrated SQLite",
                          "python":sys.version.split()[0],"sqlite":sqlite3.sqlite_version,
                          "data":"synthetic only"}))
