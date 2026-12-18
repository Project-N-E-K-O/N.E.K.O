"""Temporary companion preferences shared by the turn reader and the role."""

PACE_WINDOW_SECONDS = 90
_INITIATIVE = ("quiet", "steady", "active", "resume")
_LENGTH = ("brief", "natural", "expanded", "resume")


def valid_decision(data: object) -> bool:
    """Validate a transient decision without inferring intent or changing user settings."""
    if type(data) is not dict or data.keys() - {"source", "initiative", "length", "duration_s"}:
        return False
    source = data.get("source")
    if type(source) is not str or source not in ("request", "context"):
        return False
    if "initiative" not in data and "length" not in data:
        return False
    for key, values in (("initiative", _INITIATIVE), ("length", _LENGTH)):
        if key in data:
            value = data[key]
            if type(value) is not str or value not in values:
                return False
            if source == "context" and value == "resume":
                return False
    duration = data.get("duration_s", PACE_WINDOW_SECONDS)
    limit = PACE_WINDOW_SECONDS if source == "context" else 1800
    return type(duration) is int and 0 < duration <= limit
