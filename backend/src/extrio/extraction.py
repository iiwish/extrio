import re
import unicodedata
from urllib.parse import urljoin

from bs4 import BeautifulSoup, CData, NavigableString, Tag
from bs4.element import PageElement


def selector_value(node: BeautifulSoup | Tag, selector: str, base_url: str) -> str:
    raw = selector.removeprefix("css:")
    attribute = None
    if "::attr(" in raw:
        raw, attribute = raw.rsplit("::attr(", 1)
        attribute = attribute.rstrip(")")
    elif raw.endswith("::text"):
        raw = raw.removesuffix("::text")
        attribute = "__text__"
    elif raw.endswith("::html"):
        raw = raw.removesuffix("::html")
        attribute = "__html__"
    selected = node.select_one(raw)
    if selected is None:
        return ""
    if attribute == "__text__":
        return selected.get_text(" ", strip=True)
    if attribute == "__html__":
        return selected.decode_contents()
    if attribute:
        value = str(selected.get(attribute, "")).strip()
        return urljoin(base_url, value) if attribute in {"href", "src"} else value
    return selected.get_text(" ", strip=True)


ARTICLE_LIMIT = 200_000
ARTICLE_TRUNCATION = "\n…[正文已截断]"
_ARTICLE_SKIP = {
    "script", "style", "noscript", "template", "svg", "nav", "header", "footer", "aside", "iframe", "object", "embed",
    "input", "select", "button", "textarea", "option", "datalist", "optgroup",
}
_ARTICLE_SKIP_CLASSES = {"breadcrumb", "pagination", "footer", "nav", "navbar"}
_ARTICLE_BLOCKS = {"br", "p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "pre", "blockquote"}
_HIDDEN_STYLE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.I)


def bounded_article(text: str) -> str:
    text = text.replace("\x00", "").strip()
    if len(text) <= ARTICLE_LIMIT:
        return text
    return text[:ARTICLE_LIMIT - len(ARTICLE_TRUNCATION)] + ARTICLE_TRUNCATION


def article_text(node: Tag | None) -> str:
    """Walk the evidence tree once, skipping noise subtrees without editing siblings."""
    if node is None:
        return ""
    parts: list[str] = []
    # Plain strings on the stack are closing separators, distinct from BS4 text nodes.
    stack: list[PageElement | str] = [node]
    while stack:
        current = stack.pop()
        if type(current) is str:
            parts.append(current)
            continue
        if not isinstance(current, Tag):
            if type(current) in (NavigableString, CData):
                # Indentation between cells must not split a row into separate lines.
                if current.parent and current.parent.name == "tr" and not current.strip():
                    continue
                parts.append(current.replace("\t", " "))
            continue
        attrs = current.attrs
        if (
            current.name in _ARTICLE_SKIP or "hidden" in attrs or attrs.get("aria-hidden") == "true"
            or attrs.get("role") in ("navigation", "contentinfo")
            or not _ARTICLE_SKIP_CLASSES.isdisjoint(attrs.get("class", ()))
            or _HIDDEN_STYLE.search(attrs.get("style", ""))
        ):
            continue
        if current.name in _ARTICLE_BLOCKS:
            parts.append("\n")
            stack.append("\n")
        elif current.name in ("td", "th"):
            stack.append("\t")
        stack.extend(reversed(current.contents))

    lines = ("\t".join(" ".join(cell.split()) for cell in line.split("\t")).strip()
             for line in "".join(parts).splitlines())
    return bounded_article("\n".join(line for line in lines if line))


def selector_values(node: BeautifulSoup | Tag, selector: str, base_url: str, *, article=False) -> list[str]:
    raw = selector.removeprefix("css:")
    attribute = None
    if "::attr(" in raw:
        raw, attribute = raw.rsplit("::attr(", 1)
        attribute = attribute.rstrip(")")
    elif raw.endswith("::text"):
        raw = raw.removesuffix("::text")
        attribute = "__text__"
    elif raw.endswith("::html"):
        raw = raw.removesuffix("::html")
        attribute = "__html__"

    values: list[str] = []
    for selected in node.select(raw):
        if article and attribute in (None, "__text__", "__html__"):
            value = article_text(selected)
        elif attribute == "__text__":
            value = selected.get_text(" ", strip=True)
        elif attribute == "__html__":
            value = selected.decode_contents()
        elif attribute:
            value = str(selected.get(attribute, "")).strip()
            if attribute in {"href", "src"}:
                value = urljoin(base_url, value)
        else:
            value = selected.get_text(" ", strip=True)
        if value:
            values.append(value)
    return values


def titles_consistent(detail_title: str, list_title: str) -> bool:
    return _normalized_title(detail_title) == _normalized_title(list_title)


def _normalized_title(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    normalized = re.sub(r"^[\[【(（][^\]】)）]{1,20}[\]】)）]", "", normalized).strip()
    return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)
