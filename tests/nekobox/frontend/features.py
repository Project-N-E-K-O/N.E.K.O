"""The page's first batch of features, done the way the page does them, without a browser.

What a new user meets and may use, in the order of the plan (``simuser-upgrade-plan.md`` 11.6, 11.7):

- **The seven-day tour and the new-user icebreaker** (``static/tutorial/``). On
  each page load the page asks which tour round is due today (one per
  calendar day, round 1 first); a round that ends normally starts that day's
  icebreaker: a fixed line of NEKO's from the page's own script, two answers
  to press, or free text instead (``/api/icebreaker/free-text/interpret``
  decides what it meant). Lines go into the conversation through
  ``/api/icebreaker/context``; nothing goes over the websocket. While an
  icebreaker runs, and for two hours after one that was left unfinished, the
  page sends no greeting and no proactive request. The tour itself is not
  played here: a due round counts as watched to the end.
- **Choosing a persona preset** after round 1: four presets and a skip
  (``/api/characters/persona-*``). Choosing one clears the recent
  conversation and rebuilds the character, as in the product.
- **NEKO changing its own settings** (``main_logic/self_settings``). Low-risk
  changes the user asked for apply at once; everything else comes as a card
  over the websocket (``nekopower_question``) answered with ``once`` or
  ``deny``. A change of the conversation settings is broadcast
  (``conversation_settings_changed``); the page reads them again, and the
  proactive request follows them (music off means no ``music`` mode).
  Listing and rolling back changes has no place on the chat page (only the
  plugin manager has one), so it is not offered; she can ask NEKO.
- **Recommendations and songs**, both attached to a proactive answer
  (``proactive_recommendations``, ``music_recommendation``). Cards are
  reported as shown when they appear, and pressing reports ``accepted`` or
  ``skipped`` (``/api/proactive/recommendations/<id>/events``). Not pressing
  reports nothing. A song card left alone is accepted by the page after ten
  seconds. A ``[play_music: {...}]`` in a reply makes the page search for
  the song (``/api/music/search``, metadata only).

**Nothing is ever played or opened.** No audio URL is fetched, no playback
state is reported, no link is opened; she is told the computer is muted and
that a page she opens is not shown here. The product believes what the page
told it (a song accepted, a link opened) and nothing more.

Everything that appears in the window comes back as :class:`Shown` items; the
engine records NEKO's lines in the conversation and gives her the rest as it
is. What she can press carries a label (``[b3]``) from :class:`Pressables`;
labels are never used twice in a run, so an old one in her context cannot
press something new. What happened is kept in :attr:`Features.log` for the
run record.
"""
from __future__ import annotations

import datetime as dt
import json
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

from tests.nekobox.frontend.headless import HeadlessFrontend

ICEBREAKER_API = "/api/icebreaker"
ICEBREAKER_SOURCE = "new_user_icebreaker"
ICEBREAKER_SCRIPT_URL = "/static/tutorial/icebreaker/icebreaker_scripts.json"
ICEBREAKER_LOCALE_URL = "/static/tutorial/icebreaker/locales/{locale}.json"
#: An icebreaker left unfinished keeps the greeting and proactive chat away this long after its last step.
ICEBREAKER_BLOCKING_SECONDS = 2 * 60 * 60
#: Rounds of the seven-day tour, one icebreaker day each.
TOUR_ROUNDS = 7
#: The page accepts a song card nobody pressed after this long, while the window is visible.
MUSIC_COUNTDOWN_SECONDS = 10.0
#: How long an accepted song would have kept the page's player busy: nothing is played here and its length is
#: not known, so a song of usual length. Meanwhile the page counts the music as taken, as it would while playing.
MUSIC_ASSUMED_PLAY_SECONDS = 210.0
SETTINGS_TASK_PREFIX = "self-settings:"
#: Recommendation categories delivered as they are: no accept or skip, only "shown".
DIRECT_CATEGORIES = frozenset({"meme"})
#: The categories the page shows a card of (``contentCategories`` in ``static/app/app-recommendations.js``);
#: anything else is not shown, and not reported shown.
CONTENT_CATEGORIES = frozenset({
    "news", "community", "video", "personal", "meme", "vision", "window", "web", "work_break", "anti_slack",
})
RECOMMENDATION_CATEGORY_TEXT = {
    "video": "视频", "news": "新闻", "community": "社区", "personal": "动态", "web": "网页", "meme": "表情包",
}
#: Codes of a store that is full for now: a refusal with one of them is not for good (``request`` in
#: ``static/app/app-recommendations.js``).
FEEDBACK_CAPACITY_CODES = frozenset({"feedback_capacity_reached", "feedback_upload_capacity_reached"})
#: Sources of a proactive message whose song the page offers (``source_mode`` in ``app-proactive.js``).
MUSIC_SOURCE_MODES = frozenset({"music", "both"})
#: What the page takes for an icebreaker route that is no longer this session's
#: (``isIcebreakerRouteInactiveError``): the session is dropped, its route left alone. Only the answer of
#: ``/free-text/interpret`` is read for them; ``/context`` and ``/choice`` know only a ``stale_session`` skip.
ROUTE_INACTIVE_REASONS = frozenset({"route_not_active", "stale_session", "session_id_mismatch", "missing_session_id"})
#: The page's defaults for a first start (``static/app/app-state.js``), as far as the proactive request goes.
PAGE_DEFAULT_SETTINGS: dict[str, Any] = {
    "proactiveChatEnabled": True,
    "proactiveVisionChatEnabled": True,
    "proactiveNewsChatEnabled": False,
    "proactiveCommunityChatEnabled": False,
    "proactiveVideoChatEnabled": True,
    "proactivePersonalChatEnabled": False,
    "proactiveMusicEnabled": True,
    "proactiveMemeEnabled": True,
    "proactiveMiniGameInviteEnabled": True,
    "proactiveTheaterInviteEnabled": True,
    "proactiveChatInterval": 15.0,
    "proactiveVisionInterval": 10.0,
}
#: The page's modes in the order it builds them, with the switch of each (``static/app/app-proactive.js``).
MODE_SWITCHES = (
    ("news", "proactiveNewsChatEnabled"),
    ("community", "proactiveCommunityChatEnabled"),
    ("video", "proactiveVideoChatEnabled"),
    ("music", "proactiveMusicEnabled"),
    ("meme", "proactiveMemeEnabled"),
)
_MUSIC_COMMAND = re.compile(r"\[play_music:\s*(\{[\s\S]*?\})\]")
_MUSIC_COMMAND_ANY = re.compile(r"\[play_music:[^\]]*(\]|$)")

NEKO_LINE = "neko"
HER_LINE = "her"
UI = "ui"


@dataclass
class Shown:
    """One thing that appeared in the window: a line of NEKO's, a line of hers the page sent, or anything else."""

    kind: str  # NEKO_LINE | HER_LINE | UI
    text: str
    at: float
    #: Which feature it belongs to ("icebreaker", "settings", ...).
    source: str = ""


@dataclass
class Button:
    label: str
    group: str
    text: str
    action: dict[str, Any]


class Pressables:
    """What she can press in the window right now, each under a label never used before in the run."""

    def __init__(self) -> None:
        self._next = 1
        self._buttons: dict[str, Button] = {}

    def offer(self, group: str, items: list[tuple[str, dict[str, Any]]]) -> list[Button]:
        """Put up the buttons of ``group``; whatever the group had before is taken down."""
        self.withdraw(group)
        buttons = []
        for text, action in items:
            button = Button(label=f"b{self._next}", group=group, text=text, action=dict(action))
            self._next += 1
            self._buttons[button.label] = button
            buttons.append(button)
        return buttons

    def withdraw(self, group: str) -> bool:
        gone = [label for label, button in self._buttons.items() if button.group == group]
        for label in gone:
            del self._buttons[label]
        return bool(gone)

    def withdraw_all(self) -> None:
        self._buttons.clear()

    def get(self, label: str) -> Button | None:
        return self._buttons.get(label)

    def has(self, group: str) -> bool:
        return any(button.group == group for button in self._buttons.values())

    def groups(self) -> list[str]:
        return list(dict.fromkeys(button.group for button in self._buttons.values()))

    def to_dict(self) -> dict[str, Any]:
        return {"next": self._next}

    def restore(self, data: dict[str, Any]) -> None:
        """A resumed run: labels go on from where they were. The window is new, so nothing is up."""
        self._next = max(1, int(data.get("next") or 1))
        self._buttons.clear()


def refused_for_good(status: int | None, answer: dict[str, Any]) -> bool:
    """A card's event the server will never take (``error.permanent`` on the page): 409 or 422, unless the store is
    only full for now. The card is then no longer valid; any other failure leaves it up to be answered again."""
    return status in (409, 422) and str(answer.get("error_code") or "") not in FEEDBACK_CAPACITY_CODES


def content_url(value: Any) -> str:
    """A link the page shows a card with (``contentUrl``): http(s), no user name or password; empty otherwise."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 -- a port out of range is no link to the page either
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        return ""
    if any(character.isspace() for character in parts.netloc):
        return ""
    return value


def buttons_text(buttons: list[Button]) -> str:
    return "  ".join(f"[{button.label}] {button.text}" for button in buttons)


@dataclass
class PageStorage:
    """What the page keeps in the browser's local storage: it outlives every window of the run.

    The tour (``static/tutorial/core/seven-day-state.js``) and the icebreaker
    days (``neko.new_user_icebreaker.v1``). Times are the run's simulated epoch seconds.
    """

    first_seen_date: str = ""
    completed_rounds: list[int] = field(default_factory=list)
    skipped_rounds: list[int] = field(default_factory=list)
    last_auto_shown_date: str = ""
    #: Day number (as a string, as the page keys it) -> the page's entry for that day.
    icebreaker_days: dict[str, dict[str, Any]] = field(default_factory=dict)

    def round_settled(self, round_number: int) -> bool:
        return round_number in self.completed_rounds or round_number in self.skipped_rounds

    def next_auto_round(self, today: dt.date) -> int | None:
        """The tour round due today, if any (``getNextAutoRound``): one a day, round 1 until it is settled."""
        if not self.first_seen_date:
            self.first_seen_date = today.isoformat()
        if self.last_auto_shown_date == today.isoformat():
            return None
        if not self.round_settled(1):
            return 1
        delta = (today - dt.date.fromisoformat(self.first_seen_date)).days
        for round_number in range(2, min(TOUR_ROUNDS, delta + 1) + 1):
            if not self.round_settled(round_number):
                return round_number
        return None

    def settle_round(self, round_number: int, today: dt.date, *, outcome: str = "complete") -> None:
        self.last_auto_shown_date = today.isoformat()
        target = self.completed_rounds if outcome == "complete" else self.skipped_rounds
        if round_number not in target:
            target.append(round_number)
            target.sort()

    def mark_day(self, day: int, **fields: Any) -> dict[str, Any]:
        entry = self.icebreaker_days.setdefault(str(day), {})
        entry.update(fields)
        return entry

    def day_completed(self, day: int) -> bool:
        return bool(self.icebreaker_days.get(str(day), {}).get("completed"))

    def icebreaker_blocks(self, now: float) -> bool:
        """An unfinished icebreaker day touched in the last two hours (the page's ``isNewUserIcebreakerPeriodActive``)."""
        return self.icebreaker_block_ends(now) is not None

    def icebreaker_block_ends(self, now: float) -> float | None:
        """When the hold of unfinished icebreaker days touched in the last two hours lapses; None when none holds now."""
        if self.day_completed(TOUR_ROUNDS):
            return None
        ends = None
        for entry in self.icebreaker_days.values():
            if entry.get("completed") is True:
                continue
            latest = max(float(entry.get(key) or 0) for key in ("updated_at", "completed_at", "ended_at"))
            if latest > 0 and now - latest <= ICEBREAKER_BLOCKING_SECONDS:
                ends = max(ends or 0.0, latest + ICEBREAKER_BLOCKING_SECONDS)
        return ends

    def to_dict(self) -> dict[str, Any]:
        return {
            "first_seen_date": self.first_seen_date,
            "completed_rounds": list(self.completed_rounds),
            "skipped_rounds": list(self.skipped_rounds),
            "last_auto_shown_date": self.last_auto_shown_date,
            "icebreaker_days": json.loads(json.dumps(self.icebreaker_days)),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PageStorage":
        return cls(
            first_seen_date=str(data.get("first_seen_date") or ""),
            completed_rounds=[int(item) for item in data.get("completed_rounds") or []],
            skipped_rounds=[int(item) for item in data.get("skipped_rounds") or []],
            last_auto_shown_date=str(data.get("last_auto_shown_date") or ""),
            icebreaker_days={str(key): dict(value) for key, value in (data.get("icebreaker_days") or {}).items()},
        )


@dataclass
class _Icebreaker:
    """The icebreaker running in the open window."""

    day: int
    session_id: str
    script: dict[str, Any]
    node_id: str
    choice_seq: int = 0
    #: Per node: whether the last free text there went off the topic, and the recent free-text turns.
    derail: dict[str, int] = field(default_factory=dict)
    free_turns: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def node(self, node_id: str | None = None) -> dict[str, Any]:
        return (self.script.get("nodes") or {}).get(node_id or self.node_id) or {}


def _choice_of(node: dict[str, Any], choice: str) -> dict[str, Any] | None:
    target = str(choice or "").strip().upper()
    for option in node.get("options") or []:
        if str(option.get("id") or "").strip().upper() == target:
            return option
    return None


def normalize_interpretation(data: Any) -> dict[str, str]:
    """The page's reading of the interpreter's answer (``free-text-runtime.js``)."""
    data = data if isinstance(data, dict) else {}
    action = str(data.get("action") or "").strip()
    choice = str(data.get("choice") or "").strip().upper()
    reply = str(data.get("reply") or "").strip()
    topic = str(data.get("topic_state") or data.get("topicState") or "").strip()
    if action not in ("choose", "respond_and_keep_options", "release"):
        action = "respond_and_keep_options"
    if action == "choose" and choice not in ("A", "B"):
        action, choice = "respond_and_keep_options", ""
    if action != "choose":
        choice = ""
    if topic not in ("on_topic", "soft_derail", "hard_exit"):
        topic = "hard_exit" if action == "release" else "on_topic"
    return {"action": action, "choice": choice, "reply": reply, "topic_state": topic}


def strip_music_commands(text: str) -> str:
    """A reply as the page shows it: ``[play_music: ...]`` taken out."""
    return _MUSIC_COMMAND_ANY.sub("", text or "").strip()


def music_commands(text: str) -> list[dict[str, str]]:
    """The songs a reply asks the page to play: ``{"name", "artist"}``, in order; broken ones are skipped."""
    found = []
    for match in _MUSIC_COMMAND.finditer(text or ""):
        try:
            data = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(data, dict) and str(data.get("name") or "").strip():
            found.append({"name": str(data["name"]).strip(), "artist": str(data.get("artist") or "").strip()})
    return found


def _similarity(a: str, b: str) -> int:
    a, b = (a or "").lower().strip(), (b or "").lower().strip()
    if not a or not b:
        return 0
    if a == b:
        return 100
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, 1):
        current = [i]
        for j, char_b in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char_a != char_b)))
        previous = current
    return max(0, round((1 - previous[-1] / max(len(a), len(b))) * 100))


def best_track(tracks: list[dict[str, Any]], name: str, artist: str) -> dict[str, Any] | None:
    """The page's pick among search results (``findBestMatch`` in ``static/app/app-chat.js``)."""
    best, best_score = None, -1.0
    for track in tracks:
        if not isinstance(track, dict):
            continue
        track_name, track_artist = str(track.get("name") or ""), str(track.get("artist") or "")
        score = _similarity(track_name, name) * 0.6 + (_similarity(track_artist, artist) if artist else 50) * 0.4
        if artist and track_artist and (artist.lower() in track_artist.lower() or track_artist.lower() in artist.lower()):
            score += 20
        if name and track_name and (name.lower() in track_name.lower() or track_name.lower() in name.lower()):
            score += 15
        score = min(score, 100)
        if score > best_score:
            best, best_score = track, score
    return best


def icebreaker_locale(language: str) -> str:
    """The icebreaker's file name for a language, as the page reads it (``normalizeLocale``)."""
    value = str(language or "").strip()
    lower = value.lower()
    if not value or lower in ("zh", "zh-cn", "zh-hans"):
        return "zh-CN"
    if lower in ("zh-tw", "zh-hk", "zh-hant"):
        return "zh-TW"
    for prefix in ("ja", "ko", "ru", "es", "pt", "en"):
        if lower.startswith(prefix):
            return prefix
    return value


def _clock(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%H:%M")


def _value_text(value: Any) -> str:
    if value is True:
        return "开启"
    if value is False:
        return "关闭"
    if value is None or value == "":
        return "（空）"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 80 else text[:79] + "…"


class Features:
    """The page's features for one run: one instance, used by every window the run opens."""

    def __init__(
        self, page: HeadlessFrontend, *, enabled_modes: tuple[str, ...] | list[str] = ("video", "music", "meme"),
        base_interval_seconds: float = 15.0, language: str = "zh-CN", rng: random.Random | None = None,
    ) -> None:
        self.page = page
        self.language = language
        self._rng = rng or random.Random()
        self.storage = PageStorage()
        self.pressables = Pressables()
        self.log: list[dict[str, Any]] = []
        # The run's configuration stands in for the page's defaults: a mode it leaves out is a switch that is off.
        defaults = dict(PAGE_DEFAULT_SETTINGS)
        for mode, switch in MODE_SWITCHES:
            defaults[switch] = mode in enabled_modes
        defaults["proactiveChatInterval"] = float(base_interval_seconds)
        self._defaults = defaults
        #: What ``/api/config/conversation-settings`` held at the last read.
        self.server_settings: dict[str, Any] = {}
        self._icebreaker: _Icebreaker | None = None
        #: Routes of icebreakers given up that the server may still hold open (see ``_abandon``).
        self._routes_to_end: list[str] = []
        self._scripts: dict[str, Any] | None = None
        self._locale: dict[str, Any] | None = None
        self._setting_names: dict[str, Any] | None = None
        #: Pending cards: settings by task id, recommendations and songs by id.
        self._settings_cards: dict[str, dict[str, Any]] = {}
        self._recommendations: dict[str, dict[str, Any]] = {}
        self._songs: dict[str, dict[str, Any]] = {}
        #: Until when an accepted song would still be playing (simulated epoch); see ``MUSIC_ASSUMED_PLAY_SECONDS``.
        self._song_taken_until = 0.0
        #: The page was told to reload (a persona change while a session was open).
        self.reload_requested = False
        #: The icebreaker just ended: the greeting the page held back is due now (or once its hold is over).
        self.greeting_due = False
        #: Whether what she typed last into the icebreaker was written into the conversation.
        self.last_text_written = False

    # ----------------------------------------------------------------- record

    def _note(self, what: str, at: float, **fields: Any) -> None:
        self.log.append({"what": what, "at": round(at, 3), **fields})

    def take_log(self) -> list[dict[str, Any]]:
        log, self.log = self.log, []
        return log

    # --------------------------------------------------------------- settings

    @property
    def settings(self) -> dict[str, Any]:
        """The conversation settings the page works with: its defaults, overridden by what the server holds."""
        merged = dict(self._defaults)
        merged.update({key: value for key, value in self.server_settings.items() if key in merged})
        return merged

    async def read_settings(self, now: float) -> None:
        status, body = await self.page.call("GET", "/api/config/conversation-settings")
        # A failed read answers 200 with success false and empty settings: the page keeps what it had.
        if (
            status == 200 and isinstance(body, dict) and body.get("success") is True
            and isinstance(body.get("settings"), dict)
        ):
            self.server_settings = dict(body["settings"])
        else:
            self._note("settings_read_failed", now, status=status)

    @property
    def proactive_on(self) -> bool:
        return self.settings.get("proactiveChatEnabled") is not False

    def _seconds(self, key: str) -> float:
        """An interval of the settings in seconds; the default when it is not one the settings allow (1 to 3600)."""
        try:
            value = float(self.settings.get(key))
        except (TypeError, ValueError):
            return float(self._defaults[key])
        return value if 1.0 <= value <= 3600.0 else float(self._defaults[key])

    @property
    def base_interval_seconds(self) -> float:
        return self._seconds("proactiveChatInterval")

    @property
    def vision_interval_seconds(self) -> float:
        """How long the page lets pass at least between two looks at the screen for proactive chat."""
        return self._seconds("proactiveVisionInterval")

    @property
    def music_occupied(self) -> bool:
        """A song card is up and nobody decided on it: the page counts the music as taken."""
        return bool(self._songs)

    def _songs_waiting(self, now: float) -> list[dict[str, Any]]:
        """Song cards still waiting at ``now``: the page stops counting one once it expired (``hasPending``)."""
        return [song for song in self._songs.values() if song.get("expires_at") is None or now < song["expires_at"]]

    def music_taken(self, now: float | None = None) -> bool:
        """The music counts as taken: a song card waits, or (given the time) an accepted song would still be playing."""
        if now is None:
            return self.music_occupied
        return bool(self._songs_waiting(now)) or now < self._song_taken_until

    def countdown_due(self) -> float | None:
        """When the next song card's ten seconds are up (simulated epoch); None when no card counts down."""
        dues = [
            float(song["shown_at"]) + MUSIC_COUNTDOWN_SECONDS for song in self._songs.values() if not song.get("countdown_done")
        ]
        return min(dues) if dues else None

    def proactive_request(self, now: float | None = None) -> dict[str, Any] | None:
        """The fields of the next proactive request as the page builds them; None when the page sends none."""
        return self._request(taken=self.music_taken(now))

    def _request(self, *, taken: bool) -> dict[str, Any] | None:
        settings = self.settings
        if not self.proactive_on:
            return None
        modes = []
        for mode, switch in MODE_SWITCHES:
            if not settings.get(switch):
                continue
            if mode == "personal":
                continue  # needs a signed-in social account
            if mode == "music" and taken:
                continue
            modes.append(mode)
        mini_game = bool(settings.get("proactiveMiniGameInviteEnabled"))
        theater = bool(settings.get("proactiveTheaterInviteEnabled"))
        # Chat about the screen: the page looks only with this switch on and screen access granted
        # (``holdsProactiveVisionStream``); with nothing else on, it sends a request only for that.
        vision_chat = bool(settings.get("proactiveVisionChatEnabled"))
        if not modes and not mini_game and not theater and not (vision_chat and self.page.vision_enabled):
            return None
        return {
            "enabled_modes": modes, "base_interval_seconds": self.base_interval_seconds,
            "is_music_occupied": taken, "mini_game_invite_enabled": mini_game,
            "theater_invite_enabled": theater, "vision_chat_enabled": vision_chat,
            "vision_interval_seconds": self.vision_interval_seconds,
        }

    # ------------------------------------------------------------ gates, state

    @property
    def icebreaker_active(self) -> bool:
        return self._icebreaker is not None

    @property
    def takes_text(self) -> bool:
        """What she types goes to the icebreaker, not to the conversation: its answers are up."""
        return self._icebreaker is not None

    def greeting_allowed(self, now: float) -> bool:
        return self._icebreaker is None and not self.storage.icebreaker_blocks(now)

    def proactive_allowed(self, now: float) -> bool:
        return self._icebreaker is None and not self.storage.icebreaker_blocks(now)

    def proactive_held_until(self, now: float) -> float | None:
        """Until when the page sends no proactive request: None for not held now, ``inf`` for until something changes.

        Held while an icebreaker runs (until she finishes or leaves it) and
        while proactive chat is off; for two hours after an icebreaker left
        unfinished, from its last step.
        """
        if self._icebreaker is not None:
            return float("inf")
        if self.proactive_request(now) is None:
            if self._request(taken=False) is None:
                # The settings turn it all off: until they change.
                return float("inf")
            # Only the music is taken (the only mode left): until the song would end, or a card's countdown decides.
            expiries = [song["expires_at"] for song in self._songs_waiting(now) if song.get("expires_at") is not None]
            bounds = [bound for bound in (self._song_taken_until if self._song_taken_until > now else None,
                                          self.countdown_due(), min(expiries, default=None)) if bound is not None]
            return min(bounds) if bounds else float("inf")
        return self.storage.icebreaker_block_ends(now)

    def greeting_goes_at(self, now: float) -> float | None:
        """When the greeting the page held back can go (simulated epoch); None when none waits or an icebreaker runs."""
        if not self.greeting_due or self._icebreaker is not None:
            return None
        ends = self.storage.icebreaker_block_ends(now)
        # The hold's last instant still holds (``<=`` on the page): a second past it.
        return now if ends is None else ends + 1.0

    def to_dict(self) -> dict[str, Any]:
        """What outlives the run's windows: kept by the engine's checkpoint."""
        return {"storage": self.storage.to_dict(), "pressables": self.pressables.to_dict()}

    def restore(self, data: dict[str, Any]) -> None:
        self.storage = PageStorage.from_dict(data.get("storage") or {})
        self.pressables.restore(data.get("pressables") or {})

    # ------------------------------------------------------------- page load

    async def on_page_load(self, now: float) -> list[Shown]:
        """Right after the window opened, before any greeting: what the page does as it loads."""
        shown: list[Shown] = []
        self.greeting_due = False
        self.reload_requested = False
        await self.read_settings(now)
        today = dt.date.fromtimestamp(now)
        round_number = self.storage.next_auto_round(today)
        if round_number is not None:
            self.storage.settle_round(round_number, today)
            self._note("tour_round", now, round=round_number)
            shown.append(Shown(UI, f"[{_clock(now)}] 软件先放了一段新手引导（第 {round_number} 天的），你看完了。", now, "tour"))
        if self.storage.round_settled(1):
            shown.extend(await self._offer_personas(now))
        if round_number is not None and not self.storage.day_completed(round_number):
            shown.extend(await self._start_icebreaker(round_number, now))
        shown.extend(await self._read_waiting_cards(now))
        return shown

    async def on_page_closed(self, now: float, *, server_gone: bool = False) -> None:
        """The window is closing: an icebreaker still running ends with the page, unfinished.

        ``server_gone``: the application went first (killed, crashed); there is
        nobody to tell, and the routes it held went with it. The day stays
        unfinished all the same.
        """
        if server_gone:
            if self._icebreaker is not None:
                self._note("icebreaker_left", now, day=self._icebreaker.day, node=self._icebreaker.node_id,
                           status=None, ok=False, server_gone=True)
            self._icebreaker = None
            self._routes_to_end = []
        if self._icebreaker is not None:
            session = self._icebreaker
            self._icebreaker = None
            body = {
                "lanlan_name": self.page.character_name, "session_id": session.session_id,
                "reason": "icebreaker_page_exit", "postgameProactive": {"enabled": False},
                "_csrf_token": self.page._csrf_token, "render_language": self.language,
            }
            status, answer = await self.page.call("POST", f"{ICEBREAKER_API}/route/end", json_body=body)
            self._note("icebreaker_left", now, day=session.day, node=session.node_id, status=status,
                       ok=isinstance(answer, dict) and answer.get("ok") is True)
        if self._routes_to_end:
            await self._end_routes(now, reason="icebreaker_page_exit")
        self.pressables.withdraw_all()
        self._settings_cards.clear()
        self._recommendations.clear()
        self._songs.clear()
        self._song_taken_until = 0.0
        # A greeting the page still held back goes with the window.
        self.greeting_due = False

    # ------------------------------------------------------------ persona

    async def _offer_personas(self, now: float) -> list[Shown]:
        status, body = await self.page.call("GET", "/api/characters/persona-onboarding-state")
        state = body.get("state") if isinstance(body, dict) else None
        if status != 200 or not isinstance(state, dict) or state.get("status") != "pending":
            return []
        status, body = await self.page.call("GET", "/api/characters/persona-presets", params={"language": self.language})
        presets = body.get("presets") if isinstance(body, dict) else None
        if status != 200 or not isinstance(presets, list) or not presets:
            self._note("persona_presets_failed", now, status=status)
            return []
        items = []
        lines = [
            f"[{_clock(now)}] 弹出一个窗口：「你想让我变成哪种陪着你的样子喵？」先挑现在最喜欢的感觉就好，之后也能在设置里再改；"
            "切换人格后会先清空最近这段聊天。"
        ]
        for preset in presets:
            if not isinstance(preset, dict) or not preset.get("preset_id"):
                continue
            name = str(preset.get("display_name") or preset["preset_id"])
            items.append((name, {"kind": "persona", "preset_id": str(preset["preset_id"]), "name": name}))
            summary = str(preset.get("summary_fallback") or "")
            preview = str(preset.get("preview_line") or "")
            lines.append(f"- {name}：{summary}" + (f"，开口像这样：「{preview}」" if preview else ""))
        items.append(("先跳过喵", {"kind": "persona_skip"}))
        buttons = self.pressables.offer("persona", items)
        lines.append(buttons_text(buttons))
        self._note("persona_offered", now, presets=[item[1].get("preset_id") for item in items[:-1]])
        return [Shown(UI, "\n".join(lines), now, "persona")]

    async def _press_persona(self, button: Button, now: float) -> list[Shown]:
        if button.action["kind"] == "persona_skip":
            status, body = await self.page.call(
                "POST", "/api/characters/persona-onboarding-state", json_body={"status": "skipped"}
            )
            saved = status == 200 and isinstance(body, dict) and body.get("success") is True
            self._note("persona_skipped", now, status=status, ok=saved)
            if not saved:
                # The page closes the window only once it is saved: it stays, to skip again or to choose.
                return [Shown(UI, f"[{_clock(now)}] 你点了「先跳过喵」，但没保存上（出错了），窗口还在。", now, "persona")]
            self.pressables.withdraw("persona")
            return [Shown(UI, f"[{_clock(now)}] 你点了「先跳过喵」，窗口关了。", now, "persona")]
        preset_id = button.action["preset_id"]
        status, body = await self.page.call(
            "PUT", f"/api/characters/character/{quote(self.page.character_name, safe='')}/persona-selection",
            json_body={"preset_id": preset_id, "source": "onboarding", "i18n_language": self.language},
        )
        ok = status == 200 and isinstance(body, dict) and body.get("success") is True
        self._note("persona_chosen", now, preset_id=preset_id, status=status, ok=ok)
        if not ok:
            # The window and its buttons stay as they were.
            return [Shown(UI, f"[{_clock(now)}] 你选了「{button.action['name']}」，但没选上（出错了），窗口还在。", now, "persona")]
        self.pressables.withdraw("persona")
        return [Shown(UI, f"[{_clock(now)}] 你选了「{button.action['name']}」，它之后会照这个性格跟你说话。", now, "persona")]

    # ------------------------------------------------------------ icebreaker

    async def _icebreaker_texts(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The icebreaker's script and lines. Only what was read is kept: a failed read is tried again next time."""
        if self._scripts is None:
            status, body = await self.page.call("GET", ICEBREAKER_SCRIPT_URL)
            if status == 200 and isinstance(body, dict):
                self._scripts = body
        if self._locale is None:
            # The page's language rule (``normalizeLocale``), and zh-CN when its own file cannot be read.
            for locale in dict.fromkeys((icebreaker_locale(self.language), "zh-CN")):
                status, body = await self.page.call("GET", ICEBREAKER_LOCALE_URL.format(locale=locale))
                if status == 200 and isinstance(body, dict):
                    self._locale = body
                    break
        return self._scripts or {}, self._locale or {}

    def _text(self, key: str) -> str:
        return str((self._locale or {}).get(key) or "").strip()

    def _options(self, node: dict[str, Any]) -> list[dict[str, str]]:
        options = []
        for option in node.get("options") or []:
            label = self._text(str(option.get("labelKey") or ""))
            if option.get("id") and label:
                options.append({"choice": str(option["id"]), "label": label})
        return options

    def _language_fields(self) -> dict[str, str]:
        return {"render_language": self.language}

    async def _post_icebreaker(self, path: str, body: dict[str, Any], now: float, *, language: bool = True) -> dict[str, Any]:
        sent = {**body, **self._language_fields()} if language else body
        status, answer = await self.page.call("POST", ICEBREAKER_API + path, json_body=sent)
        if status != 200 or not isinstance(answer, dict):
            return {"ok": False, "reason": f"http {status}", "status": status}
        if answer.get("skipped") == "stale_session":
            # Answered "ok" with nothing done: the page takes the session for one that is over.
            return {**answer, "ok": False, "reason": "stale_session"}
        return answer

    def _context_failed(self, answer: dict[str, Any], now: float, *, step: str) -> bool:
        """Whether a context write that did not go through ends the icebreaker: only a ``stale_session`` skip.

        Any other failure, a ``route_not_active`` answer included, the page notes and goes on from
        (``appendLlmContext`` resolves to false).
        """
        if answer.get("ok"):
            return False
        if str(answer.get("reason")) == "stale_session":
            return True
        session = self._icebreaker
        self._note("icebreaker_context_failed", now, step=step, reason=str(answer.get("reason") or ""),
                   day=session.day if session else None)
        return False

    async def _context(self, role: str, text: str, now: float, **event: Any) -> dict[str, Any]:
        session = self._icebreaker
        assert session is not None
        request_id = str(event.pop("request_id", "") or "")
        body = {
            "lanlan_name": self.page.character_name, "role": role, "text": text, "session_id": session.session_id,
            "request_id": request_id,
            "event": {
                "kind": "icebreaker-context", "source": ICEBREAKER_SOURCE, "day": str(session.day),
                "node_id": str(event.get("node_id") or session.node_id), "choice": str(event.get("choice") or ""),
                "voice_key": str(event.get("voice_key") or ""), "handoff": event.get("handoff") is True,
                "fallback": str(event.get("fallback") or ""), "free_text": event.get("free_text") is True,
                "request_id": request_id,
            },
        }
        return await self._post_icebreaker("/context", body, now)

    async def _abandon(self, now: float, *, step: str, answer: dict[str, Any]) -> list[Shown]:
        """Give the icebreaker up after a step failed; its route, still open on the server, is ended with it."""
        session = self._icebreaker
        self._icebreaker = None
        self.pressables.withdraw("icebreaker")
        if session is None:
            return []
        self._note("icebreaker_failed", now, day=session.day, node=session.node_id, step=step,
                   reason=str(answer.get("reason") or ""))
        # A route that is not this session's any more is not ended: the page only drops the session.
        if str(answer.get("reason")) not in ROUTE_INACTIVE_REASONS:
            self._routes_to_end.append(session.session_id)
            await self._end_routes(now, reason="icebreaker_abandoned")
        return []

    async def _end_routes(self, now: float, *, reason: str) -> None:
        """End the routes of icebreakers given up; one that will not end is tried again later (at the latest on close)."""
        left = []
        for session_id in self._routes_to_end:
            answer = await self._post_icebreaker("/route/end", {
                "lanlan_name": self.page.character_name, "session_id": session_id, "reason": reason,
                "postgameProactive": {"enabled": False},
            }, now)
            # Gone already, or now another icebreaker's route: nothing of this one is left to end.
            if not answer.get("ok") and str(answer.get("reason")) not in ("session_id_mismatch",):
                left.append(session_id)
            self._note("icebreaker_route_end", now, route=session_id, reason=reason, ok=answer.get("ok") is True)
        self._routes_to_end = left

    async def _start_icebreaker(self, day: int, now: float) -> list[Shown]:
        scripts, locale = await self._icebreaker_texts()
        script = (scripts.get("days") or {}).get(str(day))
        if not isinstance(script, dict) or not locale:
            self._note("icebreaker_unavailable", now, day=day)
            return []
        suffix = "".join(self._rng.choice("0123456789abcdefghijklmnopqrstuvwxyz") for _ in range(6))
        session_id = f"icebreaker-day{day}-{int(time.time() * 1000)}-{suffix}"
        answer = await self._post_icebreaker(
            "/route/start",
            {"lanlan_name": self.page.character_name, "session_id": session_id, "source": ICEBREAKER_SOURCE}, now,
        )
        if not answer.get("ok"):
            self._note("icebreaker_refused", now, day=day, reason=str(answer.get("reason") or ""))
            return []
        self._icebreaker = _Icebreaker(day=day, session_id=session_id, script=script, node_id=str(script.get("root") or "1"))
        self._note("icebreaker_started", now, day=day, route=session_id)
        return await self._deliver(self._icebreaker.node_id, now)

    async def _deliver(self, node_id: str, now: float) -> list[Shown]:
        session = self._icebreaker
        assert session is not None
        node = session.node(node_id)
        line = self._text(str(node.get("lineKey") or ""))
        if not line:
            return await self._abandon(now, step="line", answer={"reason": f"no line for node {node_id}"})
        answer = await self._context("assistant", line, now, node_id=node_id, voice_key=str(node.get("voiceKey") or ""))
        if self._context_failed(answer, now, step="line"):
            return await self._abandon(now, step="context", answer=answer)
        session.node_id = node_id
        self.storage.mark_day(
            session.day, started=True, completed=False, session_id=session.session_id, node_id=node_id, updated_at=now,
        )
        # Not spoken: the page has every line read aloud (``/api/icebreaker/speak``), but the owner turned speech
        # off for the sandbox, so no line is sent to be read (unlike the page, by the owner's decision of 12-06).
        self._note("icebreaker_line", now, day=session.day, node=node_id)
        return [Shown(NEKO_LINE, line, now, "icebreaker"), self._options_shown(now)]

    def _options_shown(self, now: float) -> Shown:
        session = self._icebreaker
        assert session is not None
        options = self._options(session.node())
        buttons = self.pressables.offer(
            "icebreaker", [(option["label"], {"kind": "icebreaker", "choice": option["choice"]}) for option in options]
        )
        return Shown(UI, f"可以点：{buttons_text(buttons)}（也可以不点，直接打字回它）", now, "icebreaker")

    async def _choose(self, option: dict[str, Any], choice: str, label: str, now: float, *, by: str) -> list[Shown]:
        session = self._icebreaker
        assert session is not None
        choice_node = session.node_id
        session.derail[choice_node] = 0
        handoff = bool(option.get("handoffKey"))
        session.choice_seq += 1
        body = {
            "lanlan_name": self.page.character_name, "session_id": session.session_id, "day": str(session.day),
            "node_id": choice_node, "choice": choice, "label": label, "handoff": handoff, "completed": handoff,
            "seq": session.choice_seq,
        }
        # The page's choice body carries no language fields; a failed write is tried once more, a session the
        # server says is over is not.
        answer = await self._post_icebreaker("/choice", body, now, language=False)
        if not answer.get("ok") and str(answer.get("reason")) != "stale_session":
            answer = await self._post_icebreaker("/choice", body, now, language=False)
        self._note("icebreaker_choice", now, day=session.day, node=choice_node, choice=choice, by=by,
                   recorded=answer.get("ok") is True)
        if not answer.get("ok"):
            if str(answer.get("reason")) == "stale_session":
                return await self._abandon(now, step="choice", answer=answer)
            # The page puts the same answers up again.
            return [self._options_shown(now)]
        if option.get("next"):
            return await self._deliver(str(option["next"]), now)
        return await self._finish(self._text(str(option.get("handoffKey") or "")), str(option.get("handoffVoiceKey") or ""),
                                  now, how="handoff")

    async def _finish(self, line: str, voice_key: str, now: float, *, how: str, **event: Any) -> list[Shown]:
        session = self._icebreaker
        assert session is not None
        shown: list[Shown] = []
        if line:
            answer = await self._context("assistant", line, now, voice_key=voice_key, handoff=how == "handoff", **event)
            if self._context_failed(answer, now, step="finish"):
                return await self._abandon(now, step="context", answer=answer)
            shown.append(Shown(NEKO_LINE, line, now, "icebreaker"))
        self.pressables.withdraw("icebreaker")
        reason = "icebreaker_handoff" if how == "handoff" else "icebreaker_free_text_release"
        end_body = {
            "lanlan_name": self.page.character_name, "session_id": session.session_id, "reason": reason,
            "postgameProactive": {"enabled": False},
        }
        ended = await self._post_icebreaker("/route/end", end_body, now)
        if not ended.get("ok"):
            status, state = await self.page.call(
                "GET", f"{ICEBREAKER_API}/route/state", params={"lanlan_name": self.page.character_name}
            )
            route = state.get("state") if isinstance(state, dict) else None
            still = isinstance(route, dict) and route.get("icebreaker_active") is True
            ended = await self._post_icebreaker("/route/end", end_body, now) if still else {"ok": status == 200}
        if not ended.get("ok"):
            return shown + await self._abandon(now, step="route_end", answer=ended)
        self.storage.mark_day(
            session.day, started=True, completed=True, completed_at=now, session_id=session.session_id,
            node_id=session.node_id, released=how == "release",
        )
        self._icebreaker = None
        self.greeting_due = True
        self._note("icebreaker_completed", now, day=session.day, how=how)
        return shown

    async def _press_icebreaker(self, button: Button, now: float) -> list[Shown]:
        session = self._icebreaker
        assert session is not None
        choice = button.action["choice"]
        option = _choice_of(session.node(), choice)
        if option is None:
            return [Shown(UI, f"（[{button.label}] 已经不能点了。）", now, "icebreaker")]
        self.pressables.withdraw("icebreaker")
        answer = await self._context("user", button.text, now, choice=choice)
        if self._context_failed(answer, now, step="press"):
            return await self._abandon(now, step="context", answer=answer)
        shown = [Shown(HER_LINE, button.text, now, "icebreaker")]
        return shown + await self._choose(option, choice, button.text, now, by="press")

    async def icebreaker_text(self, text: str, now: float, *, request_id: str = "") -> list[Shown]:
        """She typed while the icebreaker's answers were up: the page asks what she meant (``handleFreeText``).

        The request id is the chat box's id for what she typed; without one,
        one is made the way the chat box makes it. As on the page, her line
        and the line written in answer to it both carry it, so the server's
        context writes may keep only the first of the two (its duplicate
        check does not look at the role). That is the product's behaviour,
        kept here so a run shows it.
        """
        session = self._icebreaker
        if session is None:
            raise RuntimeError("no icebreaker is running")
        request_id = request_id or self.page._next_request_id()
        node_id = session.node_id
        node = session.node()
        answer = await self._context("user", text, now, free_text=True, request_id=request_id)
        if self._context_failed(answer, now, step="free_text"):
            self.last_text_written = False
            return await self._abandon(now, step="context", answer=answer)
        # Shown in the window either way, and asked about; in the conversation only when the write went through.
        self.last_text_written = answer.get("ok") is True
        body = {
            "lanlan_name": self.page.character_name, "session_id": session.session_id, "day": str(session.day),
            "node_id": node_id, "assistant_line": self._text(str(node.get("lineKey") or "")),
            "options": self._options(node), "user_text": text,
            "free_text_derail_streak": 1 if session.derail.get(node_id) else 0,
            "recent_free_text_turns": list(session.free_turns.get(node_id, []))[-4:], "request_id": request_id,
        }
        interpreted = await self._post_icebreaker("/free-text/interpret", body, now)
        fallback = (session.script.get("fallback") or {})
        if interpreted.get("ok") is True:
            decision = normalize_interpretation(interpreted)
        else:
            if str(interpreted.get("reason")) in ROUTE_INACTIVE_REASONS:
                return await self._abandon(now, step="interpret", answer=interpreted)
            decision = {"action": "respond_and_keep_options", "choice": "", "reply": "", "topic_state": "soft_derail"}
            decision["reply"] = self._text(str(fallback.get("redirectKey") or ""))
        self._note("icebreaker_free_text", now, day=session.day, node=node_id, action=decision["action"],
                   topic_state=decision["topic_state"], interpreted=interpreted.get("ok") is True)
        turns = session.free_turns.setdefault(node_id, [])

        def remember(entry: dict[str, Any]) -> None:
            turns.append({"user_text": " ".join(text.split())[:240], **entry})
            del turns[:-4]

        if decision["action"] == "choose":
            option = _choice_of(node, decision["choice"])
            if option is not None:
                remember({"action": "choose", "choice": decision["choice"], "topic_state": "on_topic"})
                self.pressables.withdraw("icebreaker")
                return await self._choose(option, decision["choice"], self._text(str(option.get("labelKey") or "")), now,
                                          by="free_text")
            decision["action"] = "respond_and_keep_options"
        if decision["action"] == "respond_and_keep_options" and decision["topic_state"] == "soft_derail" and session.derail.get(node_id):
            decision = {"action": "release", "choice": "", "reply": "", "topic_state": "soft_derail"}
        if decision["action"] == "release":
            line = decision["reply"] or self._text(str(fallback.get("releaseKey") or ""))
            remember({"action": "release", "topic_state": decision["topic_state"], "reply": line[:240]})
            return await self._finish(line, str(fallback.get("releaseVoiceKey") or ""), now, how="release",
                                      fallback="release", free_text=True, request_id=request_id)
        line = decision["reply"] or self._text(str(fallback.get("redirectKey") or ""))
        remember({"action": "respond_and_keep_options", "topic_state": decision["topic_state"], "reply": line[:240]})
        if not line:
            return [self._options_shown(now)]
        answer = await self._context("assistant", line, now, fallback="respond_and_keep_options", free_text=True,
                                     request_id=request_id)
        if self._context_failed(answer, now, step="reply"):
            return await self._abandon(now, step="context", answer=answer)
        session.derail[node_id] = 1 if decision["topic_state"] == "soft_derail" else 0
        return [Shown(NEKO_LINE, line, now, "icebreaker"), self._options_shown(now)]

    # ------------------------------------------------------------- settings cards

    async def _setting_name(self, key: str) -> str:
        if self._setting_names is None:
            status, body = await self.page.call("GET", f"/static/locales/{self.language}.json")
            # Kept only once read: a failed read leaves the key as it is this time and is tried again next time.
            if status == 200 and isinstance(body, dict):
                names = ((body.get("agent") or {}).get("ask") or {}).get("settings", {}).get("settingKeys") or {}
                self._setting_names = names if isinstance(names, dict) else {}
        node: Any = self._setting_names or {}
        for part in key.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        return node if isinstance(node, str) and node else key

    async def _settings_card(self, row: dict[str, Any], now: float) -> list[Shown]:
        task_id = str(row.get("task_id") or "")
        question = row.get("question")
        if not isinstance(question, dict):
            return []
        change = ((question.get("detail") or {}).get("setting_change")) or {}
        key = str(change.get("setting_key") or "")
        name = await self._setting_name(key) if key else "设置"
        diffs = []
        for item in change.get("diffs") or []:
            if isinstance(item, dict):
                before = "默认" if item.get("before_inherited") else _value_text(item.get("before"))
                diffs.append(f"{before} → {_value_text(item.get('after'))}")
        notes = []
        if change.get("restarts_session"):
            notes.append("此更改会结束当前的对话会话")
        if change.get("clears_recent_history"):
            notes.append("此更改会清空近期对话记录")
        if change.get("conflict_warnings"):
            notes.append("卡片上还有一条冲突提示")
        choices = [str(choice) for choice in question.get("options") or question.get("choices") or ["once", "deny"]]
        names = {"once": "只这一次", "deny": "拒绝"}
        items = [
            (names.get(choice, choice), {"kind": "settings", "task_id": task_id, "question_id": str(question.get("id") or ""),
                                         "choice": choice})
            for choice in choices
        ]
        buttons = self.pressables.offer(f"settings:{task_id}", items)
        self._settings_cards[task_id] = {"key": key, "name": name, "diffs": diffs, "items": items,
                                         "question_id": str(question.get("id") or "")}
        self._note("settings_card", now, task_id=task_id, setting_key=key, diffs=diffs)
        text = f"[{_clock(now)}] 弹出一张确认卡片「调整设置」：{name}" + (f" {'；'.join(diffs)}" if diffs else "")
        if notes:
            text += f"（{'；'.join(notes)}）"
        return [Shown(UI, f"{text}。{buttons_text(buttons)}", now, "settings")]

    async def _waiting_rows(self) -> list[dict[str, Any]] | None:
        """What waits for an answer now, read as the page reads it; None when it cannot be read."""
        status, body = await self.page.call("GET", "/api/agent/questions")
        if status != 200:
            status, body = await self.page.call("GET", "/api/agent/questions", params={"local_only": 1})
        rows = body.get("questions") if status == 200 and isinstance(body, dict) else None
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else None

    async def _read_waiting_cards(self, now: float) -> list[Shown]:
        shown: list[Shown] = []
        for row in await self._waiting_rows() or []:
            if str(row.get("task_id") or "").startswith(SETTINGS_TASK_PREFIX):
                if str(row["task_id"]) not in self._settings_cards:
                    shown.extend(await self._settings_card(row, now))
        return shown

    async def on_reconnect(self, now: float) -> list[Shown]:
        """The socket came back (``NekoPowerAsk.sync`` on the page): what waits for an answer is read once more.

        A settings card whose question waits no more, or waits as another
        question, is taken down; one that came while the socket was gone is
        put up; the rest stay as they are. A card whose answer's fate is not
        known is left to the look that settles it.
        """
        rows = await self._waiting_rows()
        if rows is None:
            return []
        waiting = {
            str(row.get("task_id")): row for row in rows
            if str(row.get("task_id") or "").startswith(SETTINGS_TASK_PREFIX) and isinstance(row.get("question"), dict)
        }
        shown: list[Shown] = []
        for task_id, card in list(self._settings_cards.items()):
            if card.get("unsure"):
                continue
            row = waiting.get(task_id)
            if row is None or str(row["question"].get("id") or "") != str(card.get("question_id") or ""):
                had = self.pressables.withdraw(f"settings:{task_id}")
                self._settings_cards.pop(task_id, None)
                self._note("settings_withdrawn", now, task_id=task_id, was_up=had, on="reconnect")
                if had:
                    shown.append(Shown(UI, f"[{_clock(now)}] 「调整设置」卡片（{card['name']}）收起了。", now, "settings"))
        for task_id, row in waiting.items():
            if task_id not in self._settings_cards:
                shown.extend(await self._settings_card(row, now))
        return shown

    async def _still_waits(self, task_id: str, question_id: str) -> bool | None:
        """Whether this very question still waits (the page's ``whetherWaits``); None when that cannot be read."""
        rows = await self._waiting_rows()
        if rows is None:
            return None
        return any(
            str(row.get("task_id")) == task_id and isinstance(row.get("question"), dict)
            and str(row["question"].get("id") or "") == question_id
            for row in rows
        )

    async def _press_settings(self, button: Button, now: float) -> list[Shown]:
        """Answer a settings card the way the page does (``answer`` in ``static/app/app-nekopower-ask.js``).

        A refusal other than 409 leaves the card up to be answered again; so
        does an answer whose fate is not known (the connection broke, or 504)
        while the same question is seen to wait still. Where it waits no
        more, the card goes, and nobody claims it was answered.
        """
        task_id = button.action["task_id"]
        question_id = button.action["question_id"]
        status, body = await self.page.call(
            "POST", f"/api/agent/commissions/{quote(task_id, safe='')}/answer",
            json_body={"question_id": question_id, "choice": button.action["choice"]},
        )
        outcome = str(body.get("outcome") or "") if isinstance(body, dict) else ""
        card = self._settings_cards.get(task_id, {"name": "设置", "diffs": [], "key": ""})
        stamp = f"[{_clock(now)}] 你点了「{button.text}」"
        fate = "answered" if status == 200 else "stale" if status == 409 else "refused"
        if status is None or status == 504:
            waits = await self._still_waits(task_id, question_id)
            fate = "unsure" if waits is None else "waits" if waits else "gone"
        self._note("settings_answer", now, task_id=task_id, setting_key=card.get("key", ""), choice=button.action["choice"],
                   status=status, outcome=outcome, fate=fate)
        if fate == "refused":
            # Turned away: nothing was taken. The card stays and can be pressed again.
            return [Shown(UI, f"{stamp}，但没送出去（出错了），卡片还在，可以再点。", now, "settings")]
        if fate == "waits":
            # Not known whether it got there; the question still waited when looked at, so it can be answered again.
            return [Shown(UI, f"{stamp}，不知道送到没有；刚才看它还在等答复，卡片还在，可以再点。", now, "settings")]
        if fate == "unsure":
            # Not to be answered again until it is known whether this one was taken: the card stays, greyed,
            # and is looked into at every look of the page (``lookFor`` on the page) until that is known.
            self.pressables.withdraw(f"settings:{task_id}")
            if task_id in self._settings_cards:
                self._settings_cards[task_id]["unsure"] = True
            return [Shown(UI, f"{stamp}，不知道送到没有，卡片先灰着，等有了结果再说。", now, "settings")]
        self._settings_cards.pop(task_id, None)
        self.pressables.withdraw(f"settings:{task_id}")
        if fate == "gone":
            return [Shown(UI, f"{stamp}，不知道改没改成，卡片已经不在了。", now, "settings")]
        change = f"{card['name']} {'；'.join(card['diffs'])}".strip()
        if outcome == "accepted":
            return [Shown(UI, f"{stamp}：改好了（{change}）。", now, "settings")]
        if outcome == "declined":
            return [Shown(UI, f"{stamp}，没有改。", now, "settings")]
        if outcome in ("stale", "drifted") or fate == "stale":
            # 409: answered, withdrawn or replaced meanwhile, or the setting changed elsewhere.
            return [Shown(UI, f"{stamp}，但这张卡片已经失效了，没有改。", now, "settings")]
        return [Shown(UI, f"{stamp}，但没改成（出错了）。", now, "settings")]

    # -------------------------------------------------------- recommendations

    async def _event(
        self, recommendation_id: str, kind: str, now: float, *, body: dict[str, Any] | None = None, **extra: Any,
    ) -> tuple[int | None, dict[str, Any]]:
        """Send one event of a card; ``body`` is a decision's own event, sent again exactly as it first went."""
        if body is None:
            body = {"event_id": uuid.uuid4().hex, "kind": kind, "occurred_at": float(now), **extra}
        status, answer = await self.page.call(
            "POST", f"/api/proactive/recommendations/{quote(recommendation_id, safe='')}/events", json_body=body,
        )
        return status, answer if isinstance(answer, dict) else {}

    @staticmethod
    def _decision_event(card: dict[str, Any], kind: str, now: float, **extra: Any) -> dict[str, Any]:
        """The event of one decision on a card, made the first time and sent again as it is (``decisionIds`` on the page).

        Keyed by the decision alone, as on the page: a song accepted by the
        countdown and, after that failed, accepted by hand sends the
        countdown's event again.
        """
        events = card.setdefault("events", {})
        if kind not in events:
            events[kind] = {"event_id": uuid.uuid4().hex, "kind": kind, "occurred_at": float(now), **extra}
        return events[kind]

    @staticmethod
    def _gone_text(answer: dict[str, Any]) -> str:
        """What a 409 on a card's event means to her."""
        # The endpoint answers ``{"success": false, "error_code": ...}`` (``recommendation_router.py``).
        error = str(answer.get("error_code") or answer.get("error") or answer.get("detail") or "")
        if "disabled" in error:
            return "这类推荐已经在设置里关掉了"
        if "expired" in error:
            return "这张卡片已经过期了"
        return "这张卡片已经失效了"

    async def on_proactive_answer(self, answer: dict[str, Any], now: float) -> list[Shown]:
        """Cards attached to a proactive answer the page got (only to one NEKO really spoke on)."""
        if not isinstance(answer, dict) or not answer.get("success") or answer.get("action") != "chat":
            return []
        shown: list[Shown] = []
        for item in (answer.get("proactive_recommendations") or [])[:3]:
            if isinstance(item, dict) and item.get("id"):
                shown.extend(await self._offer_recommendation(item, now))
        music = answer.get("music_recommendation")
        # The page offers a song only with a message that came from music.
        if isinstance(music, dict) and music.get("id") and answer.get("source_mode") in MUSIC_SOURCE_MODES:
            shown.extend(await self._offer_song(music, now))
        return shown

    async def _offer_recommendation(self, item: dict[str, Any], now: float) -> list[Shown]:
        recommendation_id = str(item["id"])
        category = str(item.get("category") or "")
        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        raw_title = content.get("title")
        # As ``offerContent`` does: a category it knows, and a link it may open, or what NEKO saw on the screen.
        screen_observation = (
            category == "vision" and not content.get("url") and isinstance(raw_title, str) and bool(raw_title.strip())
        )
        if category not in CONTENT_CATEGORIES or (not content_url(content.get("url")) and not screen_observation):
            self._note("recommendation_not_shown", now, id=recommendation_id, category=category)
            return []
        title = str(raw_title or "").strip() or "（没有标题）"
        source = str(content.get("source") or "")
        status, answer = await self._event(recommendation_id, "shown", now)
        self._note("recommendation_offered", now, id=recommendation_id, category=category, title=title,
                   shown_status=status)
        label = RECOMMENDATION_CATEGORY_TEXT.get(category, "推荐")
        if screen_observation:
            return [Shown(UI, f"[{_clock(now)}] 它附上一张卡片，写着它看到的你屏幕上的东西：「{title}」", now, "recommendation")]
        if category in DIRECT_CATEGORIES:
            return [Shown(UI, f"[{_clock(now)}] 它附上一张{label}：「{title}」（图在这里看不到，你只知道标题）", now, "recommendation")]
        buttons = self.pressables.offer(f"rec:{recommendation_id}", [
            ("查看", {"kind": "recommendation", "id": recommendation_id, "decision": "accepted"}),
            ("跳过", {"kind": "recommendation", "id": recommendation_id, "decision": "skipped"}),
        ])
        self._recommendations[recommendation_id] = {"title": title, "category": category}
        where = f"{label}·{source}" if source else label
        return [Shown(UI, f"[{_clock(now)}] 它附上一张推荐卡片（{where}）：「{title}」 {buttons_text(buttons)}", now, "recommendation")]

    async def _press_recommendation(self, button: Button, now: float) -> list[Shown]:
        recommendation_id = button.action["id"]
        decision = button.action["decision"]
        card = self._recommendations.get(recommendation_id)
        if card is None:
            self.pressables.withdraw(button.group)
            return [Shown(UI, f"（[{button.label}] 已经不能点了。）", now, "recommendation")]
        status, answer = await self._event(
            recommendation_id, decision, now, body=self._decision_event(card, decision, now),
        )
        self._note("recommendation_decision", now, id=recommendation_id, decision=decision, status=status,
                   applied=answer.get("applied"), action_grant=answer.get("action_grant"))
        stamp = f"[{_clock(now)}] 你点了「{button.text}」"
        gone = refused_for_good(status, answer)
        if status != 200 and not gone:
            # The page keeps the card and says so; the same decision goes out with the same event id next time.
            return [Shown(UI, f"{stamp}，但选择保存失败，请重试（卡片还在）。", now, "recommendation")]
        self._recommendations.pop(recommendation_id, None)
        self.pressables.withdraw(f"rec:{recommendation_id}")
        if gone:
            return [Shown(UI, f"{stamp}，但{self._gone_text(answer)}。", now, "recommendation")]
        if decision == "accepted" and answer.get("action_grant") is True:
            # The page opens the link only when the server grants it; here nothing is opened at all.
            return [Shown(UI, f"{stamp}，浏览器打开了「{card['title']}」（内容在这里看不到，你只知道标题）。", now, "recommendation")]
        return [Shown(UI, f"{stamp}，卡片收起了。", now, "recommendation")]

    async def _offer_song(self, music: dict[str, Any], now: float) -> list[Shown]:
        recommendation_id = str(music["id"])
        track = music.get("track") if isinstance(music.get("track"), dict) else {}
        name, artist = str(track.get("name") or "未知曲目"), str(track.get("artist") or "")
        status, _answer = await self._event(recommendation_id, "shown", now)
        buttons = self.pressables.offer(f"music:{recommendation_id}", [
            ("听听看", {"kind": "music", "id": recommendation_id, "decision": "accepted"}),
            ("这次不听", {"kind": "music", "id": recommendation_id, "decision": "skipped"}),
        ])
        try:
            expires_at: float | None = float(music.get("expires_at")) if music.get("expires_at") else None
        except (TypeError, ValueError):
            expires_at = None
        self._songs[recommendation_id] = {"name": name, "artist": artist, "shown_at": now, "expires_at": expires_at}
        self._note("song_offered", now, id=recommendation_id, name=name, artist=artist, shown_status=status)
        song = f"《{name}》" + (f"— {artist}" if artist else "")
        # The card's own words (``music.recommendation.autoPlayCountdown``); nothing plays here, she knows why.
        return [Shown(UI, f"[{_clock(now)}] 它推荐了一首歌：{song}。想听听这首歌吗？{int(MUSIC_COUNTDOWN_SECONDS)} 秒后自动播放 {buttons_text(buttons)}",
                      now, "music")]

    async def _decide_song(self, recommendation_id: str, decision: str, now: float, *, by: str) -> tuple[str, dict[str, Any]]:
        """Report a decision on a song card: ``("saved" | "saved_other" | "gone" | "failed", the song)``.

        ``saved_other``: the server kept an earlier decision of the other kind (the first one wins); the song's
        ``decided`` says which. A failed one leaves the card up.
        """
        song = self._songs[recommendation_id]
        extra = {"reason": "countdown_elapsed"} if by == "countdown" else {}
        body = self._decision_event(song, decision, now, **extra)
        if by == "press":
            await self.page.call("POST", "/api/proactive/music_card_decision", json_body={
                "lanlan_name": self.page.character_name, "recommendation_id": recommendation_id, "decision": decision,
            })
        status, answer = await self._event(recommendation_id, decision, now, body=body)
        result = "saved" if status == 200 else "gone" if refused_for_good(status, answer) else "failed"
        # What the server keeps: the first decision on the card wins, so a later one may come back as the other.
        stored = str(answer.get("state") or decision) if result == "saved" else ""
        if result == "saved" and stored in ("accepted", "skipped") and stored != decision:
            decision = stored
            result = "saved_other"
        song["decided"] = decision
        # Whatever the answer grants, nothing is played: no audio is fetched and no playback is reported.
        self._note("song_decision", now, id=recommendation_id, name=song["name"], decision=decision, by=by, status=status,
                   result=result, playback_grant=answer.get("playback_grant"), played=False)
        if result == "failed":
            # The card shows the error, which stops its countdown for good (``cancelMusicCountdown`` on the page),
            # whoever decided: a choice by hand that did not save is not turned into an automatic accept.
            song["countdown_done"] = True
            return result, song
        self._songs.pop(recommendation_id, None)
        self.pressables.withdraw(f"music:{recommendation_id}")
        if decision == "accepted" and answer.get("playback_grant") is True:
            # The page plays it only with the server's grant, which comes for this event's own decision; it is not
            # played here, but the player counts as busy for a song's length.
            self._song_taken_until = max(self._song_taken_until, now + MUSIC_ASSUMED_PLAY_SECONDS)
        return result, song

    async def _press_song(self, button: Button, now: float) -> list[Shown]:
        recommendation_id = button.action["id"]
        if recommendation_id not in self._songs:
            return [Shown(UI, f"（[{button.label}] 已经不能点了。）", now, "music")]
        decision = button.action["decision"]
        result, song = await self._decide_song(recommendation_id, decision, now, by="press")
        stamp = f"[{_clock(now)}] 你点了「{button.text}」"
        if result == "failed":
            return [Shown(UI, f"{stamp}，但选择保存失败，请重试（卡片还在）。", now, "music")]
        if result == "gone":
            return [Shown(UI, f"{stamp}，但这首推荐已经失效了。", now, "music")]
        if result == "saved_other":
            kept = "听听看" if song.get("decided") == "accepted" else "这次不听"
            return [Shown(UI, f"{stamp}，但这张卡片之前已经定成「{kept}」了，卡片收起了。", now, "music")]
        if decision == "accepted":
            return [Shown(UI, f"{stamp}：选了《{song['name']}》。（这台电脑一直静音，歌其实没有放出来。）", now, "music")]
        return [Shown(UI, f"{stamp}，卡片收起了。", now, "music")]

    async def _look_into_unsure_cards(self, now: float) -> list[Shown]:
        """Settings cards whose answer's fate is not known: still waiting (to be answered again), or gone."""
        shown: list[Shown] = []
        for task_id, card in list(self._settings_cards.items()):
            if not card.get("unsure"):
                continue
            waits = await self._still_waits(task_id, str(card.get("question_id") or ""))
            if waits is None:
                continue
            card.pop("unsure", None)
            self._note("settings_answer_looked_into", now, task_id=task_id, waits=waits)
            if waits:
                buttons = self.pressables.offer(f"settings:{task_id}", list(card.get("items") or []))
                shown.append(Shown(UI, f"[{_clock(now)}] 「调整设置」卡片（{card['name']}）刚才看还在等答复，又能点了：{buttons_text(buttons)}",
                                   now, "settings"))
            else:
                self._settings_cards.pop(task_id, None)
                shown.append(Shown(UI, f"[{_clock(now)}] 「调整设置」卡片（{card['name']}）收起了，不知道改没改成。", now, "settings"))
        return shown

    async def tick(self, now: float) -> list[Shown]:
        """Time went on with the window open: a song card left alone for ten seconds is accepted by the page,
        and a settings card whose answer's fate was not known is looked into again."""
        shown: list[Shown] = await self._look_into_unsure_cards(now)
        for recommendation_id, song in list(self._songs.items()):
            # A hair of tolerance: the clock moved to the very second it is due may stop a float short of it.
            if song.get("countdown_done") or now + 1e-6 < float(song["shown_at"]) + MUSIC_COUNTDOWN_SECONDS:
                continue
            due = float(song["shown_at"]) + MUSIC_COUNTDOWN_SECONDS
            result, song = await self._decide_song(recommendation_id, "accepted", due, by="countdown")
            stamp = f"[{_clock(due)}] 歌的卡片倒计时到了"
            if result == "saved":
                shown.append(Shown(
                    UI, f"{stamp}，自动选了「听听看」：《{song['name']}》（这台电脑一直静音，歌其实没有放出来）。", due, "music"
                ))
            elif result == "failed":
                shown.append(Shown(UI, f"{stamp}，但自动选择没保存上（出错了），卡片还在。", due, "music"))
            elif result == "saved_other":
                shown.append(Shown(UI, f"{stamp}，但这张卡片之前已经定成「这次不听」了，卡片收起了。", due, "music"))
            elif result == "gone":
                shown.append(Shown(UI, f"{stamp}，但这首推荐已经失效了，卡片收起了。", due, "music"))
        return shown

    # ---------------------------------------------------------- music in replies

    async def on_reply(self, text: str, now: float) -> tuple[str, list[Shown]]:
        """A reply as the page shows it, and what the page does about the songs it names (search, never play)."""
        shown: list[Shown] = []
        for command in music_commands(text):
            query = f"{command['name']} {command['artist']}".strip()
            status, body = await self.page.call("GET", "/api/music/search", params={"query": query})
            if status is None or not isinstance(body, dict):
                # A search that throws (no answer, or none the page can read) is caught for this song alone: nothing
                # is said, and the page goes on to the next one.
                self._note("music_command", now, query=query, status=status, failed=True, played=False)
                continue
            if body.get("success") is not True:
                message = str(body.get("message") or body.get("error") or "音乐搜索失败")
                self._note("music_command", now, query=query, status=status, failed=True, played=False)
                shown.append(Shown(UI, f"[{_clock(now)}] 提示：{message}", now, "music"))
                continue
            tracks = body.get("data") if isinstance(body.get("data"), list) else []
            chosen = best_track(tracks, command["name"], command["artist"]) if tracks else None
            self._note("music_command", now, query=query, status=status, found=len(tracks),
                       chosen=None if chosen is None else {"name": chosen.get("name"), "artist": chosen.get("artist")},
                       played=False)
            if chosen is None:
                shown.append(Shown(UI, f"[{_clock(now)}] 提示：找不到歌曲: {command['name']}", now, "music"))
                continue
            # The page plays it (``dispatchMusicPlay``): nothing plays here, but the player counts as busy.
            self._song_taken_until = max(self._song_taken_until, now + MUSIC_ASSUMED_PLAY_SECONDS)
            song = f"《{chosen.get('name') or command['name']}》" + (f"— {chosen.get('artist')}" if chosen.get("artist") else "")
            shown.append(Shown(UI, f"[{_clock(now)}] 它给你选了一首{song}要放（这台电脑一直静音，歌其实没有放出来）。", now, "music"))
        return strip_music_commands(text), shown

    # ------------------------------------------------------------ frames, press

    async def take_frames(self, now: float) -> list[Shown]:
        """What came over the websocket for the features since the last look."""
        shown: list[Shown] = []
        for frame in self.page.take_ui_frames():
            kind = frame.get("type")
            if kind == "conversation_settings_changed":
                await self.read_settings(now)
                self._note("settings_changed", now, keys=list(frame.get("changed_keys") or []),
                           revision=frame.get("revision"))
            elif kind == "reload_page":
                self.reload_requested = True
                self._note("reload_requested", now)
            elif kind == "nekopower_question":
                task_id = str(frame.get("task_id") or "")
                if not task_id.startswith(SETTINGS_TASK_PREFIX):
                    self._note("other_question", now, task_id=task_id)
                elif frame.get("question") is None:
                    had = self.pressables.withdraw(f"settings:{task_id}")
                    card = self._settings_cards.pop(task_id, None)
                    self._note("settings_withdrawn", now, task_id=task_id, was_up=had)
                    if had and card is not None:
                        shown.append(Shown(UI, f"[{_clock(now)}] 「调整设置」卡片（{card['name']}）收起了。", now, "settings"))
                elif task_id in self._settings_cards:
                    # The same card again (the page reconnected): it is up already, or greyed while the fate of
                    # an answer is not known. Either stays as it is.
                    self._note("settings_card_again", now, task_id=task_id,
                               unsure=bool(self._settings_cards[task_id].get("unsure")))
                else:
                    shown.extend(await self._settings_card(frame, now))
        return shown

    async def press(self, label: str, now: float) -> list[Shown]:
        """She pressed what the window showed under ``label``."""
        button = self.pressables.get(label)
        if button is None:
            self._note("press_unknown", now, label=label)
            return [Shown(UI, f"（窗口里现在没有 [{label}] 可点，可能已经收起了。）", now, "press")]
        kind = button.action.get("kind")
        if kind in ("persona", "persona_skip"):
            return await self._press_persona(button, now)
        if kind == "icebreaker" and self._icebreaker is not None:
            return await self._press_icebreaker(button, now)
        if kind == "settings":
            return await self._press_settings(button, now)
        if kind == "recommendation":
            return await self._press_recommendation(button, now)
        if kind == "music":
            return await self._press_song(button, now)
        self.pressables.withdraw(button.group)
        return [Shown(UI, f"（[{label}] 已经不能点了。）", now, "press")]


def render(shown: list[Shown], *, character_name: str) -> str:
    """Plain text of what appeared, NEKO's lines with a time and its name (the engine numbers them itself)."""
    lines = []
    for item in shown:
        if item.kind == NEKO_LINE:
            lines.append(f"[{_clock(item.at)}] {character_name}：{item.text}")
        elif item.kind == HER_LINE:
            lines.append(f"[{_clock(item.at)}] 你：{item.text}")
        else:
            lines.append(item.text)
    return "\n".join(lines)


__all__ = [
    "Button",
    "Features",
    "HER_LINE",
    "ICEBREAKER_BLOCKING_SECONDS",
    "MUSIC_ASSUMED_PLAY_SECONDS",
    "MUSIC_COUNTDOWN_SECONDS",
    "NEKO_LINE",
    "PageStorage",
    "Pressables",
    "Shown",
    "UI",
    "best_track",
    "music_commands",
    "normalize_interpretation",
    "render",
    "strip_music_commands",
]
