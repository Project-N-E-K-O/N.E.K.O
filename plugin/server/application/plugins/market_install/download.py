"""Acquire and verify a Market archive for either installation path."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from .source import MarketInstallRequest, _normalize_required_sha256
from .tasks import _TaskCancelled, _TaskError, _raise_if_task_cancel_requested, _set_task_stage


@dataclasses.dataclass(frozen=True)
class _DownloadRoute:
    """How one install fetches a GitHub release: ranked routes, one deadline."""

    candidates: tuple[tuple[str, str], ...]
    # A specified mirror that fails is retried once straight from GitHub.
    direct_fallback: bool
    deadline: float

    def direct_only(self) -> "_DownloadRoute":
        """The same deadline, fetched as one plain download from GitHub."""
        return dataclasses.replace(self, candidates=(), direct_fallback=False)


def _verify_sha256_file(
    path: Path,
    expected_hash: str | None,
) -> Literal["passed", "mismatch"]:
    """Verify sha256 from a downloaded file; raise ValueError on mismatch."""

    raw = _normalize_required_sha256(expected_hash)

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if actual != raw:
        raise ValueError(
            f"SHA256 校验失败\n  期望: {raw}\n  实际: {actual}"
        )
    return "passed"


def _verify_sha256(
    content: bytes,
    expected_hash: str | None,
    task: dict[str, Any],
) -> Literal["passed", "mismatch"]:
    """Verify sha256; raise ValueError on missing, invalid, or mismatch.

    Returns the structured-log status string for ``log_ctx``.
    """

    raw = _normalize_required_sha256(expected_hash)

    _set_task_stage(
        task,
        status="verifying",
        stage="verify",
        progress=0.7,
        message="正在校验文件完整性...",
    )

    actual = hashlib.sha256(content).hexdigest().lower()
    if actual != raw:
        raise ValueError(
            f"SHA256 校验失败\n  期望: {raw}\n  实际: {actual}"
        )
    return "passed"


class _DownloadAttemptError(ValueError):
    """Download failure with a stable category and explicit retry policy."""

    def __init__(
        self, message: str, *, code: str = "download_failed",
        details: dict[str, Any] | None = None, retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details
        self.retryable = retryable


def _download_task_error(exc: Exception) -> _TaskError:
    if isinstance(exc, _DownloadAttemptError):
        return _TaskError(
            code=exc.code, message=str(exc), details=exc.details,
            retryable=exc.retryable,
        )
    return _TaskError(code="download_failed", message=str(exc))


def _retry_from_github_direct(task: dict[str, Any], *, after_hash_mismatch: bool) -> bool:
    """Whether to retry a failed or mismatched download straight from GitHub.

    A routed download is retried once as a plain GitHub download within the
    same deadline: after a hash mismatch always, after a failure only when a
    specified mirror was chosen (auto mode already raced GitHub itself). An
    unrouted download is not a GitHub release and is never retried, nor is
    one whose deadline has passed. A retry switches the task's route to
    GitHub direct.
    """
    route: _DownloadRoute | None = task.get("_download_route")
    if route is None or route.deadline <= time.monotonic():
        return False
    retry = bool(route.candidates) if after_hash_mismatch else route.direct_fallback
    if retry:
        task["_download_route"] = route.direct_only()
    return retry


def _prepare_direct_github_fallback(task: dict[str, Any], message: str) -> None:
    """Reset task progress before retrying a failed proxy via GitHub direct."""

    task["downloaded_bytes"] = 0
    task["total_bytes"] = None
    task["progress"] = 0.1
    task["message"] = message


async def _wait_for_verification_task(verification_task: asyncio.Task[Any]) -> None:
    """Wait for a cancelled verification worker before deleting its file.

    ``asyncio.to_thread`` cancellation leaves the worker thread running.  The
    SHA-256 verifier keeps the package file open, so especially on Windows the
    caller must wait for it to close the handle before unlinking the package.
    """

    while not verification_task.done():
        try:
            await asyncio.shield(verification_task)
        except asyncio.CancelledError:
            # Preserve the original cancellation after the worker has exited;
            # a repeated cancellation must not let cleanup race the file handle.
            continue
        except Exception:
            # The worker is done. Its result is irrelevant because cancellation
            # takes precedence for the request being cleaned up.
            break


def _download_package_result(
    result: Path | tuple[Path, str],
    requested_url: str,
) -> tuple[Path, str]:
    """Normalize a package result, including the URL that supplied its bytes."""

    if isinstance(result, tuple):
        return result
    return result, requested_url


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class MarketDownload:
    """A failed mirror and a mismatched mirror share the same direct retry budget."""

    download_once: Callable[[str, dict[str, Any]], Awaitable[Path]]
    verify_file: Callable[[Path, str], Literal["passed", "mismatch"]]
    cleanup: Callable[[Path], None]
    log_origin: Callable[[str], str]
    logger: Any
    wait_for_verification: Callable[[asyncio.Task[Any]], Awaitable[None]] = _wait_for_verification_task

    async def download(self, url: str, task: dict[str, Any]) -> tuple[Path, str]:
        """Download a package, retrying a failed routed proxy via GitHub direct."""

        try:
            return await self.download_once(url, task), url
        except _DownloadAttemptError as exc:
            if not exc.retryable:
                raise
            if not _retry_from_github_direct(task, after_hash_mismatch=False):
                raise
            self.logger.warning(
                "[market-download] proxy failed; retrying direct GitHub origin={}",
                self.log_origin(url),
            )
            _prepare_direct_github_fallback(
                task,
                "镜像下载失败，正在通过 GitHub 直连重试...",
            )
            return await self.download_once(url, task), url

    async def verify_with_fallback(
        self,
        url: str,
        package_path: Path,
        expected_hash: str,
        task: dict[str, Any],
    ) -> tuple[Path, Literal["passed", "mismatch"]]:
        """Verify a package and retry one routed mismatch via GitHub direct."""

        expected_hash = _normalize_required_sha256(expected_hash)
        verification_task = asyncio.create_task(
            asyncio.to_thread(
                self.verify_file,
                package_path,
                expected_hash,
            )
        )
        try:
            return package_path, await asyncio.shield(verification_task)
        except asyncio.CancelledError:
            await self.wait_for_verification(verification_task)
            self.cleanup(package_path)
            raise
        except ValueError:
            if not _retry_from_github_direct(task, after_hash_mismatch=True):
                raise
            self.cleanup(package_path)
            self.logger.warning(
                "[market-download] package hash mismatch; retrying direct GitHub origin={}",
                self.log_origin(url),
            )
            _prepare_direct_github_fallback(
                task,
                "镜像下载内容校验失败，正在通过 GitHub 直连重试...",
            )
            try:
                direct_path = await self.download_once(url, task)
            except _TaskCancelled:
                raise
            except _DownloadAttemptError:
                raise
            except Exception as exc:
                raise _DownloadAttemptError(str(exc)) from exc
            verification_task = asyncio.create_task(
                asyncio.to_thread(
                    self.verify_file,
                    direct_path,
                    expected_hash,
                )
            )
            try:
                sha_check = await asyncio.shield(verification_task)
            except asyncio.CancelledError:
                await self.wait_for_verification(verification_task)
                self.cleanup(direct_path)
                raise
            except Exception:
                self.cleanup(direct_path)
                raise
            return direct_path, sha_check


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class MarketArchive:
    """Keep the verified file alive through preview, installation and rollback."""

    download: Callable[[str, dict[str, Any]], Awaitable[Path | tuple[Path, str]]]
    verify: Callable[
        [str, Path, str, dict[str, Any]], Awaitable[tuple[Path, Literal["passed", "mismatch"]]]
    ]
    cleanup: Callable[[Path], None]
    bind_release: Callable[[MarketInstallRequest], Awaitable[tuple[MarketInstallRequest, dict[str, Any]]]]
    verify_file: Callable[[Path, str], str]
    wait_for_verification: Callable[[asyncio.Task[Any]], Awaitable[None]] = _wait_for_verification_task
    set_stage: Callable[..., None] = _set_task_stage

    async def recheck(
        self, task: dict[str, Any], payload: MarketInstallRequest, package_path: Path,
    ) -> tuple[MarketInstallRequest, dict[str, Any]]:
        """Rebind after download or user review, before entering a write transaction."""
        _raise_if_task_cancel_requested(task)
        try:
            payload, release = await self.bind_release(payload)
        except _TaskError:
            _raise_if_task_cancel_requested(task)
            raise
        _raise_if_task_cancel_requested(task)
        verification = asyncio.create_task(
            asyncio.to_thread(self.verify_file, package_path, payload.package_sha256)
        )
        try:
            await asyncio.shield(verification)
        except asyncio.CancelledError:
            await self.wait_for_verification(verification)
            raise
        except (OSError, ValueError) as exc:
            _raise_if_task_cancel_requested(task)
            raise _TaskError(
                code="package_hash_mismatch", message="The verified Market archive changed",
            ) from exc
        _raise_if_task_cancel_requested(task)
        return payload, release

    @asynccontextmanager
    async def acquire(
        self, task: dict[str, Any], payload: MarketInstallRequest,
        log_ctx: dict[str, Any], *, message: str,
    ) -> AsyncIterator[Path]:
        self.set_stage(
            task,
            status="downloading",
            stage="download",
            progress=0.1,
            message=message,
        )

        package_path: Path | None = None
        try:
            package_path, effective_package_url = _download_package_result(
                await self.download(payload.package_url, task),
                payload.package_url,
            )
        except _TaskCancelled:
            raise
        except Exception as exc:
            _raise_if_task_cancel_requested(task)
            raise _download_task_error(exc) from exc

        try:
            _raise_if_task_cancel_requested(task)
            try:
                self.set_stage(
                    task,
                    status="verifying",
                    stage="verify",
                    progress=0.7,
                    message="正在校验文件完整性...",
                )
                package_path, sha_check = await self.verify(
                    effective_package_url,
                    package_path,
                    payload.package_sha256,
                    task,
                )
            except _DownloadAttemptError as exc:
                _raise_if_task_cancel_requested(task)
                raise _download_task_error(exc) from exc
            except ValueError as exc:
                _raise_if_task_cancel_requested(task)
                raise _TaskError(code="package_hash_mismatch", message=str(exc)) from exc
            log_ctx["package_sha256_check"] = sha_check
            _raise_if_task_cancel_requested(task)
            yield package_path
        finally:
            self.cleanup(package_path)
