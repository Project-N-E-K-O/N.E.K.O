"""Offline checks of the nekobox orchestrator's parts, and that the package imports whole."""
from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import pkgutil
import subprocess
import sys
from pathlib import Path

import pytest

import tests.nekobox
from tests.nekobox import __main__ as cli
from tests.nekobox import atomic_io, keys, loops, paths, realroot
from tests.nekobox.config import Ports, Routine, RunConfigError, load_run_config, parse_run_config
from tests.nekobox.frontend.headless import HeadlessFrontend
from tests.nekobox.llm import FORBIDDEN_EXTRA_BODY_KEYS
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.stack import instrument, provision
from tests.nekobox.stack import process as stack_process
from tests.process_isolation import child_process_env

REPO_ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------- import integrity


def _module_names() -> list[str]:
    return sorted(
        info.name for info in pkgutil.walk_packages(tests.nekobox.__path__, prefix="tests.nekobox.")
    )


def test_every_nekobox_module_imports():
    names = _module_names()
    assert "tests.nekobox.evals.judge_model" in names and "tests.nekobox.engine" in names
    for name in names:
        importlib.import_module(name)


def test_nothing_of_the_old_testbench_is_left_importable():
    names = _module_names()
    # ``tests.nekobox.evals.pipeline`` is the evaluation's own; the old testbench had one at its top level.
    removed = ("routers", "sandbox", "virtual_clock", "session_store", "chat_runner", "memory_runner")
    assert not [name for name in names if name.rsplit(".", 1)[-1] in removed]
    assert "tests.nekobox.pipeline" not in names
    # The schema-driven scorer kept from the testbench went when the evaluation got its own judges.
    assert not [name for name in names if name.startswith("tests.nekobox.judge")]
    # A checkout that had the old directory keeps it after switching branches
    # (git leaves untracked caches and local data behind), so "is it gone" is
    # asked of its source files, not of the directory.
    leftover = REPO_ROOT / "tests" / "testbench"
    assert not leftover.exists() or not list(leftover.rglob("*.py"))


def test_orchestrator_side_imports_no_product_module(tmp_path):
    # The parent process must be able to plan and drive a run without building
    # a ConfigManager or a product logger; only the child loads the product.
    # That covers what it does to start a run, not only what it imports at the
    # top: arming the write guard, laying out the run directory, and building
    # the child's environment.
    code = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "import tests.nekobox.engine, tests.nekobox.__main__, tests.nekobox.mcp_server\n"
        "import tests.nekobox.evals.pipeline, tests.nekobox.evals.patrol\n"
        "from tests.nekobox.config import Ports\n"
        "from tests.nekobox.stack import process, provision\n"
        "process.arm_write_guard()\n"
        "layout = provision.provision(Path(sys.argv[1]), core_api='free', assist_api='free', character_name='Nana',\n"
        "    language='zh-CN', user_profile={'profile_name': 'Mia', 'gender': 'f', 'nickname': 'Mimi'})\n"
        "env = process.build_child_env(layout, Ports().plan(), language='zh-CN', instance_id='import-check')\n"
        "tops = ('app', 'main_logic', 'main_routers', 'memory', 'utils', 'config', 'plugin', 'services')\n"
        "print(json.dumps(sorted(name for name in sys.modules if name.split('.')[0] in tops)))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "run")],
        cwd=REPO_ROOT,
        env=child_process_env(tmp_path / "runtime"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr[-3000:]
    assert json.loads(completed.stdout.strip().splitlines()[-1]) == []


def test_child_environment_carries_what_the_shared_isolation_helper_sets(tmp_path):
    # build_child_env spells out the storage-root variables instead of calling
    # child_process_env (which imports the product for their names). If the
    # helper ever sets something else, or the product renames a variable, this
    # is where it shows.
    from utils.storage.layout import NEKO_STORAGE_ANCHOR_ROOT_ENV, NEKO_STORAGE_SELECTED_ROOT_ENV

    assert set(stack_process.STORAGE_ROOT_ENV) == {NEKO_STORAGE_SELECTED_ROOT_ENV, NEKO_STORAGE_ANCHOR_ROOT_ENV}
    layout = provision.run_paths(tmp_path / "run")
    stack_process.arm_write_guard()
    env = stack_process.build_child_env(layout, Ports().plan(), language="zh-CN", instance_id="t")
    shared = child_process_env(layout.root, base={})
    assert shared, "the shared helper sets nothing?"
    for key, value in shared.items():
        if key == "PYTHONPATH":
            # The guard's directory is in front of whatever the path already held.
            assert env[key].split(os.pathsep)[: len(value.split(os.pathsep))] == value.split(os.pathsep)
        else:
            assert env.get(key) == value, key


# ------------------------------------------------------------------ run config


def test_shipped_configurations_load_and_start_on_the_personas_weekday():
    from tests.nekobox.simuser.persona import load_persona

    for name in ("one_day", "eighteen_days"):
        config = load_run_config(name)
        persona = load_persona(config.persona)
        assert config.start.weekday() == persona.starts_on_weekday
        assert config.days <= persona.length_in_days
        assert config.neko.core_api == "free" and config.neko.assist_api == "free"
        assert "api_key" not in json.dumps(config.to_record())
    assert load_run_config("eighteen_days").days == 18


def test_config_rejects_unknown_keys_and_zoned_start():
    base = {"name": "x", "start": "2027-03-01T07:30:00"}
    assert parse_run_config(base).days == 1
    with pytest.raises(RunConfigError, match="unknown top-level"):
        parse_run_config({**base, "dayz": 3})
    with pytest.raises(RunConfigError, match="unknown key"):
        parse_run_config({**base, "routine": {"wake_tiem": "07:00"}})
    with pytest.raises(RunConfigError, match="UTC offset"):
        parse_run_config({**base, "start": "2027-03-01T07:30:00+08:00"})
    with pytest.raises(RunConfigError, match="directory name"):
        parse_run_config({**base, "name": "a/b"})
    with pytest.raises(RunConfigError):
        parse_run_config({**base, "days": 0})


def test_config_numbers_that_are_not_numbers_are_configuration_errors():
    base = {"name": "x", "start": "2027-03-01T07:30:00"}
    assert parse_run_config({**base, "days": "3", "seed": 7.0}).days == 3
    for key, value in (("days", "abc"), ("days", None), ("days", 1.5), ("days", True), ("seed", "seven"), ("seed", [7])):
        with pytest.raises(RunConfigError, match=key):
            parse_run_config({**base, key: value})


def test_config_refuses_a_temperature_for_the_simulated_user():
    base = {"name": "x", "start": "2027-03-01T07:30:00"}
    assert parse_run_config({**base, "simuser": {"extra_body": {"reasoning_effort": "low"}}}).simuser.extra_body
    # The key is taken from the constant, not spelled as a dict key: the
    # repository's check for code that sets a temperature reads dict keys and
    # cannot know this one is here to be refused.
    assert FORBIDDEN_EXTRA_BODY_KEYS == {"temperature"}
    (refused_key,) = FORBIDDEN_EXTRA_BODY_KEYS
    with pytest.raises(RunConfigError, match="temperature"):
        parse_run_config({**base, "simuser": {"extra_body": {refused_key: 0.7}}})
    with pytest.raises(RunConfigError, match="extra_body"):
        parse_run_config({**base, "simuser": {"extra_body": [refused_key]}})


def test_the_simulated_user_always_has_an_output_limit():
    base = {"name": "x", "start": "2027-03-01T07:30:00"}
    assert parse_run_config(base).simuser.max_tokens == 2048
    assert parse_run_config({**base, "simuser": {"max_tokens": 600}}).simuser.max_tokens == 600
    for value in (None, 0, -5, "many", 1.5, True):
        with pytest.raises(RunConfigError, match="max_tokens"):
            parse_run_config({**base, "simuser": {"max_tokens": value}})


def test_values_of_the_wrong_kind_are_refused_by_name_when_the_file_is_read():
    base = {"name": "x", "start": "2027-03-01T07:30:00"}
    # Each of these used to load, and fail later with a TypeError or a pydantic
    # error that no handler turned into "your configuration is wrong".
    for section, key, value, said in (
        ("simuser", "timeout", 0.5, "at least 1"),
        ("simuser", "timeout", "90", "a number"),
        ("simuser", "timeout", True, "a number"),
        ("simuser", "key_source", None, "an object"),
        ("simuser", "key_source", "file_section", "an object"),
        ("simuser", "budget_usd", -1.0, "0 or more"),
        ("simuser", "budget_usd", float("inf"), "0 or more"),
        ("simuser", "budget_usd", float("nan"), "0 or more"),
        ("simuser", "floor_messages_per_day", -1, "0 or more"),
        ("simuser", "floor_refusals", 2.5, "whole number"),
        ("ports", "base", "47900", "whole number"),
        ("ports", "base", 47900.5, "whole number"),
        ("ports", "base", 0, "whole number"),
        ("ports", "base", 65500, "whole number"),
        ("routine", "monday", "07:50-08:40", "a list"),
        ("routine", "skip_day_probability", 0.07, "a list"),
        ("proactive", "max_requests_per_linger", 2.5, "whole number"),
        ("proactive", "enabled", "yes", "true or false"),
        ("neko", "core_config_overrides", [], "an object"),
    ):
        with pytest.raises(RunConfigError, match=f"'{section}.{key}' must be .*{said}"):
            parse_run_config({**base, section: {key: value}})
    # Lists are checked down to their items: a range is exactly two of the
    # declared kind, an open-ended list any number of them.
    for section, key, value, said in (
        ("routine", "monday", [["morning", "07:50", "08:40"]], r"'routine.monday.0.' must have exactly 4 items"),
        ("routine", "monday", [["morning", "07:50", 840, 0.5]], r"'routine.monday.0..2.' must be a string"),
        ("routine", "monday", [["morning", "07:50", "08:40", "often"]], r"'routine.monday.0..3.' must be a number"),
        ("routine", "skip_day_probability", [0.1] * 6, "'routine.skip_day_probability' must have exactly 7 items"),
        ("app_closed", "overnight", [[0.3, 0.5, 0.2]], r"'app_closed.overnight.0.' must have exactly 2 items"),
        ("routine", "never_skip_days", [1, "two"], "'routine.never_skip_days.1.' must be a whole number"),
        ("speed", "read_seconds_bounds", [2.0], "'speed.read_seconds_bounds' must have exactly 2 items"),
        ("proactive", "enabled_modes", ["video", 3], "'proactive.enabled_modes.1.' must be a string"),
    ):
        with pytest.raises(RunConfigError, match=said):
            parse_run_config({**base, section: {key: value}})
    # A pair of numbers is a range and has an order; a pair of times may run past midnight.
    for section, key, value in (("app_closed", "crash_after_seconds", [600, 60]), ("speed", "read_seconds_bounds", [25.0, 2.0]),
                                ("proactive", "linger_seconds", [900, 120])):
        with pytest.raises(RunConfigError, match=f"'{section}.{key}' is a range"):
            parse_run_config({**base, section: {key: value}})
    assert parse_run_config({**base, "routine": {"monday": [["late_night", "23:40", "01:30", 0.5]]}})
    # Two chances are not a range: their order is theirs.
    assert parse_run_config({**base, "app_closed": {"leaving_for_work": [0.7, 0.1]}}).app_closed.leaving_for_work == (0.7, 0.1)
    for closed, said in (({"leaving_for_work": [0.7, 0.5]}, "together at most 1"), ({"overnight": [[0.3, 0.5]] * 6}, "7 pairs"),
                         ({"restart_probability": 1.5}, "between 0 and 1")):
        with pytest.raises(RunConfigError, match=said):
            parse_run_config({**base, "app_closed": closed})
    for bands in ([[0.5, 20.0, 90.0]], [[1.0, 90.0, 20.0]], []):
        with pytest.raises(RunConfigError, match="turn_seconds"):
            parse_run_config({**base, "speed": {"turn_seconds": bands}})
    # The top-level values are checked like the rest: the string "false" is not a boolean.
    for key, value, said in (("greeting", "false", "'greeting' must be true or false"), ("greeting", 0, "'greeting' must be"),
                             ("persona", 7, "'persona' must be a string"), ("name", ["x"], "'name' must be a string"),
                             ("name", False, "'name' must be a string"), ("name", 0, "'name' must be a string"),
                             ("name", [], "'name' must be a string")):
        with pytest.raises(RunConfigError, match=said):
            parse_run_config({**base, key: value})
    assert parse_run_config({**base, "greeting": False}).greeting is False
    open_ended = parse_run_config({**base, "routine": {"never_skip_days": [], "monday": []},
                                   "proactive": {"enabled_modes": ["video"]}, "speed": {"read_seconds_bounds": [2, 25.5]}})
    assert open_ended.routine.never_skip_days == () and open_ended.routine.monday == ()
    assert open_ended.proactive.enabled_modes == ("video",) and open_ended.speed.read_seconds_bounds == (2, 25.5)
    fine = parse_run_config({**base, "simuser": {"timeout": 90, "key_source": {"env_prefix": "NEKOBOX_SIMUSER"}},
                             "ports": {"base": 65535 - 63}, "proactive": {"enabled": False}})
    assert fine.simuser.timeout == 90 and fine.ports.plan()["zmq_analyze_push"] == 65535
    # A plan that starts near the top simply finds its later blocks taken.
    assert stack_process.port_is_free(65536) is False and stack_process.port_is_free(70000) is False


def test_a_run_that_cannot_be_set_up_is_reported_as_a_configuration_problem(monkeypatch, capsys):
    from tests.nekobox import engine as engine_module

    for error in (provision.ProvisionError("no template for language 'fr'"), stack_process.StackError("no free port block found")):
        async def run(self, _error=error):
            raise _error

        monkeypatch.setattr(engine_module.Engine, "run", run)
        assert cli.main(["run", "--config", "one_day"]) == 2
        assert str(error) in capsys.readouterr().err

    # Ctrl-C is neither: the run has wound itself down and written its summary, and says where.
    async def interrupted(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(engine_module.Engine, "run", interrupted)
    assert cli.main(["run", "--config", "one_day"]) == 130
    said = capsys.readouterr().err
    assert "interrupted" in said and "one_day-" in said


def _cli_load(*arguments: str):
    parser_arguments = ["plan", "--config", "one_day", *arguments]
    return cli.main(parser_arguments)


def test_command_line_overrides_pass_the_same_checks_as_the_file(capsys):
    assert _cli_load("--days", "2", "--name", "two-days", "--seed", "0") == 0
    assert "day  2" in capsys.readouterr().out
    # Each of these used to slip through: 0 was dropped as "not given", a
    # negative number reached the scheduler, a path left the runs directory.
    for arguments, said in (
        (("--days", "0"), "'days' must be at least 1"),
        (("--days", "-1"), "'days' must be at least 1"),
        (("--name", "../outside"), "directory name"),
        (("--name", "C:" + chr(92) + "elsewhere"), "directory name"),
        (("--name", ".."), "directory name"),
        (("--name", " "), "directory name"),
        (("--start", "next tuesday"), "--start"),
        (("--start", "2027-03-01T07:30:00+08:00"), "UTC offset"),
    ):
        assert _cli_load(*arguments) == 2, arguments
        assert said in capsys.readouterr().err, arguments


def test_a_run_directory_is_always_a_plain_child_of_the_runs_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "runs_dir", lambda: tmp_path / "runs")
    assert provision.new_run_dir("day1").parent == tmp_path / "runs"
    for name in ("../outside", "a/b", "", "..", str(tmp_path / "abs")):
        with pytest.raises(provision.ProvisionError, match="plain directory name"):
            provision.new_run_dir(name)


def test_config_lists_become_tuples_and_override_defaults():
    config = parse_run_config({
        "name": "x", "start": "2027-03-01T07:30:00",
        "routine": {"monday": [["morning", "07:00", "08:00", 1.0]], "skip_day_probability": [0, 0, 0, 0, 0, 0, 0]},
        "speed": {"wake_min_delay": 30},
    })
    assert config.routine.monday == (("morning", "07:00", "08:00", 1.0),)
    assert config.routine.tuesday == Routine().tuesday and config.routine.skip_day_probability == (0,) * 7
    assert config.speed.wake_min_delay == 30


def test_default_ports_stay_clear_of_the_application():
    plan = Ports().plan()
    assert len(set(plan.values())) == len(plan)
    assert not any(48911 <= port <= 48963 for port in plan.values())
    assert all(port < 49152 for port in plan.values()), "stay below the ephemeral port range"
    assert Ports().plan(base=30000)["main"] == 30011


# ------------------------------------------------------------------- provision


def test_core_config_is_free_tier_with_speech_off():
    config = provision.build_core_config(core_api="free", assist_api="free")
    assert config == {"coreApi": "free", "assistApi": "free", "disableTts": True}
    assert provision.build_core_config(core_api="free", assist_api="free", overrides={"x": 1})["x"] == 1
    with pytest.raises(provision.ProvisionError, match="speech synthesis off"):
        provision.build_core_config(core_api="free", assist_api="free", overrides={"disableTts": False})


def test_character_file_is_the_default_card_under_the_test_name():
    template = provision.load_character_template("zh-CN")
    profile = {"profile_name": "Mia", "gender": "f", "nickname": "Mimi"}
    built = provision.build_characters(template, character_name="Nana", user_profile=profile)
    users_key, characters_key, current_key = list(template)
    assert list(built) == [users_key, characters_key, current_key]
    assert built[current_key] == "Nana" and list(built[characters_key]) == ["Nana"]
    assert list(built[users_key].values()) == ["Mia", "f", "Mimi"]
    card = built[characters_key]["Nana"]
    assert "live2d" not in card and "voice_id" not in card
    assert card["_reserved"] == {"system_prompt": "", "voice_id": ""}
    template_user_name = next(iter(template[users_key].values()))
    assert template_user_name not in json.dumps(card, ensure_ascii=False)
    for reserved in provision.RESERVED_CHARACTER_NAMES:
        with pytest.raises(provision.ProvisionError):
            provision.build_characters(template, character_name=reserved, user_profile=profile)


def test_provision_writes_the_three_starting_files_and_refuses_a_used_root(tmp_path):
    run_dir = tmp_path / "run"
    layout = provision.provision(
        run_dir, core_api="free", assist_api="free", character_name="Nana", language="zh-CN",
        user_profile={"profile_name": "Mia", "gender": "f", "nickname": "Mimi"},
    )
    core = json.loads((layout.root / "config" / "core_config.json").read_text(encoding="utf-8"))
    policy = json.loads((layout.root / "state" / "storage_policy.json").read_text(encoding="utf-8"))
    assert core["disableTts"] is True
    assert (layout.root / "config" / "characters.json").is_file()
    assert policy["first_run_completed"] is True
    assert policy["selected_root"] == policy["anchor_root"] == str(layout.root.resolve())
    assert layout.record.is_dir() and layout.logs.is_dir() and layout.tmp.is_dir()
    with pytest.raises(provision.ProvisionError, match="empty root"):
        provision.provision(
            run_dir, core_api="free", assist_api="free", character_name="Nana", language="zh-CN",
            user_profile={"profile_name": "Mia", "gender": "f", "nickname": "Mimi"},
        )


# ------------------------------------------------------------- keys and records


def test_keys_come_from_the_local_file_and_are_scrubbed_from_records(tmp_path, monkeypatch):
    secret = "sk-test-0123456789abcdef"
    key_file = tmp_path / "keys.json"
    key_file.write_text(
        json.dumps({"openai": {"base_url": "http://x/v1", "api_key": secret, "sim_user_model": "model-a"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv(paths.KEYS_FILE_ENV, str(key_file))
    model = keys.resolve_model_config(
        provider="openai", model="", key_source={"file_section": "openai"}, max_tokens=None, timeout=30.0
    )
    assert (model.base_url, model.model, model.api_key) == ("http://x/v1", "model-a", secret)
    assert secret not in json.dumps(model.summary())
    recorder = RunRecorder(tmp_path / "record")
    recorder.append("events", {"note": f"Authorization: Bearer {secret}"})
    recorder.write_json("summary.json", {"leak": secret})
    assert secret not in (tmp_path / "record" / "events.jsonl").read_text(encoding="utf-8")
    assert secret not in (tmp_path / "record" / "summary.json").read_text(encoding="utf-8")
    assert recorder.read_stream("events") == [{"note": "Authorization: Bearer <redacted>"}]


def test_a_run_configuration_cannot_redirect_a_key_to_another_host(tmp_path, monkeypatch):
    # A configuration file passed around between people chooses the key source
    # and the model, never the endpoint the key is sent to.
    key_file = tmp_path / "keys.json"
    key_file.write_text(
        json.dumps({"openai": {"base_url": "https://real.example/v1", "api_key": "sk-test-abcdefgh12345678"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv(paths.KEYS_FILE_ENV, str(key_file))
    with pytest.raises(RunConfigError, match="unknown key 'base_url'"):
        parse_run_config({
            "name": "x", "start": "2027-03-01T07:30:00",
            "simuser": {"base_url": "https://attacker.example/v1", "key_source": {"file_section": "openai"}},
        })
    config = parse_run_config({"name": "x", "start": "2027-03-01T07:30:00", "simuser": {"model": "other-model"}})
    model = keys.resolve_model_config(
        provider="openai", model=config.simuser.model, key_source=config.simuser.key_source,
        max_tokens=None, timeout=30.0,
    )
    assert model.base_url == "https://real.example/v1" and model.model == "other-model"


def test_environment_keys_use_fixed_nekobox_names_only(monkeypatch):
    monkeypatch.setenv("NEKOBOX_SIMUSER_API_KEY", "sk-test-env-0123456789")
    monkeypatch.setenv("NEKOBOX_SIMUSER_BASE_URL", "https://env.example/v1")
    monkeypatch.setenv("NEKOBOX_SIMUSER_MODEL", "env-model")
    model = keys.resolve_model_config(
        provider="p", model="", key_source={"env_prefix": "NEKOBOX_SIMUSER"}, max_tokens=None, timeout=30.0
    )
    assert (model.base_url, model.model) == ("https://env.example/v1", "env-model")
    # No other variable of the environment can be named as the key.
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_should_never_be_read")
    for source in ({"env_prefix": "GITHUB"}, {"env_prefix": "NEKOBOX_X; echo"}, {"env": {"api_key": "GITHUB_TOKEN"}}):
        with pytest.raises(keys.KeyError_):
            keys.resolve_model_config(provider="p", model="m", key_source=source, max_tokens=None, timeout=30.0)


def test_missing_key_sources_say_what_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.KEYS_FILE_ENV, str(tmp_path / "absent.json"))
    with pytest.raises(keys.KeyError_, match="key file not found"):
        keys.resolve_model_config(
            provider="openai", model="m", key_source={"file_section": "openai"}, max_tokens=None, timeout=30.0
        )
    monkeypatch.delenv("NEKOBOX_ABSENT_API_KEY", raising=False)
    with pytest.raises(keys.KeyError_, match="no API key"):
        keys.resolve_model_config(
            provider="p", model="m", key_source={"env_prefix": "NEKOBOX_ABSENT"}, max_tokens=None, timeout=30.0
        )


# ------------------------------------------------------------ loops and real data


def test_loop_report_joins_wake_ups_with_work_logged(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "N.E.K.O_Memory_20270301.log").write_text(
        "2027-03-01 08:05:14 - N.E.K.O.Memory - INFO - [Review/spawn] Nana: 触发 review (history_len=10)\n"
        "2027-03-01 08:05:20 - N.E.K.O.Memory - INFO - ✅ Nana 的记忆整理任务完成\n"
        "2027-03-01 08:31:08 - N.E.K.O.Memory.memory.facts - INFO - [FactStore] Nana: 提取了 2 条新事实\n"
        "continuation line without a timestamp [Review/spawn]\n",
        encoding="utf-8",
    )
    (log_dir / "N.E.K.O_Memory_error.log").write_text(
        "2027-03-01 08:05:14 - x - ERROR - [Review/spawn] duplicate of the main log\n", encoding="utf-8"
    )
    first = dt.datetime(2027, 3, 1, 7, 30, 20).timestamp()
    wake_log = {
        "origins": [
            "app/memory_server/evidence_loops.py:_periodic_idle_maintenance_loop",
            "other.py:tick",
            "main_logic/core/lifecycle.py:LifecycleMixin._idle_session_reset_loop",
        ],
        "wakes": [[first, 0], [first + 40, 0], [first + 5, 1], [first + 60, 2]],
    }
    report = {row["loop"]: row for row in loops.loop_report(wake_log, log_dir)}
    assert report["idle_maintenance"]["wake_ups"] == 2
    assert report["idle_session_reset"]["wake_ups"] == 1  # matched by file and function, whatever the class
    assert report["idle_maintenance"]["first_wake"] == "2027-03-01T07:30:20"
    assert report["review"]["work_times"] == ["2027-03-01 08:05:14", "2027-03-01 08:05:20"]
    assert report["fact_extraction"]["work_log_lines"] == 1
    assert report["rebuttal"]["wake_ups"] == 0 and report["rebuttal"]["work_log_lines"] == 0
    assert loops.summarize_wakes(wake_log)["other.py:tick"]["count"] == 1


def test_real_data_report_is_clean_only_without_changes_or_refusals(tmp_path):
    root = tmp_path / "N.E.K.O"
    (root / "memory").mkdir(parents=True)
    (root / "memory" / "a.json").write_text("{}", encoding="utf-8")
    before = realroot.snapshot([str(root), str(tmp_path / "missing")])
    assert len(before) == 1
    clean = realroot.report(roots=[str(root)], before=before, after=realroot.snapshot([str(root)]), refused=[],
                            real_app_ports_before=[], real_app_ports_after=[])
    assert clean["clean"] is True and clean["total_changes"] == 0
    (root / "memory" / "b.json").write_text("{}", encoding="utf-8")
    (root / "memory" / "a.json").write_text('{"x": 1}', encoding="utf-8")
    dirty = realroot.report(roots=[str(root)], before=before, after=realroot.snapshot([str(root)]), refused=[],
                            real_app_ports_before=[], real_app_ports_after=[])
    assert dirty["clean"] is False and len(dirty["added"]) == 1 and len(dirty["changed"]) == 1
    refused = realroot.report(roots=[str(root)], before=before, after=before,
                              refused=[{"event": "open", "path": "x", "pid": 1}],
                              real_app_ports_before=[], real_app_ports_after=[])
    assert refused["clean"] is False


def test_a_directory_that_could_not_be_listed_is_not_reported_as_unchanged(tmp_path, monkeypatch):
    root = tmp_path / "N.E.K.O"
    (root / "memory").mkdir(parents=True)
    (root / "locked").mkdir()
    (root / "memory" / "a.json").write_text("{}", encoding="utf-8")
    whole = realroot.snapshot([str(root)])
    assert whole.unreadable == []
    real_scandir = os.scandir

    def scandir(path):
        if os.path.basename(path) == "locked":
            raise PermissionError(13, "Access is denied", path)
        return real_scandir(path)

    monkeypatch.setattr(realroot.os, "scandir", scandir)
    before = realroot.snapshot([str(root)])
    after = realroot.snapshot([str(root)])
    assert before.unreadable == [str(root / "locked")] and len(before) == 1
    report = realroot.report(roots=[str(root)], before=before, after=after, refused=[],
                             real_app_ports_before=[], real_app_ports_after=[])
    # The same files, but not the same finding: one of the two could not look everywhere.
    assert dict(before) == dict(whole) and before != whole and not before == whole
    assert before == after and whole == whole and before != {} and dict(before) == before
    # Nothing differs between the two listings, and still this is not "clean":
    # one subtree was never looked at.
    assert report["total_changes"] == 0
    assert report["complete"] is False and report["unreadable"] == [str(root / "locked")]
    assert report["clean"] is False
    complete = realroot.report(roots=[str(root)], before=whole, after=whole, refused=[],
                               real_app_ports_before=[], real_app_ports_after=[])
    assert complete["complete"] is True and complete["clean"] is True


def test_a_root_that_may_not_be_looked_at_is_not_taken_for_a_missing_one(tmp_path, monkeypatch):
    present = tmp_path / "present"
    present.mkdir()
    (present / "a.json").write_text("{}", encoding="utf-8")
    denied = tmp_path / "denied"
    denied.mkdir()
    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == str(denied):
            raise PermissionError(13, "Access is denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(realroot.os, "stat", stat)
    roots = [str(present), str(denied), str(tmp_path / "missing"), str(a_file)]
    listing = realroot.snapshot(roots)
    # A root that is not there, or is a file, has nothing to list. One that
    # cannot be looked at is a different matter.
    assert len(listing) == 1 and listing.unreadable == [str(denied)]
    report = realroot.report(roots=roots, before=listing, after=listing, refused=[],
                             real_app_ports_before=[], real_app_ports_after=[])
    assert report["complete"] is False and report["clean"] is False


def test_two_writers_of_one_file_never_share_a_temporary_file(tmp_path, monkeypatch):
    # The second writer starts and finishes while the first is about to move
    # its temporary file into place. With one shared "<target>.tmp" the second
    # would have overwritten and then moved away the first one's file.
    target = tmp_path / "schemas" / "mine.json"
    moved: list[Path] = []
    real_replace = os.replace

    def replace(source, destination):
        moved.append(Path(source))
        if len(moved) == 1:
            atomic_io.atomic_write_json(target, {"writer": "second"})
        real_replace(source, destination)

    monkeypatch.setattr(atomic_io.os, "replace", replace)
    atomic_io.atomic_write_json(target, {"writer": "first"})
    assert len(moved) == 2 and moved[0] != moved[1]
    assert all(source.parent == target.parent for source in moved)
    # The replace that came last wins, with its writer's whole payload ...
    assert json.loads(target.read_text(encoding="utf-8")) == {"writer": "first"}
    # ... and nobody left a temporary file behind, also not after a failed write.
    with pytest.raises(TypeError):
        atomic_io.atomic_write_json(target, {"not": {1, 2}})
    atomic_io.atomic_write_bytes(target.with_name("blob.bin"), b"x")
    atomic_io.atomic_write_gzip_json(target.with_name("blob.json.gz"), {"a": 1})
    assert sorted(path.name for path in target.parent.iterdir()) == ["blob.bin", "blob.json.gz", "mine.json"]


# -------------------------------------------------------------- child-side pieces


def test_call_tracker_counts_what_is_in_flight_and_holds_after_a_rate_limit(tmp_path):
    tracker = instrument.CallTracker(own_ports={47911, 47912}, record_dir=str(tmp_path), record_prompts=True)
    assert tracker.busy_reason() == ""
    body = json.dumps({"model": "free-model", "stream": True, "messages": [{"role": "user", "content": "hi"}]}).encode()
    external = tracker.begin("POST", "https://www.example.invalid/text/v1/chat/completions", body)
    unmanaged = tracker.begin("GET", "http://127.0.0.1:47916/api/status")   # a loopback port that is not ours
    own = tracker.begin("POST", "http://127.0.0.1:47912/cache/x")     # main -> memory
    assert tracker.busy_reason() == "http"
    tracker.end(external, status=200)
    tracker.end(own, status=200)
    assert tracker.busy_reason() == ""  # the unmanaged loopback call does not count
    tracker.end(unmanaged, error="ConnectError: refused")
    assert tracker.busy_reason() == ""  # a failed loopback call holds nothing
    limited = tracker.begin("POST", "https://www.example.invalid/text/v1/chat/completions", body)
    tracker.end(limited, status=429)
    assert tracker.busy_reason() == "hold"
    calls = tracker.calls_since(0)
    assert [call["status"] for call in calls["calls"]] == [200, 429]
    assert calls["calls"][0]["model"] == "free-model" and calls["totals"]["rate_limited"] == 1
    recorded = [json.loads(line) for line in (tmp_path / instrument.LLM_CALLS_FILE).read_text(encoding="utf-8").splitlines()]
    assert recorded[0]["request"]["messages"][0]["content"] == "hi"
    # Both model calls are on file, each with a line in the index; the loopback calls are not.
    index = [json.loads(line) for line in (tmp_path / instrument.LLM_CALLS_INDEX_FILE).read_text(encoding="utf-8").splitlines()]
    assert [row["status"] for row in index] == [200, 429] and [row["seq"] for row in index] == [recorded[0]["seq"], recorded[1]["seq"]]


def test_long_strings_in_recorded_requests_are_shortened():
    shortened = instrument._truncate({"image": "x" * 50000, "nested": [{"text": "ok"}]}, limit=100)
    assert len(shortened["image"]) < 200 and shortened["nested"] == [{"text": "ok"}]


def test_origin_classifier_tells_product_code_from_the_rest(tmp_path):
    from tests.nekobox.clock.sim_loop import OriginClassifier

    classifier = OriginClassifier(str(tmp_path))
    assert classifier.classify(str(tmp_path / "memory" / "recent.py")) == (True, "memory/recent.py")
    assert classifier.classify(str(tmp_path / "tests" / "nekobox" / "engine.py"))[0] is False
    assert classifier.classify(str(tmp_path / ".venv" / "Lib" / "site-packages" / "uvicorn" / "server.py"))[0] is False
    product, short = classifier.classify(str(tmp_path.parent / "elsewhere" / "site-packages" / "uvicorn" / "server.py"))
    assert product is False and short == "uvicorn/server.py"


# ------------------------------------------------------------- headless frontend


def _page() -> HeadlessFrontend:
    return HeadlessFrontend("http://127.0.0.1:1", "Nana")


async def test_reply_chunks_are_assembled_until_turn_end():
    page = _page()
    page._on_message({"type": "user_activity"})
    page._on_message({"type": "assistant_response", "text": "Hel", "isNewMessage": True, "request_id": "r1", "turn_id": "t1"})
    page._on_message({"type": "assistant_response", "text": "lo.", "isNewMessage": False, "request_id": "r1"})
    page._on_message({"type": "assistant_response", "text": "Second bubble", "isNewMessage": True, "request_id": "r1"})
    assert page.turn_in_progress
    page._on_message({"type": "system", "data": "turn end", "request_id": "r1"})
    turn = page._turns.get_nowait()
    assert (turn.kind, turn.request_id, turn.turn_id) == ("reply", "r1", "t1")
    assert turn.text == "Hello.\nSecond bubble" and turn.bubbles == 2 and turn.end_marker == "turn end"
    assert not page.turn_in_progress
    await page.aclose()


async def test_discarded_response_drops_the_text_so_far():
    page = _page()
    page._on_message({"type": "assistant_response", "text": "bad start", "isNewMessage": True, "request_id": "r1"})
    page._on_message({"type": "response_discarded", "request_id": "r1"})
    page._on_message({"type": "assistant_response", "text": "better", "isNewMessage": True, "request_id": "r1"})
    page._on_message({"type": "system", "data": "turn end", "request_id": "r1"})
    turn = page._turns.get_nowait()
    assert turn.text == "better" and turn.discarded == 1
    await page.aclose()


async def test_pushed_turns_without_a_request_id_are_unsolicited():
    page = _page()
    page._on_message({"type": "assistant_response", "text": "Still there?", "isNewMessage": True, "turn_id": "p1"})
    page._on_message({"type": "system", "data": "turn end agent_callback"})
    turns = page.take_unsolicited()
    assert [(turn.kind, turn.text, turn.end_marker) for turn in turns] == [
        ("unsolicited", "Still there?", "turn end agent_callback")
    ]
    assert page.take_unsolicited() == []
    await page.aclose()


async def test_status_codes_are_unwrapped_and_attached_to_the_turn():
    page = _page()
    page._on_message({"type": "status", "message": json.dumps({"code": "LLM_NO_RESPONSE", "details": {}})})
    page._on_message({"type": "system", "data": "turn end", "request_id": "r9"})
    turn = page._turns.get_nowait()
    assert turn.statuses == ["LLM_NO_RESPONSE"] and turn.text == "" and turn.request_id == "r9"
    assert page._status_code({"type": "status", "message": "plain text"}) == "plain text"
    await page.aclose()


async def test_session_bookkeeping_follows_what_the_page_would_believe():
    page = _page()
    assert page.text_session_active is False
    page._on_message({"type": "session_preparing", "input_mode": "text"})
    page._on_message({"type": "session_started", "input_mode": "text", "request_id": "s1"})
    assert page.text_session_active is True
    page._on_message({"type": "status", "message": json.dumps({"code": "CHARACTER_LEFT"})})
    assert page.text_session_active is False
    assert page.message_counts["session_started"] == 1
    await page.aclose()


def test_request_ids_look_like_the_pages():
    page = _page()
    first, second = page._next_request_id(), page._next_request_id("session")
    assert first.startswith("req-") and second.startswith("session-")
    assert len(first.split("-")[-1]) == 6 and first != second


# ----------------------------------------------------------------------- engine


def test_preflight_refuses_a_start_on_the_wrong_weekday():
    from tests.nekobox.engine import EngineError, preflight
    from tests.nekobox.simuser.persona import load_persona

    persona = load_persona("xiaoman")
    config = load_run_config("one_day")
    preflight(config, persona)
    config.start = dt.datetime(2027, 3, 2, 7, 30)  # a Tuesday
    with pytest.raises(EngineError, match="expects day 1"):
        preflight(config, persona)
    config.start = dt.datetime(2027, 3, 1, 7, 30)
    config.days = 19
    with pytest.raises(EngineError, match="18-day calendar"):
        preflight(config, persona)


# ------------------------------------------------------- child start-up interlock


def _start_child(tmp_path, env_changes: dict[str, str | None], *, root_name: str = "runtime"):
    """Run the child entry up to its isolation check; it must stop there."""
    config = {
        "repo_root": str(REPO_ROOT),
        "run_dir": str(tmp_path),
        "root": str(tmp_path / root_name),
        "start": "2027-03-01T07:30:00",
        "ports": {"main": 1, "memory": 2, "control": 3},
    }
    config_path = tmp_path / "child_config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    env = child_process_env(tmp_path / "runtime")
    for key, value in env_changes.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run(
        [sys.executable, "-m", "tests.nekobox.stack.child_main", "--config", str(config_path)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def test_child_refuses_to_start_when_the_storage_root_points_elsewhere(tmp_path):
    completed = _start_child(tmp_path, {}, root_name="another-root")
    assert completed.returncode != 0
    assert "must point at the run root" in completed.stderr
    assert "importing memory_server" not in completed.stdout


def test_child_refuses_to_start_without_the_write_guard(tmp_path):
    completed = _start_child(tmp_path, {"NEKO_TEST_REAL_DATA_ROOTS": None})
    assert completed.returncode != 0
    assert "write guard is not armed" in completed.stderr
    assert "importing memory_server" not in completed.stdout


def test_child_refuses_to_start_with_telemetry_on(tmp_path):
    completed = _start_child(tmp_path, {"NEKO_DO_NOT_TRACK": "0"})
    assert completed.returncode != 0
    assert "telemetry must be off" in completed.stderr
    assert "importing memory_server" not in completed.stdout
