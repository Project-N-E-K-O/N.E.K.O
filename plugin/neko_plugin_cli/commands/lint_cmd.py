"""neko-plugin lint — run the pinned repository ruff check on a plugin.

The pinned version and flags live in ``core.lint``; the Market CI workflows
run the same command text (a unit test keeps both token-identical), and
``precheck`` invokes it as its first gate.

Ruff runs from a fresh empty directory. With ``--isolated`` its import
sorting treats a module as first-party when it is found under the working
directory, so the caller's directory would otherwise decide the I rules:
from the repository root ``plugin.sdk`` reads as first-party, and from the
plugin directory the plugin's own top-level modules do. Market CI runs from
a workspace root holding neither, which an empty directory matches.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile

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
        with tempfile.TemporaryDirectory(prefix="neko-plugin-lint-", ignore_cleanup_errors=True) as neutral_cwd:
            completed = subprocess.run(ruff_command(plugin_dir), text=True, cwd=neutral_cwd)
    except OSError as exc:
        print(f"[FAIL] ruff could not run: {exc}", file=sys.stderr)
        return 1
    return completed.returncode
