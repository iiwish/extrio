"""One job's resolved route, kept separate from persisted job and rule data."""

import asyncio
import json
import ssl

import httpx

from extrio import network_controls, proxy_pools
from extrio.access_profiles import credential_material, decoded_secret_hit
from extrio.config import get_settings


class Egress:
    def __init__(self, store, cipher, config, nodes, limits):
        self.store = store
        self.cipher = cipher
        self.mode = config["egressPolicy"]["mode"]
        self.override = config["rateLimitOverride"] or {}
        self.host_limits = config.get("hostLimits", {})
        self.nodes = nodes
        self.limits = limits
        self.current = nodes[0] if nodes else None
        self._variants = {}
        if not nodes and self.mode != "direct":
            raise network_controls.NetworkError("PROXY_UNAVAILABLE", 409)

    def summary(self):
        return network_controls.summary(self.mode, self.current)

    def available(self, node):
        # A different run may trip a node, or an administrator may disable or
        # replace it while this job waits on a rate gate. Never use stale auth.
        with self.store.connect() as conn:
            row = conn.execute(
                """SELECT e.state, e.updated_at, p.enabled FROM proxy_endpoints e
                   JOIN proxy_pools p ON p.id=e.pool_id WHERE e.id=?""",
                (node["id"],),
            ).fetchone()
        if not row or not row["enabled"] or row["updated_at"] != node["updated_at"]:
            return False
        node["state"] = row["state"]
        return row["state"] in ("healthy", "degraded")

    def proxy(self, node):
        ip = proxy_pools.address(node["host"], node["port"], get_settings().proxy_host_allowlist)
        auth = None
        if node["auth_encrypted"]:
            secret = json.loads(self.cipher.decrypt(node["auth_encrypted"]))
            auth = secret["username"], secret["password"]
            self._variants[node["id"]] = credential_material("basic", "", secret)[1]
        url = httpx.URL(scheme=node["scheme"], host=ip, port=node["port"])
        return httpx.Proxy(url, auth=auth, ssl_context=ssl.create_default_context() if node["scheme"] == "https" else None)

    def scrub(self, node, data):
        variants = self._variants.get(node["id"])
        if not variants:
            return data
        for variant in variants:
            data = data.replace(variant, b"[redacted]")
        return b"[redacted]" if decoded_secret_hit(data, variants) else data

    async def record(self, node, error=None):
        if error or node["state"] != "healthy":
            result = await asyncio.to_thread(proxy_pools.record_health, self.store, node, error)
            node["state"] = result["state"]
        if not error:
            self.current = node


def origin_context(*, compatibility: bool) -> ssl.SSLContext:
    context = httpx.create_ssl_context(verify=True, trust_env=False)
    if compatibility:
        context.minimum_version = max(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        context.set_ecdh_curve("prime256v1")
    return context


def tunnel_context(tls_name: str, *, compatibility: bool) -> ssl.SSLContext:
    # httpcore verifies a CONNECT tunnel against the CONNECT authority. That
    # authority is a pinned IP here. Verify the origin's DNS name and send its
    # SNI instead. Each context is private to that origin and TLS policy.
    context = origin_context(compatibility=compatibility)
    wrap = context.wrap_bio

    def wrap_origin(incoming, outgoing, **kwargs):
        return wrap(incoming, outgoing, **(kwargs | {"server_hostname": tls_name}))

    context.wrap_bio = wrap_origin
    return context
