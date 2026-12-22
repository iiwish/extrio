"""Isolated CLI, authenticated MCP, Worker, delivery and desktop acceptance. Build web first."""

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import duckdb
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(sys.executable).parent


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


@contextmanager
def service(*args):
    process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


async def wait_for(client, url, code):
    for _ in range(120):
        try:
            if (await client.get(url)).status_code == code:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.2)
    raise TimeoutError(url)


async def desktop(web, session, collector):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(locale="zh-CN")
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.context.add_cookies([{"name": "extrio_session", "value": session, "url": web}])
        for language in ("zh", "en"):
            zh = language == "zh"
            await page.goto(web)
            await page.evaluate("(language) => localStorage.setItem('extrio.language', language)", language)
            for width, height in [(1440, 900), (1280, 800), (1132, 1028), (1024, 800)]:
                await page.set_viewport_size({"width": width, "height": height})
                await page.goto(web + "/collectors/" + collector)
                await page.wait_for_load_state("networkidle")
                await page.get_by_role("tab", name=("采集配置" if zh else "Configuration")).click()
                await page.get_by_text("数据推送与投递记录" if zh else "Data delivery & history").click()
                await page.get_by_role("button", name=("添加投递目标" if zh else "Add target")).click()
                await page.get_by_label("目标类型" if zh else "Target type").select_option("postgres_sink")
                assert (
                    await page.get_by_label("PostgreSQL 连接串" if zh else "PostgreSQL connection URI").get_attribute(
                        "type"
                    )
                    == "password"
                )
                assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                box = await page.get_by_role("dialog").bounding_box()
                assert box["x"] >= 0 and box["x"] + box["width"] <= width and box["height"] <= height
                await page.goto(web + "/items")
                await page.get_by_role(
                    "button", name=("导出当前筛选的数据" if zh else "Export data with the current filters")
                ).click()
                await page.get_by_text("导出 Parquet" if zh else "Export Parquet").wait_for()
                async with page.expect_download() as event:
                    await page.get_by_text("导出 DuckDB" if zh else "Export DuckDB").click()
                download = await event.value
                assert download.suggested_filename.endswith(".duckdb") and not await download.failure()
                print("desktop", language, width, height, flush=True)
        assert not errors, errors
        await browser.close()


async def main(root, stack):
    api_port, web_port, mcp_port = port(), port(), port()
    api, web, mcp = [f"http://127.0.0.1:{p}" for p in [api_port, web_port, mcp_port]]
    export = root / "exports"
    export.mkdir()
    os.environ.update(
        EXTRIO_INSTANCE_DIR=str(root),
        EXTRIO_DATABASE_URL="",
        EXTRIO_DATABASE_FROM_PG_ENV="false",
        EXTRIO_DATABASE_PATH=str(root / "extrio.db"),
        EXTRIO_ARTIFACT_PATH=str(root / "artifacts"),
        EXTRIO_SIGNING_PRIVATE_KEY_PATH=str(root / "keys/signing.pem"),
        EXTRIO_CREDENTIAL_ENCRYPTION_KEY_PATH=str(root / "keys/credential.key"),
        EXTRIO_HOST="127.0.0.1",
        EXTRIO_PORT=api_port,
        EXTRIO_API_BASE_URL=api,
        EXTRIO_API_PROXY_TARGET=api,
        EXTRIO_EXPORT_ROOT=str(export),
        EXTRIO_ALLOW_HTTP_LOCALHOST="true",
        EXTRIO_AUTH_ENABLED="true",
        EXTRIO_AUTH_COOKIE_SECURE="false",
        EXTRIO_SEED_DEMO="false",
    )
    from extrio.app import contracts, store
    from extrio.demo import tender_detail, tender_list
    from extrio.harvest import build_candidate
    from extrio.store import DEFAULT_COLLECTION_POLICY

    store.initialize(migrate=True)
    stack.enter_context(service(BIN / "extrio-api"))
    stack.enter_context(service(BIN / "extrio-worker"))
    stack.enter_context(service(BIN / "extrio-mcp", "--transport", "http", "--port", mcp_port))
    stack.enter_context(
        service(
            ROOT / "web/node_modules/.bin/vite",
            "preview",
            ROOT / "web",
            "--port",
            web_port,
            "--strictPort",
        )
    )
    async with httpx.AsyncClient(base_url=api + "/api/v1/") as admin:
        await wait_for(admin, api + "/healthz", 200)
        await wait_for(admin, mcp + "/mcp", 401)
        (
            await admin.post(
                "auth/setup",
                json={"username": "admin", "password": secrets.token_urlsafe(24)},
            )
        ).raise_for_status()
        token = (
            (
                await admin.post(
                    "agent-tokens",
                    json={
                        "name": "storage smoke",
                        "role": "engineer",
                        "scopes": [
                            "read:all",
                            "data:export",
                            "analytics:query",
                            "runs:trigger",
                            "proposals:create",
                        ],
                    },
                )
            )
            .raise_for_status()
            .json()["token"]
        )
        url = api + "/demo/tenders"
        source = store.create_collector("Storage smoke", "Collect fixture notices", url, "127.0.0.1")
        candidate = build_candidate(source, contracts, tender_list(), [(url + "/4f82", tender_detail("4f82"))])
        source.update(status="ready_review", candidate=candidate)
        store.save_collector(source)
        collector = source["id"]
        cid = source["collectionId"]
        store.create_collection_policy(collector, {**DEFAULT_COLLECTION_POLICY, "initialWindowDays": 3650})
        base = f"collectors/{collector}/"
        (
            await admin.post(
                base + "sinks",
                headers={"Idempotency-Key": secrets.token_hex(16)},
                json={"type": "parquet_directory_sink", "url": "runs"},
            )
        ).raise_for_status()

        def cli(*args):
            return subprocess.check_output(
                [BIN / "extrio", *args],
                env={**os.environ, "EXTRIO_API_TOKEN": token},
                timeout=30,
            )

        assert json.loads(cli("collectors", "list"))["items"]
        async with (
            httpx.AsyncClient(headers={"Authorization": "Bearer " + token}) as client,
            streamable_http_client(mcp + "/mcp", http_client=client) as (
                reader,
                writer,
                _,
            ),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()

            async def call(name, **kwargs):
                result = await session.call_tool(name, kwargs)
                assert not result.isError, result.content
                return result.structuredContent

            assert (await call("list_collectors"))["count"] == 1
            publication = await call(
                "create_proposal",
                target_type="collector",
                target_id=collector,
                action="publish_rule",
                expected_revision=source.get("managementRevision", 0),
                rationale="Verify signed demo rule",
                impact_summary={},
                payload={
                    "reviewDecisions": {
                        f["key"]: "risk_accepted" if f["warning"] else "approved" for f in candidate["fields"]
                    }
                },
            )
            approved = (await admin.post("proposals/" + publication["id"] + "/approve")).raise_for_status().json()
            assert approved["status"] == "executed" and approved["receipt"]["auditEventId"]
            for rid in [
                json.loads(cli("runs", "trigger", collector))["resourceId"],
                None,
            ]:
                if not rid:
                    rid = (await call("trigger_run", collector_id=collector))["runId"]
                for _ in range(180):
                    run = await call("get_run", run_id=rid)
                    assert run["status"] not in ("failed", "cancelled"), run
                    if (export / "runs" / (rid + ".parquet")).exists() and (
                        root / "analytics/analytics.duckdb"
                    ).exists():
                        manifest = json.loads((root / "analytics" / cid / "manifest.json").read_text())
                        if manifest["latestRunId"] == rid:
                            break
                    await asyncio.sleep(0.3)
                else:
                    raise TimeoutError("materialization")
                print("run", rid, run["status"], manifest["rowCount"], flush=True)
            query = "select count(*) as n from observations"
            n = (await call("query_analytics_sql", collection_id=cid, sql=query))["rows"][0]["n"]
            assert n > 0 and n == json.loads(cli("data", "sql", "--collection", cid, "--sql", query))["rows"][0]["n"]
            n = manifest["rowCount"]
            delivery = (await admin.get(base + "deliveries")).json()["items"][0]
            assert delivery["status"] == "delivered"
            proposal = await call(
                "create_proposal",
                target_type="delivery",
                target_id=delivery["id"],
                action="replay_delivery",
                expected_revision=0,
                rationale="Verify immutable partition replay",
                payload={},
                impact_summary={},
            )
            approve = "proposals/" + proposal["id"] + "/approve"
            assert (await client.post(api + "/api/v1/" + approve)).status_code == 403
            receipt = (await admin.post(approve)).raise_for_status().json()
            assert receipt["status"] == "executed" and receipt["receipt"]["auditEventId"]
            print("approved", receipt["receipt"]["auditEventId"], flush=True)
        file = root / "snapshot.duckdb"
        cli(
            "data",
            "export",
            "--collection",
            cid,
            "--format",
            "duckdb",
            "--output",
            str(file),
        )
        with duckdb.connect(str(file), read_only=True) as db:
            assert db.execute("select rowCount,latestRunId from _extrio_manifest").fetchall() == [(n, rid)]
            assert db.execute(
                "select count(*),count(_rule_version_id),count(_attestation_id) from observations"
            ).fetchall() == [(n, n, n)]
        print("verified", n, "observations", flush=True)
        await wait_for(admin, web, 200)
        await desktop(web, admin.cookies.get("extrio_session"), collector)
        delivery = (await admin.get(base + "deliveries")).json()["items"][0]
        assert delivery["redeliveryCount"] == 1 and delivery["status"] == "delivered"


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory(prefix="extrio-storage-") as tmp,
        ExitStack() as cleanup,
    ):
        asyncio.run(main(Path(tmp), cleanup))
