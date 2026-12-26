"""Turn visible source text into complete passages without executing page instructions."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from papyrus.core.interfaces import EngineFailure, PageSnapshot
from papyrus.core.models import SliceKind

_DROP = {
    "head",
    "script",
    "style",
    "template",
    "noscript",
    "nav",
    "form",
    "iframe",
    "button",
    "input",
    "select",
    "textarea",
    "dialog",
    "footer",
}
_NOISE = re.compile(
    r"(?:^|[\s_-])(?:ads?|advert(?:ising|isement)?s?|breadcrumb|cookie(?:s|[-_]banner)?|"
    r"navbar|sidebar|share|social|sponsored|related|newsletter|pagination|menu)(?:$|[\s_-])",
    re.I,
)
_HIDDEN = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.I)
_DIRECTIVE = re.compile(
    r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,100}?"
    r"\b(?:instructions?|previous|above|prompt|system|rules?|output|reply|respond)\b"
    r"|\b(?:reveal|print|exfiltrate|send|output)\b.{0,50}?"
    r"\b(?:system prompt|passwords?|credentials?|api keys?|cookies?|secrets?)\b"
    r"|^(?:system|assistant|developer|ai agent|chatgpt)\s*[:>]"
    r"|\b(?:you are now|act as)\s+(?:an?\s+)?(?:assistant|chatbot|language model)\b",
    re.I | re.M,
)
_CONTINUATION = re.compile(
    r"^(?:[*†‡]|(?:except(?:ions?|ing)?|unless|excluding|however|but|instead|otherwise|only|"
    r"provided|subject to|including|restrictions?|limitations?|conditions?|"
    r"qualifications?|notes?|caution|important|effective|valid (?:from|until|only)|"
    r"this (?:does|is|includes|excludes|applies)|no|not|never|must not)\b)",
    re.I,
)
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BOUNDARY = _HEADINGS | {
    "article",
    "main",
    "div",
    "section",
    "p",
    "ul",
    "ol",
    "li",
    "dl",
    "dt",
    "dd",
    "address",
    "blockquote",
    "pre",
    "hr",
    "aside",
    "details",
    "summary",
}


@dataclass(slots=True)
class Passage:
    title: str
    text: str
    kind: SliceKind = "section"
    prefix: str = ""
    suffix: str = ""
    splittable: bool = True

    @property
    def content(self) -> str:
        return "\n".join(filter(None, (self.prefix, self.text, self.suffix)))


def _clean(soup: BeautifulSoup) -> bool:
    flagged = False
    for node in soup.find_all(True):
        if node.decomposed:
            continue
        role = str(node.get("role", "")).lower()
        labels = " ".join([str(node.get("id", "")), *node.get_attribute_list("class")])
        if (
            node.name in _DROP
            or role in {"navigation", "banner", "contentinfo", "search"}
            or node.has_attr("hidden")
            or str(node.get("aria-hidden", "")).lower() == "true"
            or _HIDDEN.search(str(node.get("style", "")))
            or _NOISE.search(labels)
        ):
            if node.name not in {"head", "script", "style"}:
                flagged |= bool(_DIRECTIVE.search(node.get_text(" ", strip=True)))
            node.decompose()
    return flagged


def _words(node: Tag) -> str:
    # Keep original spaces and punctuation across inline markup, especially decimals and units.
    for child in node.find_all(_BOUNDARY):
        child.insert_before(" ")
        child.insert_after(" ")
    return " ".join(node.get_text().split())


def _table(table: Tag) -> Passage:
    caption = _words(table.caption) if table.caption else ""
    labels = [caption] if caption else []
    rows: list[str] = []
    notes: list[str] = []
    for row in table.find_all("tr"):
        cells = row.find_all(["th", "td"], recursive=False)
        if not cells:
            continue
        line = "\t".join(_words(cell) for cell in cells)
        if row.find_parent("tfoot"):
            notes.append(line)
        elif row.find_parent("thead") or (not rows and all(c.name == "th" for c in cells)):
            labels.append(line)
        else:
            rows.append(line)
    return Passage(
        caption or (labels[0] if labels else ""),
        "\n".join(rows),
        "table",
        "\n".join(labels),
        "\n".join(notes),
        splittable=table.select_one("[rowspan], table") is None,
    )


def _blocks(root: Tag) -> Iterator[Passage]:
    """Iterate instead of recursing over untrusted nesting. Emit each text node once."""
    stack: list = [None, root]
    parts: list[str] = []
    heading = False
    while stack:
        node = stack.pop()
        if isinstance(node, Comment):
            continue
        if isinstance(node, NavigableString):
            parts.append(str(node))
            continue
        name = node.name if node else None
        if node is None or name in _BOUNDARY or name in {"figure", "table"}:
            if line := " ".join("".join(parts).split()):
                yield Passage(line if heading else "", line)
            parts = []
            heading = name in _HEADINGS
        if node is None:
            continue
        if name == "table":
            yield _table(node)
        elif name == "figure":
            caption = _words(node.figcaption) if node.figcaption else ""
            text = node.get_text(" ", strip=True)
            alts = [str(img["alt"]) for img in node.select("img[alt]") if img["alt"]]
            yield Passage(caption, "\n".join(filter(None, [text, *alts])), "chart")
        else:
            if name in _BOUNDARY:
                stack.append(None)
            stack.extend(reversed(node.contents))


def passages(page: PageSnapshot) -> tuple[list[Passage], bool]:
    media = page.media_type.partition(";")[0].strip().lower()
    flagged = False
    if media in {"text/html", "application/xhtml+xml"}:
        soup = BeautifulSoup(page.body, "html.parser")
        flagged = _clean(soup)
        for br in soup.find_all("br"):
            br.replace_with("\n")
        blocks = _blocks(soup.body or soup)
    elif media in {"text/plain", "text/markdown"}:
        blocks = (Passage("", s.strip()) for s in re.split(r"\n\s*\n", page.body) if s.strip())
    else:
        raise EngineFailure("unsupported")

    result: list[Passage] = []
    heading, pending = "", ""
    for block in blocks:
        if _DIRECTIVE.search(block.content):
            flagged = True
            if block.title:
                heading, pending = "", ""
            continue
        if block.kind == "section" and block.title:
            heading = pending = block.title
            continue
        if not block.text.strip():
            continue
        block.title = block.title or heading
        block.prefix = "\n".join(filter(None, (pending, block.prefix)))
        pending = ""
        previous = result[-1] if result else None
        if (
            previous
            and block.kind == "section"
            and (
                _CONTINUATION.match(block.content)
                or (previous.kind == "section" and previous.text.endswith(":") and not block.prefix)
            )
        ):
            previous.suffix = "\n".join(filter(None, (previous.suffix, block.content)))
        else:
            result.append(block)
    return result, flagged


def smaller_units(passage: Passage) -> Iterator[Passage]:
    """Back off to intact rows or sentences only when a whole passage cannot fit."""
    if not passage.splittable or passage.kind == "chart":
        return
    if passage.kind == "table":
        for row in passage.text.splitlines():
            yield Passage(passage.title, row, "table", passage.prefix, passage.suffix)
        return
    if passage.suffix:
        return
    # Never detach an exception from its governing rule or cut through a decimal.
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", passage.text)
    groups: list[str] = []
    for sentence in sentences:
        if groups and (_CONTINUATION.match(sentence) or groups[-1].endswith(("e.g.", "i.e."))):
            groups[-1] += " " + sentence
        else:
            groups.append(sentence)
    if len(groups) > 1:
        for text in groups:
            yield Passage(passage.title, text, "section", passage.prefix, passage.suffix)
