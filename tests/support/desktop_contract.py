"""HTTP fields shared by desktop callers and the route tests that exercise each wire format."""

import json
from pathlib import Path


CONTRACT_PATH = Path(__file__).resolve().parents[2] / "frontend/shared-contracts/desktop-contract.v1.json"
DESKTOP_HTTP = {row["path"]: row for row in json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["http"]}


def desktop_fields(path: str, section: str) -> frozenset[str]:
    """Only compare the contracted fields. Routes may also support web-only fields."""
    return frozenset(DESKTOP_HTTP[path][section])
