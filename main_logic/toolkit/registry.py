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

"""Components and actions of the unified ``toolkit`` tool.

One tool name, one flat parameter object filled in a single call::

    {"component": "<name>", "action": "<name>", <action parameters>...}

Each component is a ``ComponentSpec`` holding its ``ActionSpec`` table. An
action names the parameters it takes (``required`` / ``optional``) and says
whether a definitive outcome of it counts as having acted (``acts``): that
flag is the one place the post-turn check learns whether a toolkit call did
something or only looked something up.

Adding a component:

1. write ``main_logic/toolkit/<component>.py`` with its ``ComponentSpec``;
2. list it in ``_component_specs`` below;
3. add its eight-language section to ``TOOLKIT_COMPONENT_SECTIONS`` and
   descriptions of any new parameter to ``TOOLKIT_PARAM_DESCRIPTIONS``
   (``config.prompts.prompts_toolkit``);
4. extend the tests and the token table.

Adding an action to an existing component touches only steps 1 and 3.
Nothing that is not registered reaches the schema or the description.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping, Optional

# A handler gets the manager, the cleaned arguments and a staleness probe,
# and returns ``ActionOutcome``.
ActionHandler = Callable[[Any, dict, Callable[[], bool]], Awaitable["ActionOutcome"]]


@dataclass(frozen=True)
class ParamSpec:
    """One flat parameter of the toolkit schema (a JSON-schema fragment)."""

    name: str
    schema: Mapping[str, Any]


@dataclass(frozen=True)
class ActionSpec:
    name: str
    handler: ActionHandler
    # Whether a definitive outcome of this action means she acted this turn.
    acts: bool
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    # Results that are evidence for this reply only: the offline client
    # replaces them with an expiry receipt when the reply ends.
    expires_with_reply: bool = False


@dataclass(frozen=True)
class ComponentSpec:
    name: str
    actions: tuple[ActionSpec, ...]
    params: tuple[ParamSpec, ...] = ()
    # Whether the component is offered for this manager at all.
    available: Callable[[Any], bool] = field(default=lambda manager: True)
    # Offline-only components (e.g. ``screen``) require the offline client's
    # multimodal tool-loop lifecycle and are omitted from realtime voice schemas.
    offline_only: bool = False
    # Reject non-empty optional parameters of the wrong type and unexpected
    # extra parameters instead of dropping them silently (prevents malformed
    # screen continuation/region args from falling back to an unintended
    # desktop capture).
    strict_optional: bool = False
    # Whether calls to this component count as a toolkit call for the builtin
    # post-turn check (False for pure read-only lookup components like ``screen``
    # so reading the screen does not suppress follow-up checks for acting
    # capabilities such as ``music``).
    counts_for_turn_check: bool = True

    def action(self, name: str) -> Optional[ActionSpec]:
        return next((a for a in self.actions if a.name == name), None)


@dataclass
class ActionOutcome:
    """What an action did.

    ``status`` is the stable code the model sees. ``definitive`` says the
    action reached a final answer (done, or found there was nothing to do);
    only a definitive outcome of an ``acts`` action marks the turn as acted.
    ``output`` is the JSON-able result body when the action supplies its own.
    """

    status: str
    definitive: bool = False
    values: dict = field(default_factory=dict)
    output: Any = None
    is_error: bool = False
    images: list = field(default_factory=list)


def _component_specs() -> tuple[ComponentSpec, ...]:
    from main_logic.toolkit import music, screen

    return (music.COMPONENT, screen.COMPONENT)


def components(manager: Any = None, *, include_offline_only: bool = True) -> tuple[ComponentSpec, ...]:
    """The registered components offered for ``manager`` (all when None)."""
    specs = _component_specs()
    if not include_offline_only:
        specs = tuple(spec for spec in specs if not spec.offline_only)
    if manager is None:
        return specs
    offered = []
    for spec in specs:
        try:
            if spec.available(manager):
                offered.append(spec)
        except Exception:
            continue
    return tuple(offered)


def find_action(
    component: str,
    action: str,
    manager: Any = None,
    *,
    include_offline_only: bool = True,
) -> Optional[ActionSpec]:
    spec = next(
        (c for c in components(manager, include_offline_only=include_offline_only) if c.name == component),
        None,
    )
    return spec.action(action) if spec is not None else None


def action_acts(component: str, action: str) -> bool:
    """Whether ``component.action`` is an action (not a lookup). Unknown: False."""
    spec = find_action(component, action)
    return bool(spec and spec.acts)


def component_counts_for_turn_check(component: str) -> bool:
    """Whether ``component`` counts as a toolkit call for post-turn checks. Unknown: True."""
    spec = next((c for c in _component_specs() if c.name == component), None)
    return True if spec is None else bool(spec.counts_for_turn_check)


def valid_combinations(manager: Any = None, *, include_offline_only: bool = True) -> str:
    return ", ".join(
        f"{c.name}.{a.name}"
        for c in components(manager, include_offline_only=include_offline_only)
        for a in c.actions
    )


def build_parameters(language: Any, manager: Any = None, *, include_offline_only: bool = True) -> dict:
    """The flat JSON schema of the registered components."""
    from config.prompts.prompts_toolkit import TOOLKIT_PARAM_DESCRIPTIONS, toolkit_prompt_locale

    lang = toolkit_prompt_locale(language)
    specs = components(manager, include_offline_only=include_offline_only)
    actions: list[str] = []
    for spec in specs:
        for action in spec.actions:
            if action.name not in actions:
                actions.append(action.name)
    properties: dict[str, Any] = {
        "component": {"type": "string", "enum": [spec.name for spec in specs]},
        "action": {"type": "string", "enum": actions},
    }
    for spec in specs:
        for param in spec.params:
            if param.name in properties:
                continue
            schema = dict(param.schema)
            description = TOOLKIT_PARAM_DESCRIPTIONS.get(param.name, {}).get(lang)
            if description:
                schema["description"] = description
            properties[param.name] = schema
    return {"type": "object", "properties": properties, "required": ["component", "action"]}


def build_description(language: Any, manager: Any = None, *, include_offline_only: bool = True) -> str:
    from config.prompts._gender import prompt_character
    from config.prompts.prompts_sys import _loc
    from config.prompts.prompts_toolkit import (
        TOOLKIT_COMPONENT_SECTIONS,
        TOOLKIT_PREAMBLE,
        toolkit_prompt_locale,
    )

    lang = toolkit_prompt_locale(language)
    with prompt_character(getattr(manager, "lanlan_name", None)):
        sections = [_loc(TOOLKIT_PREAMBLE, lang)]
    for spec in components(manager, include_offline_only=include_offline_only):
        section = TOOLKIT_COMPONENT_SECTIONS.get(spec.name, {}).get(lang)
        if section:
            sections.append(section)
    return "\n".join(sections)


def clean_arguments(arguments: Any) -> dict:
    """Drop empty placeholders some providers send for unused optional fields."""
    if not isinstance(arguments, dict):
        return {}
    cleaned = {}
    for key, value in arguments.items():
        if value is None or value == "" or value == [] or value == {}:
            continue
        cleaned[key] = value.strip() if isinstance(value, str) else value
    return {k: v for k, v in cleaned.items() if v != ""}


def resolve_call(
    arguments: dict,
    manager: Any = None,
    *,
    include_offline_only: bool = True,
) -> tuple[Optional[ComponentSpec], Optional[ActionSpec], dict]:
    """Validate ``arguments`` against the registered table.

    Returns ``(component, action, params)``; ``action`` is None when the
    combination or its parameters are invalid. Parameters the action does
    not take are dropped rather than rejected, as providers fill unrelated
    optional fields.
    """
    component_name = str(arguments.get("component") or "").strip().lower()
    action_name = str(arguments.get("action") or "").strip().lower()
    component = next(
        (c for c in components(manager, include_offline_only=include_offline_only) if c.name == component_name),
        None,
    )
    if component is None:
        return None, None, {}
    action = component.action(action_name)
    if action is None:
        return component, None, {}
    allowed_params = {*action.required, *action.optional}
    if component.strict_optional and any(
        key not in ("component", "action") and key not in allowed_params
        for key in arguments
    ):
        return component, None, {}
    schemas = {param.name: param.schema for param in component.params}
    params = {
        name: arguments[name]
        for name in (*action.required, *action.optional)
        if name in arguments
    }
    if any(name not in params for name in action.required):
        return component, None, {}
    # A model sometimes wraps one string in a list (``"artist": ["周杰伦"]``):
    # read it as that string rather than lose it, cleaned as clean_arguments
    # cleans a bare one (an optional left empty is absent).
    params = {
        name: _unwrap_single_string(schemas.get(name, {}), value)
        for name, value in params.items()
    }
    params = {
        name: value
        for name, value in params.items()
        if name in action.required or value != ""
    }
    if not all(_matches_type(schemas.get(name, {}), params[name]) for name in action.required):
        return component, None, {}
    # A required string left blank (also after unwrapping ``[""]``) asks for nothing.
    if any(isinstance(params[name], str) and not params[name].strip() for name in action.required):
        return component, None, {}
    # An optional parameter of the wrong type is rejected for strict components
    # (e.g. ``screen``) and dropped for lenient ones (e.g. ``music``).
    if component.strict_optional and any(
        name not in action.required and not _matches_type(schemas.get(name, {}), value)
        for name, value in params.items()
    ):
        return component, None, {}
    params = {
        name: value
        for name, value in params.items()
        if name in action.required or _matches_type(schemas.get(name, {}), value)
    }
    return component, action, params


_JSON_TYPES = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "array": (list,),
    "object": (dict,),
    "boolean": (bool,),
}


def _unwrap_single_string(schema: Mapping[str, Any], value: Any) -> Any:
    if schema.get("type") == "string" and isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
        return value[0].strip()
    return value


def _matches_type(schema: Mapping[str, Any], value: Any) -> bool:
    """Shallow type check of one parameter; deeper checks belong to the handler."""
    expected = _JSON_TYPES.get(str(schema.get("type") or ""))
    if expected is None:
        return True
    if isinstance(value, bool) and bool not in expected:
        return False
    return isinstance(value, expected)
