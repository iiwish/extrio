"""Signed publisher profiles. Envelopes are derived evidence, never original DOM."""

import re
from urllib.parse import urlsplit

from extrio.source_network import SourceNetworkError

RESOLUTION = "official_notice_v1"
RESOLUTION_V2 = 'official_notice_v2'
RESOLUTION_V3 = 'official_notice_v3'
ORIGINAL_DATE_PROFILES = {RESOLUTION_V2, RESOLUTION_V3}
PROFILES = {
    "czzx.fudan.edu.cn": ("h1.arti_title::text", ".arti_update::text", ".wp_articlecontent", "www.ccgp.gov.cn"),
    "ztb.xmu.edu.cn": (".ctitle h1::text", ".ctitle .info i::text", ".ccontent", "www.ccgp.gov.cn"),
    "www.gdebidding.com": ("", "", "", "eps.gdebidding.com"),
}
ENTRY_PATHS = {'czzx.fudan.edu.cn': '/cggg/list.htm', 'ztb.xmu.edu.cn': '/cghw/index.chtml',
               'www.gdebidding.com': '/cgxx/index.jhtml'}
GUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def supports_resolution(url: str) -> bool:
    p = urlsplit(url)
    return p.hostname in ENTRY_PATHS and p.path == ENTRY_PATHS[p.hostname]


def profile_hosts(source_url: str) -> set[str]:
    host = urlsplit(source_url).hostname or ""
    return {host, PROFILES[host][3]} if host in PROFILES else {host}


def validate_resolution(spec: dict) -> None:
    detail = spec["collect"].get("detail", {})
    if not detail.get("resolution"):
        return
    entry = spec["sourceContext"]["entrypoints"][0]
    if (detail["resolution"] not in {RESOLUTION, RESOLUTION_V2, RESOLUTION_V3} or not supports_resolution(entry)
            or (detail['resolution'] == RESOLUTION_V3 and urlsplit(entry).hostname != 'www.gdebidding.com')
            or set(spec["sourceContext"]["allowedHosts"]) != profile_hosts(entry)
            or detail["responseType"] != "json" or detail.get("transport", "http") != "http"):
        raise SourceNetworkError("invalid_official_resolution_scope")
    if any(not f["selector"].startswith("jsonpath:") for f in detail["fields"].values()):
        raise SourceNetworkError("official_resolution_requires_json_fields")


def date_text(value: str) -> str:
    from datetime import date

    match = re.search(r"(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})", value)
    return date(*map(int, match.groups())).isoformat() if match else ""


def _list_title(record: dict) -> str:
    # Frozen tender rules use title. A separate listTitle takes precedence even when empty.
    return record["listTitle"] if "listTitle" in record else record.get("title", "")
