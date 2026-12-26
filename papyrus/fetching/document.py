"""Decode supported documents and recognize sign-in and client-rendered shells."""

import re
from dataclasses import dataclass
from datetime import date
from email.message import Message
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from papyrus.core.interfaces import EngineFailure
from papyrus.core.models import Account
from papyrus.fetching.transport import Resource, target

_HTML = {"text/html", "application/xhtml+xml"}
_LOGIN = re.compile(
    r"\b(?:sign in|log ?in|authentication required|access denied|verify you are human)\b", re.I
)
_LOADING = re.compile(
    r"(?:loading(?:\s+(?:data|content|page))?[….! ]*|"
    r".{0,60}(?:enable javascript|javascript is required).{0,80})?",
    re.I,
)


@dataclass(frozen=True, slots=True, repr=False)
class Document:
    body: str
    media_type: str
    date: str | None
    gated: bool = False
    shell: bool = False


def _date(soup: BeautifulSoup | None, modified: str | None) -> str | None:
    if soup is not None:
        for meta in soup.select('meta[content], time[itemprop="datePublished"][datetime]'):
            field = meta.get("property") or meta.get("name") or meta.get("itemprop")
            if str(field).lower() not in {"article:published_time", "datepublished", "date"}:
                continue
            value = str(meta.get("content") or meta.get("datetime")).strip()
            if re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[T ])", value):
                try:
                    return date.fromisoformat(value[:10]).isoformat()
                except ValueError:
                    continue
    if modified:
        try:
            return parsedate_to_datetime(modified).date().isoformat()
        except (ValueError, TypeError, OverflowError):
            pass
    return None


def decode(resource: Resource) -> Document:
    if resource.status in {401, 403, 407, 429, 451}:
        raise EngineFailure("blocked")
    if resource.status in {404, 410, 204}:
        raise EngineFailure("not_found")
    if resource.status != 200:
        raise EngineFailure("internal")
    header = Message()
    header["content-type"] = resource.headers.get("content-type", "text/html")
    media_type = header.get_content_type()
    if media_type not in _HTML | {"text/plain", "text/markdown"}:
        raise EngineFailure("unsupported")
    charset = header.get_content_charset()
    if charset is None and media_type in _HTML:
        match = re.search(rb"""<meta\s+[^>]*?charset=["']?([\w.-]+)""", resource.data[:1024], re.I)
        if match:
            charset = match[1].decode("ascii")
    try:
        body = resource.data.decode(charset or "utf-8-sig")
    except (LookupError, UnicodeError):
        raise EngineFailure("unsupported") from None
    if not body.strip():
        raise EngineFailure("not_found")
    modified = resource.headers.get("last-modified")
    if media_type not in _HTML:
        return Document(body, media_type, _date(None, modified))

    soup = BeautifulSoup(body, "html.parser")
    published = _date(soup, modified)
    scripts = soup.script is not None
    for node in soup.select("head, script, style, template, noscript, [hidden], nav, footer"):
        node.decompose()
    visible = soup.get_text(" ", strip=True)
    gated = soup.select_one('input[type="password" i]') is not None or (
        len(visible) < 300
        and bool(_LOGIN.search(visible))
        and (soup.form is not None or len(visible) < 90)
    )
    shell = scripts and _LOADING.fullmatch(visible) is not None
    if not visible and not (shell or gated):
        raise EngineFailure("not_found")
    return Document(body, media_type, published, gated, shell)


def login_form(resource: Resource, account: Account) -> tuple[httpx.URL, dict[str, str]]:
    """Submit only an advertised, unambiguous same-site password form."""
    page = decode(resource)
    soup = BeautifulSoup(page.body, "html.parser")
    passwords = soup.select('form input[type="password" i][name]')
    if len(passwords) != 1:
        raise EngineFailure("blocked")
    password = passwords[0]
    form = password.find_parent("form")
    if form is None or str(form.get("method")).lower() != "post":
        raise EngineFailure("blocked")
    users = [
        field
        for field in form.select("input[name]")
        if str(field.get("type", "text")).lower() in {"text", "email"}
    ]
    if len(users) != 1 or users[0]["name"] == password["name"]:
        raise EngineFailure("blocked")
    base = str(resource.url)
    if soup.base and soup.base.get("href"):
        base = str(target(urljoin(base, str(soup.base["href"])), site=resource.url))
    action = urljoin(base, str(form.get("action") or resource.url))
    fields = {
        str(field["name"]): str(field.get("value", ""))
        for field in form.select('input[type="hidden" i][name]')
    }
    fields[str(users[0]["name"])] = account.username.get_secret_value()
    fields[str(password["name"])] = account.password.get_secret_value()
    return target(action, site=resource.url), fields
