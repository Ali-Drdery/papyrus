"""Run Papyrus locally with synthetic fixtures. No external retrieval is enabled."""

import argparse
import os
from pathlib import Path

import uvicorn

from papyrus.api.app import create_app
from papyrus.core.config import DEFAULT_PORT, HOST, Settings
from papyrus.fixtures import fixture_services

FIXTURE = Path(__file__).resolve().parent / "tests" / "fixtures" / "workshop.html"
budget = os.environ.get("PAPYRUS_EVIDENCE_TOKENS")
settings = Settings(evidence_tokens=int(budget)) if budget is not None else Settings()
app = create_app(fixture_services(FIXTURE), settings)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", str(DEFAULT_PORT)))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    print("[MOCK] Papyrus is serving a synthetic local fixture.", flush=True)
    uvicorn.run(app, host=HOST, port=args.port, access_log=False)
