"""Read pre-labeled sections from the synthetic fixture in document order."""

from bs4 import BeautifulSoup

from papyrus.core.interfaces import EngineFailure, Extraction, PageSnapshot, SelectedSlice
from papyrus.core.models import EngineWarning, OutlineSlice


class MockExtractor:
    async def extract(self, page: PageSnapshot, *, query: str, token_budget: int) -> Extraction:
        document = BeautifulSoup(page.body, "html.parser")
        slices: list[SelectedSlice] = []
        warnings: list[EngineWarning] = []
        for section in document.select("section[data-tokens]"):
            heading, paragraph = section.h2, section.p
            if heading is None or paragraph is None or not section.get("id"):
                raise EngineFailure("internal")
            # Precomputed with cl100k_base so the mock never downloads a vocabulary.
            tokens = int(str(section["data-tokens"]))
            if tokens > token_budget:
                warnings.append(
                    EngineWarning(code="partial", detail="[MOCK] Fixture budget reached.")
                )
                break
            token_budget -= tokens
            slices.append(
                SelectedSlice(
                    outline=OutlineSlice(
                        slice_id=f"mock-{page.version}-{section['id']}",
                        kind="section",
                        title=heading.get_text(),
                        tokens=tokens,
                    ),
                    content=paragraph.get_text(),
                    date=page.date,
                )
            )
        return Extraction(tuple(slices), tuple(warnings))
