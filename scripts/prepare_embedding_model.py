# -*- coding: utf-8 -*-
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

"""Download local embedding model assets for development and packaging.

The runtime uses an anonymous profile id (for example
``local-text-retrieval-v1``). This script maps a concrete model repository
onto that profile folder at build time, so source, PyInstaller and Nuitka
builds all share the same on-disk layout.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


DEFAULT_PROFILE_ID = "local-text-retrieval-v1"
DEFAULT_OUTPUT_ROOT = Path("data") / "embedding_models"
PREPARED_MARKER = ".prepared.json"
CHECKSUMS_MARKER = ".checksums.json"

# Pinned byte sizes and SHA-256 digests for upstream release artifacts.
PINNED_ASSET_SPECS: dict[tuple[str, str], dict[str, tuple[int, str]]] = {
    (
        "jinaai/jina-embeddings-v5-text-nano-retrieval",
        "ac5d898c8d382b17167c33e5c8af644a3519b47d",
    ): {
        "tokenizer.json": (
            17210235,
            "98d4a1d32152d6cedf85b5e88f3b205106dca1fe72aaab34e0ac13c238421069",
        ),
        "onnx/model.onnx": (
            90982,
            "ad8244eea593ae8488cfd821a7d573aa51a350bc817702d6da99f3bccab24f49",
        ),
        "onnx/model.onnx_data": (
            849161216,
            "7eeca7c5e63a9047991df400cdd57c3cf05fabc0168700a4ecee42d1eba8093d",
        ),
        "onnx/model_quantized.onnx": (
            131365,
            "ac93a7417c216e5076e37da2b3599f7ef16513934098a477680440c09f735a08",
        ),
        "onnx/model_quantized.onnx_data": (
            247006208,
            "ee7870eb143a7353be08b33f79992a51de3e32b41f684ccd82953a710c2f2f9c",
        ),
    },
}

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HTML_SNIFF_PREFIXES = (b"<!doctype", b"<html", b"<head", b"<body")
_REJECTED_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})


class ChecksumVerificationError(RuntimeError):
    """Raised when a downloaded or cached file fails size/SHA-256 verification."""


class UnverifiedSourceError(RuntimeError):
    """Raised when a download URL or redirect violates HTTPS policy."""

# Download resilience. huggingface.co rate-limits anonymous requests per source
# IP by the hour, and CI runs from shared runner / proxy egress IPs that are
# chronically throttled, so a direct fetch routinely hit HTTP 429 and killed the
# whole build with no recovery. Two defenses stack here:
#   1. Mirror fallback: each file is tried against every endpoint in order
#      (huggingface.co first, then the hf-mirror.com reverse proxy). A source
#      that 429s or is unreachable falls through to the next instead of failing
#      the build. Override the list/order via HF_ENDPOINTS (comma-separated) or a
#      single HF_ENDPOINT (the huggingface_hub convention).
#   2. Per-endpoint backoff: within one endpoint, retry transient failures
#      (429 / 5xx / connection errors) with exponential backoff, honoring a
#      numeric Retry-After when the server sends one.
# A bounded ~30s backoff alone can't outwait an hourly per-IP limit; the mirror
# fallback is what actually breaks the deadlock when the runner IP is throttled.
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_MAX_ATTEMPTS = 5
_BACKOFF_BASE_SECONDS = 2.0
_BACKOFF_CAP_SECONDS = 60.0
# Mirror endpoints tried in order. hf-mirror.com mirrors the full
# /{repo}/resolve/{revision}/{file} layout and is not under the same per-IP
# throttle, so it recovers builds when huggingface.co rate-limits the shared CI
# egress. Kept as a plain default so neither Dockerfile nor the desktop
# workflows need to pass anything.
DEFAULT_ENDPOINTS = ("https://huggingface.co", "https://hf-mirror.com")
# Some CDNs reject the default "Python-urllib/x.y" agent; send a stable one.
_USER_AGENT = "neko-embedding-prepare/1.0 (+https://github.com/Project-N-E-K-O/N.E.K.O)"
# 40-char lowercase hex git SHA. Tags / branch refs / short SHAs are rejected
# so the profile id stays a strict compatibility contract — anything that can
# move under our feet, even tags (which can be force-pushed), is excluded.
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")

FILES_BY_VARIANT = {
    "fp32": (
        "tokenizer.json",
        "onnx/model.onnx",
        "onnx/model.onnx_data",
    ),
    "int8": (
        "tokenizer.json",
        "onnx/model_quantized.onnx",
        "onnx/model_quantized.onnx_data",
    ),
}


def _iter_files(variant: str) -> list[str]:
    if variant == "both":
        files: list[str] = []
        for group in FILES_BY_VARIANT.values():
            for item in group:
                if item not in files:
                    files.append(item)
        return files
    return list(FILES_BY_VARIANT[variant])


def _retry_after_seconds(exc: urllib.error.HTTPError) -> float | None:
    """Return the Retry-After delay in seconds, if the server sent a numeric one.

    Only the delta-seconds form is honored. The HTTP-date form is valid per spec
    but rare from huggingface.co; rather than parse dates we fall back to plain
    exponential backoff for it.
    """
    headers = getattr(exc, "headers", None)
    raw = headers.get("Retry-After") if headers else None
    if not raw:
        return None
    raw = raw.strip()
    if raw.isdigit():
        return float(raw)
    return None


def _backoff_seconds(attempt: int) -> float:
    return min(_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)), _BACKOFF_CAP_SECONDS)


def _endpoints() -> list[str]:
    """Ordered HF-compatible base URLs to try for each file.

    ``HF_ENDPOINTS`` (comma-separated) takes precedence and fully replaces the
    default order; a single ``HF_ENDPOINT`` (the huggingface_hub convention) is
    honored next and pins to that one mirror. Otherwise the built-in
    huggingface.co -> hf-mirror.com fallback is used.
    """
    raw = os.environ.get("HF_ENDPOINTS") or os.environ.get("HF_ENDPOINT")
    if raw:
        eps = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
        if eps:
            return eps
    return list(DEFAULT_ENDPOINTS)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _file_matches_spec(path: Path, spec: tuple[int, str]) -> bool:
    expected_size, expected_sha256 = spec
    try:
        if path.stat().st_size != expected_size:
            return False
        return _sha256_file(path) == expected_sha256.lower()
    except OSError:
        return False


def _validate_https_url(url: str) -> None:
    if urlsplit(url).scheme.lower() != "https":
        raise UnverifiedSourceError(f"refusing non-HTTPS embedding model URL: {url}")


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject any redirect hop whose resolved target URL does not use HTTPS."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            _validate_https_url(newurl)
        except BaseException:
            if fp is not None:
                fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_DEFAULT_URLOPEN = urllib.request.urlopen
_HTTPS_OPENER = urllib.request.build_opener(_HttpsOnlyRedirectHandler())


def _open_url(request: urllib.request.Request, *, timeout: int = 120):
    if urllib.request.urlopen is not _DEFAULT_URLOPEN:
        return urllib.request.urlopen(request, timeout=timeout)
    return _HTTPS_OPENER.open(request, timeout=timeout)


def _validate_custom_tokenizer_file(path: Path) -> None:
    """Reject malformed JSON when an unpinned custom tokenizer payload is JSON-formatted."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"failed to read {path}: {exc}") from exc
    stripped = raw.lstrip()
    if stripped.lower().startswith(_HTML_SNIFF_PREFIXES):
        raise RuntimeError(f"unexpected HTML content in {path}")
    if stripped.startswith((b"{", b"[")):
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"invalid JSON in {path}: {exc}") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError(f"expected JSON object in {path}, got {type(parsed).__name__}")


def _load_manifest_specs(
    manifest_path: Path,
    *,
    repo: str,
    revision: str,
) -> dict[str, tuple[int, str]]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"manifest must be a JSON object: {manifest_path}")
    if "repo" in data and data["repo"] != repo:
        raise ValueError(f"manifest repo {data['repo']!r} does not match --repo {repo!r}")
    if "revision" in data and data["revision"] != revision:
        raise ValueError(
            f"manifest revision {data['revision']!r} does not match --revision {revision!r}"
        )
    entries = data.get("files", data)
    if not isinstance(entries, dict):
        raise ValueError(f"manifest files mapping must be a JSON object: {manifest_path}")
    specs: dict[str, tuple[int, str]] = {}
    for rel, entry in entries.items():
        if rel in ("repo", "revision") and not isinstance(entry, dict):
            continue
        if not isinstance(entry, dict):
            raise ValueError(f"manifest entry for {rel!r} must be an object")
        size = entry.get("size")
        sha256 = entry.get("sha256")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ValueError(f"manifest entry for {rel!r} has invalid size: {size!r}")
        if not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
            raise ValueError(f"manifest entry for {rel!r} has invalid sha256: {sha256!r}")
        specs[rel] = (size, sha256.lower())
    return specs


def _resolve_expected_specs(
    repo: str,
    revision: str,
    manifest_path: Path | None,
) -> dict[str, tuple[int, str]]:
    if manifest_path is not None:
        return _load_manifest_specs(manifest_path, repo=repo, revision=revision)
    pinned = PINNED_ASSET_SPECS.get((repo, revision))
    return dict(pinned) if pinned is not None else {}


def _download_one(
    url: str,
    dest: Path,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> tuple[int, str]:
    """Fetch one URL into ``dest`` with bounded exponential-backoff retry.

    Raises ``RuntimeError`` when retries are exhausted or the server returns a
    non-retryable status (e.g. 404), so the caller can fall back to the next
    mirror. Raises ``ChecksumVerificationError`` or ``UnverifiedSourceError``
    on integrity or TLS violations so callers fail closed without mirror shopping.
    """
    _validate_https_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            with _open_url(request, timeout=120) as response:
                actual_url = getattr(response, "geturl", lambda: None)()
                if isinstance(actual_url, str) and actual_url:
                    _validate_https_url(actual_url)

                headers = getattr(response, "headers", None)
                declared_length: int | None = None
                if headers is not None:
                    raw_ct = headers.get("Content-Type") or ""
                    content_type = str(raw_ct).split(";", 1)[0].strip().lower()
                    if content_type in _REJECTED_CONTENT_TYPES:
                        raise RuntimeError(
                            f"refusing HTML response (Content-Type: {content_type}) from {url}"
                        )
                    raw_cl = headers.get("Content-Length")
                    if raw_cl is not None:
                        cl_text = str(raw_cl).strip()
                        if not cl_text.isdigit():
                            raise RuntimeError(f"invalid Content-Length {raw_cl!r} from {url}")
                        declared_length = int(cl_text)
                        if declared_length <= 0:
                            raise RuntimeError(f"invalid Content-Length {declared_length} from {url}")
                        if expected_size is not None and declared_length != expected_size:
                            raise ChecksumVerificationError(
                                f"Content-Length mismatch for {url}: expected {expected_size}, got {declared_length}"
                            )

                digest = hashlib.sha256()
                received = 0
                first_chunk = True
                with tmp.open("wb") as f:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        if first_chunk:
                            first_chunk = False
                            if chunk[:128].lstrip().lower().startswith(_HTML_SNIFF_PREFIXES):
                                raise RuntimeError(f"refusing HTML response body from {url}")
                        received += len(chunk)
                        if expected_size is not None and received > expected_size:
                            raise ChecksumVerificationError(
                                f"download exceeded expected size ({expected_size} bytes) for {url}"
                            )
                        digest.update(chunk)
                        f.write(chunk)

                if declared_length is not None and received < declared_length:
                    raise http.client.IncompleteRead(b"", declared_length - received)
                if declared_length is not None and received > declared_length:
                    raise RuntimeError(
                        f"Content-Length mismatch for {url}: declared {declared_length}, received {received}"
                    )
                if expected_size is not None and received < expected_size:
                    raise http.client.IncompleteRead(b"", expected_size - received)
                if expected_size is not None and received > expected_size:
                    raise ChecksumVerificationError(
                        f"size mismatch for {url}: expected {expected_size}, got {received}"
                    )
                if received == 0:
                    raise RuntimeError(f"empty response body from {url}")
                actual_sha256 = digest.hexdigest().lower()
                if expected_sha256 is not None and actual_sha256 != expected_sha256.lower():
                    raise ChecksumVerificationError(
                        f"SHA-256 mismatch for {url}: expected {expected_sha256.lower()}, got {actual_sha256}"
                    )
                if expected_sha256 is None and dest.name == "tokenizer.json":
                    _validate_custom_tokenizer_file(tmp)

            os.replace(tmp, dest)
            print(f"[embedding-model] wrote {dest} ({received} bytes, sha256={actual_sha256[:12]}...)")
            return received, actual_sha256
        except (ChecksumVerificationError, UnverifiedSourceError):
            if tmp.exists():
                tmp.unlink()
            raise
        except urllib.error.HTTPError as exc:
            # HTTPError is a subclass of URLError, so this branch must precede it.
            if tmp.exists():
                tmp.unlink()
            retryable = exc.code in _RETRYABLE_STATUS
            if not retryable or attempt == _MAX_ATTEMPTS:
                raise RuntimeError(f"failed to download {url}: {exc}") from exc
            # Cap Retry-After too: a server-sent `Retry-After: 3600` would
            # otherwise sleep past the job timeout instead of failing within
            # the bounded backoff window.
            delay = min(_retry_after_seconds(exc) or _backoff_seconds(attempt), _BACKOFF_CAP_SECONDS)
            reason = f"HTTP {exc.code}"
        except (
            urllib.error.URLError,
            TimeoutError,
            socket.timeout,
            ConnectionError,
            http.client.IncompleteRead,
        ) as exc:
            # Transient network failures. urlopen()'s timeout only covers the
            # connect phase and wraps connect errors in URLError, but a stall
            # during response.read() of a large ONNX file surfaces as
            # socket.timeout / TimeoutError / IncompleteRead — none of which
            # subclass URLError, so they must be caught explicitly or they would
            # abort the build on the first attempt instead of retrying.
            if tmp.exists():
                tmp.unlink()
            if attempt == _MAX_ATTEMPTS:
                raise RuntimeError(f"failed to download {url}: {exc}") from exc
            delay = _backoff_seconds(attempt)
            reason = str(getattr(exc, "reason", exc)) or exc.__class__.__name__
        except BaseException:
            if tmp.exists():
                tmp.unlink()
            raise

        print(
            f"[embedding-model] attempt {attempt}/{_MAX_ATTEMPTS} for {url} "
            f"failed ({reason}); retrying in {delay:.0f}s"
        )
        time.sleep(delay)
    raise RuntimeError(f"failed to download {url}")


def _download(
    rel: str,
    dest: Path,
    *,
    repo: str,
    revision: str,
    endpoints: list[str],
    force: bool,
    expected_spec: tuple[int, str] | None = None,
) -> tuple[int, str]:
    """Download one repo file into ``dest``, trying each mirror in order.

    Each endpoint gets its own bounded backoff retry; a source that exhausts its
    retries (e.g. a persistent 429) or returns a non-retryable status falls
    through to the next mirror. Integrity or HTTPS policy errors fail
    immediately without falling through to mirrors.
    """
    if dest.exists() and dest.stat().st_size > 0 and not force:
        if expected_spec is None:
            if dest.name == "tokenizer.json":
                _validate_custom_tokenizer_file(dest)
            print(f"[embedding-model] keep existing {dest}")
            return dest.stat().st_size, _sha256_file(dest)
        if _file_matches_spec(dest, expected_spec):
            print(f"[embedding-model] keep verified existing {dest}")
            return expected_spec
        print(f"[embedding-model] cached {dest} failed integrity verification; re-downloading")

    expected_size = expected_spec[0] if expected_spec is not None else None
    expected_sha256 = expected_spec[1] if expected_spec is not None else None
    failures: list[str] = []
    for index, base in enumerate(endpoints, 1):
        url = f"{base}/{repo}/resolve/{revision}/{rel}"
        suffix = f" (source {index}/{len(endpoints)})" if len(endpoints) > 1 else ""
        print(f"[embedding-model] download {url}{suffix}")
        try:
            return _download_one(
                url,
                dest,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
            )
        except (ChecksumVerificationError, UnverifiedSourceError):
            raise
        except RuntimeError as exc:
            failures.append(str(exc))
            if index < len(endpoints):
                print(f"[embedding-model] source {base} failed; falling back to next mirror")

    raise RuntimeError(
        f"failed to download {rel} from all {len(endpoints)} source(s): "
        + " | ".join(failures)
    )


def _verify(
    profile_dir: Path,
    files: list[str],
    *,
    expected_specs: dict[str, tuple[int, str]] | None = None,
) -> None:
    missing = [
        str(profile_dir / rel)
        for rel in files
        if not (profile_dir / rel).exists() or (profile_dir / rel).stat().st_size <= 0
    ]
    if missing:
        raise RuntimeError("embedding model asset check failed; missing: " + ", ".join(missing))

    specs = expected_specs or {}
    mismatched: list[str] = []
    for rel in files:
        target = profile_dir / rel
        if rel in specs:
            if not _file_matches_spec(target, specs[rel]):
                mismatched.append(str(target))
        elif rel == "tokenizer.json":
            _validate_custom_tokenizer_file(target)
    if mismatched:
        raise ChecksumVerificationError(
            "embedding model checksum/size verification failed: " + ", ".join(mismatched)
        )


def _read_checksums(profile_dir: Path) -> dict[str, tuple[int, str]]:
    marker = profile_dir / CHECKSUMS_MARKER
    if not marker.exists():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    specs: dict[str, tuple[int, str]] = {}
    for rel, entry in data.items():
        if not isinstance(entry, dict):
            continue
        size = entry.get("size")
        sha256 = entry.get("sha256")
        if (
            not isinstance(size, bool)
            and isinstance(size, int)
            and size > 0
            and isinstance(sha256, str)
            and _SHA256_RE.match(sha256)
        ):
            specs[rel] = (size, sha256.lower())
    return specs


def _write_checksums(profile_dir: Path, checksums: dict[str, tuple[int, str]]) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    marker = profile_dir / CHECKSUMS_MARKER
    payload = {
        rel: {"size": size, "sha256": sha256.lower()}
        for rel, (size, sha256) in sorted(checksums.items())
    }
    marker.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _read_marker(profile_dir: Path) -> dict | None:
    marker = profile_dir / PREPARED_MARKER
    if not marker.exists():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_marker(profile_dir: Path, repo: str, revision: str) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    marker = profile_dir / PREPARED_MARKER
    marker.write_text(
        json.dumps({"repo": repo, "revision": revision}, indent=2),
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        required=True,
        help="Concrete Hugging Face repo to mirror into the anonymous profile folder.",
    )
    parser.add_argument(
        "--revision",
        required=True,
        help=(
            "Pinned upstream commit SHA (40 lowercase hex chars). Branch refs "
            "and tags are rejected: the profile id is the compatibility "
            "contract, so anything that can move — including tags, which can "
            "be force-pushed upstream — is excluded."
        ),
    )
    parser.add_argument("--profile-id", default=DEFAULT_PROFILE_ID)
    parser.add_argument(
        "--output-root",
        default=str(DEFAULT_OUTPUT_ROOT),
        help="Directory containing embedding profile subdirectories.",
    )
    parser.add_argument(
        "--variant",
        choices=("fp32", "int8", "both"),
        default="both",
        help="Which ONNX weights to download.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional JSON manifest mapping relative file paths to {size, sha256}.",
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    if not _SHA40_RE.match(args.revision):
        parser.error(
            "--revision must be a 40-char lowercase hex commit SHA "
            f"(got {args.revision!r}); branch refs like 'main'/'dev' and "
            "tags are rejected because the profile id must stay reproducible."
        )

    files = _iter_files(args.variant)
    profile_dir = Path(args.output_root) / args.profile_id
    authoritative_specs = _resolve_expected_specs(args.repo, args.revision, args.manifest)

    # Force re-download whenever the (repo, revision) pair changed since the
    # last successful prepare for this profile. Without this, a second run
    # against a different revision would silently keep the old non-empty
    # files (size>0 satisfies _download's skip), and ship weights that don't
    # match the revision the build claims to be pinned to.
    existing = _read_marker(profile_dir)
    revision_changed = bool(
        existing
        and (existing.get("repo") != args.repo or existing.get("revision") != args.revision)
    )
    if revision_changed:
        print(
            f"[embedding-model] profile previously prepared from "
            f"{existing.get('repo')}@{existing.get('revision')}; "
            f"forcing re-download for {args.repo}@{args.revision}",
        )

    # Existing non-empty weights with no .prepared.json marker can't be trusted
    # to match the pin: they may be a developer's runtime-downloaded copy that
    # rode into the Docker build context (.dockerignore no longer excludes
    # data/embedding_models). Otherwise _download would keep them and the marker
    # written below would bless them as the pinned revision, silently packaging
    # the wrong model. Re-fetch instead. CI's prepare step always writes the
    # marker, so the cache-hit path stays fully offline.
    unmarked_existing = existing is None and any(
        (profile_dir / rel).exists() and (profile_dir / rel).stat().st_size > 0
        for rel in files
    )
    if unmarked_existing:
        print(
            "[embedding-model] existing weights present without a .prepared.json "
            f"marker; re-downloading pinned {args.repo}@{args.revision} rather "
            "than trusting unverified files",
        )

    force = args.force or revision_changed or unmarked_existing
    has_checksums_marker = (profile_dir / CHECKSUMS_MARKER).exists()
    cached_specs = {} if force else _read_checksums(profile_dir)
    endpoints = _endpoints()
    recorded_checksums: dict[str, tuple[int, str]] = {}
    for rel in files:
        expected_spec = authoritative_specs.get(rel) or cached_specs.get(rel)
        file_force = force or (has_checksums_marker and expected_spec is None)
        recorded_checksums[rel] = _download(
            rel,
            profile_dir / rel,
            repo=args.repo,
            revision=args.revision,
            endpoints=endpoints,
            force=file_force,
            expected_spec=expected_spec,
        )
    verify_specs = dict(cached_specs)
    verify_specs.update(recorded_checksums)
    verify_specs.update(authoritative_specs)
    _verify(profile_dir, files, expected_specs=verify_specs)
    if revision_changed or existing is None:
        current_files = set(files)
        for stale_rel in _iter_files("both"):
            if stale_rel not in current_files:
                stale_path = profile_dir / stale_rel
                if stale_path.exists() or stale_path.is_symlink():
                    stale_path.unlink()
    existing_checksums = {} if (revision_changed or existing is None) else _read_checksums(profile_dir)
    merged_checksums = {**existing_checksums, **recorded_checksums}
    _write_checksums(profile_dir, merged_checksums)
    _write_marker(profile_dir, args.repo, args.revision)
    print(f"[embedding-model] profile ready: {profile_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
