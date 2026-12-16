"""The local dashboard's command console: a chat-platform transport whose pipe is
files on disk.

The dashboard (`dashboard_server.py`) is its own process, so this opens no network
port: a command typed on the page is written by the dashboard into an inbox, this
transport reads it and dispatches it exactly like every other platform does
(`TransportContext.handle_message`, i.e. `discord_bot.dispatch_external_message`),
and replies go into an outbox the page reads. The file contract is in
`_dashboard_console`.

**Which process runs it.** One platform, one process: the console is the
`dashboard` platform, so `start_platforms.py` starts
`start_discord_bot.py --platform dashboard` for it when
`platforms.dashboard.enabled` is on, and that process runs transport-only (it
never logs into the default platform), with its own lock, log and state under
`state/dashboard/`. It has **no credential file** -- there is no outside account
-- so it is listed in `_platform_runtime.CREDENTIAL_FREE_PLATFORMS` and, unlike
`_telegram_transport`, declares no token-file constant.

**Identity.** The console has exactly one sender, whose id on this platform is
`"local"`. Whether it is the owner is decided, as on every other platform, only by
`_chat_platform.resolve_identity()`: it is the owner only when
`platforms.dashboard.owner_user_ids` lists `"local"`, and not by default
(fail-closed). So the owner gate, the role gate and Secrecy Layer 1 hold without a
word changed.

**Slash input.** The page is typed in slash form (completion comes from
`commands/commands.json`). A command with a one-to-one text form
(`TransportContext.text_commands`, the same table the hint rewrite uses) is
turned into that text command before dispatch; one without is not guessed at and
gets a generic explanation instead. Anything else is a free question.

**What it sends is generic (Secrecy Layer 1).** Nothing this file sends carries a
host path, raw exception text or an outside service's name; diagnostics go to
stderr.
"""
from __future__ import annotations

import asyncio
import sys
from typing import Any

try:
    from _chat_platform import (  # noqa: E402
        ChatConversation, ChatMessage, ChatTransport, ChatUser, PlatformCapabilities,
        SentChatMessage, TransportContext, external_uid, outbound_parts,
        register_transport, resolve_identity,
    )
    import _dashboard_console as console  # noqa: E402
except ImportError:  # package path (`from axiomatic import _dashboard_transport`)
    from axiomatic._chat_platform import (  # type: ignore  # noqa: E402
        ChatConversation, ChatMessage, ChatTransport, ChatUser, PlatformCapabilities,
        SentChatMessage, TransportContext, external_uid, outbound_parts,
        register_transport, resolve_identity,
    )
    from axiomatic import _dashboard_console as console  # type: ignore  # noqa: E402

PLATFORM_NAME = "dashboard"
LOCAL_SENDER_ID = "local"
CONSOLE_CHAT_ID = "console"
# How often to look at the inbox (seconds). The page asks for replies every 1.5 s;
# this is a little faster, so a command starts within a second of being sent.
POLL_INTERVAL_SEC = 0.5
# A slash command with no one-to-one text form: do not guess, say so. It names no
# text form of any command (DoD #3).
NO_TEXT_FORM_REPLY = ("這個斜線指令沒有一對一的文字寫法，主控台送不出去；"
                      "請在對話平台上用斜線選單下。")


def to_text_command(text: str, text_commands) -> str | None:
    """Slash form → text command; anything not in slash form comes back as is, and
    a slash form with no one-to-one text form returns `None`.

    Longest prefix first, and the prefix must be followed by the end or a space:
    `/gen pause` must not swallow `/gen pauses`. Whatever follows is appended
    unchanged as the text command's arguments. Pure function.
    """
    text = (text or "").strip()
    if not text.startswith("/"):
        return text
    for slash in sorted(text_commands or {}, key=len, reverse=True):
        if text == slash or text.startswith(slash + " "):
            rest = text[len(slash):].strip()
            bang = text_commands[slash]
            return f"{bang} {rest}" if rest else bang
    return None


class DashboardTransport(ChatTransport):
    """Inbox → dispatch; replies → outbox. Messages can be edited (every message in
    the outbox carries its own revision)."""

    name = PLATFORM_NAME

    def __init__(self, *, context: TransportContext, owner_ids: tuple[str, ...]) -> None:
        self._context = context
        self._owner_ids = owner_ids
        self._inflight: set = set()
        self._conversation = ChatConversation(
            self, CONSOLE_CHAT_ID, uid=context.command_channel_id,
            is_direct=True, is_command_chat=True)

    @property
    def capabilities(self) -> PlatformCapabilities:
        # Slash input works here (see `to_text_command`), so hints keep their slash
        # form and are not rewritten. No buttons: a paged reply is sent page by page.
        return PlatformCapabilities(edit_message=True, text_limit=console.MAX_MESSAGE_CHARS,
                                    slash_commands=True, buttons=False)

    async def run(self) -> None:
        while True:
            try:
                requests = await asyncio.to_thread(console.take_requests)
            except Exception as error:  # pylint: disable=broad-except
                print(f"dashboard console: reading requests failed: {error!r}",
                      file=sys.stderr)
                requests = []
            for request in requests:
                task = asyncio.ensure_future(self._handle(request))
                self._inflight.add(task)
                task.add_done_callback(self._inflight.discard)
            await asyncio.sleep(POLL_INTERVAL_SEC)

    async def _handle(self, request: dict) -> None:
        """One command: turned into a text command (or a free question), then handed
        to the bot's dispatch. Never raises outward."""
        try:
            text = to_text_command(request["text"], self.text_commands)
            if text is None:
                await self.deliver(self._conversation, NO_TEXT_FORM_REPLY)
                return
            uid, is_owner = resolve_identity(PLATFORM_NAME, LOCAL_SENDER_ID,
                                             self._owner_ids, self._context.owner_uid)
            author = ChatUser(uid, LOCAL_SENDER_ID, "dashboard", is_owner=is_owner)
            message = ChatMessage(
                author=author, channel=self._conversation, content=text,
                message_id=external_uid(f"{PLATFORM_NAME}#msg", request["id"]),
                platform=PLATFORM_NAME, platform_message_id=request["id"])
            handler = self._context.handle_message
            if handler is not None:
                await handler(message)
        except Exception as error:  # pylint: disable=broad-except
            print(f"dashboard console: a request failed: {error!r}", file=sys.stderr)

    async def deliver(self, channel: ChatConversation, content: Any = None,
                      **kwargs) -> SentChatMessage | None:
        text, files = outbound_parts(content, embed=kwargs.get("embed"),
                                     file=kwargs.get("file"), files=kwargs.get("files"))
        if files:
            text = (text + "\n" if text else "") + f"（附了 {len(files)} 個檔案，主控台不顯示附件）"
        if not text:
            return None
        seq = await asyncio.to_thread(console.append_message, text)
        if seq is None:
            return None
        return SentChatMessage(channel, str(seq), text)

    async def revise(self, sent: SentChatMessage, content: str, **kwargs) -> None:
        try:
            seq = int(sent.platform_message_id)
        except (TypeError, ValueError):
            return
        await asyncio.to_thread(console.revise_message, seq, content)

    def conversation_for(self, platform_chat_id: str) -> ChatConversation | None:
        return self._conversation if str(platform_chat_id) == CONSOLE_CHAT_ID else None

    async def close(self) -> None:
        for task in list(self._inflight):
            task.cancel()


def _str_list(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(str(one).strip() for one in raw if str(one).strip())


def build(context: TransportContext) -> DashboardTransport | None:
    """Config → transport, or `None` (switched off). Off must be silent (see
    `register_transport`)."""
    section = (context.config or {}).get(PLATFORM_NAME) or {}
    if not section.get("enabled"):
        return None
    owner_ids = _str_list(section.get("owner_user_ids"))
    if LOCAL_SENDER_ID not in owner_ids:
        print("dashboard console: `local` is not in platforms.dashboard.owner_user_ids; "
              "owner-only commands will be refused from the console", file=sys.stderr)
    return DashboardTransport(context=context, owner_ids=owner_ids)


register_transport(PLATFORM_NAME, build)
