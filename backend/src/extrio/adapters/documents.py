"""Signed publisher profiles. Envelopes are derived evidence, never original DOM."""

import asyncio
import hashlib
import json
import re
import sys
import unicodedata
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, UnicodeDammit

from extrio.adapters.ccgp import ccgp_notice, https_original
from extrio.adapters.eps import EpsResolver, resolved_title_matches
from extrio.adapters.normalization import corroborated_project_key, project_key
from extrio.adapters.profiles import (
    ORIGINAL_DATE_PROFILES,
    PROFILES,
    RESOLUTION,
    _list_title,
    date_text,
    profile_hosts,
    supports_resolution,
)
from extrio.extraction import article_text, bounded_article, selector_value, titles_consistent
from extrio.source_network import SourceNetworkError


def text(node) -> str:
    if not node:
        return ""
    for child in node.select("script,style,noscript"):
        child.decompose()
    return " ".join(node.get_text(" ", strip=True).split())


def notice_kinds(title):
    return ({'gzgg'} if any(word in title for word in ('更正', '澄清')) else {'zbgg', 'cjgg'}
                      if any(word in title for word in ('中标', '成交')) else {'fqgg', 'qtgg'}
                      if any(word in title for word in ('废标', '终止')) else {'gkzb', 'jzxcs', 'jzxtp', 'xjgg', 'qtgg'})


def original_identity(title: str, original_title: str, url: str, html: str, host: str) -> bool:
    kind = urlsplit(url).path.split('/')[3]
    expected_kinds = notice_kinds(title)
    if kind not in expected_kinds:
        return False
    if titles_consistent(title, original_title):
        return True
    if host != "ztb.xmu.edu.cn":
        return False
    stem = re.sub(r"(?:采购信息|采购更正信息|更正信息)(?:[（(]第[一二三四五六七八九十0-9]+次[）)])?$", "", title)
    expected = "gzgg" if "更正信息" in title else "procurement"
    kind = urlsplit(url).path.split("/")[3]
    stage_ok = kind == expected if expected == "gzgg" else kind in {"gkzb", "jzxcs", "jzxtp", "xjgg"}
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    for node in soup.select("div.table td.title"):
        sibling = node.find_next_sibling("td")
        if sibling:
            fields[text(node)] = text(sibling)
    return bool(stem != title and stem in original_title and stage_ok and fields.get("采购单位") == "厦门大学"
                and (titles_consistent(stem, fields.get("采购项目名称", "")) or any(
                    titles_consistent(stem + suffix, original_title) for suffix in ("公开招标公告", "采购项目公开招标公告"))))


def original_identity_v2(title, original_title, url, soup, host, landing_body, normalize):
    if urlsplit(url).path.split('/')[3] not in notice_kinds(title):
        raise ValueError('linked_original_project_or_stage_mismatch')
    fields = {text(n): text(n.find_next_sibling('td')) for n in soup.select('div.table td.title')}
    buyer, project = fields.get('采购单位'), fields.get('采购项目名称', '')
    expected_buyer = {'ztb.xmu.edu.cn': '厦门大学', 'czzx.fudan.edu.cn': '复旦大学'}.get(host)
    shown, expected = normalize(title), normalize(project)
    if shown != expected and host == 'ztb.xmu.edu.cn' and normalize(project) in normalize(landing_body):
        shown = corroborated_project_key(shown, expected)
    round_pattern = r'[（(](?:第)?([一二三四五六七八九十0-9]+)次[）)]'
    a, b = re.search(round_pattern, title), re.search(round_pattern, original_title)
    numerals = dict(zip('一二三四五六七八九十', map(str, range(1, 11)), strict=True))
    round_ok = not a or bool(b and numerals.get(a[1], a[1]) == numerals.get(b[1], b[1]))
    project_matches = ((len(expected) >= 8 and shown == expected)
                       or (len(expected) >= 4 and expected != normalize(buyer or '') and titles_consistent(title, original_title)))
    if not (buyer == expected_buyer and project_matches
            and expected in re.sub(r'\W', '', unicodedata.normalize('NFKC', original_title)) and round_ok):
        raise ValueError('linked_original_project_or_stage_mismatch')
    return {'identityMethod': 'publisher_link_buyer_exact_project', 'identityBuyer': buyer, 'identityProjectName': project}


class OfficialDocuments(EpsResolver):
    title_normalizer = staticmethod(project_key)

    def __init__(self, network, source_url: str, write, *, profile=RESOLUTION, title_normalizer=project_key):
        self.title_normalizer = title_normalizer
        self.network = network
        self.host = urlsplit(source_url).hostname
        if not supports_resolution(source_url) or network.allowed_hosts != profile_hosts(source_url):
            raise SourceNetworkError("invalid_official_resolution_scope")
        self.write = write
        self.profile = profile
        self.asset_cache = {}
        self.asset_proof = {}
        self.asset_counter = 0
        self.browser = None
        self.playwright = None
        self.proxy = None

    async def close(self):
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
        if self.proxy:
            self.proxy.close()
            await self.proxy.wait_closed()

    async def fetch(self, url: str, role: str, docs: list, prefix: str):
        response = (await self.network.fetch(url, respect_robots=True)).require_success()
        name = f"{prefix}-{len(docs) + 1:02d}." + ("pdf" if response.body.startswith(b"%PDF-") else "html")
        self.write(name, response.body)
        docs.append({"role": role, "url": response.url, "requestedUrl": url, "file": name,
                     "sha256": hashlib.sha256(response.body).hexdigest()})
        if response.body.startswith(b"%PDF-"):
            return response, ""
        return response, UnicodeDammit(response.body).unicode_markup or response.body.decode("utf-8", errors="replace")

    async def resolve(self, record: dict, index: int) -> str:
        list_title = _list_title(record)
        docs = []
        prefix = f"document-{index:03d}"
        value = {"schemaVersion": "extrio.official-document.v1", "title": "", "publishedAt": "", "content": "",
                 "resolution": {"profile": self.profile, "kind": "unresolved", "documents": docs, "error": None}}
        resolution = value["resolution"]
        try:
            url = record["detailUrl"]
            if self.host == "www.gdebidding.com":
                await self.eps(url, value, prefix)
            else:
                response, html = await self.fetch(url, "publisher_landing", docs, prefix)
                final = response.url
                if ccgp_notice(final):
                    published = date_text(str(record.get('listPublishedAt') or record.get('publishedAt') or ''))
                    await self.original(value, final, html, list_title,
                                        published if self.profile in ORIGINAL_DATE_PROFILES else None)
                else:
                    if urlsplit(final).hostname != self.host:
                        raise ValueError("unexpected_landing_host")
                    a, b, c, _ = PROFILES[self.host]
                    soup = BeautifulSoup(html, "html.parser")
                    value.update(title=selector_value(soup, a, final), publishedAt=date_text(selector_value(soup, b, final)))
                    body = soup.select_one(c)
                    body_text = article_text(body)
                    complete_amendment = (self.host == 'ztb.xmu.edu.cn' and '更正内容' in body_text
                                          and '其余内容不变' in body_text and bool(re.search('截止时间|开标时间', body_text)))
                    originals = list(dict.fromkeys(urljoin(final, n["href"]) for n in body.select("a[href]")
                                                   if ccgp_notice(urljoin(final, n["href"])))) if body else []
                    pdfs = list(dict.fromkeys(urljoin(final, n.get("src") or n.get("data"))
                                             for n in body.select("iframe[src],object[data],embed[src]")
                                             if re.search(r"\.pdf(?:[?#]|$)", n.get("src") or n.get("data"), re.I))) if body else []
                    if originals and len(body_text) < 500:
                        if len(originals) != 1:
                            raise ValueError("ambiguous_official_original")
                        # Upgrade only the exact publisher-emitted statutory URL.
                        target = https_original(originals[0])
                        r, original = await self.fetch(target, "publisher_linked_original", docs, prefix)
                        await self.original(value, r.url, original, value["title"], value["publishedAt"], body_text)
                    elif pdfs:
                        if len(pdfs) > 2:
                            raise ValueError("too_many_body_pdfs")
                        contents = []
                        for pdf_url in pdfs:
                            if urlsplit(pdf_url).hostname != self.host:
                                raise ValueError("pdf_host_outside_publisher")
                            r, _ = await self.fetch(pdf_url, "embedded_body_pdf", docs, prefix)
                            pdf = await self.pdf(r.body, allow_footer=self.profile in ORIGINAL_DATE_PROFILES)
                            docs[-1].update(pages=pdf["pages"], extraction=pdf["extraction"],
                                            textSha256=hashlib.sha256(pdf["text"].encode()).hexdigest())
                            if pdf.get('footerPages'):
                                docs[-1]['footerPages'] = pdf['footerPages']
                            contents.append(pdf["text"])
                        value["content"] = "\n".join(contents)
                        resolution["kind"] = "embedded_pdf_text"
                    elif (body and not body.select("iframe,object,embed") and len(body_text) >= 60
                          and not (not complete_amendment and len(body_text) < 500 and body.select('a[href]')
                                   and re.search('原文|详见|公告链接|公告网址', body_text))):
                        value["content"] = body_text
                        resolution["kind"] = "publisher_html"
                    else:
                        raise ValueError("missing_or_unsupported_notice_body")
            value["content"] = bounded_article(value["content"])
            if not value["title"] or not value["publishedAt"] or len(value["content"]) < 60:
                raise ValueError("incomplete_official_document")
            if not titles_consistent(value["title"], list_title) and not resolved_title_matches(url, value, record):
                raise ValueError("publisher_list_detail_identity_mismatch")
        except ValueError as exc:
            resolution["error"] = str(exc)[:200]
            value["content"] = ""
        except SourceNetworkError as exc:
            # The signed publisher can redirect an individual notice outside its profile.
            # The network layer blocks that request; keep the rejection as item evidence.
            blocked_redirect = (str(exc) == "host_not_allowed" and not docs
                                and urlsplit(url).hostname == self.host and self.host != "www.gdebidding.com")
            if not blocked_redirect and str(exc) not in {
                "authentication_or_access_required", "http_status_404", "http_status_410",
                "source_request_timed_out", "source_connection_failed",
            }:
                raise
            resolution["error"] = str(exc)
            value["content"] = ""
        resolution['redirects'] = [r for r in self.network.redirect_evidence if r['url'] == record['detailUrl']]
        return json.dumps(value, ensure_ascii=False)

    async def original(self, value: dict, url: str, html: str, landing_title: str, landing_date: str | None, landing_body=''):
        if not ccgp_notice(url):
            raise ValueError("unexpected_original_notice_url")
        soup = BeautifulSoup(html, "html.parser")
        title = selector_value(soup, "meta[name=ArticleTitle]::attr(content)", url) or selector_value(soup, "h2.tc::text", url)
        published = date_text(selector_value(soup, "meta[name=PubDate]::attr(content)", url) or selector_value(soup, "#pubTime::text", url))
        if self.profile in ORIGINAL_DATE_PROFILES:
            value["resolution"].update(
                original_identity_v2(landing_title, title, url, soup, self.host, landing_body, self.title_normalizer)
            )
        elif not original_identity(landing_title, title, url, html, self.host):
            raise ValueError("linked_original_project_or_stage_mismatch")
        if landing_date and (landing_date < published if self.profile in ORIGINAL_DATE_PROFILES else landing_date != published):
            raise ValueError("linked_original_publication_date_mismatch")
        value.update(title=landing_title, publishedAt=published, content=article_text(soup.select_one(".vF_detail_content")))
        value["resolution"].update(kind="publisher_linked_original", originalTitle=title, originalUrl=url)
        if self.profile in ORIGINAL_DATE_PROFILES:
            value['resolution'].update(originalPublishedAt=published, publisherPublishedAt=landing_date)

    @staticmethod
    async def pdf(data: bytes, *, allow_footer=False) -> dict:
        process = await asyncio.create_subprocess_exec(sys.executable, "-m", "extrio.pdf_document",
                                                      *(['--allow-known-footer'] if allow_footer else []),
                                                      stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                      stderr=asyncio.subprocess.DEVNULL)
        pending = asyncio.create_task(process.communicate(data))
        try:
            async with asyncio.timeout(25):
                while not pending.done():
                    await asyncio.wait({pending}, timeout=0.25)
                    if sys.platform == 'darwin' and not pending.done():
                        # Darwin does not enforce RLIMIT_AS. Bound resident memory
                        # independently while keeping CPU and wall-clock limits.
                        monitor = await asyncio.create_subprocess_exec(
                            '/bin/ps', '-o', 'rss=', '-p', str(process.pid), stdout=asyncio.subprocess.PIPE)
                        rss, _ = await monitor.communicate()
                        if rss.strip().isdigit() and int(rss) > 512_000:
                            raise ValueError('pdf_memory_limit_exceeded')
                stdout, _ = await pending
        except (TimeoutError, asyncio.CancelledError, ValueError) as exc:
            if process.returncode is None:
                process.kill()
            await process.wait()
            await pending
            if isinstance(exc, TimeoutError):
                raise ValueError('pdf_parser_timed_out') from exc
            raise
        try:
            result = json.loads(stdout)
        except ValueError as exc:
            raise ValueError("pdf_parser_failed") from exc
        if result.get("error"):
            raise ValueError(result["error"])
        return result
