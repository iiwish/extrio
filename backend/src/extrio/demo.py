from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(prefix="/demo", tags=["Local demo source"])


NOTICES = [
    (
        "4f82",
        "Python 3.12.9 Security Advisory & Release Notes",
        "Python Security Response Team",
        "CPython",
        "2026-08-30T09:20:00+08:00",
        "9.8",
    ),
    (
        "a19c",
        "PostgreSQL 16.7 Cumulative Bugfix & Security Release",
        "PostgreSQL Global Development Group",
        "Core Server",
        "2026-08-30T08:45:00+08:00",
        "7.5",
    ),
    (
        "93d1",
        "Kubernetes v1.32.2 Changelog & API Deprecation Notice",
        "Kubernetes Release Team",
        "Control Plane",
        "2026-08-29T17:18:00+08:00",
        "8.1",
    ),
    ("broken", "DuckDB 1.2.1 Maintenance Release Notice", "", "Storage Engine", "2026-08-29T16:02:00+08:00", "N/A"),
]


def _render_advisory_list(page: int = 1) -> str:
    start = (max(page, 1) - 1) * 2
    rows = NOTICES[start : start + 2]
    items = "".join(
        f'<li data-id="{code}"><a class="advisory-title" href="/demo/advisories/{code}">{title}</a>'
        f'<time datetime="{published}">{published[:10]}</time></li>'
        for code, title, _publisher, _component, published, _score in rows
    )
    next_link = f'<a class="pagination-next" href="/demo/advisories?page={page + 1}">下一页</a>' if start + 2 < len(NOTICES) else ""
    return f"""<!doctype html><html lang="zh-CN"><head><title>Extrio 真实采集演示源</title></head>
    <body><main><h1>发布日志与安全通告演示源</h1><ul class="advisory-list">{items}</ul>{next_link}</main></body></html>"""


def _render_advisory_detail(code: str) -> str:
    notice = next((row for row in NOTICES if row[0] == code), None)
    if notice is None:
        return "<h1>Not found</h1>"
    _code, title, publisher, component, published, score = notice
    publisher_html = f'<span data-field="publisher">{publisher}</span>' if publisher else ""
    content = "这是用于验证 Extrio Playwright 探索与确定性运行闭环的可重复公开安全通告与发布日志演示页面。"
    return f"""<!doctype html><html lang="zh-CN"><head><title>{title}</title></head><body>
    <article class="advisory"><h1 class="advisory-title">{title}</h1><div class="meta">{publisher_html}
    <span data-field="component">{component}</span><time datetime="{published}">{published[:10]}</time></div>
    <p class="advisory-severity">CVSS：<span class="score">{score}</span></p>
    <div class="advisory-content">{content}</div></article></body></html>"""


def _render_tender_list(page: int = 1) -> str:
    start = (max(page, 1) - 1) * 2
    rows = NOTICES[start : start + 2]
    items = "".join(
        f'<li data-id="{code}"><a class="notice-title" href="/demo/tenders/{code}">{title}</a>'
        f'<time datetime="{published}">{published[:10]}</time></li>'
        for code, title, _publisher, _component, published, _score in rows
    )
    next_link = f'<a class="pagination-next" href="/demo/tenders?page={page + 1}">下一页</a>' if start + 2 < len(NOTICES) else ""
    return f"""<!doctype html><html lang="zh-CN"><head><title>Extrio 真实采集演示源</title></head>
    <body><main><h1>发布日志与安全通告演示源</h1><ul class="notice-list">{items}</ul>{next_link}</main></body></html>"""


def _render_tender_detail(code: str) -> str:
    notice = next((row for row in NOTICES if row[0] == code), None)
    if notice is None:
        return "<h1>Not found</h1>"
    _code, title, publisher, component, published, score = notice
    buyer_html = f'<span data-field="buyer">{publisher}</span>' if publisher else ""
    return f"""<!doctype html><html lang="zh-CN"><head><title>{title}</title></head><body>
    <article class="notice"><h1 class="notice-title">{title}</h1><div class="meta">{buyer_html}
    <span data-field="region">{component}</span><time datetime="{published}">{published[:10]}</time></div>
    <p class="notice-budget">CVSS：<span class="amount">{score}</span></p>
    <div class="notice-content">这是用于验证 Extrio Playwright 探索与确定性运行闭环的可重复公开页面。</div></article></body></html>"""


@router.get("/advisories", response_class=HTMLResponse)
def advisory_list(page: int = 1) -> str:
    return _render_advisory_list(page=page)


@router.get("/advisories/{code}", response_class=HTMLResponse)
def advisory_detail(code: str) -> str:
    return _render_advisory_detail(code)


@router.get("/tenders", response_class=HTMLResponse)
def tender_list(page: int = 1) -> str:
    return _render_tender_list(page=page)


@router.get("/tenders/{code}", response_class=HTMLResponse)
def tender_detail(code: str) -> str:
    return _render_tender_detail(code)
