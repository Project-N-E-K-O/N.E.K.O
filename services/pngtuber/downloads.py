"""Optional PNGTuber downloads from a shipped, pinned release catalog.

No client-supplied URLs or archives are accepted. Installs reuse the validated,
transactional PNGTuber unpacker and never change a character's active model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import threading
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from utils.http import PROXY_ENV_LOCK

from .publish import publication_lock
from .packages import _archive_parts, _safe_relative_path, unpack_private_model

logger = logging.getLogger(__name__)

_ACTIVE = {"downloading", "verifying", "installing", "cancelling"}
_DOWNLOAD_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}


class _DownloadProxyHandler(urllib.request.ProxyHandler):
    def __init__(self):
        # The manager outlives proxy mode changes. Resolve each HTTPS hop on use.
        super().__init__({})

    def https_open(self, req):
        with PROXY_ENV_LOCK:
            proxies = urllib.request.getproxies()
            if any(host.strip() == "*" for host in proxies.get("no", "").split(",")):
                return None

            # The launcher adds loopback NO_PROXY entries. Even by themselves
            # these suppress both system proxy discovery and OS bypass rules.
            if proxies.keys() == {"no"}:
                for source in ("registry", "macosx_sysconf"):
                    lookup = getattr(urllib.request, f"getproxies_{source}", None)
                    bypass = getattr(urllib.request, f"proxy_bypass_{source}", None)
                    if lookup and bypass:
                        if bypass(req.host):
                            return None
                        proxies = lookup()
                        break

            # urllib still applies NO_PROXY for the current host, including redirects.
            if proxy := proxies.get("https"):
                return self.proxy_open(req, proxy, "https")
            return None


class _SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.hostname not in _DOWNLOAD_HOSTS:
            raise ValueError("Untrusted resource download redirect")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            # The next hop may go direct or use a different proxy. Let its
            # proxy handler supply any required authentication independently.
            redirected.remove_header("Proxy-authorization")
        return redirected


class DownloadCancelled(Exception):
    pass


class DownloadBusy(Exception):
    """A different optional model download already owns this manager."""


def _download_parts(package):
    parts = _archive_parts(package)
    if any(type(p.get("archive_size")) is not int or p["archive_size"] <= 0 for p in parts):
        raise ValueError("Optional model archives require a positive archive_size")
    return parts


class PNGTuberDownloads:
    def __init__(self, catalog: Path, output_root: Path, *, open_url=None, builtin_root=None):
        self.catalog = catalog
        self.output_root = output_root
        self.builtin_root = builtin_root
        self._open_url = open_url or build_opener(_DownloadProxyHandler(), _SafeRedirect()).open
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._cancel: dict[str, threading.Event] = {}

    def entries(self):
        if not self.catalog.is_file():
            return []
        data = json.loads(self.catalog.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("models"), list):
            raise ValueError("Invalid optional model catalog")
        return data["models"]

    def entry(self, model_id):
        for row in self.entries():
            if row["id"] == model_id:
                return row
        raise ValueError("Unknown optional PNGTuber model")

    @staticmethod
    def installation_folder(row):
        package = row["package"]
        folder, checksum = package.get("folder"), package.get("archive_sha256")
        if not isinstance(folder, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", folder):
            raise ValueError("Invalid optional model folder")
        if not isinstance(checksum, str) or not re.fullmatch(
            r"[A-Fa-f0-9]{64}", checksum
        ):
            raise ValueError("Invalid optional model version checksum")
        # New versions never replace paths still being read by the current renderer.
        return folder + "-" + checksum.lower()[:16]

    @staticmethod
    def _installation_hash(directory, expected_hash):
        # Unpacking already validates every frame before committing this marker.
        # Polling must remain independent of animation length, even on a cold process.
        try:
            marker = directory / ".builtin-pack-sha256"
            if marker.stat().st_size > 128:
                return None
            installed_hash = marker.read_text(encoding="utf-8").strip().lower()
            config_path = directory / "model.json"
            if installed_hash != expected_hash.lower() or config_path.stat().st_size > 1024 * 1024:
                return None
            model = json.loads(config_path.read_text(encoding="utf-8"))
            config = model.get("pngtuber") if isinstance(model, dict) else None
            if not isinstance(config, dict) or model.get("model_type") != "pngtuber":
                return None
            metadata = config.get("layered_metadata") or config.get("metadata")
            names = [metadata, *(value for key, value in config.items() if key.endswith("_image") and value)]
            for name in names:
                relative = _safe_relative_path(name) if isinstance(name, str) else None
                if relative is None:
                    return None
                path = directory / relative.as_posix()
                path.resolve().relative_to(directory.resolve())
                if not path.is_file() or path.stat().st_size == 0:
                    return None
            return installed_hash
        except (FileNotFoundError, UnicodeError, ValueError, TypeError):
            return None

    def has_valid_user_installation(self, row):
        return self._installation_hash(
            self.output_root / self.installation_folder(row), row["package"]["archive_sha256"]
        ) is not None

    def status(self, model_id):
        row = self.entry(model_id)
        with self._lock:
            job = dict(self._jobs.get(model_id, {}))
        installed_folder = self.installation_folder(row)
        installed_hash = self._installation_hash(
            self.output_root / installed_folder, row["package"]["archive_sha256"]
        )
        # A completed user download is invalid even if a builtin fallback exists.
        if job.get("state") == "complete" and installed_hash is None:
            job = {}
        location = "user"
        if installed_hash is None and self.builtin_root is not None:
            legacy = self.builtin_root / row["package"]["folder"]
            legacy_hash = self._installation_hash(legacy, row["package"]["archive_sha256"])
            if legacy_hash is not None:
                installed_hash = legacy_hash
                installed_folder = row["package"]["folder"]
                location = "builtin"
        return {
            "id": model_id,
            "name": row["name"],
            "version": row["version"],
            "installed_folder": installed_folder,
            "folder": row["package"]["folder"],
            "installed_location": location,
            "published": row.get("published") is True,
            "download_size": sum(
                p["archive_size"] for p in _download_parts(row["package"])
            ),
            "installed": installed_hash is not None,
            "state": "idle",
            "received": 0,
            **job,
        }

    def start(self, model_id):
        row = self.entry(model_id)
        if row.get("published") is not True:
            raise ValueError("Optional model release has not been published yet")
        # Validate before starting the thread and before touching the network.
        self._release_url(row)
        parts = _download_parts(row["package"])
        total = sum(p["archive_size"] for p in parts)
        with self._lock:
            if self._jobs.get(model_id, {}).get("state") in _ACTIVE:
                return False
            if any(job.get("state") in _ACTIVE for job in self._jobs.values()):
                raise DownloadBusy("Another optional model download is active; retry when it finishes")
            event = threading.Event()
            self._cancel[model_id] = event
            self._jobs[model_id] = {
                "state": "downloading",
                "received": 0,
                "total": total,
                "error": None,
            }
        try:
            threading.Thread(target=self._download_worker, args=(row, event), daemon=True).start()
        except RuntimeError as error:
            with self._lock:
                if self._cancel.get(model_id) is event:
                    self._jobs[model_id].update(state="failed", error=str(error))
                    self._cancel.pop(model_id, None)
            raise OSError("Unable to start optional PNGTuber download worker") from error
        return True

    def cancel(self, model_id):
        self.entry(model_id)
        with self._lock:
            job = self._jobs.get(model_id, {})
            if job.get("state") == "installing":
                return False
            if job.get("state") not in {"downloading", "verifying", "cancelling"}:
                # Cancellation is idempotent once there is no active download.
                return True
            job["state"] = "cancelling"
            self._cancel[model_id].set()
            return True

    @staticmethod
    def _release_url(row):
        base = row["release_url"].rstrip("/")
        parsed = urlsplit(base)
        pieces = parsed.path.strip("/").split("/")
        if (
            parsed.scheme != "https"
            or parsed.netloc != "github.com"
            or parsed.query
            or parsed.fragment
            or len(pieces) != 5
            or pieces[2:4] != ["releases", "download"]
            or pieces[4] == "latest"
            or any(p in {"", ".", ".."} for p in pieces)
        ):
            raise ValueError("Expected a pinned GitHub Release URL")
        return base

    def _update(self, model_id, **values):
        with self._lock:
            self._jobs[model_id].update(values)

    def _cache_root(self):
        root = self.output_root.parent.resolve() / ".pngtuber-downloads"
        if root.is_symlink():
            raise ValueError("Unsafe PNGTuber download cache")
        root.mkdir(parents=True, exist_ok=True)
        if root.resolve() != root.absolute():
            raise ValueError("Unsafe PNGTuber download cache")
        return root

    def _download_worker(self, row, event):
        try:
            # Hold the same OS lock for cleanup and the whole download. Another
            # process/manager must never mistake an active cache for crash debris.
            with publication_lock(self.output_root.parent, "optional-download", timeout=0):
                parent = self._cache_root().resolve()
                for stale in parent.glob("job-*"):
                    if not re.fullmatch(r"job-[0-9a-f]{32}", stale.name):
                        continue
                    if stale.is_symlink() or not stale.is_dir():
                        continue
                    # Also reject Windows junctions and paths outside this root.
                    if stale.resolve() != stale.absolute():
                        continue
                    stale.resolve().relative_to(parent)
                    try:
                        record = json.loads((stale / "owner.json").read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if record != {"owner": "neko-pngtuber-download", "version": 1, "job": stale.name[4:]}:
                        continue
                    try:
                        shutil.rmtree(stale)
                    except OSError:
                        logger.warning("Unable to remove stale PNGTuber download cache %s", stale, exc_info=True)
                outcome = self._download(row, event)
            self._update(row["id"], **outcome)
        except TimeoutError:
            self._update(row["id"], state="failed", error="Another optional model download is active; retry when it finishes", error_code="download_busy")
        except Exception as error:
            self._update(row["id"], state="failed", error=str(error))

    def _download(self, row, event):
        model_id = row["id"]
        package = dict(row["package"], folder=self.installation_folder(row))
        temporary = None
        outcome = {"state": "complete"}
        try:
            parts = _download_parts(package)
            base = self._release_url(row)
            self.output_root.mkdir(parents=True, exist_ok=True)
            required = (
                sum(p["archive_size"] for p in parts)
                + package["unpacked_size"]
                + 32 * 1024 * 1024
            )
            if shutil.disk_usage(self.output_root).free < required:
                raise ValueError(
                    "Not enough disk space to download and safely install this model"
                )
            job_id = uuid.uuid4().hex
            temporary = self._cache_root() / ("job-" + job_id)
            temporary.mkdir()
            (temporary / "owner.json").write_text(json.dumps({"owner": "neko-pngtuber-download", "version": 1, "job": job_id}), encoding="utf-8")
            received = 0
            for part in parts:
                if event.is_set():
                    raise DownloadCancelled()
                digest, count = hashlib.sha256(), 0
                request = Request(
                    base + "/" + part["archive"],
                    headers={
                        "User-Agent": "NEKO-PNGTuber",
                        "Accept-Encoding": "identity",
                    },
                )
                with (
                    self._open_url(request, timeout=20) as response,
                    (temporary / part["archive"]).open("wb") as target,
                ):
                    read_chunk = getattr(response, "read1", response.read)
                    while True:
                        if event.is_set():
                            raise DownloadCancelled()
                        chunk = read_chunk(256 * 1024)
                        if event.is_set():
                            raise DownloadCancelled()
                        if not chunk:
                            break
                        count += len(chunk)
                        if count > part["archive_size"]:
                            raise ValueError(
                                "Resource archive exceeds its declared size"
                            )
                        target.write(chunk)
                        digest.update(chunk)
                        received += len(chunk)
                        self._update(model_id, received=received)
                if (
                    count != part["archive_size"]
                    or digest.hexdigest() != part["archive_sha256"]
                ):
                    raise ValueError("Resource archive checksum or size mismatch")
            self._update(model_id, state="verifying")
            # Cancellation and entering the atomic install stage share one lock.
            with self._lock:
                if event.is_set():
                    raise DownloadCancelled()
                self._jobs[model_id]["state"] = "installing"
            unpack_private_model(package, temporary, self.output_root)
        except DownloadCancelled:
            outcome = {"state": "cancelled", "error": None}
        except Exception as error:
            # cancel() cannot accept a new cancellation after the atomic install starts.
            outcome = {"state": "cancelled", "error": None} if event.is_set() else {"state": "failed", "error": str(error)}
        finally:
            if temporary is not None:
                shutil.rmtree(temporary, ignore_errors=True)
        return outcome
