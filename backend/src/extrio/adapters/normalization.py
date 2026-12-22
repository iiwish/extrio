"""Project identity normalization. Buyer, stage and tender round are checked separately."""

import re
import unicodedata

# Only collapse conjunctions between terms with the same equipment suffix.
DEFAULT_RULES = (
    (r'(?<=仪)[和及与、](?=[\u4e00-\u9fff]{1,20}仪)', '及'),
    (r'(?<=伙食)供应(?=采购$|$)', ''),
)
CORROBORATED_RULES = ((r'新(?=大楼)', ''),)


def project_key(value: str, rules=DEFAULT_RULES) -> str:
    value = unicodedata.normalize('NFKC', value)
    value = re.sub(r'[(](?:第)?[一二三四五六七八九十0-9]+次[)]$', '', value)
    value = re.sub(r'(?:项目招标公告|采购更正信息|采购信息|更正信息|招标信息|公开招标公告|招标公告)$', '', value)
    for pattern, replacement in rules:
        value = re.sub(pattern, replacement, value)
    return re.sub(r'\W', '', re.sub(r'采购$', '', value))


def corroborated_project_key(shown: str, expected: str, rules=CORROBORATED_RULES) -> str:
    """Allow an abbreviated label only after the landing body confirms the full project."""
    for pattern, replacement in rules:
        if re.sub(pattern, replacement, expected, count=1) == shown:
            return expected
    return shown
