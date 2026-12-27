"""Decode a response body and recognise pages that must not become evidence."""

import codecs
import re
from datetime import date

from bs4 import BeautifulSoup

_META_CHARSET = re.compile(rb"<meta[^>]+charset=[\"']?([A-Za-z0-9_-]+)", re.I)
_DATE_KEYS = (
    "article:modified_time",
    "article:published_time",
    "og:updated_time",
    "og:published_time",
    "datemodified",
    "datepublished",
    "citation_publication_date",
    "dcterms.modified",
    "dc.date",
    "date",
    "last-modified",
)
_JSON_DATE = re.compile(r'"(datePublished|dateModified)"\s*:\s*"((?:19|20)\d{2}-\d{2}-\d{2})', re.I)
_CHALLENGES = ("verify you are human", "complete the captcha", "checking your browser")


def decode(raw: bytes, charset: str | None) -> tuple[str, bool]:
    """Return text and whether any bytes had to be replaced."""
    if raw.startswith(codecs.BOM_UTF8):
        charset = "utf-8-sig"
    elif not charset and (found := _META_CHARSET.search(raw[:4096])):
        charset = found[1].decode("ascii")
    try:
        codecs.lookup(charset or "utf-8")
    except LookupError:
        charset = None
    try:
        return raw.decode(charset or "utf-8"), False
    except UnicodeError:
        return raw.decode(charset or "utf-8", errors="replace"), True


def _iso_date(raw: str) -> str | None:
    value = raw.strip()[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def analyse(body: str, fallback_date: str | None = None) -> tuple[str, str | None]:
    """Classify HTML as ok, login, challenge, shell or empty, and find a declared date."""
    soup = BeautifulSoup(body, "html.parser")
    declared: str | None = None
    meta_dates: dict[str, str] = {}
    for tag in soup.find_all("meta"):
        key = str(tag.get("property") or tag.get("name") or tag.get("itemprop") or "").casefold()
        if key not in _DATE_KEYS:
            continue
        value = _iso_date(str(tag.get("content", "")))
        if value:
            meta_dates.setdefault(key, value)
    for key in _DATE_KEYS:
        if key in meta_dates:
            declared = meta_dates[key]
            break
    if declared is None:
        json_dates: dict[str, str] = {}
        for script in soup.find_all("script"):
            script_type = str(script.get("type", "")).casefold()
            if "ld+json" not in script_type:
                continue
            for match in _JSON_DATE.finditer(script.get_text()):
                json_dates.setdefault(match.group(1).casefold(), match.group(2))
        declared = json_dates.get("datemodified") or json_dates.get("datepublished")
    if declared is None:
        for tag in soup.find_all("time"):
            if str(tag.get("itemprop", "")).casefold() not in {"datepublished", "datemodified"}:
                if tag.get("pubdate") is None:
                    continue
            raw = str(tag.get("datetime") or tag.get_text(strip=True))
            if value := _iso_date(raw):
                declared = value
                break
    if declared is None and fallback_date:
        try:
            from email.utils import parsedate_to_datetime

            declared = parsedate_to_datetime(fallback_date).date().isoformat()
        except (TypeError, ValueError):
            declared = None
    has_password = soup.select_one('input[type="password" i]') is not None
    has_script = soup.find("script") is not None
    mount = soup.select_one("#root, #app, #__next")
    empty_mount = mount is not None and not mount.get_text(strip=True)
    noscript = " ".join(n.get_text() for n in soup.find_all("noscript")).lower()
    for tag in soup(["script", "style", "noscript", "template", "title"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ").split())
    if len(text) < 600 and any(marker in text.lower() for marker in _CHALLENGES):
        return "challenge", declared
    if has_password:
        for tag in soup(["form", "nav", "header", "footer"]):
            tag.decompose()
        if len(" ".join(soup.get_text(" ").split())) < 200:
            return "login", declared
    if has_script and (
        len(text) < 20 or (len(text) < 200 and (empty_mount or "javascript" in noscript))
    ):
        return "shell", declared
    return ("ok" if text else "empty"), declared
