"""Lay out one run directory and the files the stack under test starts from.

Parent side, standard library only. A run directory is::

    tests/nekobox_data/runs/<run name>/
        root/      the isolated data root AND storage anchor of the stack
        appdata/   stands in for the per-user app-data directory
        record/    what the run recorded (conversation, calls, ledger, summary)
        logs/      stdout/stderr of the child process
        tmp/       the child's temp directory

Three files are written into ``root/`` before the first start, because a
fresh root would otherwise come up with the wrong defaults:

- ``config/core_config.json`` -- the default is the ``qwen`` provider with no
  key. The sandbox writes the free tier and ``disableTts``.
- ``config/characters.json`` -- one test character. Its card is the shipped
  default character card (``config/characters/<language>.json``) under another
  name, with the user's profile taken from the persona of the simulated user;
  the system prompt is left empty so the built-in persona prompt applies.
- ``state/storage_policy.json`` -- says the first-run storage choice was made
  and picked this root. Without it both servers stay in limited mode waiting
  for the web page that asks.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.nekobox import paths
from tests.nekobox.atomic_io import atomic_write_json

DEFAULT_TEMPLATE_CHARACTER = "YUI"
#: Names the product treats as its own defaults; a test character must not reuse them.
RESERVED_CHARACTER_NAMES = frozenset({"YUI", "test"})


class ProvisionError(RuntimeError):
    """The run directory cannot be laid out as asked."""


@dataclass(frozen=True)
class RunPaths:
    run_dir: Path
    root: Path
    appdata: Path
    record: Path
    logs: Path
    tmp: Path

    @property
    def child_config(self) -> Path:
        return self.run_dir / "child_config.json"


def run_paths(run_dir: Path) -> RunPaths:
    run_dir = run_dir.resolve()
    return RunPaths(
        run_dir=run_dir,
        root=run_dir / "root",
        appdata=run_dir / "appdata",
        record=run_dir / "record",
        logs=run_dir / "logs",
        tmp=run_dir / "tmp",
    )


def new_run_dir(name: str, *, stamp: dt.datetime | None = None) -> Path:
    """A run directory that does not exist yet: ``<name>-<real date and time>``."""
    if not name or name in (".", "..") or Path(name).name != name:
        # Run configurations are checked before they get here; this keeps a
        # caller that builds one by hand from landing outside the runs directory.
        raise ProvisionError(f"run name {name!r} is not a plain directory name")
    moment = stamp or dt.datetime.now()
    base = paths.runs_dir() / f"{name}-{moment.strftime('%Y%m%d-%H%M%S')}"
    candidate = base
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = base.with_name(f"{base.name}-{suffix}")
    return candidate


def build_core_config(*, core_api: str, assist_api: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    config: dict[str, Any] = {"coreApi": core_api, "assistApi": assist_api, "disableTts": True}
    for key, value in (overrides or {}).items():
        if key == "disableTts" and not value:
            raise ProvisionError("nekobox always runs with speech synthesis off; disableTts cannot be overridden")
        config[key] = value
    return config


def _replace_text(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_replace_text(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_text(item, old, new) for key, item in value.items()}
    return value


def build_characters(
    template: dict[str, Any],
    *,
    character_name: str,
    user_profile: dict[str, str],
) -> dict[str, Any]:
    """The characters.json of the sandbox: the default card under the test name."""
    if character_name in RESERVED_CHARACTER_NAMES:
        raise ProvisionError(f"character name {character_name!r} is one of the product's defaults; pick another")
    # The file's own top-level keys; they are the product's data format.
    top_level = list(template)
    if len(top_level) != 3:
        raise ProvisionError(f"shipped character template has {len(top_level)} top-level keys, expected 3")
    users_key, characters_key, current_key = top_level
    template_cards = template[characters_key]
    if DEFAULT_TEMPLATE_CHARACTER not in template_cards:
        raise ProvisionError(f"shipped character template has no {DEFAULT_TEMPLATE_CHARACTER!r} card")
    template_user = template[users_key]
    profile_key = next(iter(template_user))  # the user's profile name, used as {MASTER_NAME}
    card = copy.deepcopy(template_cards[DEFAULT_TEMPLATE_CHARACTER])
    # The card's free text mentions the template user's name; keep it pointing at the user.
    card = _replace_text(card, str(template_user[profile_key]), user_profile["profile_name"])
    for key, value in list(card.items()):
        if value == DEFAULT_TEMPLATE_CHARACTER:
            card[key] = character_name
    # Flat legacy keys: no model and no voice in a headless text run.
    card.pop("live2d", None)
    card.pop("voice_id", None)
    card["_reserved"] = {"system_prompt": "", "voice_id": ""}
    user = dict(zip(template_user.keys(), (user_profile["profile_name"], user_profile["gender"], user_profile["nickname"])))
    return {users_key: user, characters_key: {character_name: card}, current_key: character_name}


def build_storage_policy(root: Path) -> dict[str, Any]:
    resolved = str(root.resolve())
    return {
        "version": 1,
        "anchor_root": resolved,
        "selected_root": resolved,
        "selection_source": "default",
        "cloudsave_strategy": "fixed_anchor",
        "first_run_completed": True,
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


def load_character_template(language: str) -> dict[str, Any]:
    path = paths.PROJECT_ROOT / "config" / "characters" / f"{language}.json"
    if not path.exists():
        raise ProvisionError(f"no shipped character template for language {language!r} at {path}")
    return json.loads(path.read_bytes().decode("utf-8"))


def provision(
    run_dir: Path,
    *,
    core_api: str,
    assist_api: str,
    character_name: str,
    language: str,
    user_profile: dict[str, str],
    core_config_overrides: dict[str, Any] | None = None,
) -> RunPaths:
    """Create the run directory and write the three starting files."""
    layout = run_paths(run_dir)
    if layout.root.exists() and any(layout.root.iterdir()):
        raise ProvisionError(f"{layout.root} already holds data; every run starts from an empty root")
    for directory in (layout.root, layout.appdata, layout.record, layout.logs, layout.tmp):
        directory.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        layout.root / "config" / "core_config.json",
        build_core_config(core_api=core_api, assist_api=assist_api, overrides=core_config_overrides),
    )
    atomic_write_json(
        layout.root / "config" / "characters.json",
        build_characters(load_character_template(language), character_name=character_name, user_profile=user_profile),
    )
    atomic_write_json(layout.root / "state" / "storage_policy.json", build_storage_policy(layout.root))
    return layout


__all__ = [
    "ProvisionError",
    "RESERVED_CHARACTER_NAMES",
    "RunPaths",
    "build_characters",
    "build_core_config",
    "build_storage_policy",
    "load_character_template",
    "new_run_dir",
    "provision",
    "run_paths",
]
