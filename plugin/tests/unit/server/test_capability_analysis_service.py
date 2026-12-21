from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from plugin.core.capability_analysis import ANALYZER_VERSION, analyze_capabilities
from plugin.server.application.plugins import capability_analysis_service as analysis
from plugin.server.infrastructure.capability_reports import CapabilityReportStore

pytestmark = pytest.mark.plugin_unit


def _write_plugin(root: Path, *, version: str = "1.0.0", code: str = "self.ctx.push_message()\n") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.toml").write_text(
        f'[plugin]\nid = "demo"\nname = "Demo"\nentry = "demo:Plugin"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (root / "main.py").write_text(code, encoding="utf-8")


def test_source_revision_hashes_file_contents_even_when_size_and_mtime_match(tmp_path: Path):
    root = tmp_path / "demo"
    _write_plugin(root, code="a = 'hello'\n")
    main_py = root / "main.py"
    stat_before = main_py.stat()
    rev1 = analysis.source_revision(root, "1.0.0")

    # Same byte length and explicitly restored mtime_ns: content hash must still differ.
    main_py.write_text("a = 'world'\n", encoding="utf-8")
    os.utime(main_py, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
    rev2 = analysis.source_revision(root, "1.0.0")

    assert rev1 != rev2
    assert rev1["python"] != rev2["python"]

    # Same-length edit to plugin.toml with restored mtime_ns also changes revision.
    manifest = root / "plugin.toml"
    manifest_stat = manifest.stat()
    manifest_text = manifest.read_text(encoding="utf-8").replace('name = "Demo"', 'name = "Test"')
    manifest.write_text(manifest_text, encoding="utf-8")
    os.utime(manifest, ns=(manifest_stat.st_atime_ns, manifest_stat.st_mtime_ns))
    rev3 = analysis.source_revision(root, "1.0.0")

    assert rev2 != rev3
    assert rev2["manifest_sha256"] != rev3["manifest_sha256"]


def test_publish_strips_source_root_and_persists_non_leaking_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    exec_root = tmp_path / "exec_plugins"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))

    gen1 = exec_root / ".g" / "11223344" / "demo"
    _write_plugin(gen1, version="1.0.0")

    store = CapabilityReportStore(tmp_path / "reports")
    runner = analysis.CapabilityAnalysisService(store)
    try:
        runner.reanalyze("demo", gen1, "1.0.0")
        with runner._lock:
            job = runner._jobs["demo"][1]
        job.result(timeout=5)
    finally:
        runner.shutdown()

    persisted = store.read("demo")
    assert persisted is not None
    assert "_source_root" not in persisted
    assert persisted["_source_scope"] == "user:.g/11223344/demo"
    assert "scope" not in persisted["_source"]
    raw_json = store._path("demo").read_text(encoding="utf-8")
    assert str(tmp_path) not in raw_json


def test_same_version_generation_upgrade_never_serves_prior_generation_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    exec_root = tmp_path / "exec_plugins"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))

    gen1 = exec_root / ".g" / "aaaaaaaa" / "demo"
    gen2 = exec_root / ".g" / "bbbbbbbb" / "demo"
    _write_plugin(gen1, version="1.0.0", code="pass\n")
    _write_plugin(gen2, version="1.0.0", code="self.ctx.push_message()\n")

    store = CapabilityReportStore(tmp_path / "reports")
    runner = analysis.CapabilityAnalysisService(store)
    try:
        runner.reanalyze("demo", gen1, "1.0.0")
        with runner._lock:
            job = runner._jobs["demo"][1]
        job.result(timeout=5)

        assert runner.report("demo", gen1, "1.0.0", verify_revision=False)["status"] == "completed"
        # Same version on a different generation must return unavailable even with verify_revision=False.
        gen2_report = runner.report("demo", gen2, "1.0.0", verify_revision=False)
        assert gen2_report["status"] == "unavailable"
        assert runner.report("demo", gen2, "1.0.0", verify_revision=True)["status"] == "unavailable"
    finally:
        runner.shutdown()


def test_pre_v1_fixture_without_source_scope_checks_source_root_scope(tmp_path: Path):
    gen1 = tmp_path / "gen1" / "demo"
    gen2 = tmp_path / "gen2" / "demo"
    _write_plugin(gen1, version="1.0.0")
    _write_plugin(gen2, version="1.0.0")

    store = CapabilityReportStore(tmp_path / "reports")
    store.save(
        "demo",
        {
            **analyze_capabilities(gen1),
            "_analyzer_version": ANALYZER_VERSION,
            "_source": analysis.source_revision(gen1, "1.0.0"),
            "_source_root": str(gen1),
            "version": "1.0.0",
        },
    )
    runner = analysis.CapabilityAnalysisService(store)
    assert runner.report("demo", gen1, "1.0.0", verify_revision=False)["status"] == "completed"
    assert runner.report("demo", gen2, "1.0.0", verify_revision=False)["status"] == "unavailable"
    # Report lacking any scope or _source_root fails closed.
    store.save(
        "demo",
        {
            "status": "completed",
            "capabilities": [],
            "evidence": [],
            "warnings": [],
            "_analyzer_version": ANALYZER_VERSION,
            "version": "1.0.0",
        },
    )
    assert runner.report("demo", gen1, "1.0.0", verify_revision=False)["status"] == "unavailable"
