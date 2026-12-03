"""Generation-service guards: the per-run token, and the child never outliving the main app."""

import http.client
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from main_routers import gal_theater_router as gtr
from services.gal_theater import gen_service
from tests.process_isolation import child_process_env

REPO = Path(__file__).resolve().parents[2]
SERVICE_DIR = REPO / 'services' / 'gal_theater'


# ---------------------------------------------------------------- token on every request

class _StubService:
    def __init__(self):
        self.calls = []

    def health(self):
        self.calls.append('health')
        return {'ok': True}

    def sources_put(self, payload):
        self.calls.append('sources_put')
        return 200, {'ok': True}


@pytest.fixture
def served(monkeypatch):
    monkeypatch.setattr(gen_service, 'SERVICE_TOKEN', 'right-token')
    svc = _StubService()
    server = gen_service.GenServer(('127.0.0.1', 0), svc)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(method, path, headers=None, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b'{}')
        finally:
            conn.close()

    try:
        yield request, svc
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize('headers', [{}, {gen_service.TOKEN_HEADER: 'wrong-token'},
                                     {gen_service.TOKEN_HEADER: ''}])
def test_request_without_the_token_is_rejected(served, headers):
    request, svc = served
    assert request('GET', '/theater-gen/health', headers) == (403, {'ok': False, 'reason': 'forbidden'})
    post_headers = dict(headers, **{'Content-Type': 'application/json'})
    assert request('POST', '/theater-gen/sources', post_headers, b'{"image": "api"}')[0] == 403
    assert svc.calls == []


def test_request_with_the_token_is_served(served):
    request, svc = served
    assert request('GET', '/theater-gen/health', {gen_service.TOKEN_HEADER: 'right-token'}) == (200, {'ok': True})
    status, _ = request('POST', '/theater-gen/sources',
                        {gen_service.TOKEN_HEADER: 'right-token', 'Content-Type': 'application/json'}, b'{}')
    assert status == 200
    assert svc.calls == ['health', 'sources_put']


def test_service_without_a_token_configured_refuses_everything(served, monkeypatch):
    # Started by hand without NEKO_GAL_HOST_TOKEN: an empty header must not match an empty token.
    monkeypatch.setattr(gen_service, 'SERVICE_TOKEN', '')
    request, svc = served
    assert request('GET', '/theater-gen/health', {gen_service.TOKEN_HEADER: ''})[0] == 403
    assert svc.calls == []


def test_non_ascii_token_header_is_refused_not_crashed(served):
    request, svc = served
    # http.client sends str headers as latin-1; compare_digest on such a str would raise.
    assert request('GET', '/theater-gen/health', {gen_service.TOKEN_HEADER: 'r\u00e9ght-token'})[0] == 403
    assert request('GET', '/theater-gen/health', {gen_service.TOKEN_HEADER: 'right-token'})[0] == 200


def test_post_without_json_content_type_is_refused(served):
    request, svc = served
    status, body = request('POST', '/theater-gen/sources', {gen_service.TOKEN_HEADER: 'right-token'}, b'{}')
    assert (status, body['reason']) == (415, 'json_required')
    assert svc.calls == []


def test_removed_routes_are_not_served(served):
    request, svc = served
    for path in ('/theater-gen/jobs', '/theater-gen/saved', '/theater-gen/talk', '/theater-gen/her'):
        assert request('GET', path, {gen_service.TOKEN_HEADER: 'right-token'})[0] == 404


# ---------------------------------------------------------------- orphan guard: how the router starts the child

def test_service_command_passes_our_pid(tmp_path):
    cmd = gtr._service_command(tmp_path / 'port')
    i = cmd.index('--parent-pid')
    assert cmd[i + 1] == str(os.getpid())


def test_ensure_service_gives_the_child_a_stdin_pipe(tmp_path, monkeypatch):
    seen = {}

    class _Exited:
        pid = 1

        def poll(self):
            return 1   # exits at once, so ensure_service returns without waiting

    def fake_popen(cmd, **kwargs):
        seen['cmd'], seen['kwargs'] = cmd, kwargs
        return _Exited()

    monkeypatch.setattr(gtr, '_data_root', lambda: tmp_path)
    monkeypatch.setattr(gtr, '_user_root', lambda: '')
    monkeypatch.setattr(gtr, '_proc', None)
    monkeypatch.setattr(gtr.subprocess, 'Popen', fake_popen)
    assert gtr.ensure_service() == 0
    assert seen['kwargs']['stdin'] is subprocess.PIPE
    assert seen['cmd'][seen['cmd'].index('--parent-pid') + 1] == str(os.getpid())
    assert seen['kwargs']['env']['NEKO_GAL_HOST_TOKEN'] == gtr._HOST_TOKEN


# ---------------------------------------------------------------- ensure_service: restarts

class _FakeChild:
    """A child process stand-in; writes its port file when ``port`` is given."""
    count = 0

    def __init__(self, cmd, port=None, delay=0.0):
        _FakeChild.count += 1
        self.pid = 900000 + _FakeChild.count
        self.port_file = Path(cmd[cmd.index('--port-file') + 1])
        self.exit_code = None
        self.terminated = False
        if port is not None:
            def publish():
                time.sleep(delay)
                self.port_file.write_text(str(port), encoding='utf-8')
            threading.Thread(target=publish, daemon=True).start()

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True
        self.exit_code = 1

    def kill(self):
        self.exit_code = -9

    def wait(self, timeout=None):
        return self.exit_code


@pytest.fixture
def host(tmp_path, monkeypatch):
    """ensure_service with fake children: returns (spawned list, set of open ports)."""
    spawned, open_ports, plan = [], set(), {'port': 6001, 'delay': 0.0}

    def fake_popen(cmd, **kwargs):
        child = _FakeChild(cmd, port=plan['port'], delay=plan['delay'])
        spawned.append(child)
        return child

    monkeypatch.setattr(gtr, '_data_root', lambda: tmp_path)
    monkeypatch.setattr(gtr, '_user_root', lambda: '')
    monkeypatch.setattr(gtr, '_music_synth_env', lambda: {})
    for name, value in (('_proc', None), ('_gen_port', 0), ('_port_file', None), ('_starting', None)):
        monkeypatch.setattr(gtr, name, value)
    monkeypatch.setattr(gtr.subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(gtr, '_port_open', lambda port: port in open_ports)
    monkeypatch.setattr(gtr, '_kill_tree', lambda p: None)
    open_ports.add(6001)
    yield spawned, open_ports, plan
    gtr._stop_service()


def test_killed_child_is_replaced(host):
    spawned, open_ports, plan = host
    assert gtr.ensure_service() == 6001
    first = spawned[0]
    first.exit_code = -9                       # killed from outside
    plan['port'] = 6002
    open_ports.add(6002)
    assert gtr.ensure_service() == 6002
    assert len(spawned) == 2 and gtr._proc is spawned[1]


def test_unreachable_live_child_is_stopped_before_a_new_one_starts(host, monkeypatch):
    spawned, open_ports, plan = host
    from tests.fake_clock import patch_module_clock
    assert gtr.ensure_service() == 6001
    open_ports.discard(6001)                    # alive but no longer listening
    plan['port'] = 6003
    open_ports.add(6003)
    patch_module_clock(monkeypatch, gtr, sleep=lambda s: None)
    assert gtr.ensure_service() == 6003
    assert spawned[0].terminated and len(spawned) == 2


def test_child_that_never_gets_ready_is_stopped_and_its_port_file_removed(host, monkeypatch):
    spawned, open_ports, plan = host
    plan['port'] = None                         # never publishes a port
    monkeypatch.setattr(gtr, '_start_timeout', lambda: 0.3)
    assert gtr.ensure_service() == 0
    assert spawned[0].terminated
    assert not spawned[0].port_file.exists() and gtr._proc is None


def test_port_file_is_removed_when_the_service_stops(host):
    spawned, open_ports, plan = host
    assert gtr.ensure_service() == 6001
    assert spawned[0].port_file.exists()
    gtr._stop_service()
    assert not spawned[0].port_file.exists()


def test_port_files_of_dead_main_processes_are_cleaned(host, tmp_path, monkeypatch):
    import psutil
    monkeypatch.setattr(psutil, 'pid_exists', lambda pid: pid == 4242)
    (tmp_path / 'gen_service.1111.port').write_text('1', encoding='utf-8')   # main app that died
    (tmp_path / 'gen_service.4242.port').write_text('2', encoding='utf-8')   # another live main app
    assert gtr.ensure_service() == 6001
    assert not (tmp_path / 'gen_service.1111.port').exists()
    assert (tmp_path / 'gen_service.4242.port').exists()


def test_concurrent_requests_share_one_start_without_holding_the_lock(host):
    spawned, open_ports, plan = host
    plan['delay'] = 0.5
    results, lock_free = [], []

    def call():
        results.append(gtr.ensure_service())

    threads = [threading.Thread(target=call) for _ in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    # While the child is still starting, the lock is free for other bookkeeping.
    lock_free.append(gtr._proc_lock.acquire(timeout=0.1))
    if lock_free[-1]:
        gtr._proc_lock.release()
    for t in threads:
        t.join(10)
    assert results == [6001] * 4 and len(spawned) == 1 and lock_free == [True]


@pytest.mark.parametrize('value, expected', [(None, 90.0), ('120', 120.0), ('1', 5.0), ('x', 90.0)])
def test_start_timeout_is_configurable(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv('NEKO_GAL_START_TIMEOUT', raising=False)
    else:
        monkeypatch.setenv('NEKO_GAL_START_TIMEOUT', value)
    assert gtr._start_timeout() == expected


# ---------------------------------------------------------------- orphan guard: real processes

_PARENT = textwrap.dedent('''
    import os, subprocess, sys, time
    service, port_file = sys.argv[1], sys.argv[2]
    child = subprocess.Popen([sys.executable, '-I', service, '--port', '0', '--port-file', port_file,
                              '--quiet', '--parent-pid', str(os.getpid())],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(child.pid, flush=True)
    time.sleep(600)
''')


def _alive(pid):
    import psutil
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _kill(pid):
    """Kill pid and its descendants (a venv python.exe on Windows is a launcher with a child)."""
    import psutil
    try:
        proc = psutil.Process(pid)
        procs = proc.children(recursive=True) + [proc]
    except psutil.NoSuchProcess:
        return
    for p in procs:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


@pytest.mark.integration_serial
@pytest.mark.timeout(120)
@pytest.mark.skipif(not (sys.platform == 'win32' or os.name == 'posix'), reason='needs win32 or posix')
def test_child_exits_when_the_main_app_is_killed(tmp_path):
    port_file = tmp_path / 'gen.port'
    env = {k: v for k, v in os.environ.items()
           if k not in ('NEKO_PARENT_DEATH_GUARD', 'NEKO_OWNER_PID', 'NEKO_OWNER_START_TOKEN')}
    env.update({'NEKO_GAL_DATA': str(tmp_path / 'data'), 'NEKO_GAL_HOME': str(tmp_path / 'home'),
                'NEKO_GAL_GEN_IMG': str(tmp_path / 'gen'),
                'NEKO_GAL_HOST_TOKEN': 'test-token', 'PYTHONUTF8': '1'})
    # Storage roots point at the test directory: no ConfigManager the child builds reads the real config.
    env = child_process_env(tmp_path / 'runtime', base=env)
    parent = subprocess.Popen([sys.executable, '-c', _PARENT, str(SERVICE_DIR / 'gen_service.py'), str(port_file)],
                              stdout=subprocess.PIPE, env=env, cwd=str(tmp_path))
    child_pid = None
    try:
        child_pid = int(parent.stdout.readline().strip())
        # The port file is written after the parent guard is armed: the child is fully up.
        deadline = time.time() + 60
        while not (port_file.exists() and port_file.read_text(encoding='utf-8').strip()):
            assert _alive(child_pid), 'service died during startup'
            assert time.time() < deadline, 'service did not start'
            time.sleep(0.2)
        assert _alive(child_pid)

        # Hard kill: no atexit, no cleanup in the parent (TerminateProcess on Windows).
        if os.name == 'posix':
            os.kill(parent.pid, signal.SIGKILL)
        else:
            parent.kill()
        parent.wait(10)

        deadline = time.time() + 10
        while _alive(child_pid) and time.time() < deadline:
            time.sleep(0.2)
        assert not _alive(child_pid), 'generation service outlived the killed main app'
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(10)
        parent.stdout.close()
        if child_pid is not None:
            _kill(child_pid)
