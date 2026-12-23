"""Immutable target authorization scopes and per-execution credential material."""

import asyncio
import base64
import html
import json
import re
import uuid
from typing import Annotated, Literal
from urllib.parse import quote, quote_plus, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from extrio import alert_queue
from extrio.config import get_settings
from extrio.integrity import digest_value
from extrio.security import normalize_source_url
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE, utc_now


class ProfileError(ValueError):
    def __init__(self, code="ACCESS_PROFILE_UNAVAILABLE"):
        super().__init__(code)
        self.code = code


class CookieSetError(ValueError):
    pass


class AuthExpired(Exception):
    code = "AUTH_EXPIRED_REQUIRES_CREDENTIAL"

    def __init__(self, profile_id, generation):
        super().__init__("auth_expired")
        self.profile_id = profile_id
        self.generation = generation


def origin(url):
    parts = urlsplit(url)
    default_port = 80 if parts.scheme == "http" else 443
    return (parts.scheme, parts.hostname, parts.port if parts.port is not None else default_port)


def safe_path(path):
    return path.startswith("/") and not re.search(r"[%\\?#;\x00-\x1f\x7f]|//|(?:^|/)\.{1,2}(?:/|$)", path)


def within(path, prefix):
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


InjectionName = Annotated[str, Field(pattern="^[a-zA-Z0-9_-]{1,100}$")]


class Injection(Strict):
    location: Literal["header", "cookie"]
    name: InjectionName | None = None
    cookieNames: list[InjectionName] | None = Field(default=None, min_length=1, max_length=30)

    @model_validator(mode="after")
    def check(self):
        if self.name is not None and "cookieNames" not in self.model_fields_set:
            return self
        names = self.cookieNames
        if self.location != "cookie" or "name" in self.model_fields_set or not names or len(names) != len(set(names)):
            raise ValueError("expected name or unique cookieNames")
        return self


class Probe(Strict):
    loginPaths: list[str] = Field(default_factory=list, max_length=32)
    ssoOrigins: list[str] = Field(default_factory=list, max_length=32)


class Shape(Strict):
    name: str = Field(min_length=1, max_length=100)
    authType: Literal["bearer", "api_key_header", "basic", "cookie_session"]
    allowedOrigins: list[str] = Field(min_length=1, max_length=32)
    allowedPathPrefixes: list[str] = Field(min_length=1, max_length=64)
    injectionSpec: Injection
    authProbe: Probe = Field(default_factory=Probe)
    modelExposure: Literal["deny", "redacted_samples"] = "deny"

    @model_validator(mode="after")
    def check(self):
        for url in self.allowedOrigins + self.authProbe.ssoOrigins:
            if (
                not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", url)
                or urlsplit(url).hostname.endswith(".")
                or origin(url)[2] == 0
            ):
                raise ValueError("invalid HTTPS origin")
        if not self.name.strip() or any(not safe_path(path) for path in self.allowedPathPrefixes + self.authProbe.loginPaths):
            raise ValueError("invalid scope")
        cookie = self.authType == "cookie_session"
        key = (self.injectionSpec.name or "").lower().replace("_", "-")
        if cookie != (self.injectionSpec.location == "cookie"):
            raise ValueError("invalid injection location")
        if self.authType in ("basic", "bearer") and key != "authorization":
            raise ValueError("expected Authorization")
        if self.authType == "api_key_header" and (
            key
            in {
                "host",
                "forwarded",
                "keep-alive",
                "set-cookie",
                "content-length",
                "transfer-encoding",
                "connection",
                "cookie",
                "authorization",
                "user-agent",
                "expect",
                "upgrade",
                "te",
                "trailer",
                "accept",
                "accept-language",
                "accept-encoding",
                "referer",
                "origin",
            }
            or key.startswith(("proxy-", "sec-", "x-forwarded-"))
        ):
            raise ValueError("reserved header")
        return self

    def matches(self, url):
        parts = urlsplit(url)
        if "%2f" in parts.path.lower() or re.search(r"[\x00-\x1f\x7f]", url):
            return False
        path = unquote(parts.path or "/")
        return (
            parts.username is None
            and "\\" not in url
            and origin(url) in map(origin, self.allowedOrigins)
            and safe_path(path)
            and any(within(path, prefix) for prefix in self.allowedPathPrefixes)
        )


def printable(value):
    return isinstance(value, str) and 0 < len(value) <= 8192 and value.isascii() and value.isprintable() and value == value.strip()


def cookie_header(cookies):
    return "; ".join(f"{key}={value}" for key, value in cookies.items())


def prepare_cookie_set(names, raw):
    if not isinstance(raw, str) or not raw.isascii() or "\r" in raw:
        raise CookieSetError("invalid cookie list")
    text = re.sub(r"^Cookie:", "", raw, count=1, flags=re.IGNORECASE)
    values = {}
    # LF is accepted only between complete pairs in a line-oriented list.
    for pair in text.split("\n" if "\n" in text else ";"):
        key, sep, value = pair.strip(" ").partition("=")
        if not sep or key not in names or key in values or not value or not value.isprintable() or ";" in value:
            raise CookieSetError("invalid cookie pair")
        values[key] = value
    if len(values) != len(names) or len(cookie_header(values)) > 16 * 1024:
        raise CookieSetError("invalid cookie set")
    return {name: values[name] for name in names}


def prepare_secret(shape, raw):
    if shape.authType == "cookie_session":
        if names := shape.injectionSpec.cookieNames:
            return prepare_cookie_set(names, raw)
        name = shape.injectionSpec.name
        hosts = {urlsplit(url).hostname for url in shape.allowedOrigins}
        cookies = []
        if isinstance(raw, str):
            if any(ch in raw for ch in "\r\n\x00"):
                raise ValueError("invalid cookie header")
            for pair in raw.removeprefix("Cookie:").split(";"):
                key, sep, value = pair.strip().partition("=")
                if sep and key == name:
                    cookies.append({"host": None, "path": "/", "value": value})
        elif isinstance(raw, dict) and isinstance(raw.get("cookies"), list):
            for item in raw["cookies"]:
                if not isinstance(item, dict) or item.get("name") != name or not isinstance(item.get("domain"), str):
                    continue
                host = item["domain"].lower().removeprefix(".")
                if host in hosts:
                    cookies.append({"host": host, "path": item.get("path", "/"), "value": item.get("value")})
        if (
            not cookies
            or len(cookies) > 64
            or any(
                not printable(c["value"]) or ";" in c["value"] or not isinstance(c["path"], str) or not safe_path(c["path"])
                for c in cookies
            )
        ):
            raise ValueError("missing scoped cookie")
        return cookies
    if shape.authType == "basic":
        if (
            not isinstance(raw, dict)
            or set(raw) != {"username", "password"}
            or not all(map(printable, raw.values()))
            or ":" in raw["username"]
        ):
            raise ValueError("invalid basic credentials")
    elif not printable(raw):
        raise ValueError("invalid credential")
    return raw


_QUERY = """SELECT p.*,v.name,v.auth_type,v.allowed_origins_json,v.allowed_path_prefixes_json,
 v.injection_spec_json,v.auth_probe_json,v.model_exposure,s.generation
 FROM access_profiles p JOIN access_profile_versions v ON p.id=v.profile_id AND p.version=v.version
 LEFT JOIN access_profile_secrets s ON s.profile_id=p.id"""


def metadata(store, row):
    decode = store.dialect.decode_json
    shape = dict(
        name=row["name"],
        authType=row["auth_type"],
        allowedOrigins=decode(row["allowed_origins_json"]),
        allowedPathPrefixes=decode(row["allowed_path_prefixes_json"]),
        injectionSpec=decode(row["injection_spec_json"]),
        authProbe=decode(row["auth_probe_json"]),
        modelExposure=row["model_exposure"],
    )
    return dict(
        **shape,
        id=row["id"],
        version=row["version"],
        shapeDigest=digest_value(shape),
        generation=row["generation"] or 0,
        credentialConfigured=row["secret_state"] == "configured",
        secretState=row["secret_state"],
        disabledAt=row["disabled_at"],
        updatedAt=row["updated_at"],
    )


def get(store, conn, identity):
    row = conn.execute(_QUERY + " WHERE p.id=?", (identity,)).fetchone()
    if not row:
        raise ProfileError("ACCESS_PROFILE_NOT_FOUND")
    return metadata(store, row)


def list_profiles(store):
    with store.connect() as conn:
        return [metadata(store, row) for row in conn.execute(_QUERY + " ORDER BY p.id").fetchall()]


def shape_of(data):
    return Shape.model_validate({key: data[key] for key in Shape.model_fields})


def _lock_profile(store, conn, identity):
    # Wait for concurrent expiry or rotation before reading the current credential generation.
    lock = " FOR UPDATE" if store.dialect.name == "postgresql" else ""
    return conn.execute("SELECT secret_state FROM access_profiles WHERE id=?" + lock, (identity,)).fetchone()


def change(store, cipher, audit, action, body, identity=None, *, allow_localhost=False):
    actor, now = audit["actorId"], utc_now()
    if not isinstance(body, dict):
        raise ValueError("invalid body")
    with store.transaction() as conn:
        generation = 0
        if action == "create":
            identity = "access_" + uuid.uuid4().hex
            version = 1
            conn.execute("INSERT INTO access_profiles VALUES (?,1,'missing',NULL,?,?)", (identity, actor, now))
        else:
            _lock_profile(store, conn, identity)
            old = get(store, conn, identity)
            if old["disabledAt"]:
                raise ProfileError()
            generation = old["generation"]
            version = old["version"]
            if action == "rotate":
                shape = shape_of(old)
        if action in ("create", "update"):
            shape = Shape.model_validate({k: v for k, v in body.items() if k != "secret"})
            for url in shape.allowedOrigins + shape.authProbe.ssoOrigins:
                normalize_source_url(url, has_access_profile=True, allow_http_localhost=allow_localhost)
            if action == "update":
                version += 1
                conn.execute(
                    "UPDATE access_profiles SET version=?,secret_state='missing',updated_at=? WHERE id=?", (version, now, identity)
                )
            encode = store.dialect.json_param
            conn.execute(
                "INSERT INTO access_profile_versions VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    identity,
                    version,
                    shape.name,
                    shape.authType,
                    encode(shape.allowedOrigins),
                    encode(shape.allowedPathPrefixes),
                    encode(shape.injectionSpec.model_dump(exclude_none=True)),
                    encode(shape.authProbe.model_dump()),
                    shape.modelExposure,
                ),
            )
        elif action == "disable" and not body:
            conn.execute("DELETE FROM access_profile_secrets WHERE profile_id=?", (identity,))
            conn.execute("UPDATE access_profiles SET disabled_at=?,secret_state='disabled',updated_at=? WHERE id=?", (now, now, identity))
        elif action != "rotate" or set(body) != {"secret"}:
            raise ValueError("invalid action")
        if "secret" in body:
            secret = prepare_secret(shape, body["secret"])
            generation += 1
            payload = json.dumps(dict(profileId=identity, version=version, generation=generation, secret=secret))
            conn.execute(
                """INSERT INTO access_profile_secrets VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(profile_id) DO UPDATE SET generation=excluded.generation,version=excluded.version,
                secret_encrypted=excluded.secret_encrypted,fingerprint=excluded.fingerprint,rotated_at=excluded.rotated_at,
                rotated_by_user_id=excluded.rotated_by_user_id""",
                (
                    identity,
                    version,
                    generation,
                    cipher.encrypt(payload),
                    cipher.fingerprint(json.dumps(secret, sort_keys=True)),
                    now,
                    actor,
                ),
            )
            conn.execute("UPDATE access_profiles SET secret_state='configured',updated_at=? WHERE id=?", (now, identity))
        data = get(store, conn, identity)
        store._append_audit_event(
            conn,
            tenant_id=audit["tenantId"],
            target_type="access_profile",
            target_id=identity,
            audit={**audit, "action": "access_profile." + action, "details": {"version": version, "generation": generation}},
            before_digest=None,
            after_digest=data["shapeDigest"],
        )
        return data


def collector_ref(collector):
    spec = (collector.get("candidate") or {}).get("gatherSpec") or {}
    return spec.get("sourceContext", {}).get("accessProfileRef") or collector.get("accessProfileRef")


def resolve(store, conn, ref, url, *, ai=False, binding=False):
    if not isinstance(ref, dict) or not isinstance(ref.get("profileId"), str) or type(ref.get("version")) is not int:
        raise ProfileError()
    data = get(store, conn, ref["profileId"])
    expected = dict(profileId=data["id"], version=data["version"], shapeDigest=data["shapeDigest"])
    if binding and "shapeDigest" not in ref:
        ref = {**ref, "shapeDigest": data["shapeDigest"]}
    if ref != expected or not shape_of(data).matches(url):
        raise ProfileError()
    if data["secretState"] == "expired":
        raise ProfileError(AuthExpired.code)
    if ai and data["modelExposure"] != "redacted_samples":
        raise ProfileError("MODEL_EXPOSURE_DENIED")
    if not data["credentialConfigured"]:
        raise ProfileError()
    return data, expected


def provider(store, cipher, ref, url, *, ai=False):
    with store.read_transaction() as conn:
        data, _ = resolve(store, conn, ref, url, ai=ai)
        row = conn.execute(
            "SELECT * FROM access_profile_secrets WHERE profile_id=? AND version=?", (data["id"], data["version"])
        ).fetchone()
        if not row:
            raise ProfileError()
        return CredentialProvider(shape_of(data), data["id"], data["generation"], cipher.profile_secret(row), store=store)


def require_ai_access(db, collector):
    latest = collector.get("latestRunId")
    if latest and (db.get_run(latest) or {}).get("status") == "auth_expired":
        raise ProfileError(AuthExpired.code)
    if ref := collector_ref(collector):
        resolve(db, db.conn, ref, collector["sourceUrl"], ai=True)


def expire(store, conn, exc, collector_id):
    profile = _lock_profile(store, conn, exc.profile_id)
    if not profile:
        return
    was_configured = profile["secret_state"] == "configured"
    changed = conn.execute(
        """UPDATE access_profiles SET secret_state='expired',updated_at=?
        WHERE id=? AND secret_state IN ('configured','expired') AND EXISTS
        (SELECT 1 FROM access_profile_secrets s WHERE s.profile_id=access_profiles.id AND s.generation=?)""",
        (utc_now(), exc.profile_id, exc.generation),
    )
    if changed.rowcount:
        paused = []
        if store.dialect.name == "postgresql":
            ref_id = """COALESCE(c.data #>> '{candidate,gatherSpec,sourceContext,accessProfileRef,profileId}',
                                 c.data #>> '{accessProfileRef,profileId}')"""
        else:
            ref_id = """COALESCE(json_extract(c.data, '$.candidate.gatherSpec.sourceContext.accessProfileRef.profileId'),
                                 json_extract(c.data, '$.accessProfileRef.profileId'))"""
        rows = conn.execute(
            f"""SELECT c.id FROM collectors c JOIN collector_schedules s ON c.id=s.collector_id
            WHERE s.enabled={store.dialect.bool_true()} AND {ref_id}=? AND NOT EXISTS
            (SELECT 1 FROM deleted_collectors d WHERE d.id=c.id) ORDER BY c.id"""
            + (" FOR UPDATE OF c" if store.dialect.name == "postgresql" else ""),
            (exc.profile_id,),
        ).fetchall()
        for row in rows:
            identity = row["id"]
            source = store.get_collector(identity, conn)
            if not source or (collector_ref(source) or {}).get("profileId") != exc.profile_id:
                continue
            schedule = store.ensure_schedule(identity, conn)["schedule"]
            if schedule["enabled"]:
                settings = {key: schedule[key] for key in DEFAULT_COLLECTOR_SCHEDULE}
                store.save_schedule(identity, {**settings, "enabled": False}, conn, pause_reason="auth_expired")
                paused.append(identity)
        if was_configured or paused:
            alert_queue.enqueue(store, conn, "auth_expired", exc.profile_id)
        store._append_audit_event(
            conn,
            tenant_id=get_settings().tenant_id,
            target_type="access_profile",
            target_id=exc.profile_id,
            audit={
                "action": "access_profile.expired",
                "actorId": "system",
                "requestId": "auth_expired_" + collector_id,
                "details": {
                    "collectorId": collector_id,
                    "generation": exc.generation,
                    "schedulePaused": collector_id in paused,
                    "pausedCollectorIds": paused,
                },
            },
            before_digest=None,
            after_digest=None,
        )


def credential_material(auth_type, key, secret):
    """Return the injected header value and the exact patterns used by all export guards."""
    if auth_type == "cookie_session" and key is None:
        header = cookie_header(secret)
        values = [header, *secret.values(), *(f"{k}={v}" for k, v in secret.items())]
    elif auth_type == "cookie_session":
        header = None
        values = [c["value"] for c in secret]
        values += [key + "=" + v for v in values]
    elif auth_type == "basic":
        raw = secret["username"] + ":" + secret["password"]
        header = "Basic " + base64.b64encode(raw.encode()).decode()
        values = [secret["username"], secret["password"], raw, header]
    else:
        header = ("Bearer " if auth_type == "bearer" else "") + secret
        values = [secret, header]

    variants = set()
    for value in values:
        for encoded in (value, base64.b64encode(value.encode()).decode(), base64.urlsafe_b64encode(value.encode()).decode()):
            escaped_json = json.dumps(encoded)[1:-1]
            variants.update((
                encoded, encoded.rstrip("="), html.escape(encoded), html.escape(encoded, quote=False),
                escaped_json, escaped_json.replace("/", r"\/"),
            ))
            for escaped in (quote(encoded), quote(encoded, safe=""), quote_plus(encoded)):
                variants.add(escaped)
                variants.add(re.sub(r"%[0-9A-F]{2}", lambda m: m[0].lower(), escaped))
    return header, sorted((v.encode() for v in variants if v), key=len, reverse=True)


# Profile values are printable ASCII. Decode only the escapes that can reconstruct them.
_JSON_ESCAPE = re.compile(rb'\\(?:u00([0-7][0-9a-fA-F])|(["\\/]))')


def decoded_secret_hit(body, variants):
    # Decode a shadow copy only. Never pass decoded markup or JSON to the renderer.
    for _ in range(2):
        decoded = body
        if b"&" in decoded:
            decoded = html.unescape(decoded.decode("utf-8", "replace")).encode("utf-8")
        if b"\\" in decoded:
            decoded = _JSON_ESCAPE.sub(lambda m: m[2] or bytes([int(m[1], 16)]), decoded)
        if decoded == body:
            break
        if any(variant in decoded for variant in variants):
            return True
        body = decoded
    return False


class CredentialProvider:
    def __init__(self, shape, identity, generation, secret, *, store=None):
        self.store = store
        self.shape, self.identity, self.generation = shape, identity, generation
        self.cookies = secret if shape.authType == "cookie_session" and shape.injectionSpec.name else []
        self.expired = False
        self.redacted = False
        self.key = shape.injectionSpec.name
        self.value, self.variants = credential_material(shape.authType, self.key, secret)

    def scrub(self, body):
        for variant in self.variants:
            if variant in body:
                self.redacted = True
                body = body.replace(variant, b"[redacted]")
        if decoded_secret_hit(body, self.variants):
            self.redacted = True
            return b"[redacted]"
        return body

    def check(self):
        if self.expired:
            raise AuthExpired(self.identity, self.generation)

    def _is_current(self):
        with self.store.connect() as conn:
            return (
                conn.execute(
                    """SELECT 1 FROM access_profiles p JOIN access_profile_secrets s ON p.id=s.profile_id AND p.version=s.version
                    WHERE p.id=? AND p.secret_state='configured' AND s.generation=?""",
                    (self.identity, self.generation),
                ).fetchone()
                is not None
            )

    async def check_hop(self):
        self.check()
        if self.store is not None and not await asyncio.to_thread(self._is_current):
            raise ProfileError()
        self.check()

    def headers(self, url):
        self.check()
        if not self.shape.matches(url):
            return {}
        if self.shape.injectionSpec.cookieNames:
            return {"Cookie": self.value}
        if self.cookies:
            parts = urlsplit(url)
            for c in sorted(self.cookies, key=lambda c: -len(c["path"])):
                if c["host"] in (None, parts.hostname) and within(parts.path or "/", c["path"]):
                    return {"Cookie": self.key + "=" + c["value"]}
            return {}
        return {self.key: self.value}

    def probe(self, status, redirect=None):
        if status in (401, 403):
            self.expired = True
        if redirect:
            parts = urlsplit(redirect)
            path = unquote(parts.path).lower()
            probe = self.shape.authProbe
            login = any(within(path, p.lower()) for p in probe.loginPaths) or re.search(r"/(login|signin|sso)([./;]|$)", path)
            sso = origin(redirect) in map(origin, probe.ssoOrigins) or re.search(r"(^|\.)(sso|login|idp|auth)\.", parts.hostname or "")
            if login or (sso and origin(redirect) not in map(origin, self.shape.allowedOrigins)):
                self.expired = True
        self.check()
