"""The bot's half of age-based log pruning (`log_retention_days`).

Each launcher prunes its own log; the bot prunes, once an hour from its minute
loop, the batch-side logs nobody holds through an inherited handle, and touches
the files the batch writes only when there is no batch at all. The batch logs
exist once per machine, so only the platform process that holds batch
supervision prunes them. Five things are checked here: the throttle and "file
I/O stays off the event loop", the on/off conditions of each class of file, the
batch-supervision gate, the lock `_spawn_webrunner` shares with the prune, and
that no failure ever propagates.

Every path points at `tmp_path`; the machine-wide scans and this process's batch
state are faked, so the result does not depend on whether a batch happens to be
running on the machine that runs the tests.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import os
import threading
import time

import pytest

import discord_bot as b

_DAY = 86400.0


def _epoch_line(epoch: float, text: str) -> str:
    """A browser-driver style `[epoch]` line prefix."""
    return f"[{epoch:.3f}][INFO]: {text}"


def _write(path, lines, *, mtime):
    path.write_bytes("".join(line + "\n" for line in lines).encode("utf-8"))
    os.utime(path, (mtime, mtime))
    return path.read_bytes()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Each target gets one line nine days old and one a minute old; the scans
    always answer "complete, nothing found"."""
    now = time.time()
    paths = {name: tmp_path / name for name in (
        "webrunner.prev.log", "webrunner.log",
        "chromedriver.log", "chromedriver.prev.log")}
    original = {}
    for name, path in paths.items():
        original[name] = _write(path, [_epoch_line(now - 9 * _DAY, f"{name} old"),
                                       _epoch_line(now - 60, f"{name} new")],
                                mtime=now - 60)
    for attr, name in (("WEBRUNNER_LOG_PREV", "webrunner.prev.log"),
                       ("WEBRUNNER_LOG", "webrunner.log"),
                       ("_CHROMEDRIVER_LOG", "chromedriver.log"),
                       ("_CHROMEDRIVER_LOG_PREV", "chromedriver.prev.log")):
        monkeypatch.setattr(b, attr, paths[name])
    scans = []
    monkeypatch.setattr(b, "_find_all_webrunner_pids",
                        lambda *a, **k: scans.append("webrunner") or ([], True))
    monkeypatch.setattr(b, "find_launcher_pids",
                        lambda *a, **k: scans.append("launcher") or ([], True))
    monkeypatch.setattr(b, "_webrunner_proc", None)
    monkeypatch.setattr(b, "_LOG_PRUNE_THREAD_WAIT_SEC", 5.0)
    return {"paths": paths, "original": original, "scans": scans}


def _pruned(env, name) -> bool:
    text = env["paths"][name].read_text(encoding="utf-8")
    assert f"{name} new" in text, f"{name}: a line inside the retention was pruned"
    return f"{name} old" not in text


def _untouched(env, name) -> bool:
    return env["paths"][name].read_bytes() == env["original"][name]


_BATCH_SIDE = ("webrunner.log", "chromedriver.log", "chromedriver.prev.log")


# ---------------------------------------------------------------------------
# The target list
# ---------------------------------------------------------------------------

def test_the_targets_are_the_named_files_and_no_ndjson():
    locked, when_no_batch = b._log_age_prune_targets()
    assert locked == (b.WEBRUNNER_LOG_PREV,)
    assert set(when_no_batch) == {
        b.WEBRUNNER_LOG, b._CHROMEDRIVER_LOG, b._CHROMEDRIVER_LOG_PREV}
    every = locked + when_no_batch
    assert sorted(p.name for p in every) == sorted((
        "webrunner.prev.log", "webrunner.log",
        "chromedriver.log", "chromedriver.prev.log"))
    # `.ndjson` feeds `/gen history`, ETA calibration and the audit trail; it
    # keeps its size cap and is not pruned by age.
    assert not any(p.suffix == ".ndjson" for p in every)


def test_the_targets_follow_the_constants_at_call_time(tmp_path, monkeypatch):
    """The targets must not be frozen at import: when a test redirects a constant
    to a temp directory, the prune has to follow it there."""
    monkeypatch.setattr(b, "_CHROMEDRIVER_LOG", tmp_path / "chromedriver.log")
    assert tmp_path / "chromedriver.log" in b._log_age_prune_targets()[1]


def test_the_driver_log_constants_name_the_batch_side_files():
    import _webrunner_shared as ws
    assert b._CHROMEDRIVER_LOG.name == ws._CHROMEDRIVER_LOG.name
    assert b._CHROMEDRIVER_LOG_PREV.name == ws._CHROMEDRIVER_LOG_PREV.name


# ---------------------------------------------------------------------------
# One round (the blocking half)
# ---------------------------------------------------------------------------

def test_with_no_batch_every_target_is_pruned(env):
    dropped = b._prune_logs_by_age_blocking(7 * _DAY, no_batch_on_loop=True)
    for name in env["paths"]:
        assert _pruned(env, name), f"{name} was not pruned"
        assert dropped[name] > 0
    assert b"\x00" not in env["paths"]["chromedriver.log"].read_bytes()
    assert env["scans"] == ["webrunner", "launcher"]


def test_a_batch_seen_on_the_loop_leaves_the_batch_side_alone_and_skips_the_scan(env):
    """This process has a batch (decided on the loop from the pid file): not one
    byte of the batch side moves and the machine-wide scan is skipped too; the
    previous-run log is still pruned. `chromedriver.log` is the driver's stdout at
    that moment, and truncating it from outside leaves a run of NULs mid-file."""
    b._prune_logs_by_age_blocking(7 * _DAY, no_batch_on_loop=False)
    for name in _BATCH_SIDE:
        assert _untouched(env, name), f"{name} moved while a batch was running"
    assert _pruned(env, "webrunner.prev.log")
    assert env["scans"] == []


@pytest.mark.parametrize("case", [
    "webrunner process", "webrunner scan incomplete",
    "launcher process", "launcher scan incomplete", "own batch running",
])
def test_any_sign_of_a_batch_leaves_the_batch_side_alone(env, monkeypatch, case):
    if case == "webrunner process":
        monkeypatch.setattr(b, "_find_all_webrunner_pids",
                            lambda *a, **k: ([(4321, "x")], True))
    elif case == "webrunner scan incomplete":
        monkeypatch.setattr(b, "_find_all_webrunner_pids",
                            lambda *a, **k: ([], False))
    elif case == "launcher process":
        monkeypatch.setattr(b, "find_launcher_pids", lambda *a, **k: ([4321], True))
    elif case == "launcher scan incomplete":
        monkeypatch.setattr(b, "find_launcher_pids", lambda *a, **k: ([], False))
    else:
        class _Alive:
            pid = 4321

            @staticmethod
            def poll():
                return None
        # This process's batch came up after the check on the loop and before the
        # lock was taken.
        monkeypatch.setattr(b, "_webrunner_proc", _Alive())
    b._prune_logs_by_age_blocking(7 * _DAY, no_batch_on_loop=True)
    for name in _BATCH_SIDE:
        assert _untouched(env, name), f"{case}: {name} moved"
    assert _pruned(env, "webrunner.prev.log")


def test_a_held_lock_skips_the_locked_files(env, monkeypatch):
    """The spawn holds the lock (rotating + starting the batch): if it cannot be
    had in time, this round leaves those files alone -- no hang, no exception."""
    monkeypatch.setattr(b, "_LOG_PRUNE_THREAD_WAIT_SEC", 0.05)
    assert b._LOG_PRUNE_LOCK.acquire(timeout=1)
    try:
        b._prune_logs_by_age_blocking(7 * _DAY, no_batch_on_loop=True)
    finally:
        b._LOG_PRUNE_LOCK.release()
    assert _untouched(env, "webrunner.prev.log")
    for name in _BATCH_SIDE:
        assert _untouched(env, name)


def test_failures_never_propagate(env, monkeypatch, capsys):
    def _boom(*_a, **_k):
        raise RuntimeError("prune exploded")

    monkeypatch.setattr(b, "prune_log_by_age", _boom)
    monkeypatch.setattr(b, "_find_all_webrunner_pids", _boom)
    assert b._prune_logs_by_age_blocking(7 * _DAY, no_batch_on_loop=True) == {}
    err = capsys.readouterr().err
    assert "log age prune(webrunner.prev.log) failed" in err
    assert "batch scan failed" in err
    assert not b._LOG_PRUNE_LOCK.locked(), "the lock was not released after a failure"


# ---------------------------------------------------------------------------
# The entry point the minute loop calls: throttle, thread, setting, gate, failures
# ---------------------------------------------------------------------------

@pytest.fixture
def due(monkeypatch):
    calls = []

    def _record(retention_sec, *, no_batch_on_loop):
        calls.append({"retention": retention_sec, "no_batch": no_batch_on_loop,
                      "thread": threading.get_ident()})
        return {"x": 1}

    monkeypatch.setattr(b, "_prune_logs_by_age_blocking", _record)
    monkeypatch.setattr(b, "_log_age_prune_next_mono", 0.0)
    monkeypatch.setattr(b, "BOT_CONFIG", {**b.BOT_CONFIG, "log_retention_days": 7.0})
    monkeypatch.setattr(b, "_webrunner_alive", lambda: False)
    monkeypatch.setattr(b, "batch_supervision_claimed", lambda: True)
    return calls


def _run(coro_fn):
    async def _main():
        loop_thread = threading.get_ident()
        result = await asyncio.wait_for(coro_fn(), timeout=10)
        return loop_thread, result
    return asyncio.run(_main())


def test_the_first_tick_prunes_and_the_next_waits_an_hour(due):
    loop_thread, first = _run(b._prune_logs_by_age_if_due)
    assert first == {"x": 1} and len(due) == 1
    assert due[0]["thread"] != loop_thread, "file I/O ran on the event loop"
    assert due[0]["retention"] == 7 * _DAY and due[0]["no_batch"] is True
    _, second = _run(b._prune_logs_by_age_if_due)
    assert second is None and len(due) == 1, "pruned again a minute later"
    remaining = b._log_age_prune_next_mono - time.monotonic()
    assert b.LOG_PRUNE_INTERVAL_SEC - 60 < remaining <= b.LOG_PRUNE_INTERVAL_SEC


def test_the_setting_is_read_each_round_and_zero_turns_it_off(due, monkeypatch):
    monkeypatch.setattr(b, "BOT_CONFIG", {**b.BOT_CONFIG, "log_retention_days": 0})
    _, result = _run(b._prune_logs_by_age_if_due)
    assert result is None and due == []
    assert b._log_age_prune_next_mono > 0, (
        "the next round must be scheduled even when off, or it re-reads every minute")
    monkeypatch.setattr(b, "_log_age_prune_next_mono", 0.0)
    monkeypatch.setattr(b, "BOT_CONFIG", {**b.BOT_CONFIG, "log_retention_days": 2})
    _run(b._prune_logs_by_age_if_due)
    assert due[-1]["retention"] == 2 * _DAY


def test_a_process_without_batch_supervision_prunes_nothing(due, monkeypatch):
    """The batch logs exist once per machine. A platform process that did not get
    batch supervision is not their writer, so its prune lock covers nothing there
    -- it must leave them to the process that supervises the batch."""
    monkeypatch.setattr(b, "batch_supervision_claimed", lambda: False)
    _, result = _run(b._prune_logs_by_age_if_due)
    assert result is None and due == []
    assert b._log_age_prune_next_mono > 0


def test_a_batch_on_the_loop_is_passed_down(due, monkeypatch):
    monkeypatch.setattr(b, "_webrunner_alive", lambda: True)
    _run(b._prune_logs_by_age_if_due)
    assert due[-1]["no_batch"] is False


@pytest.mark.parametrize("where", ["liveness", "worker", "supervision"])
def test_the_entry_point_never_raises(due, monkeypatch, capsys, where):
    def _boom(*_a, **_k):
        raise RuntimeError("boom")

    target = {"liveness": "_webrunner_alive",
              "worker": "_prune_logs_by_age_blocking",
              "supervision": "batch_supervision_claimed"}[where]
    monkeypatch.setattr(b, target, _boom)
    _, result = _run(b._prune_logs_by_age_if_due)
    assert result is None
    assert "log age prune failed" in capsys.readouterr().err
    assert b._log_age_prune_next_mono > 0, (
        "no next round scheduled after a failure -- it would retry every minute")


def test_the_minute_loop_calls_the_prune():
    """The wiring itself: `_daily_health_loop` awaits it, outside the `enabled` gate."""
    tree = ast.parse(inspect.getsource(b._daily_health_loop))
    awaited = [node for node in ast.walk(tree)
               if isinstance(node, ast.Await) and isinstance(node.value, ast.Call)
               and getattr(node.value.func, "id", None) == "_prune_logs_by_age_if_due"]
    assert len(awaited) == 1
    gated = [node for node in ast.walk(tree) if isinstance(node, ast.If)
             and "enabled" in ast.unparse(node.test)]
    for gate in gated:
        assert not any(inner is awaited[0] for inner in ast.walk(gate)), (
            "the prune sits inside the health report's switch -- turning the "
            "report off would turn pruning off too")


# ---------------------------------------------------------------------------
# `_spawn_webrunner`: rotation and spawn hold the same lock; the pump gets the
# retention
# ---------------------------------------------------------------------------

@pytest.fixture
def spawn(tmp_path, monkeypatch):
    script = tmp_path / "fake_batch.py"
    script.write_text("print('x')\n", encoding="utf-8")
    for name in ("_webrunner_proc", "_webrunner_pid", "_webrunner_log_handle",
                 "_webrunner_variant"):
        monkeypatch.setattr(b, name, None)
    monkeypatch.setattr(b, "_webrunner_stop_requested", False)
    monkeypatch.setattr(b, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(b, "WEBRUNNER_LOG", tmp_path / "webrunner.log")
    monkeypatch.setattr(b, "WEBRUNNER_SCRIPT", script)
    monkeypatch.setattr(b, "_rotate_ndjson_tail", lambda path: None)
    monkeypatch.setattr(b, "_save_pid", lambda pid: None)
    monkeypatch.setattr(b, "BOT_CONFIG", {**b.BOT_CONFIG, "log_retention_days": 3})
    seen = {"rotate_locked": [], "popen_locked": [], "pump": []}
    monkeypatch.setattr(b, "_rotate_webrunner_log",
                        lambda: seen["rotate_locked"].append(b._LOG_PRUNE_LOCK.locked()))

    class _Proc:
        pid = 4321
        stdout = None

        @staticmethod
        def poll():
            return None

    def _popen(*_a, **_k):
        seen["popen_locked"].append(b._LOG_PRUNE_LOCK.locked())
        return _Proc()

    monkeypatch.setattr(b, "_job_popen", _popen)
    monkeypatch.setattr(b, "start_log_pump",
                        lambda stream, path, **kw: seen["pump"].append(kw))
    yield seen
    if b._webrunner_log_handle is not None:
        b._webrunner_log_handle.close()


def test_spawn_rotates_and_starts_the_batch_under_the_prune_lock(spawn):
    ok, _msg = b._spawn_webrunner()
    assert ok
    assert spawn["rotate_locked"] == [True] and spawn["popen_locked"] == [True]
    assert not b._LOG_PRUNE_LOCK.locked(), "the spawn did not release the lock"
    assert spawn["pump"] == [{"max_age_sec": 3 * _DAY}], (
        "the pump thread did not get the configured retention: nobody would prune "
        "webrunner.log while a bot-started batch runs")


def test_spawn_refuses_when_the_prune_holds_the_lock(spawn, monkeypatch, capsys):
    """A stuck prune blocks the spawn, and the spawn must not release a lock it
    never took."""
    monkeypatch.setattr(b, "_LOG_PRUNE_SPAWN_WAIT_SEC", 0.05)
    assert b._LOG_PRUNE_LOCK.acquire(timeout=1)
    try:
        ok, _msg = b._spawn_webrunner()
        assert not ok and not spawn["popen_locked"] and not spawn["rotate_locked"]
        assert b._LOG_PRUNE_LOCK.locked(), "the spawn released a lock someone else holds"
    finally:
        b._LOG_PRUNE_LOCK.release()
    assert "log prune lock busy" in capsys.readouterr().err


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
