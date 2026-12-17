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

"""The capability list: what can be used to get a commission done.

One register shared by the task brain and the gateway (design section 5.2).
It is never stored: every read computes it from the plugin list, the built-in
capabilities and the MCP tools the user connected. The plugin list is fetched
again after a plugin starts, stops, reloads, is installed or is removed
(``invalidate``).

What is in it:

* plugin entries, with the existing visibility switches applied: a
  ``passive`` plugin and an entry whose metadata has ``agent_auto`` /
  ``agent_exposed`` / ``llm_exposed`` set to false or ``agent_hidden`` set to
  true are left out;
* MCP tools: the tools of the servers the user configured. The existing
  ``mcp_adapter`` plugin holds those connections and lists each tool as an
  entry named ``mcp_<server>_<tool>``; here they count as MCP tools of their
  server, which is what permissions are asked for. The adapter's entries that
  call a tool of whatever server their arguments name (``call_tool``,
  ``gateway_invoke``) are not served to task agents;
* built-in capabilities: two groups of small tools, one for the keyboard and
  the mouse and one for the browser (design section 11). A task agent calls
  them one step at a time from its own loop; none of them runs a loop of its
  own. The host does not implement them: whoever embeds it passes a
  ``BuiltinCapabilities`` provider that lists the tools with their current
  availability and carries a call out. Without one there are none. Only task
  agents call them, through the gateway; the task brain never routes to them
  directly.

For the task brain's own selection the MCP tools remain ordinary entries of
the ``mcp_adapter`` plugin, exactly as the analyzer saw them.
"""

from __future__ import annotations

import asyncio
import time
import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from config.nekopower_settings import (
    BUILTIN_GROUP_BROWSER as BUILTIN_GROUP_BROWSER,
    BUILTIN_GROUP_HEADLESS_BROWSER as BUILTIN_GROUP_HEADLESS_BROWSER,
    BUILTIN_GROUP_KEYBOARD_MOUSE as BUILTIN_GROUP_KEYBOARD_MOUSE,
    BUILTIN_GROUPS,
)
from nekopower.host.plugin_runs import PluginCatalog
from nekopower.host.selection import routable_plugins, visible_entries

logger = logging.getLogger(__name__)

MCP_ADAPTER_PLUGIN_ID = "mcp_adapter"
# Entries of the adapter that call a tool of any server (or plugin) named in
# their arguments, so no single server's permission covers them. Every tool of
# a connected server is served on its own, with that server's permission.
MCP_ADAPTER_GENERIC_ENTRIES = frozenset({"call_tool", "gateway_invoke"})
_MCP_ENTRY_PREFIX = "mcp_"
_MCP_NAME_SEPARATOR = "] "
_TOOL_NAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_-]")
TOOL_NAME_MAX_LENGTH = 64

KIND_PLUGIN_ENTRY = "plugin_entry"
KIND_MCP_TOOL = "mcp_tool"
KIND_BUILTIN = "builtin"

# Shared refusal messages returned by the browser tools and checked by the gateway.
BROWSER_CLOSED_BY_USER = (
    "The browser was closed by the user. Nothing was done. Call the tool again when you still need the browser: "
    "the user is then asked whether it may be opened again."
)
BROWSER_CLOSED_DURING_CALL_BY_USER = (
    "The browser was closed by the user while this action was running. Call the tool again when you still "
    "need the browser: the user is then asked whether it may be opened again."
)
BROWSER_NO_LONGER_OPEN = (
    "The browser is no longer open. Nothing was done. Call the tool again when you still need the browser: "
    "the user is then asked before it is opened."
)


# How long whose each plugin in development is, once read, is taken as known: a call asks for the
# listing several times, and a binding changed meanwhile counts within this.
DEVELOPMENT_OWNERS_TTL_SECONDS = 2.0


# ``Capability.development_project`` of a plugin in development no task agent project is bound to.
NO_PROJECT = ""


@dataclass(frozen=True, slots=True)
class Capability:
    """One thing a commission can use."""

    # Stable within one listing: "plugin:<plugin>:<entry>", "mcp:<server>:<tool>",
    # "builtin:<name>".
    id: str
    kind: str
    title: str
    description: str
    input_schema: dict[str, Any]
    # The permission category that guards it, and its key (an MCP server's name).
    permission: str
    permission_key: str | None
    # True when one call gets a task done, so the task brain may call it directly.
    one_step: bool
    available: bool
    unavailable_reason: str = ""
    # How it is called: a plugin entry (also for MCP tools, through mcp_adapter).
    plugin_id: str | None = None
    entry_id: str | None = None
    # The name a task agent calls it by through the gateway.
    tool_name: str = ""
    # For a built-in tool: the group it belongs to. The group is also what a
    # commission occupies while it uses the tool (``leases.py``).
    group: str | None = None
    # True for a tool that is of no use to a model that cannot see pictures
    # (it works from screenshots, or hands one back). Such a tool is offered
    # only to a task agent whose model can.
    needs_images: bool = False
    # A plugin entry of a workbench project in development (``in_development`` of the plugin
    # list), and the task agent project it is bound to (the workbench's ``familiar_project``):
    # served through the gateway to that project's task agents alone. ``NO_PROJECT`` for one
    # bound to none, served to every task agent as before; None when it is not known whose it
    # is (its binding does not hold, or the workbench did not say), served to none.
    in_development: bool = False
    development_project: str | None = None

    def matches_entry(self, plugin: dict[str, Any], entry: dict[str, Any]) -> bool:
        """Verify the catalog identity visible to the host, including the MCP server and tool."""
        if plugin.get("id") != self.plugin_id or entry.get("id") != self.entry_id or plugin.get("passive"):
            return False
        if self.plugin_id != MCP_ADAPTER_PLUGIN_ID:
            return self.kind == KIND_PLUGIN_ENTRY
        candidates = capabilities_of_plugin({**plugin, "entries": [entry]})
        return any(
            item.available and item.id == self.id and item.kind == self.kind and item.permission_key == self.permission_key
            for item in candidates
        )


def builtin_tool(
    group: str,
    definition: dict[str, Any],
    *,
    available: bool = True,
    unavailable_reason: str = "",
    needs_images: bool = False,
) -> Capability:
    """Return one tool of a built-in group as a capability.

    ``definition`` is the tool as the model is to see it: ``name``,
    ``description`` and ``parameters`` (a JSON schema of type object). The
    name is used as it is, so it must be one a model may call and must not
    be the name of a tool the runtime has itself.
    """
    if group not in BUILTIN_GROUPS:
        raise ValueError(f"unknown built-in group {group!r}")
    name = str(definition["name"])
    parameters = definition.get("parameters")
    return Capability(
        id=f"builtin:{group}:{name}",
        kind=KIND_BUILTIN,
        title=name,
        description=str(definition.get("description") or ""),
        input_schema=parameters if isinstance(parameters, dict) else {"type": "object", "properties": {}},
        permission=group,
        permission_key=None,
        one_step=False,
        available=available,
        unavailable_reason=unavailable_reason,
        tool_name=name,
        group=group,
        needs_images=needs_images,
    )


@dataclass(frozen=True, slots=True)
class BuiltinImage:
    """A picture a built-in tool hands back, a screenshot as a rule."""

    # Base64 of the encoded image.
    data: str
    mime_type: str


@dataclass(frozen=True, slots=True)
class BuiltinOutcome:
    """How one call of a built-in tool ended."""

    success: bool
    # What it did or found, or why it failed; given to the task agent.
    text: str
    # Pictures for the task agent's model, placed after the text.
    images: tuple[BuiltinImage, ...] = ()
    # Structured pre-execution refusal marker ("settings", "browser_closed",
    # "browser_reopen"); None for normal failures after execution started.
    denied_reason: str | None = None


class BuiltinCapabilities(Protocol):
    """Lists the built-in tools and carries their calls out.

    Implemented outside the host, next to the code that operates the keyboard,
    the mouse and the browser.
    """

    def available(self) -> list[Capability]:
        """Return the built-in tools, each with its availability as of now. Must not block."""

    async def run(
        self, capability: Capability, *, commission_id: str, arguments: dict[str, Any],
        still_allowed: Callable[[], bool] | None = None,
    ) -> BuiltinOutcome:
        """Recheck still_allowed after queueing and before the device action. Cancellation stops work."""

    async def released(self, group: str, commission_id: str) -> None:
        """A commission no longer occupies a group: drop what was kept for it."""


def _safe(part: str) -> str:
    return _TOOL_NAME_UNSAFE_RE.sub("_", part)


def _plain_part(part: str) -> bool:
    """Whether a part can stand in a name as it is without blurring the ``__`` separators."""
    return bool(part) and "__" not in part and not part.startswith("_") and not part.endswith("_")


def gateway_tool_name(prefix: str, first: str, second: str) -> str:
    """Return a tool name of at most ``TOOL_NAME_MAX_LENGTH`` characters.

    Characters a tool name may not contain become ``_``. A name that had to be
    changed or cut, or whose parts could be split at ``__`` in more than one
    way (``a__b`` + ``c`` against ``a`` + ``b__c``), ends in a short hash of
    the parts. ``CapabilityRegistry.callable_by_task_agents`` drops any name
    that still comes out twice.
    """
    raw = f"{prefix}__{first}__{second}"
    name = f"{prefix}__{_safe(first)}__{_safe(second)}"
    if name == raw and len(name) <= TOOL_NAME_MAX_LENGTH and _plain_part(first) and _plain_part(second):
        return name
    encoded = json.dumps([prefix, first, second], ensure_ascii=False)
    digest = hashlib.sha1(encoded.encode("utf-8")).hexdigest()[:8]
    return f"{name[: TOOL_NAME_MAX_LENGTH - 9]}_{digest}"


def _json_equal(
    left: Any,
    right: Any,
    _seen: set[tuple[int, int]] | None = None,
) -> bool:
    """JSON-aware structural equality that distinguishes booleans from numbers (``False != 0``)."""
    if left is right:
        return True
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    if isinstance(left, dict) and isinstance(right, dict):
        if left.keys() != right.keys():
            return False
        if _seen is None:
            _seen = set()
        pair = (id(left), id(right))
        if pair in _seen:
            return True
        _seen.add(pair)
        return all(_json_equal(left[k], right[k], _seen) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return False
        if _seen is None:
            _seen = set()
        pair = (id(left), id(right))
        if pair in _seen:
            return True
        _seen.add(pair)
        return all(_json_equal(a, b, _seen) for a, b in zip(left, right))
    return left == right


def _value_matches_json_type(value: Any, json_type: Any) -> bool:
    if json_type == "string":
        return isinstance(value, str)
    if json_type == "boolean":
        return isinstance(value, bool)
    if json_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if json_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if json_type == "null":
        return value is None
    if json_type == "array":
        return isinstance(value, list)
    if json_type == "object":
        return isinstance(value, dict)
    return False


def _merge_union_property(existing: Any, incoming: Any) -> Any:
    """Merge two alternative definitions for the same property across ``anyOf``/``oneOf`` branches."""
    if _json_equal(existing, incoming):
        return existing
    if existing is True or incoming is True:
        return True
    if existing is False:
        return incoming
    if incoming is False:
        return existing
    if not isinstance(existing, dict) or not isinstance(incoming, dict):
        return existing
    # Collapse compatible same-type const/enum variants when BOTH alternatives
    # restrict their values, or absorb a fixed-value subset into an unconstrained
    # sibling of the exact same type.
    if set(existing.keys()) <= {"const", "enum", "type", "description"} and set(incoming.keys()) <= {
        "const",
        "enum",
        "type",
        "description",
    }:
        existing_type = existing.get("type")
        incoming_type = incoming.get("type")
        existing_restricted = "const" in existing or isinstance(existing.get("enum"), list)
        incoming_restricted = "const" in incoming or isinstance(incoming.get("enum"), list)
        if existing_type and existing_type == incoming_type and (not existing_restricted or not incoming_restricted):
            merged: dict[str, Any] = {"type": existing_type}
            if existing.get("description") or incoming.get("description"):
                merged["description"] = existing.get("description") or incoming.get("description")
            return merged
        if existing_restricted and incoming_restricted and (
            existing_type == incoming_type or not (existing_type and incoming_type)
        ):
            vals: list[Any] = []
            for item in (existing, incoming):
                if "const" in item:
                    if not any(_json_equal(item["const"], v) for v in vals):
                        vals.append(item["const"])
                elif isinstance(item.get("enum"), list):
                    for v in item["enum"]:
                        if not any(_json_equal(v, existing_v) for existing_v in vals):
                            vals.append(v)
            if vals:
                merged = {}
                candidate_type = existing_type or incoming_type
                # Only retain "type" if every merged value satisfies it; otherwise
                # omit "type" so untyped alternatives like {"const": null} or 0/false stay valid.
                if candidate_type and all(_value_matches_json_type(v, candidate_type) for v in vals):
                    merged["type"] = candidate_type
                merged["enum"] = vals
                if existing.get("description") or incoming.get("description"):
                    merged["description"] = existing.get("description") or incoming.get("description")
                return merged
    variants: list[Any] = []
    for item in (existing, incoming):
        if isinstance(item, dict) and isinstance(item.get("anyOf"), list) and set(item.keys()) == {"anyOf"}:
            for sub in item["anyOf"]:
                if not any(_json_equal(sub, existing_v) for existing_v in variants):
                    variants.append(sub)
        elif not any(_json_equal(item, existing_v) for existing_v in variants):
            variants.append(item)
    return {"anyOf": variants}


def _merge_intersection_property(existing: Any, incoming: Any) -> Any:
    """Merge two intersecting definitions for the same property across ``allOf`` branches."""
    if _json_equal(existing, incoming):
        return existing
    if not isinstance(existing, dict) or not isinstance(incoming, dict):
        return {"allOf": [existing, incoming]}
    # Preserve property-level allOf when scoped object keywords like additionalProperties
    # or patternProperties are present so combining dicts cannot widen allowed keys.
    scoped_keys = ("additionalProperties", "patternProperties")
    if any(k in existing or k in incoming for k in scoped_keys):
        return {"allOf": [existing, incoming]}
    # Combine non-conflicting keywords directly; wrap conflicting constraints in allOf.
    overlap = {k for k in existing.keys() & incoming.keys() if not _json_equal(existing[k], incoming[k])}
    if not overlap:
        return {**existing, **incoming}
    return {"allOf": [existing, incoming]}


def _resolve_local_ref(ref: str, root: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve an internal JSON Pointer ``$ref`` (e.g. ``#/$defs/Base``) within ``root``."""
    if not ref.startswith("#/"):
        return None
    target: Any = root
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and part in target:
            target = target[part]
        else:
            return None
    return target if isinstance(target, dict) else None


_SCHEMA_FLATTEN_MAX_STEPS = 256
_SCHEMA_MAX_SERIALIZED_NODES = 16_384
_SCHEMA_LITERAL_KEYS = frozenset({"enum", "const", "default", "examples"})
_SCHEMA_MAP_KEYS = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})
_UNSAFE_FLATTENED_REF_EXACT = frozenset({"#/allOf", "#/anyOf", "#/oneOf", "#/properties"})
_UNSAFE_FLATTENED_REF_PREFIXES = ("#/allOf/", "#/anyOf/", "#/oneOf/", "#/properties/")


def _within_serialized_node_limit(value: Any, *, max_nodes: int = _SCHEMA_MAX_SERIALIZED_NODES) -> bool:
    """Return True if the expanded JSON tree size (without DAG deduplication) stays bounded."""
    stack: list[Any] = [value]
    nodes = 0
    while stack:
        cur = stack.pop()
        nodes += 1
        if nodes > max_nodes:
            return False
        if isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return True


def _references_dropped_combinator(value: Any, *, max_nodes: int = 4096) -> bool:
    """Return True if any confirmed ``$ref`` targets dropped root combinators or rewritten properties."""
    stack: list[tuple[Any, bool]] = [(value, False)]
    seen_ids: set[tuple[int, bool]] = set()
    visited = 0
    while stack:
        cur, is_schema_map = stack.pop()
        if not isinstance(cur, (dict, list)):
            continue
        state_key = (id(cur), is_schema_map)
        if state_key in seen_ids:
            continue
        seen_ids.add(state_key)
        visited += 1
        if visited > max_nodes:
            return False
        if isinstance(cur, dict):
            if is_schema_map:
                # Keys here are user property or definition names (e.g. a property named "default"
                # or "enum"), not JSON Schema keywords: inspect every nested dict/list subschema.
                for child in cur.values():
                    if isinstance(child, (dict, list)):
                        stack.append((child, False))
            else:
                ref = cur.get("$ref")
                if isinstance(ref, str) and (
                    ref in _UNSAFE_FLATTENED_REF_EXACT
                    or ref.startswith(_UNSAFE_FLATTENED_REF_PREFIXES)
                ):
                    return True
                # Push $defs/definitions first so LIFO pops and scans active properties before large def tables.
                deferred: list[tuple[Any, bool]] = []
                priority: list[tuple[Any, bool]] = []
                for key, child in cur.items():
                    if key in _SCHEMA_LITERAL_KEYS or not isinstance(child, (dict, list)):
                        continue
                    item = (child, key in _SCHEMA_MAP_KEYS)
                    if key in ("$defs", "definitions"):
                        deferred.append(item)
                    else:
                        priority.append(item)
                stack.extend(deferred)
                stack.extend(priority)
        else:
            for item in cur:
                if isinstance(item, (dict, list)):
                    stack.append((item, False))
    return False


def _flatten_object_schema(
    node: Any,
    root: dict[str, Any],
    seen_refs: frozenset[str] = frozenset(),
    ref_cache: dict[str, tuple[dict[str, Any], list[str]]] | None = None,
    budget: list[int] | None = None,
) -> tuple[dict[str, Any], list[str]] | None:
    """Recursively flatten an object schema branch, resolving local ``$ref`` and nested combinators.

    Handles JSON Schema boolean subschemas (``True`` as permissive empty schema,
    ``False`` as unsatisfiable), memoizes resolved ``$ref`` targets per conversion,
    and bounds total traversal steps so DAG-shaped references cannot stall the event
    loop. Returns ``None`` if a branch cannot be flattened safely so callers can
    fall back to the original object schema intact.
    """
    if ref_cache is None:
        ref_cache = {}
    if budget is None:
        budget = [_SCHEMA_FLATTEN_MAX_STEPS]
    budget[0] -= 1
    if budget[0] < 0:
        return None
    if isinstance(node, bool):
        return ({}, []) if node else None
    if not isinstance(node, dict):
        return None
    merged_props: dict[str, Any] = {}
    required: list[str] = []

    ref = node.get("$ref")
    if isinstance(ref, str):
        if ref in seen_refs:
            return None
        cached = ref_cache.get(ref)
        if cached is not None:
            ref_props, ref_req = cached
        else:
            resolved = _resolve_local_ref(ref, root)
            if resolved is None:
                return None
            nested = _flatten_object_schema(resolved, root, seen_refs | {ref}, ref_cache, budget)
            if nested is None:
                return None
            ref_cache[ref] = nested
            ref_props, ref_req = nested
        merged_props.update(ref_props)
        required.extend(ref_req)

    node_type = node.get("type")
    combinators = ("allOf", "anyOf", "oneOf")
    has_combinator = any(key in node for key in combinators)
    if node_type is not None and node_type != "object" and not has_combinator and "properties" not in node:
        return None

    own_props = node.get("properties")
    if isinstance(own_props, dict):
        for pname, pdef in own_props.items():
            if pname not in merged_props:
                merged_props[pname] = pdef
            else:
                merged_props[pname] = _merge_intersection_property(merged_props[pname], pdef)
    if isinstance(node.get("required"), list):
        for req in node["required"]:
            req_str = str(req)
            if req_str not in required:
                required.append(req_str)

    all_of = node.get("allOf")
    if isinstance(all_of, list):
        for branch in all_of:
            flattened_branch = _flatten_object_schema(branch, root, seen_refs, ref_cache, budget)
            if flattened_branch is None:
                return None
            bprops, breq = flattened_branch
            for pname, pdef in bprops.items():
                if pname not in merged_props:
                    merged_props[pname] = pdef
                else:
                    merged_props[pname] = _merge_intersection_property(merged_props[pname], pdef)
            for req in breq:
                if req not in required:
                    required.append(req)

    for key in ("anyOf", "oneOf"):
        branches = node.get(key)
        if not isinstance(branches, list):
            continue
        group_props: dict[str, Any] = {}
        prop_branch_counts: dict[str, int] = {}
        satisfiable_branches = 0
        has_true_branch = False
        has_catchall_branch = False
        branch_required: list[list[str]] = []
        for branch in branches:
            if branch is False:
                # An unsatisfiable alternative contributes no valid values to anyOf/oneOf.
                continue
            if branch is True:
                has_true_branch = True
            flattened_branch = _flatten_object_schema(branch, root, seen_refs, ref_cache, budget)
            if flattened_branch is None:
                return None
            satisfiable_branches += 1
            bprops, breq = flattened_branch
            if branch is True or (
                isinstance(branch, dict)
                and not bprops
                and not breq
                and branch.get("additionalProperties") is not False
                and "patternProperties" not in branch
            ):
                has_catchall_branch = True
            branch_required.append(breq)
            for pname, pdef in bprops.items():
                prop_branch_counts[pname] = prop_branch_counts.get(pname, 0) + 1
                if pname not in group_props:
                    group_props[pname] = pdef
                else:
                    group_props[pname] = _merge_union_property(group_props[pname], pdef)
        if satisfiable_branches == 0:
            return None
        if key == "oneOf" and has_true_branch and satisfiable_branches > 1:
            # ``oneOf: [true, S]`` means "not S", which cannot be flattened into a union.
            return None
        for pname, pdef in group_props.items():
            if pname not in merged_props:
                if has_catchall_branch and prop_branch_counts.get(pname, 0) < satisfiable_branches:
                    # A catch-all alternative (``{}`` or ``true``) accepts arbitrary values for this property.
                    merged_props[pname] = (
                        {k: v for k, v in pdef.items() if k in ("description", "title")}
                        if isinstance(pdef, dict)
                        else {}
                    )
                else:
                    merged_props[pname] = pdef
            elif prop_branch_counts.get(pname, 0) == satisfiable_branches:
                # Only intersect with an existing root/allOf property constraint
                # when EVERY satisfiable alternative constrains this property; if
                # any alternative omits it, the root definition stays unrestricted.
                merged_props[pname] = _merge_intersection_property(merged_props[pname], pdef)
        if branch_required:
            common_required = set(branch_required[0])
            for reqs in branch_required[1:]:
                common_required.intersection_update(reqs)
            for req in branch_required[0]:
                if req in common_required and req not in required:
                    required.append(req)

    return merged_props, required


def _schema(entry: dict[str, Any]) -> dict[str, Any]:
    """Return an object JSON schema safe for strict OpenAI/Gemini tool validators.

    Top-level ``oneOf``/``anyOf``/``allOf`` combinators are rejected by several
    LLM providers; flatten their object branches (resolving internal ``$ref``
    and nested combinators) into merged ``properties`` while preserving
    ``$defs``/``definitions`` and property-level union vs intersection semantics.
    If any branch cannot be resolved safely, return an explicit ``type: object``
    schema intact rather than dropping its parameters.
    """
    schema = entry.get("input_schema")
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    combinators = ("allOf", "anyOf", "oneOf")
    if any(key in schema for key in combinators):
        flattened_res = _flatten_object_schema(schema, schema)
        if flattened_res is None:
            if schema.get("type") == "object":
                return schema
            return {"type": "object", "properties": {}}
        merged_props, required = flattened_res
        flattened: dict[str, Any] = {"type": "object", "properties": merged_props}
        if required:
            flattened["required"] = required
        # Preserve referenced sub-schema definitions and other non-combinator root metadata.
        for extra_key in (
            "$defs",
            "definitions",
            "additionalProperties",
            "patternProperties",
            "minProperties",
            "maxProperties",
            "description",
            "title",
        ):
            if extra_key in schema:
                flattened[extra_key] = schema[extra_key]
        if not _within_serialized_node_limit(flattened) or _references_dropped_combinator(flattened):
            if schema.get("type") == "object":
                return schema
            return {"type": "object", "properties": {}}
        return flattened
    if schema.get("type") == "object":
        return schema
    return {"type": "object", "properties": {}}


def _mcp_identity(entry: dict[str, Any]) -> tuple[str, str] | None:
    """Return ``(server, tool)`` when an ``mcp_adapter`` entry is a server's tool."""
    entry_id = str(entry.get("id") or "")
    if not entry_id.startswith(_MCP_ENTRY_PREFIX):
        return None
    # The adapter names every tool "[server] tool" and gives it the id
    # "mcp_<server>_<tool>"; it lists no server field of its own. A server
    # name may hold "] " itself, so every way of reading the name is tried,
    # and when there is more than one the id has to agree with exactly one.
    name = str(entry.get("name") or "")
    if not name.startswith("["):
        return None
    readings = []
    at = name.find(_MCP_NAME_SEPARATOR, 1)
    while at != -1:
        readings.append((name[1:at], name[at + len(_MCP_NAME_SEPARATOR) :]))
        at = name.find(_MCP_NAME_SEPARATOR, at + 1)
    readings = [(server, tool) for server, tool in readings if server and tool]
    if len(readings) > 1:
        readings = [
            (server, tool) for server, tool in readings if entry_id == f"{_MCP_ENTRY_PREFIX}{server}_{tool}"
        ]
    # None when it cannot be told: no server's permission can be said to cover it.
    return readings[0] if len(readings) == 1 else None


@dataclass(frozen=True)
class McpDenial:
    """The MCP server settings, read the way ``PermissionStore.mode`` reads them.

    ``servers`` holds the modes set for single servers (``"*"`` is the slot
    for a request that names no server); ``category`` is the mode of the
    ``mcp_server`` category, which a server without its own mode falls back to.
    """

    servers: dict[str, str]
    category: str

    def server_denied(self, server: str) -> bool:
        """Whether this server is forbidden: its own mode first, else the category's."""
        slot = (server or "").strip() or "*"
        mode = self.servers.get(slot, "auto")
        return self.category == "deny" if mode == "auto" else mode == "deny"

    @property
    def any_denied(self) -> bool:
        """Whether some server, or a server not named, may be forbidden."""
        return self.category == "deny" or "deny" in self.servers.values()


def mcp_entry_forbidden(plugin_id: str, entry: dict[str, Any], denial: McpDenial) -> bool:
    """Whether a plugin entry reaches an MCP server the permission settings forbid.

    A server's tool is forbidden when its server is. The adapter's entries
    that can reach any server, and a tool entry whose server cannot be read
    from its name, are forbidden as soon as any server may be, since which
    one they reach cannot be told.
    """
    if plugin_id != MCP_ADAPTER_PLUGIN_ID:
        return False
    identity = _mcp_identity(entry)
    if identity is not None:
        return denial.server_denied(identity[0])
    entry_id = str(entry.get("id") or "")
    if entry_id in MCP_ADAPTER_GENERIC_ENTRIES or entry_id.startswith(_MCP_ENTRY_PREFIX):
        return denial.any_denied
    return False


def capabilities_of_plugin(plugin: dict[str, Any]) -> list[Capability]:
    """Return the capabilities one running plugin contributes."""
    plugin_id = str(plugin.get("id") or "")
    if not plugin_id or plugin.get("passive"):
        return []
    plugin_title = str(plugin.get("name") or plugin_id)
    items: list[Capability] = []
    for entry in visible_entries(plugin):
        entry_id = str(entry.get("id") or "")
        if not entry_id:
            continue
        description = str(entry.get("description") or "")
        mcp = _mcp_identity(entry) if plugin_id == MCP_ADAPTER_PLUGIN_ID else None
        if mcp is not None:
            server, tool = mcp
            items.append(
                Capability(
                    id=f"mcp:{server}:{tool}",
                    kind=KIND_MCP_TOOL,
                    title=f"{server}: {tool}",
                    description=description,
                    input_schema=_schema(entry),
                    permission="mcp_server",
                    permission_key=server,
                    one_step=False,
                    available=True,
                    plugin_id=plugin_id,
                    entry_id=entry_id,
                    tool_name=gateway_tool_name("mcp", server, tool),
                    in_development=plugin.get("in_development") is True,
                )
            )
            continue
        # The adapter's entries that can reach any server, and a server's tool
        # whose server cannot be told from its name: neither is covered by one
        # server's permission, so neither is served as a plain plugin entry.
        generic = plugin_id == MCP_ADAPTER_PLUGIN_ID and (
            entry_id in MCP_ADAPTER_GENERIC_ENTRIES or entry_id.startswith(_MCP_ENTRY_PREFIX)
        )
        items.append(
            Capability(
                id=f"plugin:{plugin_id}:{entry_id}",
                kind=KIND_PLUGIN_ENTRY,
                title=f"{plugin_title}: {entry.get('name') or entry_id}",
                description=description or str(plugin.get("description") or ""),
                input_schema=_schema(entry),
                permission="plugin_entry",
                permission_key=None,
                one_step=True,
                available=not generic,
                unavailable_reason=(
                    ""
                    if not generic
                    else "calls a tool of any MCP server without that server's permission; each tool is served on its own"
                    if entry_id in MCP_ADAPTER_GENERIC_ENTRIES
                    else "its MCP server cannot be told from its name, so no server's permission covers it"
                ),
                plugin_id=plugin_id,
                entry_id=entry_id,
                tool_name=gateway_tool_name("plugin", plugin_id, entry_id),
                in_development=plugin.get("in_development") is True,
            )
        )
    return items


@dataclass(frozen=True, slots=True)
class CatalogSummary:
    """Why there may be nothing to select from."""

    installed: int
    running: int
    routable: int
    enabled: bool


class CapabilityRegistry:
    """Computes the capability list on demand."""

    def __init__(
        self,
        catalog: PluginCatalog,
        *,
        plugins_enabled: Callable[[], bool] | None = None,
        builtins: BuiltinCapabilities | None = None,
        short_descriptions: Any = None,
        development_owners: Callable[[], Awaitable[dict[str, str | None]]] | None = None,
    ) -> None:
        self._catalog = catalog
        # Which task agent project each workbench plugin is bound to (``Workbench.familiar_projects``):
        # read only while a plugin is in development, for whom its entries are served.
        self._development_owners = development_owners
        # (When they were read, and what was read: a listing is asked for several times in one call.)
        self._owners_read: tuple[float, dict[str, str | None]] | None = None
        # Counts what was forgotten: a read begun before that is not kept (it may say the old binding).
        self._owners_generation = 0
        self._plugins_enabled = plugins_enabled
        self._builtins = builtins
        # ``nekopower.host.short_descriptions.ShortDescriptions``, or None.
        self._short_descriptions = short_descriptions

    def invalidate(self) -> None:
        """Forget the cached plugin list. Call it when a plugin's lifecycle changes."""
        self._catalog.invalidate()
        self.forget_owners()

    def plugins_enabled(self) -> bool:
        if self._plugins_enabled is None:
            return True
        try:
            return bool(self._plugins_enabled())
        except Exception:  # noqa: BLE001 - an unreadable switch counts as off
            return False

    async def plugins(self, *, include_in_development: bool = True) -> list[dict[str, Any]]:
        """Return the plugins the decision model selects from.

        Running, not passive, with at least one visible entry; none when the
        plugin switch is off. A plugin whose manifest has no short description
        gets the one written for it, once there is one.

        ``include_in_development=False`` leaves out the workbench projects in
        development (``in_development`` in the plugin list): the task brain
        asks for that, while the gateway still serves them to familiars.
        """
        if not self.plugins_enabled():
            return []
        plugins = routable_plugins(await self._catalog.plugins())
        if not include_in_development:
            plugins = [plugin for plugin in plugins if plugin.get("in_development") is not True]
        if self._short_descriptions is not None:
            try:
                plugins = await self._short_descriptions.apply(plugins)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - listed by their descriptions, as without it
                logger.warning("applying the plugin short descriptions failed", exc_info=True)
        return plugins

    async def summary(self) -> CatalogSummary:
        installed = await self._catalog.installed()
        running = [plugin for plugin in installed if plugin.get("status") == "running"]
        callable_plugins = [
            plugin for plugin in installed if plugin.get("status") in {"running", "standby"}
        ]
        return CatalogSummary(
            installed=len(installed),
            running=len(running),
            routable=len(routable_plugins(callable_plugins)),
            enabled=self.plugins_enabled(),
        )

    async def list(self) -> list[Capability]:
        """Return every capability: plugin entries, MCP tools, built-in ones."""
        items: list[Capability] = []
        for plugin in await self.plugins():
            items.extend(capabilities_of_plugin(plugin))
        if any(item.in_development for item in items):
            owners = await self._owners()
            items = [
                replace(item, development_project=owners.get(str(item.plugin_id))) if item.in_development else item
                for item in items
            ]
        items.extend(self.builtins())
        return items

    def forget_owners(self) -> None:
        """Read whose each plugin in development is anew at the next listing (a binding may have changed)."""
        self._owners_read = None
        self._owners_generation += 1

    async def _owners(self) -> dict[str, str | None]:
        """Which task agent project each workbench plugin is bound to; none known, a plugin in development is served to nobody."""
        if self._development_owners is None:
            return {}
        now = time.monotonic()
        if self._owners_read is not None and now - self._owners_read[0] < DEVELOPMENT_OWNERS_TTL_SECONDS:
            return self._owners_read[1]
        generation = self._owners_generation
        try:
            owners = await self._development_owners()
            if generation == self._owners_generation:
                # Kept only when nothing was forgotten while it was read.
                self._owners_read = (time.monotonic(), owners)
            return owners
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not known whose it is: served to nobody
            logger.warning("reading whose the plugins in development are failed", exc_info=True)
            if generation == self._owners_generation:
                # Kept as long as a reading is: one plugin server that does not answer is not asked
                # again at every listing of one call.
                self._owners_read = (time.monotonic(), {})
            return {}

    def builtins(self) -> list[Capability]:
        """Return the built-in tools with their availability as of now."""
        if self._builtins is None:
            return []
        try:
            return [
                item
                for item in self._builtins.available()
                if item.kind == KIND_BUILTIN and item.group in BUILTIN_GROUPS
            ]
        except Exception:  # noqa: BLE001 - an unreadable provider offers nothing
            logger.exception("listing the built-in capabilities failed")
            return []

    async def run_builtin(
        self,
        capability: Capability,
        *,
        commission_id: str,
        arguments: dict[str, Any],
        reopen_agreement: Any = None,
        still_allowed: Callable[[], bool] | None = None,
        require_open: bool = False,
        owner: str | None = None,
    ) -> BuiltinOutcome:
        """Carry out one call of a built-in tool through the provider.

        ``reopen_agreement`` is what the provider called the user's
        agreement to this call opening a browser they closed
        (``browser_reopen_agreed``); only a provider that gave one is handed
        it back. ``require_open`` asks the provider not to start or attach a
        new browser if an already-open visible window went away meanwhile.
        ``owner`` names the team sharing a browser session.
        """
        if self._builtins is None:
            return BuiltinOutcome(False, "this capability is not offered by this process")
        options: dict[str, Any] = {}
        if still_allowed is not None:
            options["still_allowed"] = still_allowed
        if reopen_agreement is not None:
            options["reopen_agreement"] = reopen_agreement
        if require_open:
            options["require_open"] = True
        if owner is not None and getattr(self._builtins, "supports_owner", False):
            options["owner"] = owner
        return await self._builtins.run(capability, commission_id=commission_id, arguments=arguments, **options)

    def browser_open_for_reuse(self) -> bool:
        """Whether a visible browser window is already open or attached and ready to reuse. Must not block."""
        probe = getattr(self._builtins, "browser_open_for_reuse", None)
        if probe is None:
            return False
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 - not known: fall back to asking
            logger.warning("asking whether a browser window is already open failed", exc_info=True)
            return False

    def browser_closed_by_user(self) -> bool:
        """Whether the user closed the browser the built-in tools started and it has no window since. Must not block."""
        closed = getattr(self._builtins, "browser_closed_by_user", None)
        if closed is None:
            return False
        try:
            return bool(closed())
        except Exception:  # noqa: BLE001 - not known: the call goes on as it always did
            logger.warning("asking whether the browser was closed by the user failed", exc_info=True)
            return False

    def browser_reopen_agreed(self) -> Any:
        """Tell the provider that the user agreed to the browser being opened again.

        Returns what the provider calls this agreement (or None), to be
        handed back with ``browser_reopen_agreement_over``.
        """
        agreed = getattr(self._builtins, "browser_reopen_agreed", None)
        if agreed is None:
            return None
        try:
            return agreed()
        except Exception:  # noqa: BLE001 - the call is then refused by the browser tools, and says so
            logger.warning("telling the provider that the browser may be opened again failed", exc_info=True)
            return None

    def browser_reopen_agreement_over(self, agreement: Any = None) -> None:
        """Tell the provider that the call the user agreed for is over; ``agreement`` is what it called that agreement."""
        over = getattr(self._builtins, "browser_reopen_agreement_over", None)
        if over is None:
            return
        try:
            over(agreement)
        except Exception:  # noqa: BLE001 - the call's own outcome stands
            logger.warning("ending the agreement to open the browser again failed", exc_info=True)

    async def builtin_released(self, group: str, commission_id: str) -> None:
        """Tell the provider that a commission no longer occupies a group."""
        released = getattr(self._builtins, "released", None)
        if released is None:
            return
        try:
            await released(group, commission_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - what it kept is its own; the group is free either way
            logger.warning("releasing the built-in group %s failed", group, exc_info=True)

    async def callable_by_task_agents(self) -> list[Capability]:
        """Return the capabilities the gateway can serve right now.

        A tool name shared by two capabilities is served for neither: a call
        by that name could reach the wrong one.
        """
        items = [item for item in await self.list() if item.available and item.tool_name]
        counts = Counter(item.tool_name for item in items)
        shared = {name for name, count in counts.items() if count > 1}
        if shared:
            logger.warning("capabilities left out: their tool names are not unique: %s", sorted(shared))
        return [item for item in items if item.tool_name not in shared]
