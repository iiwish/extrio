"""Operations webhooks. Persist only incident identifiers, never source data or HTTP diagnostics."""

import asyncio
import uuid
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, SecretStr, model_validator

from extrio.credentials import validate_stored_credentials
from extrio.delivery import DELIVERY_TIMEOUT_SECONDS, USER_AGENT, serialize_payload, sign_body
from extrio.network_controls import StrictModel
from extrio.source_network import SourceNetwork, SourceNetworkError, _private_hop
from extrio.store import utc_now

Event = Literal["auth_expired", "consecutive_failures", "proxy_pool_tripped", "schedule_overdue"]


class Channel(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2048)
    secret: SecretStr | None = Field(default=None, min_length=1, max_length=8192)
    events: list[Event] = Field(min_length=1, max_length=4)
    enabled: bool = True
    cooldownMinutes: int = Field(default=30, ge=1, le=10080)

    @model_validator(mode="after")
    def validate_channel(self):
        if not self.name.strip() or len(set(self.events)) != len(self.events):
            raise ValueError("invalid channel")
        if self.secret is not None and not self.secret.get_secret_value().strip():
            raise ValueError("invalid secret")
        return self


async def target(url):
    # Re-resolve for each delivery, then connect only to the preflighted IP.
    if not isinstance(url, str) or len(url) > 2048 or "#" in url or any(ord(ch) < 33 or ord(ch) == 127 for ch in url):
        raise ValueError("invalid URL")
    parts = urlsplit(url)
    if not parts.hostname or "%" in parts.netloc or parts.username is not None:
        raise ValueError("invalid authority")
    async with SourceNetwork({parts.hostname}) as network:
        return await network.target(url)


def view(store, row):
    # Webhook paths and queries can themselves be bearer capabilities.
    parts = urlsplit(row["url"])
    return {
        "id": row["id"], "name": row["name"], "urlOrigin": f"{parts.scheme}://{parts.netloc}",
        "hasSecret": row["secret_encrypted"] is not None, "enabled": bool(row["enabled"]),
        "events": store.dialect.decode_json(row["events_json"]), "cooldownMinutes": row["cooldown_minutes"],
        "lastSentAt": row["last_sent_at"], "lastError": row["last_error"],
        "createdAt": row["created_at"], "updatedAt": row["updated_at"],
    }


def load(conn, key, *, lock=False):
    clause = " FOR UPDATE" if lock and conn.dialect.name == "postgresql" else ""
    return conn.execute("SELECT * FROM ops_alert_channels WHERE id=?" + clause, (key,)).fetchone()


def audit_event(store, conn, audit, key, action, details):
    store._append_audit_event(
        conn, tenant_id=audit["tenantId"], target_type="ops_alert_channel", target_id=key,
        audit={**audit, "action": "ops_alert." + action, "details": details}, before_digest=None, after_digest=None,
    )


def change(store, cipher, audit, action, body, key=None):
    with store.transaction() as conn:
        existing = {}
        encrypted = None
        now = utc_now()
        if key:
            row = load(conn, key, lock=True)
            if not row:
                return None
            if action == "delete":
                conn.execute("DELETE FROM ops_alert_channels WHERE id=?", (key,))
                audit_event(store, conn, audit, key, action, {})
                return True
            existing = {k: v for k, v in view(store, row).items() if k in Channel.model_fields}
            existing["url"] = row["url"]
            encrypted = row["secret_encrypted"]
        data = Channel.model_validate(existing | body)
        if "secret" in body:
            validate_stored_credentials(store, cipher, conn)
            encrypted = cipher.encrypt(data.secret.get_secret_value()) if data.secret else None
        values = (data.name, data.url, encrypted, store.dialect.bool_param(data.enabled),
                  store.dialect.json_param(data.events), data.cooldownMinutes, now)
        if not key:
            key = "alert_" + uuid.uuid4().hex
            conn.execute("""INSERT INTO ops_alert_channels(name,url,secret_encrypted,enabled,events_json,
                cooldown_minutes,updated_at,created_at,id) VALUES(?,?,?,?,?,?,?,?,?)""", (*values, now, key))
        else:
            conn.execute("""UPDATE ops_alert_channels SET name=?,url=?,secret_encrypted=?,enabled=?,events_json=?,
                cooldown_minutes=?,updated_at=? WHERE id=?""", (*values, key))
            if data.url != existing["url"] or not data.enabled or data.events != existing["events"]:
                conn.execute("DELETE FROM ops_alert_dedup WHERE channel_id=? AND pending_at IS NOT NULL", (key,))
        audit_event(store, conn, audit, key, action, {"fields": sorted(body)})
        return view(store, load(conn, key))


async def _post(row, cipher):
    pinned, host, tls_name = await target(row["url"])
    body = serialize_payload({"eventType": row["event_type"], "resourceId": row["dedup_key"], "occurredAt": row["pending_at"]})
    headers = {"Host": host, "Content-Type": "application/json", "User-Agent": USER_AGENT}
    if row["secret_encrypted"]:
        secret = await asyncio.to_thread(cipher.decrypt, row["secret_encrypted"])
        headers["X-Extrio-Signature"] = sign_body(body, secret)
    async with httpx.AsyncClient(timeout=DELIVERY_TIMEOUT_SECONDS, trust_env=False, follow_redirects=False) as client:
        async with client.stream("POST", pinned, headers=headers, content=body, extensions={"sni_hostname": tls_name}) as response:
            # No response content is needed. Close the stream without reading any body bytes.
            return response.status_code


def _record(store, row, result, audit):
    with store.transaction() as conn:
        conn.execute("""UPDATE ops_alert_channels SET last_sent_at=COALESCE(?,last_sent_at),last_error=?
            WHERE id=? AND updated_at=?""", (utc_now() if result["ok"] else None, result["error"], row["channel_id"], row["updated_at"]))
        if audit:
            audit_event(store, conn, audit, row["channel_id"], "test", result)


async def deliver(store, cipher, row, audit=None):
    status = None
    private = _private_hop.set(True)
    try:
        async with asyncio.timeout(DELIVERY_TIMEOUT_SECONDS):
            status = await _post(row, cipher)
        error = None if 200 <= status < 300 else f"HTTP_{status}"
    except (SourceNetworkError, ValueError, httpx.InvalidURL):
        error = "TARGET_REJECTED"
    except (TimeoutError, httpx.TimeoutException):
        error = "TIMEOUT"
    except Exception:
        error = "DELIVERY_FAILED"
    finally:
        _private_hop.reset(private)
    result = {"ok": error is None, "statusCode": status, "error": error}
    await asyncio.to_thread(_record, store, row, result, audit)
    return result
