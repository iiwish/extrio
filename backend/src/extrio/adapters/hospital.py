"""Verified anonymous publisher endpoints for otherwise non-navigable JS pagers."""

import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup


def verified_empty_public_list(url: str, response: str) -> bool:
    parts = urlsplit(url)
    if (parts.hostname != 'www.zy91.com' or parts.path != '/content/get_article'
            or parse_qs(parts.query).get('cid') != ['193']):
        return False
    validate_hospital_list(url, response)
    return json.loads(response)['data']['list'] == []


def hospital_paging_script(html: str, url: str) -> str | None:
    parts = urlsplit(url)
    if parts.hostname != 'www.zy91.com' or parts.path != '/general/list' or parse_qs(parts.query).get('cid') != ['193']:
        return None
    soup = BeautifulSoup(html, 'html.parser')
    config = re.compile(r"pagedata\(\s*'\d+'\s*,\s*'193'\s*,\s*'pageBox'\s*,\s*'list'\s*,\s*'articles'\s*,\s*10\s*\)")
    if not any(config.search(node.get_text()) for node in soup.select('script:not([src])')):
        return None
    target = urljoin(url, '/public/cn/js/pagedata.js')
    return target if any(urljoin(url, node['src']) == target for node in soup.select('script[src]')) else None


def hospital_list_request(html: str, url: str, script: str) -> str | None:
    if not hospital_paging_script(html, url):
        return None
    # Recognize the publisher's literal GET wiring, never execute remote JavaScript.
    wiring = r"url:\s*'/content/get_article'\s*,\s*data:\s*\{page:page,cid:cid,cur:pagesize\}\s*,\s*method:\s*'get'"
    if not re.search(wiring, script) or "'/content/default/'" not in script:
        return None
    return urljoin(url, '/content/get_article?page=1&cid=193&cur=10')


def validate_hospital_list(url: str, response: str) -> None:
    parts = urlsplit(url)
    if parts.hostname != 'www.zy91.com' or parts.path != '/content/get_article':
        return
    data = json.loads(response)
    rows = data.get('data', {}).get('list')
    if data.get('code') != 1 or not isinstance(rows, list):
        raise ValueError('hospital_public_list_invalid_response')
    for row in rows:
        if (not isinstance(row, dict) or str(row.get('category_id')) != '193'
                or not re.fullmatch(r'[0-9]+', str(row.get('id', '')))):
            raise ValueError('hospital_public_list_invalid_identity')


def list_request(html: str, url: str, script: str) -> str:
    target = hospital_list_request(html, url, script)
    if not target:
        raise ValueError('hospital_public_pagination_script_changed')
    return target
