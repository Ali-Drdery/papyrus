"""Decode a response body and recognise pages that must not become evidence."""

import codecs
import re
from datetime import date

from bs4 import BeautifulSoup

_META_CHARSET = re.compile(rb"<meta[^>]+charset=[\"']?([A-Za-z0-9_-]+)", re.I)
_DATE_KEYS = ("article:modified_time", "article:published_time", "date")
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


def analyse(body: str) -> tuple[str, str | None]:
    """Classify HTML as ok, login, challenge, shell or empty, and find a declared date."""
    soup = BeautifulSoup(body, "html.parser")
    declared = None
    for tag in soup.find_all("meta"):
        key = tag.get("property") or tag.get("name")
        value = str(tag.get("content", ""))[:10]
        if key in _DATE_KEYS and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            try:
                date.fromisoformat(value)
            except ValueError:
                continue
            declared = value
            break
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
