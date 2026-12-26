import pytest

from papyrus.core.interfaces import EngineFailure
from papyrus.core.models import EngineWarning, OpenResponse
from papyrus.storage.memory import MemorySliceStore

pytestmark = pytest.mark.anyio
URL = "https://fixture.invalid/page"


def item(name: str, text: str = "fixture") -> OpenResponse:
    return OpenResponse(slice_id=name, kind="section", content=text, date=None, warnings=[])


async def test_snapshot_is_immutable_and_scoped():
    store = MemorySliceStore()
    snapshot = item("a")
    await store.save(URL, b"", [snapshot])
    snapshot.warnings.append(EngineWarning(code="partial", detail="late"))
    first = await store.get(URL, b"", "a")
    assert first == item("a")
    first.warnings.append(EngineWarning(code="other", detail="changed after retrieval"))
    assert await store.get(URL, b"", "a") == item("a")
    assert await store.get(URL, b"other", "a") is None
    assert await store.get(URL + "/", b"", "a") is None


async def test_save_is_atomic_and_rejects_rebinding():
    store = MemorySliceStore(capacity=2)
    await store.save(URL, b"", [item("a")])
    for batch in (
        [item("b"), item("a", "new text")],
        [item("b"), item("b")],
        [item("a"), item("b"), item("c")],
    ):
        with pytest.raises(EngineFailure):
            await store.save(URL, b"", batch)
        assert await store.get(URL, b"", "a") == item("a")
        assert await store.get(URL, b"", "b") is None


async def test_bounded_cache_evicts_least_recently_used():
    store = MemorySliceStore(capacity=2)
    await store.save(URL, b"", [item("a"), item("b")])
    assert await store.get(URL, b"", "a") is not None
    await store.save(URL, b"", [item("c")])
    assert await store.get(URL, b"", "b") is None
    assert await store.get(URL, b"", "a") == item("a")
    assert await store.get(URL, b"", "c") == item("c")
