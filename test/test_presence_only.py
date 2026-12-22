"""只偵測狀態模式的註冊、啟動與事件邊界，不連線也不操作桌面。"""
import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "axiomatic")]

import discord_bot as b
import install_autostart as ia
import start_discord_bot as launcher
import wake_autostart as wa


@pytest.fixture
def presence_only(monkeypatch):
    monkeypatch.setattr(b, "_PRESENCE_ONLY", True)
    monkeypatch.setattr(b, "_last_mirrored_presence_key", "old")
    for name in ("_load_pid", "_load_image_msgs", "_dorossi_restore_queued_turns_once",
                 "_schedule_coro", "_build_chat_transports",
                 "_ensure_chat_transports_alive"):
        monkeypatch.setattr(b, name, Mock(side_effect=AssertionError(name)))


def test_presence_ready_initializes_mirror_without_other_startup(presence_only,
                                                               monkeypatch):
    monkeypatch.setattr(b, "TARGET_PRESENCE_USERNAME", "test")
    member = SimpleNamespace()
    mirror = AsyncMock()
    revive = Mock()
    monkeypatch.setattr(b, "client", SimpleNamespace(
        user=None, guilds=[SimpleNamespace(members=[member], name="test")]))
    monkeypatch.setattr(b, "_matches_target_user", lambda item: item is member)
    monkeypatch.setattr(b, "_mirror_member_presence", mirror)
    monkeypatch.setattr(b, "_ensure_background_tasks_alive", revive)
    keep, sync = Mock(), AsyncMock()
    monkeypatch.setattr(b, "_keep_only_commands", keep)
    monkeypatch.setattr(b, "_sync_slash_commands", sync)
    asyncio.run(b.on_ready())
    mirror.assert_awaited_once_with(member)
    revive.assert_called_once_with(source="on_ready")
    assert b._last_mirrored_presence_key is None
    # the commands this mode still takes are synced, and only those
    keep.assert_called_once_with(b.tree, b._PRESENCE_ONLY_COMMANDS)
    sync.assert_awaited_once()


def test_presence_mode_keeps_only_its_commands_on_the_tree():
    tree = b.discord.app_commands.CommandTree(b.discord.Client(intents=b.discord.Intents.none()))

    async def handler(interaction):
        return None

    for name in ("3d", "run", "help"):
        tree.add_command(b.discord.app_commands.Command(name=name, description="x", callback=handler))
    b._keep_only_commands(tree, b._PRESENCE_ONLY_COMMANDS)
    assert [command.name for command in tree.get_commands()] == ["3d"]
    assert "3d" in {command.name for command in b.tree.get_commands()}    # the real /3d is in that set


def test_presence_mode_takes_only_its_commands(presence_only):
    def asked(name):
        return asyncio.run(b._tree_check(SimpleNamespace(
            type=b.discord.InteractionType.application_command, command=SimpleNamespace(qualified_name=name))))
    assert asked("3d")
    assert not asked("run") and not asked("dorossi ask")


def test_presence_background_recovery_starts_only_probe(presence_only, monkeypatch):
    started = []
    task = SimpleNamespace(done=lambda: False)
    def start(coro, label):
        coro.close()
        started.append(label)
        return task
    monkeypatch.setattr(b, "_presence_probe_task", None)
    monkeypatch.setattr(b, "_start_supervised_task", start)
    b._ensure_background_tasks_alive(source="test")
    b._ensure_background_tasks_alive(source="test")
    assert started == ["presence-probe"]
    assert b._presence_probe_task is task


def test_presence_resume_reapplies_without_resuming_work(presence_only, monkeypatch):
    revive = Mock()
    apply = AsyncMock()
    monkeypatch.setattr(b, "_ensure_background_tasks_alive", revive)
    monkeypatch.setattr(b, "_apply_combined_presence", apply)
    asyncio.run(b.on_resumed())
    revive.assert_called_once_with(source="on_resumed")
    apply.assert_awaited_once()
    assert b._last_mirrored_presence_key is None


def test_presence_mode_ignores_messages_reactions_and_autocomplete(presence_only):
    asyncio.run(b.on_message(object()))
    asyncio.run(b.on_raw_reaction_add(object()))
    for kind in (b.discord.InteractionType.autocomplete,
                 b.discord.InteractionType.application_command):
        assert not asyncio.run(b._tree_check(SimpleNamespace(type=kind)))


def test_direct_bot_mode_skips_desktop_cleanup(monkeypatch):
    monkeypatch.setattr(b._platform_runtime, "ensure_state_dir", Mock())
    lock = SimpleNamespace(release=Mock())
    monkeypatch.setattr(b, "_PRESENCE_ONLY", False)
    monkeypatch.setattr(b, "acquire_single_instance_lock", lambda path: lock)
    for name in ("_log_code_fingerprint", "_install_reconnect_log_filter",
                 "_claim_batch_supervision", "check_setup"):
        monkeypatch.setattr(b, name, Mock())
    monkeypatch.setattr(b, "read_token", lambda path: "test-token")
    order = []
    monkeypatch.setattr(b, "raise_own_priority",
                        lambda **kw: order.append(("priority", kw)) or [])
    run = Mock(side_effect=lambda _token: order.append(("run", None)))
    monkeypatch.setattr(b, "client", SimpleNamespace(run=run))
    cleanup = Mock(side_effect=AssertionError("desktop cleanup"))
    monkeypatch.setattr(b, "_gui", SimpleNamespace(
        job_stop_all=cleanup, release_all_inputs=cleanup))
    assert b.main(["--presence-only"]) == 0
    assert b._PRESENCE_ONLY
    run.assert_called_once_with("test-token")
    # 事件迴圈起來之前就要拿到 CPU。
    assert order == [("priority", {"above_normal": True}), ("run", None)]
    cleanup.assert_not_called()
    lock.release.assert_called_once()


@pytest.mark.parametrize("flags", [
    [], ["--presence-only"], ["--no-chat"], ["--no-mention-replies"],
    ["--no-chat", "--no-mention-replies"],
])
def test_launcher_restarts_keep_selected_mode(monkeypatch, tmp_path, flags):
    monkeypatch.setattr(launcher._platform_runtime, "ensure_state_dir", Mock())
    commands = []
    lock = SimpleNamespace(degraded=False, release=Mock())
    def child(cmd, log, **kwargs):
        commands.append(list(cmd))
        if len(commands) == 2:
            raise KeyboardInterrupt
        return 0
    monkeypatch.setattr(launcher, "BOT_LOG", tmp_path / "bot.log")
    monkeypatch.setattr(launcher, "acquire_single_instance_lock", lambda path: lock)
    monkeypatch.setattr(launcher, "python_command", lambda: ["python"])
    monkeypatch.setattr(launcher, "apply_generation_selection", Mock())
    monkeypatch.setattr(launcher, "raise_own_priority", lambda **_kw: [])
    monkeypatch.setattr(launcher, "stream_child", child)
    monkeypatch.setattr(launcher, "time", SimpleNamespace(
        monotonic=lambda: 0, sleep=lambda delay: None))
    assert launcher.main(flags) == 0
    assert commands == [["python", "-u", str(launcher.BOT_SCRIPT),
                         "--platform", launcher.PLATFORM, *flags]] * 2


@pytest.mark.parametrize("flags", [["--no-chat"], ["--no-mention-replies"]])
def test_reply_flags_are_refused_off_the_native_platform(flags):
    """The switches only govern the native platform's `/chat` and mentions;
    on any other platform they would silently do nothing, so they are refused."""
    for main in (launcher.main, b.main):
        with pytest.raises(SystemExit) as error:
            main(["--platform", "telegram", *flags])
        assert error.value.code == 2


_ARGS = ".//{http://schemas.microsoft.com/windows/2004/02/mit/task}Arguments"
_ENABLED = "{http://schemas.microsoft.com/windows/2004/02/mit/task}Settings/" \
           "{http://schemas.microsoft.com/windows/2004/02/mit/task}Enabled"


def _record_registration(monkeypatch, platforms=("discord", "telegram")):
    monkeypatch.setattr(ia._platform_runtime, "enabled_platforms", lambda config: list(platforms))
    calls, registered = [], {}

    def scheduler(*args):
        calls.append(args)
        if args[0] == "/Create":
            xml = Path(args[args.index("/XML") + 1]).read_text(encoding="utf-16")
            registered[args[args.index("/TN") + 1]] = ElementTree.fromstring(xml)
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(ia, "_schtasks", scheduler)
    monkeypatch.setattr(ia, "_current_user", lambda: "HOST\\USER")
    return calls, registered


def test_registration_keeps_the_batch_able_to_generate(monkeypatch):
    """`--presence-only` 只說明 discord 的 bot 是哪一種，不限制產圖：其他平台與批次照常註冊、
    照常啟用，什麼都不停用。旗標只寫進 discord 那一筆——寫進批次的話，批次的啟動器不認得
    這個參數，每次登入都會直接結束。"""
    calls, registered = _record_registration(monkeypatch)
    assert ia.install(["bot", "batch"], presence_only=True) == 0
    native, other, batch = ia.bot_task("discord")[0], ia.bot_task("telegram")[0], ia.BATCH_TASK[0]
    assert set(registered) == {native, other, batch}
    assert registered[native].findtext(_ARGS).endswith(" --presence-only")
    assert "--presence-only" not in registered[other].findtext(_ARGS)
    assert "--presence-only" not in registered[batch].findtext(_ARGS)
    assert registered[batch].findtext(_ENABLED) == "true"
    assert not any(flag in call for call in calls
                   for flag in ("/Change", "/Disable", "/DISABLE", "/End", "/Delete"))


@pytest.mark.parametrize("argv, expected", [
    (["--install", "--presence-only"], ["bot", "batch"]),
    (["--install", "--presence-only", "--bot-only"], ["bot"]),
])
def test_presence_registration_scope_follows_the_scope_flags(monkeypatch, argv, expected):
    seen = []
    monkeypatch.setattr(ia, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(ia, "install", lambda which, **kwargs: seen.append(
        (which, kwargs["presence_only"])) or 0)
    assert ia.main(argv) == 0
    assert seen == [(expected, True)]


def test_presence_registration_without_the_bot_is_refused(monkeypatch):
    monkeypatch.setattr(ia, "_schtasks", Mock(side_effect=AssertionError("registered")))
    with pytest.raises(ValueError):
        ia.install(["batch"], presence_only=True)


def test_presence_registration_needs_the_discord_platform(monkeypatch):
    calls, registered = _record_registration(monkeypatch, platforms=("telegram",))
    assert ia.install(["bot", "batch"], presence_only=True) == 1
    assert calls == [] and registered == {}


def test_reply_flags_only_reach_the_native_bot_task(monkeypatch):
    monkeypatch.setattr(ia._platform_runtime, "enabled_platforms",
                        lambda config: ["discord", "telegram"])
    registered = {}

    def scheduler(*args):
        if args[0] == "/Create":
            xml = Path(args[args.index("/XML") + 1]).read_text(encoding="utf-16")
            registered[args[args.index("/TN") + 1]] = ElementTree.fromstring(xml).findtext(
                ".//{http://schemas.microsoft.com/windows/2004/02/mit/task}Arguments")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(ia, "_schtasks", scheduler)
    monkeypatch.setattr(ia, "_current_user", lambda: "HOST\\USER")
    flags = ("--no-chat", "--no-mention-replies")
    assert ia.install(["bot", "batch"], reply_flags=flags) == 0
    assert registered[ia.bot_task("discord")[0]].endswith(" ".join(flags))
    assert not any(flag in registered[ia.bot_task("telegram")[0]] for flag in flags)
    assert not any(flag in registered[ia.BATCH_TASK[0]] for flag in flags)


def test_reply_flags_need_the_native_platform_enabled(monkeypatch):
    monkeypatch.setattr(ia._platform_runtime, "enabled_platforms", lambda config: ["telegram"])
    monkeypatch.setattr(ia, "_schtasks", Mock(side_effect=AssertionError("registered")))
    monkeypatch.setattr(ia, "_current_user", lambda: "HOST\\USER")
    assert ia.install(["bot"], reply_flags=("--no-chat",)) == 1


@pytest.mark.parametrize("args", [
    ["--status", "--presence-only"], ["--remove", "--presence-only"],
    ["--install", "--batch-only", "--presence-only"],
    ["--status", "--no-chat"], ["--remove", "--no-mention-replies"],
    ["--install", "--batch-only", "--no-chat"],
])
def test_registration_rejects_incompatible_mode(args):
    with pytest.raises(SystemExit) as error:
        ia.main(args)
    assert error.value.code == 2


@pytest.mark.parametrize("scope, expected", [
    ([], [ia.bot_task("discord")[0], ia.BATCH_TASK[0]]),
    (["--bot-only"], [ia.bot_task("discord")[0]]),
])
@pytest.mark.parametrize("enabled", [True, False])
def test_wake_presence_mode_checks_registration_before_start(monkeypatch, enabled, scope, expected):
    """註冊核對照舊在叫醒之前；範圍照 `--bot-only`／`--batch-only`，預設連批次一起叫醒。"""
    xml = ia._task_xml("start_discord_bot.py", "HOST\\USER", ["--platform", "discord"] + (["--presence-only"] if enabled else []))
    monkeypatch.setattr(wa, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(wa, "_schtasks", lambda *args: subprocess.CompletedProcess(
        args, 0, xml, ""))
    monkeypatch.setattr(ia, "registered_tasks",
                        lambda: [ia.bot_task("discord")[0], ia.BATCH_TASK[0]])
    monkeypatch.setattr(wa, "_require_compatible_profile", lambda **_kwargs: None)
    wake = Mock(return_value=0)
    monkeypatch.setattr(wa, "wake", wake)
    assert wa.main(["--presence-only", *scope]) == (0 if enabled else 1)
    assert wake.call_args_list == ([((name,),) for name in expected] if enabled else [])


@pytest.mark.parametrize("module", [b, launcher])
def test_presence_rejects_other_platforms_before_start(module):
    with pytest.raises(SystemExit) as error:
        module.main(["--platform", "telegram", "--presence-only"])
    assert error.value.code == 2
