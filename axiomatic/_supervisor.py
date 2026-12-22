"""Helpers shared by process supervisor entry points.

`restart_backoff` and `child_exit_is_fatal` are pure functions.
`acquire_single_instance_lock` touches the filesystem (it has to — an OS-held
lock is the only staleness-free way to answer "is another instance already
running?").

The landing of child-process output (`stream_child` / `trim_log` / `say` as a
set) lives here too: both launchers must tee the child's stdout+stderr to the
console and the log file at once, and there should be only one implementation.
Age-based log pruning (`prune_log_by_age` / `RetainedLog`) belongs to the same set.

「這一次叫醒用哪一套生成設定」的交棒（`write_generation_selection` /
`apply_generation_selection` 一組，檔案最後一節）也在這裡：`wake_autostart.py` 寫、
每一支監督者（每個平台的 bot 監督者、批次監督者）各讀自己那一份。
"""
from __future__ import annotations

import argparse
import datetime
import errno
import json
import math
import os
import re
import tempfile
from pathlib import Path
if __package__:
    from ._process_job import popen as _job_popen
else:
    from _process_job import popen as _job_popen
import subprocess  # nosec B404 — the supervisor's whole job is to spawn children
import sys
import threading
import time


def add_bot_reply_arguments(parser: argparse.ArgumentParser) -> None:
    """Per-instance reply switches, shared by the bot, its supervisor and the
    autostart installer so the three spell them the same way.

    The use case is several hosts sharing one bot account on the native
    platform: one host answers, the others start with these flags so `/chat`
    and mentions are not answered twice. They only govern the native platform's
    slash `/chat` and its mentions, so callers refuse them for any other
    platform rather than accept a switch that would silently do nothing.
    """
    parser.add_argument("--no-chat", dest="chat_enabled", action="store_false",
                        help="讓這個 bot 略過 /chat")
    parser.add_argument("--no-mention-replies", dest="mention_replies_enabled",
                        action="store_false", help="讓這個 bot 被標記時略過回覆")


def bot_reply_flags(args: argparse.Namespace) -> list[str]:
    """The argv form of the switches `add_bot_reply_arguments` parsed, for
    handing them on to a child (the supervisor passes them to every respawn,
    the installer writes them into the scheduled task)."""
    flags = []
    if not getattr(args, "chat_enabled", True):
        flags.append("--no-chat")
    if not getattr(args, "mention_replies_enabled", True):
        flags.append("--no-mention-replies")
    return flags


# The child uses this rc to say "I didn't break — **another instance is already
# running**".
#
# Why a dedicated rc is needed: the supervisor's restart loop originally had only
# two give-up conditions, and neither catches this class of failure. Backoff only
# slows retries down, and rapid-fail giveup looks at "how long it ran" — but a
# child blocked by the lock exits **cleanly** within a second every time, so
# retrying a hundred times will never succeed, and every round still prints a
# "restarting in Ns" line. So we need an rc that lets the supervisor tell
# outright that "retrying is pointless".
#
# Why 3: 0 is a normal exit, 1 is an uncaught exception and general failure, 2 is
# CPython's own command-line error (`python nonexistent_file.py`). 3 is the first
# value not already taken. **Do not change it to 1**: that would blur it with a
# real crash and the supervisor could no longer tell them apart.
RC_ALREADY_RUNNING = 3

# The child uses this rc to say "**configuration is not filled in yet**" — the
# credentials file or `bot_config.json` is missing / still the template as
# shipped. Same class as `RC_ALREADY_RUNNING`: retrying a hundred times will
# never succeed, and every round reprints the same complaint. A brand-new clone
# always takes this path on its first launch, so it must be a legible sentence
# plus a clean exit, not a traceback plus endless respawning.
#
# **This one deliberately spans two rc contracts** (the bot's and the
# webrunner's), so it takes 5, which neither side has used yet: the bot uses
# 0–3, the webrunner uses 0–4. Both sides ask the same question ("this machine
# has no usable configuration yet") and have the same answer (stop and wait for a
# human), so there is no reason to give it two different numbers.
RC_SETUP_INCOMPLETE = 5

# ---- webrunner-specific rc contract (unrelated to the bot's rc above) --------
# Both supervisors (`start_webrunner.py` and the bot's `_watch_for_fallback`) use
# the values here to decide "should we respawn", kept in one place to stop the
# two from drifting.
#
# 3 = **zero output**: this round attempted generation but saved not a single
#     image (both the full-round zero-save backstop and the mid-round give-up
#     from "consecutive failures reaching the abort threshold" return this).
#     Respawning **once** is right — what broke is this session. But several
#     rounds in a row with zero output means respawning cannot fix it; stop.
#     Note that this value being 3 like `RC_ALREADY_RUNNING` is a coincidence and
#     they do not affect each other: that one is what the bot body says to the
#     bot launcher, this one is what the webrunner says to the webrunner
#     supervisor, and the two lines never cross. **Do not** use
#     `child_exit_is_fatal` to judge the webrunner's rc.
# 4 = **blocked**: the site pops up purchase / plan information, and retrying
#     will get nowhere. Respawning even once is too much.
RC_ZERO_PROGRESS = 3
RC_GENERATION_BLOCKED = 4
RC_SERVED_ONESHOT = 6
# 7 = **the generation profile is unavailable or changed mid-run**: the child
#     refuses to keep generating under settings that no longer match what this
#     run started with. Respawning reads the same file and fails the same way, so
#     it needs a human. Upstream uses 6 for this; here 5 is `RC_SETUP_INCOMPLETE`
#     and 6 is `RC_SERVED_ONESHOT`, so it takes 7, the first value neither rc
#     contract has used.
RC_PROFILE_CHANGED = 7
# 8 = **the queue was reordered while a pair was generating, and the finished row
#     has no unique position**. When a row finishes and is about to be popped it
#     is no longer at the cursor (someone inserted rows in front of it or moved
#     it), and the current queue has **no** row or **more than one** row with the
#     same four columns. The batch refuses to guess: no pop, no pop journal (one
#     bound to queue hashes would stall every restart), a "completed but not
#     popped" marker in the progress file, then it stops for a human. The next
#     start re-matches first: a unique position → pop that row (not regenerated);
#     no match → drop the marker and run normally; still ambiguous → stop again.
#     Respawning does not fix the queue order, so it needs a human. Upstream
#     numbers this 7; here 7 is already `RC_PROFILE_CHANGED`, so it takes 8, the
#     next value neither rc contract has used.
RC_QUEUE_REORDERED = 8


def webrunner_exit_needs_human(rc: int) -> bool:
    """After the webrunner exits: True = do not respawn, just stop and wait for
    a human.

    The criterion is the same as `child_exit_is_fatal` — "does retrying have any
    chance of succeeding" — but the subject differs (webrunner child vs bot
    child), so these are deliberately two functions.
    """
    return rc in (RC_GENERATION_BLOCKED, RC_SETUP_INCOMPLETE, RC_PROFILE_CHANGED,
                  RC_QUEUE_REORDERED)


def child_exit_is_fatal(rc: int) -> bool:
    """After the child exits: True = the supervisor should not retry, just wrap
    up.

    Two cases: "another instance is already running" and "configuration is not
    filled in yet". The criterion is **whether retrying has any chance of
    succeeding**, not "how severe the error is": expired credentials or a wrong
    config value also will not succeed on retry, but their rc is indistinguishable
    from a real crash and can only be caught by rapid-fail giveup. The
    missing-file case is distinguishable, so it has its own rc.
    """
    return rc in (RC_ALREADY_RUNNING, RC_SETUP_INCOMPLETE)


def restart_backoff(
    current: float,
    *,
    minimum: float,
    maximum: float,
    healthy: bool,
) -> tuple[float, float]:
    """Return ``(wait_now, next_backoff)`` for a failed child process.

    A healthy run resets immediately. A short-lived failure waits for the
    current delay and only then increases the delay for the following retry.
    """
    if minimum <= 0 or maximum < minimum:
        raise ValueError("backoff requires 0 < minimum <= maximum")
    wait_now = minimum if healthy else min(max(current, minimum), maximum)
    next_backoff = minimum if healthy else min(wait_now * 2, maximum)
    return wait_now, next_backoff


class InstanceLock:
    """A held single-instance lock. The caller **should** keep it alive until
    the process ends.

    **This class deliberately has no `__del__`, and must not have one.** Measured
    (Windows 11 / CPython): `hasattr(InstanceLock, "__del__")` is False, and after
    dropping the last reference and calling `gc.collect()`, a second
    `acquire_single_instance_lock` still returns `None` — **the lock is still
    held**. Because the lock hangs off the open file description, nobody closes
    the fd so nobody releases the lock: when the object is collected the fd leaks,
    the lock stays held until the process ends, and mutual exclusion still holds.

    This is a deliberately chosen safe direction; **do not "finish off" the
    `__del__`**: leaking one extra fd hurts nobody (one per process, all reclaimed
    by the OS when the process ends), whereas silently releasing the lock lets a
    second instance start — two batch supervisors fighting over the same
    `.chrome_profile/`, each nuclear-sweeping the other's Chrome, while both logs
    look normal. `test_supervisor` guards this with two tests
    (`test_instance_lock_must_not_grow_a_del_method` pins the attribute,
    `test_dropping_the_reference_does_not_release_the_lock` pins the behaviour).

    This is **a different thing** from `acquire_single_instance_lock`'s "when it
    cannot decide, fall toward starting anyway"; do not conflate them: that one is
    about which way to fall **when the lock cannot be obtained** (toward allowing),
    this one is about what to do **after the lock has been obtained** when the
    reference disappears (keep holding it).

    `degraded=True` means "the locking mechanism itself is unavailable" (see the
    notes on `acquire_single_instance_lock`); in that case it is just an empty
    shell and guarantees no mutual exclusion.
    """

    __slots__ = ("_fd", "path", "degraded")

    def __init__(self, fd: int | None, path: str, degraded: bool = False):
        self._fd = fd
        self.path = path
        self.degraded = degraded

    def release(self) -> None:
        """Release the lock — **just a courtesy wrap-up**, not part of
        correctness.

        Whether the process exits normally, on an uncaught exception, or is cut
        down by `taskkill /F`, the OS closes the fd and releases the lock along
        with it, so failing to call this leaves no unbreakable stale lock behind.
        Deliberately made safe to call several times: the one in `finally` may
        have released already, and a `degraded` empty shell (`fd is None`) has no
        fd to close at all.
        """
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            os.close(fd)
        except OSError:
            pass


# The errno set for "this file is already locked by someone else". **Only these**
# mean "another instance is running"; any other errno means "the locking
# mechanism on this machine has a problem", which is an entirely different thing —
# blurring the two into one answer makes a concurrency-unrelated problem look
# exactly like "an instance is already running", and then the launcher refuses to
# start forever (see the notes on `acquire_single_instance_lock`).
#
# The two platforms give different answers, so **catch both** (measured locally,
# 2026-09-08):
#   * Windows `msvcrt.locking(fd, LK_NBLCK, 1)` gives **EACCES(13)** for an
#     already-locked region. The blocking `LK_LOCK` gives **EDEADLOCK(36)** when
#     its retries fail — we use the non-blocking version, so catching it is purely
#     insurance (if someone switches to the blocking version one day, at least it
#     will not be misread as "the lock broke").
#   * POSIX `flock(fd, LOCK_EX | LOCK_NB)` gives **EWOULDBLOCK/EAGAIN** for an
#     already-held file.
#
# `EWOULDBLOCK` on Linux is just `EAGAIN` (both 11), **but on Windows CPython it
# is not**: measured `errno.EAGAIN == 11` while `errno.EWOULDBLOCK == 10035`
# (Winsock's WSAEWOULDBLOCK). So you cannot write only one of them, nor assume
# the two are equal. `getattr` is used because these names are not guaranteed to
# exist on every platform; if one is missing, treat it as absent.
_LOCK_HELD_ERRNOS = frozenset(
    value for value in (
        getattr(errno, _name, None)
        for _name in ("EACCES", "EAGAIN", "EWOULDBLOCK", "EDEADLK", "EDEADLOCK")
    ) if value is not None
)


def acquire_single_instance_lock(path) -> InstanceLock | None:
    """Acquire an exclusive, process-lifetime lock on `path`, used to block "the
    same program being started twice". Acquired → return `InstanceLock`;
    **already held by another instance → return None**.

    **One lock file per program**: the launcher locks
    `.discord_bot_supervisor.lock`, the bot body locks `.discord_bot.lock`,
    deliberately kept separate. If they shared one file, the launcher would block
    the very bot it spawned — the one child the launcher must let through.

    An OS-level file lock is used rather than a pid file because a pid file has
    two incurable flaws: when the process is hard-killed the file lingers (every
    subsequent start refused forever), and the PID gets reclaimed and reassigned
    by the system (a lingering pid happens to match an unrelated process, again
    refusing every start forever). An OS lock releases automatically the instant
    the process disappears, even under `taskkill /F`, so there is no such thing as
    a leftover.

    **Which way to fall when it "cannot decide"**: fall toward "start anyway"
    (return a `degraded` shell), not toward "refuse to start". This is the
    opposite of CLAUDE.md's conservative direction for PID liveness probing, and
    it is deliberate — that rule guards "do not open a second Chrome stack", where
    the costs are symmetric; here the two mistakes have asymmetric costs: getting
    it wrong as "refuse" makes the bot **fail to start at all** over an unrelated
    filesystem problem with nobody noticing, while getting it wrong as "allow" at
    worst reverts to the state before this lock existed (duplicate instances).

    **Three outcomes, told apart by errno** (fixed 2026-09-08; before that there
    were only two, and any `OSError` counted as "already an instance", i.e. the
    policy above written backwards):

    | Outcome | Meaning | Return |
    |---|---|---|
    | Got the lock | Only I am running | `InstanceLock` (`degraded=False`) |
    | `_LOCK_HELD_ERRNOS` | Another instance is running | `None` |
    | Other errno / no `msvcrt`&`fcntl` / cannot open the file | **Cannot decide** | `InstanceLock(degraded=True)` |

    `degraded=True` is an honest report of "I provided no mutual-exclusion
    protection", and **the caller is responsible for saying so**: both launchers
    `say()` a line. Otherwise the allow is silent, and a silent degradation is the
    same thing as not having this lock at all.

    The child does not inherit this lock: since Python 3.4+ fds are
    non-inheritable by default (PEP 446), so the bot spawned under the launcher
    does not carry the lock away with it.
    """
    path = str(path)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as error:
        print(f"single-instance lock unavailable ({path}): {error!r}",
              file=sys.stderr)
        return InstanceLock(None, path, degraded=True)

    try:
        if os.name == "nt":
            import msvcrt
            # LK_NBLCK: non-blocking, locks 1 byte from the current position. If
            # already locked by someone else it raises OSError and does not hang.
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in _LOCK_HELD_ERRNOS:
            # Locked by another instance — this is the only path that returns None.
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        # "cannot lock" is not the same as "someone holds it". Reaching here means
        # the lock call itself broke (EBADF, EINVAL, the ENOLCK a network drive
        # that does not support file locks gives, …), i.e. **cannot decide**, so
        # fall toward "start anyway" per the policy spelled out above.
        #
        # **This line deliberately changed a safety mechanism's failure
        # direction** (2026-09-08): before the change any `OSError` returned
        # `None`, so a filesystem problem with nothing to do with concurrency got
        # reported as "another instance is already running", the launcher then
        # **refused to start forever**, and the message even pointed at an instance
        # that did not exist — nobody could trace it. After the change an unknown
        # errno lets it through, at the cost of possible duplicate instances. The
        # latter is chosen because this function's policy already says to fall
        # toward "start anyway"; this just makes the code match it. And the allow
        # is **no longer silent**: `degraded` is printed by both launchers, and the
        # errno is left on stderr too.
        print(f"single-instance lock check failed (errno={error.errno}): "
              f"{error!r}; starting anyway, but without mutual exclusion this time",
              file=sys.stderr)
        return InstanceLock(fd, path, degraded=True)
    except ImportError as error:
        # The platform has no msvcrt/fcntl (extremely rare). Fall toward "start
        # anyway" as well.
        print(f"single-instance lock unsupported: {error!r}", file=sys.stderr)
        return InstanceLock(fd, path, degraded=True)

    return InstanceLock(fd, path)


# ---- Process priority ---------------------------------------------------------
#
# Task Scheduler's default priority, 7, lowers three things at once: the CPU class
# (`BELOW_NORMAL_PRIORITY_CLASS`), the I/O priority (low) and the memory priority (2, normal
# is 5). Children inherit all three, so a bot started at logon ran its whole tree that way.
# On a saturated host a below-normal thread gets almost no time: measured side by side, an
# asyncio loop's median delay was 17 s and its worst 51 s (Normal: 0.05 / 0.65 s,
# AboveNormal: 0.009 / 0.055 s), so the platform heartbeat kept failing.
# `install_autostart.py` now registers 4; this fixes tasks that are **already registered**.
_MEMORY_PRIORITY_NORMAL = 5
_PROCESS_MEMORY_PRIORITY = 0        # PROCESS_INFORMATION_CLASS.ProcessMemoryPriority


def _raise_own_memory_priority() -> str | None:
    """本行程的記憶體優先權低於正常時拉回正常，回「2→5」；本來就正常回 None。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    for name in ("GetProcessInformation", "SetProcessInformation"):
        func = getattr(kernel32, name)
        func.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        func.restype = wintypes.BOOL
    me = kernel32.GetCurrentProcess()
    value = wintypes.ULONG(0)
    size = ctypes.sizeof(value)
    if not kernel32.GetProcessInformation(me, _PROCESS_MEMORY_PRIORITY,
                                          ctypes.byref(value), size):
        raise ctypes.WinError(ctypes.get_last_error())
    before = value.value
    if before >= _MEMORY_PRIORITY_NORMAL:
        return None
    value.value = _MEMORY_PRIORITY_NORMAL
    if not kernel32.SetProcessInformation(me, _PROCESS_MEMORY_PRIORITY,
                                          ctypes.byref(value), size):
        raise ctypes.WinError(ctypes.get_last_error())
    return f"{before}→{_MEMORY_PRIORITY_NORMAL}"


def raise_own_priority(*, above_normal: bool = False) -> list[str]:
    """把本行程的 CPU／I/O／記憶體優先權拉回正常，回傳改了哪幾項（給 log 用）。

    `above_normal=True` 是給 bot 的：它的事件迴圈用的 CPU 很少（三天約一小時），但一次
    分不到時間片就會斷線。AboveNormal **不會**傳給子行程（Windows 只繼承比 Normal 低的
    那兩級），所以後端 CLI 與批次拿到的是 Normal。**要在 spawn 任何子行程之前呼叫**。

    只升不降：使用者自己調高的不動。三項各自獨立，任何一項失敗只印一行、照樣往下跑——
    拿不到優先權不該讓監督者或 bot 起不來。非 Windows 是 no-op。
    """
    if os.name != "nt":
        return []
    changed = []

    def _cpu() -> str | None:
        ladder = (psutil.IDLE_PRIORITY_CLASS, psutil.BELOW_NORMAL_PRIORITY_CLASS,
                  psutil.NORMAL_PRIORITY_CLASS, psutil.ABOVE_NORMAL_PRIORITY_CLASS)
        target = ladder[3 if above_normal else 2]
        now = me.nice()
        if now not in ladder or ladder.index(now) >= ladder.index(target):
            return None
        me.nice(target)
        return f"{ladder.index(now)}→{ladder.index(target)}"

    def _io() -> str | None:
        now = int(me.ionice())
        if now >= int(psutil.IOPRIO_NORMAL):
            return None
        me.ionice(psutil.IOPRIO_NORMAL)
        return f"{now}→{int(psutil.IOPRIO_NORMAL)}"

    try:
        import psutil
        me = psutil.Process()
    except Exception as error:  # pylint: disable=broad-except
        print(f"priority: psutil unavailable ({error!r}); CPU and I/O left as is",
              file=sys.stderr)
        steps = (("memory", _raise_own_memory_priority),)
    else:
        steps = (("cpu", _cpu), ("io", _io), ("memory", _raise_own_memory_priority))
    for label, step in steps:
        try:
            result = step()
        except Exception as error:  # pylint: disable=broad-except
            print(f"priority: cannot raise {label} ({error!r})", file=sys.stderr)
            continue
        if result:
            changed.append(f"{label} {result}")
    return changed


def other_launcher_pids(script_name: str, *, self_pid: int | None = None,
                        procs=None, also_contains: str | None = None
                        ) -> list[int]:
    """The pids of **other** live processes running the `script_name` launcher.

    Used only as diagnostics for the "another instance is already running"
    message — **never part of a decision** (deciding is the single-instance lock's
    job), so when psutil is absent or unhappy, returning an empty list is fine and
    must not block startup.

    Lifted up from `start_discord_bot.py` on 2026-09-03 to be shared by both
    launchers. When lifted, the hardcoded `Path(__file__).name` became a
    parameter — placed here, `__file__` would resolve to `_supervisor.py` and
    never find any launcher.

    `procs` is injectable (an iterable of `(pid, name, cmdline, ppid)`), so this
    logic is testable without actually opening two launchers.

    `also_contains` additionally requires this argument to be on the command line.
    The bot's launcher is now **one process per platform** and shares one script
    filename, so matching on filename alone would let the discord one answer "yes"
    to "is the telegram one running". Passing `also_contains="telegram"` counts
    only that platform. **This is still only diagnostics**: a default platform
    started manually with `py -3 start_discord_bot.py` carries no `--platform`, so
    it is invisible here — real mutual exclusion is always the single-instance
    lock's job.
    """
    from axiomatic._process_control import (  # deferred import: avoids a startup dependency cycle
        cmdline_runs_script,
        collapse_interpreter_stub_pairs,
        looks_like_python_process,
    )

    me = os.getpid() if self_pid is None else self_pid
    raw: list[tuple[int, int, str]] = []
    if procs is None:
        try:
            import psutil  # type: ignore
        except ImportError:
            return []

        def _iter():
            # Filter first with the cheap `name`, then read `cmdline()` / `ppid()`
            # only for Python processes. On Windows psutil rebuilds the whole
            # machine's mapping table every time you fetch ppid, so writing
            # `attrs=[..., "ppid"]` is O(N²) (measured 3.7 seconds, and this is a
            # path that runs on every startup).
            for proc in psutil.process_iter(attrs=["pid", "name"]):
                try:
                    yield (proc.info.get("pid"), proc.info.get("name"),
                           proc.cmdline(), proc.ppid() or 0)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        procs = _iter()

    try:
        for pid, name, cmdline, ppid in procs:
            if not looks_like_python_process(name):
                continue
            # The condition is tightened to "the argument is this script's path":
            # substring matching would count any command line that **mentions**
            # the filename (a shell, `python -c`) as "another instance".
            try:
                hit = cmdline_runs_script(cmdline, (script_name,))
            except Exception:  # pylint: disable=broad-except
                continue
            if hit and also_contains is not None:
                # Match a whole argument verbatim, not a substring: `--platform
                # telegram` is split into two argv elements, whereas a substring
                # match would let a name like `telegram2` match by mistake.
                hit = any(str(arg) == also_contains for arg in (cmdline or ()))
            if hit:
                # **Keep** our own entry and let collapse exclude it — it needs to
                # see our own ppid to drop the "our own interpreter stub" half.
                raw.append((pid, ppid, "launcher"))
    except Exception:  # pylint: disable=broad-except
        pass
    # When the launcher runs via `.venv\Scripts\python.exe`, the scan hits two
    # entries, "stub + real" (identical cmdline, parent/child relationship). If
    # not collapsed, one existing instance gets reported as two pids and the
    # reader thinks they really opened two copies.
    return [pid for pid, _script in
            collapse_interpreter_stub_pairs(raw, exclude_pid=me)]


# ---- Landing child-process output (shared by both launchers) ----------------
#
# On 2026-08-23 this was already hit and fixed on the webrunner side: the
# launcher was `subprocess.run(cmd)`, the child inherited the console directly,
# and **once the window was closed that line was gone forever**. That fix was
# applied only to `start_webrunner.py`; `start_discord_bot.py` kept the same
# pattern untouched until 2026-08-30.
#
# The bot side is actually worse, because the whole design of Secrecy Layer 1
# rests on "send a generic message to Discord, write full detail to the log" —
# the bot even replies "please check the log". With no landed file, that sentence
# points at something that does not exist, and every `print(..., file=sys.stderr)`
# diagnostic (including background-task crashes, raw exception text, and the
# supervisor's give-up reason) lives only in some console nobody is watching.
#
# So the implementation lives here in one copy, used by both launchers. **Do
# not** write it again separately in each launcher.

_LOG_PUMP_JOIN_SEC = 5.0


def trim_log(path, *, max_bytes: int, keep_bytes: int) -> None:
    """When `path` exceeds `max_bytes`, keep only the last `keep_bytes` (cut on a
    whole-line boundary).

    Best-effort: any I/O failure just means no trim; never let the supervisor die
    over a log file. The tail is kept rather than the whole thing cleared — the
    seam that blows up is exactly "crash → respawn", and clearing it throws away
    the very thing you need to investigate.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size <= max_bytes:
        return
    try:
        try:
            from _shared_files import file_lock
        except ImportError:
            from ._shared_files import file_lock
        with file_lock(path):
            with path.open("rb") as handle:
                if os.fstat(handle.fileno()).st_size <= max_bytes:
                    return
                handle.seek(-keep_bytes, os.SEEK_END)
                handle.readline()
                tail = handle.read()
            path.write_bytes(tail)
    except OSError as error:
        print(f"trim_log({path.name}) failed: {error!r}", file=sys.stderr)


# ---- 依時間清記錄檔（`log_retention_days`）------------------------------------
# `trim_log` 只看**大小**，而且只在啟動器**啟動時**跑。啟動器一活就是幾個月，所以
# 記錄檔可以留著好幾個月前的行——大小上限從來沒碰到，也就從來沒清。
# 這一組補上「只留最近 N 天」（`bot_config.json` 的 `log_retention_days`，0＝關閉）：
# 啟動時清一次（`prune_log_by_age`），執行中由 `RetainedLog` 每小時再清一次。大小上限
# 照留，兩者互補：時間管「留多久」，大小管「一天噴太多」。
#
# **就地覆寫，不是原子寫入**，理由與 `trim_log` 完全相同：這些檔案同時被別的行程以附加
# 模式握著，`os.replace` 在 Windows 上會被拒絕，而且拒絕之後就是**永遠不再清**、完全
# 無聲。就地覆寫之後，以附加模式開檔的寫入端（本模組的 `RetainedLog`、函式庫自己的
# logger）下一筆會落在**新的**檔尾——CRT 的附加模式在每次寫入前都先移到檔尾。
# **不適用**於以繼承來的 handle 直接寫的檔（例如被當成子行程 stdout 交出去的檔）：那種
# handle 沒有附加語意，從外面截短之後它照舊寫在原本的位置，中間留下一整段 NUL。

SECONDS_PER_DAY = 86400.0
# 執行中多久清一次。清一次要讀整個檔（上限 8 MB），一小時一次幾乎沒有成本；更密只是
# 讓寫入端多等幾毫秒，更疏則「保留 7 天」實際上變成「保留 7 天又幾小時」。
LOG_PRUNE_INTERVAL_SEC = 3600.0
# 沒有年份的 `[MM-DD HH:MM:SS]` 推回來比「現在」晚這麼多以上，就當成去年的（12 月寫的
# 行在 1 月讀到）。留一天是給時鐘被往回撥的情況：剛寫的行不該被判成一年前。
_YEARLESS_FUTURE_SLACK_SEC = SECONDS_PER_DAY
# 時間戳一定在行首，只看這麼多位元組就夠，不必解整行。
_TS_PROBE_BYTES = 64
# 這幾個記錄檔裡會出現的三種行首時間戳：
#   `[06-10 14:19:03] …`          本模組 `log_write`（沒有年份）
#   `[1796827602.590][INFO]: …`   瀏覽器驅動程式（epoch 秒）
#   `2026-05-20 21:23:25,436 | …` 函式庫的 logger（含年份，本地時間）
_TS_YEARLESS = re.compile(rb"\[(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})\]")
_TS_EPOCH = re.compile(rb"\[(\d{10}(?:\.\d+)?)\]")
_TS_ISO = re.compile(rb"\[?(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")


_FLOAT_MAX = sys.float_info.max


def _is_finite_number(value) -> bool:
    """有限的 int／float，而且不是 `bool`。與 `_bot_config._is_finite_number` 同一條
    規則；這裡刻意不 import 它——本模組只靠標準函式庫，而 `_bot_config` 會把整個設定
    載入器拉進批次的 import 閉包。超大的 int 用**比較**擋，不呼叫 `float()`／
    `math.isfinite()`（那兩個對 `10**400` 會丟 `OverflowError`）。"""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return -_FLOAT_MAX <= value <= _FLOAT_MAX
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def log_retention_sec(days) -> float:
    """設定裡的保留天數 → 秒。0、負數、不是有限數字、`True`／`False` → 0.0（＝不清）。

    `bool` 要排掉：它是 `int` 的子類，`True` 會變成「保留一天」。
    """
    if not _is_finite_number(days) or days <= 0:
        return 0.0
    seconds = float(days) * SECONDS_PER_DAY
    return seconds if math.isfinite(seconds) else 0.0


def _retention_enabled(max_age_sec) -> bool:
    """保留期是不是一個能用的正數。`None`、`bool`、NaN、無限大、0、負數都是「關閉」。

    NaN 特別要擋：NaN 的切點跟什麼比都是 False，會被讀成「全部都舊」而把整個檔清空。
    """
    return _is_finite_number(max_age_sec) and max_age_sec > 0


def _local_epoch(year: int, month: int, day: int, hour: int, minute: int,
                 second: int) -> float | None:
    """本地時間的各欄 → epoch 秒；不是一個存在的時刻（2 月 30 日、閏秒）回 None。"""
    try:
        return datetime.datetime(year, month, day, hour, minute,
                                 second).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def log_line_epoch(line: bytes, *, now: float) -> float | None:
    """一行記錄**行首**的時間戳 → epoch 秒；沒有認得的時間戳回 None。

    沒有年份的 `[MM-DD HH:MM:SS]` 以 `now` 那一年推：推出來比 `now` 晚超過一天的，屬於
    前一年。所以 1 月 2 日讀到的 `[12-31 …]` 是去年的 12 月 31 日，而不是一年後。
    2 月 29 日在平年推不出來時也會落到前一年——前一年是閏年時那正是正確答案。
    **推不回超過一年前的行**：一年又兩天前的行看起來就像兩天前。檔案每小時清一次，
    實際上不會留著一年前的行，所以不值得為它把前綴改成帶年份（那要改所有讀這個檔的地方）。
    """
    head = line[:_TS_PROBE_BYTES]
    match = _TS_YEARLESS.match(head)
    if match:
        month, day, hour, minute, second = (int(g) for g in match.groups())
        year = time.localtime(now).tm_year
        stamp = _local_epoch(year, month, day, hour, minute, second)
        if stamp is None or stamp > now + _YEARLESS_FUTURE_SLACK_SEC:
            stamp = _local_epoch(year - 1, month, day, hour, minute, second)
        return stamp
    match = _TS_EPOCH.match(head)
    if match:
        return float(match.group(1))
    match = _TS_ISO.match(head)
    if match:
        return _local_epoch(*(int(g) for g in match.groups()))
    return None


def _age_cut(data: bytes, *, cutoff: float, now: float, mtime: float) -> int:
    """要從檔頭丟掉幾個位元組（一定落在整行邊界）。

    丟的是**開頭那一段**比 `cutoff` 舊的行；從第一行時間戳 ≥ `cutoff` 的行開始全部留下。
    沒有時間戳的行（traceback、續行、啟動橫幅）跟著它**前面**那一行有時間戳的走。
    檔案開頭、還沒出現任何時間戳之前的那幾行年紀不明：後面第一個時間戳是舊的，它們只會
    更舊，一起丟；後面第一個時間戳就是新的，它們可能也是新的，留下。

    整個檔一個時間戳都沒有：看修改時間，比 `cutoff` 舊就整檔清空，否則不動。
    有時間戳但全部都舊、而修改時間是新的（最後那段沒時間戳的行是最近寫的）：留下最後
    一行有時間戳的行以及它後面全部——寧可多留一段，也不刪掉剛寫的東西。
    """
    pos, size = 0, len(data)
    last_old = -1
    while pos < size:
        newline = data.find(b"\n", pos)
        end = size if newline < 0 else newline + 1
        stamp = log_line_epoch(data[pos:min(end, pos + _TS_PROBE_BYTES)],
                               now=now)
        if stamp is not None:
            if stamp >= cutoff:
                return pos if last_old >= 0 else 0
            last_old = pos
        pos = end
    if mtime >= cutoff:
        return max(last_old, 0)
    return size


def _warn_quietly(message: str) -> None:
    """往 stderr 說一聲；stderr 本身壞了也不丟例外（這可能跑在抽水執行緒上）。"""
    try:
        print(message, file=sys.stderr)
    except (OSError, ValueError):
        pass


def prune_log_by_age(path, *, max_age_sec: float,
                     now: float | None = None) -> int:
    """丟掉 `path` 開頭比 `now - max_age_sec` 舊的行，回傳丟掉的位元組數。

    判定規則見 `_age_cut`。`max_age_sec <= 0`＝功能關閉，回 0、不碰檔案；沒事可做也回
    0 而且**不寫檔**（修改時間不變）。Best-effort：檔案不存在、讀不到、寫不進去一律回 0，
    **永不 raise**——監督者不能因為記錄檔而死，而這支會在抽水執行緒上被呼叫。

    以二進位讀、切在整行的位元組邊界、只為了比對時間戳才看行首，所以檔案裡有任何怪
    位元組都不影響。**就地覆寫**（同一個 handle：讀 → 移到切點再讀一次 → 從頭寫回 →
    截短），不是 `os.replace`，理由見本節開頭。第二次讀是為了把「第一次讀之後別的行程
    附加進來的行」一起帶走；剩下的空窗只有寫回到截短之間那幾毫秒，在那一瞬間由**別的
    行程**附加的行會遺失。本行程自己的寫入由 `RetainedLog` 的鎖擋在外面。
    """
    if not _retention_enabled(max_age_sec):
        return 0
    if now is None:
        now = time.time()
    cutoff = now - max_age_sec
    try:
        try:
            from _shared_files import file_lock
        except ImportError:
            from ._shared_files import file_lock
        with file_lock(Path(path)), open(path, "r+b") as handle:
            mtime = os.fstat(handle.fileno()).st_mtime
            data = handle.read()
            cut = _age_cut(data, cutoff=cutoff, now=now, mtime=mtime)
            if cut <= 0:
                return 0
            handle.seek(cut)
            rest = handle.read()
            handle.seek(0)
            handle.write(rest)
            handle.truncate()
        return cut
    except FileNotFoundError:
        return 0
    except OSError as error:
        _warn_quietly(f"prune_log_by_age({Path(path).name}) failed: {error!r}")
        return 0


class RetainedLog:
    """啟動器的記錄檔：以附加模式寫，並且每 `interval_sec` 依時間清一次舊行。

    為什麼掛在寫入路徑上：兩支啟動器的主執行緒一輩子都停在 `proc.wait()` 裡，真正會
    持續動的只有抽水執行緒——而它每一行都經過 `log_write` → 這裡的 `write`。所以「每
    小時」是用**單調時鐘**在寫入時節流出來的，不需要另起一條執行緒。子行程整整幾小時
    一行都沒寫的話就不清，下一行寫進來時補清；那段時間本來也沒有東西在長。

    鎖：抽水執行緒與主執行緒（`say`）會同時寫，清的時候要讀 → 改寫整個檔，中間有任何
    一筆本行程的寫入都會被覆蓋掉，所以寫入與清理共用同一把鎖。

    **清理絕不讓寫入失敗**：這個物件在抽水執行緒上，而抽水執行緒只要丟出 `OSError`／
    `ValueError` 以外的東西就會整條停掉，子行程接著塞滿管線卡死（`echo_line` 那一節）。
    """

    __slots__ = ("path", "_handle", "_lock", "_max_age_sec", "_interval_sec",
                 "_clock", "_wall_clock", "_next_prune")

    def __init__(self, path, *, max_age_sec: float,
                 interval_sec: float = LOG_PRUNE_INTERVAL_SEC,
                 clock=None, wall_clock=None):
        self.path = Path(path)
        # 不能用的值在這裡就收成 0（＝關閉），`write` 裡才不會對 `None` 比大小而丟例外。
        self._max_age_sec = (max_age_sec if _retention_enabled(max_age_sec)
                             else 0.0)
        self._interval_sec = interval_sec
        # 預設在**呼叫時**解析，不寫成預設引數：預設引數在 def 當下就綁死了，測試換掉
        # `time.monotonic` 也換不到它。
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._lock = threading.Lock()
        # 開不起來就讓 OSError 往上走——呼叫端原本就有「開不起來就只印主控台」那條路。
        self._handle = self.path.open("a", encoding="utf-8", buffering=1)
        # 啟動時呼叫端已經清過一次，第一次執行中的清理排在一個間隔之後。
        self._next_prune = self._clock() + interval_sec

    @property
    def closed(self) -> bool:
        return self._handle.closed

    def write(self, text: str) -> int:
        with self._lock:
            self._maybe_prune_locked()
            return self._handle.write(text)

    def flush(self) -> None:
        with self._lock:
            self._handle.flush()

    def close(self) -> None:
        with self._lock:
            self._handle.close()

    def prune_now(self) -> int:
        """立刻清一次（不看節流），回傳丟掉的位元組數。"""
        with self._lock:
            return self._prune_locked()

    def _maybe_prune_locked(self) -> None:
        if self._max_age_sec <= 0:
            return
        try:
            due = self._clock() >= self._next_prune
        except Exception as error:  # pylint: disable=broad-except
            # 時鐘本身壞了：寧可不清，也不能讓這一行寫不進去。
            _warn_quietly(f"RetainedLog({self.path.name}) clock failed: {error!r}")
            return
        if due:
            self._prune_locked()

    def _prune_locked(self) -> int:
        try:
            self._next_prune = self._clock() + self._interval_sec
            if self._handle.closed:
                return 0
            self._handle.flush()     # 自己緩衝著的那半行先落地，才不會被切掉或錯位
            return prune_log_by_age(self.path, max_age_sec=self._max_age_sec,
                                    now=self._wall_clock())
        except Exception as error:  # pylint: disable=broad-except
            # `prune_log_by_age` 本身不丟例外；這一層兜的是它以外的意外（時鐘、
            # flush）。往上丟會讓抽水執行緒停掉，那比「這一小時沒清」糟太多。
            _warn_quietly(f"RetainedLog({self.path.name}) prune failed: {error!r}")
            return 0


def echo_line(line: str) -> None:
    """Write one line from the child back to the launcher's own console. **Under
    no circumstances may it throw an exception outward.**

    The child's output is forced to UTF-8 (see `stream_child`), but the
    **launcher**'s stdout is not necessarily a console — when redirected to a file
    it uses the system locale encoding, and hits `UnicodeEncodeError` on a
    character it cannot encode. The supervisor must not die over one log line, so
    it falls back to a replace-on-error write.

    The two `try` blocks here are **separate**, not two `except` clauses of one
    `try` (fixed 2026-09-07). Both things went wrong on their own:

    1. An exception thrown from inside an `except` block is **not** caught by
       another `except` of the same `try`. The fallback used to be a direct
       stdout write inside `except UnicodeEncodeError:` with an
       `except OSError: pass` hung below it — the latter covers the former not at
       all. Measured: the first write threw `UnicodeEncodeError`, the fallback
       threw `OSError(28)`, and that `OSError` shot straight out of this function.
    2. **Writing to a closed stream throws `ValueError`, not `OSError`.** This
       function runs on the pump thread, and `pump_stream`'s
       `except (OSError, ValueError)` wraps the whole loop — so one broken console
       equals **the entire pump stopping**, and the child then fills the pipe and
       hangs forever. Measured: 3 lines, only 1 pumped. That is worse than having
       no log at all: the supervisor is still alive, the batch is stuck, and it
       says nothing.
    3. **With no console at all, `sys.stdout` is `None`.** That is what a
       launcher started through `pythonw` (or anything that does not inherit the
       standard handles) gets, and `None.write` raises `AttributeError`, which
       neither clause above catches -- the pump thread died on its first line,
       the log held nothing but `supervisor launching:`, and the child kept
       running until its pipe filled. Measured: a status-only run started with
       `pythonw` wrote no child output to the log in 40 seconds. With no console
       the line goes to the log file only.
    """
    out = sys.stdout
    if out is None:
        return
    try:
        out.write(line)
        out.flush()
        return
    except UnicodeEncodeError:
        pass                    # fall through to the replace-on-error write
    except (OSError, ValueError, AttributeError):
        return
    # The fallback path wraps itself again. `getattr` for `encoding`: this object
    # is not one we control (it could be any redirection wrapper), and a missing
    # attribute must not let the supervisor die over one log line either.
    # `LookupError` / `UnicodeError` cover "the stream lies about its encoding".
    try:
        enc = getattr(out, "encoding", None) or "ascii"
        out.write(line.encode(enc, "replace").decode(enc, "replace"))
        out.flush()
    except (OSError, ValueError, UnicodeError, LookupError, AttributeError):
        pass


def log_write(log, line: str) -> None:
    """Write one line to the log file, prefixed with a timestamp (the console
    copy stays as-is, no prefix).

    The timestamp is for reconciliation after the fact — `events.ndjson`'s `ts`
    must line up with the lines here.
    """
    if log is None:
        return
    try:
        log.write(f"[{time.strftime('%m-%d %H:%M:%S')}] {line}")
    except (OSError, ValueError):
        pass


def say(log, message: str, *, err: bool = False) -> None:
    """The supervisor's own messages: one copy to the console, one to the log
    file.

    Give-up reasons, rcs, and backoff seconds are exactly what after-the-fact
    diagnosis needs to see, and printing only to the console keeps nothing.
    """
    print(message, file=sys.stderr if err else sys.stdout)
    log_write(log, message.strip() + "\n")


def pump_stream(stream, log) -> None:
    """Send the child's output line by line to the console + log file, until EOF.

    **This pump loop runs on its own thread and must never stop**: as soon as
    `stdout=PIPE` is given but nobody reads, once the OS pipe buffer (about 64 KB
    on Windows) fills, the child's next print hangs forever — worse than having no
    log at all. The point of a separate thread is to keep pumping even the wrap-up
    output after Ctrl+C, so that waiting for the child to finish does not instead
    wedge it. Never raises.
    """
    if stream is None:
        return
    try:
        for line in stream:
            echo_line(line)
            log_write(log, line)
    except (OSError, ValueError):
        pass


def reap_child(proc, log, *, grace_sec: float, kill_sec: float) -> int:
    """Reap the child cleanly after Ctrl+C: first wait for it to finish on its
    own, terminate on timeout, then kill on a further timeout.

    Why you cannot just re-raise KeyboardInterrupt and walk away: that would leave
    an orphan child (and, on the webrunner side, a whole Chrome tree).
    `subprocess.run` on KeyboardInterrupt does `process.kill()`, which on Windows
    is TerminateProcess, so the child's `finally` does not run at all. Here it is
    courtesy first, force after.
    """
    try:
        return proc.wait(timeout=grace_sec)
    except subprocess.TimeoutExpired:
        say(log, "supervisor: child did not exit in time; terminating", err=True)
        proc.terminate()
    try:
        return proc.wait(timeout=kill_sec)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.wait()


def stream_child(cmd: list[str], log, *, cwd: str, on_spawn=None,
                 extra_env: dict[str, str] | None = None,
                 pump_name: str = "log-pump",
                 grace_sec: float = 30.0, kill_sec: float = 10.0) -> int:
    """跑一次子行程，把它的 stdout＋stderr 同時寫到主控台與記錄檔，回 rc。

    子行程強制 `PYTHONIOENCODING=utf-8`：管線不是主控台，CPython 會退回系統地區
    編碼（本機是 cp950），中文輸出就可能讓**子行程**自己炸掉。解碼端一併用
    `errors="replace"`，任何怪位元組都不會中斷監督。呼叫端給的 `-u` 也還是要留，
    否則子行程的輸出會在它自己的緩衝區裡積著、記錄檔變成一陣一陣的。

    **「強制」＝覆寫，不是 `setdefault`**（2026-09-12 修）。這一行原本是
    `env.setdefault(...)`，而上面這段說明從第一天就寫著「強制」——兩者差在呼叫端
    環境**已經帶著一個值**的時候誰贏。選覆寫的理由是下面 `Popen` 的解碼端是
    **寫死的** `encoding="utf-8"`：兩端只要不一致就是安靜的資料損壞，
    `errors="replace"` 保證不會有例外，於是 rc 正常、沒有紅字，只有記錄檔裡的繁中
    進度行、resume 不符的原因、放棄理由整段變成 U+FFFD。而啟動器最常見的起法
    （桌面捷徑、開機自動啟動、排程工作、別人的殼）正是「環境裡有一個我們沒設過的
    值」。本專案其餘 16 個交代子行程編碼的地方全部是覆寫
    （`{**os.environ, "PYTHONIOENCODING": "utf-8"}`），這裡曾是唯一的例外，方向還
    剛好是安靜壞掉的那一邊。

    也刻意**不**走「只有不是 UTF-8 變體才覆寫」的中間路線（放行
    `utf-8:surrogateescape` 之類）：那要多一段 codec 正規化（而 `codecs.lookup`
    自己會丟 `LookupError`），換來的只是保留呼叫端的錯誤處理器——那個處理器對我們
    這一端毫無作用，因為我們本來就 `errors="replace"`。監督者的記錄檔長什麼樣，
    不該取決於誰、從哪個殼把它點起來。

    行為測試兩半都有（`test_supervisor.py`）：環境裡沒有那個變數
    （`test_the_child_gets_utf8_io_encoding`），以及環境裡帶著一個錯的值
    （`test_a_wrong_pythonioencoding_in_the_parent_is_overridden`）。**只有後者
    分得出覆寫與 `setdefault`。** 這一站 `test_text_encoding` 的靜態掃描結構上
    看不到——`cmd` 是呼叫端給的變數，掃描器認不出這是 Python 子行程——所以這兩支
    具名測試就是它的全部覆蓋。
    """
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    env["PYTHONIOENCODING"] = "utf-8"
    spawn = _job_popen if any(str(part).endswith("webrunner_je_only.py") for part in cmd) else subprocess.Popen
    job_options = {"guarded": True} if spawn is _job_popen else {}
    proc = spawn(  # nosec B603 — cmd 由呼叫端組出來，不經 shell
        cmd, **job_options,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    try:
        if on_spawn is not None:
            on_spawn(proc)
        pump = threading.Thread(target=pump_stream, args=(proc.stdout, log),
                                name=pump_name, daemon=True)
        pump.start()
    except Exception:  # pylint: disable=broad-except
        # 子行程**已經起來了**，所以這條路不能只是往上拋（2026-09-07 修）。
        # `on_spawn` 會做真的 I/O——`start_webrunner._on_spawn` 寫 `webrunner.pid`
        # ——磁碟滿了或權限不對就丟 OSError。拋掉的話會留下一個 stdout 是 PIPE、
        # 沒有人抽、也沒有人 wait 的孤兒：它下一次 print 就卡死在滿掉的管線裡，
        # 而它手上握著整棵 Chrome。監督者自己死掉、批次還在那裡卡著不動，正是
        # 最難查的那種收場。先收屍再把例外往上送。
        #
        # `grace_sec=0`：這裡的子行程**沒有**收到 Ctrl+C，沒有理由自己收工，等
        # 寬限期只是白等——直接 terminate，剩下的 Chrome 由 webrunner 下次啟動
        # 的 `_kill_orphan_chrome()` 掃掉。
        #
        # **不要**把這兩個 handler 改成 `except BaseException`：專案規則禁止
        # （`test_exception_handlers.test_nothing_swallows_cancellation`，理由是
        # 那會連 `CancelledError`／`KeyboardInterrupt` 一起吞掉），而這裡也不需要
        # ——真正會留下孤兒的是 `on_spawn` 丟 `OSError`（pid 檔寫不進去），那是
        # `Exception`。Ctrl+C 落在這個微小視窗裡的情況本來就由**主控台群組**兜著：
        # 子行程跟啟動器在同一個群組，同一個 Ctrl+C 它自己也收到了。
        try:
            say(log, "supervisor: spawn hook failed; terminating the child "
                     "that was already started", err=True)
            reap_child(proc, log, grace_sec=0, kill_sec=kill_sec)
        except Exception:  # pylint: disable=broad-except  # nosec B110
            pass               # 收屍失敗也不能蓋掉原本那個例外
        raise
    try:
        return proc.wait()
    except KeyboardInterrupt:
        # 同一個主控台群組，子行程也收到了 Ctrl+C。抽水執行緒還活著，所以它在
        # 收尾時大量輸出也不會把自己卡在滿掉的管線裡。
        reap_child(proc, log, grace_sec=grace_sec, kill_sec=kill_sec)
        raise
    finally:
        pump.join(timeout=_LOG_PUMP_JOIN_SEC)
        # 抽水還卡在 read 就**不要**關（2026-09-07 加的條件）。實測：
        # `BufferedReader.close()` 不會丟例外，也不會把串流從抽水手上抽走——它去
        # 搶同一把鎖，於是**一路擋到那次 read 回來為止**（量到 19.05 秒，正好是
        # 子行程還活著的時間）。
        #
        # 正常路徑走不到：`proc.wait()` 回來＝子行程已死＝管線 EOF＝抽水立刻結束。
        # 走得到的是「收屍失敗、子行程還活著」那條（`reap_child` 裡的
        # `terminate()`／`kill()` 自己丟例外）——那時候這一行會把監督者**永久**卡在
        # 收工的最後一步，而它手上還握著單一實例鎖，於是誰也重啟不了，畫面上什麼
        # 都沒有。抽水是 daemon 執行緒，行程結束時 OS 會把 fd 收掉。
        if proc.stdout is not None and not pump.is_alive():
            try:
                proc.stdout.close()
            except OSError:
                pass


def start_log_pump(stream, path, *, max_age_sec: float = 0.0):
    """把子行程管線轉存到獨立附加 handle，避免覆寫同檔的函式庫紀錄。

    `max_age_sec` 是正數時改用 `RetainedLog` 開檔：抽水執行緒在寫入路徑上每小時依時間
    清一次舊行。清理與本執行緒自己的寫入共用 `RetainedLog` 的鎖，所以不會吃掉這一側
    正在寫的行；同一個檔還有批次行程的函式庫 logger 以附加模式在寫，那一側只剩
    `prune_log_by_age` 寫明的幾毫秒空窗。
    """
    if stream is None:
        return None

    def pump():
        log = None
        try:
            if _retention_enabled(max_age_sec):
                log = RetainedLog(path, max_age_sec=max_age_sec)
            else:
                log = open(path, "a", encoding="utf-8", buffering=1)  # pylint: disable=consider-using-with
            for line in stream:
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                log.write(line)
        except (OSError, ValueError) as error:
            print(f"log pump failed: {type(error).__name__}", file=sys.stderr)
        finally:
            if log is not None:
                try:
                    log.close()
                except (OSError, ValueError):
                    pass
            stream.close()

    thread = threading.Thread(target=pump, name="batch-log-pump", daemon=True)
    thread.start()
    return thread


def webrunner_exit_made_no_progress(rc: int) -> bool:
    """webrunner 結束後：True = 這一輪對批次佇列零推進，計入零產出放棄閘。

    兩種：`RC_ZERO_PROGRESS`（嘗試過生成、一張都沒存）與 `RC_SERVED_ONESHOT`
    （跑成了單圖伺服器，批次佇列一筆都沒碰）。兩種都**活很久**——前者要跑完
    `consecutive_fail_abort`，後者光閒置逾時就 120 秒——所以只看「活了多久」的
    rapid-fail 閘永遠不會響，要走這道慢速閘才數得到。兩支監督者都呼叫這一支，
    規則只有一份。
    """
    return rc in (RC_ZERO_PROGRESS, RC_SERVED_ONESHOT)


# ---- 這一次叫醒用哪一套生成設定 -------------------------------------------------
# `generation_config.json` 的 `active_profile` 是**持久的預設值**；`wake_autostart.py
# --profile NAME` 只讓**那一次叫醒**起來的監督者（以及它們整個生命週期裡的子孫）用 NAME。
#
# 為什麼要經過磁碟：工作排程器的 `/Run` 不轉送呼叫端的環境變數，也不能臨時加參數——
# 起來的命令列永遠是 `install_autostart.py` 註冊的那一條。所以叫醒端先寫一個一次性的
# 選擇檔，監督者啟動時讀掉、刪掉，再把 NAME 放進自己的 `os.environ`；`stream_child` 每次
# spawn 都從 `os.environ` 複製環境，所以重生的子行程、bot 自己 spawn 的批次都會繼承它。
#
# **一支監督者一個檔，不共用。** bot 的監督者是一個平台一支（`start_discord_bot.py
# --platform <名稱>`，一個平台一筆排程工作），所以 bot 那一份再按平台分開：共用一個檔
# 的話，先起來的那個平台會把選擇讀掉刪掉，其餘平台照預設起來，而 bot 與批次、平台與
# 平台之間各用一套——沒有任何錯誤訊息。幾支同時啟動時也不會搶同一個檔。
# 檔案有時效：叫醒失敗、監督者根本沒起來的話，那個選擇不能在下一次登入或開機時冒出來
# （登入觸發本身有 30 秒延遲，開機再快也超過兩分鐘的大半）。
#
# 檔案放在 repo 根目錄，**不放** `state/<平台>/`：寫它的是 `wake_autostart.py`，不是那個
# 平台的行程；而 `_platform_runtime.platform_file()` 只看平台名、不看基底路徑的目錄，
# 測試把基底常數導到暫存目錄時，那條路徑仍會指回 repo。`.gitignore` 用
# `.generation_selection_*.json` 一條蓋住每個平台的那一份。
GENERATION_PROFILE_ENV = "WEBRUNNER_GENERATION_PROFILE"   # 與 `_generation_config` 同名
PROJECT_ROOT = Path(__file__).resolve().parent.parent
BOT_GENERATION_SELECTION_FILE = PROJECT_ROOT / ".generation_selection_bot.json"
BATCH_GENERATION_SELECTION_FILE = PROJECT_ROOT / ".generation_selection_batch.json"
# 叫醒到監督者讀檔通常只要一兩秒（`wake_autostart` 等它出現的上限是 15 秒）。
GENERATION_SELECTION_TTL_SEC = 120.0
# 同一台機器、同一個時鐘，負的年齡只會來自時鐘被往回撥；容許一點點，再多就當作過期。
_GENERATION_SELECTION_SKEW_SEC = 5.0
# 平台名字的形狀，與 `_platform_runtime._VALID_NAME` 相同（`test_generation_selection`
# 釘成同一個）。**刻意不 import** `_platform_runtime`：本模組在批次的 import 閉包裡，
# 多拉一個模組進去，`_process_control.STALE_COMPONENTS` 的批次那幾列就得跟著改，而這裡
# 只需要擋掉「會變成路徑的字串」。正規化由呼叫端做（`_platform_runtime.normalise_platform`）。
_PLATFORM_NAME = re.compile(r"\A[a-z][a-z0-9_-]{0,31}\Z")


def generation_selection_tag(key: str, platform: str | None = None) -> str:
    """選擇檔裡記的「寫給誰」：`batch`，或 `bot:<平台>`。

    `key` 是 `batch`（批次監督者，全機一支）或 `bot`（bot 監督者，一個平台一支，所以一定
    要帶 `platform`）。其他組合 → `KeyError`：寫錯的鍵不該安靜地寫到一個沒有人讀的檔。"""
    if key == "batch" and platform is None:
        return "batch"
    if key == "bot" and isinstance(platform, str) and _PLATFORM_NAME.match(platform):
        return f"bot:{platform}"
    raise KeyError((key, platform))


def generation_selection_file(key: str, platform: str | None = None) -> Path:
    """`key`／`platform`（見 `generation_selection_tag`）對應的選擇檔。

    呼叫時才查模組層常數，所以測試把常數導到暫存目錄就生效；bot 那一份由基底檔名加上
    平台名推出來（`.generation_selection_bot.<平台>.json`），跟著基底走。"""
    generation_selection_tag(key, platform)
    if key == "batch":
        return BATCH_GENERATION_SELECTION_FILE
    base = BOT_GENERATION_SELECTION_FILE
    return base.with_name(f"{base.stem}.{platform}{base.suffix}")


def write_generation_selection(key: str, profile: str, *, platform: str | None = None,
                               now: float | None = None) -> Path:
    """原子寫入那支監督者的一次性選擇（同目錄暫存檔 → `os.replace`）。

    跨行程檔案（叫醒端寫、監督者讀），半寫入的檔會被讀成「格式不對」而安靜退回預設，
    所以一律原子寫入。失敗時丟 `OSError`，暫存檔一定收掉。"""
    path = generation_selection_file(key, platform)
    created = time.time() if now is None else now
    payload = json.dumps({"task": generation_selection_tag(key, platform),
                          "profile": profile, "created": created},
                         ensure_ascii=False)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                     dir=path.parent, prefix=".generation-selection-",
                                     suffix=".tmp") as handle:
        temporary = Path(handle.name)
        handle.write(payload + "\n")
    try:
        try:
            from _shared_files import replace_retry
        except ImportError:
            from ._shared_files import replace_retry
        replace_retry(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def discard_generation_selection(key: str, *, platform: str | None = None) -> bool:
    """刪掉那支監督者的選擇檔；本來就不在 → False。刪不掉 → 丟 `OSError`。

    先問存不存在再刪：不存在的時候什麼寫入都不發生（測試的 repo 寫入守門看的就是這個）。"""
    path = generation_selection_file(key, platform)
    if not path.exists():
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def take_generation_selection(key: str, *, platform: str | None = None,
                              now: float | None = None) -> tuple[str | None, str | None]:
    """讀掉並刪除那支監督者的選擇檔，回 `(profile, 記錄行)`。

    `profile` 是 None ＝ 這次用預設（`active_profile`）。只有**新鮮、格式正確、而且是寫給
    這一支**（同一個 `key`、同一個平台）的選擇才算數；其餘一律刪掉、退回預設、留一行說明。
    刪不掉的新鮮選擇照樣採用（它本來就是寫給這一次的），但記錄行會講，因為兩分鐘內再起
    一次會又讀到它。檔案不在 → `(None, None)`，什麼都不寫、什麼都不刪。
    """
    path = generation_selection_file(key, platform)
    tag = generation_selection_tag(key, platform)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError) as error:
        data = None
        problem = f"讀不出來（{type(error).__name__}）"
    else:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        problem = "格式不對"
    try:
        discard_generation_selection(key, platform=platform)
        kept = ""
    except OSError as error:
        kept = f"；選擇檔刪不掉（{type(error).__name__}），兩分鐘內再啟動還會讀到它"
    profile = data.get("profile") if isinstance(data, dict) else None
    created = data.get("created") if isinstance(data, dict) else None
    if (not isinstance(profile, str) or not profile.strip()
            or data.get("task") != tag
            or isinstance(created, bool) or not isinstance(created, (int, float))
            or not math.isfinite(created)):
        return None, (f"supervisor: 叫醒時留下的生成設定選擇{problem}，"
                      f"這次用預設生成設定{kept}。")
    age = (time.time() if now is None else now) - created
    if not -_GENERATION_SELECTION_SKEW_SEC <= age <= GENERATION_SELECTION_TTL_SEC:
        return None, (f"supervisor: 叫醒時留下的生成設定選擇（{profile.strip()}）已過期"
                      f"（{age:.0f} 秒前寫的），這次用預設生成設定{kept}。")
    return profile.strip(), (
        f"supervisor: 這次啟動使用叫醒時指定的生成設定 {profile.strip()}"
        f"（之後的重生、以及監督者本身在這次開機裡被重新啟動都沿用；下一次叫醒、"
        f"正常結束或重新開機之後回到預設）{kept}。")


def apply_generation_selection(key: str, log, *, platform: str | None = None,
                               explicit: str | None = None) -> str | None:
    """監督者啟動時呼叫**一次**（拿到單一實例鎖之後、第一次 spawn 之前）。

    有新鮮的選擇 → 放進 `os.environ[GENERATION_PROFILE_ENV]`；沒有 → 把這個變數拿掉。
    拿掉是刻意的：「沒有指定就用預設」要對**每一種**起法成立，不能取決於是誰、從哪個殼
    把監督者點起來（與 `stream_child` 覆寫 `PYTHONIOENCODING` 同一個理由）。只有這裡會
    設定它，所以之後每一次重生都拿到同一個值。回傳這次用的覆寫名稱（None ＝ 預設）。
    """
    if explicit is None:
        profile, note = take_generation_selection(key, platform=platform)
        if note is None:
            # No selection from a wake: this may be a supervisor the scheduler relaunched after
            # it crashed itself. Only a record written in this boot and logon session counts.
            profile, note = take_generation_carryover(key, platform=platform)
        elif profile is not None:
            problem = _record_carryover_or_say_why(key, platform, profile)
            if problem:
                say(log, f"supervisor: {problem}")
        else:
            # A selection file that cannot be used still means a wake newer than the
            # carryover record, so the older record no longer counts.
            note += _discard_carryover_quietly(key, platform)
    else:
        profile = explicit.strip()
        if not profile:
            raise ValueError("empty generation profile")
        discard_generation_selection(key, platform=platform)
        # A profile given on the command line (`/launcher start`, `run_batch.py`) is not the
        # scheduler's chain: it neither writes a carryover record nor reuses one. This process
        # holds the lock, so the owner of any old record is gone.
        _discard_carryover_quietly(key, platform)
        note = f"supervisor: 使用啟動參數指定的生成設定 {profile}。"
    if note:
        say(log, note)
    if profile is None:
        inherited = os.environ.pop(GENERATION_PROFILE_ENV, None)
        if inherited is not None:
            say(log, f"supervisor: 不沿用呼叫端環境裡的 {GENERATION_PROFILE_ENV}；"
                     f"這次用預設生成設定。")
    else:
        os.environ[GENERATION_PROFILE_ENV] = profile
    return profile


# ---- A supervisor restarted in the same session keeps this wake's choice ----------------
# The one-shot selection file is consumed on the first start, so a supervisor that **itself**
# crashed and was relaunched by the task scheduler's `RestartOnFailure` used to come back on the
# default. Now, the moment a supervisor adopts a selection it also writes a **carryover record**.
# The record outlives the supervisor, but it is bound to "this boot" and "this logon session":
#
# * a supervisor restarted in the same boot and the same logon session → reuses it;
# * after a reboot (different boot time / boot id) or a sign-out and sign-in (different logon
#   session id) → it does not count and is removed;
# * the supervisor exits with rc=0 (Ctrl+C, the queue ran out) → removed. The scheduler only
#   restarts on failure, so "rc=0" is exactly "will not be relaunched"; a non-zero exit (gave up,
#   stood aside) is retried by the scheduler and is still the same wake, so it is kept;
# * the bot's `/stop` and `/launcher stop` (which terminate the batch supervisor before it can
#   clean up) → the batch record is removed;
# * any `wake_autostart.py` wake (with or without `--profile`) → the records of the supervisors
#   it wakes are removed;
# * a start whose profile is given on the command line (`start_webrunner.py --profile`) → removed,
#   and none is written.
#
# Anything undecidable (the boot time or the logon session cannot be read) counts as "does not
# match": back to the default, which is the behaviour before this existed, so an old choice never
# turns up where it does not belong.
#
# One record per supervisor, exactly like the selection files: the batch has one, and the bot
# has one per platform (`.generation_carryover_bot.<platform>.json`, derived from the base name).
# They live at the repo root for the same reason as the selection files.
BOT_GENERATION_CARRYOVER_FILE = PROJECT_ROOT / ".generation_carryover_bot.json"
BATCH_GENERATION_CARRYOVER_FILE = PROJECT_ROOT / ".generation_carryover_batch.json"
# Boot-time tolerance (seconds) when only the boot time can be compared. On Windows
# `psutil.boot_time()` is "now minus uptime", which jitters by a second or two within one boot;
# two boots are at least "the 30-second logon trigger delay plus shutdown and startup" apart.
_BOOT_TIME_TOLERANCE_SEC = 10.0
# With a matching boot id (Windows `BootId`) the tolerance widens to absorb a large clock
# correction after boot: the id does not depend on the wall clock, the boot time is only a
# second check.
_BOOT_TIME_TOLERANCE_WITH_ID_SEC = 300.0


def generation_carryover_file(key: str, platform: str | None = None) -> Path:
    """The carryover record of `key` / `platform` (same keys as `generation_selection_tag`).

    The module constants are looked up at call time, so a test redirecting them takes effect."""
    generation_selection_tag(key, platform)
    if key == "batch":
        return BATCH_GENERATION_CARRYOVER_FILE
    base = BOT_GENERATION_CARRYOVER_FILE
    return base.with_name(f"{base.stem}.{platform}{base.suffix}")


def _boot_id() -> int | None:
    """The per-boot counter Windows increments (`PrefetchParameters\\BootId`); None if unreadable."""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Session Manager"
                            r"\Memory Management\PrefetchParameters") as handle:
            value, kind = winreg.QueryValueEx(handle, "BootId")
    except (ImportError, OSError):
        return None
    return value if kind == 4 and isinstance(value, int) else None    # 4 = REG_DWORD


def _boot_time() -> float | None:
    try:
        import psutil
        value = float(psutil.boot_time())
    except (ImportError, OSError, ValueError, RuntimeError):
        return None
    return value if math.isfinite(value) else None


def _logon_session_id() -> int | None:
    """The logon session this process's token belongs to (`TOKEN_STATISTICS.AuthenticationId`).

    A supervisor started by the scheduler, relaunched by `RestartOnFailure`, or started by the
    user in a normal terminal all share one value within one sign-in; signing out and back in
    gives a new one. Not Windows, or unreadable → None. Every HANDLE is declared pointer-wide
    (`CLAUDE.md`, Windows PID liveness: the default `c_int` truncates it).
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _Luid(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

        class _TokenStatistics(ctypes.Structure):
            _fields_ = [("TokenId", _Luid), ("AuthenticationId", _Luid),
                        ("ExpirationTime", ctypes.c_longlong), ("TokenType", ctypes.c_int),
                        ("ImpersonationLevel", ctypes.c_int),
                        ("DynamicCharged", wintypes.DWORD),
                        ("DynamicAvailable", wintypes.DWORD),
                        ("GroupCount", wintypes.DWORD), ("PrivilegeCount", wintypes.DWORD),
                        ("ModifiedId", _Luid)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                              ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                 ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008,   # TOKEN_QUERY
                                         ctypes.byref(token)):
            return None
        try:
            stats = _TokenStatistics()
            needed = wintypes.DWORD()
            if not advapi32.GetTokenInformation(token, 10,                       # TokenStatistics
                                                ctypes.byref(stats), ctypes.sizeof(stats),
                                                ctypes.byref(needed)):
                return None
        finally:
            kernel32.CloseHandle(token)
    except (ImportError, OSError, AttributeError, ValueError):
        return None
    luid = stats.AuthenticationId
    return (luid.HighPart << 32) | luid.LowPart


def session_marker() -> dict:
    """A fingerprint of "this boot, this logon session"; a field that cannot be read is None."""
    return {"boot_time": _boot_time(), "boot_id": _boot_id(), "logon": _logon_session_id()}


def _plain_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _same_session(recorded: dict, current: dict) -> tuple[bool, str]:
    """Is the `recorded` fingerprint the boot and logon session described by `current`?

    Anything undecidable is False: a misplaced carryover (an old choice turning up) costs more
    than falling back to the default.
    """
    now_boot = current.get("boot_time")
    then_boot = recorded.get("boot_time")
    if (not isinstance(now_boot, (int, float)) or isinstance(now_boot, bool)
            or not math.isfinite(now_boot)):
        return False, "讀不到這次的開機時間"
    if (not isinstance(then_boot, (int, float)) or isinstance(then_boot, bool)
            or not math.isfinite(then_boot)):
        return False, "紀錄沒有開機時間"
    tolerance = _BOOT_TIME_TOLERANCE_SEC
    now_id, then_id = current.get("boot_id"), recorded.get("boot_id")
    if _plain_int(now_id) and _plain_int(then_id):
        if now_id != then_id:
            return False, "是上一次開機留下的"
        tolerance = _BOOT_TIME_TOLERANCE_WITH_ID_SEC
    if abs(now_boot - then_boot) > tolerance:
        return False, "是上一次開機留下的"
    now_logon, then_logon = current.get("logon"), recorded.get("logon")
    if now_logon is None and then_logon is None:
        return True, ""                          # a platform with no logon sessions at all
    if not (_plain_int(now_logon) and _plain_int(then_logon)):
        return False, "無法確認是不是同一個登入工作階段"
    if now_logon != then_logon:
        return False, "是上一個登入工作階段留下的"
    return True, ""


def _write_json_atomically(path: Path, payload: dict) -> None:
    """Same-directory temp file → `os.replace`; raises `OSError`, never leaves the temp behind."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                     dir=path.parent, prefix=".generation-",
                                     suffix=".tmp") as handle:
        temporary = Path(handle.name)
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    try:
        try:
            from _shared_files import replace_retry
        except ImportError:
            from ._shared_files import replace_retry
        replace_retry(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def record_generation_carryover(key: str, profile: str, *, platform: str | None = None,
                                marker: dict | None = None) -> Path:
    """Write the carryover record of `key` / `platform` atomically; raises `OSError`."""
    path = generation_carryover_file(key, platform)
    payload = {"task": generation_selection_tag(key, platform), "profile": profile,
               "written": time.time(),
               **(session_marker() if marker is None else marker)}
    _write_json_atomically(path, payload)
    return path


def discard_generation_carryover(key: str, *, platform: str | None = None) -> bool:
    """Remove the carryover record; False if it was not there. Raises `OSError` if it cannot.

    Checks for existence first, so nothing is written when there is nothing to remove (the
    suite's repo-write guard watches write events)."""
    path = generation_carryover_file(key, platform)
    if not path.exists():
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def _discard_carryover_quietly(key: str, platform: str | None) -> str:
    """Remove the record; returns a clause for the log line if it could not be removed."""
    try:
        discard_generation_carryover(key, platform=platform)
    except OSError as error:
        return f"；沿用紀錄刪不掉（{type(error).__name__}）"
    return ""


def _record_carryover_or_say_why(key: str, platform: str | None, profile: str) -> str:
    """Write the record; returns a sentence if it could not be written (the start goes on, only
    a restart of the supervisor itself would then fall back to the default)."""
    try:
        record_generation_carryover(key, profile, platform=platform)
    except OSError as error:
        return (f"生成設定沿用紀錄寫不進去（{type(error).__name__}），監督者本身若在這次開機"
                f"裡被重新啟動會回到預設生成設定。")
    return ""


def take_generation_carryover(key: str, *, platform: str | None = None,
                              marker: dict | None = None) -> tuple[str | None, str | None]:
    """Read the carryover record of `key` / `platform`; returns `(profile, log line)`.

    No file → `(None, None)` and nothing happens. Same boot, same logon session, well-formed and
    addressed to this supervisor → reused (**not removed**: the next restart needs it too).
    Anything else is removed, falls back to the default and says why.
    """
    path = generation_carryover_file(key, platform)
    tag = generation_selection_tag(key, platform)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError) as error:
        return None, (f"supervisor: 生成設定沿用紀錄讀不出來（{type(error).__name__}），"
                      f"這次用預設生成設定{_discard_carryover_quietly(key, platform)}。")
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    profile = data.get("profile") if isinstance(data, dict) else None
    if (not isinstance(profile, str) or not profile.strip()
            or data.get("task") != tag):
        return None, (f"supervisor: 生成設定沿用紀錄格式不對，這次用預設生成設定"
                      f"{_discard_carryover_quietly(key, platform)}。")
    same, why = _same_session(data, session_marker() if marker is None else marker)
    if not same:
        return None, (f"supervisor: 生成設定沿用紀錄（{profile.strip()}）{why}，"
                      f"這次用預設生成設定{_discard_carryover_quietly(key, platform)}。")
    return profile.strip(), (
        f"supervisor: 沿用這次開機稍早叫醒時指定的生成設定 {profile.strip()}"
        f"（監督者本身重新啟動過；正常結束、停止或下一次叫醒會清掉）。")


def end_generation_carryover(key: str, log, *, platform: str | None = None) -> None:
    """Call when the supervisor exits with rc=0: the chain ends here and no later start may
    reuse it. Never raises."""
    try:
        removed = discard_generation_carryover(key, platform=platform)
    except OSError as error:
        say(log, f"supervisor: 生成設定沿用紀錄刪不掉（{type(error).__name__}）；"
                 f"下一次在同一個登入工作階段裡啟動仍會沿用它。", err=True)
        return
    if removed:
        say(log, "supervisor: 正常結束，清掉生成設定沿用紀錄；下一次沒有指定的啟動回到預設。")


# ---- The batch-supervising bot publishes which generation profile it runs ----------------
# `wake_autostart.py --profile NAME --batch-only` used to refuse whenever a bot was running: there
# was no way to tell which profile that bot used. Now the bot process that holds the batch
# supervision lock (`discord_bot._claim_batch_supervision`, the only process that starts, adopts
# or stops the batch) writes this file atomically at startup and withdraws it on a clean exit.
# Other platform processes stand aside from the batch and publish nothing, so there is one file,
# at the repo root, like the batch lock itself. The waker lets the wake through only when it can
# **positively confirm** the running bot is on NAME (and its loaded settings and model list are
# the ones this batch would use). A file left behind by a crash is rejected by the reader: the
# recorded pid must be alive and its creation time must equal the one recorded at publication
# (a reused PID always has a different creation time).
BOT_GENERATION_PUBLISHED_FILE = PROJECT_ROOT / ".bot_generation.json"
# The creation time recorded by the publisher and the one the reader sees are the same psutil
# value; any difference comes from float rounding and clock resolution.
_PUBLISHED_CREATE_TIME_SLACK_SEC = 1.0


def _process_create_time(pid: int) -> float | None:
    """`pid`'s creation time; gone, no psutil or access denied → None (= unknown)."""
    try:
        import psutil
    except ImportError:
        return None
    try:
        value = float(psutil.Process(pid).create_time())
    except (psutil.Error, OSError, ValueError):
        return None
    return value if math.isfinite(value) else None


def publish_bot_generation(profile: str, identity: str, *, override: str | None,
                           platform: str | None = None) -> Path:
    """Called by the batch-supervising bot at startup: atomically records its pid, creation time
    and generation profile. Raises `OSError`.

    `override` is the `GENERATION_PROFILE_ENV` the bot inherited at startup (put there by its
    supervisor and never changed afterwards) — the waker relies on it to know that the bot the
    supervisor respawns next will still be on the same profile."""
    path = BOT_GENERATION_PUBLISHED_FILE
    pid = os.getpid()
    _write_json_atomically(path, {
        "pid": pid, "create_time": _process_create_time(pid), "profile": profile,
        "identity": identity, "override": override, "platform": platform,
        "written": time.time()})
    return path


def withdraw_bot_generation() -> bool:
    """Called by the bot on a clean exit: removes the file only if this process wrote it
    (never raises). Returns whether it removed it."""
    path = BOT_GENERATION_PUBLISHED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("pid") != os.getpid():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def read_bot_generation() -> tuple[dict | None, str]:
    """Read the bot's publication; confirmed → `(data, "")`, otherwise `(None, reason)`.

    "Confirmed" means: well-formed, the recorded pid is alive and its creation time is the one
    recorded at publication. Anything undecidable (unreadable, no psutil, access denied) is None
    — the caller needs a positive confirmation.
    """
    path = BOT_GENERATION_PUBLISHED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "bot 沒有發布它的生成設定"
    except (OSError, UnicodeDecodeError) as error:
        return None, f"bot 發布的生成設定讀不出來（{type(error).__name__}）"
    except ValueError:
        return None, "bot 發布的生成設定格式不對"
    if not isinstance(data, dict):
        return None, "bot 發布的生成設定格式不對"
    pid, born = data.get("pid"), data.get("create_time")
    override = data.get("override")
    if (not _plain_int(pid) or pid <= 0
            or not isinstance(born, (int, float)) or isinstance(born, bool)
            or not math.isfinite(born)
            or not all(isinstance(data.get(field), str) and data[field].strip()
                       for field in ("profile", "identity"))
            or not (override is None or isinstance(override, str))):
        return None, "bot 發布的生成設定格式不對（或沒有記下出生時間）"
    actual = _process_create_time(pid)
    if actual is None:
        return None, "發布生成設定的 bot 已經不在，或無法確認它還在"
    if abs(actual - born) > _PUBLISHED_CREATE_TIME_SLACK_SEC:
        return None, "發布生成設定的 bot 已經不在（那個 pid 現在是別的行程）"
    return data, ""
