"""Standard memory-server client; intentionally no Main-server dialogue API."""
import asyncio
import json
from urllib.parse import quote

from config import MEMORY_SERVER_PORT
from memory.recall_render import render_recall_block
from utils.internal_http_client import get_internal_http_client
from utils import instance_access


class OwnerMemoryClient:
    def __init__(self, client=None):
        self._client = client

    async def request(self, method, path, **kwargs):
        key = await asyncio.to_thread(instance_access.instance_key)
        proof = instance_access.internal_service_proof(key, method, path, port=MEMORY_SERVER_PORT)
        client = self._client or get_internal_http_client()
        response = await client.request(method, f"http://127.0.0.1:{MEMORY_SERVER_PORT}{path}",
            headers={instance_access.INTERNAL_SERVICE_HEADER: proof}, timeout=30, **kwargs)
        response.raise_for_status()
        return response

    async def profile(self, account_id):
        response = await self.request("GET", "/internal/trust/profile", params={"account_id": account_id})
        data = response.json()
        if not isinstance(data, dict) or data.get("loaded") is not True:
            raise RuntimeError("trust_store_unavailable")
        return data

    async def is_owner(self, account_id):
        return (await self.profile(account_id)).get("is_owner_dm") is True

    async def attest(self, account_id):
        response = await self.request("POST", "/internal/identity/owner/attest-dm", json={"account_id": account_id})
        data = response.json()
        return data.get("persisted") is True and data.get("is_owner_dm") is True

    async def owners(self):
        response = await self.request("GET", "/internal/identity/owner")
        return response.json()

    async def context(self, character):
        response = await self.request("GET", f"/new_dialog/{quote(character, safe='')}")
        return response.text

    async def recall(self, character, query):
        response = await self.request("POST", f"/query_memory/{quote(character, safe='')}", json={"query": query})
        # Recall hits become prompt text here, not a structured API response.
        # Shared rendering bounds entries and the whole block; tokenization
        # stays off-loop, before the complete dialogue request is budgeted.
        block = await asyncio.to_thread(render_recall_block, response.json().get("results"))
        if block.text:
            return block.text
        from config._runtime import resolve_global_language
        from config.prompts.prompts_memory import RECALL_MEMORY_TOOL_NO_RESULT, _loc
        return _loc(RECALL_MEMORY_TOOL_NO_RESULT, resolve_global_language())

    async def cache(self, character, account_id, text, reply):
        # Standard /cache queues the existing extraction pipeline. Never call facts directly.
        history = [{"type": kind, "data": {"content": content, "metadata": {
            "source": "owner_dialogue", "account_id": account_id}}}
            for kind, content in (("human", text), ("ai", reply))]
        response = await self.request("POST", f"/cache/{quote(character, safe='')}",
                                      json={"input_history": json.dumps(history, ensure_ascii=False)})
        result = response.json()
        if result.get("status") not in {"cached", "pending"}:
            raise RuntimeError("memory_cache_not_accepted")
        return result
