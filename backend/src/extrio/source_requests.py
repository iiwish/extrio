"""Bounded, declarative retrieval requests. Never interpolate arbitrary templates."""

import json
import math
import re
from dataclasses import InitVar, dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

JSON = "application/json"
FORM = "application/x-www-form-urlencoded"
SAFE_HEADERS = {"accept", "accept-language", "x-requested-with", "referer"}
SENSITIVE = re.compile(r"authorization|cookie|password|passwd|secret|token|api[-_]?key|session[-_]?id", re.I)


def require(ok):
    if not ok:
        raise ValueError("invalid_source_request")


def validate_key(key):
    require(isinstance(key, str) and re.fullmatch(r"[\w.\[\]-]{1,128}", key) and not SENSITIVE.search(key))


def validate_value(value, *, nested=False, depth=0):
    require(depth <= 8)
    if isinstance(value, dict) and nested:
        require(len(value) <= 128)
        for key, item in value.items():
            validate_key(key)
            validate_value(item, nested=True, depth=depth + 1)
    elif isinstance(value, list) and nested:
        require(len(value) <= 256)
        for item in value:
            validate_value(item, nested=True, depth=depth + 1)
    elif isinstance(value, str):
        require(len(value) <= 65536 and "\x00" not in value)
    elif type(value) is int:
        require(abs(value) < 2**53)
    elif type(value) is float:
        require(math.isfinite(value))
    else:
        require(type(value) is bool or (nested and value is None))


def encode_fields(fields):
    require(len(fields) <= 64)
    for key, value in fields.items():
        validate_key(key)
        validate_value(value)
    return urlencode(sorted(fields.items()))


@dataclass(frozen=True)
class Post:
    content_type: str
    body: InitVar[dict]
    content: bytes = field(init=False, repr=False)

    def __post_init__(self, body):
        require(self.content_type in (JSON, FORM) and isinstance(body, dict))
        if self.content_type == JSON:
            validate_value(body, nested=True)
            content = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        else:
            content = encode_fields(body).encode()
        require(len(content) <= 65536)
        object.__setattr__(self, "content", content)


@dataclass(frozen=True)
class Retrieval:
    query: dict
    post: Post | None
    clicks: tuple[str, ...]

    def url(self, url):
        if not self.query:
            return url
        parts = urlsplit(url)
        retained = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in self.query]
        query = urlencode(retained + sorted(self.query.items()))
        require(len(query) <= 8192)
        return urlunsplit(parts._replace(query=query))


def prepare(request, variant=None, index=0, pagination=None):
    variant = variant or {}
    pagination = pagination or {}
    require(isinstance(request, dict))
    method = request.get("method", "GET")
    require(method in ("GET", "POST") and not request.get("bodyTemplate"))
    require(not request.get("query"))
    headers = request.get("headers", {})
    require(isinstance(headers, dict) and all(isinstance(key, str) for key in headers))
    require(len({k.lower() for k in headers}) == len(headers))
    for key, value in headers.items():
        require(key.lower() in SAFE_HEADERS and isinstance(value, str) and re.fullmatch(r"[ -~]{1,4096}", value))
        require(value == value.strip())
        if key.lower() == "referer":
            parts = urlsplit(value)
            require(parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                    and not parts.query and not parts.fragment and "\\" not in value)
    query, body = {}, {}
    for config in (request, variant):
        for name, target in (("queryParams", query), ("body", body)):
            if name in config:
                require(isinstance(config[name], dict) and (name != "body" or method == "POST"))
                target.update(config[name])
    if "pagination" in request:
        page = request["pagination"]
        require(isinstance(page, dict) and pagination.get("type") == "page")
        require(set(page) <= {"location", "pageParam", "startPage", "step", "pageSizeParam", "pageSize"})
        location = page.get("location", "body" if method == "POST" else "query")
        require(location == "query" or (location == "body" and method == "POST"))
        fields = body if location == "body" else query
        param = page.get("pageParam", pagination.get("parameter"))
        validate_key(param)
        start = page.get("startPage", pagination.get("start", 1))
        step = page.get("step", pagination.get("step", 1))
        require(type(start) is int and 0 <= start <= 2**31 and type(step) is int and 1 <= step <= 100000)
        fields[param] = start + index * step
        if "pageSizeParam" in page or "pageSize" in page:
            size = page.get("pageSize")
            key = page.get("pageSizeParam")
            validate_key(key)
            require(key != param and type(size) is int and 1 <= size <= 10000)
            fields[key] = size
    require(len(encode_fields(query)) <= 8192)
    post = None
    if method == "POST":
        require("body" in request)
        post = Post(request.get("contentType"), body)
    else:
        require("contentType" not in request)
    return Retrieval(query, post, tuple(variant.get("clickSelectors", ())))


def validate_requests(spec):
    collect = spec["collect"]
    transport = spec["sourceContext"].get("transport", "http")
    for name in ("list", "detail"):
        if name not in collect:
            continue
        stage = collect[name]
        request = stage.get("request", {})
        browser = stage.get("transport", transport) == "browser"
        base = prepare(request, pagination=stage.get("pagination"))
        require(not (browser and base.post))
        if base.post or base.query or "pagination" in request:
            require(request.get("entrypointIndex", 0) == 0 and request.get("urlTemplate", "{{detailUrl}}") == "{{detailUrl}}")
        require(not (stage.get("resolution") and (base.post or base.query)))
        if name == "list":
            base.url(spec["sourceContext"]["entrypoints"][0])
    if "filterVariants" not in collect["list"]:
        return
    stage = collect["list"]
    variants = stage["filterVariants"]
    require("detail" in collect and isinstance(variants, list) and 1 <= len(variants) <= 10)
    ids = set()
    for variant in variants:
        require(isinstance(variant, dict) and set(variant) <= {"id", "label", "queryParams", "body", "clickSelectors"})
        key = variant.get("id")
        require(isinstance(key, str) and re.fullmatch(r"[\w.-]{1,64}", key) and key not in ids)
        ids.add(key)
        label = variant.get("label")
        require(isinstance(label, str) and label.strip() and len(label) <= 128)
        require(set(variant) & {"queryParams", "body", "clickSelectors"})
        if "clickSelectors" in variant:
            selectors = variant["clickSelectors"]
            require(transport == "browser" and isinstance(selectors, list) and 1 <= len(selectors) <= 5)
            for selector in selectors:
                require(isinstance(selector, str) and re.fullmatch(r"[\w.#\[\]= ':\"()>-]{1,256}", selector)
                        and ">>" not in selector and selector.strip())
        retrieval = prepare(stage.get("request", {}), variant, pagination=stage.get("pagination"))
        retrieval.url(spec["sourceContext"]["entrypoints"][0])
