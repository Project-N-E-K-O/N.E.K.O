"""Resolve an author's model declaration against real files in one Steam Workshop item."""
import json
from pathlib import Path


def _normalize_workshop_model_ref(raw_value: str) -> str:
    return str(raw_value or "").strip().replace("\\", "/")


def _sanitize_workshop_ref_segments(segments: list[str]) -> list[str]:
    # Workshop-card model paths come from third-party item content across trust boundaries; at ingestion
    # discard '..'/'.'/drive components so model_ref cannot resolve outside /workshop/{item_id}/.
    return [
        segment
        for segment in segments
        if segment and segment not in ("..", ".") and ":" not in segment
    ]


def _build_subscriber_workshop_model_ref(item_id: str | int, raw_model_ref: str) -> str:
    normalized_ref = _normalize_workshop_model_ref(raw_model_ref)
    normalized_item_id = str(item_id or "").strip()
    if not normalized_ref or not normalized_item_id:
        return normalized_ref
    if normalized_ref.startswith("/workshop/"):
        parts = [segment for segment in normalized_ref.strip("/").split("/") if segment]
        # /workshop/{old_item_id}/...
        if parts and parts[0] == "workshop":
            tail_parts = _sanitize_workshop_ref_segments(parts[2:] if len(parts) >= 2 else [])
            if tail_parts:
                return f"/workshop/{normalized_item_id}/{'/'.join(tail_parts)}"
            return f"/workshop/{normalized_item_id}"
    relative_parts = _sanitize_workshop_ref_segments(normalized_ref.split("/"))
    if not relative_parts:
        return f"/workshop/{normalized_item_id}"
    return f"/workshop/{normalized_item_id}/{'/'.join(relative_parts)}"


def _derive_workshop_model_binding(chara_data: dict) -> dict[str, str]:
    legacy_live2d_name = _normalize_workshop_model_ref(chara_data.get("live2d"))
    vrm_model_path = _normalize_workshop_model_ref(chara_data.get("vrm"))
    mmd_model_path = _normalize_workshop_model_ref(chara_data.get("mmd"))

    if legacy_live2d_name:
        lower_legacy_model = legacy_live2d_name.lower()
        if not vrm_model_path and lower_legacy_model.endswith(".vrm"):
            vrm_model_path = legacy_live2d_name
            legacy_live2d_name = ""
        elif not mmd_model_path and lower_legacy_model.endswith((".pmx", ".pmd")):
            mmd_model_path = legacy_live2d_name
            legacy_live2d_name = ""

    if mmd_model_path:
        return {
            "binding_model_type": "mmd",
            "stored_model_type": "live3d",
            "model_ref": mmd_model_path,
            "display_name_source": mmd_model_path,
        }

    if vrm_model_path:
        return {
            "binding_model_type": "vrm",
            "stored_model_type": "live3d",
            "model_ref": vrm_model_path,
            "display_name_source": vrm_model_path,
        }

    live2d_model_path = ""
    if legacy_live2d_name:
        if "/" in legacy_live2d_name or legacy_live2d_name.endswith(".model3.json"):
            live2d_model_path = legacy_live2d_name
        else:
            live2d_model_path = f"{legacy_live2d_name}/{legacy_live2d_name}.model3.json"

    return {
        "binding_model_type": "live2d",
        "stored_model_type": "live2d",
        "model_ref": live2d_model_path,
        "display_name_source": legacy_live2d_name or live2d_model_path,
    }


def declared_entry(folder: Path, candidates: set[str]) -> str | None:
    """Return the sole declared entry that actually exists; conflicting cards cannot choose a role's appearance."""
    declared = set()
    for card in folder.glob("*.chara.json"):
        try:
            if card.is_symlink() or not card.is_file() or card.stat().st_size > 1024 * 1024:
                return None
            with card.open("rb") as handle:
                raw = handle.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                return None
            data = json.loads(raw)
            if not isinstance(data, dict):
                return None
            ref = _derive_workshop_model_binding(data)["model_ref"]
            target = _build_subscriber_workshop_model_ref(folder.name, ref).removeprefix(f"/workshop/{folder.name}/")
            if target in candidates:
                declared.add(target)
            elif ref.endswith(".model3.json") and isinstance(name := data.get("live2d"), str) and "/" not in name:
                # Some exporters store only the model directory and call the entry "model.model3.json".
                matches = [p for p in candidates if p.startswith(name + "/") and p.endswith(".model3.json")]
                if len(matches) == 1:
                    declared.add(matches[0])
        except (ValueError, OSError, RecursionError):
            return None
    return next(iter(declared)) if len(declared) == 1 else None
