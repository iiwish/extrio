"""Explicit administrator probes do not change credential or schedule state."""

from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from socksio.exceptions import SOCKSError

from extrio import access_profiles as profiles
from extrio import network_controls, sites
from extrio.egress import Egress
from extrio.security import normalize_source_url
from extrio.source_network import SourceNetwork, SourceNetworkError


def prepare(store, cipher, key, url):
    with store.read_transaction() as conn:
        data = profiles.get(store, conn, key)
        if not isinstance(url, str) or len(url) > 2048 or url.strip() != url or not profiles.shape_of(data).matches(url):
            raise ValueError("invalid target")
        _, host = normalize_source_url(url, has_access_profile=True)
        ref = dict(profileId=key, version=data["version"], shapeDigest=data["shapeDigest"])
        # Routing is a source property. A shared profile must never silently bypass a bound proxy.
        bindings = conn.execute(f"""SELECT c.egress_policy_json FROM collectors c WHERE {sites._profile(store)}=?
            AND NOT EXISTS (SELECT 1 FROM deleted_collectors d WHERE d.id=c.id)""", (key,)).fetchall()
        policies = [store.dialect.decode_json(row["egress_policy_json"]) for row in bindings]
        if any(policy != policies[0] for policy in policies):
            raise network_controls.NetworkError()
        policy = policies[0] if policies else {"mode": "direct"}
        nodes = network_controls.resolve_route(store, conn, policy, authenticated=True)
        limits = network_controls.settings_for(store, connection=conn)
        host_limits = {host: sites.effective_rate_limit(store, conn, host, limits)}
        config = {"egressPolicy": policy, "rateLimitOverride": None, "hostLimits": host_limits}
    provider = profiles.provider(store, cipher, ref, url)
    if not provider.headers(url):
        raise ValueError("credential unavailable for this path")
    return provider, Egress(store, cipher, config, nodes, lambda: limits)


def redirect_location(url, location):
    if not location or "\\" in location or len(location) > 2048:
        return None
    parts = urlsplit(urljoin(url, location))
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.port == 0:
        return None
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", "", ""))


async def verify(url, provider, route):
    start = monotonic()
    status = location = None
    expired = ok = False
    try:
        async with SourceNetwork({urlsplit(url).hostname}, credentials=provider, egress=route, request_timeout=10) as network:
            status, raw = await network.verify_credentials(url)
            location = redirect_location(url, raw)
            provider.probe(status, location)
            ok = 200 <= status < 300
            summary = "验证请求成功" if ok else "验证地址返回非成功状态"
    except profiles.AuthExpired:
        expired = True
        summary = "来源拒绝访问或要求重新登录"
    except profiles.ProfileError:
        raise
    except (ValueError, OSError, SourceNetworkError, httpx.HTTPError, httpx.InvalidURL, SOCKSError, network_controls.NetworkError):
        summary = "验证地址不可达或未通过网络安全检查"
    return {
        "ok": ok, "statusCode": status, "authSuspectedExpired": expired, "redirectLocation": location,
        "latencyMs": int((monotonic() - start) * 1000), "summary": summary,
    }


def audit(store, actor, provider, result):
    details = {key: result[key] for key in ("ok", "statusCode", "authSuspectedExpired", "latencyMs")}
    with store.transaction() as conn:
        store._append_audit_event(
            conn, tenant_id=actor["tenantId"], target_type="access_profile", target_id=provider.identity,
            audit={**actor, "action": "access_profile.verify", "details": {**details, "generation": provider.generation}},
            before_digest=None, after_digest=None,
        )
