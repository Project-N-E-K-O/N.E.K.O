#!/usr/bin/env python3
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Pre-warm a tiktoken encoding blob cache before pytest workers start.

On fresh CI runners, ``tiktoken.get_encoding("o200k_base")`` downloads a ~3.6 MB
blob from Azure Blob Storage on first use without a timeout. Letting parallel
xdist workers trigger that download inside a budgeted test (such as
``QueryEngine.query`` with its 1.5 s default budget) causes flaky timeouts
(issue #4238) and concurrent cache-write races on Windows.

Each attempt runs in a child Python process with a hard timeout so a stalled
download cannot hold the job until the workflow timeout; on timeout the child
is terminated, partial ``*.tmp`` files are removed, and retries or best-effort
fallback continue cleanly.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable


def _build_loader_command(encoding: str) -> list[str]:
    """Return the child command that downloads and loads ``encoding``."""
    return [
        sys.executable,
        "-c",
        "import sys, tiktoken; tiktoken.get_encoding(sys.argv[1])",
        encoding,
    ]


def _subprocess_loader(encoding: str, *, cache_dir: Path, timeout: float) -> None:
    """Load ``encoding`` in a child process bounded by ``timeout`` seconds."""
    env = os.environ.copy()
    env["TIKTOKEN_CACHE_DIR"] = str(cache_dir)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        _build_loader_command(encoding),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        last_line = detail.splitlines()[-1] if detail else f"exit {proc.returncode}"
        raise RuntimeError(last_line)


def _cleanup_tmp_files(cache_dir: Path) -> None:
    """Best-effort cleanup of partial ``*.tmp`` blobs left by a failed attempt."""
    for path in cache_dir.iterdir():
        if path.is_file() and path.name.endswith(".tmp"):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def warm_cache(
    cache_dir: Path,
    *,
    encoding: str = "o200k_base",
    attempts: int = 3,
    retry_delay: float = 1.0,
    attempt_timeout: float = 30.0,
    loader: Callable[[str], object] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, int, str]:
    """Download ``encoding`` into ``cache_dir`` with bounded retries and timeout.

    Returns ``(ok, file_count, last_error)``. Restores any previous
    ``TIKTOKEN_CACHE_DIR`` value in ``os.environ`` before returning.
    """
    cache_dir = Path(cache_dir).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    total_attempts = max(1, int(attempts))
    delay = max(0.0, float(retry_delay))
    bound = max(0.1, float(attempt_timeout))
    load: Callable[[str], object] = (
        (lambda enc: _subprocess_loader(enc, cache_dir=cache_dir, timeout=bound))
        if loader is None
        else loader
    )
    previous = os.environ.get("TIKTOKEN_CACHE_DIR")
    os.environ["TIKTOKEN_CACHE_DIR"] = str(cache_dir)
    last_error = ""
    try:
        for attempt in range(1, total_attempts + 1):
            try:
                load(encoding)
                files = [
                    path
                    for path in cache_dir.iterdir()
                    if path.is_file() and not path.name.endswith(".tmp") and path.stat().st_size > 0
                ]
                if files:
                    return True, len(files), ""
                last_error = "cache directory remained empty after get_encoding"
            except Exception as exc:  # noqa: BLE001 — CI best-effort warmup
                last_error = f"{type(exc).__name__}: {exc}"
            _cleanup_tmp_files(cache_dir)
            if attempt < total_attempts and delay > 0:
                sleep(delay)
        return False, 0, last_error
    finally:
        if previous is None:
            os.environ.pop("TIKTOKEN_CACHE_DIR", None)
        else:
            os.environ["TIKTOKEN_CACHE_DIR"] = previous


def append_github_env(github_env_path: Path, cache_dir: Path) -> None:
    """Export ``TIKTOKEN_CACHE_DIR`` to subsequent GitHub Actions steps."""
    resolved = str(Path(cache_dir).resolve())
    if "\n" in resolved or "\r" in resolved:
        raise ValueError(f"cache_dir cannot contain newlines: {resolved!r}")
    github_env_path.parent.mkdir(parents=True, exist_ok=True)
    with github_env_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"TIKTOKEN_CACHE_DIR={resolved}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-warm tiktoken cache for CI test jobs.")
    parser.add_argument("--cache-dir", required=True, help="Directory to store tiktoken blobs.")
    parser.add_argument("--encoding", default="o200k_base", help="tiktoken encoding name.")
    parser.add_argument("--attempts", type=int, default=3, help="Maximum download attempts.")
    parser.add_argument("--retry-delay", type=float, default=1.0, help="Seconds between retries.")
    parser.add_argument(
        "--attempt-timeout",
        type=float,
        default=30.0,
        help="Per-attempt hard timeout in seconds.",
    )
    parser.add_argument("--github-env", default="", help="Path to GitHub Actions GITHUB_ENV file.")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if warming fails after all attempts.",
    )
    args = parser.parse_args(argv)

    cache_dir = Path(args.cache_dir).resolve()
    ok, count, error = warm_cache(
        cache_dir,
        encoding=args.encoding,
        attempts=args.attempts,
        retry_delay=args.retry_delay,
        attempt_timeout=args.attempt_timeout,
    )
    if ok:
        if args.github_env:
            append_github_env(Path(args.github_env), cache_dir)
        print(f"[warm-tiktoken] ready: encoding={args.encoding} files={count} dir={cache_dir}")
        return 0

    print(
        f"[warm-tiktoken] WARNING: failed to warm {args.encoding} after {max(1, args.attempts)} attempt(s): {error}",
        file=sys.stderr,
    )
    return 1 if args.strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
