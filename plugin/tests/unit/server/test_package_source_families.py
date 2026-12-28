from __future__ import annotations

import asyncio
from contextvars import ContextVar
import dataclasses
import json
import math

from fastapi import FastAPI
import httpx2 as httpx
import pytest

from plugin.server.infrastructure import package_sources as sources
from plugin.server.routes import market_bridge as bridge
from tests.fake_clock import patch_module_clock

pytestmark = pytest.mark.plugin_unit
GITHUB_URL = "https://github.com/example/plugin/releases/download/v1/plugin.neko-plugin"
SIMPLE_URL = "https://pypi.org/simple/iniconfig/"
PYPI_IDS = [key for key, _ in sources.PYPI_INDEX_SOURCES]


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "preferences_path", lambda: tmp_path / "market-download.json")
    monkeypatch.setattr(bridge, "_DOWNLOAD_PREFERENCES_LOCK", asyncio.Lock())
    monkeypatch.setattr(sources, "_last_pypi_probe", None)
    monkeypatch.setattr(sources, "_pypi_probe_lock", None)
    sources._routes.clear()
    monkeypatch.setattr(sources, "_loaded", True)
    yield
    sources._routes.clear()


# What ``time.monotonic()`` reads inside one probe. Every probe is its own task
# and so has its own copy: answering one route takes no time on the others.
_probe_clock: ContextVar[float] = ContextVar("probe_clock", default=0.0)


class FakeIndex:
    """Answers simple-page probes; ``fail`` names the routes that error.

    ``delay`` really waits, for tests about timeouts and overlapping callers.
    ``latency`` is what the product measures, for tests that compare routes
    (see ``make_fastest``): a real wait there lets a stalled machine decide
    which route is the fastest.
    """

    def __init__(self, *, fail=(), status=None, body=None, delay=0.0):
        self.fail = set(fail)
        self.status = status or {}
        self.body = body or {}
        self.delay = delay
        self.latency: dict[str, float] = {}
        self.requests: list[str] = []

    def client(self):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            self.requests.append(url)
            source_id = next(key for key, base in sources.PYPI_INDEX_SOURCES if url.startswith(base))
            if source_id in self.fail:
                raise httpx.ConnectError("refused", request=request)
            page = self.body.get(source_id, b'<a href="../../packages/x/iniconfig-2.0.0-py3-none-any.whl#sha256=00">')
            return httpx.Response(self.status.get(source_id, 200), content=page)

        async def async_handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            source_id = next(key for key, base in sources.PYPI_INDEX_SOURCES if url.startswith(base))
            delay = self.delay.get(source_id, 0.0) if isinstance(self.delay, dict) else self.delay
            if delay:
                await asyncio.sleep(delay)
            _probe_clock.set(_probe_clock.get() + self.latency.get(source_id, 0.0))
            return handler(request)

        return httpx.AsyncClient(transport=httpx.MockTransport(async_handler))


@pytest.fixture
def index(monkeypatch):
    fake = FakeIndex()
    client = fake.client()

    async def shared_client():
        return client

    monkeypatch.setattr(sources, "package_http_client", shared_client)
    return fake


def make_fastest(index, monkeypatch, fastest):
    """Have the probes measure ``fastest`` as the quickest route, however long they really take."""
    index.latency = {key: 0.01 if key == fastest else 0.15 for key in PYPI_IDS}
    patch_module_clock(monkeypatch, sources, monotonic=_probe_clock.get)


# -- families: matching and rewriting ---------------------------------------------------------

def test_each_family_matches_its_own_origin_only():
    assert sources.family_for(GITHUB_URL) is sources.GITHUB_FAMILY
    assert sources.family_for(SIMPLE_URL) is sources.PYPI_FAMILY
    for url in [
        "https://example.com/file",
        "https://user:password@github.com/a/releases/download/b/c",
        "http://pypi.org/simple/six/",
        "https://pypi.org/project/six/",
        "https://files.pythonhosted.org/packages/aa/bb/six-1.0-py3-none-any.whl",
        "https://user@pypi.org/simple/six/",
    ]:
        assert sources.family_for(url) is None, url


def test_github_mirrors_prefix_and_pypi_mirrors_rebase():
    assert sources.GITHUB_FAMILY.mirror_url("gh-proxy-org", GITHUB_URL) == "https://gh-proxy.org/" + GITHUB_URL
    assert (sources.PYPI_FAMILY.mirror_url("pypi-aliyun", SIMPLE_URL)
            == "https://mirrors.aliyun.com/pypi/simple/iniconfig/")
    with pytest.raises(ValueError):
        sources.PYPI_FAMILY.mirror_url("pypi-aliyun", "https://example.com/simple/iniconfig/")


def test_route_ids_of_the_families_do_not_overlap():
    github = {key for key, _ in sources.GITHUB_DOWNLOAD_SOURCES}
    pypi = set(PYPI_IDS)
    assert github.isdisjoint(pypi) and len(pypi) == len(PYPI_IDS)
    assert not (sources.GITHUB_FAMILY.retired_ids | sources.PYPI_FAMILY.retired_ids) & (github | pypi)


def test_github_candidates_are_unchanged_by_the_families():
    preferences = sources.DownloadPreferences(specified_pypi_source_id="pypi-ustc")
    auto = sources.download_candidates(GITHUB_URL, preferences)
    assert [key for key, _ in auto] == [key for key, _ in sources.GITHUB_DOWNLOAD_SOURCES]
    assert auto[0] == ("github-direct", GITHUB_URL)
    assert all(url == prefix + GITHUB_URL for (_, url), (_, prefix) in zip(auto[1:], sources.GITHUB_DOWNLOAD_SOURCES[1:]))
    # PyPI measurements never reorder GitHub routes.
    for key in PYPI_IDS:
        sources._record(sources.RouteObservation(key, latency=0.01), sources.time.time())
    assert sources.download_candidates(GITHUB_URL, preferences) == auto


def test_each_family_uses_its_own_specified_mirror():
    preferences = sources.DownloadPreferences(
        mode="specified", specified_source_id="cdn-gh-proxy-org", specified_pypi_source_id="pypi-tencent",
    )
    assert sources.download_candidates(GITHUB_URL, preferences) == [
        ("cdn-gh-proxy-org", "https://cdn.gh-proxy.org/" + GITHUB_URL)]
    pypi = sources.PYPI_FAMILY
    assert pypi.mirror_url(preferences.specified_for(pypi), SIMPLE_URL) == (
        "https://mirrors.cloud.tencent.com/pypi/simple/iniconfig/")


def test_pypi_urls_are_not_downloaded_through_mirrors():
    # uv fetches PyPI files; routing one here would record a pypi-direct measurement.
    for mode in ("auto", "direct", "specified"):
        assert sources.download_candidates(SIMPLE_URL, sources.DownloadPreferences(mode=mode)) == [
            ("pypi.org", SIMPLE_URL)]


# -- preferences --------------------------------------------------------------------------------

def test_a_file_from_before_the_families_reads_as_the_github_mirror():
    sources.preferences_path().write_text(
        '{"mode": "specified", "specified_source_id": "edgeone-gh-proxy-org"}', encoding="utf-8")
    assert sources.load_preferences() == (sources.DownloadPreferences(
        mode="specified", specified_source_id="edgeone-gh-proxy-org",
        specified_pypi_source_id=sources.PYPI_AUTO_SOURCE_ID), True)


def test_the_default_pypi_choice_measures_the_routes_rather_than_naming_a_mirror():
    assert sources.DownloadPreferences().specified_pypi_source_id == sources.PYPI_AUTO_SOURCE_ID
    assert sources.validate_preferences("specified", "gh-proxy-org").specified_pypi_source_id == (
        sources.PYPI_AUTO_SOURCE_ID)
    # Saved and read back like a mirror id.
    sources.save_preferences(sources.DownloadPreferences(mode="specified", specified_pypi_source_id="pypi-auto"))
    assert sources.load_preferences()[0].specified_pypi_source_id == "pypi-auto"


def test_saved_file_round_trips_and_keeps_the_keys_old_versions_read():
    preferences = sources.DownloadPreferences(
        mode="direct", specified_source_id="gh-proxy-org", specified_pypi_source_id="pypi-aliyun")
    sources.save_preferences(preferences)
    saved = json.loads(sources.preferences_path().read_text(encoding="utf-8"))
    # What a version before the families reads: these two keys, extra keys ignored.
    assert sources.validate_preferences(saved["mode"], saved["specified_source_id"]).specified_source_id == "gh-proxy-org"
    assert sources.load_preferences() == (preferences, True)


@pytest.mark.parametrize("pypi_value", ["pypi-gone", 42, ["pypi-tuna"]])
def test_an_unusable_pypi_mirror_keeps_the_github_choice(pypi_value):
    sources.preferences_path().write_text(json.dumps({
        "mode": "specified", "specified_source_id": "gh-proxy-org", "specified_pypi_source_id": pypi_value,
    }), encoding="utf-8")
    assert sources.load_preferences() == (sources.DownloadPreferences(
        mode="specified", specified_source_id="gh-proxy-org"), True)


def test_a_retired_pypi_mirror_falls_back_to_the_default(monkeypatch):
    retiring = dataclasses.replace(sources.PYPI_FAMILY, retired_ids=frozenset({"pypi-old"}))
    monkeypatch.setattr(sources, "PYPI_FAMILY", retiring)
    assert sources.validate_preferences("auto", "gh-proxy-com", "pypi-old").specified_pypi_source_id == "pypi-auto"
    with pytest.raises(ValueError):
        sources.validate_preferences("auto", "gh-proxy-com", "pypi-unknown")


async def test_an_old_page_saving_keeps_the_saved_pypi_mirror_and_a_new_page_sets_it():
    sources.save_preferences(sources.DownloadPreferences(specified_pypi_source_id="pypi-ustc"))
    app = FastAPI()
    app.include_router(bridge.router)
    params = {"token": bridge.get_bridge_token()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
        old_page = await client.put("/market/download-preferences", params=params, json={
            "mode": "specified", "specified_source_id": "gh-proxy-org",
        })
        assert old_page.json()["specified_pypi_source_id"] == "pypi-ustc"
        new_page = await client.put("/market/download-preferences", params=params, json={
            "mode": "specified", "specified_source_id": "gh-proxy-org", "specified_pypi_source_id": "pypi-aliyun",
        })
        assert new_page.json()["specified_pypi_source_id"] == "pypi-aliyun"
        rejected = await client.put("/market/download-preferences", params=params, json={
            "mode": "specified", "specified_source_id": "gh-proxy-org", "specified_pypi_source_id": "evil.example",
        })
        assert rejected.status_code == 422
        current = await client.get("/market/download-preferences", params=params)
    assert current.json()["specified_pypi_source_id"] == "pypi-aliyun"
    assert sources.load_preferences()[0].specified_pypi_source_id == "pypi-aliyun"


async def test_a_save_without_a_pypi_mirror_is_refused_while_the_file_is_unreadable(monkeypatch):
    sources.save_preferences(sources.DownloadPreferences(specified_pypi_source_id="pypi-ustc"))
    saved = sources.preferences_path().read_bytes()
    real_read = sources.read_json_tolerating_replace

    def unreadable(path):
        if path == sources.preferences_path():
            raise PermissionError(13, "Permission denied", str(path))
        return real_read(path)

    monkeypatch.setattr(sources, "read_json_tolerating_replace", unreadable)
    app = FastAPI()
    app.include_router(bridge.router)
    params = {"token": bridge.get_bridge_token()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
        refused = await client.put("/market/download-preferences", params=params, json={
            "mode": "direct", "specified_source_id": "gh-proxy-org",
        })
        assert refused.status_code == 503
        # The plugin manager tells this apart from other failures by the code.
        assert refused.json()["detail"]["code"] == "download_preferences_unreadable"
        assert sources.preferences_path().read_bytes() == saved
        # A page that sends every field states the whole choice and is saved.
        complete = await client.put("/market/download-preferences", params=params, json={
            "mode": "direct", "specified_source_id": "gh-proxy-org", "specified_pypi_source_id": "pypi-aliyun",
        })
        assert complete.status_code == 200
        # A first write writes nothing over a file that counts as configured.
        first = await client.put("/market/download-preferences", params=params, json={
            "mode": "auto", "specified_source_id": "gh-proxy-com", "initialize_only": True,
        })
        assert first.status_code == 200
    monkeypatch.setattr(sources, "read_json_tolerating_replace", real_read)
    assert sources.load_preferences() == (sources.DownloadPreferences(
        mode="direct", specified_source_id="gh-proxy-org", specified_pypi_source_id="pypi-aliyun"), True)


# -- PyPI index selection -----------------------------------------------------------------------

async def test_direct_and_specified_modes_do_not_probe(index):
    assert await sources.select_pypi_index_url(sources.DownloadPreferences(mode="direct")) == "https://pypi.org/simple"
    assert await sources.select_pypi_index_url(sources.DownloadPreferences(
        mode="specified", specified_pypi_source_id="pypi-aliyun")) == "https://mirrors.aliyun.com/pypi/simple"
    assert index.requests == []


async def test_specified_mode_with_the_default_pypi_choice_probes_like_auto(index, monkeypatch):
    make_fastest(index, monkeypatch, "pypi-ustc")
    url = await sources.select_pypi_index_url(sources.DownloadPreferences(
        mode="specified", specified_source_id="gh-proxy-org"))
    assert url == "https://mirrors.ustc.edu.cn/pypi/simple"
    assert sorted(index.requests) == sorted(base + "iniconfig/" for _, base in sources.PYPI_INDEX_SOURCES)


async def test_a_file_without_a_pypi_choice_probes_in_specified_mode(index, monkeypatch):
    # A user who picked a GitHub mirror before the PyPI family existed.
    sources.preferences_path().write_text(
        '{"mode": "specified", "specified_source_id": "gh-proxy-org"}', encoding="utf-8")
    make_fastest(index, monkeypatch, "pypi-aliyun")
    assert await sources.select_pypi_index_url() == "https://mirrors.aliyun.com/pypi/simple"
    assert index.requests


async def test_saved_preferences_are_used_when_none_are_given(index):
    sources.save_preferences(sources.DownloadPreferences(mode="specified", specified_pypi_source_id="pypi-tencent"))
    assert await sources.select_pypi_index_url() == "https://mirrors.cloud.tencent.com/pypi/simple"


async def test_auto_mode_probes_every_route_and_takes_the_fastest(index, monkeypatch):
    make_fastest(index, monkeypatch, "pypi-tuna")
    url = await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert sorted(index.requests) == sorted(base + "iniconfig/" for _, base in sources.PYPI_INDEX_SOURCES)
    assert url == "https://pypi.tuna.tsinghua.edu.cn/simple"
    assert {key: sources._routes[key].latency for key in PYPI_IDS} == index.latency
    assert all(sources._routes[key].samples == 1 for key in PYPI_IDS)
    persisted = json.loads(sources.route_stats_path().read_text(encoding="utf-8"))["routes"]
    assert set(PYPI_IDS) <= set(persisted)


async def test_a_failing_route_is_penalised_and_not_selected(index):
    index.fail = {"pypi-direct", "pypi-tuna"}
    index.status = {"pypi-aliyun": 503}
    index.body = {"pypi-ustc": b"<html>maintenance</html>"}
    url = await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert url == "https://mirrors.cloud.tencent.com/pypi/simple"
    for key in ["pypi-direct", "pypi-tuna", "pypi-aliyun", "pypi-ustc"]:
        assert sources._routes[key].failures == 1.0 and sources._routes[key].latency is None
    assert sources._routes["pypi-tencent"].failures == 0.0


async def test_probing_is_skipped_while_fresh_and_retried_only_after_an_interval(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 5
    now[0] += sources.PYPI_PROBE_RETRY_SECONDS + 1
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 5, "fresh measurements are reused"
    now[0] += sources.PYPI_PROBE_FRESH_SECONDS
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10


async def test_a_probe_that_failed_everywhere_waits_for_the_retry_interval(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    index.fail = set(PYPI_IDS)
    # Nothing answered: every route carries the same penalty, so declared order wins.
    assert await sources.select_pypi_index_url(sources.DownloadPreferences()) == "https://pypi.org/simple"
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 5
    now[0] += sources.PYPI_PROBE_RETRY_SECONDS + 1
    index.fail = set()
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10


async def test_a_clock_set_back_does_not_hold_off_probing(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    index.fail = set(PYPI_IDS)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    now[0] -= 3600
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10


async def test_a_reset_forgets_pypi_measurements_and_probes_again(index):
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    await sources.reset_transfer_history()
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10


async def test_concurrent_callers_share_one_probe(index):
    index.delay = 0.05
    urls = await asyncio.gather(*(sources.select_pypi_index_url(sources.DownloadPreferences()) for _ in range(4)))
    assert len(set(urls)) == 1 and len(index.requests) == 5


async def test_a_slow_route_times_out_as_a_failure(index, monkeypatch):
    monkeypatch.setattr(sources, "PYPI_PROBE_TIMEOUT", 0.05)
    index.delay = math.inf  # Never answers: a stall must not let an answer come before the limit.
    await asyncio.wait_for(sources.select_pypi_index_url(sources.DownloadPreferences()), 30)
    assert all(sources._routes[key].failures == 1.0 for key in PYPI_IDS)


async def test_cancelling_the_caller_stops_the_probe_without_recording(index):
    index.delay = 10.0
    task = asyncio.create_task(sources.select_pypi_index_url(sources.DownloadPreferences()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not any(key in sources._routes for key in PYPI_IDS)
    assert sources._last_pypi_probe is None, "a cancelled probe is not counted, so the next caller probes"


async def test_a_probe_from_before_a_reset_is_dropped(index, monkeypatch):
    probe = sources._probe_pypi_routes

    async def reset_during_probe():
        observations = await probe()
        await sources.reset_transfer_history()
        return observations

    monkeypatch.setattr(sources, "_probe_pypi_routes", reset_during_probe)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert not any(key in sources._routes for key in PYPI_IDS)
    assert sources._last_pypi_probe is None
    monkeypatch.setattr(sources, "_probe_pypi_routes", probe)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10, "the next caller probes again"
    assert all(sources._routes[key].samples == 1 for key in PYPI_IDS)


async def test_a_failed_probe_after_expired_successes_is_retried_after_the_interval(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    now[0] += sources.PYPI_PROBE_FRESH_SECONDS + 1
    index.fail = set(PYPI_IDS)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10
    # The failed probe keeps the old latencies for ranking but is not a measurement.
    assert all(sources._routes[key].latency is not None for key in PYPI_IDS)
    now[0] += sources.PYPI_PROBE_RETRY_SECONDS + 1
    index.fail = set()
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 15


def test_measurement_time_persists_and_old_or_corrupt_files_read_as_never(monkeypatch):
    now = 1_000_000.0
    sources._record(sources.RouteObservation("pypi-tuna", latency=0.1), now)
    sources._record(sources.RouteObservation("pypi-tuna", failed=True), now + 50)
    assert sources._routes["pypi-tuna"].measured == now and sources._routes["pypi-tuna"].updated == now + 50
    patch_module_clock(monkeypatch, sources, time=lambda: now + 100)
    sources.route_stats_path().write_text(json.dumps({"routes": {
        "pypi-tuna": {"latency": 0.1, "samples": 1, "updated": now, "measured": now},
        "pypi-aliyun": {"latency": 0.1, "samples": 1, "updated": now},
        "pypi-ustc": {"latency": 0.1, "samples": 1, "updated": now, "measured": "soon"},
    }}), encoding="utf-8")
    sources._routes.clear()
    monkeypatch.setattr(sources, "_loaded", False)
    sources._ensure_loaded()
    assert sources._routes["pypi-tuna"].measured == now
    assert sources._routes["pypi-aliyun"].measured == 0.0
    assert sources._routes["pypi-ustc"].measured == 0.0 and sources._routes["pypi-ustc"].latency == 0.1


def test_the_pypi_rewrite_accepts_an_explicit_default_port_and_keeps_query_and_fragment():
    pypi = sources.PYPI_FAMILY
    assert pypi.mirror_url("pypi-ustc", "https://pypi.org:443/simple/six/?format=html#top") == (
        "https://mirrors.ustc.edu.cn/pypi/simple/six/?format=html#top")
    assert [pypi.mirror_url(key, "https://pypi.org:443/simple/six/") for key, _ in pypi.mirrors] == [
        base + "six/" for _, base in pypi.mirrors]


async def test_a_measurement_stamped_in_the_future_does_not_stay_fresh(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    now[0] -= 3600  # clock set back an hour; measured is now in the future
    monkeypatch.setattr(sources, "_last_pypi_probe", None)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10


async def test_a_probe_that_cannot_start_still_selects_from_known_statistics(monkeypatch):
    async def no_client():
        raise RuntimeError("httpx unavailable")

    monkeypatch.setattr(sources, "package_http_client", no_client)
    # Old enough that a probe is due, so the failing client is reached.
    stale = sources.time.time() - sources.PYPI_PROBE_FRESH_SECONDS - 60
    sources._record(sources.RouteObservation("pypi-aliyun", latency=0.01), stale)
    assert await sources.select_pypi_index_url(sources.DownloadPreferences()) == "https://mirrors.aliyun.com/pypi/simple"


async def test_a_saved_measurement_from_before_the_clock_was_set_back_is_probed_again(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 5
    # Restart with the clock an hour behind the saved measurements.
    now[0] -= 3600
    sources._routes.clear()
    monkeypatch.setattr(sources, "_loaded", False)
    monkeypatch.setattr(sources, "_last_pypi_probe", None)
    sources._ensure_loaded()
    assert all(sources._routes[key].measured == 0.0 for key in PYPI_IDS)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10


@pytest.mark.parametrize("hours", [2, 3, 5])
async def test_a_route_whose_last_probe_failed_is_not_selected_as_its_penalty_decays(index, monkeypatch, hours):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    latencies = {"pypi-direct": 1.5, "pypi-aliyun": 1.2, "pypi-ustc": 1.2, "pypi-tencent": 1.2}
    for key in PYPI_IDS:
        observation = (sources.RouteObservation(key, latency=latencies[key]) if key in latencies
                       else sources.RouteObservation(key, failed=True))
        sources._record(observation, now[0])
    now[0] += hours * 3600
    # Without the filter the failed mirror's estimate drops below the measured
    # ones within two hours (its latency is the prior and its penalty decays).
    assert sources.estimate_route("pypi-tuna", now=now[0]).seconds_for(sources.TYPICAL_PACKAGE_BYTES) < (
        sources.estimate_route("pypi-aliyun", now=now[0]).seconds_for(sources.TYPICAL_PACKAGE_BYTES))
    url = await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert url == "https://mirrors.aliyun.com/pypi/simple"
    assert index.requests == [], "the answered routes are still fresh"


async def test_a_route_that_answered_after_failing_is_selectable_again(index):
    index.fail = {"pypi-direct", "pypi-aliyun", "pypi-ustc", "pypi-tencent"}
    index.delay = {"pypi-tuna": 0.1}
    sources._record(sources.RouteObservation("pypi-tuna", failed=True), sources.time.time() - 7 * 3600)
    assert await sources.select_pypi_index_url(sources.DownloadPreferences()) == (
        "https://pypi.tuna.tsinghua.edu.cn/simple")


async def test_a_probe_that_cannot_start_waits_for_the_retry_interval(monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    calls = []

    async def no_client():
        calls.append(now[0])
        raise RuntimeError("httpx unavailable")

    monkeypatch.setattr(sources, "package_http_client", no_client)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(calls) == 1
    now[0] += sources.PYPI_PROBE_RETRY_SECONDS + 1
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(calls) == 2


def test_the_pypi_rewrite_keeps_path_params():
    assert sources.PYPI_FAMILY.mirror_url("pypi-ustc", "https://pypi.org/simple/six/;v=1?x=1") == (
        "https://mirrors.ustc.edu.cn/pypi/simple/six/;v=1?x=1")


async def test_a_failure_after_the_clock_went_back_still_counts_as_the_latest(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    for key in PYPI_IDS:
        sources._record(sources.RouteObservation(key, latency=0.01 if key == "pypi-tuna" else 1.2), now[0])
    now[0] -= 3600  # clock set back an hour, process still running
    sources._record(sources.RouteObservation("pypi-tuna", failed=True), now[0])
    now[0] += 2 * 3600
    assert await sources.select_pypi_index_url(sources.DownloadPreferences()) != (
        "https://pypi.tuna.tsinghua.edu.cn/simple")


async def test_routes_that_last_failed_do_not_keep_the_family_fresh_after_the_clock_went_back(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    start = now[0]
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    now[0] += sources.PYPI_PROBE_FRESH_SECONDS + 60
    index.fail = set(PYPI_IDS)
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 10
    now[0] = start + 3600  # set back: the retry guard no longer holds
    index.fail = set()
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert len(index.requests) == 15


def test_whether_a_route_last_answered_survives_a_reload_that_caps_its_stamp(monkeypatch):
    success = 1_000_000.0
    sources._record(sources.RouteObservation("pypi-tuna", latency=0.1), success)
    sources._record(sources.RouteObservation("pypi-tuna", failed=True), success + 50)
    sources._record(sources.RouteObservation("pypi-ustc", latency=0.1), success + 50)
    sources.route_stats_path().write_text(json.dumps({"routes": {
        key: dataclasses.asdict(sources._routes[key]) for key in ("pypi-tuna", "pypi-ustc")} | {
        # From before the flag: told by the raw stamps.
        "pypi-aliyun": {"latency": 0.1, "samples": 2, "updated": success + 50, "measured": success},
        "pypi-tencent": {"latency": 0.1, "samples": 1, "updated": success, "measured": success},
    }}), encoding="utf-8")
    # Reloaded with the clock exactly at the success: updated is capped to it.
    patch_module_clock(monkeypatch, sources, time=lambda: success)
    sources._routes.clear()
    monkeypatch.setattr(sources, "_loaded", False)
    sources._ensure_loaded()
    assert sources._routes["pypi-tuna"].updated == sources._routes["pypi-tuna"].measured == success
    assert not sources._last_answered("pypi-tuna")
    assert not sources._last_answered("pypi-aliyun")
    assert sources._last_answered("pypi-tencent")
    assert not sources._last_answered("pypi-ustc"), "a measurement from the future is not trusted"


async def test_an_invalid_github_choice_keeps_a_valid_saved_pypi_mirror():
    sources.preferences_path().write_text(json.dumps({
        "mode": "sometimes", "specified_source_id": "gh-proxy-com", "specified_pypi_source_id": "pypi-ustc",
    }), encoding="utf-8")
    assert sources.load_preferences() == (sources.DownloadPreferences(specified_pypi_source_id="pypi-ustc"), False)
    app = FastAPI()
    app.include_router(bridge.router)
    params = {"token": bridge.get_bridge_token()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
        saved = await client.put("/market/download-preferences", params=params, json={
            "mode": "direct", "specified_source_id": "gh-proxy-com",
        })
    assert saved.json()["specified_pypi_source_id"] == "pypi-ustc"
    assert sources.load_preferences() == (sources.DownloadPreferences(
        mode="direct", specified_pypi_source_id="pypi-ustc"), True)


@pytest.mark.parametrize("content", ["[1, 2]", "not json", '{"specified_pypi_source_id": ["pypi-ustc"]}'])
def test_unusable_preference_files_read_as_unconfigured_defaults(content):
    sources.preferences_path().write_text(content, encoding="utf-8")
    assert sources.load_preferences() == (sources.DownloadPreferences(), False)


async def test_a_future_measurement_does_not_hide_a_fresh_one(index, monkeypatch):
    now = [1_000_000.0]
    patch_module_clock(monkeypatch, sources, time=lambda: now[0])
    sources._record(sources.RouteObservation("pypi-tuna", latency=0.1), now[0] + 3600)
    sources._record(sources.RouteObservation("pypi-ustc", latency=0.1), now[0])
    await sources.select_pypi_index_url(sources.DownloadPreferences())
    assert index.requests == [], "the fresh measurement still holds off probing"


def test_an_observation_that_measured_nothing_does_not_count_as_an_answer():
    sources._record(sources.RouteObservation("pypi-tuna", latency=0.1), 1_000_000.0)
    sources._record(sources.RouteObservation("pypi-tuna"), 1_000_010.0)
    assert not sources._last_answered("pypi-tuna")


async def test_a_first_write_over_an_invalid_github_choice_keeps_the_valid_pypi_mirror():
    sources.preferences_path().write_text(json.dumps({
        "mode": "sometimes", "specified_source_id": "gh-proxy-com", "specified_pypi_source_id": "pypi-ustc",
    }), encoding="utf-8")
    app = FastAPI()
    app.include_router(bridge.router)
    params = {"token": bridge.get_bridge_token()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
        # What the plugin manager sends first: no PyPI mirror.
        seeded = await client.put("/market/download-preferences", params=params, json={
            "mode": "specified", "specified_source_id": "cdn-gh-proxy-org", "initialize_only": True,
        })
    assert seeded.json()["specified_pypi_source_id"] == "pypi-ustc"
    assert sources.load_preferences() == (sources.DownloadPreferences(
        mode="specified", specified_source_id="cdn-gh-proxy-org", specified_pypi_source_id="pypi-ustc"), True)


async def _first_write(body: dict) -> dict:
    app = FastAPI()
    app.include_router(bridge.router)
    params = {"token": bridge.get_bridge_token()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
        response = await client.put("/market/download-preferences", params=params, json={**body, "initialize_only": True})
    assert response.status_code == 200
    return response.json()


async def test_a_first_write_seeds_the_browsers_pypi_mirror_into_a_server_without_settings():
    # The plugin state directory was reset: the browser still remembers the choice.
    seeded = await _first_write({
        "mode": "specified", "specified_source_id": "gh-proxy-org", "specified_pypi_source_id": "pypi-tencent",
    })
    assert seeded["specified_pypi_source_id"] == "pypi-tencent"
    assert sources.load_preferences() == (sources.DownloadPreferences(
        mode="specified", specified_source_id="gh-proxy-org", specified_pypi_source_id="pypi-tencent"), True)


async def test_a_first_write_does_not_replace_a_valid_pypi_choice_in_a_damaged_file():
    sources.preferences_path().write_text(json.dumps({
        "mode": "sometimes", "specified_source_id": "gh-proxy-com", "specified_pypi_source_id": "pypi-ustc",
    }), encoding="utf-8")
    seeded = await _first_write({
        "mode": "specified", "specified_source_id": "cdn-gh-proxy-org", "specified_pypi_source_id": "pypi-tencent",
    })
    assert seeded["specified_pypi_source_id"] == "pypi-ustc"
    assert sources.load_preferences()[0].specified_pypi_source_id == "pypi-ustc"
