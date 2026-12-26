"""Runner limits and local policy. None of these settings add request fields."""

from pydantic import BaseModel, ConfigDict, Field

HOST = "127.0.0.1"
DEFAULT_PORT = 8787
RESPONSE_LIMITS = {"/find": 64 * 1024, "/inspect": 64 * 1024, "/open": 256 * 1024}
CALL_TIMEOUT_SECONDS = 20
LARGE_SOURCE_TIMEOUT_SECONDS = 60


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence_tokens: int = Field(default=512, gt=0)
    # Leave headroom for request parsing and transport within the runner's deadlines.
    timeout_seconds: float = Field(default=19, gt=0, le=CALL_TIMEOUT_SECONDS)
    large_timeout_seconds: float = Field(default=59, gt=0, le=LARGE_SOURCE_TIMEOUT_SECONDS)
    large_source_urls: frozenset[str] = frozenset()

    def timeout_for(self, url: str | None) -> float:
        if url in self.large_source_urls:
            return self.large_timeout_seconds
        return self.timeout_seconds
