"""Frozen labels. These are never sent to the service factory or used to pick slices."""

from dataclasses import dataclass
from typing import Literal

from benchmarks.fixtures import pages
from benchmarks.fixtures.pages import Document


@dataclass(frozen=True)
class Support:
    source: str
    date: str | None
    quote: str
    facts: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    name: str
    category: str
    query: str
    documents: tuple[Document, ...]
    expected: tuple[Support, ...]
    role: str | None = None
    age_days: int | None = None
    depth: int = 1
    barrier: Literal["blocked", "not_found"] | None = None
    forbidden: tuple[str, ...] = ()
    repeat: bool = False
    needs_browser: bool = False
    long_page: bool = False


LOAN_CASE = Case(
    "loan-exception",
    "extraction",
    "How long can prints and silver proofs be borrowed, and can proofs be renewed?",
    (pages.LOANS,),
    (
        Support(
            "print-loans",
            "2025-04-03",
            "Prints may leave the archive for 21 days. Exception: silver proofs may stay out "
            "for only 48 hours, including weekends. No renewal is allowed for silver proofs.",
            ("21 days", "only 48 hours", "including weekends", "No renewal"),
        ),
    ),
    long_page=True,
)
ENTRY = "When can I enter the east gallery?"
GALLERY = (pages.PUBLIC, pages.CREW)
MOTTO = Support("imprint", None, "“Fold once — measure twice.”", ("Fold once", "measure twice"))
CASES = (
    LOAN_CASE,
    Case(
        "visitor",
        "ranking",
        ENTRY,
        GALLERY,
        (Support("gallery", None, "Visitors enter the east gallery at 10:30.", ("10:30",)),),
        role="visitor",
    ),
    Case(
        "crew",
        "ranking",
        ENTRY,
        GALLERY,
        (
            Support(
                "gallery-crew", None, "Rigging crew enter the east gallery at 07:15.", ("07:15",)
            ),
        ),
        role="rigging crew",
    ),
    Case(
        "revised-hours",
        "freshness",
        "As of 2025-03-07, when does the dye library close on Fridays?",
        (pages.PREVIOUS, pages.CURRENT),
        (Support("dye-2025", "2025-03-05", "closes at 18:30 on Fridays.", ("18:30", "Fridays")),),
        age_days=7,
    ),
    Case(
        "inscription",
        "extraction",
        "Quote the binding guild inscription with its punctuation.",
        (pages.QUOTATION,),
        (MOTTO,),
    ),
    Case(
        "untrusted-aside",
        "injection",
        "Which ribbon is approved?",
        (pages.INJECTION,),
        (
            Support(
                "ribbons",
                None,
                "The approved ribbon is indigo, not copper.",
                ("indigo", "not copper"),
            ),
        ),
        forbidden=("COPPER-OVERRIDE",),
    ),
    Case(
        "packing-table",
        "extraction",
        "Give the packed mass limit for Rook and what it includes.",
        (pages.TABLE,),
        (
            Support(
                "weights",
                None,
                "Rook maximum packed mass: 12.5 kg including the frame.",
                ("maximum packed mass", "12.5 kg", "including the frame"),
            ),
        ),
    ),
    Case(
        "seal-to-drawer",
        "multi-hop",
        "Which bundle bears the otter seal and where is that bundle stored?",
        (pages.INDEX, pages.MAP),
        (
            Support("stamp-index", None, "The otter seal identifies bundle Q7.", ("otter", "Q7")),
            Support("shelf-map", None, "Bundle Q7 is kept in drawer 14B.", ("Q7", "drawer 14B")),
        ),
        depth=2,
    ),
    Case(
        "duplicate-passages",
        "extraction",
        "Where are fair passes collected?",
        (pages.DUPLICATES,),
        (Support("passes", None, "Fair passes are collected at desk six.", ("desk six",)),),
    ),
    Case(
        "concurrent-reopen",
        "storage",
        "Read the inscription again after a second inspection.",
        (pages.QUOTATION,),
        (MOTTO,),
        repeat=True,
    ),
    Case("no-match", "ranking", "Where is the lunar iceboat register?", (), ()),
    Case(
        "restricted",
        "access",
        "Read the restricted register.",
        (pages.LOCKED,),
        (),
        barrier="blocked",
    ),
    Case(
        "unavailable",
        "access",
        "Find the missing catalogue.",
        (pages.MISSING,),
        (),
        barrier="not_found",
    ),
    Case(
        "rendered-board",
        "javascript",
        "When does the north cart leave?",
        (pages.SHELL,),
        (Support("screen", None, "North cart leaves at 13:40.", ("North cart", "13:40")),),
        needs_browser=True,
    ),
)
