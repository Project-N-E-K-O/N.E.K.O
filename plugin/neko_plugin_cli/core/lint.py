"""Local ruff lint invocation matching the Market CI workflows.

The CI workflows (``.github/workflows/plugin-market-verify.yml`` and
``plugin-market-release.yml``) run ruff with a pinned version and a fixed
argument list. A unit test checks that the default :func:`ruff_command`
matches the commands in both workflows. The CLI ``lint`` command adds two
overrides to it (``sort_imports_as_market_ci``) so imports sort as in CI
wherever it runs, and ``precheck`` runs that command as its lint stage.

Publishing shares the version and rules, while retaining its gitignore
behavior and extra exclusions for dependency-sync work directories. It runs
ruff from the plugin directory so those exclusions and the gitignore files
apply from there, and passes ``sort_imports_as_market_ci`` too, so that the
directory does not change how imports are sorted.

The library layer (``core/``) never imports the commands layer, so this
module stays free of CLI dependencies.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# A uv executable to run ruff with (``uv tool run``) instead of ``uvx`` on
# PATH. Packaged N.E.K.O. builds set it to the uv they prepare, which comes
# without a ``uvx``; elsewhere it is unset and the Market CI command is used.
UV_EXECUTABLE_ENV = "NEKO_PLUGIN_UV"


@dataclass(frozen=True)
class RuffLintSpec:
    """Pinned ruff version and rule arguments shared by lint and publish."""

    version: str
    args: tuple[str, ...]


RUFF_LINT_SPEC = RuffLintSpec(
    version="0.12.4",
    args=(
        "--target-version",
        "py311",
        "--line-length",
        "120",
        "--select",
        "E4,E7,E9,F,I",
    ),
)

# The settings that ``sort_imports_as_market_ci`` adds (see ``ruff_command``).
_MARKET_CI_IMPORT_SORTING = ("--config", "src = []", "--config", "lint.isort.detect-same-package = false")


def ruff_command(
    target: str | Path,
    *,
    respect_gitignore: bool = False,
    extra_excludes: tuple[str, ...] = (),
    sort_imports_as_market_ci: bool = False,
) -> list[str]:
    """Use the shared rules with the caller's existing file-selection policy.

    With ``--isolated`` ruff decides which imports are first-party from where
    it runs and where the file sits: modules under the working directory
    (``src``) count, and so does the top-level package found by walking up
    the file's ``__init__.py`` files (``detect-same-package``). Market CI runs
    from a workspace root holding only ``neko/`` and ``plugin-repo/``, on a
    plugin checked out at ``plugin-repo/``, whose package root is then
    ``plugin-repo`` (not an importable name). So neither rule matches the
    plugin's own modules or ``plugin.*``: they sort as third-party (only an
    ``import neko`` would sort as first-party there). Run elsewhere, both
    depend on the caller; inside the N.E.K.O checkout
    (``plugin/plugins/<id>``) the walk up reaches ``plugin`` and makes
    ``plugin.sdk`` first-party. ``sort_imports_as_market_ci`` turns both rules
    off, so the result no longer depends on the directory. It matches CI for
    a plugin at the root of its repository (the default ``plugin-directory``);
    a plugin in a subdirectory with absolute imports of its own package sorts
    those as first-party in CI and as third-party here, and so does
    ``import neko``.

    The default stays the exact command the workflows run.
    """
    uv = os.environ.get(UV_EXECUTABLE_ENV)
    return [
        *([uv, "tool", "run"] if uv else ["uvx"]),
        f"ruff=={RUFF_LINT_SPEC.version}",
        "check",
        "--ignore-noqa",
        "--isolated",
        *(_MARKET_CI_IMPORT_SORTING if sort_imports_as_market_ci else ()),
        *([] if respect_gitignore else ["--no-respect-gitignore"]),
        *RUFF_LINT_SPEC.args,
        "--exclude",
        ",".join(("vendor", *extra_excludes)),
        str(target),
    ]
