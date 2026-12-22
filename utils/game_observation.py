"""Opt-in, versioned observation protocol. No prose, media or control payloads."""

import re


def valid_id(value):
    return type(value) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", value) is not None


def valid_fact(value):
    return (
        type(value) is dict and set(value) == {"phase", "turn", "score", "opponent_score"}
        and type(value["phase"]) is str and value["phase"] in {"playing", "paused", "finished"}
        and all(type(value[k]) is int and 0 <= value[k] <= 99999 for k in ("turn", "score", "opponent_score"))
    )
