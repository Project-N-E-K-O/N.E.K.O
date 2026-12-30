"""A second piece is an idea for a free cover, never a reason to start work."""

from datetime import date
from hashlib import sha256

from .hobby_motivation import Motivation

# Count other completed works since the story, not visits or days away.
# An idea can come back after doing something else, then fade from view.
_RECENCY = (3, 4, 3, 2)
RECENT_WORKS = len(_RECENCY)
_MOOD = {"tired": -2, "discouraged": -1, "steady": 0, "hopeful": 1}


def choose(
    *, owner: str, day: date, state: Motivation, edition: int, gap: int,
    feedback: str | None, interest: str | None = None,
) -> bool:
    """Consider one unpaired story at insertion, after the desk chose a cover.

    The ledger owns eligibility and the gap between series. A role gets a
    stable inclination for this cover slot, independent of a new draft's UUID,
    the number of reads, and how long it took to commit the opening.
    """
    if (state.next != "cover" or state.decision != "create"
            or state.reason in ("requested", "commitment", "fresh_start")
            or not 0 <= gap < RECENT_WORKS or feedback not in (None, "encourage")):
        return False

    # On a drawing day, an author fond of writing may still want to return
    # to a character. Count an encouraging vote and its immediate mood once.
    inclination = _RECENCY[gap] + (interest == "journal")
    mood = _MOOD[state.mood_on(day)]
    inclination += mood
    if feedback == "encourage" and mood <= 0:
        inclination += 1

    # Eight equal bands. Leave room for a stand-alone drawing even with
    # encouragement. The next actual edition brings a new opportunity.
    band = sha256(f"{owner}/series/{edition}".encode()).digest()[0] // 32
    return band < max(1, inclination)
