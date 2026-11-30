# -*- coding: utf-8 -*-
"""Unit tests for scripts/prepare_embedding_model.py — the build-time embedding
model downloader.

Focus is the mirror-fallback layer added to survive huggingface.co's per-IP
HTTP 429 throttling of shared CI egress IPs: each file is tried against every
endpoint in order (huggingface.co -> hf-mirror.com by default), each endpoint
getting its own bounded backoff retry, and only an all-source failure raises.

Pure stdlib + mock: no network, no numpy/onnxruntime, so this runs on every
workstation regardless of the embedding bundle state.
"""
from __future__ import annotations

import importlib.util
import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tests.fake_clock import patch_module_clock


_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "prepare_embedding_model.py"


@pytest.fixture
def prep(monkeypatch):
    """Load the script as a module and neutralize real backoff sleeps."""
    spec = importlib.util.spec_from_file_location("prepare_embedding_model", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The backoff sleep lives in prepare_embedding_model._download_one itself
    # (`time.sleep(delay)`), so the fake belongs on this module and nowhere else.
    patch_module_clock(monkeypatch, module, sleep=lambda *_: None)
    # Default env: tests opt into HF_ENDPOINT(S) explicitly where relevant.
    monkeypatch.delenv("HF_ENDPOINTS", raising=False)
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    return module


class _FakeResp(io.BytesIO):
    status = 200

    def __init__(self, data: bytes, *, headers: dict[str, str] | None = None, url: str = "") -> None:
        super().__init__(data)
        self.headers = headers or {}
        self._url = url

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _http_error(url, code):
    return urllib.error.HTTPError(url, code, "err", {}, None)


def _install_urlopen(monkeypatch, prep, behavior, *, record=None):
    """Patch _open_url with a callable mapping url -> bytes | _FakeResp | Exception."""

    def fake_urlopen(request, timeout=120):
        url = request.full_url if hasattr(request, "full_url") else request
        if record is not None:
            record.append(url)
        result = behavior(url)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, _FakeResp):
            return result
        return _FakeResp(result, url=url)

    monkeypatch.setattr(prep, "_open_url", fake_urlopen)


# --- endpoint resolution ---------------------------------------------------

def test_endpoints_default(prep):
    assert prep._endpoints() == ["https://huggingface.co", "https://hf-mirror.com"]


def test_hf_endpoint_pins_single_mirror(prep, monkeypatch):
    monkeypatch.setenv("HF_ENDPOINT", "https://hf-mirror.com")
    assert prep._endpoints() == ["https://hf-mirror.com"]


def test_hf_endpoints_list_takes_precedence_and_is_cleaned(prep, monkeypatch):
    monkeypatch.setenv("HF_ENDPOINT", "https://ignored.example")
    monkeypatch.setenv("HF_ENDPOINTS", "https://a.example/ , https://b.example ,, ")
    assert prep._endpoints() == ["https://a.example", "https://b.example"]


# --- download fallback -----------------------------------------------------

def test_falls_back_to_mirror_on_persistent_429(prep, monkeypatch, tmp_path):
    def behavior(url):
        if "huggingface.co" in url:
            return _http_error(url, 429)
        return b"FROM-MIRROR"

    _install_urlopen(monkeypatch, prep, behavior)
    dest = tmp_path / "tokenizer.json"
    prep._download(
        "tokenizer.json", dest, repo="r/m", revision="abc",
        endpoints=["https://huggingface.co", "https://hf-mirror.com"], force=False,
    )
    assert dest.read_bytes() == b"FROM-MIRROR"


def test_non_retryable_404_on_first_source_still_falls_through(prep, monkeypatch, tmp_path):
    def behavior(url):
        if "huggingface.co" in url:
            return _http_error(url, 404)
        return b"OK2"

    _install_urlopen(monkeypatch, prep, behavior)
    dest = tmp_path / "x"
    prep._download(
        "x", dest, repo="r/m", revision="abc",
        endpoints=["https://huggingface.co", "https://hf-mirror.com"], force=False,
    )
    assert dest.read_bytes() == b"OK2"


def test_all_sources_failing_raises_listing_every_source(prep, monkeypatch, tmp_path):
    _install_urlopen(monkeypatch, prep, lambda url: _http_error(url, 429))
    with pytest.raises(RuntimeError) as excinfo:
        prep._download(
            "f.bin", tmp_path / "f.bin", repo="r/m", revision="abc",
            endpoints=["https://huggingface.co", "https://hf-mirror.com"], force=False,
        )
    message = str(excinfo.value)
    assert "all 2 source(s)" in message
    assert "huggingface.co" in message and "hf-mirror.com" in message


def test_primary_success_does_not_contact_mirror(prep, monkeypatch, tmp_path):
    seen: list[str] = []
    _install_urlopen(monkeypatch, prep, lambda url: b"PRIMARY", record=seen)
    dest = tmp_path / "x"
    prep._download(
        "x", dest, repo="r/m", revision="abc",
        endpoints=["https://huggingface.co", "https://hf-mirror.com"], force=False,
    )
    assert dest.read_bytes() == b"PRIMARY"
    assert len(seen) == 1 and "huggingface.co" in seen[0]


def test_existing_nonempty_file_is_kept_without_any_request(prep, monkeypatch, tmp_path):
    dest = tmp_path / "x"
    dest.write_bytes(b"already-here")

    def explode(url):
        raise AssertionError("should not hit the network when file already exists")

    _install_urlopen(monkeypatch, prep, explode)
    prep._download(
        "x", dest, repo="r/m", revision="abc",
        endpoints=["https://huggingface.co", "https://hf-mirror.com"], force=False,
    )
    assert dest.read_bytes() == b"already-here"


def test_sends_stable_user_agent(prep, monkeypatch, tmp_path):
    captured: dict[str, str] = {}

    def fake_urlopen(request, timeout=120):
        captured["ua"] = request.get_header("User-agent")
        return _FakeResp(b"data")

    monkeypatch.setattr(prep, "_open_url", fake_urlopen)
    prep._download_one("https://huggingface.co/r/m/resolve/abc/x", tmp_path / "x")
    assert captured["ua"] == prep._USER_AGENT


# --- main(): trusting pre-existing weights ---------------------------------
# Since .dockerignore no longer excludes data/embedding_models, weights can ride
# into the build context. main() must only treat them as authoritative when a
# .prepared.json marker proves they match the pin — otherwise a stale local copy
# would be kept and blessed as the pinned revision (silently wrong model).

_INT8_FILES = ("tokenizer.json", "onnx/model_quantized.onnx", "onnx/model_quantized.onnx_data")
_REV = "a" * 40  # main() requires a 40-char lowercase hex revision


def _seed_profile(tmp_path, body, *, marker):
    profile = tmp_path / "p"
    (profile / "onnx").mkdir(parents=True)
    for rel in _INT8_FILES:
        (profile / rel).write_bytes(body)
    if marker is not None:
        (profile / ".prepared.json").write_text(json.dumps(marker), encoding="utf-8")
    return profile


def _run_main(prep, tmp_path):
    return prep.main([
        "--repo", "jinaai/x", "--revision", _REV,
        "--profile-id", "p", "--output-root", str(tmp_path), "--variant", "int8",
    ])


def test_main_redownloads_unmarked_existing_weights(prep, monkeypatch, tmp_path):
    profile = _seed_profile(tmp_path, b"STALE", marker=None)
    seen: list[str] = []
    _install_urlopen(monkeypatch, prep, lambda url: b"FRESH", record=seen)

    assert _run_main(prep, tmp_path) == 0
    assert seen, "expected a re-download when no marker vouches for the files"
    assert (profile / "tokenizer.json").read_bytes() == b"FRESH"
    assert json.loads((profile / ".prepared.json").read_text()) == {
        "repo": "jinaai/x",
        "revision": _REV,
    }


def test_main_keeps_offline_when_marker_matches(prep, monkeypatch, tmp_path):
    profile = _seed_profile(tmp_path, b"GOOD", marker={"repo": "jinaai/x", "revision": _REV})

    def explode(url):
        raise AssertionError("must not download when a matching marker is present")

    _install_urlopen(monkeypatch, prep, explode)

    assert _run_main(prep, tmp_path) == 0
    assert (profile / "tokenizer.json").read_bytes() == b"GOOD"


# --- B34-003: integrity, HTTPS, Content-Type, Content-Length, manifest -----

def test_pinned_repo_has_verified_specs(prep):
    pinned_key = (
        "jinaai/jina-embeddings-v5-text-nano-retrieval",
        "ac5d898c8d382b17167c33e5c8af644a3519b47d",
    )
    assert pinned_key in prep.PINNED_ASSET_SPECS
    for (repo, rev), specs in prep.PINNED_ASSET_SPECS.items():
        assert repo
        assert prep._SHA40_RE.fullmatch(rev)
        for rel, (size, sha256) in specs.items():
            assert isinstance(size, int) and not isinstance(size, bool) and size > 0, (repo, rel, size)
            assert isinstance(sha256, str) and prep._SHA256_RE.fullmatch(sha256), (repo, rel, sha256)
            assert sha256 == sha256.lower(), (repo, rel, sha256)

    specs = prep.PINNED_ASSET_SPECS[pinned_key]
    assert set(specs) == {
        "tokenizer.json",
        "onnx/model.onnx",
        "onnx/model.onnx_data",
        "onnx/model_quantized.onnx",
        "onnx/model_quantized.onnx_data",
    }
    assert specs["onnx/model.onnx"][0] == 90982
    assert specs["onnx/model_quantized.onnx"][0] == 131365


def test_rejects_non_https_url_and_redirect(prep, monkeypatch, tmp_path):
    dest = tmp_path / "model.onnx"
    with pytest.raises(prep.UnverifiedSourceError, match="non-HTTPS"):
        prep._download(
            "model.onnx", dest, repo="r/m", revision="abc",
            endpoints=["http://huggingface.co", "https://hf-mirror.com"], force=False,
        )
    assert not dest.exists()

    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: _FakeResp(b"payload", url="http://insecure-redirect.example/model.onnx"),
    )
    with pytest.raises(prep.UnverifiedSourceError, match="non-HTTPS"):
        prep._download_one("https://huggingface.co/r/m/resolve/abc/model.onnx", dest)
    assert not dest.exists()


def test_https_redirect_handler_blocks_http_downgrade_hop_before_request(prep, monkeypatch, tmp_path):
    import email.message
    import urllib.response

    http_calls: list[str] = []

    def _redirect_resp(url: str, location: str):
        headers = email.message.Message()
        headers["Location"] = location
        resp = urllib.response.addinfourl(io.BytesIO(b""), headers, url, code=302)
        resp.msg = "Found"
        return resp

    class _FakeHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            url = req.full_url
            if url == "https://huggingface.co/r/m/resolve/abc/downgrade.onnx":
                return _redirect_resp(url, "http://insecure.example/model.onnx")
            if url == "https://huggingface.co/r/m/resolve/abc/rel.onnx":
                return _redirect_resp(url, "/cdn/rel.onnx")
            if url == "https://huggingface.co/cdn/rel.onnx":
                headers = email.message.Message()
                headers["Content-Length"] = str(len(b"https-ok"))
                resp = urllib.response.addinfourl(io.BytesIO(b"https-ok"), headers, url, code=200)
                resp.msg = "OK"
                return resp
            raise AssertionError(f"unexpected https request: {url}")

    class _FakeHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            http_calls.append(req.full_url)
            raise AssertionError(f"HTTP hop must not be requested: {req.full_url}")

    opener = urllib.request.build_opener(
        prep._HttpsOnlyRedirectHandler(),
        _FakeHTTPSHandler(),
        _FakeHTTPHandler(),
    )
    monkeypatch.setattr(prep, "_HTTPS_OPENER", opener)
    monkeypatch.setattr(
        prep.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("urlopen wrapper must not bypass _HTTPS_OPENER")
        ),
    )

    dest = tmp_path / "downgrade.onnx"
    with pytest.raises(prep.UnverifiedSourceError, match="non-HTTPS"):
        prep._download_one("https://huggingface.co/r/m/resolve/abc/downgrade.onnx", dest)
    assert http_calls == []
    assert not dest.exists()

    ok_dest = tmp_path / "rel.onnx"
    size, _sha = prep._download_one("https://huggingface.co/r/m/resolve/abc/rel.onnx", ok_dest)
    assert size == len(b"https-ok")
    assert ok_dest.read_bytes() == b"https-ok"


def test_rejects_html_content_type_and_html_body(prep, monkeypatch, tmp_path):
    dest = tmp_path / "tokenizer.json"
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: _FakeResp(b'{"ok": true}', headers={"Content-Type": "text/html; charset=utf-8"}, url=url),
    )
    with pytest.raises(RuntimeError, match="HTML"):
        prep._download_one("https://huggingface.co/r/m/resolve/abc/tokenizer.json", dest)
    assert not dest.exists()

    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: _FakeResp(b"<!DOCTYPE html><html><body>502</body></html>", url=url),
    )
    with pytest.raises(RuntimeError, match="HTML"):
        prep._download_one("https://huggingface.co/r/m/resolve/abc/tokenizer.json", dest)
    assert not dest.exists()


def test_rejects_content_length_truncation(prep, monkeypatch, tmp_path):
    dest = tmp_path / "model.onnx"
    seen: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: _FakeResp(b"short", headers={"Content-Length": "100"}, url=url),
        record=seen,
    )
    with pytest.raises(RuntimeError, match="IncompleteRead"):
        prep._download_one("https://huggingface.co/r/m/resolve/abc/model.onnx", dest)
    assert len(seen) == prep._MAX_ATTEMPTS
    assert not dest.exists()


def test_short_read_retries_and_succeeds_for_content_length_and_pinned_size(prep, monkeypatch, tmp_path):
    import hashlib

    payload = b"complete-obj"
    digest = hashlib.sha256(payload).hexdigest()

    # Case 1: Content-Length declared, attempt 1 truncates, attempt 2 succeeds.
    calls_cl = 0

    def behavior_cl(url):
        nonlocal calls_cl
        calls_cl += 1
        if calls_cl == 1:
            return _FakeResp(b"short", headers={"Content-Length": str(len(payload))}, url=url)
        return _FakeResp(payload, headers={"Content-Length": str(len(payload))}, url=url)

    _install_urlopen(monkeypatch, prep, behavior_cl)
    dest_cl = tmp_path / "cl.onnx"
    got_size, got_sha = prep._download_one(
        "https://huggingface.co/r/m/resolve/abc/cl.onnx",
        dest_cl,
        expected_size=len(payload),
        expected_sha256=digest,
    )
    assert calls_cl == 2
    assert (got_size, got_sha) == (len(payload), digest)
    assert dest_cl.read_bytes() == payload

    # Case 2: No Content-Length header, pinned expected_size set, attempt 1 truncates, attempt 2 succeeds.
    calls_pinned = 0

    def behavior_pinned(url):
        nonlocal calls_pinned
        calls_pinned += 1
        if calls_pinned == 1:
            return _FakeResp(b"part", headers={}, url=url)
        return _FakeResp(payload, headers={}, url=url)

    _install_urlopen(monkeypatch, prep, behavior_pinned)
    dest_pinned = tmp_path / "pinned.onnx"
    got_size, got_sha = prep._download_one(
        "https://huggingface.co/r/m/resolve/abc/pinned.onnx",
        dest_pinned,
        expected_size=len(payload),
        expected_sha256=digest,
    )
    assert calls_pinned == 2
    assert (got_size, got_sha) == (len(payload), digest)
    assert dest_pinned.read_bytes() == payload

    # Case 3: Oversized payload without Content-Length fails immediately on attempt 1 as ChecksumVerificationError.
    seen_over: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: _FakeResp(payload + b"extra", headers={}, url=url),
        record=seen_over,
    )
    dest_over = tmp_path / "over.onnx"
    with pytest.raises(prep.ChecksumVerificationError, match="exceeded expected size"):
        prep._download(
            "over.onnx",
            dest_over,
            repo="r/m",
            revision="abc",
            endpoints=["https://huggingface.co", "https://hf-mirror.com"],
            force=False,
            expected_spec=(len(payload), digest),
        )
    assert len(seen_over) == 1
    assert not dest_over.exists()


def test_checksum_mismatch_is_fatal_without_mirror_fallback(prep, monkeypatch, tmp_path):
    import hashlib

    good = b"good-weights"
    bad = b"tampered-wei"
    good_spec = (len(good), hashlib.sha256(good).hexdigest())
    seen: list[str] = []

    def behavior(url):
        if "huggingface.co" in url:
            return bad
        return good

    _install_urlopen(monkeypatch, prep, behavior, record=seen)
    dest = tmp_path / "weights.onnx"
    with pytest.raises(prep.ChecksumVerificationError, match="SHA-256 mismatch"):
        prep._download(
            "weights.onnx",
            dest,
            repo="r/m",
            revision="abc",
            endpoints=["https://huggingface.co", "https://hf-mirror.com"],
            force=False,
            expected_spec=good_spec,
        )
    assert len(seen) == 1, "checksum mismatch must fail hard without trying next mirror"
    assert not dest.exists()


def test_corrupted_cached_file_is_redownloaded_and_verified(prep, monkeypatch, tmp_path):
    import hashlib

    valid_tok = b'{"version": "1.0"}'
    valid_q = b"quantized-bytes"
    valid_qd = b"quantized-data-bytes"
    payloads = {
        "tokenizer.json": valid_tok,
        "onnx/model_quantized.onnx": valid_q,
        "onnx/model_quantized.onnx_data": valid_qd,
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "repo": "jinaai/custom",
                "revision": _REV,
                "files": {
                    rel: {
                        "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                    for rel, data in payloads.items()
                },
            }
        ),
        encoding="utf-8",
    )

    profile = tmp_path / "out" / "p"
    (profile / "onnx").mkdir(parents=True)
    for rel, data in payloads.items():
        (profile / rel).write_bytes(data)
    # Corrupt one cached file; marker matches repo/revision.
    (profile / "onnx/model_quantized.onnx").write_bytes(b"corrupted-bytes")
    (profile / ".prepared.json").write_text(
        json.dumps({"repo": "jinaai/custom", "revision": _REV}),
        encoding="utf-8",
    )

    seen: list[str] = []

    def behavior(url):
        for rel, data in payloads.items():
            if url.endswith("/" + rel):
                return data
        raise AssertionError(f"unexpected url: {url}")

    _install_urlopen(monkeypatch, prep, behavior, record=seen)
    rc = prep.main(
        [
            "--repo",
            "jinaai/custom",
            "--revision",
            _REV,
            "--profile-id",
            "p",
            "--output-root",
            str(tmp_path / "out"),
            "--variant",
            "int8",
            "--manifest",
            str(manifest_path),
        ]
    )
    assert rc == 0
    assert len(seen) == 1 and seen[0].endswith("/onnx/model_quantized.onnx")
    assert (profile / "onnx/model_quantized.onnx").read_bytes() == valid_q
    assert json.loads((profile / ".prepared.json").read_text()) == {
        "repo": "jinaai/custom",
        "revision": _REV,
    }


def test_rejects_malformed_json_tokenizer_on_custom_repo(prep, monkeypatch, tmp_path):
    dest = tmp_path / "tokenizer.json"
    _install_urlopen(monkeypatch, prep, lambda url: b'{"truncated": ')
    with pytest.raises(RuntimeError, match="invalid JSON"):
        prep._download_one("https://huggingface.co/r/m/resolve/abc/tokenizer.json", dest)
    assert not dest.exists()


def test_partial_manifest_preserves_cached_checksums_for_unlisted_files(prep, monkeypatch, tmp_path):
    import hashlib

    valid_tok = b'{"version": "1.0"}'
    valid_q = b"quantized-bytes"
    valid_qd = b"quantized-data-bytes"
    payloads = {
        "tokenizer.json": valid_tok,
        "onnx/model_quantized.onnx": valid_q,
        "onnx/model_quantized.onnx_data": valid_qd,
    }
    output_root = tmp_path / "out"
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in payloads.items() if url.endswith("/" + rel)),
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "int8",
            ]
        )
        == 0
    )

    # Corrupt an ONNX file that the partial manifest omits.
    profile = output_root / "p"
    (profile / "onnx/model_quantized.onnx").write_bytes(b"corrupted-after-init")

    partial_manifest = tmp_path / "partial.json"
    partial_manifest.write_text(
        json.dumps(
            {
                "repo": "jinaai/custom",
                "revision": _REV,
                "files": {
                    "tokenizer.json": {
                        "size": len(valid_tok),
                        "sha256": hashlib.sha256(valid_tok).hexdigest(),
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    seen: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in payloads.items() if url.endswith("/" + rel)),
        record=seen,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "int8",
                "--manifest",
                str(partial_manifest),
            ]
        )
        == 0
    )
    assert len(seen) == 1 and seen[0].endswith("/onnx/model_quantized.onnx")
    assert (profile / "onnx/model_quantized.onnx").read_bytes() == valid_q


def test_preparing_single_variant_preserves_other_variant_checksums_for_same_revision(prep, monkeypatch, tmp_path):
    payloads = {
        "tokenizer.json": b'{"version": "1.0"}',
        "onnx/model.onnx": b"fp32-model",
        "onnx/model.onnx_data": b"fp32-data",
        "onnx/model_quantized.onnx": b"int8-model",
        "onnx/model_quantized.onnx_data": b"int8-data",
    }
    output_root = tmp_path / "out"
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in payloads.items() if url.endswith("/" + rel)),
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "both",
            ]
        )
        == 0
    )

    # Re-run fp32 only: int8 checksums must stay in .checksums.json for the same repo/revision.
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "fp32",
            ]
        )
        == 0
    )
    profile = output_root / "p"
    checksums = json.loads((profile / ".checksums.json").read_text(encoding="utf-8"))
    assert "onnx/model_quantized.onnx" in checksums
    assert "onnx/model_quantized.onnx_data" in checksums

    # Corrupt an int8 file; preparing int8 detects the corruption using the preserved checksum.
    (profile / "onnx/model_quantized.onnx").write_bytes(b"corrupted-int8")
    seen: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in payloads.items() if url.endswith("/" + rel)),
        record=seen,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "int8",
            ]
        )
        == 0
    )
    assert len(seen) == 1 and seen[0].endswith("/onnx/model_quantized.onnx")
    assert (profile / "onnx/model_quantized.onnx").read_bytes() == payloads["onnx/model_quantized.onnx"]

    # Revision change drops old checksums, removes stale other-variant files,
    # and never reuses stale v1 weights on a subsequent variant run.
    new_rev = "b" * 40
    v2_payloads = {
        "tokenizer.json": b'{"version": "2.0"}',
        "onnx/model.onnx": b"fp32-model-v2",
        "onnx/model.onnx_data": b"fp32-data-v2",
        "onnx/model_quantized.onnx": b"int8-model-v2",
        "onnx/model_quantized.onnx_data": b"int8-data-v2",
    }
    v2_fp32_seen: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in v2_payloads.items() if url.endswith("/" + rel)),
        record=v2_fp32_seen,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                new_rev,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "fp32",
            ]
        )
        == 0
    )
    assert len(v2_fp32_seen) == 3
    updated_checksums = json.loads((profile / ".checksums.json").read_text(encoding="utf-8"))
    assert set(updated_checksums) == {"tokenizer.json", "onnx/model.onnx", "onnx/model.onnx_data"}
    assert not (profile / "onnx/model_quantized.onnx").exists()
    assert not (profile / "onnx/model_quantized.onnx_data").exists()

    # Subsequent int8 prepare on new_rev fetches fresh v2 int8 files and records v2 hashes.
    v2_int8_seen: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in v2_payloads.items() if url.endswith("/" + rel)),
        record=v2_int8_seen,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                new_rev,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "int8",
            ]
        )
        == 0
    )
    assert sorted(u.split(f"/resolve/{new_rev}/", 1)[1] for u in v2_int8_seen) == [
        "onnx/model_quantized.onnx",
        "onnx/model_quantized.onnx_data",
    ]
    assert (profile / "onnx/model_quantized.onnx").read_bytes() == v2_payloads["onnx/model_quantized.onnx"]
    assert (profile / "onnx/model_quantized.onnx_data").read_bytes() == v2_payloads["onnx/model_quantized.onnx_data"]

    import hashlib

    final_checksums = json.loads((profile / ".checksums.json").read_text(encoding="utf-8"))
    assert final_checksums == {
        rel: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for rel, data in sorted(v2_payloads.items())
    }


def test_unrecorded_stale_file_is_not_reused_when_checksums_marker_exists(prep, monkeypatch, tmp_path):
    import hashlib

    v2_payloads = {
        "tokenizer.json": b'{"version": "2.0"}',
        "onnx/model.onnx": b"fp32-model-v2",
        "onnx/model.onnx_data": b"fp32-data-v2",
        "onnx/model_quantized.onnx": b"int8-model-v2",
        "onnx/model_quantized.onnx_data": b"int8-data-v2",
    }
    output_root = tmp_path / "out"
    profile = output_root / "p"
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in v2_payloads.items() if url.endswith("/" + rel)),
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "fp32",
            ]
        )
        == 0
    )

    # Simulate an unrecorded stale int8 file left on disk while .checksums.json only tracks fp32.
    (profile / "onnx/model_quantized.onnx").write_bytes(b"stale-unrecorded-int8")
    seen: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in v2_payloads.items() if url.endswith("/" + rel)),
        record=seen,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "int8",
            ]
        )
        == 0
    )
    assert sorted(u.split(f"/resolve/{_REV}/", 1)[1] for u in seen) == [
        "onnx/model_quantized.onnx",
        "onnx/model_quantized.onnx_data",
    ]
    assert (profile / "onnx/model_quantized.onnx").read_bytes() == v2_payloads["onnx/model_quantized.onnx"]
    checksums = json.loads((profile / ".checksums.json").read_text(encoding="utf-8"))
    assert checksums["onnx/model_quantized.onnx"] == {
        "size": len(v2_payloads["onnx/model_quantized.onnx"]),
        "sha256": hashlib.sha256(v2_payloads["onnx/model_quantized.onnx"]).hexdigest(),
    }


def test_force_and_normal_runs_recover_from_corrupt_utf8_markers(prep, monkeypatch, tmp_path):
    import hashlib

    payloads = {
        "tokenizer.json": b'{"version": "utf8-fix"}',
        "onnx/model.onnx": b"fp32-model-utf8",
        "onnx/model.onnx_data": b"fp32-data-utf8",
    }
    output_root = tmp_path / "out"
    profile = output_root / "p"
    (profile / "onnx").mkdir(parents=True)
    for rel, data in payloads.items():
        (profile / rel).write_bytes(b"stale")
    (profile / ".prepared.json").write_text(
        json.dumps({"repo": "jinaai/custom", "revision": _REV}),
        encoding="utf-8",
    )

    # Case 1: invalid UTF-8 .checksums.json + matching .prepared.json with --force succeeds & rebuilds.
    (profile / ".checksums.json").write_bytes(b"\xff\xfe")
    seen_force: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in payloads.items() if url.endswith("/" + rel)),
        record=seen_force,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "fp32",
                "--force",
            ]
        )
        == 0
    )
    assert len(seen_force) == 3
    expected_checksums = {
        rel: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for rel, data in sorted(payloads.items())
    }
    assert json.loads((profile / ".checksums.json").read_text(encoding="utf-8")) == expected_checksums

    # Case 2: invalid UTF-8 .checksums.json + matching .prepared.json WITHOUT --force recovers cleanly.
    (profile / ".checksums.json").write_bytes(b"\xff\xfe")
    seen_normal: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in payloads.items() if url.endswith("/" + rel)),
        record=seen_normal,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "fp32",
            ]
        )
        == 0
    )
    assert len(seen_normal) == 3
    assert json.loads((profile / ".checksums.json").read_text(encoding="utf-8")) == expected_checksums

    # Case 3: invalid UTF-8 .prepared.json recovers, triggers re-download, and rewrites both markers.
    (profile / ".prepared.json").write_bytes(b"\xff\xfe")
    seen_marker: list[str] = []
    _install_urlopen(
        monkeypatch,
        prep,
        lambda url: next(data for rel, data in payloads.items() if url.endswith("/" + rel)),
        record=seen_marker,
    )
    assert (
        prep.main(
            [
                "--repo",
                "jinaai/custom",
                "--revision",
                _REV,
                "--profile-id",
                "p",
                "--output-root",
                str(output_root),
                "--variant",
                "fp32",
            ]
        )
        == 0
    )
    assert len(seen_marker) == 3
    assert json.loads((profile / ".prepared.json").read_text(encoding="utf-8")) == {
        "repo": "jinaai/custom",
        "revision": _REV,
    }
    assert json.loads((profile / ".checksums.json").read_text(encoding="utf-8")) == expected_checksums
