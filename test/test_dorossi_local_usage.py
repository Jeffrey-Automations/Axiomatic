"""`dorossi_local_usage_totals` —— `/dorossi tokens` 本機用量段的純計算。

這支函式是 owner-only `/dorossi tokens` 第一段（「這支 bot 自己的 Dorossi 用量
＋美元估算」）唯一的計算來源，讀的是 append-only 帳本 `dorossi_usage.ndjson`。它的
合約有三條硬性要求，全部在這裡釘住：

* **永不 raise**：檔案缺席／某幾列是壞 JSON、不是 dict、缺 `ts` 或 `ts` 不是有限
  數——一律跳過那一列，不得讓整則指令回覆炸掉。
* **三個時窗都對**：今日＝同一個本地日曆日、近 7 日＝滾動 7×86400 秒、累計＝全部。
  每一格都要同時算對 token（`in`＋`out`）與美元（`cost_usd` 直接加總）。
* **壞列不進帳**：壞的一列不能污染任何一格的小計（否則報表會悄悄多算或少算）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "axiomatic"))

import dorossi_backend as db  # noqa: E402


# 固定一個「現在」：2026-01-15 12:00:00 當地時間，換成 epoch 供全檔共用。
_NOW = time.mktime((2026, 1, 15, 12, 0, 0, 0, 0, -1))
_DAY = 86400.0


def _write(path: Path, records) -> None:
    """把 record（dict）或原始字串逐行寫進帳本；字串原樣寫（用來塞壞列）。"""
    lines = []
    for rec in records:
        lines.append(rec if isinstance(rec, str)
                     else json.dumps(rec, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_three_windows_token_and_usd():
    """今日／近 7 日／累計各自的 token（in＋out）與美元加總都要對。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        _write(p, [
            {"ts": _NOW - 1, "in": 100, "out": 10, "cost_usd": 1.0},      # 今日
            {"ts": _NOW - 2 * _DAY, "in": 200, "out": 20, "cost_usd": 2.5},  # 近 7 日
            {"ts": _NOW - 10 * _DAY, "in": 300, "out": 30, "cost_usd": 4.0},  # 只進累計
        ])
        out = db.dorossi_local_usage_totals(_NOW, path=p)

    assert out["today"] == {"tokens": 110, "usd": 1.0, "unpriced": 0}
    assert out["last7d"] == {"tokens": 330, "usd": 3.5, "unpriced": 0}
    assert out["lifetime"] == {"tokens": 660, "usd": 7.5, "unpriced": 0}


def test_today_is_same_local_calendar_day_not_rolling_24h():
    """今日以**本地日曆日**為界：今天稍早（同一天但超過 24 小時前也算今天）算今日；
    昨天深夜（不到 24 小時前但已跨日）不算今日。"""
    import tempfile
    day_start = time.mktime(time.localtime(_NOW)[:3] + (0, 0, 0, 0, 0, -1))
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        _write(p, [
            {"ts": day_start + 5, "in": 10, "out": 0, "cost_usd": 0.1},     # 今天 00:00 剛過
            {"ts": day_start - 5, "in": 99, "out": 0, "cost_usd": 9.9},     # 昨天 23:59
        ])
        out = db.dorossi_local_usage_totals(_NOW, path=p)

    assert out["today"] == {"tokens": 10, "usd": 0.1, "unpriced": 0}
    # 昨晚那一列仍在近 7 日與累計裡。
    assert out["last7d"]["tokens"] == 109
    assert out["lifetime"]["tokens"] == 109


def test_seven_day_window_boundary_is_inclusive_rolling():
    """近 7 日窗是 `ts >= now - 7*86400`：正好 7 天前算進、7 天又 1 秒前不算。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        _write(p, [
            {"ts": _NOW - 7 * _DAY, "in": 1, "out": 0, "cost_usd": 0.0},      # 剛好 7 天
            {"ts": _NOW - 7 * _DAY - 1, "in": 500, "out": 0, "cost_usd": 0.0},  # 超過一秒
        ])
        out = db.dorossi_local_usage_totals(_NOW, path=p)

    assert out["last7d"]["tokens"] == 1
    assert out["lifetime"]["tokens"] == 501


def test_malformed_lines_are_skipped_not_raised():
    """壞 JSON、不是 dict、缺 `ts`、`ts` 非有限數、空白列——全部跳過且不 raise，
    好的列照算。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        _write(p, [
            "{ this is not json",
            "[1, 2, 3]",                                     # 是 JSON 但不是 dict
            "   ",                                            # 空白
            {"in": 5, "out": 5, "cost_usd": 1.0},            # 缺 ts
            {"ts": "nope", "in": 5, "out": 5, "cost_usd": 1.0},  # ts 不是數字
            {"ts": float("nan"), "in": 9, "out": 9, "cost_usd": 9.0},  # ts 是 NaN
            {"ts": _NOW - 1, "in": 40, "out": 2, "cost_usd": 3.0},     # 唯一好列
        ])
        out = db.dorossi_local_usage_totals(_NOW, path=p)

    assert out["today"] == {"tokens": 42, "usd": 3.0, "unpriced": 0}
    assert out["lifetime"] == {"tokens": 42, "usd": 3.0, "unpriced": 0}


def test_missing_fields_and_bad_values_count_as_zero():
    """缺 `in`／`out`／`cost_usd`、或值是 bool／非有限數，都當 0，不得 raise。
    有效的 `ts` 讓這一列仍被納入時窗（只是加 0）。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        _write(p, [
            {"ts": _NOW - 1},                                            # 只有 ts
            {"ts": _NOW - 1, "in": True, "out": 3, "cost_usd": True},    # bool 不算
            {"ts": _NOW - 1, "in": 1, "out": 1, "cost_usd": float("inf")},  # inf 當 0
        ])
        out = db.dorossi_local_usage_totals(_NOW, path=p)

    assert out["today"] == {"tokens": 5, "usd": 0.0, "unpriced": 0}


def test_missing_file_returns_zeros():
    """檔案根本不存在：三格全 0，不 raise。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "does_not_exist.ndjson"
        out = db.dorossi_local_usage_totals(_NOW, path=p)

    blank = {"tokens": 0, "usd": 0.0, "unpriced": 0}
    assert out == {"today": blank, "last7d": blank, "lifetime": blank}


def test_empty_file_returns_zeros():
    """空檔（含只有空白列）：三格全 0。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        p.write_text("\n  \n\n", encoding="utf-8")
        out = db.dorossi_local_usage_totals(_NOW, path=p)

    assert out["today"]["tokens"] == 0
    assert out["lifetime"]["usd"] == 0.0


def test_path_accepts_string_not_only_pathlib():
    """`path` 給字串也要能讀（渲染端傳的是預設的 Path，但介面別挑型別）。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        _write(p, [{"ts": _NOW - 1, "in": 7, "out": 3, "cost_usd": 0.5}])
        out = db.dorossi_local_usage_totals(_NOW, path=str(p))

    assert out["today"] == {"tokens": 10, "usd": 0.5, "unpriced": 0}


def test_gemini_estimate_keeps_actual_charge_unknown():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dorossi_usage.ndjson"
        _write(p, [{"ts": _NOW - 1, "backend": "gemini", "in": 100,
                    "out": 20, "cost_usd": 0.01, "cost_estimated": True,
                    "cost_unknown": True}])
        out = db.dorossi_local_usage_totals(_NOW, path=p)
    assert out["today"] == {"tokens": 120, "usd": 0.01, "unpriced": 1}


def test_cached_tokens_are_included(tmp_path):
    p = tmp_path / "usage.ndjson"
    _write(p, [{"ts": _NOW - 1, "in": 2, "cr": 1000, "cc": 300, "out": 20}])
    assert db.dorossi_local_usage_totals(_NOW, path=p)["today"]["tokens"] == 1322


def test_usage_by_model_and_backend_comparison(tmp_path):
    p = tmp_path / "usage.ndjson"
    _write(p, [
        {"ts": _NOW - 10, "backend": "claude_code", "model": "claude-opus-4-6",
         "in": 100, "cr": 900, "cc": 0, "out": 200, "cost_usd": 1.2},
        {"ts": _NOW - 20, "backend": "claude_code", "model": "claude-opus-4-6",
         "in": 100, "cr": 400, "cc": 0, "out": 100, "cost_usd": 0.6, "fail": "TimeoutError"},
        {"ts": _NOW - 30, "backend": "codex", "model": "gpt-5.4",
         "in": 500, "cr": 500, "cc": 0, "out": 300, "cost_usd": 0.0, "cost_unknown": True},
        {"ts": _NOW - 40, "backend": "gemini", "model": "gemini-4-neon-high",
         "in": 200, "cr": 800, "cc": 0, "out": 400, "cost_usd": 0.02, "cost_unknown": True},
        {"ts": _NOW - 10 * _DAY, "backend": "codex", "model": "gpt-5.4",
         "in": 9999, "out": 1, "cost_usd": 0.0},
    ])
    by_model = db.dorossi_local_usage_by_model(_NOW, path=p, window="last7d")
    assert [row["model"] for row in by_model] == [
        "claude-opus-4-6", "gemini-4-neon-high", "gpt-5.4"
    ]
    assert by_model[0]["rounds"] == 2
    assert by_model[0]["fails"] == 1
    assert by_model[0]["tokens"] == 1800

    compared = db.dorossi_compare_backends(_NOW, path=p, window="last7d")
    by_backend = {row["backend"]: row for row in compared}
    assert by_backend["claude_code"]["success_rate"] == 0.5
    assert by_backend["codex"]["success_rate"] == 1.0
    assert by_backend["gemini"]["cache_hit_rate"] == 0.8


def test_recommend_model_ranks_by_bottleneck_and_flags_low_pools():
    codex_report = "主要額度：已用 85%，重置 <t:1:R>\n次要額度：已用 20%，重置 <t:2:R>"
    agy_report = (
        "Gemini：5 小時剩餘 41%（重設 <t:1:R>）；本週剩餘 67%（重設 <t:2:F>）\n"
        "Claude／GPT：5 小時剩餘 100%；本週剩餘 100%"
    )
    rec = db.dorossi_recommend_model(codex_report=codex_report, agy_report=agy_report)
    assert rec["recommended_pool"] == "agy_claude_gpt"
    assert [c["pool"] for c in rec["candidates"]] == ["agy_claude_gpt", "agy_gemini", "codex"]
    assert rec["candidates"][2]["bottleneck"] == 15
    assert rec["candidates"][2]["status"] == "緊繃"
    assert "Codex" in rec["reason_owner"] and "偏緊" in rec["reason_owner"]
    assert "Codex" not in rec["reason_generic"]
    assert "Claude" not in rec["reason_generic"]


def test_score_answer_comparison_ranks_models_and_skips_invalid_values():
    result = db.dorossi_score_answer_comparison([
        {"model": "Neon", "task": "review",
         "scores": {"accuracy": 5, "completeness": 5, "actionability": 4,
                    "risk_catching": 5, "conciseness": 4}},
        {"model": "Codex", "task": "review",
         "scores": {"accuracy": 5, "completeness": 4, "actionability": 5,
                    "risk_catching": 4, "conciseness": 5}},
        {"model": "Claude", "task": "review",
         "scores": {"accuracy": 4, "completeness": 4, "actionability": 4,
                    "risk_catching": 4, "conciseness": 4, "bad": 99}},
        {"model": "Broken", "task": "review", "scores": {"accuracy": True, "completeness": 9}},
    ])
    assert result["winner"] == "Neon"
    assert [r["model"] for r in result["ranking"]] == ["Neon", "Codex", "Claude"]
    assert result["ranking"][0]["overall"] == 4.6


def test_cc_round_info_and_record_usage_persist_backend_and_model(tmp_path, monkeypatch):
    p = tmp_path / "usage.ndjson"
    monkeypatch.setattr(db, "DOROSSI_USAGE_FILE", p)
    info = db._dorossi_cc_round_info({
        "total_cost_usd": 0.42,
        "modelUsage": {
            "claude-haiku-4-5": {"inputTokens": 10, "outputTokens": 5},
            "claude-opus-4-6": {"inputTokens": 500, "cacheReadInputTokens": 200, "outputTokens": 100},
        },
    })
    assert info["backend"] == "claude_code"
    assert info["model"] == "claude-opus-4-6"
    db._dorossi_record_usage(info)
    db._dorossi_record_usage({
        "in": 50, "cr": 10, "cc": 0, "out": 20, "cost_usd": 0.0,
        "cost_unknown": True, "backend": "codex", "model": "gpt-5.4",
    })
    rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows[0]["backend"] == "claude_code" and rows[0]["model"] == "claude-opus-4-6"
    assert rows[1]["backend"] == "codex" and rows[1]["model"] == "gpt-5.4"


# ---- codex 的用量是整個 thread 的累計（2026-12-17 實測 codex-cli 0.177.4）---------
#
# 同一個 thread 連續三輪 `exec resume` 的 `turn.completed.usage`：output 5 → 10 → 15、
# input 17142 → 34538 → 52188。直接記帳會把整段對話每一輪重算一次。

_CODEX_TURNS = [
    {"input_tokens": 17142, "cached_input_tokens": 9728, "output_tokens": 5},
    {"input_tokens": 34538, "cached_input_tokens": 26867, "output_tokens": 10},
    {"input_tokens": 52188, "cached_input_tokens": 44260, "output_tokens": 15},
]


def _ledger(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def test_codex_cumulative_usage_is_recorded_as_per_round_deltas(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DOROSSI_USAGE_FILE", tmp_path / "usage.ndjson")
    monkeypatch.setattr(db, "_CODEX_USAGE_MARKS", {})
    tid = "01a27fba-97ee-7420-934f-05e9bbf22670"
    db._dorossi_record_codex_round(_CODEX_TURNS[0], thread_id=tid, resumed_id=None,
                                   model="gpt-5.5")
    for usage in _CODEX_TURNS[1:]:
        db._dorossi_record_codex_round(usage, thread_id=tid, resumed_id=tid, model="gpt-5.5")
    rows = _ledger(tmp_path / "usage.ndjson")
    assert [r["out"] for r in rows] == [5, 5, 5]
    assert [r.get("acct", "call") for r in rows] == ["call", "delta", "delta"]
    # 三輪加起來＝最後一次回報的累計值，一個 token 都不多算。
    last = _CODEX_TURNS[-1]
    assert sum(r["cr"] for r in rows) == last["cached_input_tokens"]
    assert sum(r["in"] for r in rows) == last["input_tokens"] - last["cached_input_tokens"]
    assert all(r["backend"] == "codex" and r["model"] == "gpt-5.5"
               and r["cost_unknown"] is True for r in rows)


def test_codex_baselines_are_kept_in_memory_and_bounded(tmp_path, monkeypatch):
    """這個 repo 沒有基準檔：每個 thread 的累計基準只留在記憶體，而且有上限。重啟之後第一個
    resume 輪沒有基準，記 0（`base`），不重算整段對話。"""
    monkeypatch.setattr(db, "DOROSSI_USAGE_FILE", tmp_path / "usage.ndjson")
    monkeypatch.setattr(db, "_CODEX_USAGE_MARKS", {})
    monkeypatch.setattr(db, "_CODEX_USAGE_MARKS_MAX", 2)
    for tid in ("a", "b", "c"):
        db._dorossi_record_codex_round(_CODEX_TURNS[0], thread_id=tid, resumed_id=None)
    assert list(db._CODEX_USAGE_MARKS) == ["b", "c"]       # 最舊的那個被擠掉
    db._dorossi_record_codex_round(_CODEX_TURNS[1], thread_id="a", resumed_id="a")
    assert _ledger(tmp_path / "usage.ndjson")[-1]["acct"] == "base"


def test_codex_round_usage_without_a_baseline_does_not_inflate():
    info, mark = db._dorossi_codex_round_usage(
        _CODEX_TURNS[2], thread_id="t", resumed_id="t", baseline=None)
    assert info["acct"] == "base"
    assert all(info[k] == 0 for k in ("in", "cr", "cc", "out"))
    assert mark["sid"] == "t" and mark["out"] == 15       # 下一輪就有基準了
    # 別的 thread 的基準不算數
    other = dict(mark, sid="other")
    info, _ = db._dorossi_codex_round_usage(
        _CODEX_TURNS[2], thread_id="t", resumed_id="t", baseline=other)
    assert info["acct"] == "base"


def test_codex_round_usage_falls_back_to_the_report_when_a_counter_goes_back():
    _, mark = db._dorossi_codex_round_usage(
        _CODEX_TURNS[2], thread_id="t", resumed_id=None, baseline=None)
    info, _ = db._dorossi_codex_round_usage(
        _CODEX_TURNS[0], thread_id="t", resumed_id="t", baseline=mark)
    assert info["acct"] == "reset" and info["out"] == 5


def test_codex_round_usage_ignores_empty_or_malformed_usage():
    for usage in (None, {}, "x", {"input_tokens": 0, "output_tokens": 0},
                  {"input_tokens": True, "output_tokens": "9"}):
        assert db._dorossi_codex_round_usage(
            usage, thread_id="t", resumed_id=None, baseline=None) == (None, None)
    info, _ = db._dorossi_codex_round_usage(
        _CODEX_TURNS[0], thread_id="t", resumed_id=None, baseline=None, model=None)
    assert "model" not in info                              # 沒指定就不編一個名字


def test_rows_without_backend_or_model_still_count(tmp_path):
    """這次改動之前的列只有 token 與金額（gemini 列另有 backend／model）。"""
    p = tmp_path / "usage.ndjson"
    _write(p, [
        {"ts": _NOW - 1, "in": 10, "cr": 90, "cc": 0, "out": 5, "cost_usd": 0.5},
        {"ts": _NOW - 2, "in": 1, "out": 1, "cost_usd": 0.1, "backend": "gemini",
         "model": "gemini-3.8-flash-medium", "cost_unknown": True},
        {"ts": _NOW - 3, "in": 1, "out": 1, "model": "gpt-5.5"},
    ])
    rows = {r["model"]: r for r in db.dorossi_local_usage_by_model(_NOW, path=p)}
    assert rows["claude_code:default"]["tokens"] == 105
    assert rows["claude_code:default"]["backend"] == "claude_code"
    assert rows["gemini-3.8-flash-medium"]["backend"] == "gemini"
    assert rows["gpt-5.5"]["backend"] == "codex"
    totals = db.dorossi_local_usage_totals(_NOW, path=p)
    assert sum(r["tokens"] for r in rows.values()) == totals["today"]["tokens"]


def test_backend_comparison_reuses_rows_instead_of_reading_again(tmp_path):
    p = tmp_path / "usage.ndjson"
    _write(p, [{"ts": _NOW - 1, "backend": "codex", "in": 1, "out": 1},
               {"ts": _NOW - 1, "in": 1, "cr": 3, "out": 1}])
    rows = db.dorossi_local_usage_by_model(_NOW, path=p)
    missing = tmp_path / "nope.ndjson"
    compared = db.dorossi_compare_backends(_NOW, path=missing, rows=rows)
    assert {r["backend"] for r in compared} == {"codex", "claude_code"}


def test_the_default_ledger_path_is_read_at_call_time(tmp_path, monkeypatch):
    p = tmp_path / "usage.ndjson"
    _write(p, [{"ts": _NOW - 1, "backend": "codex", "model": "m", "in": 7, "out": 0}])
    monkeypatch.setattr(db, "DOROSSI_USAGE_FILE", p)
    assert db.dorossi_local_usage_by_model(_NOW)[0]["tokens"] == 7


def test_recommendation_reads_what_the_real_formatters_print():
    """推薦段是從兩份額度報告的**文字**還原數字的，所以要拿真的格式化函式的輸出來驗：
    哪天報告的措辭改了，推薦會安靜地消失，只有這一支會紅。"""
    import discord_bot as b
    from _dorossi_gemini import parse_agy_usage_report
    codex_text = b._format_codex_account_usage(
        {}, {"rateLimits": {"primary": {"usedPercent": 85, "resetsAt": 1},
                            "secondary": {"usedPercent": 20, "resetsAt": 2}}})
    assert db.extract_codex_quota_from_report(codex_text) == {"five_hour": 15, "weekly": 80}
    agy_text = parse_agy_usage_report(
        "Gemini Models\tWeekly Limit Remaining\t67%\t2026-12-21T13:16:58Z\n"
        "Gemini Models\tFive Hour Limit Remaining\t41%\t2026-12-16T17:18:45Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\t100%\t\n")
    quotas = db.extract_agy_quota_from_report(agy_text)
    assert quotas["gemini"]["five_hour"]["remaining"] == 41
    assert quotas["gemini"]["weekly"]["remaining"] == 67
    assert quotas["claude_gpt"] == {"five_hour": {"remaining": 100, "reset_epoch": None}}
    rec = db.dorossi_recommend_model(codex_report=codex_text, agy_report=agy_text)
    assert rec["recommended_pool"] == "agy_claude_gpt"
    # 查詢失敗的那句話不是額度
    assert db.dorossi_recommend_model(
        codex_report="查詢失敗，請確認 Codex CLI 已登入。",
        agy_report="查詢未提供此後端額度。")["recommended_pool"] is None


def test_round_info_and_record_keeps_the_claude_model(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DOROSSI_USAGE_FILE", tmp_path / "usage.ndjson")
    db._dorossi_round_info_and_record({
        "total_cost_usd": 0.1, "usage": {"input_tokens": 3, "output_tokens": 4},
        "modelUsage": {"claude-opus-5-5": {"inputTokens": 3, "outputTokens": 4}},
    })
    row = _ledger(tmp_path / "usage.ndjson")[0]
    assert row["backend"] == "claude_code" and row["model"] == "claude-opus-5-5"
