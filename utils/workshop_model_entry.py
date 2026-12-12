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


def _resolve_workshop_model_ref(
    installed_folder: str,
    model_ref: str,
    model_type: str,
    *,
    card_model_ref: str = "",
    expected_model_ref: str | None = None,
) -> str:
    """Recover paths written by older 3D exporters when the referenced file is missing."""
    if not model_ref.startswith("/workshop/"):
        return model_ref
    item_id, *parts = model_ref.removeprefix("/workshop/").split("/")
    suffixes = {"vrm": (".vrm",), "mmd": (".pmx", ".pmd")}
    if not item_id or not parts or parts != _sanitize_workshop_ref_segments(parts):
        return model_ref
    if not parts[-1].lower().endswith(suffixes.get(model_type, ())):
        return model_ref

    # Older packages placed VRMs at the root, and MMD models alongside their textures.
    if model_type == "vrm":
        packaged_parts = parts[-1:]
    elif parts[0] == "user_mmd":
        packaged_parts = parts[1:]
    else:
        packaged_parts = parts[-2:]

    candidates = [packaged_parts] if packaged_parts != parts else []
    if model_type == "mmd" and len(packaged_parts) == 1:
        # Republished root-level MMDs sit under the original item's directory.
        # The card can refer to that directory by its old Workshop URL or its package path.
        filename = packaged_parts[0]
        source_id, _, source_path = card_model_ref.removeprefix("/workshop/").partition("/")
        if source_id.isascii() and source_id.isdecimal() and source_path == filename:
            candidates.append([source_id, filename])
    if not candidates:
        return model_ref

    try:
        root = Path(installed_folder).resolve()
        original = root.joinpath(*parts).resolve()
        if not original.is_relative_to(root) or original.is_file():
            return model_ref
        for candidate in candidates:
            candidate_ref = f"/workshop/{item_id}/{'/'.join(candidate)}"
            if expected_model_ref is not None and candidate_ref != expected_model_ref:
                continue
            packaged = root.joinpath(*candidate).resolve()
            if packaged.is_relative_to(root) and packaged.is_file():
                return candidate_ref
    except (OSError, RuntimeError, ValueError):
        pass
    return model_ref


def declared_entry(folder: Path, candidates: set[str]) -> str | None:
    """Return the sole declared entry that actually exists; conflicting cards cannot choose a role's appearance."""
    declared = set()
    root = folder.resolve()
    # Workshop sync accepts cards in subdirectories. Their model paths are item-relative.
    for card in folder.rglob("*.chara.json"):
        try:
            if (card.is_symlink() or not card.resolve().is_relative_to(root)
                    or not card.is_file() or card.stat().st_size > 1024 * 1024):
                return None
            with card.open("rb") as handle:
                raw = handle.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                return None
            data = json.loads(raw)
            if not isinstance(data, dict):
                return None
            binding = _derive_workshop_model_binding(data)
            ref = binding["model_ref"]
            item_ref = _build_subscriber_workshop_model_ref(folder.name, ref)
            target = item_ref.removeprefix(f"/workshop/{folder.name}/")
            if target not in candidates and binding["binding_model_type"] in {"vrm", "mmd"}:
                recovered = _resolve_workshop_model_ref(str(folder), item_ref, binding["binding_model_type"], card_model_ref=ref)
                target = recovered.removeprefix(f"/workshop/{folder.name}/")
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
