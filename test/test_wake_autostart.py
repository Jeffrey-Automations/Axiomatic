"""`wake_autostart.py`：直接叫醒工作排程器裡的監督者。

這支腳本存在的理由是 2026-09-22 那一次：bot 是直接啟動的、沒有監督者，擁有者下了
`/sys restart`，bot 就只是關掉了，當下只能手動去工作排程器把 `\\Axiomatic\\Bot`
叫起來。所以要守的是三件事：已經在跑的不要再叫（不多開）、沒註冊或被拒絕要講清楚
（不假裝成功）、預設**排程器裡有的全部**叫醒，`--bot-only`／`--batch-only` 只叫一邊。

bot 的工作是一個平台一筆，而它們共用同一個腳本檔名，所以「它在跑嗎」要連平台一起
問——不然其中一個平台的那一支會替別的平台回答「在跑」，而那個平台就永遠叫不醒。

測試不碰真的工作排程器，也不看真的行程表：排程器呼叫、啟動器探測、睡眠與時鐘
全部是注入的替身。選擇檔的路徑由 `conftest._SIDE_EFFECT_LOGS` 導到暫存目錄。

`--profile` 的語意：只管這次叫醒起來的行程，`active_profile` 是持久的預設值，這支
腳本不改它。
"""
from __future__ import annotations

import subprocess
import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import install_autostart as ia  # noqa: E402
import wake_autostart as wa  # noqa: E402
from axiomatic import _supervisor as sup  # noqa: E402  與 wake_autostart 同一個模組物件

# 合成的工作名：這幾支不碰真的排程器，所以名字只要形狀對就好。
BOT_TASK = ia.bot_task("discord")[0]
BOT_SCRIPT = "start_discord_bot.py"
BATCH_TASK = ia.BATCH_TASK[0]
_REAL_INTERACTIVE = wa._interactive


@pytest.fixture(autouse=True)
def _no_terminal(monkeypatch):
    """預設當作沒有人在終端機前：`pytest -s` 底下 stdin 是真的主控台，不關掉的話
    每一支不帶 `--profile` 的 `main()` 都會停在版本選單等一個不會來的輸入。"""
    monkeypatch.setattr(wa, "_interactive", lambda: False)


class _Scheduler:
    """記下每一次排程器呼叫；`registered`／`accept` 決定 `/Query`／`/Run` 的回應。"""

    def __init__(self, *, registered: bool = True, accept: bool = True):
        self.calls: list[tuple[str, ...]] = []
        self.registered = registered
        self.accept = accept

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        self.calls.append(args)
        ok = self.registered if args[0] == "/Query" else self.accept
        return subprocess.CompletedProcess(
            ["schtasks", *args], 0 if ok else 1, stdout="",
            stderr="" if ok else "ERROR: access denied")

    def runs(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if call[0] == "/Run"]


class _Launchers:
    """`running(script)` 的替身：依序回傳排好的 pid 清單，用完之後一直回最後一個。"""

    def __init__(self, *answers: list[int]):
        self.answers = list(answers)
        self.asked: list[str] = []
        self.filters: list = []

    def __call__(self, script: str, *, also_contains=None) -> list[int]:
        self.asked.append(script)
        self.filters.append(also_contains)
        if len(self.answers) > 1:
            return self.answers.pop(0)
        return self.answers[0]


class _Clock:
    """假時鐘：只有 `sleep` 會讓它前進，所以等待迴圈永遠不會真的睡。"""

    def __init__(self):
        self.now = 0.0
        self.sleeps = 0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += seconds


def _wake(scheduler, launchers, clock=None, timeout=wa.APPEAR_TIMEOUT_SEC):
    clock = clock or _Clock()
    return wa.wake(BOT_TASK, run=scheduler, running=launchers,
                   sleep=clock.sleep, clock=clock.clock, timeout=timeout)


def test_a_launcher_that_is_already_running_is_left_alone(capsys):
    scheduler = _Scheduler()
    assert _wake(scheduler, _Launchers([4321])) == 0
    assert scheduler.calls == [], "已經在跑還去叫排程器，就是多開的第一步"
    assert "4321" in capsys.readouterr().out


def test_an_unregistered_task_is_reported_and_never_run(capsys):
    scheduler = _Scheduler(registered=False)
    assert _wake(scheduler, _Launchers([])) == 1
    assert scheduler.runs() == []
    assert "install_autostart.py --install" in capsys.readouterr().err


def test_a_refused_run_is_a_failure_not_a_success(capsys):
    scheduler = _Scheduler(accept=False)
    assert _wake(scheduler, _Launchers([])) == 1
    assert "access denied" in capsys.readouterr().err


def test_it_waits_until_the_launcher_shows_up(capsys):
    scheduler = _Scheduler()
    launchers = _Launchers([], [], [], [987])
    assert _wake(scheduler, launchers) == 0
    assert scheduler.runs() == [("/Run", "/TN", BOT_TASK)]
    assert set(launchers.asked) == {BOT_SCRIPT}
    assert "987" in capsys.readouterr().out


def test_waiting_in_vain_asks_the_scheduler_only_once_and_points_at_status(capsys):
    """等不到啟動器不重試：`IgnoreNew` 之下第二次 `/Run` 什麼都不會做。"""
    scheduler = _Scheduler()
    clock = _Clock()
    assert _wake(scheduler, _Launchers([]), clock=clock, timeout=3.0) == 0
    assert len(scheduler.runs()) == 1
    assert clock.sleeps == int(3.0 / wa.APPEAR_POLL_SEC), "等待有上限，也真的等到上限"
    assert "install_autostart.py --status" in capsys.readouterr().out


_REGISTERED = [ia.bot_task("discord")[0], ia.bot_task("telegram")[0],
               ia.BATCH_TASK[0]]


@pytest.mark.parametrize("argv, expected", [
    ([], _REGISTERED),
    (None, _REGISTERED),
    (["--bot-only"], _REGISTERED[:2]),
    (["--batch-only"], _REGISTERED[2:]),
])
def test_everything_registered_is_woken_unless_one_side_is_asked_for(
        monkeypatch, argv, expected):
    """預設和登入時自動啟動的那一組一樣：**排程器裡有的全部**。

    `--bot-only` 是「所有平台的那幾筆」，不是「某一個平台」——一個平台一個行程之後
    那已經不是一筆工作了。
    """
    monkeypatch.setattr(ia, "registered_tasks", lambda: list(_REGISTERED))
    woken: list[str] = []
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: ([], True))
    monkeypatch.setattr(wa, "wake", lambda name: woken.append(name) or 0)
    assert wa.main(argv) == 0
    assert woken == expected


def test_nothing_registered_is_a_failure_that_says_what_to_run(monkeypatch, capsys):
    """一筆工作都沒有時要出聲：「叫醒完成、但一支都沒叫」跟成功印起來一模一樣。"""
    monkeypatch.setattr(ia, "registered_tasks", lambda: [])
    assert wa.main([]) == 1
    assert "install_autostart.py --install" in capsys.readouterr().err


def test_one_failure_makes_the_whole_run_fail(monkeypatch):
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: ([], True))
    monkeypatch.setattr(ia, "registered_tasks", lambda: list(_REGISTERED))
    monkeypatch.setattr(
        wa, "wake", lambda name: 1 if name == ia.BATCH_TASK[0] else 0)
    assert wa.main([]) == 1


def test_the_two_only_flags_cannot_be_combined():
    with pytest.raises(SystemExit):
        wa.main(["--bot-only", "--batch-only"])


def test_it_wakes_the_very_tasks_the_installer_registers():
    """工作名稱與排程器呼叫只有一份（`install_autostart`）；抄一份就會有一天對不上。"""
    assert wa.BATCH_TASK is ia.BATCH_TASK
    assert wa._schtasks is ia._schtasks
    assert wa._wanted_task_names is ia._wanted_task_names


@pytest.mark.parametrize("task, script, platform", [
    (ia.bot_task("discord")[0], "start_discord_bot.py", "discord"),
    (ia.bot_task("telegram")[0], "start_discord_bot.py", "telegram"),
    # 平台名本身可以含 `-`：從最後一個 `-` 切會取成 `plat`／`c`，對到別的平台。
    (ia.bot_task("my-plat")[0], "start_discord_bot.py", "my-plat"),
    (ia.bot_task("a-b-c")[0], "start_discord_bot.py", "a-b-c"),
    (ia.BATCH_TASK[0], ia.BATCH_TASK[1], None),
])
def test_each_task_maps_back_to_its_script_and_platform(task, script, platform):
    """工作名 →（腳本, 平台）。平台那一半就是「它在跑嗎」問得準不準的關鍵。"""
    assert wa.task_script(task) == (script, platform)


def test_a_dashed_platform_gets_its_own_selection_file():
    assert wa.selection_target(ia.bot_task("my-plat")[0]) == ("bot", "my-plat")


@pytest.mark.parametrize("task", [
    "\\Axiomatic\\Bot", "\\Axiomatic\\Bot-", "\\Axiomatic\\BotX", "\\Other\\Bot-discord",
])
def test_an_unrecognised_task_name_is_refused_not_guessed(task):
    with pytest.raises(ValueError):
        wa.task_script(task)


def test_an_unrecognised_registered_task_is_skipped_not_fatal(monkeypatch, capsys):
    """排程器裡手動建立或舊式命名的工作不得讓整次叫醒當掉；其他工作照叫。"""
    good = ia.bot_task("discord")[0]
    monkeypatch.setattr(ia, "registered_tasks", lambda: ["\\Axiomatic\\Bot", good])
    woken = []
    monkeypatch.setattr(wa, "wake", lambda name: woken.append(name) or 0)
    assert wa.main(["--bot-only"]) == 0
    assert woken == [good]
    assert "\\Axiomatic\\Bot" in capsys.readouterr().err


def test_the_running_probe_is_asked_about_this_platform_only():
    """否則其中一個平台的監督者會替另一個平台回答「在跑」，那個平台就永遠叫不醒。"""
    launchers = _Launchers([1234])
    wa.wake(ia.bot_task("telegram")[0], run=_Scheduler(), running=launchers)
    assert launchers.filters == ["telegram"], launchers.filters
    batch = _Launchers([1234])
    wa.wake(ia.BATCH_TASK[0], run=_Scheduler(), running=batch)
    assert batch.filters == [None], batch.filters


@pytest.fixture
def profile_config(tmp_path, monkeypatch):
    monkeypatch.setattr(ia, "registered_tasks", lambda: list(_REGISTERED))
    path = tmp_path / "generation_config.json"
    data = {"active_profile": "v5", "profiles": {
        "v5": {"settings": {"steps": 23}},
        "v4_5": {"settings": {"steps": 28}, "todo": {"prompt": "other/todo.md"}},
    }}
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(wa, "GENERATION_CONFIG_FILE", path)
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: ([], True))
    return path, data


def _selection(task_name):
    """那筆工作的監督者的選擇檔內容；不在 → None。"""
    key, platform = wa.selection_target(task_name)
    path = sup.generation_selection_file(key, platform)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _no_selections():
    return all(_selection(name) is None for name in _REGISTERED)


def test_selection_files_are_redirected_out_of_the_repo():
    """下面每一支都會寫選擇檔；它們必須落在暫存目錄（`conftest._SIDE_EFFECT_LOGS`）。"""
    for name in _REGISTERED:
        key, platform = wa.selection_target(name)
        assert REPO_ROOT not in sup.generation_selection_file(key, platform).parents


@pytest.mark.parametrize("task, expected", [
    (ia.bot_task("discord")[0], ("bot", "discord")),
    (ia.bot_task("telegram")[0], ("bot", "telegram")),
    (ia.BATCH_TASK[0], ("batch", None)),
])
def test_each_task_hands_its_selection_to_its_own_supervisor(task, expected):
    """bot 的監督者一個平台一支，所以選擇也是一個平台一份；批次全機一份。"""
    assert wa.selection_target(task) == expected


def test_list_profiles_never_touches_scheduler(profile_config, monkeypatch, capsys):
    path, _data = profile_config
    original = path.read_bytes()
    monkeypatch.setattr(wa, "_schtasks", lambda *_a: pytest.fail("listing must not query scheduler"))
    monkeypatch.setattr(wa, "wake", lambda *_a: pytest.fail("listing must not wake"))
    assert wa.main(["--list-profiles"]) == 0
    assert capsys.readouterr().out.splitlines() == ["* v5（預設）", "  v4_5"]
    assert path.read_bytes() == original
    assert _no_selections()


@pytest.mark.parametrize("scope, expected", [
    ([], _REGISTERED), (["--bot-only"], _REGISTERED[:2]),
    (["--batch-only"], _REGISTERED[2:]), (["--presence-only"], [BOT_TASK]),
])
def test_profile_is_handed_to_exactly_the_woken_tasks(profile_config, monkeypatch, scope, expected):
    """`--profile` **不改** `generation_config.json`，只替這次叫醒的每一筆工作的監督者各寫
    一個選擇檔，而且在叫醒之前就寫好（監督者一起來就會去讀）。"""
    path, _data = profile_config
    original = path.read_bytes()
    scheduler = _Scheduler()
    monkeypatch.setattr(wa, "_schtasks", scheduler)
    monkeypatch.setattr(wa, "_registered_presence_only", lambda: True)
    woken = []

    def wake(name):
        selection = _selection(name)
        assert selection is not None, f"{name} 被叫醒的時候選擇檔還沒寫好"
        key, platform = wa.selection_target(name)
        assert selection["profile"] == "v4_5"
        assert selection["task"] == sup.generation_selection_tag(key, platform)
        woken.append(name)
        return 0
    monkeypatch.setattr(wa, "wake", wake)
    assert wa.main([*scope, "--profile", "v4_5"]) == 0
    assert woken == expected
    assert path.read_bytes() == original, "預設值不得被 --profile 改寫"
    for name in _REGISTERED:
        assert (_selection(name) is not None) == (name in expected), (
            f"{name}：只有這次叫醒的監督者可以拿到選擇")
    assert scheduler.calls == [("/Query", "/TN", name) for name in expected]
    assert not list(sup.BOT_GENERATION_SELECTION_FILE.parent.glob(".generation-selection-*.tmp"))


def test_the_default_profile_writes_nothing_when_idle(profile_config, monkeypatch):
    path, _data = profile_config
    original = path.read_bytes()
    sup.write_generation_selection("bot", "v4_5", platform="discord")   # 先前失敗的叫醒留下來的
    monkeypatch.setattr(wa, "wake", lambda *_a: 0)
    assert wa.main(["--profile", "v5"]) == 0
    assert path.read_bytes() == original
    assert _selection(BOT_TASK) is None, "指定的就是預設，殘留的選擇要清掉"


def test_a_wake_without_profile_clears_leftover_selections(profile_config, monkeypatch):
    """沒有指定 → 照預設。先前叫醒失敗留下、還沒過期的選擇不得冒出來。"""
    for name in _REGISTERED:
        key, platform = wa.selection_target(name)
        sup.write_generation_selection(key, "v4_5", platform=platform)
    seen = []
    monkeypatch.setattr(wa, "wake", lambda name: seen.append(_selection(name)) or 0)
    assert wa.main(["--bot-only"]) == 0
    assert seen == [None, None]
    assert _selection(BATCH_TASK) is not None, "沒有叫醒的那一支不該被動到"


def test_a_refused_wake_does_not_leave_its_selection_behind(profile_config, monkeypatch):
    monkeypatch.setattr(wa, "_schtasks", _Scheduler())
    monkeypatch.setattr(wa, "wake", lambda name: 1 if name == BATCH_TASK else 0)
    assert wa.main(["--profile", "v4_5"]) == 1
    assert _selection(BOT_TASK) is not None
    assert _selection(BATCH_TASK) is None, "排程器沒接受，留著只會讓下一次啟動撿到"


@pytest.mark.parametrize("processes", [([123], True), ([], False)])
def test_busy_or_unknown_process_state_blocks_selection(profile_config, monkeypatch, processes):
    path, _data = profile_config
    original = path.read_bytes()
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: processes)
    monkeypatch.setattr(wa, "_schtasks", lambda *_a: pytest.fail("must not query or run"))
    monkeypatch.setattr(wa, "wake", lambda *_a: pytest.fail("must not wake"))
    assert wa.main(["--profile", "v4_5"]) == 1
    assert path.read_bytes() == original
    assert _no_selections()


@pytest.mark.parametrize("name, invalid", [("absent", False), ("v4_5", True)])
def test_invalid_selection_does_not_write_or_wake(profile_config, monkeypatch, name, invalid):
    path, data = profile_config
    if invalid:
        data["profiles"]["v4_5"]["settings"]["steps"] = 0
        path.write_text(json.dumps(data), encoding="utf-8")
    original = path.read_bytes()
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: pytest.fail("must validate first"))
    monkeypatch.setattr(wa, "wake", lambda *_a: pytest.fail("must not wake"))
    assert wa.main(["--profile", name]) == 1
    assert path.read_bytes() == original
    assert _no_selections()


def test_the_selection_is_validated_even_if_the_shell_carries_another_override(
        profile_config, monkeypatch):
    """驗證的是 NAME 本身，不是呼叫端環境裡剛好帶著的另一個名字。"""
    path, data = profile_config
    data["profiles"]["v4_5"]["settings"]["steps"] = 0
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv(sup.GENERATION_PROFILE_ENV, "v5")
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: pytest.fail("must validate first"))
    monkeypatch.setattr(wa, "wake", lambda *_a: pytest.fail("must not wake"))
    assert wa.main(["--profile", "v4_5"]) == 1


class _Answers:
    """`input()` 的替身：依序回答；答完還被問就是多問了一次。"""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt=""):
        self.prompts.append(prompt)
        if not self.answers:
            pytest.fail("選單多問了一次")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _terminal(monkeypatch, *answers):
    asked = _Answers(*answers)
    monkeypatch.setattr(wa, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", asked)
    monkeypatch.setattr(wa, "_schtasks", _Scheduler())
    return asked


def _record_wakes(monkeypatch):
    seen: dict[str, object] = {}

    def wake(name):
        seen[name] = _selection(name)
        return 0
    monkeypatch.setattr(wa, "wake", wake)
    return seen


@pytest.mark.parametrize("answer", ["2", "v4_5", "２"])
def test_a_direct_run_offers_the_profiles_and_hands_the_choice_on(
        profile_config, monkeypatch, capsys, answer):
    """直接執行 `wake_autostart.py` 也要能選版本。選到的等同 `--profile`。"""
    path, _data = profile_config
    original = path.read_bytes()
    asked = _terminal(monkeypatch, answer)
    seen = _record_wakes(monkeypatch)
    assert wa.main([]) == 0
    assert len(asked.prompts) == 1
    out = capsys.readouterr().out
    assert "1) v5（預設）" in out and "2) v4_5" in out
    assert {name: sel["profile"] for name, sel in seen.items()} == {
        name: "v4_5" for name in _REGISTERED}
    assert path.read_bytes() == original, "選單和 --profile 一樣，不改預設"


def test_enter_takes_the_default_and_leaves_no_selection(profile_config, monkeypatch):
    sup.write_generation_selection("batch", "v4_5")          # 先前失敗的叫醒留下來的
    _terminal(monkeypatch, "")
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only"]) == 0
    assert seen == {BATCH_TASK: None}


def test_a_wrong_answer_is_asked_again_not_guessed(profile_config, monkeypatch):
    asked = _terminal(monkeypatch, "3", "v4", "0", "v4_5")
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--bot-only"]) == 0
    assert len(asked.prompts) == 4
    assert seen[BOT_TASK]["profile"] == "v4_5"


@pytest.mark.parametrize("abort", [EOFError(), KeyboardInterrupt()])
def test_cancelling_the_menu_wakes_nothing(profile_config, monkeypatch, abort):
    _terminal(monkeypatch, abort)
    monkeypatch.setattr(wa, "wake", lambda *_a: pytest.fail("cancelled menu must not wake"))
    assert wa.main([]) == 1
    assert _no_selections()


@pytest.mark.parametrize("processes", [([123], True), ([], False)])
def test_no_menu_while_project_processes_run(profile_config, monkeypatch, capsys, processes):
    """有行程在跑時，不可假定新叫醒的批次與既有 bot 使用同一套設定。"""
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: processes)
    _terminal(monkeypatch)                                   # 一問就 fail
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only"]) == 1
    assert not seen
    assert "不顯示版本選單" in capsys.readouterr().out


@pytest.mark.parametrize("args", [[], ["--profile", "v5"]])
def test_noninteractive_default_cannot_split_profiles(profile_config, monkeypatch, args):
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kwargs: ([123], True))
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only", *args]) == 1
    assert not seen


@pytest.mark.parametrize("argv", [["--presence-only"], ["--profile", "v4_5"], ["--list-profiles"]])
def test_no_menu_when_the_choice_is_already_made_or_moot(profile_config, monkeypatch, argv):
    _terminal(monkeypatch)                                   # 一問就 fail
    monkeypatch.setattr(wa, "_registered_presence_only", lambda: True)
    monkeypatch.setattr(wa, "wake", lambda *_a: 0)
    assert wa.main(argv) == 0


def test_no_menu_without_a_terminal(profile_config, monkeypatch):
    """排程器、bot 的主機指令、管線：沒有人會回答，停下來等就是卡死。"""
    monkeypatch.setattr("builtins.input", lambda *_a: pytest.fail("must not prompt"))
    seen = _record_wakes(monkeypatch)
    assert wa.main([]) == 0
    assert seen == {name: None for name in _REGISTERED}


def test_a_single_profile_or_unreadable_config_is_not_a_menu(profile_config, monkeypatch, capsys):
    path, data = profile_config
    _terminal(monkeypatch)                                   # 一問就 fail
    monkeypatch.setattr(wa, "wake", lambda *_a: 0)
    del data["profiles"]["v4_5"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert wa.main([]) == 0
    path.write_text("{", encoding="utf-8")
    assert wa.main([]) == 0
    assert "讀不到生成設定" in capsys.readouterr().err


class _Stream:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        if isinstance(self.tty, BaseException):
            raise self.tty
        return self.tty


@pytest.mark.parametrize("stdin, stdout, expected", [
    (_Stream(True), _Stream(True), True),
    (_Stream(True), _Stream(False), False),
    (_Stream(False), _Stream(True), False),
    (None, _Stream(True), False),
    (_Stream(ValueError("closed")), _Stream(True), False),
])
def test_only_a_real_console_counts_as_interactive(monkeypatch, stdin, stdout, expected):
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    assert _REAL_INTERACTIVE() is expected


def test_unregistered_task_writes_no_selection(profile_config, monkeypatch):
    path, _data = profile_config
    original = path.read_bytes()
    monkeypatch.setattr(wa, "_schtasks", _Scheduler(registered=False))
    monkeypatch.setattr(wa, "wake", lambda *_a: pytest.fail("must not wake"))
    assert wa.main(["--profile", "v4_5"]) == 1
    assert path.read_bytes() == original
    assert _no_selections()


def test_failed_atomic_replace_writes_nothing_and_removes_temp(profile_config, monkeypatch):
    monkeypatch.setattr(wa, "_schtasks", _Scheduler())
    monkeypatch.setattr(wa, "wake", lambda *_a: pytest.fail("must not wake"))
    real_replace = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(dst)
        # 批次那一份一直寫不進去。用目的地判斷而不是用呼叫次數：寫入會對 `PermissionError`
        # 重試幾次（`_shared_files.replace_retry`），只失敗一次的替身會被重試蓋過去。
        if dst == sup.generation_selection_file("batch"):
            raise PermissionError("denied")
        return real_replace(src, dst)
    monkeypatch.setattr(sup.os, "replace", flaky)
    assert wa.main(["--profile", "v4_5"]) == 1
    assert set(calls) == {sup.generation_selection_file(*wa.selection_target(name))
                          for name in _REGISTERED}
    assert _no_selections(), "寫到一半失敗，已經寫好的那幾支也要收回"
    assert not list(sup.BOT_GENERATION_SELECTION_FILE.parent.glob(".generation-selection-*.tmp"))


class _ProfileProcess:
    def __init__(self, pid, script, cwd):
        self.info = {"pid": pid, "name": "python.exe"}
        self.script = script
        self.directory = cwd

    def cmdline(self):
        if isinstance(self.script, Exception):
            raise self.script
        if isinstance(self.script, list):
            return self.script
        return ["python.exe", str(self.script)]

    def cwd(self):
        return str(self.directory)


def _running_bot_after_edit(tmp_path, monkeypatch, override, edited):
    """一個在跑的本專案 bot；`edited` 指出哪一份設定檔在它啟動**之後**被改寫過。

    `edited`：`None`／`"generation"`（`generation_config.json`）／`"batch"`（`batch_config.json`，
    任何一次 `/config set` 都會改寫它）。回 `(generation_config 路徑, bot 行程替身)`。
    """
    import psutil
    path = tmp_path / "generation_config.json"
    path.write_text(json.dumps({"active_profile": "v5", "profiles": {
        "v5": {"settings": {"steps": 23}}, "v4_5": {"settings": {"steps": 28}}}}),
        encoding="utf-8")
    batch = tmp_path / "batch_config.json"
    batch.write_text("{}", encoding="utf-8")
    started = path.stat().st_mtime
    os.utime(path, (started - (-10 if edited == "generation" else 10),) * 2)
    os.utime(batch, (started - (-10 if edited == "batch" else 10),) * 2)
    target = tmp_path / "discord_bot.py"
    bot = _ProfileProcess(os.getpid() + 100, target, tmp_path)
    bot.environ = lambda: {sup.GENERATION_PROFILE_ENV: override}
    bot.create_time = lambda: started
    monkeypatch.setattr(wa, "GENERATION_CONFIG_FILE", path)
    monkeypatch.setattr(wa, "_PROFILE_PROCESS_PATHS", (target,))
    monkeypatch.setattr(psutil, "process_iter", lambda **_kw: iter([bot]))
    monkeypatch.setattr(ia, "registered_tasks", lambda: list(_REGISTERED))
    return path, bot


@pytest.mark.parametrize("override, edited, allowed", [
    ("", None, True), ("v5", None, True), ("v4_5", None, False),
    # 2026-12-16：預設叫醒不看設定檔 mtime。改之前這兩格都被拒——bot 跑了一陣子、有人
    # `/config set` 過一次（或手改過 generation_config.json），預設叫醒就永遠起不來。
    ("", "generation", True), ("", "batch", True),
    ("v4_5", "generation", False),     # 明確指定了別套的照樣擋
])
def test_wake_checks_the_running_bot_before_starting_default_batch(
        tmp_path, monkeypatch, override, edited, allowed):
    _running_bot_after_edit(tmp_path, monkeypatch, override, edited)
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only"]) == (0 if allowed else 1)
    assert bool(seen) is allowed


@pytest.mark.parametrize("edited, allowed", [
    (None, True),
    ("generation", False),             # 點名要預設：行程比 profile 定義舊就證明不了它用的是哪一套
    ("batch", True),                   # 批次參數改過不代表換了 profile
])
def test_naming_the_default_profile_still_requires_a_fresh_running_process(
        tmp_path, monkeypatch, edited, allowed):
    """`--profile NAME`（NAME 就是預設）保留 `generation_config.json` 的 mtime 判準。"""
    _running_bot_after_edit(tmp_path, monkeypatch, "", edited)
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only", "--profile", "v5"]) == (0 if allowed else 1)
    assert bool(seen) is allowed


@pytest.mark.parametrize("relative", [True, False])
def test_process_scan_matches_this_checkout_only(tmp_path, monkeypatch, relative):
    import psutil
    target = tmp_path / "ours" / "discord_bot.py"
    own = _ProfileProcess(os.getpid() + 100, target.name if relative else target, target.parent)
    other = _ProfileProcess(os.getpid() + 200, tmp_path / "other" / target.name, tmp_path)
    monkeypatch.setattr(wa, "_PROFILE_PROCESS_PATHS", (target,))
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([own, other]))
    assert wa._profile_processes() == ([own.info["pid"]], True)


def test_inaccessible_python_process_makes_scan_unknown(monkeypatch):
    import psutil
    proc = _ProfileProcess(os.getpid() + 100, psutil.AccessDenied(123), Path.cwd())
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([proc]))
    assert wa._profile_processes() == ([], False)


def test_disappearing_process_does_not_block_scan(monkeypatch):
    import psutil
    proc = _ProfileProcess(os.getpid() + 100, psutil.NoSuchProcess(123), Path.cwd())
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([proc]))
    assert wa._profile_processes() == ([], True)


def test_own_interpreter_redirector_does_not_block_selection(monkeypatch):
    import psutil
    parent = _ProfileProcess(os.getppid(), Path(wa.__file__), Path.cwd())
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([parent]))
    assert wa._profile_processes() == ([], True)


def test_another_wake_process_still_blocks_selection(monkeypatch):
    import psutil
    parent = _ProfileProcess(os.getppid(), Path(wa.__file__), Path.cwd())
    other = _ProfileProcess(os.getpid() + 100, Path(wa.__file__), Path.cwd())
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([parent, other]))
    assert wa._profile_processes() == ([other.info["pid"]], True)


@pytest.mark.parametrize("module, relative", [
    ("start_discord_bot", "start_discord_bot.py"),
    ("discord_bot", "discord_bot.py"),
    ("axiomatic.discord_bot", "axiomatic/discord_bot.py"),
])
def test_module_launches_are_detected(tmp_path, monkeypatch, module, relative):
    import psutil
    target = tmp_path / relative
    proc = _ProfileProcess(os.getpid() + 100, ["python.exe", "-m", module], tmp_path)
    monkeypatch.setattr(wa, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(wa, "_PROFILE_PROCESS_PATHS", (target,))
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([proc]))
    assert wa._profile_processes() == ([proc.info["pid"]], True)


def test_formatter_module_argument_is_not_a_running_bot(monkeypatch):
    import psutil
    proc = _ProfileProcess(os.getpid() + 100,
                           ["python.exe", "-m", "black", "axiomatic/discord_bot.py"], Path.cwd())
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([proc]))
    assert wa._profile_processes() == ([], True)


def test_known_module_with_unresolved_location_is_unknown(tmp_path, monkeypatch):
    import psutil
    proc = _ProfileProcess(os.getpid() + 100, ["python.exe", "-m", "discord_bot"], tmp_path)
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([proc]))
    assert wa._profile_processes() == ([], False)


@pytest.mark.parametrize("unreadable", ["cmdline", "name"])
def test_an_unidentifiable_python_process_does_not_block_the_default_wake(
        monkeypatch, unreadable):
    """認不出是誰的 Python 行程（別的帳號、系統、提權）不讓預設叫醒失敗（2026-12-16）。

    改之前任何一支讀不到命令列的 Python 都讓掃描變成「不完整」，預設叫醒就被拒。排程工作是
    `LeastPrivilege`、與叫醒的人同一個帳號，本專案行程的命令列一定讀得到。指定別套 profile
    的嚴格掃描則照舊保守（`test_inaccessible_python_process_makes_scan_unknown`）。
    """
    import psutil
    proc = _ProfileProcess(os.getpid() + 100, psutil.AccessDenied(123), Path.cwd())
    if unreadable == "name":
        proc.info["name"] = None
    monkeypatch.setattr(psutil, "process_iter", lambda **_k: iter([proc]))
    assert wa._profile_processes(default_wake=True) == ([], True)
    assert wa._profile_processes() == ([], False), "嚴格掃描不得跟著放寬"
    monkeypatch.setattr(ia, "registered_tasks", lambda: list(_REGISTERED))
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only"]) == 0
    assert ia.BATCH_TASK[0] in seen


def test_our_own_process_with_an_unreadable_profile_still_blocks_the_default_wake(
        tmp_path, monkeypatch):
    """已經認出是本專案的行程，卻讀不到它的環境變數：判不出它用哪一套，保守地拒絕。

    這一格釘住放寬的邊界——「讀不到就略過」只適用於還沒認出身分的行程。
    """
    import psutil
    _path, bot = _running_bot_after_edit(tmp_path, monkeypatch, "", None)

    def _denied():
        raise psutil.AccessDenied(bot.info["pid"])
    bot.environ = _denied
    assert wa._profile_processes(default_wake=True) == ([], False)
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only"]) == 1
    assert not seen


# ---- 沿用紀錄：任何一次叫醒都從零開始 -------------------------------------------------

def _carryover(task_name):
    key, platform = wa.selection_target(task_name)
    path = sup.generation_carryover_file(key, platform)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _record_carryover(task_name, profile):
    key, platform = wa.selection_target(task_name)
    sup.record_generation_carryover(key, profile, platform=platform)


def test_carryover_files_are_redirected_out_of_the_repo():
    for name in _REGISTERED:
        key, platform = wa.selection_target(name)
        assert REPO_ROOT not in sup.generation_carryover_file(key, platform).parents
    assert REPO_ROOT not in sup.BOT_GENERATION_PUBLISHED_FILE.parents


def test_a_wake_without_profile_clears_the_carryover_of_what_it_wakes(profile_config,
                                                                      monkeypatch):
    """沒有指定 → 照預設：前一串監督者留下的沿用紀錄不得被新叫醒的那一份撿到。"""
    for name in _REGISTERED:
        _record_carryover(name, "v4_5")
    seen = []
    monkeypatch.setattr(wa, "wake", lambda name: seen.append(_carryover(name)) or 0)
    assert wa.main(["--bot-only"]) == 0
    assert seen == [None, None]
    assert _carryover(BATCH_TASK) is not None, "沒有叫醒的那一支不該被動到"


def test_a_wake_with_profile_replaces_the_old_carryover(profile_config, monkeypatch):
    """新的選擇由監督者讀選擇檔時重寫沿用紀錄；舊的那一份在叫醒之前就要清掉。"""
    _record_carryover(BATCH_TASK, "v5")
    monkeypatch.setattr(wa, "_schtasks", _Scheduler())
    seen = []
    monkeypatch.setattr(wa, "wake",
                        lambda name: seen.append((_carryover(name), _selection(name))) or 0)
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 0
    (carried, selected), = seen
    assert carried is None and selected["profile"] == "v4_5"


# ---- bot 在跑時只叫醒批次並指定版本 -------------------------------------------------

_BOT_PID, _BOT_STUB, _SUPERVISOR = 4100, 4099, 4098


def _published(profile="v4_5", override="v4_5", identity="ID-v4_5", pid=_BOT_PID):
    return {"pid": pid, "create_time": 1.0, "profile": profile, "identity": identity,
            "override": override, "platform": "discord", "written": 1.0}


def _running_bot(monkeypatch, *, published=None, problem="", identity="ID-v4_5",
                 pids=(_BOT_PID, _BOT_STUB, _SUPERVISOR), complete=True,
                 lineage=(_BOT_PID, _BOT_STUB, _SUPERVISOR)):
    """一個在跑的 bot：掃描看到 `pids`，發布的內容是 `published`，祖先鏈是 `lineage`。"""
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kw: (list(pids), complete))
    monkeypatch.setattr(wa, "read_bot_generation",
                        lambda: (published, problem) if published is not None
                        else (None, problem or "bot 沒有發布它的生成設定"))
    monkeypatch.setattr(wa, "_batch_identity", lambda name, _config: identity)
    monkeypatch.setattr(wa, "_bot_process_lineage", lambda pid: set(lineage))
    monkeypatch.setattr(wa, "_schtasks", _Scheduler())
    return _record_wakes(monkeypatch)


def test_batch_only_is_allowed_when_the_running_bot_uses_the_same_profile(
        profile_config, monkeypatch, capsys):
    seen = _running_bot(monkeypatch, published=_published())
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 0
    assert seen[BATCH_TASK]["profile"] == "v4_5"
    assert "也使用生成 profile v4_5" in capsys.readouterr().out


@pytest.mark.parametrize("published, identity, reason", [
    (_published(profile="v5", override="v5"), "ID-v4_5", "不是 v4_5"),
    # 預設剛好是 v4_5 時起來、沒有覆寫的 bot：它的監督者重生下一個 bot 時會跟著預設換套。
    (_published(override=None), "ID-v4_5", "不是 v4_5"),
    # 同名但內容不同（bot 起來之後設定或模型清單改過）：bot 會拒絕接管這個批次。
    (_published(), "ID-changed", "不同"),
])
def test_batch_only_is_refused_when_the_running_bot_uses_something_else(
        profile_config, monkeypatch, capsys, published, identity, reason):
    seen = _running_bot(monkeypatch, published=published, identity=identity)
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 1
    assert not seen
    assert reason in capsys.readouterr().err
    assert _selection(BATCH_TASK) is None


@pytest.mark.parametrize("problem", [
    "bot 沒有發布它的生成設定",
    "bot 發布的生成設定讀不出來（PermissionError）",
    "發布生成設定的 bot 已經不在（那個 pid 現在是別的行程）",
])
def test_batch_only_is_refused_when_the_publication_cannot_be_confirmed(
        profile_config, monkeypatch, capsys, problem):
    seen = _running_bot(monkeypatch, published=None, problem=problem)
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 1
    assert not seen
    assert problem in capsys.readouterr().err


def test_batch_only_is_refused_when_another_project_process_runs(profile_config,
                                                                 monkeypatch, capsys):
    """發布對得上，但還有一支說不清楚的本專案行程（另一個平台的 bot、一個批次）：照擋。
    另一個平台的 bot 可能用另一套，而且監督批次的那一個重啟時它可能接手。"""
    seen = _running_bot(monkeypatch, published=_published(),
                        pids=(_BOT_PID, _BOT_STUB, _SUPERVISOR, 7777))
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 1
    assert not seen
    assert "7777" in capsys.readouterr().err


def test_batch_only_is_refused_when_the_scan_is_incomplete(profile_config, monkeypatch):
    seen = _running_bot(monkeypatch, published=_published(), complete=False)
    monkeypatch.setattr(wa, "read_bot_generation",
                        lambda: pytest.fail("掃描不完整就不必看發布"))
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 1
    assert not seen


@pytest.mark.parametrize("argv", [["--profile", "v4_5"], ["--bot-only", "--profile", "v4_5"]])
def test_the_bot_is_never_excused_unless_only_the_batch_is_woken(profile_config, monkeypatch,
                                                                 argv):
    """要叫醒 bot 本身時，在跑的 bot 一律擋（會變成兩個 bot）。"""
    seen = _running_bot(monkeypatch, published=_published())
    monkeypatch.setattr(wa, "read_bot_generation", lambda: pytest.fail("不該問發布"))
    assert wa.main(argv) == 1
    assert not seen


def test_batch_only_with_a_dead_or_reused_bot_pid_is_refused_end_to_end(
        profile_config, monkeypatch, capsys):
    """不替換 `read_bot_generation`：真的發布檔，pid 指向已經結束的行程。"""
    path = sup.BOT_GENERATION_PUBLISHED_FILE
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    path.write_text(json.dumps(_published(pid=dead.pid)), encoding="utf-8")
    monkeypatch.setattr(wa, "_profile_processes", lambda **_kw: ([_BOT_PID], True))
    monkeypatch.setattr(wa, "_batch_identity", lambda name, _config: "ID-v4_5")
    monkeypatch.setattr(wa, "_schtasks", _Scheduler())
    seen = _record_wakes(monkeypatch)
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 1
    assert not seen
    # 活著、但出生時間不是發布時記下的那一個（PID 被重用）
    path.write_text(json.dumps(_published(pid=os.getpid())), encoding="utf-8")
    assert wa.main(["--batch-only", "--profile", "v4_5"]) == 1
    assert not seen
    err = capsys.readouterr().err
    assert "已經不在" in err and "別的行程" in err


def test_the_batch_identity_matches_what_the_bot_computes(profile_config):
    """叫醒端算的識別值要與 bot 啟動時算的（`GENERATION_PROFILE.identity(GENERATION_MODELS)`，
    `GENERATION_MODELS` 取自 `batch_config.json` 的 `model_candidates`）同一套算法；不同的話
    每一次都會被判成「內容不同」而拒絕。散布版不帶 `generation_config.json`，所以用暫存那份。"""
    from axiomatic._batch_config import load_batch_config
    from axiomatic._generation_config import load_generation_profile
    path, data = profile_config
    bot_side = load_generation_profile(path, profile="v4_5")
    expected = bot_side.identity(
        bot_side.resolve_models(load_batch_config()["model_candidates"]))
    assert wa._batch_identity("v4_5", data) == expected
    assert wa._batch_identity("v5", data) != expected


class _Proc:
    """`psutil.Process` 的替身：一條父子鏈。"""

    def __init__(self, pid, script, born, parent=None, name="python.exe"):
        self.pid, self.script, self.born, self._parent, self._name = (
            pid, script, born, parent, name)

    def parent(self):
        return self._parent

    def cmdline(self):
        return ["python.exe", "-u", self.script]

    def name(self):
        return self._name

    def create_time(self):
        return self.born


_PLATFORMS_PID = 4090


def _chain(monkeypatch, *, supervisor_born=10.0):
    import psutil
    service = _Proc(900, "svchost", 1.0, name="svchost.exe")
    platforms = _Proc(_PLATFORMS_PID, "C:/repo/start_platforms.py", 5.0, service)
    sup_stub = _Proc(4097, "start_discord_bot.py", supervisor_born - 0.5, platforms)
    supervisor = _Proc(_SUPERVISOR, "start_discord_bot.py", supervisor_born, sup_stub)
    stub = _Proc(_BOT_STUB, "C:/repo/axiomatic/discord_bot.py", 20.0, supervisor)
    bot = _Proc(_BOT_PID, "C:/repo/axiomatic/discord_bot.py", 20.1, stub)
    table = {proc.pid: proc for proc in (service, platforms, sup_stub, supervisor, stub, bot)}
    monkeypatch.setattr(psutil, "Process", lambda pid: table[pid])


def test_the_bot_lineage_walks_up_through_the_redirectors_to_the_platform_launcher(
        monkeypatch):
    """bot → 轉接殼 → 平台的監督者 → 轉接殼 → `start_platforms.py`，到不是本專案的行程為止。"""
    _chain(monkeypatch)
    assert wa._bot_process_lineage(_BOT_PID) == {_BOT_PID, _BOT_STUB, _SUPERVISOR, 4097,
                                                 _PLATFORMS_PID}


def test_the_bot_lineage_stops_at_a_parent_born_after_its_child(monkeypatch):
    """Windows 的 ppid 在父行程結束後不清，那個號碼可能已經是別的行程：不收。"""
    _chain(monkeypatch, supervisor_born=30.0)
    assert wa._bot_process_lineage(_BOT_PID) == {_BOT_PID, _BOT_STUB}
