#!/usr/bin/env python3
"""Check WebSocket wire names and regenerate the shared TypeScript contract.

Run from a checkout with `uv run python scripts/check_ws_events.py [--write]`.
This command uses only the standard library. It parses, but never imports, the
application and does not require the server, credentials or built frontends.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from pathlib import Path
import re
import sys

if __package__:
    from .ws_event_scan import RENAMED_WIRE_MEMBERS, Event, may_send, scan_source
else:
    from ws_event_scan import RENAMED_WIRE_MEMBERS, Event, may_send, scan_source


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = Path("config/ws_events.py")
TYPES = Path("frontend/shared-contracts/ws-events.ts")
SOURCES = ("app", "main_logic", "main_routers", "services", "utils", "nekopower", "plugin")
# Retained in the app-shell receiver for older servers. They have no current
# producer, and removing one from the server must not accidentally expand this set.
LEGACY_READERS = {"cozy_audio", "expression", "screen_share_error"}
Registry = dict[str, dict[str, tuple[str, ...]]]


def read_registry(path: Path) -> Registry:
    registry: Registry = {}
    for node in ast.parse(path.read_bytes(), filename=str(path)).body:
        if not isinstance(node, ast.ClassDef) or not any(
            isinstance(base, ast.Name) and base.id == "StrEnum" for base in node.bases
        ):
            continue
        if node.name in registry:
            raise ValueError(f"Duplicate protocol: {node.name}")
        members = registry[node.name] = {}
        for entry in node.body:
            if not isinstance(entry, ast.Assign):
                continue
            value = ast.literal_eval(entry.value)
            row = value if isinstance(value, tuple) else (value,)
            if not row or not all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", v)
                                  for v in row):
                raise ValueError(f"Invalid protocol entry at {path}:{entry.lineno}")
            name, *fields = row
            target = entry.targets[0] if len(entry.targets) == 1 else None
            if (not isinstance(target, ast.Name)
                    or (name != RENAMED_WIRE_MEMBERS[target.id] if target.id in RENAMED_WIRE_MEMBERS
                        else target.id != name.upper())
                    or name in members):
                raise ValueError(f"Duplicate or mismatched member {node.name}.{name}")
            if "type" in fields or len(fields) != len(set(fields)) or (fields and node.name != "WsEventType"):
                raise ValueError(f"Invalid required fields for {node.name}.{name}")
            members[name] = tuple(fields)
        if not members:
            raise ValueError(f"No entries in {node.name}")
    if not {"WsEventType", "WsAction"} <= registry.keys():
        raise ValueError("Missing the main WebSocket protocols")
    return registry


def render_types(registry: Registry) -> str:
    lines = [
        "// Generated from config/ws_events.py by uv run python scripts/check_ws_events.py --write.",
        "// Keys are wire names. Each list contains the minimum required payload keys, not value types.",
        "export const WS_EVENTS = {",
    ]
    for name, fields in sorted(registry["WsEventType"].items()):
        lines.append(f"  {name}: {list(fields)!r},")
    lines.extend([
        "} as const;",
        "",
        "export type WsEventType = keyof typeof WS_EVENTS;",
        "export type WsFrame<T extends WsEventType = WsEventType> = T extends WsEventType",
        "  ? { type: T; [field: string]: unknown } & Record<(typeof WS_EVENTS)[T][number], unknown>",
        "  : never;",
    ])
    for protocol, members in registry.items():
        if protocol != "WsEventType":
            lines.extend(["", f"export type {protocol} ="])
            lines.extend(f"  | '{name}'" for name in sorted(members))
            lines[-1] += ";"
    return "\n".join(lines) + "\n"


def validate_event(registry: Registry, path: Path, event: Event) -> str | None:
    location = f"{(event.source or path).as_posix()}:{event.line}"
    if event.name is None:
        return f"{location} WS_DYNAMIC_TYPE unresolved {event.protocol} discriminator"
    members = registry.get(event.protocol, {})
    if event.name not in members:
        return f"{location} WS_UNKNOWN_TYPE {event.protocol}.{event.name}"
    if event.fields is not None:
        missing = set(members[event.name]) - event.fields
        if missing:
            return f"{location} WS_FIELDS {event.name} missing {', '.join(sorted(missing))}"
    return None


def check(root: Path, *, write: bool = False) -> list[str]:
    registry = read_registry(root / SCHEMA)
    errors = []
    expected = render_types(registry)
    target = root / TYPES
    if write:
        target.write_text(expected, encoding="utf-8", newline="\n")
    elif not target.exists() or target.read_text(encoding="utf-8") != expected:
        errors.append(f"{TYPES.as_posix()} WS_TYPES_STALE run uv run python scripts/check_ws_events.py --write")

    seen: dict[str, set[str]] = defaultdict(set)
    for directory in SOURCES:
        for path in (root / directory).rglob("*.py"):
            relative = path.relative_to(root)
            if "tests" in relative.parts:
                continue
            source = path.read_bytes()
            if not may_send(source):
                continue
            for event in scan_source(relative, source, root=root):
                if problem := validate_event(registry, relative, event):
                    errors.append(problem)
                elif event.name is not None and not event.reference_only:
                    seen[event.protocol].add(event.name)
    for protocol, members in registry.items():
        missing = set(members) - seen[protocol]
        if protocol == "WsEventType":
            missing -= LEGACY_READERS
        if missing:
            errors.append(f"{SCHEMA.as_posix()} WS_UNOBSERVED {protocol}: {', '.join(sorted(missing))}")
    return sorted(set(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Refresh the TypeScript contract before checking")
    args = parser.parse_args()
    errors = check(ROOT, write=args.write)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("WebSocket discriminators and TypeScript contract match.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
