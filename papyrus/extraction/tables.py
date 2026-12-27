"""Read table structure without guessing values or discarding empty columns."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from bs4 import Tag

from papyrus.core.interfaces import EngineFailure

YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d|[.,]\d)")
SCALE = re.compile(r"\b(?:in (?:thousands|millions|billions)|units?\s*[:(])", re.I)
NOTE = re.compile(r"^(?:\(\d{1,2}\)|\[\d{1,2}\]|[*†‡]+)\s+\D")
_PERIOD = re.compile(r"\b(?:quarter|months?|year|period)s? ended\b|\bas (?:a|of)\b", re.I)
_AMOUNT = re.compile(r"^[($€£¥+\-\N{MINUS SIGN}\s]*\d[\d.,\s]*[)%]*$")
_MAX_COLUMNS = 256
_COLUMN = re.compile(r"\t| {2,}")


@dataclass(slots=True)
class Table:
    title: str
    header: str
    body: str
    notes: str
    splittable: bool
    groups: frozenset[int] = frozenset()


def first_column(line: str) -> str:
    if line.lstrip().startswith("|") and line.count("|") >= 2:
        return line.lstrip()[1:].partition("|")[0].strip()
    return _COLUMN.split(line.strip(), maxsplit=1)[0]


def fixed_table(page: str) -> Table | None:
    """Recognize fixed-width statements with year columns. Retain the source alignment."""
    lines = [line.rstrip() for line in page.splitlines() if line.strip()]
    for index, line in enumerate(lines[:15]):
        fields = _COLUMN.split(line.strip())
        if sum(bool(YEAR.search(field)) for field in fields) < 2:
            continue
        rows = lines[index + 1 :]
        # Require several columns of real measurements, not a paragraph referring to dates.
        if (
            sum(
                sum(bool(_AMOUNT.match(s)) for s in _COLUMN.split(row.strip())) >= 2 for row in rows
            )
            < 2
        ):
            continue
        labels = lines[: index + 1]
        body: list[str] = []
        notes: list[str] = []
        for row in rows:
            if NOTE.match(row.strip()):
                notes.append(row)
            elif (
                body
                and row.lstrip()[:1].isdigit()
                and not _COLUMN.search(body[-1].strip())
                and not body[-1].endswith(":")
            ):
                # A superscript can put a row label and its amounts on separate baselines.
                body[-1] = body[-1] + "\t" + row
            else:
                body.append(row)
        if body:
            title = max(labels, key=lambda s: sum(c.isalpha() for c in s)).strip()
            return Table(title, "\n".join(labels), "\n".join(body), "\n".join(notes), True)
    return None


def _span(cell: Tag, attribute: str) -> int:
    value = str(cell.get(attribute, "1")).strip()
    if len(value) > 5 or not value.isdecimal():
        return 1
    return int(value)


def _grid(table: Tag, words: Callable[[Tag], str]) -> Iterator[tuple[str, list[str]]]:
    """Repeat row labels only where declared. Preserve positions under spanning headers."""
    carried: dict[int, tuple[int, str]] = {}
    remaining = 4 * 1024 * 1024  # Limit expansion of untrusted spans.
    for row in table.find_all("tr"):
        if row.find_parent("table") is not table:
            continue
        cells = row.find_all(["th", "td"], recursive=False)
        values = {col: text for col, (_, text) in carried.items()}
        carried = {col: (n - 1, t) for col, (n, t) in carried.items() if n > 1}
        column = 0
        for cell in cells:
            while column in values:
                column += 1
            width = max(1, _span(cell, "colspan"))
            height = _span(cell, "rowspan")
            if column + width > _MAX_COLUMNS:
                raise EngineFailure("unsupported")
            text = words(cell)
            for offset in range(width):
                # A label on a colspan applies from its first column to the next label.
                values[column] = text if offset == 0 else ""
                if height > 1:
                    carried[column] = (height - 1, values[column])
                column += 1
        if not any(values.values()):
            continue
        remaining -= sum(len(value) + 1 for value in values.values())
        if remaining < 0:
            raise EngineFailure("unsupported")
        lone_label = sum(bool(s) for s in values.values()) == 1
        if row.find_parent("tfoot"):
            kind = "foot"
        elif lone_label and any(
            c.get("scope") == "rowgroup"
            or (
                c.get("scope") == "row"
                and (
                    c.find(["b", "strong"])
                    or re.search(r"font-weight:\s*(?:bold|[7-9]00)", str(c.get("style", "")), re.I)
                )
            )
            for c in cells
        ):
            kind = "group"
        elif row.find_parent("thead") or (
            any(c.name == "th" for c in cells)
            and all(c.name == "th" or not c.get_text(strip=True) for c in cells)
            and not any(c.get("scope") == "row" for c in cells)
        ):
            kind = "head"
        else:
            kind = "body"
        yield kind, [values.get(i, "") for i in range(max(values) + 1)]


def read_table(table: Tag, words: Callable[[Tag], str]) -> Table:
    caption = words(table.caption) if table.caption else ""
    labels = [caption] if caption else []
    rows: list[str] = []
    notes: list[str] = []
    groups: set[int] = set()
    splittable = table.select_one('table, [rowspan="0"]') is None
    grid = list(_grid(table, words))
    # Some tables have titles, units and periods in several ordinary td rows.
    # Never promote data preceding a repeated header into column labels.
    dated_header = -1
    for i, (kind, cells) in enumerate(grid[:10]):
        if kind == "foot" or any(_AMOUNT.fullmatch(s) and not YEAR.fullmatch(s) for s in cells):
            break
        if sum(bool(YEAR.search(s)) for s in cells[1:]) >= 2:
            dated_header = i
            break
    for i, (kind, cells) in enumerate(grid):
        line = "\t".join(cells).rstrip()
        visible = [s for s in cells if s]
        header = (
            kind == "head"
            or i <= dated_header
            or (len(visible) == 1 and (SCALE.search(line) or _PERIOD.search(line)))
        )
        if kind == "foot" or (rows and NOTE.match(line) and len(visible) <= 2):
            notes.append(line)
        elif header and not rows:
            labels.append(line)
        else:
            if kind == "head":  # A change of columns midway cannot share the first header.
                splittable = False
            if kind == "group":
                groups.add(len(rows))
            rows.append(line)
    return Table(
        caption or next((s.strip() for s in labels if s.strip()), ""),
        "\n".join(labels),
        "\n".join(rows),
        "\n".join(notes),
        splittable,
        frozenset(groups),
    )


def row_units(text: str, groups: frozenset[int] = frozenset()) -> Iterator[tuple[str, str]]:
    """Keep subheadings such as a segment name with each of their data rows."""
    group = ""
    for i, line in enumerate(text.splitlines()):
        label = line.strip()
        if i in groups or (
            not _COLUMN.search(label)
            and "|" not in label
            and (label.endswith(":") or (label.isupper() and not any(c.isdigit() for c in label)))
        ):
            group = line
        else:
            yield group, line
