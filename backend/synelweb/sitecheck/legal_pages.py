"""What is behind the links to the imprint, the privacy notice and the terms.

A link alone proves little: a quickly built site may link to a 404 page, an
empty page, or a generated draft nobody read ("tervezet – élesítés előtt
jogi tanácsadóval átnézni"). Each linked page is fetched (safely, like the
page itself) and read for what a layperson can't check at a glance:

- it loads (no 404, no "page not found" page);
- it has real content of its own, not just the site's menu and footer;
- no placeholder or draft text is left in it;
- the imprint has the provider's address, e-mail and tax number (and, on a
  Hungarian site, the hosting provider);
- the privacy notice names the authority where visitors can complain (in
  Hungary the NAIH).

Not legal advice: it reports what the page text shows. A page built in the
browser has no text in its HTML, so only its loading is checked there.
"""

import html as html_lib
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

from .safe_fetch import FetchError, safe_get

logger = logging.getLogger(__name__)

CHECKED = ("privacyPolicy", "imprint", "terms")
MAX_PAGE_BYTES = 1024 * 1024
# Text a legal page has of its own: the blocks of text the home page doesn't
# also have (menu, footer, ...). A real imprint is a few hundred characters;
# a privacy notice or terms far more.
MIN_OWN_TEXT = {"imprint": 60, "privacyPolicy": 300, "terms": 300}
# Below this much text, with scripts, the page is drawn in the browser.
CLIENT_RENDERED_TEXT = 200

_DROP = re.compile(r"<(script|style|noscript|template|svg)\b.*?</\1\s*>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")
_TITLE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.S | re.I)
_LANG = re.compile(r"""<html\b[^>]*\blang\s*=\s*["']([a-z]{2})""", re.I)

NOT_FOUND = ("404", "not found", "nem található", "nem talalhato", "nicht gefunden", "page not found")

# Draft and placeholder text left in by a template or an AI tool.
PLACEHOLDERS = (
    "lorem ipsum",
    "jogi tanácsadóval",
    "jogi tanacsadoval",
    "élesítés előtt",
    "elesites elott",
    "[cégnév]",
    "[cég neve]",
    "[cegnev]",
    "[company name]",
    "[firmenname]",
    "[név]",
    "[cím]",
    "[adószám]",
    "ide jön",
    "ide kerül",
    "töltsd ki",
    "your company name",
    "@example.com",
    "xxx kft",
    "minta kft",
    "musterfirma",
)
_DRAFT = re.compile(r"(?<![a-zá-ű])tervezet(?![a-zá-ű])")

TAX_NUMBER = re.compile(r"\b\d{8}-\d-\d{2}\b|\bATU\s?\d{8}\b|\bDE\s?\d{9}\b|\bHU\s?\d{8}\b", re.I)
TAX_WORDS = ("adószám", "adoszam", "uid", "ust-id", "umsatzsteuer", "steuernummer", "vat")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
EMAIL_WORDS = ("[at]", "(at)", "kukac", "mailto:")
POSTAL_ADDRESS = re.compile(r"\b\d{4,5}\s*,?\s+[A-ZÁÉÍÓÖŐÚÜŰÄ][a-záéíóöőúüűäß]+")
ADDRESS_WORDS = ("székhely", "szekhely", "anschrift", "firmensitz")
HOSTING_WORDS = ("tárhely", "tarhely", "hoszting", "hosting")

AUTHORITY_HU = ("naih", "nemzeti adatvédelmi és információszabadság hatóság", "nemzeti adatvedelmi")
AUTHORITY_OTHER = (
    "naih",
    "datenschutzbehörde",
    "datenschutzbehorde",
    "aufsichtsbehörde",
    "dsb.gv.at",
    "supervisory authority",
    "data protection authority",
)


def page_text(html):
    """The visible text of a page, roughly: no scripts, no tags."""
    text = _TAG.sub(" ", _DROP.sub(" ", html))
    return _SPACE.sub(" ", html_lib.unescape(text)).strip()


def text_blocks(html):
    """The page's text, block by block (the text between two tags)."""
    blocks = (_SPACE.sub(" ", html_lib.unescape(part)).strip() for part in _TAG.split(_DROP.sub(" ", html)))
    return [block for block in blocks if block]


def own_text_length(html, home_blocks):
    """How much of the page's text the home page doesn't also have.

    Comparing whole lengths would make a legal page of a content-rich home
    page look empty: a 2,000 character imprint is shorter than such a home
    page, though all of it is its own text.
    """
    return sum(len(block) for block in text_blocks(html) if block not in home_blocks)


def _is_hungarian(html, text):
    lang = _LANG.search(html)
    if lang:
        return lang.group(1).lower() == "hu"
    return sum(text.count(ch) for ch in "őűŐŰ") >= 3


def _resolve(base_url, href):
    if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
        return None
    url = urljoin(base_url, href)
    return url if urlsplit(url).scheme in ("http", "https") else None


def inspect_legal_page(key, html, home_blocks):
    """The findings of one fetched legal page (no fetching here)."""
    text = page_text(html)
    lowered = text.lower()
    title = page_text((_TITLE.search(html) or [None, ""])[1]).lower()
    if any(word in title for word in NOT_FOUND) or (
        len(text) < 2000 and "404" in lowered and any(word in lowered for word in NOT_FOUND[1:])
    ):
        return {"broken": True}
    if len(text) < CLIENT_RENDERED_TEXT and "<script" in html.lower():
        # Drawn in the browser: the text can't be read from the HTML.
        return {"checked": False}

    findings = {"checked": True}
    if own_text_length(html, home_blocks) < MIN_OWN_TEXT[key]:
        findings["empty"] = True
        return findings

    placeholder = next((p for p in PLACEHOLDERS if p in lowered), None)
    if placeholder is None and _DRAFT.search(lowered):
        placeholder = "tervezet"
    if placeholder:
        findings["placeholder"] = placeholder

    hungarian = _is_hungarian(html, text)
    if key == "imprint":
        raw = html.lower()
        missing = []
        if not (POSTAL_ADDRESS.search(text) or any(w in lowered for w in ADDRESS_WORDS)):
            missing.append("address")
        if not (EMAIL.search(text) or any(w in lowered or w in raw for w in EMAIL_WORDS)):
            missing.append("email")
        if not (TAX_NUMBER.search(text) or any(re.search(rf"\b{re.escape(w)}\b", lowered) for w in TAX_WORDS)):
            missing.append("taxNumber")
        if hungarian and not any(w in lowered for w in HOSTING_WORDS):
            missing.append("hosting")
        if missing:
            findings["missing"] = missing
    elif key == "privacyPolicy":
        needles = AUTHORITY_HU if hungarian else AUTHORITY_OTHER
        if not any(n in lowered for n in needles):
            findings["noAuthority"] = True
            findings["authority"] = "naih" if hungarian else "other"
    return findings


def _fetch(url):
    try:
        _final, status, _headers, body = safe_get(url, max_bytes=MAX_PAGE_BYTES)
    except FetchError as error:
        return {"error": str(error)}
    return {"status": status, "html": body.decode("utf-8", "replace")}


def check_legal_pages(base_url, targets, home_html):
    """Findings per legal page key, for the pages the site links to."""
    urls = {key: _resolve(base_url, targets.get(key)) for key in CHECKED}
    urls = {key: url for key, url in urls.items() if url}
    if not urls:
        return {}
    home_blocks = set(text_blocks(home_html))
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        fetched = dict(zip(urls, pool.map(_fetch, urls.values())))

    results = {}
    for key, page in fetched.items():
        if "error" in page:
            results[key] = {"broken": True, "unreachable": True}
        elif page["status"] >= 400:
            results[key] = {"broken": True, "httpStatus": page["status"]}
        else:
            results[key] = inspect_legal_page(key, page["html"], home_blocks)
    return results


# Worse first: a broken link hides everything else on the page.
_VARIANTS = ("broken", "empty", "placeholder", "noAuthority", "missing")


def apply_legal_page_findings(items, findings):
    """Fold the findings into the privacy items (status and data)."""
    for item in items:
        found = findings.get(item["id"])
        if not found or item["status"] != "pass":
            continue
        item["data"].update({k: v for k, v in found.items() if k != "unreachable"})
        problem = next((v for v in _VARIANTS if found.get(v)), None)
        if problem is None:
            continue
        item["data"]["problem"] = problem
        if problem == "broken" and item["id"] == "privacyPolicy":
            item["status"] = "fail"
        else:
            item["status"] = "warn"
    return items
