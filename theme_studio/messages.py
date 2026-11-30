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

"""Structured backend messages and English fallbacks for Theme Studio.

User-facing translations live in the frontend locale bundles
(``static/locales/*.json`` under ``themeStudio.backend.*`` and
``themeStudio.shareCard.*``). The backend emits structured message codes
plus parameters alongside clear English fallback text for logs, scripts,
and callers that do not translate codes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "JOIN_CODE",
    "MESSAGES_EN",
    "LocalizedText",
    "error_fields",
    "join_messages",
    "msg",
    "msg_payload",
]

JOIN_CODE = "_join"

MESSAGES_EN: dict[str, str] = {
    'core.operationFailed': 'The operation failed',
    'core.operationFailedDetail': 'The operation failed: {error}',
    'core.unknownEntry': 'Unknown Theme Studio action: {entry_id}',
    'core.unknownError': 'Unknown error',
    'library.apply.emptyEntry': 'Theme entry {name} has no usable color variables (usually an empty entry saved by an older version). It was not applied, since that would wipe the current colors.',
    'library.apply.failed': 'Failed to switch themes: {error}',
    'library.apply.missingBackground': '{key}: the referenced background image no longer exists; reverted to native',
    'library.archive.duplicateName': 'The archive contains a duplicate file name: {name}',
    'library.archive.illegalPath': 'The archive contains an illegal path: {name}',
    'library.archive.jsonNotObject': 'The JSON in the archive must be an object.',
    'library.archive.jsonParseFailed': 'Could not parse the JSON in the archive: {error}',
    'library.archive.noThemeJson': 'The archive has no theme.json (a theme share bundle should contain a JSON palette).',
    'library.archive.notZip': 'The share bundle is not a valid zip archive.',
    'library.archive.tooLarge': 'The share bundle is too large ({size} bytes, limit {limit} bytes).',
    'library.archive.tooManyEntries': 'The archive has too many entries ({count}, limit {limit}).',
    'library.archive.uncompressedTooLarge': 'The archive is too large when uncompressed ({total} bytes, limit {limit}).',
    'library.background.dataTooLarge': 'The image is too large (base64 exceeds the limit).',
    'library.background.emptyData': 'The image is empty.',
    'library.background.invalidBase64': 'The image content is not valid base64.',
    'library.background.saveFailed': 'Failed to save the background image: {error}',
    'library.backup.empty': 'The theme library has no custom themes yet, so there is nothing to back up.',
    'library.backup.entryInvalidJson': '{name} is not valid JSON: {error}',
    'library.backup.entryNotObject': '{name} does not contain a theme object',
    'library.backup.failed': 'Failed to back up the theme library: {error}',
    'library.backup.noThemes': 'The backup bundle contains no themes (expected themes/*.json).',
    'library.backup.notZip': 'The backup bundle is not a valid zip file.',
    'library.backup.tooLarge': 'The backup bundle is too large ({size} bytes, limit {limit} bytes).',
    'library.backup.tooManyEntries': 'The backup bundle has too many entries ({count}, limit {limit}).',
    'library.backup.uncompressedTooLarge': 'The backup bundle is too large when uncompressed ({total} bytes, limit {limit} bytes).',
    'library.delete.builtin': 'Built-in themes cannot be deleted (they ship with the app). To keep a modified version, click Apply, then Save to library to store a copy.',
    'library.delete.failed': 'Failed to delete the library theme: {error}',
    'library.delete.invalidId': 'Invalid library entry id; deletion refused: {theme_id}',
    'library.delete.outsideDir': 'The entry path is outside the theme library folder; deletion refused.',
    'library.deleteMany.invalid': 'Select at least one theme to delete.',
    'library.deleteMany.tooMany': 'You can delete at most {limit} themes at once.',
    'library.entry.badFormat': 'The theme library entry has an invalid format.',
    'library.entry.corrupted': 'The theme library entry is corrupted: {error}',
    'library.entry.invalidId': 'Invalid theme library entry id.',
    'library.entry.notFound': 'This theme is not in the theme library: {theme_id}',
    'library.entry.readFailed': 'Failed to read the theme library entry: {error}',
    'library.export.failed': 'Failed to export the theme share bundle: {error}',
    'library.export.tooLarge': '{what} is {size} MB, over the {limit} MB restore limit, so it would be rejected on import. Background images are packed as-is: remove a few in Variable editor → Chat background image before exporting, or export colors only (Export JSON).',
    'library.export.whatLibraryBackup': 'This theme library backup',
    'library.export.whatShareBundle': 'This share bundle',
    'library.exportFile.packFailed': 'Failed to package the theme: {error}',
    'library.exportFile.paramNotString': 'Export parameter {param} must be a string, got {type}.',
    'library.exportFile.readFailed': 'Failed to read the theme: {error}',
    'library.exportFile.unsupportedKind': 'Unsupported export format: {kind} (must be zip / json / library).',
    'library.full': 'The theme library is full (limit {limit}). Delete some themes before saving.',
    'library.import.dataTooLarge': 'The share bundle is too large (base64 exceeds the limit).',
    'library.import.emptyData': 'The share bundle is empty.',
    'library.import.failed': 'Failed to import the theme share bundle: {error}',
    'library.import.invalidBase64': 'The share bundle content is not valid base64.',
    'library.import.missingBackground': '{key}: the referenced background image does not exist on this device; reverted to native',
    'library.import.noUsableVars': 'The share bundle has no usable palette variables (it may not be a Theme Studio share bundle).',
    'library.list.failed': 'Failed to list the theme library: {error}',
    'library.restore.allFailed': 'None of the themes in the backup bundle could be imported: {reason}',
    'library.restore.dataTooLarge': 'The backup bundle is too large (base64 exceeds the limit).',
    'library.restore.emptyData': 'The backup bundle is empty.',
    'library.restore.fallbackName': 'Theme',
    'library.restore.importFailed': 'Import failed: {error}',
    'library.restore.invalidBase64': 'The backup bundle content is not valid base64.',
    'library.restore.noUsableVars': 'This theme has no usable palette variables.',
    'library.restore.nothingInBundle': 'The bundle has no importable themes',
    'library.restore.parseFailed': 'Failed to parse the backup bundle: {error}',
    'library.restore.unknownEntry': 'Unknown entry',
    'library.save.failed': 'Failed to save to the theme library: {error}',
    'library.save.noUsableVars': 'The current theme has no usable color variables (it may have just been reset). Adjust a few colors before saving it to the library.',
    'library.schedule.notSaved': 'Schedule not saved: {errors}',
    'library.schedule.readFailed': 'Failed to read the automatic theme schedule: {error}',
    'library.schedule.saveFailed': 'Failed to save the automatic theme schedule: {error}',
    'library.trash.exists': 'A theme with this ID already exists.',
    'library.trash.failed': 'Could not update the theme trash: {error}',
    'library.trash.missing': 'No deleted copy of this theme is available.',
    'library.trash.outsideDir': 'The theme library or trash folder is a link; restore refused.',
    'library.updateMeta.builtin': 'Built-in themes cannot be renamed or have their notes changed (they ship with the app). Use Apply + Save to library to store a copy, then edit that copy.',
    'library.updateMeta.emptyName': 'The theme name cannot be empty.',
    'library.updateMeta.failed': 'Failed to update the theme details: {error}',
    'library.updateMeta.invalidId': 'Invalid library entry id; edit refused: {theme_id}',
    'library.updateMeta.invalidTags': 'Invalid tags: send a list of strings (or one comma-separated string); every tag must be text.',
    'library.updateMeta.nothingToChange': 'Nothing to change (none of name / note / tags was given).',
    'library.updateMeta.outsideDir': 'The entry path is outside the theme library folder; edit refused.',
    'shareCard.accent': 'Accent',
    'shareCard.assistant': 'Assistant',
    'shareCard.base': 'Base',
    'shareCard.counts': 'Light {light} · Dark {dark}',
    'shareCard.noMaterial': 'No material',
    'shareCard.panel': 'Panel',
    'shareCard.renderFailed': 'Failed to render the preview image: {error}',
    'shareCard.rim': 'Glass rim',
    'shareCard.title': 'Theme Studio',
    'shareCard.user': 'User',
    'theme.apply.enabledNotBool': 'enabled: cannot be parsed as a boolean: {value}',
    'theme.apply.materialsNotObject': 'materials: must be an object, got {type}',
    'theme.apply.nameNotString': 'name: must be a string, got {type}',
    'theme.apply.nothingWritten': 'No changes were written: {errors}',
    'theme.apply.writeFailed': 'Failed to write the theme: {error}',
    'theme.dayKind.weekday': 'weekdays',
    'theme.dayKind.weekend': 'weekends',
    'theme.errorSeparator': '; ',
    'theme.export.failed': 'Failed to export the theme: {error}',
    'theme.file.empty': 'The theme file is empty.',
    'theme.file.invalidJson': 'The theme file is not valid JSON: {error}',
    'theme.file.missingVars': 'The theme file has no vars / dark_vars field.',
    'theme.file.notObject': 'The theme file must be a JSON object.',
    'theme.file.notUtf8': 'The theme file is not UTF-8 text. You may have picked the wrong file.',
    'theme.file.tooLong': 'The theme file is too long ({length} characters, limit {limit}).',
    'theme.getTheme.failed': 'Failed to read the theme: {error}',
    'theme.image.empty': 'The image is empty.',
    'theme.image.saveFailed': 'Failed to save the image: {error}',
    'theme.image.tooLarge': 'The image is too large ({size} bytes, limit {limit} bytes).',
    'theme.image.unsupportedFormat': 'Unsupported image format (only png / jpg / webp / gif are accepted).',
    'theme.import.backgroundMissing': '{key}: the referenced background image no longer exists; reverted to the native look',
    'theme.import.empty': 'The imported content is empty.',
    'theme.import.failed': 'Failed to import the theme: {error}',
    'theme.import.invalidJson': 'The imported content is not valid JSON: {error}',
    'theme.import.missingVars': 'The imported content has no vars / dark_vars field.',
    'theme.import.noUsableVars': 'The imported content has no usable variables (none of the names or values were recognized). The import was cancelled and the current palette is unchanged.',
    'theme.import.notObject': 'The imported content must be a JSON object.',
    'theme.import.notString': 'The imported content must be a string, got {type}.',
    'theme.import.tooLong': 'The imported content is too long ({length} characters, limit {limit}).',
    'theme.listSeparator': ', ',
    'theme.loaderReport.notObject': 'report must be an object.',
    'theme.loaderReport.writeFailed': 'Failed to write the diagnostics record: {error}',
    'theme.materialSpec.readFailed': 'Failed to read the material parameter table: {error}',
    'theme.palette.badValue': '{label}: rejected invalid value for {var}: {value}',
    'theme.palette.badVarName': '{label}: rejected invalid variable name {var}',
    'theme.palette.notObject': '{label}: must be an object',
    'theme.palette.unknownVar': '{label}: rejected unknown variable name {var} (typo? See the variable list in the README)',
    'theme.palette.valueNotString': '{label}: the value of {var} must be a string',
    'theme.permissionHint': 'Failed to write the theme: {error}. Check write permissions on the Theme Studio data directory ({data_dir}) and make sure no other process is locking it.',
    'theme.preset.deleteFailed': 'Failed to delete the custom preset: {error}',
    'theme.preset.copySuffix': 'copy',
    'theme.preset.nameTaken': 'A custom preset named "{name}" already exists.',
    'theme.preset.nameEmpty': 'name cannot be empty.',
    'theme.preset.nameTooLong': 'Preset names can be at most 40 characters (currently {length}).',
    'theme.preset.notFound': 'There is no custom preset named "{name}".',
    'theme.preset.saveFailed': 'Failed to save the custom preset: {error}',
    'theme.previewMaterials.failed': 'Failed to compile material variables: {error}',
    'theme.reset.failed': 'Failed to restore the default theme: {error}',
    'theme.reset.themeJsonUnreadable': "theme.json can't be read right now (it may be in use or lack permissions). To avoid losing your saved material presets, the theme was not reset. Please try again later.",
    'theme.schedule.enabledNotBool': 'enabled is not a recognizable boolean: {value}',
    'theme.schedule.fieldNotObject': '{field} must be an object',
    'theme.schedule.notObject': 'Schedule data must be a JSON object',
    'theme.schedule.readFailed': 'Failed to read the schedule: {error}',
    'theme.schedule.unknownZones': 'Unknown time slots for {day}: {zones}',
    'theme.schedule.zoneBadId': 'Invalid theme id for the {day} time slot "{zone}": {value}',
    'theme.schedule.zoneMissingTheme': 'The {day} time slot "{zone}" refers to a theme that doesn\'t exist: {theme_id}',
    'theme.schedule.zoneNotString': 'The {day} time slot "{zone}" must be a theme id string',
    'theme.shareJson.failed': 'Failed to generate the theme JSON: {error}',
    'theme.shareJson.noShareableVars': 'This theme has no palette variables that can be shared.',
    'theme.status.readFailed': 'Failed to read the runtime status: {error}',
    'theme.themeJson.parseFailed': 'Failed to parse theme.json: {error}',
    'theme.themeJson.readFailed': 'Failed to read theme.json: {error}',
    'theme.preset.nameReserved': '"{name}" is the name of a built-in preset; please choose another preset name.',
    'theme.preset.limitReached': 'Custom preset limit reached (at most {limit}); please delete an existing preset first.',
}


class _KeepMissing(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class LocalizedText(str):
    """English fallback string carrying a structured frontend message code."""

    code: str
    params: dict[str, Any]

    def __new__(
        cls,
        text: str,
        *,
        code: str,
        params: dict[str, Any] | None = None,
    ) -> LocalizedText:
        obj = super().__new__(cls, text)
        obj.code = code
        obj.params = dict(params) if params else {}
        return obj

    def __getnewargs_ex__(self) -> tuple[tuple[str], dict[str, Any]]:
        return ((str(self),), {"code": self.code, "params": dict(self.params)})

    def __deepcopy__(self, memo: dict[int, Any]) -> LocalizedText:
        import copy

        return type(self)(
            str(self),
            code=self.code,
            params=copy.deepcopy(self.params, memo),
        )


def _serialize_value(value: Any) -> Any:
    if isinstance(value, LocalizedText):
        return msg_payload(value)
    if isinstance(value, BaseException):
        code = getattr(value, "error_code", None)
        params = getattr(value, "error_params", None)
        localized = getattr(value, "localized", None)
        if isinstance(localized, LocalizedText):
            return msg_payload(localized)
        if isinstance(code, str) and code:
            out: dict[str, Any] = {"code": code, "message": str(value)}
            if isinstance(params, dict) and params:
                out["params"] = {k: _serialize_value(v) for k, v in params.items()}
            return out
        if value.args and isinstance(value.args[0], LocalizedText):
            return msg_payload(value.args[0])
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def msg(msg_id: str, default: str | None = None, **params: Any) -> LocalizedText:
    """Build a structured message with an English fallback string."""
    template = MESSAGES_EN.get(msg_id)
    if template is None:
        template = default if default is not None else msg_id
    if not params:
        text = template
    else:
        try:
            text = template.format_map(_KeepMissing({k: v for k, v in params.items()}))
        except (ValueError, IndexError):
            text = template
    serialized = {k: _serialize_value(v) for k, v in params.items()}
    return LocalizedText(text, code=msg_id, params=serialized)


def join_messages(sep_code: str, items: Iterable[Any]) -> LocalizedText:
    """Join message items with a localizable separator code."""
    entries = list(items)
    sep = msg(sep_code)
    rendered = str(sep).join(str(item) for item in entries)
    return LocalizedText(
        rendered,
        code=JOIN_CODE,
        params={"sep": msg_payload(sep), "items": [_serialize_value(item) for item in entries]},
    )


def msg_payload(value: Any) -> dict[str, Any]:
    """Convert a LocalizedText, exception, or string into a JSON-safe payload."""
    if isinstance(value, LocalizedText):
        out: dict[str, Any] = {"code": value.code, "message": str(value)}
        if value.params:
            out["params"] = value.params
        return out
    if isinstance(value, BaseException):
        serialized = _serialize_value(value)
        if isinstance(serialized, dict):
            return serialized
        return {"message": str(value)}
    return {"message": str(value)}


def error_fields(value: Any, *, key: str = "error") -> dict[str, Any]:
    """Return ``{key, key_code, key_params}`` fields for structured API errors."""
    payload = msg_payload(value)
    out: dict[str, Any] = {key: payload.get("message", str(value))}
    code = payload.get("code")
    if isinstance(code, str) and code:
        out[f"{key}_code"] = code
        params = payload.get("params")
        if isinstance(params, dict) and params:
            out[f"{key}_params"] = params
    return out
