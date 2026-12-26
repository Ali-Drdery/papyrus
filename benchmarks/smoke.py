"""Check an already running local engine. This file has no submission mode."""

import argparse

import httpx

from papyrus.core.config import CALL_TIMEOUT_SECONDS, DEFAULT_PORT, HOST, RESPONSE_LIMITS
from papyrus.core.models import CONTRACT, FindResponse, InspectResponse, OpenResponse


def check(client: httpx.Client, query: str) -> None:
    def post(path: str, **fields: str | None) -> bytes:
        response = client.post(path, json={"contract": CONTRACT, **fields})
        if not response.is_success or len(response.content) > RESPONSE_LIMITS[path]:
            raise SystemExit(f"{path} failed the HTTP status or size check")
        return response.content

    found = FindResponse.model_validate_json(post("/find", query=query, role=None, freshness=None))
    if not found.results:
        raise SystemExit("No results. Choose a query with a local match.")
    url = found.results[0].url
    inspected = InspectResponse.model_validate_json(post("/inspect", url=url, query=query))
    if not inspected.outline:
        raise SystemExit("No slices. Check the fixture and local budget.")
    first = inspected.outline[0]
    opened = OpenResponse.model_validate_json(post("/open", url=url, slice_id=first.slice_id))
    if (opened.slice_id, opened.kind) != (first.slice_id, first.kind):
        raise SystemExit("The opened slice does not match the outline.")
    print(f"Local check passed ({len(found.results)} results, {len(inspected.outline)} slices).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--query", default="Which labels go on reusable crates?")
    args = parser.parse_args()
    with httpx.Client(
        base_url=f"http://{HOST}:{args.port}",
        timeout=CALL_TIMEOUT_SECONDS,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        check(client, args.query)
