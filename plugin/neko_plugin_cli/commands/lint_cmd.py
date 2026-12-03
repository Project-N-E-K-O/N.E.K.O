"""neko-plugin lint — run the pinned repository ruff check on a plugin.

The pinned version and flags live in ``core.lint``; the Market CI workflows
run its default command text (a unit test keeps both token-identical), to
which ``lint`` adds two import-sorting overrides, and ``precheck`` invokes it
as its first gate.

Imports are sorted as Market CI sorts them whichever directory the command
runs from and wherever the plugin sits (``sort_imports_as_market_ci``):
``precheck`` runs it from the repository root, and a plugin under
``plugin/plugins`` sits inside the ``plugin`` package.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from ..core.lint import ruff_command
from ..paths import CliDefaults
from ._completers import PLUGIN_NAME_COMPLETER
from ._resolve import resolve_plugin_dir_candidate


def register(subparsers: argparse._SubparsersAction, *, defaults: CliDefaults) -> None:
    parser = subparsers.add_parser(
        "lint",
        help="Run the pinned ruff check used by Market CI on a plugin source",
    )
    plugin_arg = parser.add_argument(
        "plugin",
        help="Plugin directory name under plugin/plugins or explicit plugin path",
    )
    plugin_arg.complete = PLUGIN_NAME_COMPLETER  # type: ignore[attr-defined]
    parser.add_argument(
        "--plugins-root",
        help="Plugin root directory (default: N.E.K.O/plugin/plugins)",
    )
    parser.set_defaults(handler=handle, _defaults=defaults)


def handle(args: argparse.Namespace) -> int:
    defaults = args._defaults.with_plugins_root(getattr(args, "plugins_root", None))
    try:
        plugin_dir = resolve_plugin_dir_candidate(args.plugin, defaults=defaults)
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    try:
        completed = subprocess.run(ruff_command(plugin_dir, sort_imports_as_market_ci=True), text=True)
    except OSError as exc:
        print(f"[FAIL] ruff could not run: {exc}", file=sys.stderr)
        return 1
    return completed.returncode
