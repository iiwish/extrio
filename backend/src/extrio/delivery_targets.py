"""Reusable database destinations. Cleartext credentials exist only at the driver boundary."""

import os
import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from extrio.config import get_settings
from extrio.credentials import validate_stored_credentials
from extrio.store import utc_now

IDENTIFIER = r"^[A-Za-z_][A-Za-z0-9_]{0,62}$"
CONNECTION_FIELDS = ("host", "port", "databaseName", "username", "kind", "sslMode")


class TargetConfigurationError(ValueError):
    """Permanent binding failure. Use only fixed public messages, never target or driver data."""


class Target(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    kind: Literal["postgres", "mysql"]
    host: str = Field(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9.-]+$")
    port: int = Field(ge=1, le=65535)
    databaseName: str = Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$")
    schemaName: str
    username: str = Field(min_length=1, max_length=128, pattern=r"^[^\s/:\x00]+$")
    sslMode: Literal["require", "prefer", "disable"] = "require"
    enabled: bool = True


def allowed_host(kind, host, port):
    field = f"{kind}_sink_hosts"
    hosts = os.getenv("EXTRIO_" + field.upper(), getattr(get_settings(), field))
    return bool(re.fullmatch(r"[a-zA-Z0-9.-]+", host)) and f"{host.lower()}:{port}" in {entry.strip().lower() for entry in hosts.split(",")}


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(IDENTIFIER, value):
        raise ValueError("Invalid database identifier")
    return value


def view(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "host": row["host"],
        "port": row["port"],
        "databaseName": row["database_name"],
        "schemaName": row["schema_name"],
        "username": row["username"],
        "sslMode": row["ssl_mode"],
        "enabled": bool(row["enabled"]),
        "hasPassword": bool(row["password_encrypted"]),
        "lastTestedAt": row["last_tested_at"],
        "lastTestOk": None if row["last_test_ok"] is None else bool(row["last_test_ok"]),
        "lastTestError": row["last_test_error"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def load(store, target_id, *, lock=False):
    clause = " FOR UPDATE" if lock and store.dialect.name == "postgresql" else ""
    with store.connect() as conn:
        return conn.execute("SELECT * FROM delivery_targets WHERE id=?" + clause, (target_id,)).fetchone()


def validate_binding(row, sink_type):
    if not row:
        raise TargetConfigurationError("delivery target missing")
    if not row["enabled"]:
        raise TargetConfigurationError("delivery target disabled")
    if sink_type != row["kind"] + "_sink":
        raise TargetConfigurationError("delivery target engine does not match sink")
    if not allowed_host(row["kind"], row["host"], row["port"]):
        raise TargetConfigurationError("delivery target host or port not allowed")


def audit(db, actor, action, target_id, **details):
    db._append_audit_event(
        db.conn,
        tenant_id=actor["tenantId"],
        target_type="delivery_target",
        target_id=target_id,
        audit={**actor, "action": f"delivery_target.{action}", "details": details},
        before_digest=None,
        after_digest=None,
    )


class PasswordRequired(ValueError):
    pass


def save(db, cipher, actor, body, current=None):
    old = view(current) if current else {}
    values = {key: old[key] for key in Target.model_fields if key in old}
    values.update({key: value for key, value in body.items() if key != "password"})
    postgres = values.get("kind") == "postgres"
    values.setdefault("port", 5432 if postgres else 3306)
    if "schemaName" not in body and (not current or values["kind"] != old["kind"]):
        values["schemaName"] = "public" if postgres else ""
    config = Target.model_validate(values)
    if postgres:
        identifier(config.schemaName)
    if (not postgres and config.schemaName) or "://" in config.name or "\x00" in config.name:
        raise ValueError
    if body != {"enabled": False} and not allowed_host(config.kind, config.host, config.port):
        raise ValueError
    if current and any(old[key] != values[key] for key in CONNECTION_FIELDS) and "password" not in body:
        raise PasswordRequired
    token = current["password_encrypted"] if current else None
    if "password" in body:
        password = body["password"]
        if password is not None and (not isinstance(password, str) or len(password) > 4096 or "\x00" in password):
            raise ValueError
        if password:
            validate_stored_credentials(db, cipher, db.conn)
        token = cipher.encrypt(password) if password else None
    now = utc_now()
    args = (
        config.name,
        config.kind,
        config.host,
        config.port,
        config.databaseName,
        config.schemaName,
        config.username,
        token,
        config.sslMode,
        db.dialect.bool_param(config.enabled),
        now,
    )
    if current:
        target_id = current["id"]
        reset = "" if body.keys() <= {"name", "enabled"} else ",last_tested_at=NULL,last_test_ok=NULL,last_test_error=NULL"
        db.conn.execute(
            """UPDATE delivery_targets SET name=?,kind=?,host=?,port=?,database_name=?,schema_name=?,username=?,
               password_encrypted=?,ssl_mode=?,enabled=?,updated_at=?"""
            + reset
            + " WHERE id=?",
            (*args, target_id),
        )
    else:
        target_id = "target_" + uuid.uuid4().hex
        db.conn.execute(
            """INSERT INTO delivery_targets(name,kind,host,port,database_name,schema_name,username,password_encrypted,
               ssl_mode,enabled,updated_at,created_at,id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*args, now, target_id),
        )
    audit(db, actor, "updated" if current else "created", target_id, kind=config.kind, hasPassword=bool(token))
    return view(load(db, target_id))
