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

REPO = Path(__file__).resolve().parents[2]
SERVICE_DIR = REPO / 'services' / 'gal_theater'
sys.path.insert(0, str(SERVICE_DIR))

import gen_service  # noqa: E402

from main_routers import gal_theater_router as gtr  # noqa: E402
from tests.process_isolation import child_process_env  # noqa: E402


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
                'NEKO_GAL_GEN_IMG': str(tmp_path / 'gen'), 'NEKO_GAL_CAST_IMG': str(tmp_path / 'cast'),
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
