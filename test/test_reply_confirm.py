import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import _reply_confirm
import discord_bot as bot


def _interaction(uid=42):
    return SimpleNamespace(user=SimpleNamespace(id=uid), response=SimpleNamespace(
        send_message=AsyncMock(), edit_message=AsyncMock()))


def test_buttons_recheck_permission_and_execute_only_once():
    async def scenario():
        allowed = False
        checks, executions = [], []
        async def authorize(interaction):
            checks.append(interaction.user.id)
            return interaction if allowed else None
        async def execute(interaction):
            executions.append(interaction.user.id)
        view = _reply_confirm.ConfirmView(owner_id=42, authorize=authorize, execute=execute)
        await view.confirm.callback(_interaction(99))
        assert checks == executions == []
        await view.confirm.callback(_interaction())
        assert checks == [42] and executions == [] and not view.used
        allowed = True
        await view.confirm.callback(_interaction())
        await view.confirm.callback(_interaction())
        assert checks == [42, 42] and executions == [42]
        assert all(button.disabled for button in view.children)
    asyncio.run(scenario())


@pytest.mark.parametrize("ending", ["cancel", "timeout"])
def test_cancel_and_timeout_never_execute(ending):
    async def scenario():
        execute = AsyncMock()
        view = _reply_confirm.ConfirmView(owner_id=42, authorize=AsyncMock(return_value=True), execute=execute)
        if ending == "cancel":
            await view.cancel.callback(_interaction())
        else:
            await view.on_timeout()
        await view.confirm.callback(_interaction())
        execute.assert_not_awaited()
    asyncio.run(scenario())


def test_slash_confirmation_reuses_the_command_gate_at_click_time(monkeypatch):
    async def scenario():
        command = SimpleNamespace(qualified_name="macro delete")
        proxy = SimpleNamespace(finish=AsyncMock(), ack=AsyncMock())
        original = _interaction()
        original.response.is_done = lambda: False
        original.original_response = AsyncMock(return_value="confirm-message")
        original.command = command
        original.namespace = SimpleNamespace(name="sample")
        original.extras = {"proxy": proxy}
        views, checks, actions = [], [], []
        async def send_message(content=None, **kwargs):
            views.append(kwargs["view"])
        original.response.send_message = send_message
        async def reply(message, content=None, **kwargs):
            raise AssertionError("first confirmation must answer the interaction itself")
        async def gate(checked):
            checks.append((checked.command, checked.user.id))
            checked.extras["proxy"] = proxy
            return True
        async def handler(message, value):
            actions.append(value)
        monkeypatch.setattr(bot, "safe_reply", reply)
        monkeypatch.setattr(bot, "_tree_check", gate)
        await bot._slash_run(original, handler, "sample")
        assert actions == checks == []
        # 逾時要編輯的是這一則；沒有它，逾時之後按鈕永遠停在可按的樣子。
        assert len(views) == 1 and views[0].message == "confirm-message"
        component = _interaction()
        component.response.is_done = lambda: True
        await views[0].confirm.callback(component)
        assert checks == [(command, 42)] and actions == ["sample"]
    asyncio.run(scenario())


def test_text_confirmation_is_scoped_expires_and_can_be_cancelled(monkeypatch):
    async def scenario():
        pending = {}
        clock = [0.0]
        replies = []
        async def reply(message, text):
            replies.append(text)
        monkeypatch.setattr(bot, "_pending_confirmations", pending)
        monkeypatch.setattr(bot, "safe_reply", reply)
        monkeypatch.setattr(bot.time, "monotonic", lambda: clock[0])
        # asyncio also uses monotonic: no timeouts are used while this clock is injected.
        a = SimpleNamespace(author=SimpleNamespace(id=42), channel=SimpleNamespace(id=1))
        b = SimpleNamespace(author=SimpleNamespace(id=43), channel=SimpleNamespace(id=1))
        assert not await bot._text_confirmation(a, "!macro delete x")
        assert not await bot._text_confirmation(b, "!macro delete x")
        assert not await bot._text_confirmation(a, "!macro delete y")
        assert not await bot._text_confirmation(a, "取消")
        assert not await bot._text_confirmation(a, "!macro delete y")
        clock[0] = 61
        assert not await bot._text_confirmation(a, "!macro delete y")
        assert await bot._text_confirmation(a, "!macro delete y")
        assert bot._requires_confirmation(SimpleNamespace(qualified_name="input key clear")) is False
    # Replace the module clock rather than stdlib time shared with the event loop.
    original_time = bot.time
    monkeypatch.setattr(bot, "time", SimpleNamespace(monotonic=original_time.monotonic))
    asyncio.run(scenario())


def test_all_deletion_spellings_require_confirmation_and_previews_do_not():
    for name in ("todo prompt pop", "macro rm_line", "sys cleanup_debug",
                 "dorossi workspace_clean", "dorossi queue failed_clear"):
        assert bot._requires_confirmation(SimpleNamespace(qualified_name=name)), name
    assert not bot._requires_confirmation(
        SimpleNamespace(qualified_name="dorossi workspace_clean"), SimpleNamespace(dry=True))


def _dispatcher_alias_groups():
    """從 `on_message` 的 `head in (…)` / `head == …` 推導出每一組文字指令別名。"""
    import ast
    from pathlib import Path
    source = Path(bot.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn = next(node for node in ast.walk(tree)
              if isinstance(node, ast.AsyncFunctionDef) and node.name == "on_message")
    groups = []
    for node in ast.walk(fn):
        if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)
                and node.left.id == "head"):
            continue
        for op, comparator in zip(node.ops, node.comparators):
            if isinstance(op, ast.In) and isinstance(comparator, (ast.Tuple, ast.Set, ast.List)):
                names = [e.value for e in comparator.elts
                         if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                if names:
                    groups.append(names)
    return groups


def _covered_suffixes(head, prefixes):
    return {prefix[len(head):] for prefix in prefixes
            if prefix == head or prefix.startswith(head + " ")}


def test_every_text_alias_of_a_destructive_command_also_asks_for_confirmation():
    """別名不在指令樹裡（`extras["bang"]` 只記主名），所以 `!cfg_reset` 曾經繞過確認，
    直接把設定檔重設。從派送層推導每一組別名：一組裡只要有一個需要確認，整組都要。"""
    prefixes = bot._destructive_text_prefixes()
    groups = _dispatcher_alias_groups()
    # 正面對照：抽得到分派，而且至少有一組多名別名真的落在需要確認的範圍裡。
    # 2026-12-16 實測 35 組；下限取一半多一點，抽取器壞掉時會先紅在這裡。
    assert len(groups) >= 20, len(groups)
    assert any(len(group) > 1 and any(_covered_suffixes(n, prefixes) for n in group)
               for group in groups)
    missing = []
    for group in groups:
        covered = [_covered_suffixes(name, prefixes) for name in group]
        union = set().union(*covered)
        for name, suffixes in zip(group, covered):
            if union and suffixes != union:
                missing.append((name, sorted(union - suffixes)))
    assert not missing, missing


def test_the_config_reset_alias_requires_confirmation(monkeypatch):
    async def scenario():
        replies = []

        async def reply(message, text):
            replies.append(text)

        monkeypatch.setattr(bot, "_pending_confirmations", {})
        monkeypatch.setattr(bot, "safe_reply", reply)
        message = SimpleNamespace(author=SimpleNamespace(id=42), channel=SimpleNamespace(id=1))
        assert not await bot._text_confirmation(message, "!cfg_reset")
        assert replies and "60 秒內" in replies[-1]
        assert await bot._text_confirmation(message, "!cfg_reset")
    asyncio.run(scenario())
