"""Explicit /neko commands and domain identifiers. No sentence recognition."""

LENGTH_INTENTS = {f"length_{key}": key for key in ("brief", "natural", "expanded", "default")}

# Command names are public shorthand for the keys stored by the studio.
_NEXT_COLORS = ("blue", "orange", "mint")
_PREFERENCE_KEYS = {
    "palette": ("palette", (*_NEXT_COLORS, "clear")),
    "cover": ("cover_style", ("gentle", "playful", "clear")),
    "title": ("cover_title", ("gentle", "playful", "clear")),
    "journal": ("journal_style", ("gentle", "playful", "clear")),
    "hobby": ("favorite", ("cover", "journal", "clear")),
    "style": ("style", ("clear",)),
}
PREFERENCE_INTENTS: dict[str, tuple[str, str | None]] = {
    f"prefer_{name}_{value}": (key, None if value == "clear" else value)
    for name, (key, choices) in _PREFERENCE_KEYS.items()
    for value in choices
}

PREFERENCE_CONTROLS = frozenset({
    "hobby_preferences", "reuse_cover", "clear_next_cover", *PREFERENCE_INTENTS,
})

_COMMANDS = {
    "/neko cover same": "reuse_cover",
    "/neko prefer next clear": "clear_next_cover",
    "/neko preferences": "hobby_preferences",
    **{
        f"/neko prefer {name} {value}": f"prefer_{name}_{value}"
        for name, (_, choices) in _PREFERENCE_KEYS.items()
        for value in choices
    },
    **{f"/neko length {value}": intent for intent, value in LENGTH_INTENTS.items()},
    "/neko cover": "choose_cover",
    "/neko journal": "choose_journal",
    "/neko cover blue": "next_blue",
    "/neko cover orange": "next_orange",
    "/neko cover mint": "next_mint",
    "/neko cover clear": "next_clear",
    "/neko book": "hobby_book",
    "/neko show": "show_work",
    "/neko show book": "show_book",
    "/neko show journal": "latest_journal",
    "/neko show cover": "latest_cover",
    "/neko show cover pair": "pair_cover",
    "/neko show journal pair": "pair_journal",
    "/neko watch": "watch", "/neko replay": "reaction",
    "/neko game": "game", "/neko game together": "game_together",
    "/neko work": "work", "/neko leisure": "leisure", "/neko desk": "read",
    "/neko quiet": "quiet", "/neko resume": "resume",
    "/neko focus": "focus", "/neko rest": "rest",
    "/neko timer": "timer", "/neko timer stop": "stop_timer",
}

GAME_INTENTS = frozenset({"game", "game_together", "watch"})
MODE_INTENTS = frozenset({"work", "leisure"}) | GAME_INTENTS
LATEST_WORK = {"latest_journal": "journal", "latest_cover": "cover"}
PAIR_WORK = {"pair_journal": "journal", "pair_cover": "cover"}
ALBUM_READS = frozenset({"show_book", *PAIR_WORK})
SHOW_INTENTS = frozenset({"show_work", *ALBUM_READS, *LATEST_WORK})
STUDIO_INTENTS = frozenset({
    "choose_cover", "choose_journal", "next_blue", "next_orange",
    "next_mint", "next_clear", "hobby_book", *PREFERENCE_CONTROLS,
})
TIMER_READ_INTENTS = frozenset({"timer", "timer_status"})
TIMER_INTENTS = TIMER_READ_INTENTS | {"focus", "rest", "stop_timer"}


def parse(text: object) -> str | None:
    """Only the exact command grammar is local. Ordinary speech goes to the role decision."""
    if type(text) is not str or not 0 < len(text) <= 96:
        return None
    return _COMMANDS.get(text.strip(" "))
