"""Independent Live2D bindings. Resource installation precedes renderer-confirmed selection."""

from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from filelock import AsyncFileLock, Timeout

from services.chat_sync import host
from services.chat_sync.model_protocol import canonical, encode, web_url
from services.chat_sync.model_package import install_model, package_model
from services.chat_sync.writer import store_connection


class _PrivateModelLogFilter(logging.Filter):
    def filter(self, record):
        return "x-oss-signature=" not in record.getMessage()


class _ModelSelectionChanged(Exception):
    pass


class ModelStore:
    def __init__(self, path):
        self.path = Path(path)
        with closing(store_connection(path)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS model_state(domain TEXT PRIMARY KEY,state TEXT NOT NULL)")

    def get(self, domain):
        with closing(store_connection(self.path)) as conn:
            row = conn.execute("SELECT state FROM model_state WHERE domain=?", (domain,)).fetchone()
            return json.loads(row[0]) if row else None

    def put(self, domain, state):
        with closing(store_connection(self.path)) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO model_state VALUES (?,?)", (domain, canonical(state).decode()))


class DesktopModelAdapter:
    def __init__(self, config):
        self.config = config

    async def read(self, uid):
        from utils.config_manager import get_reserved
        from utils.config_manager.reserved_schema import get_character_uid
        data = await self.config.aload_characters()
        for name, raw in data.get("猫娘", {}).items():
            if isinstance(raw, dict) and get_character_uid(raw) == uid:
                kind = get_reserved(raw, "avatar", "model_type", default="live2d")
                path = get_reserved(raw, "avatar", "live2d", "model_path", default="") if kind == "live2d" else ""
                selection = canonical([kind, path]).decode()
                return {"name": name, "kind": kind, "path": path, "selection": selection}
        raise ValueError("chat_sync_character_not_found")

    def source(self, path):
        return host.resolve_model_file(path, self.config)

    async def apply(self, uid, expected, path, commit):
        from utils.character_memory import character_config_mutation_lock
        from utils.config_manager import set_reserved
        from utils.config_manager.reserved_schema import get_character_uid
        async with character_config_mutation_lock:
            current = await self.read(uid)
            if current["selection"] != expected:
                return False
            data = await self.config.aload_characters()
            raw = data.get("猫娘", {}).get(current["name"])
            if not isinstance(raw, dict) or get_character_uid(raw) != uid:
                return False
            set_reserved(raw, "avatar", "model_type", "live2d")
            set_reserved(raw, "avatar", "live2d", "model_path", path)
            set_reserved(raw, "avatar", "asset_source", "local_imported")
            set_reserved(raw, "avatar", "asset_source_id", "")
            await commit(self.config.save_characters, data)
        await host.get_init_one_catgirl()(current["name"], is_new=False)
        return True


class DesktopModelSync:
    def __init__(self, runtime, path):
        self.runtime, self.store, self.adapter = runtime, ModelStore(path), None
        self.lock = asyncio.Lock()
        self.cache_lock = AsyncFileLock(str(self.store.path.parent / 'model-cache.lock'))
        self._cleanup_needed = True
        for name in ("httpx2", "httpx"):
            logger = logging.getLogger(name)
            if not any(isinstance(item, _PrivateModelLogFilter) for item in logger.filters):
                logger.addFilter(_PrivateModelLogFilter())

    async def _head(self, domain, request, *, metadata_only=False):
        path = f"/v1/chat-sync/characters/{domain.character_uid}/model-binding"
        value = await request("GET", path + ('?metadataOnly=true' if metadata_only else ''), None)
        if (not isinstance(value, dict) or value.get("ownerId") != domain.owner_id
                or value.get("characterSyncId") != domain.character_uid or type(value.get("revision")) is not int or value["revision"] < 0):
            raise ValueError("invalid_model_response")
        if metadata_only and 'record' not in value:
            digest = value.get('recordHash')
            if (value['revision'] == 0 and digest is not None
                    or value['revision'] > 0 and (not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest))):
                raise ValueError('invalid_model_response')
            return value
        record = value.get("record")
        if record is None:
            if value["revision"] != 0 or value.get("recordHash") is not None:
                raise ValueError("invalid_model_response")
        elif value["revision"] <= 0 or hashlib.sha256(encode(record)).hexdigest() != value.get("recordHash"):
            raise ValueError("invalid_model_response")
        return value

    async def _supersede_pending(self, domain, request, commit, state):
        pending = state["pending"]
        confirmed = False
        latest = await self._head(domain, request)
        if latest["revision"] < max(state["revision"], state.get("seen_revision", 0)):
            raise ValueError("invalid_model_response")
        state["seen_revision"] = latest["revision"]
        if latest["revision"] > pending["baseRevision"]:
            # A lost acknowledgement may already have committed this pending record.
            # Any other cloud advance retains the existing explicit conflict policy.
            if (latest["revision"] == pending["baseRevision"] + 1
                    and latest["recordHash"] == hashlib.sha256(encode(pending["record"])).hexdigest()):
                state.update(revision=latest["revision"], selection=pending["selection"], remote=latest["record"])
                confirmed = True
            else:
                state["conflict"] = latest
        state.pop("pending")
        await commit(self.store.put, domain.key(), state)
        if confirmed:
            await self._cleanup_uploaded_package(pending['record'], commit)
        if not state.get("conflict"):
            await commit(self.runtime.scheduler.retry_model, domain.key())

    async def _cleanup_uploaded_package(self, record, commit):
        model = record.get('model') if record else None
        resource_id = model['package']['resource'].get('resourceId') if model else None
        if not isinstance(resource_id, str) or not re.fullmatch(r'[0-9a-f]{32}', resource_id):
            return

        def remove():
            try:
                directory = self.store.path.parent / 'model-packages'
                path = directory / (resource_id + '.zip')
                if directory.is_symlink() or path.is_symlink() or not path.is_file():
                    return
                with closing(store_connection(self.store.path)) as connection:
                    for row in connection.execute('SELECT state FROM model_state'):
                        pending = json.loads(row[0]).get('pending')
                        file = pending.get('file') if pending else None
                        if file and Path(file['path']).resolve() == path.resolve():
                            return
                path.unlink(missing_ok=True)
            except (OSError, ValueError, sqlite3.Error):
                # Optional file cleanup must not enter the writer's failed-mutation path.
                logging.getLogger(__name__).warning('chat_sync_model_upload_cache_cleanup_retry')

        try:
            # Only generated upload archives with a durable cloud receipt are expendable.
            await commit(remove)
        except (OSError, ValueError, sqlite3.Error):
            logging.getLogger(__name__).warning('chat_sync_model_upload_cache_cleanup_retry')

    async def step(self, uid, *, manual=False, automatic_only=False):
        from services.chat_sync.runtime import AutomaticRoleInactive
        try:
            await self._step(uid, manual=manual, automatic_only=automatic_only)
        except AutomaticRoleInactive:
            raise
        except Exception as exc:
            # Automatic checks accept missing endpoints on legacy services.
            # Preserve existing work without creating a new retry failure.
            if automatic_only and getattr(exc, "status_code", None) == 404:
                raise
            # Persist a safe retry affordance without exposing signed URLs or provider errors.
            async with self.lock:
                try:
                    domain, _, commit = await self.runtime._bound_transport(uid)
                    state = await asyncio.to_thread(self.store.get, domain.key())
                    if state:
                        state["error"] = True
                        await commit(self.store.put, domain.key(), state)
                except Exception:
                    pass
            raise
        finally:
            await asyncio.to_thread(self.cleanup_cache)

    def cleanup_cache(self, *, force=False):
        if force:
            self._cleanup_needed = True
        if not self._cleanup_needed or self.runtime._closing:
            return
        from services.chat_sync.model_cache import collect_model_cache
        try:
            if collect_model_cache(self):
                self._cleanup_needed = False
        except Timeout:
            # An active download/installation will collect after releasing its lease.
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error):
            logging.getLogger(__name__).warning('chat_sync_model_cache_cleanup_retry')

    async def _step(self, uid, *, manual=False, automatic_only=False):
        if self.adapter is None:
            return
        async with self.lock, self.cache_lock:
            runtime, adapter = self.runtime, self.adapter
            authenticated = await runtime._session()
            domain, request, commit = await runtime._bound_transport(uid, authenticated=authenticated, automatic_only=automatic_only)
            binding = await asyncio.to_thread(runtime.state.binding, uid)
            async def guard():
                await runtime._guard(binding, authenticated[1])
                if automatic_only:
                    await runtime._require_automatic_character(uid)
            caps = await request("GET", "/v1/chat-sync/models/capabilities", None)
            if caps.get("schemaVersion") != 1 or caps.get("modelBinding") != 1:
                return
            current = await adapter.read(uid)
            key = domain.key()
            state = await asyncio.to_thread(self.store.get, key)
            minimum = max(state['revision'], state.get('seen_revision', 0)) if state else 0
            if (state and state['revision'] > 0 and state.get('remote') and state['selection'] == current['selection']
                    and not any(state.get(field) for field in ('pending', 'candidate', 'conflict'))):
                metadata = await self._head(domain, request, metadata_only=True)
                if metadata['revision'] < minimum:
                    raise ValueError('invalid_model_response')
                if metadata['revision'] > minimum:
                    state['seen_revision'] = metadata['revision']
                    await commit(self.store.put, key, state)
                minimum = metadata['revision']
                if metadata['revision'] == state['revision']:
                    if metadata['recordHash'] != hashlib.sha256(encode(state['remote'])).hexdigest():
                        raise ValueError('invalid_model_response')
                    if state.pop('error', False):
                        await commit(self.store.put, key, state)
                    await self._cleanup_uploaded_package(state['remote'], commit)
                    return
            head = await self._head(domain, request)
            if head['revision'] < minimum:
                raise ValueError('invalid_model_response')
            had_state = state is not None
            if state is None:
                state = {"revision": 0, "selection": current["selection"] if head["record"] else "", 'seen_revision': head['revision']}
                await commit(self.store.put, key, state)
            if state['revision'] > 0 and state.get('remote'):
                await self._cleanup_uploaded_package(state['remote'], commit)
            if head["revision"] < max(state["revision"], state.get("seen_revision", 0)):
                raise ValueError("invalid_model_response")
            checkpoint_changed = state.pop('error', False)
            if head['revision'] > max(state['revision'], state.get('seen_revision', 0)):
                state['seen_revision'] = head['revision']
                checkpoint_changed = True
            if checkpoint_changed:
                await commit(self.store.put, key, state)
            state["seen_revision"] = head["revision"]
            if state.get("conflict"):
                return
            candidate = state.get("candidate")
            if candidate and candidate["revision"] == head["revision"]:
                if encode(candidate["record"]) != encode(head["record"]):
                    raise ValueError("invalid_model_response")
                if current["selection"] == canonical(["live2d", candidate["path"]]).decode():
                    state.update(revision=head["revision"], selection=current["selection"], remote=head["record"])
                    state.pop("candidate", None); state.pop("failed", None)
                    await commit(self.store.put, key, state)
                    return
            if candidate and candidate["revision"] == head["revision"] and candidate["expected"] == current["selection"]:
                return
            dirty = state["selection"] != current["selection"]
            if dirty or head['revision'] != state['revision'] or state.get('pending') or state.get('candidate'):
                self._cleanup_needed = True
            if head["revision"] > state["revision"] and dirty and (state["revision"] > 0 or had_state) and not state.get("pending"):
                state["conflict"] = head
                await commit(self.store.put, key, state)
                return
            if dirty and not state.get("pending") and not (head["revision"] > state["revision"] == 0):
                if current["kind"] != "live2d":
                    state["selection"] = current["selection"]
                    await commit(self.store.put, key, state)
                    return
                if current["path"]:
                    if not caps.get("resources"):
                        return
                    source = await asyncio.to_thread(adapter.source, current["path"])
                    if source is None:
                        raise ValueError("cloud_model_source_unavailable")
                    record, file = await asyncio.to_thread(package_model, source, self.store.path.parent / "model-packages")
                else:
                    record, file = {"schemaVersion": 1, "model": None}, None
                if (await adapter.read(uid))["selection"] != current["selection"]:
                    return
                state["pending"] = {"operationId": uuid4().hex, "baseRevision": state["revision"], "record": record,
                                    "selection": current["selection"], "file": file}
                state.pop("candidate", None)
                await commit(self.store.put, key, state)
            pending = state.get("pending")
            if pending:
                async def pending_guard():
                    await guard()
                    if (await adapter.read(uid))["selection"] != pending["selection"]:
                        raise _ModelSelectionChanged()
                try:
                    await pending_guard()
                    if pending["file"] and not pending.get("uploaded"):
                        await self.upload_file(request, f"/v1/chat-sync/characters/{uid}", pending["file"], guard=pending_guard)
                        pending["uploaded"] = True
                        await commit(self.store.put, key, state)
                    envelope = {field: pending[field] for field in ("operationId", "baseRevision", "record")}
                    await pending_guard()
                    receipt = await request("PUT", f"/v1/chat-sync/characters/{uid}/model-binding", canonical(envelope))
                except _ModelSelectionChanged:
                    await self._supersede_pending(domain, request, commit, state)
                    return
                except ValueError as exc:
                    if getattr(exc, 'media_resource_missing', False) and pending.get('file'):
                        pending['uploaded'] = False
                        await commit(self.store.put, key, state)
                        return
                    if getattr(exc, "status_code", None) == 409:
                        latest = await self._head(domain, request)
                        if latest["revision"] > pending["baseRevision"]:
                            state["conflict"] = latest
                            state["seen_revision"] = max(state.get("seen_revision", 0), latest["revision"])
                            await commit(self.store.put, key, state)
                            return
                    raise
                if (receipt.get("ownerId") != domain.owner_id or receipt.get("characterSyncId") != uid
                        or receipt.get("operationId") != pending["operationId"] or receipt.get("revision") != pending["baseRevision"] + 1
                        or receipt.get("recordHash") != hashlib.sha256(encode(pending["record"])).hexdigest()):
                    raise ValueError("invalid_model_response")
                state.update(revision=receipt["revision"], selection=pending["selection"], remote=pending["record"])
                state.pop("pending")
                await commit(self.store.put, key, state)
                await self._cleanup_uploaded_package(pending['record'], commit)
                if (await adapter.read(uid))["selection"] != pending["selection"]:
                    await commit(runtime.scheduler.retry_model, key)
                return
            if head["revision"] > state["revision"] and head["record"] and state.get("failed") != head["revision"]:
                record = head["record"]
                if record["model"] is None:
                    from config.character_defaults import DEFAULT_LIVE2D_MODEL_PATH
                    path = "/static/" + DEFAULT_LIVE2D_MODEL_PATH
                else:
                    model = record["model"]
                    archive = await self.download(domain, request, model["package"], guard)
                    destination = Path(adapter.config.live2d_dir) / "cloud-sync"
                    installed = await asyncio.to_thread(install_model, archive, record, destination)
                    readable = getattr(adapter.config, "readable_live2d_dir", None)
                    prefix = "/user_live2d_local" if readable and Path(readable).resolve() != Path(adapter.config.live2d_dir).resolve() else "/user_live2d"
                    path = prefix + "/cloud-sync/" + installed.relative_to(destination).as_posix()
                latest = await self._head(domain, request)
                if latest['revision'] < max(state['revision'], state.get('seen_revision', 0)):
                    raise ValueError('invalid_model_response')
                if latest['revision'] != head['revision']:
                    state['seen_revision'] = max(state.get('seen_revision', 0), latest['revision'])
                    await commit(self.store.put, key, state)
                    return
                if encode(latest['record']) != encode(head['record']):
                    raise ValueError('invalid_model_response')
                state["candidate"] = {"token": uuid4().hex, "revision": head["revision"], "record": record,
                                      "expected": current["selection"], "path": path}
                await commit(self.store.put, key, state)
                if runtime.history_changed:
                    await runtime.history_changed(uid)

    async def download(self, domain, request, package, guard):
        import httpx2 as httpx
        target = self.store.path.parent / "model-packages" / (package["sha256"] + ".zip")
        if target.is_file() and target.stat().st_size == package["size"]:
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == package["sha256"]:
                    return target
        resource = package["resource"]
        if "url" in resource:
            url = web_url(resource["url"])
        else:
            response = await request("GET", f"/v1/chat-sync/characters/{domain.character_uid}/resources/{resource['resourceId']}/download", None)
            if (response.get("resourceId") != resource["resourceId"] or response.get("size") != package["size"]
                    or response.get("sha256") != package["sha256"] or response.get("contentType") != "application/zip"):
                raise ValueError("invalid_model_response")
            url = web_url(response["download"]["url"])
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix("." + uuid4().hex + ".part")
        digest, count = hashlib.sha256(), 0
        try:
            try:
                async with httpx.AsyncClient(follow_redirects=False, timeout=60) as client:
                    async with client.stream("GET", url) as response:
                        if response.status_code != 200:
                            raise OSError("cloud_model_download_unavailable")
                        with part.open("xb") as output:
                            async for chunk in response.aiter_raw():
                                await guard()
                                count += len(chunk)
                                if count > package["size"]:
                                    raise ValueError("invalid_cloud_model_hash")
                                digest.update(chunk)
                                output.write(chunk)
            except httpx.HTTPError:
                raise ValueError("chat_sync_network_unavailable") from None
            if count != package["size"] or digest.hexdigest() != package["sha256"]:
                raise ValueError("invalid_cloud_model_hash")
            await guard()
            part.replace(target)
            return target
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def has_unresolved_failure(state):
        """A newer confirmed revision supersedes an earlier renderer failure."""
        failed = state.get("failed")
        return bool(state.get("error") or (failed and failed >= state.get("revision", 0)))

    async def status(self, uid):
        runtime = self.runtime
        binding = await asyncio.to_thread(runtime.state.binding, uid)
        if not binding or not binding["enabled"] or self.adapter is None:
            return {}
        from services.chat_sync.ledger import ChatDomain
        state = await asyncio.to_thread(self.store.get, ChatDomain(binding["owner_id"], uid).key())
        if not state:
            return {}
        progress = {'pending': True} if state.get('pending') else {}
        current = await self.adapter.read(uid)
        candidate = state.get("candidate")
        if candidate and candidate["expected"] == current["selection"]:
            return {**progress, "candidate": {"token": candidate["token"], "path": candidate["path"], "name": current["name"]}}
        return {**progress, "conflict": bool(state.get("conflict")), "failed": self.has_unresolved_failure(state)}

    async def finish(self, uid, token, loaded):
        try:
            return await self._finish(uid, token, loaded)
        finally:
            self._cleanup_needed = True
            await asyncio.to_thread(self.cleanup_cache)

    async def _finish(self, uid, token, loaded):
        async with self.lock, self.cache_lock:
            domain, request, commit = await self.runtime._bound_transport(uid)
            state = await asyncio.to_thread(self.store.get, domain.key())
            candidate = state.get("candidate") if state else None
            if not candidate or candidate["token"] != token or self.adapter is None:
                return False
            if not loaded:
                state["failed"] = candidate["revision"]
                state.pop("candidate")
                await commit(self.store.put, domain.key(), state)
                return False
            latest = await self._head(domain, request)
            if latest['revision'] < max(state['revision'], state.get('seen_revision', 0)):
                raise ValueError('invalid_model_response')
            if latest['revision'] != candidate['revision']:
                state['seen_revision'] = max(state.get('seen_revision', 0), latest['revision'])
                state.pop('candidate')
                await commit(self.store.put, domain.key(), state)
                return False
            if encode(latest['record']) != encode(candidate['record']):
                raise ValueError('invalid_model_response')
            if not await self.adapter.apply(uid, candidate["expected"], candidate["path"], commit):
                return False
            state.update(revision=candidate["revision"], selection=canonical(["live2d", candidate["path"]]).decode(), remote=candidate["record"])
            state.pop("candidate"); state.pop("failed", None)
            await commit(self.store.put, domain.key(), state)
            return True

    async def resolve(self, uid, action):
        async with self.lock, self.cache_lock:
            domain, _, commit = await self.runtime._bound_transport(uid)
            state = await asyncio.to_thread(self.store.get, domain.key())
            if not state or self.adapter is None:
                return
            if action == "retry":
                state.pop("failed", None)
                state.pop("error", None)
            elif state.get("conflict"):
                remote = state.pop("conflict")
                state.pop("pending", None); state.pop("candidate", None)
                state["revision"] = remote["revision"] if action == "local" else remote["revision"] - 1
                if action == 'local':
                    state['remote'] = remote['record']
                else:
                    state.pop('failed', None)
                state["selection"] = "" if action == "local" else (await self.adapter.read(uid))["selection"]
            await commit(self.store.put, domain.key(), state)
            await commit(self.runtime.scheduler.retry_model, domain.key())
            self._cleanup_needed = True

    async def upload_file(self, request, base, file, guard=None):
        import httpx2 as httpx
        metadata = {key: file[key] for key in ("resourceId", "purpose", "size", "sha256", "contentType")}
        if metadata["purpose"] != "model" or metadata["contentType"] != "application/zip":
            raise ValueError("invalid_model_resource")
        if guard:
            await guard()
        result = await request("POST", base + "/resources", canonical(metadata))
        if result.get("resourceId") != file["resourceId"] or type(result.get("ready")) is not bool:
            raise ValueError("invalid_cloud_model_response")
        if guard:
            await guard()
        if result["ready"]:
            return
        signed = result["upload"]
        if not web_url(signed["url"]).startswith("https://") or signed["method"] != "PUT" or any(
                key.lower() not in {"content-type", "content-length"} for key in signed["headers"]):
            raise ValueError("invalid_cloud_model_response")
        with await asyncio.to_thread(Path(file["path"]).open, "rb") as stream:
            size = await asyncio.to_thread(stream.seek, 0, 2)
            await asyncio.to_thread(stream.seek, 0)
            digest = await asyncio.to_thread(hashlib.file_digest, stream, "sha256")
            if size != file["size"] or digest.hexdigest() != file["sha256"]:
                raise ValueError("invalid_cloud_model_resource")
            await asyncio.to_thread(stream.seek, 0)
            sent, sent_hash = 0, hashlib.sha256()
            async with httpx.AsyncClient(follow_redirects=False, timeout=60) as client:
                async def chunks():
                    nonlocal sent
                    while True:
                        if guard:
                            await guard()
                        chunk = await asyncio.to_thread(stream.read, 65536)
                        if not chunk:
                            break
                        sent += len(chunk)
                        if sent > file["size"]:
                            raise ValueError("invalid_cloud_model_resource")
                        sent_hash.update(chunk)
                        yield chunk
                try:
                    response = await client.put(signed["url"], headers=signed["headers"], content=chunks())
                except httpx.HTTPError:
                    raise ValueError("chat_sync_network_unavailable") from None
                if response.status_code not in {200, 201, 204}:
                    raise OSError("cloud_model_upload_unavailable")
            # A mutable cache file must not publish bytes changed after the preflight hash.
            if sent != file["size"] or sent_hash.hexdigest() != file["sha256"]:
                raise ValueError("invalid_cloud_model_resource")
        if guard:
            await guard()
        receipt = await request("POST", base + "/resources/" + file["resourceId"] + "/complete", None)
        if receipt.get("resourceId") != file["resourceId"] or receipt.get("ready") is not True:
            raise ValueError("invalid_cloud_model_response")
        if guard:
            await guard()
