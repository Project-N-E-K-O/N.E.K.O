"""Per-source failure breaker and non-retryable TLS errors in utils.meme_fetcher.

Requests go through ``httpx.MockTransport``; ``asyncio.sleep`` and the breaker
clock are replaced inside ``utils.meme_fetcher`` only, so the counts below are
exact and the tests take no wall-clock time.
"""

import asyncio
import random
import ssl
from dataclasses import dataclass, field
from typing import Callable, List, Optional

import httpx2 as httpx
import pytest

from config import MEME_SOURCE_COOLDOWN_SECONDS, MEME_SOURCE_FAILURE_THRESHOLD
from utils import meme_fetcher
from utils.meme_fetcher import (
    DoutupkFetcher,
    FabiaoqingFetcher,
    MemeFetcher,
    fetch_meme_content,
)

pytestmark = pytest.mark.unit

_REAL_ASYNC_CLIENT = httpx.AsyncClient
_REAL_SLEEP = asyncio.sleep

DOUTUPK_HTML = '<html><body><img class="image_dtb" data-original="https://img.doutupk.com/a/cat.gif" alt="cat"></body></html>'
FABIAOQING_HTML = '<html><body><img class="bqppsearch" data-original="https://img.soutula.com/b/cat.jpg" alt="cat"></body></html>'
IMGFLIP_HTML = '<html><body><a href="/i/abc123"><img alt="cat meme"></a></body></html>'
EMPTY_PAGE_HTML = '<html><body><p>nothing here</p></body></html>'

HEALTHY_PAGES = {
    'www.doutupk.com': DOUTUPK_HTML,
    'fabiaoqing.com': FABIAOQING_HTML,
    'imgflip.com': IMGFLIP_HTML,
}

SOURCES = [
    pytest.param(DoutupkFetcher, 'www.doutupk.com', id='doutupk'),
    pytest.param(FabiaoqingFetcher, 'fabiaoqing.com', id='fabiaoqing'),
    pytest.param(MemeFetcher, 'imgflip.com', id='imgflip'),
]


def _expired_certificate(request: httpx.Request) -> httpx.ConnectError:
    reason = '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired (_ssl.c:1006)'
    error = httpx.ConnectError(reason, request=request)
    error.__cause__ = ssl.SSLCertVerificationError(1, reason)
    return error


def _cipher_handshake_failure(request: httpx.Request) -> httpx.ConnectError:
    reason = '[SSL: SSLV3_ALERT_HANDSHAKE_FAILURE] sslv3 alert handshake failure (_ssl.c:1006)'
    error = httpx.ConnectError(reason, request=request)
    error.__cause__ = ssl.SSLError(1, reason)
    return error


@dataclass
class _Sent:
    host: str
    downgraded: bool


@dataclass
class _Net:
    """Fake network: ``respond(request, downgraded)`` returns a Response or raises."""

    respond: Callable[[httpx.Request, bool], httpx.Response]
    sent: List[_Sent] = field(default_factory=list)
    now: float = 1000.0
    hold_backoff: bool = False
    _held: Optional[asyncio.Event] = None

    def count(self, host: Optional[str] = None, *, downgraded: Optional[bool] = None) -> int:
        return sum(
            1 for s in self.sent
            if (host is None or s.host == host) and (downgraded is None or s.downgraded == downgraded)
        )


class _ModuleProxy:
    def __init__(self, real, **overrides):
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture
def net(monkeypatch):
    state = _Net(respond=lambda request, downgraded: httpx.Response(200, text=HEALTHY_PAGES[request.url.host]))

    def client_factory(*args, verify=True, **kwargs):
        downgraded = verify is not True

        async def handler(request: httpx.Request) -> httpx.Response:
            state.sent.append(_Sent(request.url.host, downgraded))
            result = state.respond(request, downgraded)
            if asyncio.iscoroutine(result):
                result = await result
            return result

        kwargs['trust_env'] = False  # keep env proxies from routing around the mock
        return _REAL_ASYNC_CLIENT(*args, transport=httpx.MockTransport(handler), **kwargs)

    async def fake_sleep(delay, *args, **kwargs):
        # Backoff sleeps (>= 1s) can be held open so a test can cancel mid-retry;
        # jitter before the first attempt is always < 1s (0.1-0.3s TLS sources).
        if state.hold_backoff and delay >= 1.0:
            state._held = asyncio.Event()
            await state._held.wait()
        await _REAL_SLEEP(0)

    monkeypatch.setattr(meme_fetcher, 'httpx', _ModuleProxy(httpx, AsyncClient=client_factory))
    monkeypatch.setattr(meme_fetcher, 'asyncio', _ModuleProxy(asyncio, sleep=fake_sleep))
    monkeypatch.setattr(meme_fetcher, '_source_breaker_clock', lambda: state.now)
    monkeypatch.setattr(meme_fetcher, '_MEME_SOURCE_BREAKERS', {})
    # Pin jitter to its lower bound: TLS-source jitter stays < 1s, backoff >= 1s.
    monkeypatch.setattr(meme_fetcher, 'random', _ModuleProxy(random, uniform=lambda a, b: a))
    return state


async def _until(condition: Callable[[], bool]) -> None:
    for _ in range(10_000):
        if condition():
            return
        await _REAL_SLEEP(0)
    raise AssertionError('condition never became true')


async def _search(fetcher_cls, keyword: str = 'cat'):
    async def run():
        async with fetcher_cls() as fetcher:
            return await fetcher.search(keyword, limit=5)

    # Bounded so a broken breaker fails the test instead of hanging it.
    return await asyncio.wait_for(run(), timeout=10)


# ---------------------------------------------------------------------------
# Certificate failures are not retried
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('fetcher_cls, host', SOURCES)
async def test_expired_certificate_sends_one_request_per_search(net, fetcher_cls, host):
    def respond(request, downgraded):
        raise _expired_certificate(request)

    net.respond = respond
    assert await _search(fetcher_cls) == []
    assert net.count(host) == 1
    assert net.count(host, downgraded=True) == 0


async def test_expired_certificate_behind_downgrade_stops_retrying(net):
    """Cipher mismatch first (fabiaoqing today), then an expired certificate on the SECLEVEL=1 retry."""

    def respond(request, downgraded):
        if downgraded:
            raise _expired_certificate(request)
        raise _cipher_handshake_failure(request)

    net.respond = respond
    assert await _search(FabiaoqingFetcher) == []
    assert net.count(downgraded=False) == 1
    assert net.count(downgraded=True) == 1


def test_module_loads_without_config_package(monkeypatch):
    """`python utils/meme_fetcher.py` runs without the repo root on sys.path."""
    import importlib.util
    import sys

    monkeypatch.setitem(sys.modules, 'config', None)  # makes `import config` fail
    spec = importlib.util.spec_from_file_location('_meme_fetcher_standalone', meme_fetcher.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.MEME_SOURCE_FAILURE_THRESHOLD == MEME_SOURCE_FAILURE_THRESHOLD
    assert module.MEME_SOURCE_COOLDOWN_SECONDS == MEME_SOURCE_COOLDOWN_SECONDS


def test_certificate_failure_detection():
    request = httpx.Request('GET', 'https://www.doutupk.com/search')
    assert meme_fetcher._is_certificate_verify_failure(_expired_certificate(request))
    assert meme_fetcher._is_certificate_verify_failure(
        httpx.ConnectError('[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate')
    )
    assert not meme_fetcher._is_certificate_verify_failure(_cipher_handshake_failure(request))
    assert not meme_fetcher._is_certificate_verify_failure(httpx.ConnectTimeout('timed out'))


# ---------------------------------------------------------------------------
# Retryable failures keep the old retry pattern
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('fetcher_cls, host', SOURCES)
async def test_plain_connect_error_still_retries_three_times(net, fetcher_cls, host):
    def respond(request, downgraded):
        raise httpx.ConnectError('All connection attempts failed', request=request)

    net.respond = respond
    assert await _search(fetcher_cls) == []
    assert net.count(host) == 3
    assert net.count(host, downgraded=True) == 0


@pytest.mark.parametrize('fetcher_cls, host', SOURCES[:2])
async def test_handshake_failure_still_downgrades_every_attempt(net, fetcher_cls, host):
    def respond(request, downgraded):
        raise _cipher_handshake_failure(request)

    net.respond = respond
    assert await _search(fetcher_cls) == []
    # 3 attempts x (request + SECLEVEL=1 retry). After the first downgrade the
    # session itself is the SECLEVEL=1 client, as before this change.
    assert net.count(host) == 6
    assert net.count(host, downgraded=False) == 1


# ---------------------------------------------------------------------------
# Healthy sources: same requests, same results
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('fetcher_cls, host', SOURCES)
async def test_healthy_source_one_request_per_search(net, fetcher_cls, host):
    for _ in range(10):
        results = await _search(fetcher_cls)
        assert len(results) == 1
    assert net.count(host) == 10
    assert net.count(host, downgraded=True) == 0


async def test_handshake_then_downgrade_success_keeps_two_requests_per_search(net):
    def respond(request, downgraded):
        if downgraded:
            return httpx.Response(200, text=FABIAOQING_HTML)
        raise _cipher_handshake_failure(request)

    net.respond = respond
    for _ in range(10):
        results = await _search(FabiaoqingFetcher)
        assert [r['url'] for r in results] == ['https://img.soutula.com/b/cat.jpg']
    assert net.count(downgraded=False) == 10
    assert net.count(downgraded=True) == 10


async def test_success_resets_the_failure_count(net):
    fail = {'on': True}

    def respond(request, downgraded):
        if fail['on']:
            raise _expired_certificate(request)
        return httpx.Response(200, text=DOUTUPK_HTML)

    net.respond = respond
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD - 1):
        await _search(DoutupkFetcher)
    fail['on'] = False
    assert await _search(DoutupkFetcher)
    fail['on'] = True
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD - 1):
        await _search(DoutupkFetcher)
    # Never reached the threshold in a row, so every search still went out.
    assert net.count() == 2 * (MEME_SOURCE_FAILURE_THRESHOLD - 1) + 1


# ---------------------------------------------------------------------------
# Breaker: skip, probe, recover
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('fetcher_cls, host', SOURCES)
async def test_failing_source_is_skipped_after_threshold(net, fetcher_cls, host):
    def respond(request, downgraded):
        raise _expired_certificate(request)

    net.respond = respond
    for _ in range(10):
        assert await _search(fetcher_cls) == []
        net.now += 1.0
    assert net.count(host) == MEME_SOURCE_FAILURE_THRESHOLD


async def test_blank_page_counts_as_failure_but_page_without_matches_does_not(net):
    net.respond = lambda request, downgraded: httpx.Response(200, text=' \n\t ')
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD + 2):
        assert await _search(DoutupkFetcher) == []
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD

    net.respond = lambda request, downgraded: httpx.Response(200, text=EMPTY_PAGE_HTML)
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD + 2):
        assert await _search(FabiaoqingFetcher) == []
    assert net.count('fabiaoqing.com') == MEME_SOURCE_FAILURE_THRESHOLD + 2


async def test_probe_after_cooldown_and_skip_again_on_failure(net):
    def respond(request, downgraded):
        raise _expired_certificate(request)

    net.respond = respond
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD):
        await _search(DoutupkFetcher)
    opened_at = net.now
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD

    net.now = opened_at + MEME_SOURCE_COOLDOWN_SECONDS - 1
    await _search(DoutupkFetcher)
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD

    net.now = opened_at + MEME_SOURCE_COOLDOWN_SECONDS
    await _search(DoutupkFetcher)  # the probe
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD + 1
    await _search(DoutupkFetcher)
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD + 1

    net.now += MEME_SOURCE_COOLDOWN_SECONDS
    await _search(DoutupkFetcher)
    await _search(DoutupkFetcher)
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD + 2


async def test_successful_probe_restores_normal_use(net):
    healthy = {'on': False}

    def respond(request, downgraded):
        if healthy['on']:
            return httpx.Response(200, text=DOUTUPK_HTML)
        raise _expired_certificate(request)

    net.respond = respond
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD):
        await _search(DoutupkFetcher)
    healthy['on'] = True
    assert await _search(DoutupkFetcher) == []  # still skipped
    net.now += MEME_SOURCE_COOLDOWN_SECONDS
    sent_before = net.count()
    for _ in range(5):
        assert len(await _search(DoutupkFetcher)) == 1
    assert net.count() - sent_before == 5


async def test_only_one_probe_at_a_time(net):
    gate = asyncio.Event()

    def respond(request, downgraded):
        raise _expired_certificate(request)

    net.respond = respond
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD):
        await _search(DoutupkFetcher)
    net.now += MEME_SOURCE_COOLDOWN_SECONDS

    async def slow_ok(request, downgraded):
        await gate.wait()
        return httpx.Response(200, text=DOUTUPK_HTML)

    net.respond = slow_ok
    sent_before = net.count()
    probe = asyncio.create_task(_search(DoutupkFetcher))
    await _until(lambda: net.count() > sent_before)
    try:
        assert await _search(DoutupkFetcher) == []  # skipped while the probe runs
    finally:
        gate.set()
    assert len(await probe) == 1
    assert net.count() == sent_before + 1


async def test_sources_have_separate_breakers(net):
    def respond(request, downgraded):
        if request.url.host == 'www.doutupk.com':
            raise _expired_certificate(request)
        return httpx.Response(200, text=HEALTHY_PAGES[request.url.host])

    net.respond = respond
    for _ in range(10):
        await _search(DoutupkFetcher)
        assert len(await _search(FabiaoqingFetcher)) == 1
    assert net.count('www.doutupk.com') == MEME_SOURCE_FAILURE_THRESHOLD
    assert net.count('fabiaoqing.com') == 10


# ---------------------------------------------------------------------------
# Cancellation (the caller wraps each search in a 12s timeout)
# ---------------------------------------------------------------------------


async def _start_and_cancel(net, fetcher_cls, sent_before: int) -> None:
    task = asyncio.create_task(_search(fetcher_cls))
    await _until(lambda: net.count() > sent_before and (not net.hold_backoff or net._held is not None))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    net._held = None


async def test_search_cancelled_after_a_failed_attempt_counts_as_failure(net):
    """A source that only ever times out still gets skipped although the caller cancels it."""

    def respond(request, downgraded):
        raise httpx.ConnectTimeout('timed out', request=request)

    net.respond = respond
    net.hold_backoff = True
    for i in range(MEME_SOURCE_FAILURE_THRESHOLD):
        await _start_and_cancel(net, DoutupkFetcher, sent_before=i)
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD
    net.hold_backoff = False
    assert await _search(DoutupkFetcher) == []
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD


async def test_search_cancelled_before_any_attempt_failed_counts_nothing(net):
    never = asyncio.Event()

    async def hang(request, downgraded):
        await never.wait()

    net.respond = hang
    for i in range(MEME_SOURCE_FAILURE_THRESHOLD + 2):
        await _start_and_cancel(net, DoutupkFetcher, sent_before=i)
    assert net.count() == MEME_SOURCE_FAILURE_THRESHOLD + 2


async def test_race_loser_cancelled_during_downgrade_counts_nothing(net):
    """Fabiaoqing today: default handshake fails, the SECLEVEL=1 request works.
    When Doutupk answers first, Fabiaoqing is cancelled while that request is
    in flight. That is not a failure, or a working source would be skipped."""
    never = asyncio.Event()

    async def respond(request, downgraded):
        if not downgraded:
            raise _cipher_handshake_failure(request)
        await never.wait()

    net.respond = respond
    rounds = MEME_SOURCE_FAILURE_THRESHOLD + 2
    for i in range(rounds):
        sent_before = net.count()
        task = asyncio.create_task(_search(FabiaoqingFetcher))
        await _until(lambda: net.count(downgraded=True) > i)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert net.count() == sent_before + 2

    net.respond = lambda request, downgraded: httpx.Response(200, text=FABIAOQING_HTML)
    assert len(await _search(FabiaoqingFetcher)) == 1


async def test_cancelled_probe_frees_the_probe_slot(net):
    def fail(request, downgraded):
        raise _expired_certificate(request)

    net.respond = fail
    for _ in range(MEME_SOURCE_FAILURE_THRESHOLD):
        await _search(DoutupkFetcher)
    net.now += MEME_SOURCE_COOLDOWN_SECONDS

    never = asyncio.Event()

    async def hang(request, downgraded):
        await never.wait()

    net.respond = hang
    await _start_and_cancel(net, DoutupkFetcher, sent_before=MEME_SOURCE_FAILURE_THRESHOLD)
    net.respond = lambda request, downgraded: httpx.Response(200, text=DOUTUPK_HTML)
    assert len(await _search(DoutupkFetcher)) == 1


# ---------------------------------------------------------------------------
# A proactive round: keyword search, then a random hot-word search
# ---------------------------------------------------------------------------


async def test_proactive_rounds_with_doutupk_certificate_expired(net):
    """The shape seen in the 18-day sandbox run: doutupk certificate expired,
    fabiaoqing answering without matches, Imgflip without matches."""

    def respond(request, downgraded):
        host = request.url.host
        if host == 'www.doutupk.com':
            raise _expired_certificate(request)
        return httpx.Response(200, text=EMPTY_PAGE_HTML)

    net.respond = respond
    rounds = 5
    for _ in range(rounds):
        for keyword in ('猫', ''):
            result = await fetch_meme_content(keyword=keyword, limit=5, source_locale='zh-CN')
            assert result['success'] is False
        net.now += 30.0
    searches = rounds * 2
    assert net.count('www.doutupk.com') == MEME_SOURCE_FAILURE_THRESHOLD
    assert net.count('fabiaoqing.com') == searches
    assert net.count('imgflip.com') == searches
