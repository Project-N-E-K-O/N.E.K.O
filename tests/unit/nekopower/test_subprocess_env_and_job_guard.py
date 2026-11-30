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

"""Subprocess environment scrubbing and Win32 Job Object fork-bomb cap tests.

Covers:
1. Exact internal secret scrubbing and prefix/token pattern rules in
   ``config.native_runtime`` and ``config.nekopower_settings``.
2. Protected user runtime/toolchain variables that must never be stripped.
3. Preservation of ordinary user developer variables unless explicitly opted in.
4. End-to-end wiring in ``shell``, ``monitor``, and ``dsh.profile``.
5. Win32 ``_WindowsJob`` optional ``JOB_OBJECT_LIMIT_ACTIVE_PROCESS`` cap,
   fail-open behavior on rejection, real kernel enforcement, and the critical
   invariant that ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` is never set.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from config import nekopower_settings
from config.native_runtime import (
    INJECTED_THREADS_MARKER_ENV,
    INTERNAL_SENSITIVE_ENV_NAMES,
    OPENBLAS_THREADS_ENV,
    env_for_user_programs,
    scrub_sensitive_env,
)
from nekopower.dsh import profile as dsh_profile
from nekopower.runtime.host import HostCallbacks
from nekopower.runtime.tools import procs, shell
from tests.unit.nekopower.fakes import ScriptedLLM, allow_all, call, finish, make_spec, open_session, say

WINDOWS = sys.platform == "win32"
SHELL = shell.shell_kind(sys.platform)
JOB_OBJECT_BASIC_LIMIT_INFORMATION = 2
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


def _python_cmd(script: Path, *args: str) -> str:
    """Return a platform-appropriate shell command invoking ``script``."""
    rendered = " ".join(f"'{arg}'" for arg in (str(script), *args))
    if WINDOWS:
        return f"& '{sys.executable}' {rendered}"
    return f"'{sys.executable}' {rendered}"


def _query_windows_job_basic_limits(job: procs._WindowsJob) -> tuple[int, int]:
    """Query ``(LimitFlags, ActiveProcessLimit)`` directly from the Win32 kernel."""
    import ctypes
    import ctypes.wintypes as wintypes

    assert job._handle
    info_cls = procs._job_basic_limit_info_type(ctypes, wintypes)
    info = info_cls()
    ret_len = wintypes.DWORD(0)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    ok = kernel32.QueryInformationJobObject(
        job._handle,
        JOB_OBJECT_BASIC_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
        ctypes.byref(ret_len),
    )
    assert ok, f"QueryInformationJobObject failed: winerror={ctypes.get_last_error()}"
    assert ret_len.value == ctypes.sizeof(info)
    return int(info.LimitFlags), int(info.ActiveProcessLimit)


# ---------------------------------------------------------------------------
# 1. Environment scrubbing rules and defaults
# ---------------------------------------------------------------------------


def test_scrub_sensitive_env_strips_all_exact_internal_secrets_and_patterns() -> None:
    sample_secrets = {
        "NEKO_RUNTIME_SHUTDOWN_TOKEN": "shutdown-secret",
        "NEKO_AUTOSTART_CSRF_TOKEN": "csrf-secret",
        "NEKO_INSTANCE_ID": "instance-fallback-csrf",
        "NEKO_INSTANCE_ACCESS_KEY": "access-key",
        "NEKO_OWNER_START_TOKEN": "owner-token",
        "NEKO_MONITOR_TOKEN": "mon-token",
        "NEKO_MONITOR_VIEWER_TOKEN": "mon-viewer",
        "MONITOR_TOKEN": "legacy-mon-token",
        "MONITOR_VIEWER_TOKEN": "legacy-mon-viewer",
        "NEKO_RUN_TOKEN_SECRET": "run-secret",
        "NEKO_SURVEY_HMAC_SECRET": "survey-secret",
        "NEKO_TELEMETRY_HMAC_SECRET": "telemetry-secret",
        "NEKO_VISIT_DEV_LIVEKIT_API_KEY": "lk-key",
        "NEKO_VISIT_DEV_LIVEKIT_SECRET": "lk-secret",
        "NEKO_VISIT_DEV_KEYFILE": "/path/to/dev.pem",
        "VISIT_DEV_LIVEKIT_API_KEY": "lk-key-unprefixed",
        "VISIT_DEV_LIVEKIT_SECRET": "lk-secret-unprefixed",
        "VISIT_DEV_KEYFILE": "/path/to/dev2.pem",
        "NEKOPOWER_DSH_ENDPOINT_TOKEN": "dsh-token",
        "ANTIGRAVITY_CSRF_TOKEN": "agy-csrf",
        # Pattern-matched internal secrets (including mixed/lowercase Windows forms).
        "neko_custom_auth_token": "custom-auth",
        "NEKO_FUTURE_SECRET": "future-secret",
        "Neko_Db_Password": "db-password",
        "NEKO_APIKEY": "compound-apikey",
        "NEKO_MYTOKEN": "compound-token",
        "NEKOPOWER_INTERNAL_KEY": "internal-key",
        "ANTIGRAVITY_CONTROL_SECRET": "agy-secret",
        "antigravity_session_token": "agy-session",
    }
    kept_vars = {
        "PATH": "/usr/bin",
        "HOME": "/home/user",
        "USERPROFILE": "C:\\Users\\user",
        "APPDATA": "C:\\Users\\user\\AppData\\Roaming",
        "LOCALAPPDATA": "C:\\Users\\user\\AppData\\Local",
        "TEMP": "C:\\Temp",
        "TMP": "C:\\Temp",
        "SystemRoot": "C:\\Windows",
        "COMSPEC": "C:\\Windows\\System32\\cmd.exe",
        "VIRTUAL_ENV": "C:\\proj\\.venv",
        "CONDA_PREFIX": "C:\\miniconda\\envs\\dev",
        "CONDA_DEFAULT_ENV": "dev",
        "HTTP_PROXY": "http://127.0.0.1:7890",
        "HTTPS_PROXY": "http://127.0.0.1:7890",
        "NO_PROXY": "localhost,127.0.0.1",
        # Ordinary user developer keys must remain untouched by default.
        "OPENAI_API_KEY": "sk-user-openai",
        "ANTHROPIC_API_KEY": "sk-user-anthropic",
        "GITHUB_TOKEN": "ghp_user_token",
        "AWS_SECRET_ACCESS_KEY": "aws-user-secret",
        # Non-secret NEKO / host vars whose segments should not false-positive.
        "NEKO_LANGUAGE": "zh-CN",
        "NEKO_COMMUNITY_AUTHOR_MAX_CHARS": "120",
        "NEKO_WAKE_WORD_KEYWORDS": "neko",
        "ANTIGRAVITY_THEME": "dark",
    }
    combined = {**sample_secrets, **kept_vars}
    snapshot = dict(combined)

    scrubbed = scrub_sensitive_env(combined)

    assert combined == snapshot, "caller mapping must never be mutated"
    for name in sample_secrets:
        assert name not in scrubbed, f"expected sensitive var {name!r} to be scrubbed"
    for name, value in kept_vars.items():
        assert scrubbed.get(name) == value, f"expected non-sensitive var {name!r} to be preserved"

    # Every documented default exact secret name is present in settings as well.
    assert INTERNAL_SENSITIVE_ENV_NAMES <= nekopower_settings.TASK_AGENT_ENV_SCRUB_EXACT_NAMES


def test_protected_vars_are_never_stripped_even_when_listed_in_extra_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        nekopower_settings,
        "TASK_AGENT_ENV_SCRUB_EXTRA_NAMES",
        frozenset(
            {
                "PATH",
                "HOME",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
                "TEMP",
                "TMP",
                "SYSTEMROOT",
                "COMSPEC",
                "VIRTUAL_ENV",
                "CONDA_PREFIX",
                "CONDA_DEFAULT_ENV",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "NO_PROXY",
                "OPENAI_API_KEY",
            }
        ),
    )
    source = {
        "Path": "C:\\Windows\\System32",
        "HOME": "/home/u",
        "USERPROFILE": "C:\\Users\\u",
        "APPDATA": "C:\\Users\\u\\AppData\\Roaming",
        "LOCALAPPDATA": "C:\\Users\\u\\AppData\\Local",
        "TEMP": "C:\\Temp",
        "TMP": "C:\\Temp",
        "SystemRoot": "C:\\Windows",
        "ComSpec": "C:\\Windows\\System32\\cmd.exe",
        "VIRTUAL_ENV": "C:\\venv",
        "conda_prefix": "C:\\conda\\envs\\ml",
        "CONDA_DEFAULT_ENV": "ml",
        "http_proxy": "http://127.0.0.1:8080",
        "HTTPS_PROXY": "http://127.0.0.1:8080",
        "NO_PROXY": "127.0.0.1",
        "OPENAI_API_KEY": "sk-opt-out-by-user-config",
        "GITHUB_TOKEN": "ghp-kept",
        OPENBLAS_THREADS_ENV: "1",
        INJECTED_THREADS_MARKER_ENV: "1",
    }

    cleaned = procs.env_for_task_agent_subprocess(source)

    # All protected user runtime/toolchain vars survive despite extra rules.
    for kept in (
        "Path",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "SystemRoot",
        "ComSpec",
        "VIRTUAL_ENV",
        "conda_prefix",
        "CONDA_DEFAULT_ENV",
        "http_proxy",
        "HTTPS_PROXY",
        "NO_PROXY",
        "GITHUB_TOKEN",
    ):
        assert cleaned[kept] == source[kept]

    # User-opted extra secret and injected OpenBLAS marker are scrubbed.
    assert "OPENAI_API_KEY" not in cleaned
    assert OPENBLAS_THREADS_ENV not in cleaned
    assert INJECTED_THREADS_MARKER_ENV not in cleaned


def test_env_for_user_programs_strips_secrets_and_preserves_user_openblas() -> None:
    env = {
        "PATH": "/bin",
        OPENBLAS_THREADS_ENV: "4",
        "NEKO_RUNTIME_SHUTDOWN_TOKEN": "tok",
        "ANTIGRAVITY_CSRF_TOKEN": "csrf",
        "OPENAI_API_KEY": "sk-keep",
    }
    cleaned = env_for_user_programs(env)
    assert cleaned == {"PATH": "/bin", OPENBLAS_THREADS_ENV: "4", "OPENAI_API_KEY": "sk-keep"}


# ---------------------------------------------------------------------------
# 2. End-to-end wiring: shell, monitor, and dsh profile
# ---------------------------------------------------------------------------


def test_dsh_child_environment_scrubs_internal_secrets_and_respects_extra_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        nekopower_settings,
        "TASK_AGENT_ENV_SCRUB_EXTRA_NAMES",
        frozenset({"CUSTOM_OPT_OUT_KEY"}),
    )
    base = {
        "PATH": "C:\\Tools",
        "CONDA_PREFIX": "C:\\conda\\env",
        "OPENAI_API_KEY": "sk-user",
        "CUSTOM_OPT_OUT_KEY": "opt-out-secret",
        "NEKO_RUNTIME_SHUTDOWN_TOKEN": "shutdown-tok",
        "NEKO_AUTOSTART_CSRF_TOKEN": "csrf-tok",
        "NEKO_INSTANCE_ACCESS_KEY": "access-key",
        "NEKO_OWNER_START_TOKEN": "owner-tok",
        "NEKO_VISIT_DEV_LIVEKIT_API_KEY": "lk-key",
        "NEKO_VISIT_DEV_LIVEKIT_SECRET": "lk-secret",
        "NEKO_VISIT_DEV_KEYFILE": "C:\\dev.key",
        "ANTIGRAVITY_CSRF_TOKEN": "agy-csrf",
        "NEKOPOWER_DSH_ENDPOINT_TOKEN": "stale-token",
        "DEEPSEEK_API_KEY": "ds-key",
        "DSH_HOME": "C:\\old-dsh",
    }

    child_env = dsh_profile.child_environment(base, home=Path("root/home"), token="fresh-scoped-token")

    assert child_env["PATH"] == "C:\\Tools"
    assert child_env["CONDA_PREFIX"] == "C:\\conda\\env"
    assert child_env["OPENAI_API_KEY"] == "sk-user"
    assert child_env[dsh_profile.KEY_VARIABLE] == "fresh-scoped-token"
    for removed in (
        "CUSTOM_OPT_OUT_KEY",
        "NEKO_RUNTIME_SHUTDOWN_TOKEN",
        "NEKO_AUTOSTART_CSRF_TOKEN",
        "NEKO_INSTANCE_ACCESS_KEY",
        "NEKO_OWNER_START_TOKEN",
        "NEKO_VISIT_DEV_LIVEKIT_API_KEY",
        "NEKO_VISIT_DEV_LIVEKIT_SECRET",
        "NEKO_VISIT_DEV_KEYFILE",
        "ANTIGRAVITY_CSRF_TOKEN",
        "DEEPSEEK_API_KEY",
    ):
        assert removed not in child_env


@pytest.mark.skipif(not WINDOWS and shutil.which("bash") is None, reason="bash is not installed")
async def test_shell_tool_subprocess_does_not_inherit_internal_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKO_RUNTIME_SHUTDOWN_TOKEN", "secret-shutdown")
    monkeypatch.setenv("NEKO_AUTOSTART_CSRF_TOKEN", "secret-csrf")
    monkeypatch.setenv("NEKO_INSTANCE_ACCESS_KEY", "secret-access")
    monkeypatch.setenv("NEKO_OWNER_START_TOKEN", "secret-owner")
    monkeypatch.setenv("NEKO_VISIT_DEV_LIVEKIT_API_KEY", "secret-lk-key")
    monkeypatch.setenv("NEKO_VISIT_DEV_LIVEKIT_SECRET", "secret-lk-sec")
    monkeypatch.setenv("NEKO_VISIT_DEV_KEYFILE", "secret-keyfile")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "secret-agy-csrf")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-user-dev-kept")

    probe = tmp_path / "env_probe.py"
    probe.write_text(
        "import json, os\n"
        "keys = [\n"
        "    'NEKO_RUNTIME_SHUTDOWN_TOKEN',\n"
        "    'NEKO_AUTOSTART_CSRF_TOKEN',\n"
        "    'NEKO_INSTANCE_ACCESS_KEY',\n"
        "    'NEKO_OWNER_START_TOKEN',\n"
        "    'NEKO_VISIT_DEV_LIVEKIT_API_KEY',\n"
        "    'NEKO_VISIT_DEV_LIVEKIT_SECRET',\n"
        "    'NEKO_VISIT_DEV_KEYFILE',\n"
        "    'ANTIGRAVITY_CSRF_TOKEN',\n"
        "    'OPENAI_API_KEY',\n"
        "]\n"
        "print(json.dumps({k: os.environ.get(k) for k in keys}))\n",
        encoding="utf-8",
    )

    llm = ScriptedLLM(
        [
            [call(SHELL, {"description": "Probe scrubbed env", "command": _python_cmd(probe)}), finish("tool_calls")],
            [say("done"), finish()],
        ]
    )
    session, events = await open_session(
        make_spec(tmp_path),
        llm,
        HostCallbacks(decide_permission=allow_all()),
    )
    try:
        session.prompt("probe env")
        result = await events.wait_for(lambda event: event["type"] == "tool_end", timeout=60)
        assert result["is_error"] is False
        seen = json.loads(result["text"].strip())
        assert seen["OPENAI_API_KEY"] == "sk-user-dev-kept"
        for secret_key in (
            "NEKO_RUNTIME_SHUTDOWN_TOKEN",
            "NEKO_AUTOSTART_CSRF_TOKEN",
            "NEKO_INSTANCE_ACCESS_KEY",
            "NEKO_OWNER_START_TOKEN",
            "NEKO_VISIT_DEV_LIVEKIT_API_KEY",
            "NEKO_VISIT_DEV_LIVEKIT_SECRET",
            "NEKO_VISIT_DEV_KEYFILE",
            "ANTIGRAVITY_CSRF_TOKEN",
        ):
            assert seen[secret_key] is None, f"{secret_key} leaked into shell subprocess"
        await events.wait_ended(timeout=30)
    finally:
        await session.close()


@pytest.mark.skipif(not WINDOWS and shutil.which("bash") is None, reason="bash is not installed")
async def test_monitor_tool_subprocess_does_not_inherit_internal_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKO_RUNTIME_SHUTDOWN_TOKEN", "mon-secret-shutdown")
    monkeypatch.setenv("NEKO_INSTANCE_ACCESS_KEY", "mon-secret-access")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "mon-secret-agy")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-monitor-kept")

    probe = tmp_path / "monitor_env_probe.py"
    probe.write_text(
        "import json, os\n"
        "keys = ['NEKO_RUNTIME_SHUTDOWN_TOKEN', 'NEKO_INSTANCE_ACCESS_KEY', 'ANTIGRAVITY_CSRF_TOKEN', 'OPENAI_API_KEY']\n"
        "print('ENV_JSON:' + json.dumps({k: os.environ.get(k) for k in keys}), flush=True)\n",
        encoding="utf-8",
    )

    llm = ScriptedLLM(
        [
            [
                call(
                    "monitor",
                    {
                        "description": "Probe monitor env",
                        "command": _python_cmd(probe),
                        "timeout_ms": 15_000,
                    },
                ),
                finish("tool_calls"),
            ],
            [say("monitor started"), finish()],
            [say("monitor done"), finish()],
        ]
    )
    session, events = await open_session(
        make_spec(tmp_path),
        llm,
        HostCallbacks(decide_permission=allow_all()),
    )
    try:
        session.prompt("start monitor probe")
        await events.wait_for(
            lambda event: event["type"] == "tool_end" and event["tool_name"] == "monitor",
            timeout=60,
        )
        monitor_handle = session.monitors.get("mon-1")
        assert monitor_handle is not None
        await asyncio.wait_for(monitor_handle.settled.wait(), timeout=30)
        raw_out, _next, _lossy = monitor_handle.process.stdout.read_from(0)
        payload_line = next(line for line in raw_out.splitlines() if line.startswith("ENV_JSON:"))
        seen = json.loads(payload_line[len("ENV_JSON:") :])
        assert seen == {
            "NEKO_RUNTIME_SHUTDOWN_TOKEN": None,
            "NEKO_INSTANCE_ACCESS_KEY": None,
            "ANTIGRAVITY_CSRF_TOKEN": None,
            "OPENAI_API_KEY": "sk-monitor-kept",
        }
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# 3. Optional Win32 Job Object fork-bomb cap
# ---------------------------------------------------------------------------


def test_job_active_process_cap_default_constant() -> None:
    assert nekopower_settings.TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES == 256


@pytest.mark.skipif(not WINDOWS, reason="Win32 Job Object exists on Windows only")
def test_windows_job_applies_active_process_cap_without_kill_on_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Default cap from settings (256), never kill-on-close.
    job = procs._WindowsJob()
    try:
        assert job.active_process_limit == nekopower_settings.TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES
        flags, active_limit = _query_windows_job_basic_limits(job)
        assert flags & JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        assert active_limit == nekopower_settings.TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES
        assert (flags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) == 0
    finally:
        job.close()

    # Custom cap via settings override.
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES", 64)
    custom_job = procs._WindowsJob()
    try:
        assert custom_job.active_process_limit == 64
        flags, active_limit = _query_windows_job_basic_limits(custom_job)
        assert flags == JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        assert active_limit == 64
        assert (flags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) == 0
    finally:
        custom_job.close()

    # Setting to 0 disables the cap cleanly.
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES", 0)
    disabled_job = procs._WindowsJob()
    try:
        assert disabled_job.active_process_limit is None
        flags, active_limit = _query_windows_job_basic_limits(disabled_job)
        assert flags == 0
        assert active_limit == 0
    finally:
        disabled_job.close()


@pytest.mark.skipif(not WINDOWS, reason="Win32 Job Object exists on Windows only")
@pytest.mark.parametrize("bad_value", [-1, 0, None, True, "not-an-int"])
def test_windows_job_handles_non_positive_or_invalid_cap_gracefully(
    monkeypatch: pytest.MonkeyPatch, bad_value: object
) -> None:
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES", bad_value)
    job = procs._WindowsJob()
    try:
        assert job._handle
        assert job.active_process_limit is None
        flags, _active_limit = _query_windows_job_basic_limits(job)
        assert flags == 0
    finally:
        job.close()


@pytest.mark.skipif(not WINDOWS, reason="Win32 Job Object exists on Windows only")
@pytest.mark.parametrize("mode", ["reject", "raise"])
def test_windows_job_fails_open_when_set_information_job_object_is_rejected(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, mode: str
) -> None:
    import ctypes

    real_win_dll = ctypes.WinDLL

    def patched_win_dll(name: str, *args: object, **kwargs: object) -> object:
        dll = real_win_dll(name, *args, **kwargs)
        if name.lower() == "kernel32":
            class _FakeSetInfo:
                argtypes: list[object] = []
                restype: object = None

                def __call__(self, *_a: object, **_kw: object) -> int:
                    if mode == "raise":
                        raise OSError("simulated nested job restriction")
                    ctypes.set_last_error(5)  # ERROR_ACCESS_DENIED
                    return 0

            class _Kernel32Wrapper:
                def __init__(self, inner: object) -> None:
                    self._inner = inner
                    self.SetInformationJobObject = _FakeSetInfo()

                def __getattr__(self, item: str) -> object:
                    return getattr(self._inner, item)

            return _Kernel32Wrapper(dll)
        return dll

    monkeypatch.setattr(ctypes, "WinDLL", patched_win_dll)
    with caplog.at_level(logging.DEBUG, logger=procs.logger.name):
        job = procs._WindowsJob(max_active_processes=128)
    try:
        assert job._handle
        assert job.active_process_limit is None
        expected_fragment = (
            "SetInformationJobObject rejected" if mode == "reject" else "failed to apply Win32 job active-process cap"
        )
        assert any(expected_fragment in record.message for record in caplog.records)
        # No limit was applied, and the handle is still usable.
        flags, _active_limit = _query_windows_job_basic_limits(job)
        assert flags == 0
    finally:
        job.close()


@pytest.mark.skipif(not WINDOWS, reason="Win32 Job Object exists on Windows only")
def test_windows_job_active_process_cap_blocks_excess_child_spawn(tmp_path: Path) -> None:
    """Verify the Win32 kernel enforces ``JOB_OBJECT_LIMIT_ACTIVE_PROCESS``."""
    # On Windows, a virtualenv's ``python.exe`` is a trampoline stub that spawns
    # the real base interpreter as a second process. Use the base interpreter so
    # the root process occupies exactly one slot under ``max_active_processes=1``.
    candidate = getattr(sys, "_base_executable", None)
    python_exe = candidate if candidate and Path(candidate).is_file() else sys.executable
    child_attempt = tmp_path / "spawn_child.py"
    child_attempt.write_text(
        "import subprocess, sys\n"
        "try:\n"
        "    subprocess.run([sys.executable, '-c', 'print(1)'], check=True)\n"
        "except OSError as exc:\n"
        "    print(f'BLOCKED:{exc.winerror}')\n"
        "    sys.exit(0)\n"
        "print('ALLOWED')\n",
        encoding="utf-8",
    )
    job = procs._WindowsJob(max_active_processes=1)
    popen = subprocess.Popen(
        [python_exe, str(child_attempt)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=procs._CREATE_SUSPENDED | procs._CREATE_NO_WINDOW,
        text=True,
        encoding="utf-8",
    )
    try:
        job.adopt_and_resume(popen.pid)
        assert job.assigned is True
        stdout, stderr = popen.communicate(timeout=30)
        assert popen.returncode == 0, stderr
        # With active process limit = 1, the single assigned Python process
        # runs normally, while spawning a second process inside the job fails
        # (typically winerror=1816 ERROR_NOT_ENOUGH_QUOTA).
        assert stdout.strip().startswith("BLOCKED:"), f"expected child spawn to be blocked, got: {stdout!r}"
    finally:
        job.terminate()
        job.close()
        if popen.poll() is None:
            popen.kill()
            popen.wait(timeout=10)


@pytest.mark.skipif(not WINDOWS, reason="Win32 Job Object exists on Windows only")
def test_windows_job_close_does_not_kill_detached_child_process(tmp_path: Path) -> None:
    """Critical invariant: closing the job handle must not kill surviving programs."""
    sleeper = tmp_path / "survivor.py"
    sleeper.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    launcher = tmp_path / "launch_detached.py"
    launcher.write_text(
        "import subprocess, sys\n"
        "proc = subprocess.Popen(\n"
        "    [sys.executable, sys.argv[1]],\n"
        "    stdin=subprocess.DEVNULL,\n"
        "    stdout=subprocess.DEVNULL,\n"
        "    stderr=subprocess.DEVNULL,\n"
        "    creationflags=0x08000000,\n"
        ")\n"
        "print(proc.pid, flush=True)\n",
        encoding="utf-8",
    )
    job = procs._WindowsJob(max_active_processes=256)
    popen = subprocess.Popen(
        [sys.executable, str(launcher), str(sleeper)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=procs._CREATE_SUSPENDED | procs._CREATE_NO_WINDOW,
        text=True,
        encoding="utf-8",
    )
    child_pid: int | None = None
    try:
        job.adopt_and_resume(popen.pid)
        stdout, stderr = popen.communicate(timeout=30)
        assert popen.returncode == 0, stderr
        child_pid = int(stdout.strip())
        # Close the job handle as ShellProcess._reap does after the shell exits.
        job.close()
        time.sleep(0.3)
        assert psutil.pid_exists(child_pid), "closing the job must NOT kill surviving programs"
        assert psutil.Process(child_pid).is_running()
    finally:
        job.close()
        if child_pid is not None and psutil.pid_exists(child_pid):
            try:
                psutil.Process(child_pid).kill()
                psutil.Process(child_pid).wait(timeout=10)
            except psutil.Error:
                # Best-effort cleanup: child may have already exited.
                pass
