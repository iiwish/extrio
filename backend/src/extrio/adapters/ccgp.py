"""Verified anonymous publisher endpoints for otherwise non-navigable JS pagers."""

import re
from urllib.parse import parse_qs, urlsplit, urlunsplit

from bs4 import BeautifulSoup


def ccgp_search_hosts(url: str) -> set[str]:
    p = urlsplit(url)
    query = parse_qs(p.query)
    fixed = {'searchtype': ['1'], 'timeType': ['4'], 'searchchannel': ['0'], 'dbselect': ['bidx'], 'bidSort': ['1'], 'pinMu': ['0']}
    if (p.scheme not in {'http', 'https'} or p.hostname != 'search.ccgp.gov.cn' or p.path != '/bxsearch'
            or p.username or p.password or p.port not in {None, 80 if p.scheme == 'http' else 443}
            or set(query) != {*fixed, 'page_index'} or any(query.get(k) != v for k, v in fixed.items())
            or len(query['page_index']) != 1 or not re.fullmatch('[1-9][0-9]{0,5}', query['page_index'][0])):
        return set()
    return {'search.ccgp.gov.cn', 'www.ccgp.gov.cn'}


def ccgp_window_truncated(url: str, html: str, oldest: str, window_start: str) -> bool:
    p = urlsplit(url)
    return bool(p.hostname == 'www.ccgp.gov.cn' and re.fullmatch(r'/cggg/zygg/index_24\.htm', p.path)
                and 'search.ccgp.gov.cn/bxsearch' in html and oldest >= window_start)


def public_list_response_issue(url: str, response: str) -> str | None:
    if urlsplit(url).hostname not in {'search.ccgp.gov.cn', 'www.ccgp.gov.cn'}:
        return None
    soup = BeautifulSoup(response, 'html.parser')
    title = soup.title.get_text(strip=True) if soup.title else ''
    if title.startswith(('频繁访问', '访问过于频繁')) or (
            '您的访问过于频繁' in soup.get_text() and not soup.select_one('ul.vT-srch-result-list-bid')):
        return 'source_rate_limited'
    return None


def requires_pagination_browser(html: str, url: str) -> bool:
    if urlsplit(url).hostname != 'www.ccgp.gov.cn':
        return False
    soup = BeautifulSoup(html, 'html.parser')
    return bool(soup.select_one('p.pager') and any('Pager(' in node.get_text() for node in soup.select('script:not([src])')))


def ccgp_notice(url: str) -> bool:
    p = urlsplit(url)
    return (p.scheme in {"http", "https"} and p.hostname == "www.ccgp.gov.cn" and not p.username and not p.password
            and p.port in {None, 443 if p.scheme == 'https' else 80}
            and bool(re.fullmatch(r"/cggg/[a-z]+/[a-z]+/\d{6}/t\d{8}_\d+\.htm", p.path)))


def https_original(url: str) -> str:
    if not ccgp_notice(url):
        raise ValueError('unexpected_original_notice_url')
    p = urlsplit(url)
    return urlunsplit(('https', 'www.ccgp.gov.cn', p.path, p.query, ''))
