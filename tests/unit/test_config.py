import pytest
from pydantic import ValidationError

from papyrus.core.config import (
    CALL_TIMEOUT_SECONDS,
    DEFAULT_PORT,
    HOST,
    LARGE_SOURCE_TIMEOUT_SECONDS,
    RESPONSE_LIMITS,
    Settings,
)


def test_official_limits_and_local_headroom():
    assert (HOST, DEFAULT_PORT) == ("127.0.0.1", 8787)
    assert RESPONSE_LIMITS == {"/find": 65536, "/inspect": 65536, "/open": 262144}
    assert (CALL_TIMEOUT_SECONDS, LARGE_SOURCE_TIMEOUT_SECONDS) == (20, 60)
    url = "https://example.invalid/large"
    assert Settings().timeout_for(url) == 19
    settings = Settings(large_source_urls=frozenset({url}))
    assert settings.timeout_for(None) == settings.timeout_for(url + "?x=1") == 19
    assert settings.timeout_for(url) == 59


@pytest.mark.parametrize(
    "invalid", [{"timeout_seconds": 21}, {"large_timeout_seconds": 61}, {"evidence_tokens": 0}]
)
def test_reject_invalid_settings(invalid):
    with pytest.raises(ValidationError):
        Settings(**invalid)
