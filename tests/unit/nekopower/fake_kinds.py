"""Kinds of the catalog whose program is the fake agent of ``fake_acp.py``, for tests of the host around them."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from nekopower.acp.account_book import AccountBook
from nekopower.acp.accounts import AccountWays
from nekopower.acp.catalog import Found, Kind
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.provider import AcpKindDriver

FAKE = Path(__file__).with_name("fake_acp.py")
# What such an agent does in a turn it is given no steps for: it reports that it is done.
REPORT = "host report " + json.dumps({"status": "ready", "summary": "done"})


class FakeKind(AcpKindDriver):
    """A driver of the fake agent, each with a home of its own; with accounts where ``ways`` are given."""

    is_installed = True

    def __init__(self, kind: Kind, tmp_path: Path, *, ways: AccountWays | None = None, **environment: str) -> None:
        self.home = tmp_path / f"{kind.id}-home"
        everything = {
            **os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "FAKE_ACP_HOME": str(self.home), "FAKE_ACP_STEPS": json.dumps([REPORT]), **environment,
        }
        self.environment = everything
        super().__init__(kind, environment=everything, accounts=AccountBook(
            tmp_path / f"{kind.id}-accounts", find=self.found, kinds={kind.id: kind}, ways={kind.id: ways}.get,
            environment=lambda: everything, window=lambda *_args: None,
        ) if ways is not None else None)

    def found(self, _name: str) -> Found:
        if not self.is_installed:
            raise AcpUnavailable("it is not installed", code="runtime_not_installed", program=self.kind.id)
        return Found(command=(sys.executable, str(FAKE)), path=str(FAKE), version="2.1.0")

    def installed(self) -> bool:
        return self.is_installed

    def launch(self) -> Any:
        from nekopower.acp.driver import AcpLaunch

        return AcpLaunch(argv=self.found(self.kind.id).command, env={})

    def record(self, kind: str) -> list[dict[str, Any]]:
        """What the agent was asked, of one kind (``fake_acp.record``)."""
        try:
            lines = (self.home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [row for row in map(json.loads, lines) if row["kind"] == kind]

    def sessions(self) -> list[dict[str, Any]]:
        return self.record("initialize")
