"""Keep the published request/response examples runnable against the fixture app."""

import json
import re
from pathlib import Path

import pytest

from papyrus.core.models import ErrorResponse, FindRequest


@pytest.mark.anyio
async def test_contract_examples_match_local_engine(client):
    document = (Path(__file__).parents[2] / "docs" / "contracts.md").read_text(encoding="utf-8")
    examples = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", document, re.S)]
    find, results, inspect, outline, opened, evidence, optional, error = examples
    for path, request, expected in (
        ("/find", find, results),
        ("/inspect", inspect, outline),
        ("/open", opened, evidence),
    ):
        response = await client.post(path, json=request)
        assert response.status_code == 200
        assert response.json() == expected
    FindRequest.model_validate(optional)
    assert (await client.post("/find", json=optional)).status_code == 200
    ErrorResponse.model_validate(error)
    missing = await client.post("/open", json=opened | {"slice_id": "absent"})
    assert missing.json() == error
