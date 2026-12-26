"""Turn visible source text into complete passages without executing page instructions."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PageElement, Tag

from papyrus.core.interfaces import EngineFailure, PageSnapshot
from papyrus.core.models import SliceKind

_DROP = {
    "head",
    "title",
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
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_DIRECTIVE = re.compile(
    r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,100}?"
    r"\b(?:instructions?|previous|above|prompt|system|rules?|output|reply|respond)\b"
    r"|\b(?:reveal|print|exfiltrate|send|output)\b.{0,50}?"
    r"\b(?:system prompt|passwords?|credentials?|api keys?|cookies?|secrets?)\b"
    r"|^(?:system|assistant|developer|ai agent|chatgpt)\s*[:>]"
    r"|\b(?:you are now|act as)\s+(?:an?\s+)?(?:assistant|chatbot|language model)\b",
    re.I | re.M | re.S,
)
_CONTINUATION = re.compile(
    r"(?:[*†‡]|(?:except(?:ions?|ing)?|unless|exclusions?|excluding|however|but|instead|otherwise|only|"
    r"provided|subject to|including|restrictions?|limitations?|conditions?|"
    r"qualifications?|notes?|caution|important|effective|valid (?:from|until|only)|"
    r"(?:this|that|these|those|such) (?:does|is|includes|excludes|applies|limit|rule|"
    r"condition|restriction|requirement|policy)s?|"
    r"applies only|applicable only|as long as|with the exception|closed (?:on|during|for)|"
    r"(?:\w+\s+){1,4}(?:are|is) (?:excluded|exempt|not (?:allowed|permitted|included))|"
    r"no|not|never|must not)\b)",
    re.I,
)
# Some headings supply the only date, scale or unit for every value below them.
_CONTEXT = re.compile(r"[\d(°%/\[]|\b[\wµμ]+[A-Z]\w*\b|\b(?:kg|mg|lb|oz|km|cm|mm|ft|rpm)\b")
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
    "figcaption",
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

    @property
    def signature(self) -> str:
        """Keep measurements case sensitive even when dropping repeated reminders."""
        if self.kind == "section" and not _CONTEXT.search(self.title):
            return " ".join((self.text + "\n" + self.suffix).split())
        return " ".join(self.content.split())


type Block = Passage | Literal["scope_end", "list_end"]


def _directive(text: str) -> bool:
    # Only normalize the screening copy. Evidence always comes from the source.
    return bool(_DIRECTIVE.search(_INVISIBLE.sub("", text)))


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
                flagged |= _directive(node.get_text(" ", strip=True))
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
        if not line.strip():
            continue  # Layout rows cannot supply evidence or a slice title.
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


def _blocks(root: Tag) -> Iterator[Block]:
    """Iterate over untrusted nesting, retaining list and heading boundaries."""
    stack: list[tuple[PageElement, bool]] = [(root, False)]
    parts: list[str] = []
    heading = False
    while stack:
        node, closing = stack.pop()
        if not isinstance(node, Tag):
            # Skip comments, doctypes and processing instructions.
            if type(node) is NavigableString:
                parts.append(str(node))
            continue
        name = node.name
        boundary = node is root or name in _BOUNDARY
        if boundary or name in {"figure", "table"}:
            if line := " ".join("".join(parts).split()):
                yield Passage(line if heading else "", line)
            parts = []
            heading = not closing and name in _HEADINGS
        if closing:
            if name in {"article", "main", "section"}:
                yield "scope_end"
            elif name in {"ol", "ul", "dl"}:
                yield "list_end"
            continue
        if name == "table":
            yield _table(node)
        elif name == "figure":
            caption = _words(node.figcaption) if node.figcaption else ""
            text = _words(node)
            alts = [str(img["alt"]) for img in node.select("img[alt]") if img["alt"]]
            yield Passage(caption, "\n".join(filter(None, [text, *alts])), "chart")
        else:
            if boundary:
                stack.append((node, True))
            stack.extend((child, False) for child in reversed(node.contents))


def _screen(blocks: Iterator[Block]) -> tuple[list[Block], bool]:
    """Screen before joining qualifications. Instructions can straddle a block boundary."""
    safe: list[Block] = []
    flagged = False
    for block in blocks:
        if isinstance(block, Passage):
            if _directive(block.content):
                flagged = True
                if block.title:
                    safe.append("scope_end")
                continue
            previous = safe[-1] if safe else None
            if isinstance(previous, Passage) and _directive(
                previous.content[-150:] + " " + block.content[:150]
            ):
                flagged = True
                safe.pop()
                continue
        safe.append(block)
    return safe, flagged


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

    safe, excluded = _screen(blocks)
    result: list[Passage] = []
    heading, pending = "", ""
    previous: Passage | None = None
    additions: list[str] = []
    qualifying = False

    def finish() -> None:
        if previous and additions:
            previous.suffix = "\n".join(filter(None, (previous.suffix, *additions)))
            additions.clear()

    for block in safe:
        if block == "list_end":
            qualifying = False
            continue
        if block == "scope_end":
            finish()
            heading, pending = "", ""
            previous = None
            qualifying = False
            continue
        if block.kind == "section" and block.title:
            heading = pending = block.title
            qualifying = bool(previous and _CONTINUATION.match(heading))
            continue
        if not block.text.strip():
            continue
        if (
            previous
            and previous.kind == "section"
            and previous.text.endswith(":")
            and block.kind != "section"
            and not additions
            and not pending
        ):
            # A short introduction belongs to the table or figure it labels.
            pending = result.pop().content
            qualifying = False
        if previous and (
            qualifying
            or (not pending and block.kind == "section" and _CONTINUATION.match(block.text))
        ):
            additions.extend(filter(None, (pending, block.content)))
        else:
            finish()
            block.title = block.title or heading
            label = pending or (heading if _CONTEXT.search(heading) else "")
            block.prefix = "\n".join(filter(None, (label, block.prefix)))
            result.append(block)
            previous = block
        # A lead-in governs the whole list, not just the first bullet.
        qualifying |= block.kind == "section" and block.text.endswith(":")
        pending = ""
    finish()
    return result, flagged or excluded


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
    start = 0
    for gap in re.finditer(r"(?<=[.!?])\s+(?=[A-Z0-9])", passage.text):
        if _CONTINUATION.match(passage.text, gap.end()) or passage.text.endswith(
            ("e.g.", "i.e.", "Dr.", "Mr.", "Ms.", "Mrs."), start, gap.start()
        ):
            continue
        # Use original offsets so punctuation and internal whitespace survive.
        yield Passage(passage.title, passage.text[start : gap.start()], prefix=passage.prefix)
        start = gap.end()
    if start:
        yield Passage(passage.title, passage.text[start:], prefix=passage.prefix)
