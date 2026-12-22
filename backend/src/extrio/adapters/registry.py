"""Exact-host site policies. Unregistered sources receive no privileged behavior."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from extrio.adapters import ccgp, csg, eps, hospital
from extrio.adapters.documents import OfficialDocuments
from extrio.adapters.normalization import project_key
from extrio.source_network import SourceNetworkError


class SiteAdapter(Protocol):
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


def adapter_for(url: str) -> SiteAdapter:
    return next((adapter for adapter in ADAPTERS if adapter.match(url)), DEFAULT)


def redirect_upgrade(url: str, target: str) -> str | None:
    return adapter_for(url).redirect_upgrade_hook(url, target)
