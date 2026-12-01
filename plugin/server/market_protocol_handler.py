"""neko:// URI scheme protocol handler.

When the system launches N.E.K.O through a neko:// URI, parse it and perform the corresponding action.

Supported URIs:
  neko://install?url={package_url}&sha256={hash}&id={plugin_id}&version={ver}
  neko://pair?code={one_time_code}
  neko://open?plugin={plugin_id}&panel={panel}&intent={intent}

Usage:
  python -m plugin.server.market_protocol_handler \"neko://install?url=...\"

Alternatively detect neko:// URIs in sys.argv in launcher.py and call handle_uri().
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from plugin.logging_config import get_logger

logger = get_logger("server.market_protocol_handler")

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ALLOWED_INSTALL_MODES = frozenset({"install", "upgrade", "reinstall", "override_builtin"})
_ALLOWED_ON_CONFLICT = frozenset({"fail", "rename"})

# On startup, Plugin Server writes the bridge token and listening port here through ``write_bridge_token_file``
# for the independent URI-handler process to read. Sharing this file prevents
# reimporting market_bridge in the handler from generating a different in-memory token.
_BRIDGE_FILE = Path.home() / ".neko" / "bridge.json"
_INSTALL_POLL_INTERVAL_SECONDS = 1.0
_INSTALL_POLL_TIMEOUT_SECONDS = 180.0


def _load_bridge_info() -> dict[str, Any] | None:
    """Read bridge.json, returning ``{\"token\": ..., \"port\": ...}`` or None."""

    try:
        raw = _BRIDGE_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.error(
            "Bridge token file not found at {}. 请先启动 N.E.K.O 主程序后再使用 neko:// 链接。",
            _BRIDGE_FILE,
        )
        return None
    except OSError as exc:
        logger.error("Failed to read bridge token file {}: {}", _BRIDGE_FILE, exc)
        return None

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error("Bridge token file is not valid JSON ({}): {}", _BRIDGE_FILE, exc)
        return None

    if not isinstance(data, dict):
        logger.error("Bridge token file payload is not a JSON object: {}", _BRIDGE_FILE)
        return None

    token = data.get("token")
    if not isinstance(token, str) or not token:
        logger.error("Bridge token file missing 'token' field: {}", _BRIDGE_FILE)
        return None

    port_value = data.get("port", 48911)
    try:
        if isinstance(port_value, bool):
            raise ValueError("bool is not a valid port")
        port = int(port_value)
        if not (1 <= port <= 65535):
            raise ValueError(f"port out of range: {port}")
    except (TypeError, ValueError):
        logger.warning(
            "Bridge token file has invalid 'port' value {!r}; falling back to 48911",
            port_value,
        )
        port = 48911

    return {"token": token, "port": port}


def handle_uri(uri: str) -> int:
    """Parse and handle a neko:// URI, returning an exit code."""
    try:
        parsed = urlparse(uri)
    except ValueError as exc:
        logger.error("Malformed protocol URI: error_type={}", type(exc).__name__)
        return 1
    safe_uri = _safe_uri_for_log(parsed)
    logger.info("Handling protocol URI: {}", safe_uri)

    if parsed.scheme != "neko":
        logger.error("Not a neko:// URI: {}", safe_uri)
        return 1

    # netloc is the action (such as install, pair, open)
    # For neko://install?... → netloc="install", path=""
    action = parsed.netloc
    sub_path = parsed.path.lstrip("/")
    raw_query = parse_qs(parsed.query, keep_blank_values=True)
    params: dict[str, str] = {}
    for key, values in raw_query.items():
        if len(values) != 1 or _has_control_chars(key) or _has_control_chars(values[0]):
            logger.error("Invalid or repeated query parameter in neko:// URI: {!r}", key)
            return 1
        params[key] = values[0]

    if action == "install":
        return _handle_install(params)
    elif action == "pair":
        return _handle_pair(params)
    elif action == "open":
        return _handle_open(params)
    else:
        logger.warning("Unknown protocol action: {}:{}", action, sub_path)
        return 1


def _redact_netloc(netloc: str) -> str:
    if "@" not in netloc:
        return netloc
    _, host_part = netloc.rsplit("@", 1)
    return f"<redacted>@{host_part}"


def _safe_uri_for_log(parsed, *, _redact_nested: bool = True) -> str:
    """Return a URI representation with OAuth-like secrets and userinfo redacted."""
    sensitive_keys = {
        "code",
        "state",
        "token",
        "bridge_token",
        "one_time_code",
        "access_token",
        "refresh_token",
        "id_token",
        "auth",
        "secret",
        "password",
        "api_key",
        "sig",
        "signature",
        "x-amz-signature",
        "x-amz-security-token",
        "x-amz-credential",
        "x-oss-signature",
    }
    query = parse_qs(parsed.query, keep_blank_values=True)
    redacted: dict[str, list[str]] = {}
    for key, value in query.items():
        key_lower = key.lower()
        if key_lower in sensitive_keys:
            redacted[key] = ["<redacted>"]
        elif key_lower == "url":
            if not _redact_nested:
                redacted[key] = ["<redacted>"]
            else:
                safe_vals: list[str] = []
                for item in value:
                    try:
                        safe_vals.append(_safe_uri_for_log(urlparse(item), _redact_nested=False))
                    except ValueError:
                        safe_vals.append("<redacted>")
                redacted[key] = safe_vals
        else:
            redacted[key] = value
    return urlunparse(
        parsed._replace(
            netloc=_redact_netloc(parsed.netloc),
            query=urlencode(redacted, doseq=True),
        )
    )


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _optional_single_str(params: dict[str, Any], key: str) -> str | None:
    if key not in params or params[key] is None:
        return None
    raw = params[key]
    if not isinstance(raw, str) or _has_control_chars(raw):
        raise ValueError(f"invalid parameter: {key}")
    cleaned = raw.strip()
    return cleaned or None


def _confirm_install(
    *,
    plugin_id: str,
    version: str,
    package_url: str,
    mode: str = "install",
) -> bool:
    """Ask the local user to confirm an external neko://install URI (fail-closed)."""
    try:
        parsed_url = urlparse(package_url)
        _ = parsed_url.port
    except ValueError as exc:
        logger.warning(
            "Install confirmation failed closed on malformed URL: error_type={}",
            type(exc).__name__,
        )
        return False
    if (
        parsed_url.scheme.lower() not in {"http", "https"}
        or not parsed_url.netloc
        or not parsed_url.hostname
    ):
        logger.warning(
            "Install confirmation failed closed on invalid URL scheme/host: {}",
            _safe_uri_for_log(parsed_url),
        )
        return False
    host = _redact_netloc(parsed_url.netloc)
    prompt = (
        f"外部链接请求安装插件：\n\n"
        f"插件 ID: {plugin_id}\n"
        f"版本: {version}\n"
        f"模式: {mode}\n"
        f"来源: {host}\n\n"
        f"是否确认下载并安装该插件？"
    )
    title = "N.E.K.O 插件安装确认"
    try:
        import platform

        system = platform.system()
        if system == "Windows":
            from ctypes import windll

            # MB_YESNO (0x04) | MB_ICONQUESTION (0x20) | MB_DEFBUTTON2 (0x100)
            result = windll.user32.MessageBoxW(0, prompt, title, 0x04 | 0x20 | 0x100)
            return result == 6  # IDYES
        if system == "Darwin":
            script = (
                "on run argv\n"
                "set dlg to display dialog (item 1 of argv) with title (item 2 of argv) "
                'buttons {"取消", "安装"} default button "取消" cancel button "取消"\n'
                "return button returned of dlg\n"
                "end run"
            )
            proc = subprocess.run(
                ["osascript", "-e", script, prompt, title],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            return proc.returncode == 0 and proc.stdout.strip() == "安装"
        if system == "Linux":
            import os

            has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
            if has_display:
                zenity = shutil.which("zenity")
                if zenity:
                    proc = subprocess.run(
                        [
                            zenity,
                            "--question",
                            f"--title={title}",
                            f"--text={prompt}",
                            "--no-markup",
                            "--default-cancel",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    return proc.returncode == 0
                kdialog = shutil.which("kdialog")
                if kdialog:
                    proc = subprocess.run(
                        [kdialog, "--title", title, "--yesno", prompt],
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    return proc.returncode == 0
            if sys.stdin is not None and sys.stdin.isatty():
                answer = input(f"{prompt} [y/N]: ").strip().lower()
                return answer in {"y", "yes"}
            return False
    except Exception as exc:
        logger.warning("Install confirmation failed closed: {}", exc)
        return False
    return False


def _handle_install(params: dict) -> int:
    """Handle neko://install: validate parameters, confirm locally, then install."""
    try:
        url = _optional_single_str(params, "url")
        sha256 = _optional_single_str(params, "sha256")
        plugin_id = _optional_single_str(params, "id")
        version = _optional_single_str(params, "version")
        payload_hash = _optional_single_str(params, "payload_hash")
        channel = _optional_single_str(params, "channel")
        published_at = _optional_single_str(params, "published_at")
        expected_plugin_toml_id = _optional_single_str(params, "expected_plugin_toml_id")
        mode = _optional_single_str(params, "mode") or "install"
        on_conflict = _optional_single_str(params, "on_conflict") or "fail"
    except ValueError as exc:
        logger.error("Invalid neko://install parameter: {}", exc)
        _show_notification("插件安装链接参数无效，请从插件市场重新打开", "N.E.K.O")
        return 1

    # The bridge binds every Market install to a catalogue release, which
    # needs the Market plugin ID and version.
    if not url or not sha256 or not plugin_id or not version:
        logger.error("install requires 'url', 'sha256', 'id' and 'version' params")
        _show_notification("插件安装链接缺少必要参数，请从插件市场重新打开", "N.E.K.O")
        return 1

    try:
        parsed_url = urlparse(url)
        _ = parsed_url.port
    except ValueError as exc:
        logger.error("install rejected malformed url: error_type={}", type(exc).__name__)
        _show_notification("插件安装链接地址无效", "N.E.K.O")
        return 1
    if (
        parsed_url.scheme.lower() not in {"http", "https"}
        or not parsed_url.netloc
        or not parsed_url.hostname
    ):
        logger.error("install rejected invalid url scheme/host: {}", _safe_uri_for_log(parsed_url))
        _show_notification("插件安装链接地址无效", "N.E.K.O")
        return 1

    if not _SHA256_HEX_RE.fullmatch(sha256):
        logger.error("install rejected malformed sha256 parameter")
        _show_notification("插件安装链接校验摘要格式无效", "N.E.K.O")
        return 1

    if mode not in _ALLOWED_INSTALL_MODES or on_conflict not in _ALLOWED_ON_CONFLICT:
        logger.error("install rejected invalid mode/on_conflict: mode={!r}, on_conflict={!r}", mode, on_conflict)
        _show_notification("插件安装链接模式参数无效", "N.E.K.O")
        return 1

    if not _confirm_install(plugin_id=plugin_id, version=version, package_url=url, mode=mode):
        logger.info("Protocol install canceled or unconfirmed by user: plugin={} version={}", plugin_id, version)
        return 1

    logger.info("Protocol install: plugin={} version={} url={}", plugin_id, version, _safe_uri_for_log(parsed_url))

    # Call the local Market Bridge API
    return asyncio.run(_call_local_install(
        package_url=url,
        package_sha256=sha256,
        plugin_id=plugin_id,
        version=version,
        payload_hash=payload_hash,
        channel=channel,
        published_at=published_at,
        expected_plugin_toml_id=expected_plugin_toml_id,
        mode=mode,
        on_conflict=on_conflict,
    ))


async def _call_local_install(
    package_url: str,
    package_sha256: str,
    plugin_id: str,
    version: str,
    payload_hash: str | None,
    channel: str | None,
    published_at: str | None,
    expected_plugin_toml_id: str | None,
    mode: str,
    on_conflict: str,
) -> int:
    """Call the local Plugin Server's /market/install endpoint."""
    import httpx

    bridge = _load_bridge_info()
    if bridge is None:
        _show_notification("无法读取 N.E.K.O bridge 凭据，请确认客户端正在运行", "N.E.K.O")
        return 1

    try:
        _load_project_dotenv()
    except (OSError, UnicodeError) as exc:
        logger.error("Failed to load project .env file {}: {}", _project_dotenv_path(), exc)
        _show_notification("无法读取项目 .env 配置，已中止插件安装", "N.E.K.O")
        return 1

    token = bridge["token"]
    bridge_port = bridge["port"]
    base_url = f"http://127.0.0.1:{bridge_port}"

    try:
        from utils.internal_http_client import internal_service_event_hooks

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(180.0),
            proxy=None,
            trust_env=False,
            event_hooks=internal_service_event_hooks(extra_trusted_ports=(bridge_port,)),
        ) as client:
            # Trigger installation
            res = await client.post(
                f"{base_url}/market/install",
                params={"token": token},
                json={
                    "package_url": package_url,
                    "package_sha256": package_sha256,
                    "payload_hash": payload_hash,
                    "plugin_id": plugin_id,
                    "expected_plugin_toml_id": expected_plugin_toml_id,
                    "version": version,
                    "channel": channel,
                    "published_at": published_at,
                    "mode": mode,
                    "on_conflict": on_conflict,
                },
            )

            if res.status_code != 200:
                logger.error("Install request failed: {} {}", res.status_code, res.text)
                try:
                    detail = res.json().get("detail")
                except (ValueError, AttributeError):
                    detail = None
                reason = detail.get("message") if isinstance(detail, dict) else None
                _show_notification(f"插件安装失败: {reason or res.status_code}", "N.E.K.O")
                return 1

            data = res.json()
            task_id = data.get("task_id")
            if not task_id:
                logger.error("Install task response did not include task_id")
                return 1
            logger.info("Install task created: {}", task_id)

            # Poll until completion. This outlasts one stalled download read
            # (package_download.REQUEST_TIMEOUT); a slow large install can still
            # finish after the handler stops waiting.
            deadline = asyncio.get_running_loop().time() + _INSTALL_POLL_TIMEOUT_SECONDS
            while asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(_INSTALL_POLL_INTERVAL_SECONDS)
                try:
                    status_res = await client.get(
                        f"{base_url}/market/tasks/{task_id}",
                        params={"token": token},
                        timeout=10.0,
                    )
                except httpx.HTTPError as exc:
                    logger.warning("Task poll failed for {}: {}", task_id, exc)
                    continue
                if status_res.status_code != 200:
                    continue

                task = status_res.json()
                status = task.get("status")
                logger.info("Task {}: {} - {}", task_id, status, task.get("message", ""))

                if status == "completed":
                    logger.info("Plugin installed successfully: {}", plugin_id)
                    _show_notification(f"插件 {plugin_id} 安装成功", "N.E.K.O")
                    return 0
                elif status == "failed":
                    error = task.get("error", "未知错误")
                    logger.error("Install failed: {}", error)
                    _show_notification(f"插件安装失败: {error}", "N.E.K.O")
                    return 1
                elif status == "canceled":
                    # Cancellation is a terminal state the user asked for, not a
                    # failure — stop polling and exit cleanly instead of waiting
                    # out the timeout with no notification.
                    logger.info("Install canceled: {}", plugin_id)
                    _show_notification(f"已取消安装插件 {plugin_id}", "N.E.K.O")
                    return 0

            # Timing out here means we stopped watching, not that the install
            # failed — it is still running in the app. Say so instead of
            # exiting silently.
            logger.error("Install timed out")
            _show_notification(
                f"插件 {plugin_id} 安装仍在进行中，请回到 N.E.K.O 查看进度",
                "N.E.K.O",
            )
            return 1

    except httpx.ConnectError:
        logger.error("Cannot connect to local plugin server. Is N.E.K.O running?")
        _show_notification("无法连接到 N.E.K.O，请确认客户端正在运行", "N.E.K.O")
        return 1
    except Exception as exc:
        logger.error("Install error: {}", exc)
        return 1


def _handle_pair(params: dict) -> int:
    """Handle neko://pair: Market pairing."""
    code = params.get("code")
    if not code:
        logger.error("pair requires 'code' param")
        return 1

    logger.info("Pair request received")
    # /market/token-exchange handles pairing-code validation
    # This only confirms the client is online
    _show_notification(f"收到配对请求，配对码: {code[:4]}...", "N.E.K.O")
    return 0


def _handle_open(params: dict) -> int:
    """Handle neko://open: open a local panel."""
    plugin_id = params.get("plugin")
    panel = params.get("panel")
    intent = params.get("intent")
    logger.info("Open request: plugin={} panel={} intent={}", plugin_id, panel, intent)
    if intent == "login" or panel == "account":
        _show_notification("请回到 N.E.K.O 完成账号登录同步", "N.E.K.O")
    # A WebSocket notification can ask the frontend to open the corresponding panel
    return 0


def _show_notification(message: str, title: str) -> None:
    """Show a cross-platform system notification."""
    try:
        import platform
        system = platform.system()

        if system == "Windows":
            # Windows Toast
            try:
                from ctypes import windll
                windll.user32.MessageBoxW(0, message, title, 0x40)
            except Exception:
                pass
        elif system == "Darwin":
            import subprocess
            script = (
                "on run argv\n"
                "display notification (item 1 of argv) with title (item 2 of argv)\n"
                "end run"
            )
            subprocess.Popen(["osascript", "-e", script, message, title])
        elif system == "Linux":
            import subprocess
            subprocess.Popen(["notify-send", title, message])
    except Exception as exc:
        logger.debug("Failed to show notification: {}", exc)


def _project_dotenv_path() -> Path:
    """Return the repository root .env path matching launcher.py."""
    return Path(__file__).resolve().parents[2] / ".env"


def _load_project_dotenv(dotenv_path: Path | None = None) -> bool:
    """Load runtime proxy/remote/instance-access settings from .env for internal HTTP signing without overriding existing process env vars (module import-time logging config is already initialized)."""
    from dotenv import load_dotenv

    target = dotenv_path if dotenv_path is not None else _project_dotenv_path()
    return bool(load_dotenv(target, override=False))


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for OS-invoked neko:// protocol handling."""
    args = sys.argv[1:] if argv is None else list(argv)
    if not args:
        print("Usage: python -m plugin.server.market_protocol_handler <neko://...>")
        return 1
    return handle_uri(args[0])


# ─── Entry point ──────────────────────────────────────────────────────────

if __name__ == "__main__":
    sys.exit(main())
