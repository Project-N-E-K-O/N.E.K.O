"""Execute build preflight guards without permitting cloning or compilation."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest


# These tests launch real Windows PowerShell / pwsh processes. Keep them in
# the existing serial subprocess shard instead of the bulk xdist unit gate;
# the timeout remains a guard, not a startup performance assertion.
pytestmark = pytest.mark.integration_serial

# Hang guard for one PowerShell run. 20 s was hit three times in two weeks on
# the Windows serial shard by a run that normally takes a few seconds (cold
# PowerShell start on a busy runner), and 60 s was hit once on the first
# Windows PowerShell 5.1 (.NET 4.8) run of a fresh runner VM (#4833). Keep a
# 60 s per-attempt guard so worst-case retries stay well under pytest's 300 s
# thread timeout, and pair it with binary pre-warming, static session-scoped
# wrappers, headless flags, and bounded stall retries.
_POWERSHELL_GUARD_S = 60
_SPAWN_ATTEMPTS = 3
_STARTED_RERUNS = 1
_PREWARM_CHUNK_BYTES = 1 << 20
_STARTED_MARKER_ENV = "NEKO_TEST_PS_STARTED_MARKER"

_prewarm_lock = threading.Lock()
_prewarmed_shells: set[str] = set()

BUILD_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "wake_word" / "build_wake_word_runtime.ps1"
PACKAGING_FLAGS = ("SHERPA_ONNX_SPLIT_PYTHON_PACKAGE", "SHERPA_ONNX_IS_FOR_PYPI")
POWERSHELLS = [path for name in ("powershell", "pwsh") if (path := shutil.which(name))]

_PREFLIGHT_WRAPPER_SOURCE = (
    "param([string]$BuildScript, [string]$OutputPath, [string]$PythonPath)\n"
    "$ErrorActionPreference = 'Stop'\n"
    "if ($env:NEKO_TEST_PS_STARTED_MARKER) {\n"
    "  [IO.File]::WriteAllText($env:NEKO_TEST_PS_STARTED_MARKER, '1')\n"
    "}\n"
    "function global:git {\n"
    "  [IO.File]::AppendAllText($env:NEKO_BUILD_TEST_MARKER, 'git')\n"
    "  throw 'EXTERNAL_COMMAND_BLOCKED'\n"
    "}\n"
    "function global:uv {\n"
    "  [IO.File]::AppendAllText($env:NEKO_BUILD_TEST_MARKER, 'uv')\n"
    "  throw 'EXTERNAL_COMMAND_BLOCKED'\n"
    "}\n"
    "try {\n"
    "  & $BuildScript -Python $PythonPath -OutputDirectory $OutputPath\n"
    "} catch { Write-Output $_.Exception.Message; exit 91 }\n"
)

_MOCK_BUILD_WRAPPER_SOURCE = r'''
param([string]$BuildScript, [string]$OutputPath, [string]$PythonPath, [string]$Variant)
$ErrorActionPreference = 'Stop'
if ($env:NEKO_TEST_PS_STARTED_MARKER) {
    [IO.File]::WriteAllText($env:NEKO_TEST_PS_STARTED_MARKER, '1')
}
function global:git {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'clone') {
        $mockSource = $args[-1]
        New-Item -ItemType Directory -Path (Join-Path $mockSource 'sherpa-onnx/csrc') -Force | Out-Null
        # Model the post-patch combined source; git apply is a no-op below.
        [IO.File]::WriteAllText((Join-Path $mockSource 'CMakeLists.txt'),
            'set(SHERPA_ONNX_VERSION "1.13.8+neko.kws2")')
        [IO.File]::WriteAllText((Join-Path $mockSource 'sherpa-onnx/csrc/version.cc'),
            'const char *GetVersionStr() { static const char *version = "1.13.8+neko.kws2"; return version; }')
    } elseif ($args -contains 'rev-parse') {
        Write-Output '11afbd009a7f8c08f4bcf2fc1b265d0df4670fbf'
    } elseif (-not ($args -contains 'apply')) {
        throw 'Unexpected git operation'
    }
}
function global:uv {
    $global:LASTEXITCODE = 0
    if (($args -contains 'setup.py') -and ($args -contains 'build')) {
        $expectedVersion = $env:NEKO_TEST_EXPECTED_VERSION
        $cmakeVersion = [IO.File]::ReadAllText((Join-Path (Get-Location).Path 'CMakeLists.txt'))
        $nativeVersion = [IO.File]::ReadAllText((Join-Path (Get-Location).Path 'sherpa-onnx/csrc/version.cc'))
        if (-not $cmakeVersion.Contains('set(SHERPA_ONNX_VERSION "' + $expectedVersion + '")')) {
            throw 'Package version not synchronized before setup build'
        }
        if (-not $nativeVersion.Contains('static const char *version = "' + $expectedVersion + '";')) {
            throw 'Native version not synchronized before setup build'
        }
        foreach ($expectedSwitch in @(
            ('-DSHERPA_ONNX_NEKO_KWS_MERGE=' + $env:NEKO_TEST_EXPECTED_MERGE),
            ('-DSHERPA_ONNX_NEKO_KWS_CANDIDATES=' + $env:NEKO_TEST_EXPECTED_CANDIDATES))) {
            if (-not $env:SHERPA_ONNX_CMAKE_ARGS.Contains($expectedSwitch)) {
                throw "Incorrect variant switch: $expectedSwitch"
            }
        }
        $hasAblation = $env:SHERPA_ONNX_CMAKE_ARGS.Contains('-DSHERPA_ONNX_NEKO_KWS_ABLATION=ON')
        if ($hasAblation -ne ($env:NEKO_TEST_VARIANT -ne 'combined')) {
            throw 'Incorrect ablation release guard'
        }
        $source = (Get-Location).Path.Replace([char]92, [char]47)
        $build = Join-Path (Get-Location).Path $env:NEKO_TEST_BUILD_RELATIVE
        $dependency = Join-Path $build '_deps/vendor-subbuild'
        New-Item -ItemType Directory -Path $dependency -Force | Out-Null
        # The dependency's home starts with the complete source path. A substring
        # match incorrectly treats this as a second root cache.
        [IO.File]::WriteAllText((Join-Path $dependency 'CMakeCache.txt'),
            "CMAKE_HOME_DIRECTORY:INTERNAL=$source/third_party/vendor`n")
        [IO.File]::WriteAllText((Join-Path $build 'CMakeCache.txt'),
            "CMAKE_HOME_DIRECTORY:INTERNAL=$source`nCMAKE_GENERATOR:INTERNAL=Visual Studio 17 2022`n")
    } elseif (($args -contains 'cmake') -and ($args -contains '--build')) {
        $record = @{ arguments = @($args); configuration = $env:SHERPA_ONNX_CMAKE_ARGS }
        [IO.File]::WriteAllText($env:NEKO_TEST_BUILD_OBSERVED, ($record | ConvertTo-Json -Depth 4))
        throw 'NATIVE_BUILD_REACHED'
    } else {
        throw 'Unexpected uv operation'
    }
}
try {
    & $BuildScript -Python $PythonPath -OutputDirectory $OutputPath -Variant $Variant
} catch { Write-Output $_.Exception.Message; exit 91 }
'''


def _excerpt(blob, limit: int = 400) -> str:
    """Return a bounded printable preview of captured process output."""
    if blob is None:
        return "<none>"
    if isinstance(blob, bytes):
        blob = blob.decode("utf-8", "replace")
    if len(blob) > limit:
        blob = blob[:limit] + "..."
    return repr(blob)


class PowerShellSpawnTimeout(subprocess.TimeoutExpired):
    """Subprocess timeout enriched with per-attempt start-marker diagnostics."""

    def __init__(self, cmd, timeout, attempts, attempts_started):
        last = attempts[-1] if attempts else None
        super().__init__(
            cmd,
            timeout,
            output=getattr(last, "stdout", None),
            stderr=getattr(last, "stderr", None),
        )
        self.attempts = list(attempts)
        self.attempts_started = list(attempts_started)

    def __str__(self) -> str:
        reached = sum(self.attempts_started)
        total = len(self.attempts_started)
        if reached == 0:
            diagnosis = (
                "PowerShell never reached the wrapper script on any attempt "
                "(cold process startup or antivirus scan stall)."
            )
        elif reached > _STARTED_RERUNS:
            diagnosis = (
                "PowerShell reached the wrapper script and stalled again on rerun; "
                "this points to a real script hang rather than a one-off cold-start stall."
            )
        else:
            diagnosis = (
                f"{reached} of {total} attempts reached the wrapper script before timing out."
            )
        lines = [super().__str__(), "", diagnosis]
        for index, (attempt, started) in enumerate(zip(self.attempts, self.attempts_started), 1):
            where = "reached wrapper" if started else "never reached wrapper"
            lines.append(
                f"  attempt {index} ({where}): stdout={_excerpt(attempt.stdout)} "
                f"stderr={_excerpt(attempt.stderr)}"
            )
        return "\n".join(lines)


def _prewarm_shell_binary(shell_path: str) -> None:
    """Read the shell executable once per process to avoid cold-disk page faults."""
    key = os.path.normcase(os.path.abspath(shell_path))
    with _prewarm_lock:
        if key in _prewarmed_shells:
            return
        _prewarmed_shells.add(key)
        try:
            with open(shell_path, "rb", buffering=0) as handle:
                while handle.read(_PREWARM_CHUNK_BYTES):
                    pass
        except OSError:
            pass


def _build_powershell_command(shell: str, wrapper: Path, script_args: list[str]) -> list[str]:
    """Build a headless PowerShell invocation that cannot block on stdin or profiles."""
    return [
        shell,
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-InputFormat",
        "None",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(wrapper),
        *script_args,
    ]


def _run_powershell_with_stall_retry(
    shell: str,
    wrapper: Path,
    base_dir: Path,
    prepare_attempt,
    *,
    timeout: float = _POWERSHELL_GUARD_S,
    runner=subprocess.run,
):
    """Run a PowerShell wrapper with isolated per-attempt state and bounded stall retries.

    Pre-start stalls (started marker absent) get up to ``_SPAWN_ATTEMPTS`` tries.
    Post-start stalls (started marker present) get at most ``_STARTED_RERUNS``
    rerun in a fresh attempt directory so a one-off cold .NET / module load stall
    clears while a genuine hang in ``build_wake_word_runtime.ps1`` still fails
    promptly on the second attempt.
    """
    _prewarm_shell_binary(shell)
    attempts = []
    attempts_started = []
    last_cmd: list[str] = []
    for attempt in range(1, _SPAWN_ATTEMPTS + 1):
        attempt_dir = base_dir / f"attempt-{attempt}"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        started_marker = attempt_dir / "wrapper-started.marker"
        script_args, attempt_env, payload = prepare_attempt(attempt_dir)
        run_env = dict(attempt_env)
        run_env[_STARTED_MARKER_ENV] = str(started_marker)
        run_env["POWERSHELL_UPDATECHECK"] = "Off"
        run_env["POWERSHELL_TELEMETRY_OPTOUT"] = "1"
        cmd = _build_powershell_command(shell, wrapper, script_args)
        last_cmd = cmd
        try:
            result = runner(
                cmd,
                env=run_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            return result, payload
        except subprocess.TimeoutExpired as exc:
            attempts.append(exc)
            started = started_marker.exists()
            attempts_started.append(started)
            started_stalls = sum(attempts_started)
            if attempt == _SPAWN_ATTEMPTS or (started and started_stalls > _STARTED_RERUNS):
                raise PowerShellSpawnTimeout(last_cmd, timeout, attempts, attempts_started) from exc
    raise AssertionError("unreachable")  # pragma: no cover


@pytest.fixture(scope="session")
def preflight_wrapper(tmp_path_factory) -> Path:
    """Write the static preflight wrapper once per session to avoid temp-file AV churn."""
    wrapper = tmp_path_factory.mktemp("wake_word_ps_wrappers") / "preflight.ps1"
    wrapper.write_text(_PREFLIGHT_WRAPPER_SOURCE, encoding="utf-8")
    return wrapper


@pytest.fixture(scope="session")
def mock_build_wrapper(tmp_path_factory) -> Path:
    """Write the static mock-build wrapper once per session to avoid temp-file AV churn."""
    wrapper = tmp_path_factory.mktemp("wake_word_ps_wrappers") / "mock-build.ps1"
    wrapper.write_text(_MOCK_BUILD_WRAPPER_SOURCE, encoding="utf-8")
    return wrapper


@pytest.fixture(params=POWERSHELLS or [None], ids=lambda path: Path(path).stem if path else "no-powershell")
def preflight(request, tmp_path, preflight_wrapper):
    if request.param is None:
        pytest.skip("PowerShell is required to execute Windows build preflight")

    def run(output_name: str, inherited=None, setup_output=None):
        def prepare(attempt_dir: Path):
            marker = attempt_dir / "external-command-called.txt"
            output = attempt_dir / output_name
            extra = setup_output(output) if setup_output is not None else None
            env = {key: value for key, value in os.environ.items() if key not in PACKAGING_FLAGS}
            env.update(inherited or {})
            env["NEKO_BUILD_TEST_MARKER"] = str(marker)
            script_args = [
                "-BuildScript", str(BUILD_SCRIPT),
                "-OutputPath", str(output),
                "-PythonPath", sys.executable,
            ]
            return script_args, env, (marker, output, extra)

        result, (marker, output, extra) = _run_powershell_with_stall_retry(
            request.param, preflight_wrapper, tmp_path, prepare
        )
        assert (output.parent / "wrapper-started.marker").exists(), (
            "Preflight wrapper must write the started marker so stall retries stay honest"
        )
        return result, marker, output, extra

    return run


@pytest.mark.parametrize("flag", PACKAGING_FLAGS)
@pytest.mark.parametrize("value", ["0", "1"])
def test_inherited_packaging_flags_fail_before_clone(preflight, flag, value):
    result, marker, output, _ = preflight("new output", {flag: value})
    assert result.returncode == 91
    assert f"Unset {flag}" in result.stdout
    assert not marker.exists(), "Preflight must fail before any external command"
    assert not output.exists()


@pytest.mark.parametrize("kind", ["nonempty_directory", "file"])
def test_existing_output_is_preserved_and_rejected_before_clone(preflight, kind):
    def setup_output(output: Path) -> Path:
        if kind == "nonempty_directory":
            output.mkdir()
            retained = output / "build-manifest.json"
        else:
            retained = output
        retained.write_bytes(b"existing build evidence")
        return retained

    result, marker, _, retained = preflight("existing output", setup_output=setup_output)
    assert result.returncode == 91
    assert "fresh empty output directory" in result.stdout
    assert not marker.exists(), "Preflight must fail before any external command"
    assert retained.read_bytes() == b"existing build evidence"


def test_clean_preflight_reaches_only_the_blocked_clone(preflight):
    result, marker, output, _ = preflight("clean output", setup_output=lambda path: path.mkdir())
    assert result.returncode == 91
    assert "EXTERNAL_COMMAND_BLOCKED" in result.stdout
    assert marker.read_text() == "git"
    assert list(output.iterdir()) == []


@pytest.mark.parametrize("shell", POWERSHELLS or [None], ids=lambda path: Path(path).stem if path else "no-powershell")
@pytest.mark.parametrize("build_relative", ["b/Release", "b/platform-specific/Release"])
@pytest.mark.parametrize("variant,expected_version,merge,candidates", [
    ("combined", "1.13.8+neko.kws2", "ON", "ON"),
    ("baseline", "1.13.8.dev0+neko.kws2.baseline", "OFF", "OFF"),
    ("merge", "1.13.8.dev0+neko.kws2.merge", "ON", "OFF"),
    ("candidates", "1.13.8.dev0+neko.kws2.candidates", "OFF", "ON"),
])
def test_native_test_build_uses_exact_source_cache(
    tmp_path, mock_build_wrapper, shell, build_relative, variant, expected_version, merge, candidates,
):
    if shell is None:
        pytest.skip("PowerShell is required to execute Windows build flow")

    def prepare(attempt_dir: Path):
        output = attempt_dir / "build output"
        observed = attempt_dir / "native-build.json"
        env = {key: value for key, value in os.environ.items() if key not in PACKAGING_FLAGS}
        env.update(NEKO_TEST_BUILD_RELATIVE=build_relative, NEKO_TEST_BUILD_OBSERVED=str(observed))
        env.update(
            NEKO_TEST_EXPECTED_VERSION=expected_version,
            NEKO_TEST_EXPECTED_MERGE=merge,
            NEKO_TEST_EXPECTED_CANDIDATES=candidates,
            NEKO_TEST_VARIANT=variant,
        )
        script_args = [
            "-BuildScript", str(BUILD_SCRIPT),
            "-OutputPath", str(output),
            "-PythonPath", sys.executable,
            "-Variant", variant,
        ]
        return script_args, env, (output, observed)

    result, (output, observed) = _run_powershell_with_stall_retry(
        shell, mock_build_wrapper, tmp_path, prepare
    )
    assert (output.parent / "wrapper-started.marker").exists(), (
        "Mock build wrapper must write the started marker so stall retries stay honest"
    )
    assert result.returncode == 91
    assert "NATIVE_BUILD_REACHED" in result.stdout, result.stdout + result.stderr
    record = json.loads(observed.read_text(encoding="utf-8"))
    args = record["arguments"]
    assert Path(args[args.index("--build") + 1]) == output / "sherpa-onnx" / build_relative
    assert args[args.index("--config") + 1] == "Release"
    assert args[args.index("--target") + 1:args.index("--parallel")] == [
        "neko-kws-decoder-test", "neko-kws-lifecycle-test",
    ]
    assert '-G "Visual Studio 17 2022" -A x64' in record["configuration"]
    assert not (output / "build-manifest.json").exists()


def test_build_script_fences_python_path_and_native_artifacts():
    script = BUILD_SCRIPT.read_text(encoding="utf-8")
    assert "$wakePython = [IO.Path]::GetFullPath($Python)" in script
    assert "--python $wakePython" in script
    assert "-Filter 'neko-kws-lifecycle-test.exe'" in script
    assert "Expected exactly one native KWS lifecycle executable" in script
    assert "Required native artifact was not copied" in script


def test_powershell_stall_retry_recovers_from_prestart_stalls(tmp_path):
    """Pre-start stalls (no started marker) retry up to _SPAWN_ATTEMPTS in fresh dirs."""
    seen_dirs: list[Path] = []
    seen_calls: list[tuple[list[str], dict]] = []

    def fake_runner(cmd, **kwargs):
        seen_calls.append((cmd, kwargs))
        if len(seen_calls) < _SPAWN_ATTEMPTS:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output="", stderr="")
        return subprocess.CompletedProcess(cmd, 91, "OK", "")

    def prepare(attempt_dir: Path):
        seen_dirs.append(attempt_dir)
        return ["-Variant", "baseline"], {}, attempt_dir

    wrapper = tmp_path / "dummy.ps1"
    wrapper.write_text("", encoding="utf-8")
    result, winning_dir = _run_powershell_with_stall_retry(
        sys.executable, wrapper, tmp_path / "runs", prepare, timeout=5, runner=fake_runner
    )
    assert result.returncode == 91
    assert len(seen_dirs) == _SPAWN_ATTEMPTS
    assert len(set(seen_dirs)) == _SPAWN_ATTEMPTS
    assert winning_dir == seen_dirs[-1]
    cmd, kwargs = seen_calls[0]
    assert ["-NoLogo", "-NoProfile", "-NonInteractive", "-InputFormat", "None"] == cmd[1:6]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["env"]["POWERSHELL_UPDATECHECK"] == "Off"
    assert kwargs["env"]["POWERSHELL_TELEMETRY_OPTOUT"] == "1"


def test_powershell_stall_retry_gives_up_after_spawn_attempts(tmp_path):
    """Exhausting all pre-start stall attempts raises PowerShellSpawnTimeout."""
    calls = 0

    def fake_runner(cmd, **kwargs):
        nonlocal calls
        calls += 1
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output="", stderr="")

    wrapper = tmp_path / "dummy.ps1"
    wrapper.write_text("", encoding="utf-8")
    with pytest.raises(PowerShellSpawnTimeout) as excinfo:
        _run_powershell_with_stall_retry(
            sys.executable,
            wrapper,
            tmp_path / "runs",
            lambda attempt_dir: ([], {}, attempt_dir),
            timeout=5,
            runner=fake_runner,
        )
    assert calls == _SPAWN_ATTEMPTS
    assert isinstance(excinfo.value, subprocess.TimeoutExpired)
    assert excinfo.value.attempts_started == [False] * _SPAWN_ATTEMPTS
    assert "never reached the wrapper script" in str(excinfo.value)


def test_powershell_stall_retry_reruns_started_stall_once_in_fresh_dir(tmp_path):
    """A post-start stall gets one rerun in a clean directory without stale attempt state."""
    calls = 0

    def fake_runner(cmd, **kwargs):
        nonlocal calls
        calls += 1
        marker = Path(kwargs["env"][_STARTED_MARKER_ENV])
        marker.write_text("1", encoding="utf-8")
        output = marker.parent / "build output"
        if calls == 1:
            output.mkdir()
            (output / "partial.tmp").write_text("dirty", encoding="utf-8")
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output="partial", stderr="")
        assert not output.exists(), "Retry must not inherit partial output from killed attempt"
        return subprocess.CompletedProcess(cmd, 91, "NATIVE_BUILD_REACHED", "")

    wrapper = tmp_path / "dummy.ps1"
    wrapper.write_text("", encoding="utf-8")
    result, winning_dir = _run_powershell_with_stall_retry(
        sys.executable,
        wrapper,
        tmp_path / "runs",
        lambda attempt_dir: ([], {}, attempt_dir),
        timeout=5,
        runner=fake_runner,
    )
    assert calls == 2
    assert result.returncode == 91
    assert winning_dir.name == "attempt-2"


def test_powershell_stall_retry_fails_promptly_when_started_hang_repeats(tmp_path):
    """A reproducible in-script hang stops after _STARTED_RERUNS + 1 attempts."""
    calls = 0

    def fake_runner(cmd, **kwargs):
        nonlocal calls
        calls += 1
        Path(kwargs["env"][_STARTED_MARKER_ENV]).write_text("1", encoding="utf-8")
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=f"out-{calls}", stderr="")

    wrapper = tmp_path / "dummy.ps1"
    wrapper.write_text("", encoding="utf-8")
    with pytest.raises(PowerShellSpawnTimeout) as excinfo:
        _run_powershell_with_stall_retry(
            sys.executable,
            wrapper,
            tmp_path / "runs",
            lambda attempt_dir: ([], {}, attempt_dir),
            timeout=5,
            runner=fake_runner,
        )
    assert calls == _STARTED_RERUNS + 1
    assert excinfo.value.attempts_started == [True, True]
    assert "real script hang" in str(excinfo.value)
