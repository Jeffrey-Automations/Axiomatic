"""異常情境與回歸測試套件（長期留存於專案）。

涵蓋四大高風險邊界情境：
1. 產圖成功瞬間斷線（下載中斷、跨重啟續跑、重複圖回退、單圖交接競爭）；
2. 寫入進度時程序崩潰（原子寫入失敗保留舊檔、毀損檢查點降級、路徑遍歷防線、續跑計數與相鄰同題組）；
3. 執行途中修改佇列（動態新增／取代、途中縮增與 `is_last`、`end` 標記、單次 char2 與 `skip`、fallback 填欄失敗）；
4. 多個 Bot 實例與跨行程併發操作（單一實例鎖互斥與降級、暫停與解除暫停競爭）。

"""
from __future__ import annotations

import errno
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "axiomatic"))

import _dashboard_console as dc  # noqa: E402
import _queue_consume as qc  # noqa: E402
import _run_progress as rp  # noqa: E402
import _supervisor as sup  # noqa: E402
import _webrunner_shared as ws  # noqa: E402
from test_webrunner_shared import FakeBrowserPort, _RunBatchHarness  # noqa: E402


# ---------------------------------------------------------------------------
# 情境一：產圖成功瞬間斷線
# ---------------------------------------------------------------------------

def test_disconnect_during_download_aborts_without_incrementing_saved(tmp_path, monkeypatch):
    """產圖已產出新圖 URL，但下載瞬間瀏覽器斷線 → 不得累加 saved、不得偽造存檔。"""
    prog_file = tmp_path / "webrunner_progress.json"
    out_dir = tmp_path / "output" / "Amiya"
    monkeypatch.setattr(rp, "PROGRESS_FILE", prog_file)
    monkeypatch.setattr(ws, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(ws, "WEBRUNNER_PAUSE_FILE", tmp_path / "webrunner.pause")
    monkeypatch.setattr(ws, "emit_event", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "snap", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "get_main_image_src", lambda _p: None)
    monkeypatch.setattr(ws, "generate_one_image", lambda *_a, **_k: "blob:img-1")
    monkeypatch.setattr(ws, "download_image_with_retry", lambda *_a, **_k: False)

    def _browser_gone(_port, _where):
        raise RuntimeError("browser disconnected right after generation")

    monkeypatch.setattr(ws, "_abort_if_browser_gone", _browser_gone)
    rp.write_progress("P1", "Amiya", "", "", "Amiya", 5)

    cfg = {
        "images_per_character": 5,
        "inter_image_delay_sec": (0.0, 0.0),
        "generate_max_retries": 1,
        "generate_retry_delay_sec": (0.0, 0.0),
        "download_max_retries": 1,
        "consecutive_fail_abort": 3,
    }
    with pytest.raises(RuntimeError, match="disconnected"):
        ws.generate_loop(FakeBrowserPort(), "Amiya", cfg, 0.0, out_dir=out_dir)

    assert rp.read_progress()["saved"] == 0
    assert list(out_dir.glob("*.png")) == []


def test_disconnect_mid_character_preserves_saved_and_resumes_at_next_index(
    tmp_path, monkeypatch
):
    """存下 2/5 張後在第 3 張斷線，重啟續跑應留在同資料夾並從 #0003 補齊其餘 3 張。"""
    prog_file = tmp_path / "webrunner_progress.json"
    out_dir = tmp_path / "output" / "Amiya"
    monkeypatch.setattr(rp, "PROGRESS_FILE", prog_file)
    monkeypatch.setattr(ws, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(ws, "WEBRUNNER_PAUSE_FILE", tmp_path / "webrunner.pause")
    monkeypatch.setattr(ws, "emit_event", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "snap", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "check_dom_request", lambda _p: None)
    monkeypatch.setattr(ws, "check_single_image_request", lambda _p: False)
    monkeypatch.setattr(ws, "get_main_image_src", lambda _p: None)
    monkeypatch.setattr(ws.time, "sleep", lambda _s: None)

    counter = {"n": 0, "fail_at": 3}

    def _gen(*_a, **_k):
        counter["n"] += 1
        if counter["n"] == counter["fail_at"]:
            raise RuntimeError("transport lost on image 3")
        return f"blob:img-{counter['n']}"

    def _dl(_port, src, save_path: Path, **_k):
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_bytes(rp.PNG_SIGNATURE + src.encode() + rp.PNG_END)
        return True

    monkeypatch.setattr(ws, "generate_one_image", _gen)
    monkeypatch.setattr(ws, "download_image_with_retry", _dl)
    rp.write_progress("P1", "Amiya", "", "", "Amiya", 5)

    cfg = {
        "images_per_character": 5,
        "inter_image_delay_sec": (0.0, 0.0),
        "generate_max_retries": 1,
        "generate_retry_delay_sec": (0.0, 0.0),
        "download_max_retries": 1,
        "consecutive_fail_abort": 3,
    }
    with pytest.raises(RuntimeError, match="transport lost"):
        ws.generate_loop(FakeBrowserPort(), "Amiya", cfg, 0.0, out_dir=out_dir)

    existing, next_idx = rp.folder_image_stats(out_dir)
    assert existing == 2 and next_idx == 3
    assert rp.read_progress()["saved"] == 2

    # 第二輪續跑：不再斷線，只應補產 3 張（#0003..#0005）
    counter["fail_at"] = 999
    total = ws.generate_loop(
        FakeBrowserPort(), "Amiya", cfg, 0.0, out_dir=out_dir, resume_count=existing
    )
    assert total == 5
    pngs = sorted(p.name for p in out_dir.glob("*.png"))
    assert len(pngs) == 5
    assert any("_0003_" in name for name in pngs)
    assert any("_0005_" in name for name in pngs)


def test_duplicate_image_from_site_is_unlinked_and_rolls_back_saved(tmp_path, monkeypatch):
    """站方用新 blob URL 回傳與前張逐 byte 相同的舊圖 → 應刪檔並把 saved 退回。"""
    prog_file = tmp_path / "webrunner_progress.json"
    out_dir = tmp_path / "output" / "Amiya"
    monkeypatch.setattr(rp, "PROGRESS_FILE", prog_file)
    monkeypatch.setattr(ws, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(ws, "WEBRUNNER_PAUSE_FILE", tmp_path / "webrunner.pause")
    monkeypatch.setattr(ws, "emit_event", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "snap", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "check_dom_request", lambda _p: None)
    monkeypatch.setattr(ws, "check_single_image_request", lambda _p: False)
    monkeypatch.setattr(ws, "get_main_image_src", lambda _p: None)
    monkeypatch.setattr(ws.time, "sleep", lambda _s: None)

    srcs = iter(["blob:a", "blob:b"])
    monkeypatch.setattr(ws, "generate_one_image", lambda *_a, **_k: next(srcs))

    def _dl(_port, _src, save_path: Path, **_k):
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_bytes(b"IDENTICAL-PNG-BYTES")
        return True

    monkeypatch.setattr(ws, "download_image_with_retry", _dl)
    rp.write_progress("P1", "Amiya", "", "", "Amiya", 2)

    cfg = {
        "images_per_character": 2,
        "inter_image_delay_sec": (0.0, 0.0),
        "generate_max_retries": 1,
        "generate_retry_delay_sec": (0.0, 0.0),
        "download_max_retries": 1,
        "consecutive_fail_abort": 3,
    }
    saved = ws.generate_loop(FakeBrowserPort(), "Amiya", cfg, 0.0, out_dir=out_dir)
    assert saved == 1
    assert len(list(out_dir.glob("*.png"))) == 1
    assert rp.read_progress()["saved"] == 1


def test_single_image_handoff_must_not_delete_next_pumped_request(tmp_path, monkeypatch):
    """R1 完成送出事件後，Bot 立即 pump 下一筆 R2 到磁碟；WebRunner 收尾不得把 R2 刪掉。"""
    req_file = tmp_path / "single_image_request.json"
    monkeypatch.setattr(ws, "SINGLE_IMAGE_REQUEST_FILE", req_file)
    req_file.write_text(json.dumps({"request_id": "R1", "prompt": "p1"}), encoding="utf-8")

    def _fake_serve(_port, req, in_band=False):
        assert req["request_id"] == "R1"
        # 模擬 serve 內先發 single_image_done，Bot 收到後立即寫入 R2
        req_file.write_text(json.dumps({"request_id": "R2", "prompt": "p2"}), encoding="utf-8")

    monkeypatch.setattr(ws, "serve_single_image_request", _fake_serve)
    assert ws.check_single_image_request(FakeBrowserPort(), in_band=False) is True
    assert req_file.exists(), "剛寫入的下一筆請求 R2 被 R1 的 finally 無條件刪除了"
    assert json.loads(req_file.read_text(encoding="utf-8"))["request_id"] == "R2"


# ---------------------------------------------------------------------------
# 情境二：寫入進度時程序崩潰
# ---------------------------------------------------------------------------

def test_crash_during_progress_replace_preserves_previous_checkpoint_and_cleans_tmp(
    tmp_path, monkeypatch
):
    """`update_saved` 在 `os.replace` 階段失敗時，舊檢查點必須完好且不得殘留 .tmp。"""
    prog_file = tmp_path / "webrunner_progress.json"
    monkeypatch.setattr(rp, "PROGRESS_FILE", prog_file)
    rp.write_progress("P1", "Amiya", "", "", "Amiya", 10)
    rp.update_saved(5)
    assert rp.read_progress()["saved"] == 5

    monkeypatch.setattr(rp.os, "replace", lambda _a, _b: (_ for _ in ()).throw(OSError("crash")))
    rp.update_saved(6)

    assert rp.read_progress()["saved"] == 5
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.parametrize(
    "raw",
    [b"", b'{"folder": "Amiya"', b"\xff\xfe\xfd", b"[1, 2, 3]", b"null"],
)
def test_truncated_or_corrupt_progress_file_degrades_to_none_without_crashing(
    tmp_path, monkeypatch, raw
):
    """半寫入、空檔、非 UTF-8 或非 dict 的進度檔必須安全降級為 None，絕不拋例外。"""
    prog_file = tmp_path / "webrunner_progress.json"
    monkeypatch.setattr(rp, "PROGRESS_FILE", prog_file)
    prog_file.write_bytes(raw)
    assert rp.read_progress() is None


@pytest.mark.parametrize(
    "bad_folder",
    [None, 123, "", "   ", ".", "..", "../escape", "sub/dir", r"sub\dir", "C:\\temp"],
)
def test_resume_folder_rejects_traversal_and_malformed_values(tmp_path, bad_folder):
    """受損或帶路徑遍歷的 folder 欄位必須一律退回 None。"""
    assert rp.resume_folder({"folder": bad_folder}, tmp_path) is None


def test_resume_must_not_reset_checkpoint_saved_to_zero():
    """已有 3 張圖的續跑，在存下第 4 張前崩潰時，檢查點的 saved 不該被歸零成 0。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.patch("WEBRUNNER_PAUSE_FILE", h.dir / "webrunner.pause")
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["Amiya"])
        h.cfg_over["images_per_character"] = 10
        out_dir = h.dir / "output" / "Amiya"
        out_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(1, 4):
            (out_dir / f"Amiya_{idx:04d}_20261216_120000.png").write_bytes(rp.PNG_SIGNATURE + rp.PNG_END)
        rp.write_progress("P1", "Amiya", "", "", "Amiya", 10,
                          generation=ws.GENERATION_IDENTITY)
        rp.update_saved(3)

        def _crash_immediately(*_a, **_k):
            raise RuntimeError("crash before image 4")

        h.patch("generate_loop", _crash_immediately)
        with pytest.raises(RuntimeError, match="crash before image 4"):
            ws.run_batch(FakeBrowserPort(), "e", "p",
                         setup_fn=lambda: True, minimize_fn=lambda: None)

        assert rp.read_progress()["saved"] == 3


def test_stale_checkpoint_after_pop_must_not_skip_adjacent_identical_pair(monkeypatch):
    """相鄰兩組同提示詞：第 1 組已 pop 但 clear_progress 失敗時，第 2 組不該被 0 張跳過。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.patch("WEBRUNNER_PAUSE_FILE", h.dir / "webrunner.pause")
        h.write_queue("todo_prompt.md", ["P1", "P1"])
        h.write_queue("todo_character1.md", ["Amiya", "Amiya"])
        h.cfg_over["images_per_character"] = 2
        h.cfg_over["restart_chrome_every_n_characters"] = 1
        generated = []

        def _fake_gen(port, name, cfg, batch_start, out_dir=None, resume_count=0, **_k):
            target = cfg["images_per_character"]
            new_imgs = max(0, target - resume_count)
            generated.append((out_dir.name, resume_count, new_imgs))
            out_dir.mkdir(parents=True, exist_ok=True)
            for idx in range(resume_count + 1, target + 1):
                (out_dir / f"{name}_{idx:04d}_20261216_120000.png").write_bytes(rp.PNG_SIGNATURE + rp.PNG_END)
            return target

        h.patch("generate_loop", _fake_gen)
        # 模擬第 1 組 pop 後 clear_progress 遇 Windows 鎖檔失敗，接著重啟
        monkeypatch.setattr(rp, "clear_progress", lambda: None)

        def _crash_on_restart(*_a, **_k):
            raise RuntimeError("crash right after pop")

        port = FakeBrowserPort()
        port.restart = _crash_on_restart
        with pytest.raises(RuntimeError, match="crash right after pop"):
            ws.run_batch(port, "e", "p", setup_fn=lambda: True, minimize_fn=lambda: None)

        # 第 1 組已 pop 剩第 2 組；重新開跑應為第 2 組實際產出 2 張新圖，而非 resume_count=2 直接 pop
        generated.clear()
        port2 = FakeBrowserPort()
        port2.restart = lambda *_a: None
        rc = ws.run_batch(port2, "e", "p", setup_fn=lambda: True, minimize_fn=lambda: None)
        assert rc == 0
        assert generated and generated[0][2] == 2


# ---------------------------------------------------------------------------
# 情境三：執行途中修改佇列
# ---------------------------------------------------------------------------

def test_mid_run_append_is_picked_up_and_backed_up():
    """產圖途中由外部追加新角色，應在同一輪被撿起執行且 .backup/ 留下備份。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.patch("WEBRUNNER_PAUSE_FILE", h.dir / "webrunner.pause")
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["Amiya"])
        ran = []

        def _gen(port, name, cfg, batch_start, out_dir=None, **_k):
            ran.append(name)
            if len(ran) == 1:
                h.write_queue("todo_prompt.md", ["P1", "P2"])
                h.write_queue("todo_character1.md", ["Amiya", "Kaltsit"])
            return cfg["images_per_character"]

        h.patch("generate_loop", _gen)
        rc = ws.run_batch(FakeBrowserPort(), "e", "p",
                          setup_fn=lambda: True, minimize_fn=lambda: None)
        assert rc == 0
        assert ran == ["Amiya", "Kaltsit"]
        assert list((h.dir / ".backup").glob("*.bak"))


def test_mid_run_front_replacement_prevents_popping_new_front():
    """產圖途中把前端條目改成新角色時，front-match 守衛不得誤刪新條目。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.patch("WEBRUNNER_PAUSE_FILE", h.dir / "webrunner.pause")
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["Amiya"])
        ran = []

        def _gen(port, name, cfg, batch_start, out_dir=None, **_k):
            ran.append(name)
            if len(ran) == 1:
                h.write_queue("todo_character1.md", ["Exusiai"])
            return cfg["images_per_character"]

        h.patch("generate_loop", _gen)
        rc = ws.run_batch(FakeBrowserPort(), "e", "p",
                          setup_fn=lambda: True, minimize_fn=lambda: None)
        assert rc == 0
        assert ran == ["Amiya", "Exusiai"]
        assert h.read_lines("todo_character1.md") == []


def test_mid_run_shrink_to_single_entry_must_not_regenerate_completed_char():
    """開跑為 [a, b]，產 a 途中刪掉 b；a 完成後必須被 pop，不得當輪立刻重產第二次 a。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.patch("WEBRUNNER_PAUSE_FILE", h.dir / "webrunner.pause")
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["Amiya", "Kaltsit"])
        ran = []

        def _gen(port, name, cfg, batch_start, out_dir=None, **_k):
            ran.append(name)
            if len(ran) == 1:
                h.write_queue("todo_character1.md", ["Amiya"])
            return cfg["images_per_character"]

        h.patch("generate_loop", _gen)
        rc = ws.run_batch(FakeBrowserPort(), "e", "p",
                          setup_fn=lambda: True, minimize_fn=lambda: None)
        assert rc == 0
        assert ran == ["Amiya"]


def test_mid_run_append_on_single_pair_must_retain_padded_prompt():
    """開跑為 [P1] + [Amiya]，產圖途中追加 Kaltsit；P1 應保留給 Kaltsit 而非被提前 pop。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.patch("WEBRUNNER_PAUSE_FILE", h.dir / "webrunner.pause")
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["Amiya"])
        (h.dir / "prompt.md").write_text("FALLBACK_PROMPT\n", encoding="utf-8")
        seen_prompts = []

        def _gen(port, name, cfg, batch_start, out_dir=None, refill=None, **_k):
            seen_prompts.append((name, refill[0] if refill else None))
            if len(seen_prompts) == 1:
                h.write_queue("todo_character1.md", ["Amiya", "Kaltsit"])
            return cfg["images_per_character"]

        h.patch("generate_loop", _gen)
        rc = ws.run_batch(FakeBrowserPort(), "e", "p",
                          setup_fn=lambda: True, minimize_fn=lambda: None)
        assert rc == 0
        assert seen_prompts == [("Amiya", "P1"), ("Kaltsit", "P1")]


def test_end_sentinel_after_equal_length_queue_must_pop_last_character():
    """todo_prompt=[P1, P2, end] 配 todo_character1=[a, b]：跑完 P2+b 後，b 必須已被 pop。"""
    batches, (rem_p, rem_1, _rem_2, _rem_u), stopped = qc.simulate(
        ["P1", "P2", "end"], ["a", "b"], [], []
    )
    assert stopped is True
    assert [(b[0], b[1]) for b in batches] == [("P1", "a"), ("P2", "b")]
    assert rem_p == []
    assert rem_1 == []


def test_short_char2_with_skip_must_not_pair_or_steal_failed_entry():
    """Pair 0 (a + x) 失敗保留後，Pair 1 (b) 不得繼承 x，更不得把 x 從 index 0 偷 pop。"""
    batches, (_rem_p, rem_1, rem_2, _rem_u), _stopped = qc.simulate(
        ["P1", "P2"], ["a", "b"], ["x"], [], fail_set={0}
    )
    assert batches[1][2] == ""
    assert rem_1 == ["a"]
    assert rem_2 == ["x"]


def test_fallback_only_fill_failure_must_not_infinite_loop():
    """真實佇列全空、僅有 fallback 且 skip >= 1 時，decide() 應回 ACTION_BREAK 而非永遠重試。"""
    dec = qc.decide(
        [], [], [], [],
        ["FB_PROMPT"], ["FB_C1"], [], [],
        True, True, False, False,
        skip=1, produced=0,
    )
    assert dec.action == qc.ACTION_BREAK


# ---------------------------------------------------------------------------
# 情境四：多個 Bot 實例與跨行程併發操作
# ---------------------------------------------------------------------------

def test_single_instance_lock_blocks_concurrent_holder_and_releases(tmp_path):
    """同一鎖檔在持有期間必須擋下第二個實例，釋放後才允許新實例取得。"""
    lock_file = tmp_path / ".discord_bot.lock"
    first = sup.acquire_single_instance_lock(lock_file)
    assert first is not None and not first.degraded
    try:
        second = sup.acquire_single_instance_lock(lock_file)
        assert second is None
    finally:
        first.release()

    third = sup.acquire_single_instance_lock(lock_file)
    assert third is not None and not third.degraded
    third.release()


def test_single_instance_lock_degrades_gracefully_on_non_contention_oserror(
    tmp_path, monkeypatch
):
    """鎖呼叫本身因檔案系統不支援而失敗（非競爭 errno）應回傳 degraded=True，不得誤判為重複實例。"""
    lock_file = tmp_path / ".discord_bot.lock"
    err = OSError(errno.ENOLCK, "locks unsupported")
    if sup.os.name == "nt":
        import msvcrt
        monkeypatch.setattr(msvcrt, "locking", lambda *_a: (_ for _ in ()).throw(err))
    else:
        import fcntl
        monkeypatch.setattr(fcntl, "flock", lambda *_a: (_ for _ in ()).throw(err))
    lock = sup.acquire_single_instance_lock(lock_file)
    assert lock is not None and lock.degraded is True
    lock.release()


def test_concurrent_dashboard_console_append_must_preserve_all_messages(
    tmp_path, monkeypatch
):
    """兩個執行緒同時呼叫 append_message，兩筆訊息都必須保存且 seq 不得重複。"""
    outbox = tmp_path / "dashboard_console_out.json"
    barrier = threading.Barrier(2, timeout=2.0)
    seqs = []
    errors = []

    def _worker(label):
        try:
            barrier.wait()
            seqs.append(dc.append_message(label, outbox=outbox))
        except Exception as exc:  # pylint: disable=broad-except
            errors.append(exc)

    t1 = threading.Thread(target=_worker, args=("msg-A",))
    t2 = threading.Thread(target=_worker, args=("msg-B",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert not errors
    assert all(s is not None for s in seqs) and len(set(seqs)) == 2
    msgs = dc.read_messages(outbox=outbox)["messages"]
    assert {m["text"] for m in msgs} == {"msg-A", "msg-B"}


def test_pause_after_current_must_not_resurrect_after_concurrent_resume(
    tmp_path, monkeypatch
):
    """WebRunner 剛讀出 after_current、Bot 同時執行 resume 刪檔時，不得把暫停檔寫回磁碟。"""
    pause_file = tmp_path / "webrunner.pause"
    pause_file.write_text(json.dumps({"mode": "after_current"}), encoding="utf-8")
    monkeypatch.setattr(ws, "WEBRUNNER_PAUSE_FILE", pause_file)
    monkeypatch.setattr(ws, "emit_event", lambda *_a, **_k: None)

    from types import SimpleNamespace

    real_atomic = rp.atomic_write_text
    ready = threading.Event()
    resumed = threading.Event()
    blocked = []

    def _resume():
        try:
            with ws.file_lock(pause_file, timeout=0.05):
                pause_file.unlink(missing_ok=True)
        except TimeoutError:
            blocked.append(True)
        ready.set()
        with ws.file_lock(pause_file):
            pause_file.unlink(missing_ok=True)
        resumed.set()

    bot = threading.Thread(target=_resume)

    def _race_write(path: Path, text: str) -> bool:
        bot.start()
        assert ready.wait(2)
        return real_atomic(path, text)

    monkeypatch.setattr(rp, "atomic_write_text", _race_write)

    def _bounded_sleep(_s):
        assert resumed.wait(2)
        assert not pause_file.exists()

    monkeypatch.setattr(ws, "time", SimpleNamespace(sleep=_bounded_sleep))
    ws.wait_if_paused("pair boundary")
    bot.join(timeout=2)
    assert blocked and not pause_file.exists()

def _batch():
    return ws.run_batch(FakeBrowserPort(), "e", "p", setup_fn=lambda: True, minimize_fn=lambda: None)


def test_interrupted_pop_finishes_only_missing_writes_before_generation():
    with _RunBatchHarness() as h:
        h.write_queue("todo_prompt.md", ["P1", "P2"])
        h.write_queue("todo_character1.md", ["a", "b"])
        write = ws.write_todo_characters

        def _crash(path, rows):
            if path == ws.TODO_FILE_1:
                raise OSError("interrupted pop")
            write(path, rows)

        h.patch("write_todo_characters", _crash)
        with pytest.raises(OSError, match="interrupted pop"):
            _batch()
        assert h.read_lines("todo_prompt.md") == ["P2"]
        assert h.read_lines("todo_character1.md") == ["a", "b"]
        h.patch("write_todo_characters", write)
        assert _batch() == 0
        assert [call["name"] for call in h.gen_calls] == ["a", "b"]
        assert not h.read_lines("todo_character1.md")
        assert not h.read_lines("todo_prompt.md")
        assert rp.read_progress() is None


def test_two_partial_rows_resume_in_original_folders_after_cursor_shift():
    with _RunBatchHarness() as h:
        h.cfg_over["images_per_character"] = 3
        h.write_queue("todo_prompt.md", ["P1", "P2"])
        h.write_queue("todo_character1.md", ["a", "b"])
        folders = {}

        def _partial(port, name, cfg, start, out_dir, **kwargs):
            folders[name] = out_dir
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "1.png").write_bytes(rp.PNG_SIGNATURE + rp.PNG_END)
            rp.update_saved(1)
            if name == "b":
                raise RuntimeError("interrupted while generating b")
            return 1

        original = ws.generate_loop
        h.patch("generate_loop", _partial)
        with pytest.raises(RuntimeError, match="interrupted"):
            _batch()
        h.patch("generate_loop", original)
        assert _batch() == 0
        assert [(call["out_dir"], call["resume_count"]) for call in h.gen_calls] == [
            (folders["a"], 1), (folders["b"], 1)]
        assert rp.read_progress() is None


def test_zero_save_retains_end_for_the_next_attempt():
    with _RunBatchHarness() as h:
        h.write_queue("todo_prompt.md", ["P1", "end", "P3"])
        h.gen_saved = 0
        assert _batch() == ws.RC_ZERO_PROGRESS
        assert h.read_lines("todo_prompt.md") == ["P1", "end", "P3"]
        assert not h.events_of("todo_done")


def test_exhausted_first_pair_is_zero_progress():
    with _RunBatchHarness() as h:
        h.write_queue("todo_prompt.md", ["P1"])

        def _fail(*args, **kwargs):
            raise ws.ConsecutiveFailures("exhausted")

        h.patch("generate_loop", _fail)
        assert _batch() == ws.RC_ZERO_PROGRESS
        assert h.events_of("critical_error")
        assert h.read_lines("todo_prompt.md") == ["P1"]


def test_incomplete_png_does_not_count_but_its_index_stays_reserved(tmp_path):
    (tmp_path / "a_0002_20260101_000001.png").write_bytes(b"")
    (tmp_path / "a_0003_20260101_000001.png").write_bytes(rp.PNG_SIGNATURE)
    (tmp_path / "a_0004_20260101_000001.png").write_bytes(b"bad")
    assert rp.folder_image_stats(tmp_path) == (0, 5)


def test_pair_in_character_name_does_not_consume_pause_count(tmp_path, monkeypatch):
    marker = tmp_path / "webrunner.pause"
    monkeypatch.setattr(ws, "WEBRUNNER_PAUSE_FILE", marker)
    marker.write_text(json.dumps({"mode": "after_pairs", "remaining": 2}), encoding="utf-8")
    ws.wait_if_paused("repair image")
    assert json.loads(marker.read_text(encoding="utf-8"))["remaining"] == 2

def test_partial_pop_conflict_preserves_external_edits_and_journal():
    with _RunBatchHarness() as h:
        h.write_queue("todo_prompt.md", ["P1", "P2"])
        h.write_queue("todo_character1.md", ["a", "b"])
        write = ws.write_todo_characters

        def _crash(path, rows):
            if path == ws.TODO_FILE_1:
                raise OSError("interrupted pop")
            write(path, rows)

        h.patch("write_todo_characters", _crash)
        with pytest.raises(OSError, match="interrupted pop"):
            _batch()
        h.patch("write_todo_characters", write)
        original_identity = ws.GENERATION_IDENTITY
        h.patch("GENERATION_IDENTITY", "different-profile")
        assert _batch() == ws.RC_PROFILE_CHANGED
        assert h.read_lines("todo_character1.md") == ["a", "b"]
        h.patch("GENERATION_IDENTITY", original_identity)
        h.write_queue("todo_character1.md", ["edited", "b"])
        assert _batch() == ws.RC_PROFILE_CHANGED
        assert h.read_lines("todo_character1.md") == ["edited", "b"]
        assert "committing" in rp.read_progress()
        assert not h.events_of("generation_blocked")


def test_resume_does_not_spend_an_extra_pair_from_pause_countdown():
    with _RunBatchHarness() as h:
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["a"])
        h.cfg_over["images_per_character"] = 3
        folder = h.dir / "output" / "a"
        folder.mkdir(parents=True)
        (folder / "1.png").write_bytes(rp.PNG_SIGNATURE + rp.PNG_END)
        rp.write_progress("P1", "a", "", "", "a", 3, saved=1, generation=ws.GENERATION_IDENTITY)
        marker = h.dir / "webrunner.pause"
        h.patch("WEBRUNNER_PAUSE_FILE", marker)
        marker.write_text(json.dumps({"mode": "after_pairs", "remaining": 3}), encoding="utf-8")

        def _generate(*args, **kwargs):
            assert kwargs["resume_count"] == 1
            assert json.loads(marker.read_text(encoding="utf-8"))["remaining"] == 3
            return 3

        h.patch("generate_loop", _generate)
        assert _batch() == 0
        assert json.loads(marker.read_text(encoding="utf-8"))["remaining"] == 2


def test_crash_after_partial_save_is_not_a_zero_progress_exit():
    with _RunBatchHarness() as h:
        h.write_queue("todo_prompt.md", ["P1", "P2"])
        h.write_queue("todo_character1.md", ["a", "b"])

        def _crash(port, name, cfg, start, out_dir, **kwargs):
            if name == "a":
                return 0
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "1.png").write_bytes(rp.PNG_SIGNATURE + rp.PNG_END)
            raise RuntimeError("crash after save")

        h.patch("generate_loop", _crash)
        with pytest.raises(RuntimeError, match="crash after save"):
            _batch()


def test_short_char2_uses_default_after_retained_row():
    batches, queues, _ = qc.simulate(
        ["P1", "P2"], ["a", "b"], ["x"], [], fb_2_text="fallback", fail_set={0})
    assert [row[2] for row in batches] == ["x", "fallback"]
    assert queues[2] == ["x"]


def test_prepend_during_generation_pops_the_completed_row_at_its_new_index():
    """產圖途中有人在完成的那一列前面插了一列（prompt 與 char1 都插）：在新位置 pop 它。

    2026-12-16 之前這個情況會寫一份綁著舊順序雜湊的 pop 紀錄，每次重啟都在它上面
    丟 `GenerationProfileChanged`（rc=6、bot 說「生成設定已變更」）——診斷錯、而且
    使用者不把順序改回去就永遠卡住。現在完整的四欄在目前的佇列裡剛好一格，就 pop
    那一格：不重產、不停、插進來的那一列照常接著產。
    """
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["a"])
        ran = []

        def generate(port, name, cfg, *args, **kwargs):
            ran.append(name)
            if len(ran) == 1:
                h.write_queue("todo_prompt.md", ["P0", "P1"])
                h.write_queue("todo_character1.md", ["z", "a"])
            return cfg["images_per_character"]

        h.patch("generate_loop", generate)
        assert _batch() == 0
        assert ran == ["a", "z"], "完成的那一列不可以重產，插進來的那一列要照常產"
        assert h.read_lines("todo_prompt.md") == []
        assert h.read_lines("todo_character1.md") == []
        assert rp.read_progress() is None
        assert _batch() == 0, "第二次啟動沒有任何東西卡著"
        assert ran == ["a", "z"]


def _reorder_mid_generation(h, prompts, chars, ran):
    def generate(port, name, cfg, *args, **kwargs):
        ran.append(name)
        if len(ran) == 1:
            h.write_queue("todo_prompt.md", prompts)
            h.write_queue("todo_character1.md", chars)
        return cfg["images_per_character"]
    return generate


def test_an_ambiguous_relocation_stops_for_a_human_without_wedging():
    """完成的那一列在新的佇列裡出現兩次：不猜，停下來（`RC_QUEUE_REORDERED`）。

    要釘的四件事：(1) 停的時候什麼都沒 pop、也沒寫會卡住重啟的 pop 紀錄；(2) 使用者
    什麼都不做就重啟，重新比對、還是不猜，再停一次，而且**不產圖**；(3) 那一列的檢查點
    還在；(4) 使用者把重複的拿掉之後，那一列直接 pop、不重產，批次接著跑。
    """
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.write_queue("todo_prompt.md", ["P1"])
        h.write_queue("todo_character1.md", ["a"])
        ran = []
        h.patch("generate_loop", _reorder_mid_generation(
            h, ["P0", "P1", "P1"], ["z", "a", "a"], ran))

        assert _batch() == sup.RC_QUEUE_REORDERED
        assert sup.webrunner_exit_needs_human(sup.RC_QUEUE_REORDERED)
        assert h.read_lines("todo_prompt.md") == ["P0", "P1", "P1"]
        assert h.read_lines("todo_character1.md") == ["z", "a", "a"]
        progress = rp.read_progress()
        assert "committing" not in progress, "不可以留下綁著雜湊的 pop 紀錄"
        assert progress["reordered"]["batch"] == ["P1", "a", "", ""]
        assert (progress["prompt"], progress["char1"]) == ("P1", "a"), "檢查點要留著"
        assert not h.events_of("todo_done")

        assert _batch() == sup.RC_QUEUE_REORDERED, "沒排好就再停一次"
        assert ran == ["a"], "停著的時候不可以產圖"
        assert "reordered" in rp.read_progress()

        h.write_queue("todo_prompt.md", ["P0", "P1"])
        h.write_queue("todo_character1.md", ["z", "a"])
        assert _batch() == 0
        assert ran == ["a", "z"], "排好之後完成的那一列直接 pop，不重產"
        assert h.read_lines("todo_prompt.md") == []
        assert h.read_lines("todo_character1.md") == []
        assert rp.read_progress() is None


def test_a_row_moved_behind_the_cursor_with_no_full_match_stops_once():
    """`/todo move 2 top` 只動 char1：完成的四欄 (P1, a) 在新佇列裡一格都沒有，而原本的
    char1 那一列跑到游標後面——有插隊的跡象，不猜，停下來。

    使用者把順序改回去 → 那一列 pop、不重產。（不改的話下一次啟動放掉標記照常跑，
    見下一支。）
    """
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.write_queue("todo_prompt.md", ["P1", "P2"])
        h.write_queue("todo_character1.md", ["a", "b"])
        ran = []
        h.patch("generate_loop", _reorder_mid_generation(
            h, ["P1", "P2"], ["b", "a"], ran))

        assert _batch() == sup.RC_QUEUE_REORDERED
        assert h.read_lines("todo_prompt.md") == ["P1", "P2"]
        assert h.read_lines("todo_character1.md") == ["b", "a"]

        h.write_queue("todo_character1.md", ["a", "b"])
        assert _batch() == 0
        assert ran == ["a", "b"]
        assert h.read_lines("todo_prompt.md") == []
        assert h.read_lines("todo_character1.md") == []


def test_a_stop_with_no_match_is_released_by_the_next_start():
    """零格的那一種只停一次：使用者看過之後再 `/run`、佇列沒動，那一列已經不在佇列裡，
    放掉標記照常跑（不 pop 任何東西）。不可以每次重啟都停在同一個地方。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.write_queue("todo_prompt.md", ["P1", "P2"])
        h.write_queue("todo_character1.md", ["a", "b"])
        ran = []
        h.patch("generate_loop", _reorder_mid_generation(
            h, ["P1", "P2"], ["b", "a"], ran))
        assert _batch() == sup.RC_QUEUE_REORDERED

        assert _batch() == 0
        # 現在的佇列配出來的是 (P1, b)、(P2, a)：兩組都沒產過。
        assert ran == ["a", "b", "a"]
        assert h.read_lines("todo_prompt.md") == []
        assert h.read_lines("todo_character1.md") == []
        assert rp.read_progress() is None


@pytest.mark.parametrize("char2_after", [
    pytest.param(None, id="whole-row-0-deleted"),
    pytest.param(["x", ""], id="only-char2-row-0-deleted"),
])
def test_a_blank_char2_row_further_down_is_not_evidence_of_reordering(char2_after):
    """角色2 佇列 `["", "x", ""]`，產第 0 列時第 0 列被刪掉：後面那個空白列不是「那一列
    被移到後面」的證據——空白列在角色2 佇列裡到處都是。不停、不卡，照常往下跑。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.write_queue("todo_prompt.md", ["P1", "P2", "P3"])
        h.write_queue("todo_character1.md", ["a", "b", "c"])
        h.write_queue("todo_character2.md", ["", "x", ""])
        ran = []

        def generate(port, name, cfg, *args, **kwargs):
            ran.append(name)
            if len(ran) == 1:
                if char2_after is None:
                    h.write_queue("todo_prompt.md", ["P2", "P3"])
                    h.write_queue("todo_character1.md", ["b", "c"])
                    h.write_queue("todo_character2.md", ["x", ""])
                else:
                    h.write_queue("todo_character2.md", char2_after)
            return cfg["images_per_character"]

        h.patch("generate_loop", generate)
        assert _batch() == 0
        assert ran == ["a", "b", "c"]
        for name in ("todo_prompt.md", "todo_character1.md", "todo_character2.md"):
            assert (h.dir / name).read_text(encoding="utf-8") == "", name
        assert rp.read_progress() is None


def test_a_relocated_pop_moves_other_checkpoints_by_identity():
    """在完成的那一列前面插了兩列、pop 在新位置：後面那一列的續跑檢查點要依四欄身分
    找到它的新位置，不是照「pop 位置之後的往前挪一格」那條規則（那條在插隊之後是錯的）。"""
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        real = (["P1", "P2"], ["a", "b"], [], [])
        for position, (prompt, char1) in enumerate(zip(real[0], real[1])):
            rp.write_progress(prompt, char1, "", "", char1, 10,
                              generation=ws.GENERATION_IDENTITY, position=position)
        h.write_queue("todo_prompt.md", ["Q", "P0", "P1", "P2"])
        h.write_queue("todo_character1.md", ["y", "z", "a", "b"])
        decision = qc.decide(*real, *real, False, False, False, False, 0, 0)
        assert decision.batch == ("P1", "a", "", "")

        ws._commit_pop(real, decision, 0)

        assert h.read_lines("todo_prompt.md") == ["Q", "P0", "P2"]
        assert h.read_lines("todo_character1.md") == ["y", "z", "b"]
        records = rp.checkpoints()
        assert sorted(records) == [2], records
        assert (records[2]["prompt"], records[2]["char1"]) == ("P2", "b")


@pytest.mark.parametrize("cut", [
    pytest.param(lambda: 0, id="empty"),
    pytest.param(lambda: 1, id="mid-character"),
    # 第一列完整寫完、第二列還沒寫：讀起來是一份「合法但少一列」的佇列，雜湊兩邊都對不上。
    pytest.param(lambda: len(ws._todo_file_bytes(["乙"])), id="first-line-only"),
])
def test_a_pop_write_killed_halfway_is_finished_on_restart(cut):
    """佇列檔是就地覆寫，被砍在寫入途中會留下預定內容的開頭一段（含空檔、含切在多位元組
    字元中間的那種）。那不是使用者的編輯：下一次啟動照 pop 紀錄補寫完，不可以停在
    「pop 與編輯衝突」上（那會每次重啟都停）。"""
    with _RunBatchHarness() as h:
        h.write_queue("todo_prompt.md", ["P1", "P2", "P3"])
        h.write_queue("todo_character1.md", ["甲", "乙", "丙"])
        write = ws.write_todo_characters

        def _killed(path, rows):
            if path == ws.TODO_FILE_1:
                path.write_bytes(ws._todo_file_bytes(rows)[:cut()])
                raise OSError("killed mid-write")
            write(path, rows)

        h.patch("write_todo_characters", _killed)
        with pytest.raises(OSError, match="killed mid-write"):
            _batch()
        assert "committing" in rp.read_progress()
        h.patch("write_todo_characters", write)
        assert _batch() == 0
        assert [call["name"] for call in h.gen_calls] == ["甲", "乙", "丙"], "不重產、不停"
        assert h.read_lines("todo_prompt.md") == []
        assert h.read_lines("todo_character1.md") == []
        assert rp.read_progress() is None


def test_the_reordered_rc_is_distinct_and_needs_a_human():
    # 8 here: upstream uses 7, which is `RC_PROFILE_CHANGED` in this repo, and 5 is
    # `RC_SETUP_INCOMPLETE`, so the webrunner rc contract has a value more.
    assert sup.RC_QUEUE_REORDERED == ws.RC_QUEUE_REORDERED == 8
    assert len({0, 1, 2, sup.RC_ZERO_PROGRESS, sup.RC_GENERATION_BLOCKED,
                sup.RC_SETUP_INCOMPLETE, sup.RC_SERVED_ONESHOT, sup.RC_PROFILE_CHANGED,
                sup.RC_QUEUE_REORDERED}) == 9
    assert sup.webrunner_exit_needs_human(sup.RC_QUEUE_REORDERED)
    assert not sup.webrunner_exit_made_no_progress(sup.RC_QUEUE_REORDERED)
    assert not issubclass(ws.QueueReordered, ws.GenerationProfileChanged), (
        "子類的話 run_batch 會先被設定變更那一支接走，bot 又會說「生成設定已變更」")


# ---------------------------------------------------------------------------
# 2026-12-16 審查修正的回歸測試
# ---------------------------------------------------------------------------

def test_padded_end_behind_the_cursor_stops_the_run_instead_of_spinning():
    """游標已經走過 todo_prompt 的最後一列、而最後一列是 `end` 時，`pair_todos` 會用它補位。

    修正前那個補位的 `end` 讓 run_batch 在佇列鎖裡讀到 `skip >= len(current)` 就
    `continue`，而磁碟沒變、下一圈做出同一個決定——沒有進展也沒有睡眠的無限迴圈。
    這裡用邊界暫停的呼叫次數當上限：超過就是在空轉。
    """
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        h.write_queue("todo_prompt.md", ["P1", "P2", "P3"])
        h.write_queue("todo_character1.md", ["a", "b", "c", "d"])
        h.cfg_over["images_per_character"] = 10
        h.gen_saved = 1   # 存了一張、未達門檻：保留在前端、游標越過
        boundaries = {"n": 0}

        def _boundary(_where):
            boundaries["n"] += 1
            if boundaries["n"] == 3:
                # 兩列都被保留之後（skip == 2），使用者把 prompt 佇列改短、尾端放 `end`。
                h.write_queue("todo_prompt.md", ["P1", "end"])
            if boundaries["n"] > 20:
                pytest.fail("run_batch 在補位的 `end` 上空轉")

        h.patch("wait_if_paused", _boundary)
        rc = _batch()
        assert rc == 0
        assert len(h.gen_calls) == 2
        assert h.read_lines("todo_prompt.md") == ["P1"], "真正的 `end` 那一列要被消耗"
        assert h.read_lines("todo_character1.md") == ["a", "b", "c", "d"]
        assert any(kw.get("stopped_by_end") for kw in h.events_of("todo_done"))


def test_a_file_lock_on_the_final_rename_counts_as_one_failed_download(tmp_path, monkeypatch):
    """`.part` 搬不進最終檔名（重試用完仍是 PermissionError）只該算這一張下載失敗。

    修正前 `replace_retry` 的例外直接穿出 generate_loop，一張圖的檔案鎖就讓整批收工。
    """
    prog_file = tmp_path / "webrunner_progress.json"
    out_dir = tmp_path / "output" / "Amiya"
    monkeypatch.setattr(rp, "PROGRESS_FILE", prog_file)
    monkeypatch.setattr(ws, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(ws, "WEBRUNNER_PAUSE_FILE", tmp_path / "webrunner.pause")
    monkeypatch.setattr(ws, "emit_event", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "snap", lambda *_a, **_k: None)
    monkeypatch.setattr(ws, "check_dom_request", lambda _p: None)
    monkeypatch.setattr(ws, "check_single_image_request", lambda _p: False)
    monkeypatch.setattr(ws, "get_main_image_src", lambda _p: None)
    monkeypatch.setattr(ws.time, "sleep", lambda _s: None)

    srcs = iter(["blob:a", "blob:b", "blob:c"])
    monkeypatch.setattr(ws, "generate_one_image", lambda *_a, **_k: next(srcs))

    def _dl(_port, src, save_path: Path, **_k):
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_bytes(rp.PNG_SIGNATURE + src.encode() + rp.PNG_END)
        return True

    real_replace = ws.replace_retry
    calls = {"n": 0}

    def _locked_once(source, target):
        calls["n"] += 1
        if calls["n"] == 2:
            raise PermissionError(13, "locked by another process")
        real_replace(source, target)

    monkeypatch.setattr(ws, "download_image_with_retry", _dl)
    monkeypatch.setattr(ws, "replace_retry", _locked_once)
    rp.write_progress("P1", "Amiya", "", "", "Amiya", 3)

    cfg = {
        "images_per_character": 3,
        "inter_image_delay_sec": (0.0, 0.0),
        "generate_max_retries": 1,
        "generate_retry_delay_sec": (0.0, 0.0),
        "download_max_retries": 1,
        "consecutive_fail_abort": 3,
    }
    saved = ws.generate_loop(FakeBrowserPort(), "Amiya", cfg, 0.0, out_dir=out_dir)
    assert saved == 2
    assert len(list(out_dir.glob("*.png"))) == 2
    assert list(out_dir.glob("*.part")) == [], "搬不進去的 .part 要被丟掉"
    assert rp.read_progress()["saved"] == 2


def test_a_commit_that_pops_nothing_does_not_shift_later_checkpoints():
    """完成一列、但佇列在產圖途中被改得一列都沒 pop 時，後面那些列的檢查點不可以往前挪。

    修正前 `_commit_pop` 無條件呼叫 `after_pop(skip)`，第 2 列的檢查點被改成第 1 列。
    """
    with _RunBatchHarness() as h:
        h.patch("PROJECT_ROOT", h.dir)
        real = (["P1", "P2", "P3"], ["a", "b", "c"], [], [])
        # 產圖途中第 1 列（P2 / b）被換掉：這一列對不上，什麼都不會 pop。
        h.write_queue("todo_prompt.md", ["P1", "X2", "P3"])
        h.write_queue("todo_character1.md", ["a", "y", "c"])
        for position, (prompt, char1) in enumerate(zip(real[0], real[1])):
            rp.write_progress(prompt, char1, "", "", char1, 10,
                              generation=ws.GENERATION_IDENTITY, position=position)
        decision = qc.decide(*real, *real, False, False, False, False, 1, 1)
        assert decision.batch == ("P2", "b", "", "")

        ws._commit_pop(real, decision, 1)

        assert h.read_lines("todo_prompt.md") == ["P1", "X2", "P3"]
        assert h.read_lines("todo_character1.md") == ["a", "y", "c"]
        records = rp.checkpoints()
        assert sorted(records) == [0, 2], records
        assert records[2]["prompt"] == "P3"


def test_a_rejected_png_payload_says_why(tmp_path, capsys):
    """下載內容不是完整 PNG 時要印一行理由（開頭／結尾位元組與長度），不再安靜回 False。"""
    import base64

    class _Port:
        TRANSPORT_ERRORS = (OSError,)

        def __init__(self, payload):
            self.payload = payload

        def execute_async_script(self, *_a):
            return "data:image/png;base64," + base64.b64encode(self.payload).decode()

    target = tmp_path / "x.png"
    assert ws.download_image(_Port(b"<html>nope</html>"), "blob:x", target) is False
    first = capsys.readouterr().out
    assert "no PNG signature" in first and "17 bytes" in first, first

    truncated = rp.PNG_SIGNATURE + b"partial"
    assert ws.download_image(_Port(truncated), "blob:y", target) is False
    second = capsys.readouterr().out
    assert "IEND" in second and f"{len(truncated)} bytes" in second, second
    assert not target.exists()


def test_an_unreadable_request_file_is_not_served_as_a_bad_request(tmp_path, monkeypatch):
    """請求檔存在但讀不到（被握著、正在被換掉）時不可以發 ok=false、也不可以回 True。

    回 True 會讓單圖伺服器立刻重 poll；`raw` 是 None 所以檔案不會被刪——鎖住的檔案
    就變成沒有睡眠的空轉，每圈一則失敗事件。這裡用一個目錄冒充請求檔：`exists()`
    為真、`read_bytes()` 丟 OSError。
    """
    req = tmp_path / "single_image_request.json"
    req.mkdir()
    monkeypatch.setattr(ws, "SINGLE_IMAGE_REQUEST_FILE", req)
    served = []
    monkeypatch.setattr(ws, "serve_single_image_request",
                        lambda port, r, in_band=True: served.append(r))

    assert ws.check_single_image_request(FakeBrowserPort(), in_band=False) is False
    assert served == []
    assert req.exists()
