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

"""Cat-scene gestures, pose revisions and authoritative shared-world frames."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from config.ws_events import WsEventType
from services.visit.runtime_common import PHASE_ACTIVE
from utils.visit_wire import (
    CAT_POSE_FACINGS,
    CAT_POSE_FIELDS,
    CAT_POSE_MODES,
    CAT_POSE_SLOT_TIERS,
    CAT_WORLD_INTENT_FIELDS,
    CAT_WORLD_INTENT_KINDS,
    CAT_WORLD_STATE_FIELDS,
)

_CAT_ACTION_KINDS = frozenset({"greet", "play", "rest", "move"})
_U32_MAX = 2 ** 32 - 1


class CatSceneMixin:
    """Validated local cat actions, pose and world updates on a visit."""

    async def request_cat_action(self, kind: str) -> tuple[int, dict]:
        """Queue one owner-authored action and project it locally as ``self``.

        Sequence, seed and actor are runtime-owned.  The local page supplies
        only a closed action kind, so it cannot impersonate the peer or pick a
        transport identity.
        """
        if not isinstance(kind, str) or kind not in _CAT_ACTION_KINDS:
            return 400, {"ok": False, "code": "invalid_kind"}
        if (not self.cat_scene_active or not self.activated or not self.ready_exchanged
                or self.phase != PHASE_ACTIVE or self.finalizing):
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        if not self.host.display_bound():
            # The local echo would be dropped unbound while the peer still plays the action.
            return 409, {"ok": False, "code": "VISIT_DISPLAY_UNBOUND"}
        if self._display_backlogged():
            # The local echo is not droppable; a slow page must not queue lifecycle frames behind it.
            return 429, {"ok": False, "code": "VISIT_E_BUSY"}
        payload = {
            "t": "cat_action",
            "v": 1,
            "kind": kind,
            "seed": self.deps.rng.getrandbits(32),
        }
        try:
            _pieces, nbytes = self.outbox.encoded_size(payload)
            if not self.outbox.try_reserve(nbytes):
                return 429, {"ok": False, "code": "VISIT_E_BUSY"}
            seq = self.outbox.send(payload, now=self.clock())
        except ValueError:
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        self._post_display(WsEventType.VISIT_CAT_SCENE.frame(
            visit_id=self.visit_id,
            actor="self",
            kind=kind,
            seq=seq,
            seed=payload["seed"],
        ))
        self.kick()
        return 202, {"ok": True, "seq": seq}

    @staticmethod
    def _valid_cat_pose(pose: Mapping[str, Any]) -> bool:
        if set(pose) != CAT_POSE_FIELDS:
            return False
        ints = (pose.get("motion_id"), pose.get("sample_seq"), pose.get("x_q16"), pose.get("y_q16"))
        if any(not isinstance(value, int) or isinstance(value, bool) for value in ints):
            return False
        motion_id, sample_seq, x_q16, y_q16 = ints
        return (
            1 <= motion_id <= _U32_MAX
            and 1 <= sample_seq <= _U32_MAX
            and 0 <= x_q16 <= 65535
            and 0 <= y_q16 <= 65535
            and isinstance(pose.get("mode"), str)
            and pose["mode"] in CAT_POSE_MODES
            and isinstance(pose.get("facing"), str)
            and pose["facing"] in CAT_POSE_FACINGS
            and isinstance(pose.get("slot"), str)
            and isinstance(pose.get("tier"), str)
            and CAT_POSE_SLOT_TIERS.get(pose["slot"]) == pose["tier"]
        )

    def _cat_pose_is_newer(self, actor: str, pose: Mapping[str, Any]) -> bool:
        key = (int(pose["motion_id"]), int(pose["sample_seq"]))
        return (key > self._cat_pose_cursor[actor]
                and key[0] > self._cat_pose_committed_motion[actor])

    def _cat_pose_frame(
        self, actor: str, phase: str, pose: Mapping[str, Any], *, seq: Optional[int] = None,
    ) -> dict:
        frame = WsEventType.VISIT_CAT_POSE.frame(
            visit_id=self.visit_id,
            actor=actor,
            phase=phase,
            **{field: pose[field] for field in CAT_POSE_FIELDS},
        )
        if seq is not None:
            frame["seq"] = seq
        return frame

    def _cat_pose_commit_is_newer(self, actor: str, pose: Mapping[str, Any]) -> bool:
        previous = self._cat_pose_commits.get(actor)
        if previous is None:
            return True
        return (int(pose["motion_id"]), int(pose["sample_seq"])) > (
            int(previous["motion_id"]), int(previous["sample_seq"]),
        )

    def _cache_cat_pose_commit(
        self, actor: str, pose: Mapping[str, Any], *, seq: Optional[int] = None,
    ) -> None:
        self._cat_pose_committed_motion[actor] = max(
            self._cat_pose_committed_motion[actor], int(pose["motion_id"]),
        )
        commit = {field: pose[field] for field in CAT_POSE_FIELDS}
        if seq is not None:
            commit["seq"] = seq
        self._cat_pose_commits[actor] = commit

    def _record_cat_pose(
        self, actor: str, phase: str, pose: Mapping[str, Any], *, seq: Optional[int] = None,
    ) -> None:
        self._cat_pose_cursor[actor] = (int(pose["motion_id"]), int(pose["sample_seq"]))
        if phase == "commit":
            self._cache_cat_pose_commit(actor, pose, seq=seq)
        self._post_display(
            self._cat_pose_frame(actor, phase, pose, seq=seq),
            droppable=phase == "sample",
        )

    async def request_cat_pose(self, phase: str, pose: Mapping[str, Any]) -> tuple[int, dict]:
        """Publish one owner-authored normalized pose sample or reliable commit."""
        if phase not in ("sample", "commit") or not self._valid_cat_pose(pose):
            return 400, {"ok": False, "code": "VISIT_CAT_POSE_INVALID"}
        if (not self.cat_scene_active or not self.activated or not self.ready_exchanged
                or self.phase != PHASE_ACTIVE or self.finalizing):
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        if not self._cat_pose_is_newer("self", pose):
            motion_id, sample_seq = self._cat_pose_cursor["self"]
            return 409, {
                "ok": False,
                "code": "VISIT_CAT_POSE_STALE",
                "cursor": {"motion_id": motion_id, "sample_seq": sample_seq},
            }
        now = self.clock()
        if phase == "sample" and not self._cat_pose_sample_bucket.take(1, now):
            return 429, {"ok": False, "code": "VISIT_CAT_MOTION_RATE"}
        payload = {
            "t": "cat_motion" if phase == "sample" else "cat_pose_commit",
            "v": 1,
            **{field: pose[field] for field in CAT_POSE_FIELDS},
        }
        try:
            if phase == "commit":
                _pieces, nbytes = self.outbox.encoded_size(payload)
                if not self.outbox.try_reserve(nbytes):
                    return 429, {"ok": False, "code": "VISIT_E_BUSY"}
            seq = self.outbox.send(payload, now=now)
        except ValueError:
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        self._record_cat_pose("self", phase, pose, seq=seq if phase == "commit" else None)
        self.kick()
        body = {
            "ok": True,
            "phase": phase,
            "motion_id": pose["motion_id"],
            "sample_seq": pose["sample_seq"],
        }
        if phase == "commit":
            body["seq"] = seq
        return 202, body

    @staticmethod
    def _valid_cat_world_intent(intent: Mapping[str, Any]) -> bool:
        if set(intent) != CAT_WORLD_INTENT_FIELDS:
            return False
        ints = (intent.get("intent_id"), intent.get("x_q16"), intent.get("y_q16"))
        return (
            all(isinstance(value, int) and not isinstance(value, bool) for value in ints)
            and 1 <= int(intent["intent_id"]) <= _U32_MAX
            and 0 <= int(intent["x_q16"]) <= 65535
            and 0 <= int(intent["y_q16"]) <= 65535
            and isinstance(intent.get("kind"), str)
            and intent["kind"] in CAT_WORLD_INTENT_KINDS
        )

    @staticmethod
    def _valid_cat_world_state(state: Mapping[str, Any]) -> bool:
        if set(state) != CAT_WORLD_STATE_FIELDS:
            return False
        integer_fields = (
            "world_seq", "yarn_x_q16", "yarn_y_q16", "yarn_vx_q12", "yarn_vy_q12",
            "question_x_q16", "question_y_q16", "collision_seq",
        )
        if any(not isinstance(state.get(field), int) or isinstance(state.get(field), bool)
               for field in integer_fields):
            return False
        return (
            1 <= int(state["world_seq"]) <= _U32_MAX
            and 0 <= int(state["yarn_x_q16"]) <= 65535
            and 0 <= int(state["yarn_y_q16"]) <= 65535
            and -4096 <= int(state["yarn_vx_q12"]) <= 4095
            and -4096 <= int(state["yarn_vy_q12"]) <= 4095
            and isinstance(state.get("yarn_holder"), str)
            and state["yarn_holder"] in {"none", "host", "guest"}
            and isinstance(state.get("yarn_active"), bool)
            and isinstance(state.get("question_active"), bool)
            and 0 <= int(state["question_x_q16"]) <= 65535
            and 0 <= int(state["question_y_q16"]) <= 65535
            and 0 <= int(state["collision_seq"]) <= _U32_MAX
        )

    def _cat_world_frame(
        self, phase: str, state: Mapping[str, Any], *, seq: Optional[int] = None,
    ) -> dict:
        frame = WsEventType.VISIT_CAT_WORLD.frame(
            visit_id=self.visit_id, phase=phase,
            **{field: state[field] for field in CAT_WORLD_STATE_FIELDS},
        )
        if seq is not None:
            frame["seq"] = seq
        return frame

    def _cache_cat_world_commit(self, state: Mapping[str, Any], *, seq: Optional[int] = None) -> None:
        commit = {field: state[field] for field in CAT_WORLD_STATE_FIELDS}
        if seq is not None:
            commit["seq"] = seq
        self._cat_world_commit = commit

    def _record_cat_world(
        self, phase: str, state: Mapping[str, Any], *, seq: Optional[int] = None,
    ) -> None:
        self._cat_world_cursor = int(state["world_seq"])
        if phase == "commit":
            self._cache_cat_world_commit(state, seq=seq)
        self._post_display(self._cat_world_frame(phase, state, seq=seq), droppable=phase == "frame")

    def _cat_world_active(self) -> bool:
        return bool(self.cat_scene_active and self.activated and self.ready_exchanged
                    and self.phase == PHASE_ACTIVE and not self.finalizing)

    async def request_cat_world_intent(self, intent: Mapping[str, Any]) -> tuple[int, dict]:
        if not self._valid_cat_world_intent(intent):
            return 400, {"ok": False, "code": "VISIT_CAT_WORLD_INTENT_INVALID"}
        if not self._cat_world_active():
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        intent_id = int(intent["intent_id"])
        if intent_id <= self._cat_world_intent_cursor["self"]:
            return 409, {"ok": False, "code": "VISIT_CAT_WORLD_INTENT_STALE",
                         "current_intent_id": self._cat_world_intent_cursor["self"]}
        if self._display_backlogged():
            # Intents are not droppable; a slow page must not queue lifecycle frames behind them.
            return 429, {"ok": False, "code": "VISIT_E_BUSY"}
        if self.side == "host" and not self.host.display_bound():
            # The host page runs the world: an intent it never receives would be lost silently.
            return 409, {"ok": False, "code": "VISIT_DISPLAY_UNBOUND"}
        seq = 0
        if self.side == "guest":
            payload = {"t": "cat_world_intent", "v": 1,
                       **{field: intent[field] for field in CAT_WORLD_INTENT_FIELDS}}
            try:
                _pieces, nbytes = self.outbox.encoded_size(payload)
                if not self.outbox.try_reserve(nbytes):
                    return 429, {"ok": False, "code": "VISIT_E_BUSY"}
                seq = self.outbox.send(payload, now=self.clock())
            except ValueError:
                return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
            self.kick()
        self._cat_world_intent_cursor["self"] = intent_id
        self._post_display(WsEventType.VISIT_CAT_WORLD_INTENT.frame(
            visit_id=self.visit_id, actor="self",
            **{field: intent[field] for field in CAT_WORLD_INTENT_FIELDS},
        ))
        return 202, {"ok": True, "intent_id": intent_id, "seq": seq}

    async def request_cat_world_pointer(self, pointer: Mapping[str, Any]) -> tuple[int, dict]:
        if set(pointer) != {"intent_id", "x_q16", "y_q16"}:
            return 400, {"ok": False, "code": "VISIT_CAT_WORLD_POINTER_INVALID"}
        if not self._valid_cat_world_intent({**pointer, "kind": "yarn_grab"}):
            return 400, {"ok": False, "code": "VISIT_CAT_WORLD_POINTER_INVALID"}
        if not self._cat_world_active():
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        now = self.clock()
        if not self._cat_world_pointer_bucket.take(1, now):
            return 429, {"ok": False, "code": "VISIT_CAT_WORLD_RATE"}
        if self.side == "guest":
            try:
                self.outbox.send({"t": "cat_world_pointer", "v": 1, **pointer}, now=now)
            except ValueError:
                return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
            self.kick()
        self._post_display(WsEventType.VISIT_CAT_WORLD_INTENT.frame(
            visit_id=self.visit_id,
            actor="self", kind="pointer", **pointer,
        ), droppable=True)
        return 202, {"ok": True, "intent_id": pointer["intent_id"]}

    async def request_cat_world_state(
        self, phase: str, state: Mapping[str, Any],
    ) -> tuple[int, dict]:
        if phase not in {"frame", "commit"} or not self._valid_cat_world_state(state):
            return 400, {"ok": False, "code": "VISIT_CAT_WORLD_STATE_INVALID"}
        if not self._cat_world_active():
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        if self.side != "host":
            return 409, {"ok": False, "code": "VISIT_CAT_WORLD_HOST_ONLY"}
        world_seq = int(state["world_seq"])
        if world_seq <= self._cat_world_cursor:
            return 409, {"ok": False, "code": "VISIT_CAT_WORLD_STALE",
                         "current_world_seq": self._cat_world_cursor}
        now = self.clock()
        if phase == "frame" and not self._cat_world_frame_bucket.take(1, now):
            return 429, {"ok": False, "code": "VISIT_CAT_WORLD_RATE"}
        if phase == "commit" and self._display_backlogged():
            # Commits are not droppable; the page retries them once the display queue drains.
            return 429, {"ok": False, "code": "VISIT_E_BUSY"}
        payload = {"t": "cat_world_frame" if phase == "frame" else "cat_world_commit", "v": 1,
                   **{field: state[field] for field in CAT_WORLD_STATE_FIELDS}}
        try:
            if phase == "commit":
                _pieces, nbytes = self.outbox.encoded_size(payload)
                if not self.outbox.try_reserve(nbytes):
                    return 429, {"ok": False, "code": "VISIT_E_BUSY"}
            seq = self.outbox.send(payload, now=now)
        except ValueError:
            return 409, {"ok": False, "code": "VISIT_CAT_SCENE_NOT_ACTIVE"}
        self._record_cat_world(phase, state, seq=seq if phase == "commit" else None)
        self.kick()
        body = {"ok": True, "phase": phase, "world_seq": world_seq}
        if phase == "commit":
            body["seq"] = seq
        return 202, body
