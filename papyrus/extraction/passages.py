"""Turn visible source text into complete passages without executing page instructions."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PageElement, Tag

from papyrus.core.interfaces import EngineFailure, PageSnapshot
from papyrus.core.models import SliceKind
from papyrus.extraction.tables import NOTE, SCALE, YEAR, fixed_table, read_table, row_units

_DROP = {
    "head",
    "title",
    "script",
    "style",
    "template",
    "noscript",
    "nav",
    "iframe",
    "button",
    "input",
    "select",
    "textarea",
    "label",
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
_MARKDOWN_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+)")
_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
_DIVIDER_CELL = re.compile(r":?-+:?")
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
    section: int = 0
    groups: frozenset[int] = frozenset()
    definition: bool = False

    @property
    def content(self) -> str:
        return "\n".join(filter(None, (self.prefix, self.text, self.suffix)))

    @property
    def signature(self) -> str:
        """Keep measurements case sensitive even when dropping repeated reminders."""
        if self.kind == "section" and not _CONTEXT.search(self.title):
            return " ".join((self.text + "\n" + self.suffix).split())
        return " ".join(self.content.split())


type Block = Passage | Literal["scope_end", "list_start", "list_end"]


def contains_directive(text: str) -> bool:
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
            # Some publishers wrap the entire article in one form. Its controls are
            # still excluded individually, as are ordinary search and login forms.
            or (node.name == "form" and not node.select_one('main, article, [role="main"]'))
            or role in {"navigation", "banner", "contentinfo", "search"}
            or node.has_attr("hidden")
            or str(node.get("aria-hidden", "")).lower() == "true"
            or _HIDDEN.search(str(node.get("style", "")))
            or _NOISE.search(labels)
        ):
            if node.name not in {"head", "script", "style"}:
                flagged |= contains_directive(node.get_text(" ", strip=True))
            node.decompose()
    return flagged


def _words(node: Tag) -> str:
    # Keep original spaces and punctuation across inline markup, especially decimals and units.
    for child in node.find_all(_BOUNDARY):
        child.insert_before(" ")
        child.insert_after(" ")
    return " ".join(node.get_text().split())


def _table(table: Tag) -> Passage:
    data = read_table(table, _words)
    # A compact name/value block describes one setting. Its individual fields
    # (a default, scope, unit, etc.) are not independent table records.
    rows = data.body.splitlines()
    if (
        not data.header
        and 2 <= len(rows) <= 8
        and all(row.count("\t") == 1 and row.partition("\t")[0].endswith(":") for row in rows)
    ):
        return Passage(
            rows[0].split("\t")[1],
            data.body,
            "table",
            suffix=data.notes,
            splittable=False,
            definition=True,
        )
    return Passage(
        data.title, data.body, "table", data.header, data.notes, data.splittable, groups=data.groups
    )


def _continued_table(previous: Passage, current: Passage) -> None:
    """A statement split into consecutive period tables may state the scale just once."""
    if not SCALE.search(previous.prefix) or SCALE.search(current.prefix):
        return
    dates = set(YEAR.findall(current.prefix))
    if not dates or dates != set(YEAR.findall(previous.prefix)):
        return

    def labels(table: Passage) -> set[str]:
        return {s.partition("\t")[0].strip() for s in table.text.splitlines() if "\t" in s} - {""}

    # An unrelated table in the same report can use a different scale.
    if len(labels(previous) & labels(current)) >= 3:
        scale = next(s for s in previous.prefix.splitlines() if SCALE.search(s))
        current.prefix = scale + "\n" + current.prefix


def _blocks(root: Tag) -> Iterator[Block]:
    """Iterate over untrusted nesting, retaining list and heading boundaries."""
    stack: list[tuple[PageElement, bool]] = [(root, False)]
    parts: list[str] = []
    heading = False
    summaries: list[str] = []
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
                if heading and summaries and summaries[-1]:
                    line = summaries[-1] + "\n" + line
                yield Passage(line if heading else "", line)
            parts = []
            heading = not closing and (name in _HEADINGS or name == "dt")
        if closing:
            if name == "details":
                summaries.pop()
                yield "scope_end"
            elif name in {"article", "main", "section"}:
                yield "scope_end"
            elif name in {"ol", "ul", "dl"}:
                yield "list_end"
            continue
        if name == "details":
            summaries.append("")
        if name == "summary" and summaries:
            # Technical manuals often put the signature in a disclosure label,
            # and reuse the same subheadings for every definition.
            summary = node.find(_HEADINGS) or node
            caption = _words(summary)
            if caption:
                summaries[-1] = caption
                yield Passage(caption, caption)
            continue
        if name in {"ol", "ul"}:
            yield "list_start"
        # Older manuals use a bold paragraph as the heading of a reference entry.
        if (
            name == "p"
            and node.parent
            and node.parent.name == "li"
            and len(node.contents) == 1
            and node.find(["b", "strong"], recursive=False)
            and node.find_next_sibling("p")
        ):
            heading = True
        if name == "table":
            yield _table(node)
        elif name == "figure" and not node.find("table"):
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
    last_text = None
    for block in blocks:
        if block == "scope_end":
            last_text = None
        if isinstance(block, Passage):
            if contains_directive(block.content):
                flagged = True
                if block.title:
                    safe.append("scope_end")
                    last_text = None
                continue
            previous = safe[last_text] if last_text is not None else None
            if isinstance(previous, Passage) and contains_directive(
                previous.content[-150:] + " " + block.content[:150]
            ):
                flagged = True
                del safe[last_text:]
                last_text = None
                continue
            last_text = len(safe)
        safe.append(block)
    return safe, flagged


def _markdown(body: str) -> Iterator[Block]:
    """Preserve source paragraphs, code fences and pipe-table headers under their headings."""
    lines: list[str] = []
    fence = ""

    def flush() -> Iterator[Block]:
        if not lines:
            return
        if (
            len(lines) >= 3
            and "|" in lines[0]
            and "|" in lines[1]
            and all(
                _DIVIDER_CELL.fullmatch(c.strip()) for c in lines[1].strip().strip("|").split("|")
            )
        ):
            yield Passage("", "\n".join(lines[2:]), "table", "\n".join(lines[:2]))
        else:
            yield Passage("", "\n".join(lines).strip(), splittable=not _FENCE.match(lines[0]))
        lines.clear()

    for line in body.splitlines():
        if fence:
            lines.append(line)
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
                yield from flush()
        elif marker := _FENCE.match(line):
            yield from flush()
            fence = marker[1]
            lines.append(line)
        elif label := _MARKDOWN_HEADING.match(line):
            yield from flush()
            yield Passage(label[1], label[1])
        elif not line.strip():
            yield from flush()
        else:
            lines.append(line)
    yield from flush()


def _plain_text(body: str) -> Iterator[Block]:
    layout = "\f" in body
    for page in body.split("\f"):
        if layout and (table := fixed_table(page)):
            yield Passage(table.title, table.body, "table", table.header, table.notes)
        else:
            for paragraph in re.split(r"\n\s*\n", page):
                if paragraph.strip():
                    yield Passage("", paragraph.strip())
        yield "scope_end"


def passages(page: PageSnapshot) -> tuple[list[Passage], bool]:
    media = page.media_type.partition(";")[0].strip().lower()
    flagged = False
    if media in {"text/html", "application/xhtml+xml"}:
        soup = BeautifulSoup(page.body, "html.parser")
        flagged = _clean(soup)
        for br in soup.find_all("br"):
            br.replace_with("\n")
        blocks = _blocks(soup.body or soup)
    elif media == "text/markdown":
        blocks = _markdown(page.body)
    elif media == "text/plain":
        blocks = _plain_text(page.body)
    else:
        raise EngineFailure("unsupported")

    safe, excluded = _screen(blocks)
    result: list[Passage] = []
    heading, pending = "", ""
    previous: Passage | None = None
    additions: list[str] = []
    qualifying = False
    lead_in = False
    section = 0

    def finish() -> None:
        if previous and additions:
            previous.suffix = "\n".join(filter(None, (previous.suffix, *additions)))
            additions.clear()

    for block in safe:
        if block == "list_start":
            qualifying |= lead_in
            continue
        if block == "list_end":
            qualifying = lead_in = False
            continue
        if block == "scope_end":
            finish()
            heading, pending = "", ""
            previous = None
            qualifying = lead_in = False
            continue
        if block.kind == "section" and block.title:
            section += 1
            lead_in = False
            heading = pending = block.title
            qualifying = bool(previous and _CONTINUATION.match(heading))
            continue
        if not block.text.strip():
            continue
        if previous and previous.kind == "table" and not pending:
            if (
                block.kind == "section"
                and not additions
                and previous.definition
                and len(block.text) <= 1600
            ):
                # Keep the adjacent explanation with the field values it qualifies.
                additions.append(block.content)
                continue
            if NOTE.match(block.text.lstrip()):
                # Many exports use a separate one-row table for the referenced footnote.
                additions.append(block.content)
                continue
            if block.kind == "table" and not additions:
                _continued_table(previous, block)
        if (
            previous
            and previous.kind == "section"
            and (
                previous.text.endswith(":")
                or (
                    block.kind == "table"
                    and len(previous.text) <= 120
                    and (SCALE.search(previous.text) or not previous.text.endswith((".", "!", "?")))
                )
            )
            and block.kind != "section"
            and not additions
            and not pending
        ):
            # A short introduction belongs to the table or figure it labels.
            pending = result.pop().content
            qualifying = lead_in = False
        if previous and (
            qualifying
            or lead_in
            or (not pending and block.kind == "section" and _CONTINUATION.match(block.text))
        ):
            additions.extend(filter(None, (pending, block.content)))
        else:
            finish()
            block.section = section
            block.title = block.title or heading
            label = pending or (heading if _CONTEXT.search(heading) else "")
            block.prefix = "\n".join(filter(None, (label, block.prefix)))
            result.append(block)
            previous = block
        # Only an explicit list keeps the lead-in active beyond the next block.
        lead_in = block.kind == "section" and block.text.endswith(":")
        pending = ""
    finish()
    return result, flagged or excluded


def smaller_units(passage: Passage) -> Iterator[Passage]:
    """Back off to intact rows or sentences only when a whole passage cannot fit."""
    if not passage.splittable or passage.kind == "chart":
        return
    if passage.kind == "table":
        for group, row in row_units(passage.text, passage.groups):
            header = "\n".join(filter(None, (passage.prefix, group)))
            yield Passage(passage.title, row, "table", header, passage.suffix)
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
