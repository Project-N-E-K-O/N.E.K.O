"""Observe the one Steam item selected for a paired role. Steam owns its files and subscription."""
import asyncio
import logging
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx2 as httpx

from utils import workshop_download
from utils.market_config import get_market_api_url
from utils.workshop_model_entry import declared_entry
from utils.steam_state import ensure_steamworks
from utils.workshop_utils import get_workshop_library_roots, register_workshop_roots_from_items
from steamworks.enums import EItemState
from .bundle import BundleLimits, BundleFile
from .formats import FormatLimits, ModelFormatError, _Resources, _image, _mmd, _vrm, _MMD_IMAGES
from .paths import WorkshopError
from .tasks import _drain_sync

APP_ID = "4099310"
logger = logging.getLogger(__name__)
DOWNLOADING = EItemState.DOWNLOADING | EItemState.DOWNLOAD_PENDING
ENTRY_SUFFIXES = (".model3.json", ".vrm", ".pmx", ".pmd")


@dataclass(frozen=True)
class Install:
    account: int
    folder: Path
    entry: str
    files: dict


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _inventory(folder):
    """Only regular files under this exact item can supply entrypoints or dependencies."""
    files = {}
    count = total = 0
    limits = BundleLimits()

    def fail_walk(error):
        raise error

    try:
        for parent, dirs, names in os.walk(folder, onerror=fail_walk):
            for name in dirs + names:
                path = Path(parent) / name
                info = path.lstat()
                count += 1
                if count > limits.members or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                    logger.warning("Steam model %s: unsupported file type or too many entries at %r", folder.name, name[:256])
                    raise WorkshopError("model_market_steam_invalid_model")
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    if total > limits.unpacked_bytes or info.st_size > limits.resource_bytes:
                        logger.warning("Steam model %s: file size limit exceeded at %r", folder.name, name[:256])
                        raise WorkshopError("model_market_steam_invalid_model")
                    files[path.relative_to(folder).as_posix()] = _stamp(info)
    except OSError as error:
        raise WorkshopError("model_market_steam_changed") from error
    return files


class DirectoryReader:
    """Adapt stable, installed files to the same bounded resource readers used for model bundles."""
    def __init__(self, root, files):
        self.root, self.files = root, files

    def open(self, member):
        relative = member.removeprefix("model/")
        path = self.root / relative
        if relative not in self.files or path.resolve() != path:
            raise WorkshopError("model_market_steam_changed")
        handle = path.open("rb")
        if _stamp(os.fstat(handle.fileno())) != self.files[relative]:
            handle.close()
            raise WorkshopError("model_market_steam_changed")
        return handle


def _entry(folder, files):
    entries = {p for p in files if p.lower().endswith(ENTRY_SUFFIXES)}
    if len(entries) == 1:
        return entries.pop()
    if entries:
        declared = declared_entry(folder, entries)
        if declared:
            return declared
    raise ModelFormatError("ambiguous_model_entry" if entries else "missing_model_entry", ".")


def resolve_install(config, item, account, folder):
    """Resolve against the installed item, including libraries outside the primary Steam library."""
    try:
        folder = Path(folder).resolve(strict=True)
    except OSError as error:
        raise WorkshopError("model_market_steam_changed") from error
    if folder.parent.name != APP_ID or folder.name != item:
        raise WorkshopError("model_market_steam_changed")
    # The static mount uses its first matching library. A duplicate item could serve different bytes.
    primary = config.get_workshop_path() if hasattr(config, "get_workshop_path") else config.workshop_dir
    roots = [primary, *get_workshop_library_roots()]
    if any(root and (Path(root) / item).exists() and (Path(root) / item).resolve() != folder for root in roots):
        raise WorkshopError("model_market_steam_changed")
    files = _inventory(folder)
    try:
        entry = _entry(folder, files)
        # Public format labels are publisher hints. Only the actual entry selects the file validator.
        kind = "live2d" if entry.lower().endswith(".model3.json") else "vrm" if entry.lower().endswith(".vrm") else "mmd"
        if kind == "live2d" and not entry.endswith(".model3.json"):
            # The Live2D loader discovers only this exact suffix on case-sensitive filesystems.
            raise ModelFormatError("invalid_model_structure", entry)
        selected = files if kind == "live2d" else {
            path: info for path, info in files.items()
            if path == entry or (kind == "mmd" and path.lower().endswith(_MMD_IMAGES))
        }
        reader = DirectoryReader(folder, selected)
        bundle = SimpleNamespace(entrypoint=entry, files=[BundleFile(p, info[2], "") for p, info in selected.items()])
        resources = _Resources(bundle, reader, FormatLimits())
        if kind == "live2d":
            # Workshop items also contain cards and tool presets. Only the required Cubism assets gate applying.
            model = resources.json(entry)
            parent = entry.rpartition("/")[0]
            refs = model["FileReferences"]
            moc = resources.dependency(refs["Moc"], base=parent, suffixes=(".moc3",), url_spelling=True)
            textures = refs["Textures"]
            if model.get("Version") != 3 or not isinstance(textures, list) or not textures:
                raise ModelFormatError("invalid_model_structure", entry)
            if resources.prefix(moc, 4) != b"MOC3":
                raise ModelFormatError("invalid_moc_header", moc)
            for texture in textures:
                path = resources.dependency(texture, base=parent, suffixes=(".png", ".jpg", ".jpeg", ".webp"), url_spelling=True)
                _image(resources, path)
        elif kind == "vrm":
            _vrm(resources)
        else:
            _mmd(resources, referenced_only=True)
    except WorkshopError:
        raise
    except ModelFormatError as error:
        # Keep the public error stable. The local log identifies the rejected resource even after unsubscribe.
        logger.warning("Steam model %s: %s (%r)", item, error.code, error.path[:256])
        raise WorkshopError("model_market_steam_invalid_model") from error
    except KeyError as error:
        logger.warning("Steam model %s: missing field %r", item, str(error.args[0])[:256])
        raise WorkshopError("model_market_steam_invalid_model") from error
    except (TypeError, ValueError, OSError, RecursionError) as error:
        logger.warning("Steam model %s: %s while reading model files", item, type(error).__name__)
        raise WorkshopError("model_market_steam_invalid_model") from error
    register_workshop_roots_from_items([{"installedFolder": str(folder)}])
    return Install(account, folder, entry, files), {"model_format": kind, "name": Path(entry).name,
            "url": "/workshop/" + item + "/" + quote(entry, safe="/")}


def _sample(item):
    try:
        sdk = ensure_steamworks()
        if sdk is None or str(sdk.app_id) != APP_ID or not sdk.Users.LoggedOn():
            return None
        account = int(sdk.Users.GetSteamID())
        if account <= 0:
            return None
        state = int(sdk.Workshop.GetItemState(int(item)))
        folder = workshop_download.get_workshop_install_folder(sdk, int(item)) if state & EItemState.INSTALLED else ""
        return sdk, account, state, folder
    except Exception:
        # An SDK read failure is not evidence of an unsubscribe.
        return None


def _ready(state, folder):
    return bool(
        state & EItemState.SUBSCRIBED
        and not state & DOWNLOADING
        and workshop_download.is_workshop_item_install_complete(state, folder)
    )


async def _check_catalog_item(item):
    # Recheck visibility and app membership via the configured Market; the browser supplies only an ID.
    url = get_market_api_url().rstrip("/") + "/api/v1/steam-models/" + item
    # Public Market requests use a direct connection without local service credentials.
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False, proxy=None) as client:
        response = await client.get(url)
        if response.status_code == 404:
            raise WorkshopError("model_market_invalid_selection")
        response.raise_for_status()
        data = response.json()
        if (data.get("app_id") != int(APP_ID) or data.get("source") != "steam_workshop"
                or data.get("publishedfileid") != item or data.get("model_format") not in {"live2d", "vrm", "mmd", "unknown"}):
            raise WorkshopError("model_market_invalid_selection")


async def _wait_for_authorization(config, row):
    """A login refresh can overlap either the Steam poll or the file check."""
    while True:
        try:
            await _drain_sync(lambda: row.check(config))
            return
        except WorkshopError as error:
            if str(error) != "market_auth_pending":
                raise
            await asyncio.sleep(1)


async def observe_selection(config, row):
    item = row.steam_id
    owner = None
    subscribed = False
    next_download = 0
    rejected_download = False
    while True:
        await _wait_for_authorization(config, row)
        sample = await _drain_sync(lambda: _sample(item))
        if sample is None:
            row.phase = "waiting_steam"
        else:
            sdk, account, state, folder = sample
            if owner is not None and account != owner:
                raise WorkshopError("model_market_steam_changed")
            owner = account
            if not state & EItemState.SUBSCRIBED:
                if subscribed:
                    raise WorkshopError("model_market_steam_unsubscribed")
                row.phase = "waiting_subscription"
            else:
                subscribed = True
                if _ready(state, folder):
                    install, result = await _drain_sync(lambda: resolve_install(config, item, account, folder))
                    await _wait_for_authorization(config, row)
                    row.steam_install, row.result, row.phase = install, result, "installed"
                    return
                row.phase = "downloading"
                if state & DOWNLOADING:
                    rejected_download = False
                if not state & DOWNLOADING and time.monotonic() >= next_download:
                    accepted = await _drain_sync(lambda: workshop_download.request_workshop_item_download(
                        sdk, int(item), state, folder, high_priority=True
                    ))
                    # A single queued/SDK race can reject the request. Report failure after a second rejection.
                    if not accepted and rejected_download:
                        raise WorkshopError("model_market_steam_download_failed")
                    rejected_download = not accepted
                    next_download = time.monotonic() + 15
        await asyncio.sleep(1)


def verify_install(row):
    """Called inside the character-save guard. Recheck Steam identity, subscription and all file versions."""
    original = row.steam_install
    sample = _sample(row.steam_id)
    if original is None or sample is None:
        raise WorkshopError("model_market_steam_changed")
    _, account, state, folder = sample
    if not state & EItemState.SUBSCRIBED:
        raise WorkshopError("model_market_steam_unsubscribed")
    if (account != original.account or not _ready(state, folder) or Path(folder).resolve() != original.folder
            or _inventory(original.folder) != original.files):
        raise WorkshopError("model_market_steam_changed")
