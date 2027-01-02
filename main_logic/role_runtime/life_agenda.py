"""Explicit desk actions for one shared naming appointment per role."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from main_logic.hobby_ledger import Agenda, HobbyLedger, alias, cover_title_pair

__all__ = ["Agenda", "NamingEdit", "alias", "cover_title_pair", "read_agenda"]


def read_agenda(ledger: HobbyLedger) -> Agenda | None:
    """Off-loop read for a reopened desk. A missing book stays missing."""
    try:
        return ledger.read_agenda()
    except (sqlite3.Error, ValueError):
        return None


@dataclass(slots=True, repr=False)
class NamingEdit:
    """Only a confirmed action against the displayed work and revision.

    A date books or reschedules. A choice fulfils a due appointment.
    With neither, cancel the appointment, or explicitly restore an original.
    """

    work_id: str
    revision: int
    day: date | None = None
    choice: int | None = field(default=None, kw_only=True)
    restore: bool = field(default=False, kw_only=True)
    committed: bool = field(default=False, init=False)

    def apply(self, ledger: HobbyLedger, *, today: date, authorized: Callable[[], bool]) -> bool:
        """Run in Studio's writer. Retain the receipt even if refreshing the view fails."""
        self.committed = ledger.change_naming(
            self.work_id, self.revision, self.day, choice=self.choice, restore=self.restore,
            today=today, authorized=authorized,
        )
        return self.committed
