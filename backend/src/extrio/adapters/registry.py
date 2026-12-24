"""Exact-host site policies. Unregistered sources receive no privileged behavior."""

import inspect
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from importlib import metadata
from types import MappingProxyType
from typing import Protocol
from urllib.parse import urlsplit

from extrio.adapters import ccgp, csg, eps, hospital
from extrio.adapters.documents import OfficialDocuments
from extrio.adapters.normalization import project_key
from extrio.config import adapter_plugin_names, get_settings
from extrio.source_network import SourceNetworkError


class SiteAdapter(Protocol):
    host: str

    def match(self, url: str) -> bool: ...
    def prefer_static_http(self) -> bool: ...
    redirect_upgrade_hook: Callable[[str, str], str | None]
    list_response_validator: Callable[[str, str], None]
    detail_resolver: Callable[..., OfficialDocuments]
    title_normalizer: Callable[[str], str]
    list_issue: Callable[[str, str], str | None]
    verified_empty: Callable[[str, str], bool]
    archive_hosts: Callable[[str], set[str]]
    window_truncated: Callable[[str, str, str, str], bool]
    requires_browser: Callable[[str, str], bool]
    paging_script: Callable[[str, str], str | None]
    list_request: Callable[[str, str, str], str | None]
    list_issues: Callable[[list[dict]], list[dict]]
    truncated_title_match: Callable[..., bool]
    resolved_title_matches: Callable[[str, dict, dict], bool]


def _unsupported(*args, **kwargs):
    raise SourceNetworkError("invalid_official_resolution_scope")


def _upgrade_original(url: str, target: str) -> str | None:
    if urlsplit(url).path.startswith('/_redirect') and ccgp.ccgp_notice(target):
        return ccgp.https_original(target)
    return None


@dataclass(frozen=True)
class HostAdapter:
    host: str
    static: bool = False
    redirect_upgrade_hook: Callable[[str, str], str | None] = lambda url, target: None
    list_response_validator: Callable[[str, str], None] = lambda url, html: None
    resolver_factory: Callable[..., OfficialDocuments] = _unsupported
    title_normalizer: Callable[[str], str] = str
    list_issue: Callable[[str, str], str | None] = lambda url, html: None
    verified_empty: Callable[[str, str], bool] = lambda url, html: False
    archive_hosts: Callable[[str], set[str]] = lambda url: set()
    window_truncated: Callable[[str, str, str, str], bool] = lambda *args: False
    requires_browser: Callable[[str, str], bool] = lambda html, url: False
    paging_script: Callable[[str, str], str | None] = lambda html, url: None
    list_request: Callable[[str, str, str], str | None] = lambda html, url, script: None
    list_issues: Callable[[list[dict]], list[dict]] = lambda records: []
    truncated_title_match: Callable[..., bool] = lambda *args: False
    resolved_title_matches: Callable[[str, dict, dict], bool] = lambda *args: False

    def detail_resolver(self, network, source_url: str, write, *, profile: str) -> OfficialDocuments:
        return self.resolver_factory(network, source_url, write, profile=profile, title_normalizer=self.title_normalizer)

    def match(self, url: str) -> bool:
        return urlsplit(url).hostname == self.host

    def prefer_static_http(self) -> bool:
        return self.static


DEFAULT = HostAdapter('')
ADAPTERS: tuple[SiteAdapter, ...] = (
    HostAdapter('czzx.fudan.edu.cn', static=True, redirect_upgrade_hook=_upgrade_original,
                resolver_factory=OfficialDocuments, title_normalizer=project_key),
    HostAdapter('ztb.xmu.edu.cn', static=True, resolver_factory=OfficialDocuments, title_normalizer=project_key),
    HostAdapter('www.gdebidding.com', static=True, resolver_factory=OfficialDocuments),
    HostAdapter('eps.gdebidding.com', resolved_title_matches=eps.resolved_title_matches),
    HostAdapter('search.ccgp.gov.cn', static=True, archive_hosts=ccgp.ccgp_search_hosts, list_issue=ccgp.public_list_response_issue),
    HostAdapter('www.ccgp.gov.cn', static=True, requires_browser=ccgp.requires_pagination_browser,
                list_issue=ccgp.public_list_response_issue, window_truncated=ccgp.ccgp_window_truncated),
    HostAdapter('www.zy91.com', paging_script=hospital.hospital_paging_script, list_request=hospital.list_request,
                list_response_validator=hospital.validate_hospital_list, verified_empty=hospital.verified_empty_public_list),
    HostAdapter('www.bidding.csg.cn', static=True, list_issues=csg.list_issues, truncated_title_match=csg.publisher_truncated_title_match),
)


class AdapterPluginError(ValueError):
    """An explicitly enabled site adapter could not be registered safely."""


@dataclass(frozen=True)
class SiteAdapterRegistry:
    allowlist: str
    by_host: Mapping[str, SiteAdapter]

    def adapter_for(self, url: str) -> SiteAdapter:
        # A plugin's match predicate may narrow its route, never widen it.
        adapter = self.by_host.get(urlsplit(url).hostname or "")
        return adapter if adapter is not None and adapter.match(url) else DEFAULT


_BUILTIN_NAMES = {"ccgp", "csg", "eps", "hospital"} | {adapter.host for adapter in ADAPTERS}
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# Positional arguments supplied by the runtime. Validate binding without running hooks.
_HOOK_ARITY = {
    "match": 1, "prefer_static_http": 0, "redirect_upgrade_hook": 2, "list_response_validator": 2,
    "title_normalizer": 1, "list_issue": 2, "verified_empty": 2,
    "archive_hosts": 1, "window_truncated": 4, "requires_browser": 2, "paging_script": 2,
    "list_request": 3, "list_issues": 1, "truncated_title_match": 6, "resolved_title_matches": 3,
}


def _check_signature(callback, hook: str, arity: int, **kwargs) -> None:
    # The default title converter is a built-in type without an inspectable signature.
    if hook == "title_normalizer" and callback is str:
        return
    deferred = (inspect.iscoroutinefunction, inspect.isasyncgenfunction, inspect.isgeneratorfunction)
    if not callable(callback) or any(check(callback) or check(callback.__call__) for check in deferred):
        raise TypeError(f"{hook} must be a synchronous callable")
    try:
        inspect.signature(callback).bind(*([None] * arity), **kwargs)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"incompatible signature for {hook}: {exc}") from exc


def _load_plugin(ep: metadata.EntryPoint) -> tuple[str, SiteAdapter]:
    try:
        adapter = ep.load()
        if inspect.isclass(adapter) or (callable(adapter) and not hasattr(adapter, "match")):
            _check_signature(adapter, "factory", 0)
            adapter = adapter()
        if inspect.isclass(adapter):
            raise TypeError("factory must return an adapter instance")
        if getattr(adapter, "name", ep.name) != ep.name:
            raise ValueError("adapter name must match its entry point")
        host = getattr(adapter, "host", None)
        if not isinstance(host, str) or len(host) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
            raise ValueError("host must be an exact lowercase ASCII hostname")
        for hook, arity in _HOOK_ARITY.items():
            _check_signature(getattr(adapter, hook, None), hook, arity)
        _check_signature(getattr(adapter, "detail_resolver", None), "detail_resolver", 3, profile=None)
        if isinstance(adapter, HostAdapter):
            _check_signature(adapter.resolver_factory, "resolver_factory", 3, profile=None, title_normalizer=None)
            if not isinstance(adapter.static, bool):
                raise TypeError("static must be a bool")
        return host, adapter
    except Exception as exc:
        raise AdapterPluginError(f"Cannot load site adapter {ep.name!r}: {exc}") from exc


def load_adapter_registry(
    allowlist: str = "", *, entry_points: Callable[..., Iterable[metadata.EntryPoint]] | None = None,
) -> SiteAdapterRegistry:
    """Build a fresh registry. Resolve the entire allowlist before importing any plugin."""
    names = adapter_plugin_names(allowlist)
    routes = {adapter.host: adapter for adapter in ADAPTERS}
    if not names:
        return SiteAdapterRegistry(allowlist, MappingProxyType(routes))

    selected = {}
    for name in names:
        if name in _BUILTIN_NAMES:
            raise AdapterPluginError(f"Site adapter name {name!r} is reserved for a built-in")
    provider = entry_points if entry_points is not None else metadata.entry_points
    for ep in provider(group="extrio.site_adapters"):
        if ep.name not in names:
            continue
        if ep.name in selected:
            raise AdapterPluginError(f"Duplicate extrio.site_adapters entry points for {ep.name!r}")
        selected[ep.name] = ep
    for name in names:
        if name not in selected:
            raise AdapterPluginError(f"Missing extrio.site_adapters entry point for {name!r}")

    for name in names:
        host, adapter = _load_plugin(selected[name])
        if host in routes:
            raise AdapterPluginError(f"Site adapter {name!r} conflicts with an existing route for {host!r}")
        routes[host] = adapter
    return SiteAdapterRegistry(allowlist, MappingProxyType(routes))


def adapter_for(url: str) -> SiteAdapter:
    return get_settings().site_adapters().adapter_for(url)


def redirect_upgrade(url: str, target: str) -> str | None:
    return adapter_for(url).redirect_upgrade_hook(url, target)
