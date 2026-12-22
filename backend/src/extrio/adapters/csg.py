import re
import unicodedata
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from extrio.extraction import titles_consistent


def list_issues(records: list[dict]) -> list[dict]:
    if (any(str(record.get('listTitle', '')).endswith(('...', '…')) for record in records)
            and any(not record.get('publishedAt') for record in records)):
        return [{'code': 'LIST_DATE_REQUIRED', 'field': 'list.fields.publishedAt', 'stage': 'list',
                 'reason': 'CSG truncated titles require list publishedAt from span.Right span.Gray.'}]
    return []


def publisher_truncated_title_match(url: str, html: str, title: str, shown: str, published: str, record: dict) -> bool:
    """CSG truncates list labels; require three independent document checks."""
    if urlsplit(url).hostname != 'www.bidding.csg.cn' or record.get('detailUrl') != url or not shown.endswith(('...', '…')):
        return False
    prefix = re.sub(r'\s+', '', unicodedata.normalize('NFKC', shown.rstrip('. …')))
    full = re.sub(r'\s+', '', unicodedata.normalize('NFKC', title))
    if len(prefix) < 40 or not full.startswith(prefix):
        return False
    list_date = re.search(r'\d{4}-\d{2}-\d{2}', str(record.get('listPublishedAt') or record.get('publishedAt') or ''))
    detail_date = re.search(r'\d{4}-\d{2}-\d{2}', published)
    crumb = BeautifulSoup(html, 'html.parser').select_one('.W1200.Center.Top18')
    return bool(list_date and detail_date and list_date[0] == detail_date[0] and crumb
                and titles_consistent(title, crumb.get_text(' ', strip=True).rsplit('>', 1)[-1].strip()))
