"""Signed publisher profiles. Envelopes are derived evidence, never original DOM."""

import asyncio
import hashlib
import json
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from extrio.adapters.profiles import GUID, ORIGINAL_DATE_PROFILES, RESOLUTION_V3, _list_title, date_text
from extrio.extraction import titles_consistent
from extrio.source_network import SourceNetworkError


def resolved_title_matches(url: str, envelope: dict, record: dict) -> bool:
    proof = envelope.get('resolution') or {}
    return bool(urlsplit(url).hostname == 'eps.gdebidding.com' and record.get('detailUrl') == url
                and proof.get('kind') == 'eps_public_template_render' and not proof.get('error')
                and proof.get('renderedTitle') == envelope.get('title') and any(
                    titles_consistent(_list_title(record), label) for label in proof.get('identityListTitles', [])))


class EpsResolver:
    async def eps(self, url: str, value: dict, prefix: str):
        parts = urlsplit(url)
        guid = parse_qs(parts.query).get("guid", [""])[0]
        comparison = parts.path == '/gg/cmsGGDetailcg' and self.profile == RESOLUTION_V3
        if (parts.hostname != "eps.gdebidding.com" or not (parts.path == '/gg/cmsGGDetailjj' or comparison)
                or not GUID.fullmatch(guid) or (comparison and (parse_qs(parts.query).get('guid') != [guid]
                    or parse_qs(parts.query).get('pageName') != ['xbcg']))):
            raise ValueError("unsupported_eps_landing")
        docs = value["resolution"]["documents"]
        response, html = await self.fetch(url, "eps_landing", docs, prefix)
        frame = BeautifulSoup(html, "html.parser").select_one("iframe#iframepage[src]")
        if not frame:
            raise ValueError("eps_frame_missing")
        frame_url = urljoin(response.url, frame["src"])
        p = urlsplit(frame_url)
        root = "/gdjd-xunjia/gonggaoxinxi/"
        endpoints = {root + "gongGao_view.html": "queryXiangMuByGuid.do", root + "jieGuo_view.html": "queryCGGLJieGuoByGuid.do"}
        if p.hostname != "eps.gdebidding.com" or parse_qs(p.query).get("guid") != [guid] or p.path not in endpoints:
            raise ValueError("eps_frame_guid_or_template_mismatch")
        if comparison and p.path != root + 'gongGao_view.html':
            raise ValueError('eps_comparison_template_mismatch')
        _, template = await self.fetch(frame_url, "eps_public_template", docs, prefix)
        endpoint = root + endpoints[p.path]
        if endpoint + "?guid=" not in template:
            raise ValueError("eps_endpoint_not_in_template")
        api_url = urljoin(frame_url, endpoint + "?" + urlencode({"guid": guid}))
        r, raw = await self.fetch(api_url, "eps_public_get", docs, prefix)
        data = json.loads(raw)
        result = p.path.endswith("jieGuo_view.html")
        if data.get("jieGuoGuid" if result else "xiangMuGuid") != guid or data.get("isDeleted") is True:
            raise ValueError("eps_public_guid_mismatch")
        if result and (data.get("hideForBidder") is not False or data.get("isGongKai") is not True):
            raise ValueError("eps_visibility_requires_review")
        project = data.get("xiangMu") if result else data
        if not isinstance(project, dict) or not project.get("xiangMuName"):
            raise ValueError("eps_project_missing")
        if project.get('gongKaiType') != 10 or project.get('isTempGongGao') is True or project.get('isDeleted') is True:
            raise ValueError('eps_project_visibility_requires_review')
        if comparison and project.get('caiGouType') != 5:
            raise ValueError('eps_comparison_procurement_type_mismatch')
        cached_reads = {api_url: r.body}
        if not result:
            clock_url = 'https://eps.gdebidding.com/gdjd-xunjia/common/getSystemTime.do'
            clock, _ = await self.fetch(clock_url, 'eps_public_clock_get', docs, prefix)
            cached_reads[clock_url] = clock.body
            supplement_path = '/gdjd-xunjia/buyi/queryBuYiPagination.do'
            if supplement_path + '?xiangMuGuid=' not in template:
                raise ValueError('eps_supplement_template_changed')
            supplement_url = urljoin(frame_url, supplement_path + '?' + urlencode({'xiangMuGuid': guid, 'pingweiFlag': 1}))
            supplement, raw_supplement = await self.fetch(
                supplement_url + '&page=1&rows=50', 'eps_public_supplement_index_get', docs, prefix)
            supplement_data = json.loads(raw_supplement)
            rows = supplement_data.get('rows')
            if not isinstance(rows, list) or int(supplement_data.get('total', -1)) != len(rows) or len(rows) > 50:
                raise ValueError('eps_supplement_index_incomplete')
            if any(row.get('xiangMuGuid', guid) != guid for row in rows):
                raise ValueError('eps_supplement_project_mismatch')
            cached_reads[supplement_url] = supplement.body
        receive_guid = (data.get('baoJian') or {}).get('receiveGuid') if result else None
        if receive_guid:
            if (not re.fullmatch(r'(?:[0-9]{1,32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})', str(receive_guid))
                    or root + 'queryBJJSByReceiveGuid.do?receiveGuid=' not in template):
                raise ValueError('eps_unit_read_not_in_template')
            unit_url = urljoin(frame_url, root + 'queryBJJSByReceiveGuid.do?' + urlencode({'receiveGuid': receive_guid}))
            unit_response, _ = await self.fetch(unit_url, 'eps_public_unit_get', docs, prefix)
            cached_reads[unit_url] = unit_response.body
        visible, rendered = await self.render_eps(frame_url, template, api_url, cached_reads)
        title = visible.splitlines()[0].strip()
        project_name = ' '.join(project['xiangMuName'].split())
        if not project_name or project_name not in ' '.join(title.split()):
            raise ValueError("eps_rendered_title_project_mismatch")
        labels = []
        if result:
            stage = data.get('gongShiType')
            failed_result = (self.profile in ORIGINAL_DATE_PROFILES and stage == 2 and 'gongShiType()==2' in template
                             and '失败原因' in visible)
            if '成交结果公告' not in title or not (stage == 1 or failed_result):
                raise ValueError('eps_notice_stage_requires_review')
            if self.profile in ORIGINAL_DATE_PROFILES:
                value['resolution'].update(sourceStage=stage, noticeOutcome='failed' if failed_result else 'awarded')
            labels.append(project_name + '成交结果公告')
            package = data.get('baoJian') or {}
            package_code = str(package.get('baoJianBianHao') or '').rsplit('/', 1)[-1]
            if package_code.isdigit():
                labels.append(project_name + f'(包件{package_code})成交结果公告')
        else:
            suffix = {1: '采购', 2: '询价', 3: '竞价', 4: '竞价', 5: '采购', 6: '采购', 7: '采购', 8: '采购', 11: '竞价'}.get(
                project.get('caiGouType'))
            if not suffix or '公告' not in title or re.search('成交|结果|更正|终止|失败', title):
                raise ValueError('eps_procurement_stage_requires_review')
            labels.append(project_name + suffix + '公告')
            if comparison:
                if not titles_consistent(title, project_name + '公告'):
                    raise ValueError('eps_comparison_rendered_title_mismatch')
                labels.extend([project_name, project_name + '公告'])
                value['resolution']['procurementType'] = 'comparison'
        published = data.get("gongShiFaBuTimeShortText") if result else project.get(
            "xunJiaStartTimeText" if project.get("caiGouType") == 2 else "gongGaoStartTimeText")
        value.update(title=title, publishedAt=date_text(str(published or "")), content=visible)
        name = prefix + "-rendered.html"
        self.write(name, rendered.encode())
        value["resolution"].update(kind="eps_public_template_render", renderedFile=name, guid=guid,
                                    originalUrl=frame_url, networkMethod="GET", offlineReadResponse=True,
                                    renderedTitle=title, identityListTitles=labels,
                                    assets=list(self.asset_proof.values()), blockedRequests=self.render_blocked,
                                    visibleTextSha256=hashlib.sha256(visible.encode()).hexdigest())

    async def render_eps(self, frame_url: str, template: str, api_url: str, cached_reads: dict[str, bytes]) -> tuple[str, str]:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright

        if not self.browser:
            async def deny(_reader, writer):
                writer.close()
                await writer.wait_closed()
            self.proxy = await asyncio.start_server(deny, "127.0.0.1", 0)
            port = self.proxy.sockets[0].getsockname()[1]
            self.playwright = await async_playwright().start()
            self.browser = await self.playwright.chromium.launch(
                headless=True, proxy={"server": f"http://127.0.0.1:{port}"},
                args=["--proxy-bypass-list=<-loopback>", "--disable-quic", "--disable-background-networking",
                      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
        context = await self.browser.new_context(service_workers="block", accept_downloads=False)
        failures = []
        self.render_blocked = []
        read_count = 0

        async def route_request(route):
            nonlocal read_count
            req = route.request
            try:
                if req.url == frame_url and req.method == "GET":
                    await route.fulfill(status=200, content_type="text/html", body=template)
                elif req.url in cached_reads and req.method in {"GET", "POST"}:
                    # The template's read callback consumes a captured public GET;
                    # Chromium has no forwarding proxy and never sends this POST.
                    if req.url == api_url:
                        read_count += 1
                    await route.fulfill(status=200, content_type="application/json", body=cached_reads[req.url])
                elif req.resource_type in {"script", "stylesheet"} and req.method == "GET":
                    p = urlsplit(req.url)
                    if p.hostname != "eps.gdebidding.com" or not p.path.startswith("/gdjd-xunjia/"):
                        raise ValueError("eps_asset_scope_mismatch")
                    if req.url not in self.asset_cache:
                        r = (await self.network.fetch(req.url, respect_robots=True)).require_success()
                        self.asset_counter += 1
                        self.write(f"document-asset-{self.asset_counter:03d}.html", r.body)
                        self.asset_cache[req.url] = r
                        self.asset_proof[req.url] = {'url': r.url, 'file': f'document-asset-{self.asset_counter:03d}.html',
                                                    'sha256': hashlib.sha256(r.body).hexdigest()}
                    r = self.asset_cache[req.url]
                    await route.fulfill(status=r.status, body=r.body, headers={"content-type": r.headers.get("content-type", "text/plain")})
                elif (req.method == 'POST' and urlsplit(req.url).hostname == 'eps.gdebidding.com'
                      and urlsplit(req.url).path == '/gdjd-xunjia/common/nofilter/getLoginRemote.do'):
                    self.render_blocked.append({'method': 'POST', 'path': urlsplit(req.url).path, 'reason': 'anonymous_no_login'})
                    await route.abort()
                elif req.resource_type in {"image", "font", "media"} or (
                    req.is_navigation_request() and "crossDomainForFeiZhaoBiao" in req.url
                ):
                    await route.abort()
                else:
                    raise ValueError("eps_uncached_data_request:" + req.method + ":" + urlsplit(req.url).path)
            except (ValueError, SourceNetworkError) as exc:
                failures.append(str(exc))
                await route.abort()

        async def block_socket(socket):
            failures.append("eps_websocket_denied")
            await socket.close()

        await context.route("**/*", route_request)
        await context.route_web_socket("**/*", block_socket)
        try:
            page = await context.new_page()
            await page.goto(frame_url, wait_until="networkidle", timeout=30_000)
            await page.wait_for_function("document.querySelector('.detail_t')?.innerText.trim().length > 10", timeout=10_000)
            if failures or read_count != 1:
                raise ValueError(failures[0] if failures else "eps_read_response_count_mismatch")
            body = page.locator(".page_contect")
            visible = await body.inner_text()
            # Textarea values are not part of innerText but are visible notice data.
            remarks = await body.locator("textarea").evaluate_all(
                "nodes => nodes.filter(n => n.offsetParent !== null).map(n => n.value).join('\\n')")
            visible = visible.strip() + ("\n" + remarks.strip() if remarks.strip() else "")
            return visible, await page.content()
        except PlaywrightError as exc:
            raise ValueError('eps_render_incomplete') from exc
        finally:
            await context.close()
