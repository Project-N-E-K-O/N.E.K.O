"""Exercise incremental counting, exact overflow checks, and summary cutover."""

from __future__ import annotations

import pytest

from main_logic.omni_offline_client import _streaming as streaming


class _CharTokenizer:
    """Fake tokenizer charging one token per character; records every text it counts."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, text: str) -> int:
        self.calls.append(text)
        return len(text)

    def full_calls(self, *, shorter_than: int) -> int:
        return sum(1 for text in self.calls if len(text) >= shorter_than)


@pytest.fixture()
def tokenizer(monkeypatch):
    fake = _CharTokenizer()
    monkeypatch.setattr(streaming, "count_tokens", fake)
    return fake


def _run_chunks(chunks, limit, tokenizer, *, summary=False):
    est = None
    exact = False
    verify_overflow = True
    full = ""
    lengths = []
    for chunk in chunks:
        full_text = full + chunk
        est, exact = streaming._guard_token_length(
            est, exact, full, chunk, full_text, limit, verify_overflow=verify_overflow
        )
        if summary and est > limit:
            verify_overflow = False
        full = full_text
        lengths.append(est)
    return lengths, exact, tokenizer


def test_incremental_estimate_stays_within_slack_of_the_exact_count(tokenizer):
    chunks = [f"chunk-{i}." for i in range(30)]
    lengths, exact, fake = _run_chunks(chunks, limit=10_000, tokenizer=tokenizer)

    total = "".join(chunks)
    assert lengths[-1] == len(total)
    # 远离预算时只数新增片段：没有任何一次计数超过单个 chunk 的长度
    assert exact is False
    assert max(len(text) for text in fake.calls) <= max(len(chunk) for chunk in chunks)


def test_summary_counts_exactly_near_budget_and_at_first_overflow(tokenizer):
    chunks = ["a" * 10 for _ in range(20)]
    lengths, exact, fake = _run_chunks(chunks, limit=120, tokenizer=tokenizer, summary=True)

    assert exact is True
    assert fake.full_calls(shorter_than=11) == 2
    # 越界判定点与整段计数一致：第 12 块（120 token）时正好到达上限，第 13 块越界
    assert lengths[11] == 120
    assert lengths[12] == 130


def test_zero_length_limit_still_reports_the_first_chunk(tokenizer):
    lengths, exact, fake = _run_chunks(["hello", "world"], limit=0, tokenizer=tokenizer, summary=True)

    assert lengths == [5, 10]
    assert exact is True
    # limit=0 时第一块就进余量窗口：整段精确计数拿到的是当时的全文 "hello"
    # （既有 chunk 计数的一次，也有整段计数的一次），之后不再重复整段计数。
    assert fake.calls.count("hello") == 2
    assert "helloworld" not in fake.calls


def test_overflow_after_calibration_accounts_for_tokens_merged_across_chunks(monkeypatch):
    counts = {"world": 1, "hello world": 2}
    monkeypatch.setattr(streaming, "count_tokens", counts.__getitem__)

    est, exact = streaming._guard_token_length(2, True, "hello ", "world", "hello world", 2)

    assert (est, exact) == (2, True)


def test_estimate_continues_from_the_previous_value_after_a_reset(tokenizer):
    est, exact = streaming._guard_token_length(None, False, "", "abc", "abc", 1000)
    assert (est, exact) == (3, False)

    # reset 后（None/False）不能把上一轮的累加值带进来
    est, exact = streaming._guard_token_length(None, False, "", "de", "de", 1000)
    assert (est, exact) == (2, False)
