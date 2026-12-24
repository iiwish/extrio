"""Human and agent CLI over the public Extrio API."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

from extrio.api_client import ApiClient, ClientError, segment


def parse(argv):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--base-url", help="defaults to EXTRIO_API_BASE_URL or http://127.0.0.1:8000")
    common.add_argument("--token", help="agent bearer token (prefer EXTRIO_API_TOKEN)")
    common.add_argument("--json", action="store_true", help="single-line JSON output except for exports")
    common.add_argument("--idempotency-key")
    common.add_argument("--dry-run", action="store_true", help="preview writes without contacting the API")
    options, rest = common.parse_known_args(argv)
    parser = argparse.ArgumentParser(prog="extrio", parents=[common])
    groups = parser.add_subparsers(dest="group", required=True)
    quickstart = groups.add_parser("quickstart", help="run a local-only SQLite console, API and worker")
    quickstart.add_argument("--host", default="127.0.0.1", help="127.0.0.1, localhost or ::1")
    quickstart.add_argument("--port", type=int, default=8000)
    quickstart.add_argument("--data-dir", type=Path, default=Path("~/.extrio/quickstart"))
    quickstart.add_argument("--no-web", action="store_true", help="disable the bundled web console")
    quickstart.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS,
                            help="preview the URL and paths without writing files or opening ports")
    quickstart.add_argument("--print-mcp", nargs="?", const="json", choices=["json", "codex"],
                            help="print MCP configuration and exit without starting services")
    groups.add_parser("mcp", help="serve the Extrio MCP tools over stdio")
    groups.add_parser("status").set_defaults(action="status")
    for group, actions in {
        "analytics": "status rebuild", "data": "sql export", "proposals": "create list get approve reject",
        "collections": "list get create schema", "collectors": "list get create",
        "runs": "list get trigger cancel evidence", "items": "query get export",
        "ai-runs": "list", "deliveries": "list", "tokens": "list create revoke",
    }.items():
        commands = groups.add_parser(group).add_subparsers(dest="action", required=True)
        for action in actions.split():
            cmd = commands.add_parser(action)
            if action in {"get", "schema", "trigger", "cancel", "evidence", "revoke"}:
                cmd.add_argument("id", metavar="collector_id" if action == "trigger" else "id")
            if action == "rebuild":
                cmd.add_argument("--collection")
            if group == "data" and action == "export":
                cmd.add_argument("--collection", dest="collection_id", required=True)
                cmd.add_argument("--output", type=Path, required=True)
                cmd.add_argument("--format", choices=["duckdb", "parquet", "csv", "jsonl"], required=True)
                cmd.add_argument("--decision", choices=["accepted", "rejected"])
                cmd.add_argument("--fields", action="append")
                cmd.add_argument("--view", choices=["observations", "latest_entities", "latest_accepted_entities"])
            if action == "sql":
                cmd.add_argument("--collection", required=True)
                cmd.add_argument("--sql", required=True)
                cmd.add_argument("--limit", type=int, default=100)
                cmd.add_argument("--include-rejected", action="store_true")
            if group == "proposals":
                if action == "create":
                    cmd.add_argument("--action", dest="proposal_action", required=True)
                    cmd.add_argument("--target-type", required=True)
                    cmd.add_argument("--target-id", required=True)
                    cmd.add_argument("--expected-revision", type=int, required=True)
                    cmd.add_argument("--payload", type=json.loads, default={})
                    cmd.add_argument("--impact-summary", type=json.loads, default={})
                    cmd.add_argument("--rationale", required=True)
                if action in ("approve", "reject"):
                    cmd.add_argument("id")
                    cmd.add_argument("--note", required=action == "reject", default="")
                if action == "list":
                    cmd.add_argument("--status")
                    cmd.add_argument("--page", type=int, default=1)
                    cmd.add_argument("--limit", type=int, default=50)
                continue
            if action == "create":
                cmd.add_argument("--name", required=True)
                if group == "tokens":
                    cmd.add_argument("--role", required=True)
                    cmd.add_argument("--scopes", "--scope", action="append", required=True)
                    cmd.add_argument("--expires-at")
                else:
                    cmd.add_argument("--intent", required=True)
                    if group == "collectors":
                        cmd.add_argument("--source-url", required=True)
            if action == "list" and group not in {"tokens", "deliveries"}:
                cmd.add_argument("--page", type=int, default=1)
                cmd.add_argument("--limit", type=int, default=20)
                cmd.add_argument("--q")
            if group == "items":
                cmd.add_argument("--view", choices=["observations", "entities", "latest_entities", "latest_accepted_entities"])
                cmd.add_argument("--fields", action="append")
                cmd.add_argument("--include-raw", action="store_true", default=None)
                cmd.add_argument("--include-lineage", action="store_true", default=None)
                cmd.add_argument("--compact", action=argparse.BooleanOptionalAction, default=None)
                if action != "get":
                    cmd.add_argument("--q")
                    cmd.add_argument("--decision", choices=["accepted", "rejected"])
                    cmd.add_argument("--run-id")
                    cmd.add_argument("--entity-key")
                    cmd.add_argument("--collector-id")
                if action == "query":
                    cmd.add_argument("--limit", type=int, default=20)
                    cmd.add_argument("--cursor")
                if action == "export":
                    cmd.add_argument("--format", choices=["csv", "jsonl"], required=True)
            if action == "list" and group in {"deliveries", "ai-runs", "runs", "collectors"}:
                if group == "collectors":
                    cmd.add_argument("--collection-id")
                else:
                    cmd.add_argument("--collector-id", required=group == "deliveries")
    return parser.parse_args(rest, namespace=options)


async def execute(args, *, transport=None):
    client = ApiClient(args.base_url, args.token, session=os.getenv("EXTRIO_SESSION"), transport=transport)
    group, action = args.group, args.action
    if group == "status":
        return {"health": await client.request("/healthz"), "ready": await client.request("/readyz")}
    root = "/agent-tokens" if group == "tokens" else "/" + group
    path = root + ("/" + segment(args.id) if hasattr(args, "id") else "")
    if group == "analytics":
        if action == "status":
            return await client.request("/analytics/status")
        return await client.request("/analytics/rebuild", method="POST", body={"collectionId": args.collection}, dry_run=args.dry_run)
    if group == "data" and action == "export":
        path = "/items"
    elif group == "data":
        return await client.request("/analytics/query", method="POST", body={"collectionId": args.collection, "sql": args.sql,
                                    "limit": args.limit, "includeRejected": args.include_rejected}, dry_run=args.dry_run)
    if group == "proposals":
        if action == "list":
            return await client.request(path, params={"status": args.status, "page": args.page, "limit": args.limit})
        if action == "get":
            return await client.request(path)
        if action == "create":
            body = {"targetType": args.target_type, "targetId": args.target_id, "action": args.proposal_action,
                    "expectedRevision": args.expected_revision, "payload": args.payload,
                    "impactSummary": args.impact_summary, "rationale": args.rationale}
        else:
            path += "/" + action
            body = {"note": args.note}
        return await client.request(path, method="POST", body=body, key=args.idempotency_key, dry_run=args.dry_run)
    if group == "deliveries":
        path = f"/collectors/{segment(args.collector_id)}/deliveries"
    if action in {"schema", "evidence", "revoke", "export"}:
        path += "/" + action
    body = None
    if action == "create":
        body = {"name": args.name}
        if group == "tokens":
            body.update(role=args.role, scopes=[s.strip() for part in args.scopes for s in part.split(",")], expiresAt=args.expires_at)
        else:
            body.update(intent=args.intent)
            if group == "collectors":
                body.update(sourceUrl=args.source_url)
    if action == "trigger":
        path = f"/collectors/{segment(args.id)}/runs"
    if action == "cancel":
        operation = args.id
        if not operation.startswith("op_"):
            if args.dry_run:
                operation = "{operationId}"
            else:
                operation = (await client.request(path)).get("operationId")
                if not operation:
                    raise ClientError("RUN_HAS_NO_OPERATION")
                segment(operation)
        path = f"/operations/{operation}/cancel"
    if action in {"create", "trigger", "cancel", "revoke"}:
        return await client.request(path, method="POST", key=args.idempotency_key, body=body, dry_run=args.dry_run)
    params = {key: getattr(args, key, None) for key in ("page", "limit", "cursor", "q", "fields", "format", "view", "decision", "compact")}
    for key, name in (("collector_id", "collectorId"), ("run_id", "runId"), ("entity_key", "entityKey"), ("collection_id", "collectionId"),
                      ("include_raw", "includeRaw"), ("include_lineage", "includeLineage")):
        if group != "deliveries":
            params[name] = getattr(args, key, None)
    return await client.request(path, params=params, raw=action == "export", output=getattr(args, "output", None))


def main(argv=None):
    args = parse(argv)
    if args.group == "quickstart":
        from extrio.quickstart import run

        return run(args)
    if args.group == "mcp":
        from extrio.mcp_server import run

        if not args.dry_run:
            run([], base_url=args.base_url, token=args.token)
        return 0
    try:
        result = asyncio.run(execute(args))
        if hasattr(args, "output"):
            return 0
    except (ClientError, httpx.HTTPError, ValueError, OSError) as exc:
        message = str(exc) if isinstance(exc, ClientError) else "API request failed"
        print(json.dumps({"error": message}, ensure_ascii=False) if args.json else message, file=sys.stderr)
        return 1
    if isinstance(result, bytes):
        sys.stdout.buffer.write(result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return int(args.group == "status" and not result["ready"]["ready"])


if __name__ == "__main__":
    sys.exit(main())
