"""Single-process, loopback-only bootstrap for the local console and worker."""

import asyncio
import base64
import fcntl
import json
import os
import re
import secrets
import socket
import stat
import sys
from contextlib import ExitStack
from pathlib import Path

import uvicorn
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import PlainTextResponse
from starlette.staticfiles import StaticFiles

from extrio.config import Settings, configure_process
from extrio.instance_guard import instance_lock

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
BACKEND = {"api", "demo", "healthz", "readyz", "metrics", "robots.txt", "gather-spec.schema.json", "docs", "openapi.json", "redoc"}


def mcp_config(base, kind="json"):
    # Resolve the executable even for a uv project environment absent from the client's PATH.
    entry = Path(sys.argv[0])
    command = str(entry.absolute() if entry.name == "extrio" else Path(sys.executable).with_name("extrio"))
    env = {"EXTRIO_API_BASE_URL": base, "EXTRIO_API_TOKEN": "<paste Agent Token>"}
    if kind == "codex":
        return f'[mcp_servers.extrio]\ncommand = {json.dumps(command)}\nargs = ["mcp"]\n\n[mcp_servers.extrio.env]\n' + "\n".join(
            f"{k} = {json.dumps(v)}" for k, v in env.items()
        )
    return json.dumps({"mcpServers": {"extrio": {"command": command, "args": ["mcp"], "env": env}}}, indent=2)


def web_directory():
    package = Path(__file__).resolve().parent
    bundled = package / "web_dist"
    if (bundled / "index.html").is_file():
        return bundled
    if package.parent.name == "src" and package.parents[1].name == "backend":
        dist = package.parents[2] / "web/dist"
        if (dist / "index.html").is_file():
            return dist
    return None


class LocalConsole:
    """Public static files outside the API's authentication middleware, only in quickstart."""

    def __init__(self, app, directory, hosts, *, ipv6=False):
        self.app = app
        self.hosts = hosts
        self.ipv6 = ipv6
        self.static = StaticFiles(directory=directory) if directory else None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            if Headers(scope=scope).get("host", "").lower() not in self.hosts:
                return await PlainTextResponse("Invalid local host", 400)(scope, receive, send)
            path = scope["path"].lstrip("/")
            if self.ipv6 and scope["server"][0] == "127.0.0.1" and path != "robots.txt" and not path.startswith("demo/advisories"):
                return await PlainTextResponse("Not found", 404)(scope, receive, send)
            if self.static and scope["method"] in {"GET", "HEAD"} and path.partition("/")[0] not in BACKEND:
                try:
                    response = await self.static.get_response(path or "index.html", scope)
                except HTTPException as exc:
                    if exc.status_code != 404 or path.startswith("assets/") or (Path(path).suffix and path != "experience.html"):
                        response = PlainTextResponse("Not found", exc.status_code)
                    else:
                        response = await self.static.get_response("index.html", scope)
                return await response(scope, receive, send)
        return await self.app(scope, receive, send)


def private_file(path, initial):
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(initial())
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
        raise ValueError(f"{path.name} must be a regular file with mode 0600")
    return path.read_bytes()


def generate_keys():
    signing = Ed25519PrivateKey.generate().private_bytes_raw()
    return (
        f"EXTRIO_SIGNING_KEY_ID=signingkey_{secrets.token_hex(16)}\n"
        f"EXTRIO_AUTH_COOKIE_NAME=extrio_{secrets.token_hex(12)}\n"
        f"EXTRIO_SIGNING_PRIVATE_KEY_B64={base64.b64encode(signing).decode()}\n"
        f"EXTRIO_CREDENTIAL_ENCRYPTION_KEY={Fernet.generate_key().decode()}\n"
    ).encode()


def local_settings(root, host, port, origins):
    # Settings normally reads the deployment's environment and .env. Neither belongs to this instance.
    for key in list(os.environ):
        if key.upper().startswith("EXTRIO_"):
            del os.environ[key]
    os.environ["EXTRIO_INSTANCE_DIR"] = str(root / "data")
    path = root / "quickstart.env"
    keys = root / "keys"
    if keys.is_symlink() or (root / "extrio.db").is_symlink():
        raise ValueError("Quickstart keys and database must not be symbolic links")
    keys.mkdir(mode=0o700, exist_ok=True)
    if not path.exists() and (root / "extrio.db").exists():
        raise ValueError("Missing quickstart.env for existing database. Restore the original files or use a fresh --data-dir.")
    values = dict(line.split("=", 1) for line in private_file(path, generate_keys).decode().splitlines())
    key_id = values.get("EXTRIO_SIGNING_KEY_ID", "")
    cookie = values.get("EXTRIO_AUTH_COOKIE_NAME", "")
    if not re.fullmatch(r"signingkey_[a-f0-9]{32}", key_id) or not re.fullmatch(r"extrio_[a-f0-9]{24}", cookie):
        raise ValueError("Invalid quickstart.env. Restore the original files or use a fresh --data-dir.")
    # Native services take paths. Never export the secret bytes to the process environment.
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(values.get("EXTRIO_SIGNING_PRIVATE_KEY_B64", ""), validate=True))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    credential = values.get("EXTRIO_CREDENTIAL_ENCRYPTION_KEY", "").encode()
    Fernet(credential)
    for filename, content in (("signing.pem", pem), ("credential.key", credential + b"\n")):
        if private_file(keys / filename, lambda content=content: content) != content:
            raise ValueError(f"{filename} does not match quickstart.env. Restore the matching files.")
    return Settings(
        _env_file=None,
        host=host,
        port=port,
        database_path=root / "extrio.db",
        database_auto_migrate=True,
        artifact_path=root / "data",
        signing_key_id=key_id,
        signing_private_key_path=keys / "signing.pem",
        credential_encryption_key_path=keys / "credential.key",
        auth_cookie_name=cookie,
        auth_cookie_secure=False,
        allow_http_localhost=True,
        cors_origins=",".join(origins),
    )


def bootstrap(api, username, password):
    from extrio.auth import hash_password, validate_password, validate_username
    from extrio.quickstart_demo import seed_advisories

    api.store.initialize()
    api.rule_signer.validate_registered_identity(api.store)
    seed_advisories(api)
    if not api.store.auth_setup_required():
        return next(user["username"] for user in api.store.list_users() if user["role"] == "administrator" and user["enabled"])
    username = validate_username(username)
    generated = password is None
    password = validate_password(secrets.token_urlsafe(18) if generated else password)
    api.store.create_first_auth_user(username=username, display_name=username, password_hash=hash_password(password))
    if generated:
        print(f"Local quickstart only — save this login now (shown once)\nUsername: {username}\nPassword: {password}", flush=True)
    return username


class LocalServer(uvicorn.Server):
    """Uvicorn owns signals. Drain the worker before Uvicorn finishes its shutdown."""

    def __init__(self, config, worker, banner):
        super().__init__(config)
        self.worker = worker
        self.banner = banner

    async def main_loop(self):
        from extrio.runtime_health import runtime_status

        worker = self.worker
        task = asyncio.create_task(worker.serve())
        announced = False
        try:
            while not self.should_exit:
                if task.done():
                    task.result()
                    raise RuntimeError("Quickstart worker stopped unexpectedly")
                if not announced:
                    status = await asyncio.to_thread(runtime_status, worker.store, worker.heartbeat.digest, worker.settings)
                    if status["ready"] and any(row["id"] == worker.heartbeat.id for row in status["workers"]):
                        print(self.banner, flush=True)
                        announced = True
                await asyncio.wait({task}, timeout=0.1)
        finally:
            worker.stop_event.set()
            await task


def run(args):
    if args.host not in LOOPBACK or not 1 <= args.port <= 65535:
        print(
            "Quickstart requires loopback (127.0.0.1, localhost or ::1) and port 1–65535. "
            "For other addresses use a production deployment configuration.",
            file=sys.stderr,
        )
        return 2
    host = "127.0.0.1" if args.host == "localhost" else args.host
    base = f"http://{'[::1]' if host == '::1' else host}:{args.port}"
    if args.print_mcp:
        print(mcp_config(base, args.print_mcp))
        return 0
    root = args.data_dir.expanduser().resolve()
    dist = web_directory()
    if dist and root.is_relative_to(dist.resolve()):
        print("Choose a --data-dir outside the public web directory.", file=sys.stderr)
        return 2
    web = None if args.no_web else dist
    if args.dry_run:
        print(json.dumps({"url": base, "dataDir": str(root), "web": str(web) if web else None}))
        return 0
    try:
        with ExitStack() as stack:
            # The GatherSpec hostname contract requires the demo to use the IPv4 literal.
            addresses = ["127.0.0.1"] + (["::1"] if host == "::1" else [])
            sockets = [
                stack.enter_context(socket.create_server((addr, args.port), family=socket.AF_INET6 if ":" in addr else socket.AF_INET))
                for addr in addresses
            ]
            stack.callback(os.umask, os.umask(0o077))
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock = stack.enter_context(os.fdopen(os.open(root / ".quickstart.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "a+"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            stack.enter_context(instance_lock(root / "data"))
            username = os.environ.get("EXTRIO_QUICKSTART_USERNAME", "admin")
            password = os.environ.get("EXTRIO_QUICKSTART_PASSWORD")
            hosts = {f"127.0.0.1:{args.port}", f"localhost:{args.port}", base.removeprefix("http://")}
            if args.port == 80:
                hosts.update(h.rsplit(":", 1)[0] for h in list(hosts))
            settings = local_settings(root, host, args.port, [f"http://{h}" for h in hosts])
            configure_process(settings)
            from extrio import app as api
            from extrio.worker import Worker

            username = bootstrap(api, username, password)
            del password
            console = LocalConsole(api.app, web, hosts, ipv6=host == "::1")
            config = uvicorn.Config(console, host=host, port=args.port, proxy_headers=False, access_log=False)
            web_message = f"Web Console: {base}" if web else f"API: {base} (Web disabled)"
            if not web and not args.no_web:
                web_message += "\nWeb build missing. Run pnpm --dir web build in the repository and restart."
            banner = (
                f"\nExtrio ready — Local quickstart only\n{web_message}\nAdministrator: {username}    Data: {root}\n"
                f"Demo: {base}/demo/advisories  →  Run from /collectors  →  /items and /proposals\n"
                "MCP: extrio mcp  ·  Settings → Agent Token → issue a scoped token and paste it into EXTRIO_API_TOKEN.\n"
                "Use data:read and analytics:query for data, read:all for source metadata and proposals:create for review requests.\n"
                f"{mcp_config(base)}\nCodex TOML: extrio quickstart --host {args.host} --port {args.port} --print-mcp codex\n"
                "Ctrl+C to stop the API and worker."
            )
            LocalServer(config, Worker(), banner).run(sockets=sockets)
            return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Quickstart failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
