"""The disk contract of the dashboard's command console (a passive shared module:
`dashboard_server` and `_dashboard_transport` both read it).

The dashboard is a standalone stdlib process and the console's bot side is another
one (the `dashboard` platform process, see `_dashboard_transport`), so, by this
project's rule, the two talk **only through files on disk**:

* **Inbound**: every command is its own JSON file under `CONSOLE_INBOX_DIR`
  (`<time>-<id>.json`), written by the dashboard through a same-directory temp
  file and `os.replace`; the bot deletes it once read. One file per command
  rather than one shared file removes, at the root, the race of "the other side
  appended a row between my read and my truncate".
* **Outbound**: the bot's replies go into `CONSOLE_OUTBOX_FILE`, rewritten
  atomically as a whole and keeping only the last `MAX_KEPT_MESSAGES` messages.
  Every message has a `seq` (its number) and a `rev` (the global revision of its
  last change); the page asks with the `rev` it has seen and gets back everything
  newer. An *edited* old message (the Dorossi live preview) has a larger `rev`, so
  it comes back too, which is how the console can show edits.

Both files live in the `dashboard` platform's own state directory
(`state/dashboard/`), named with that platform **explicitly**: the dashboard
process may be serving a different platform's status page, and it must still
find the same two paths the console's bot process uses.

The outbound file has one writer, the bot; the inbound files have one writer, the
dashboard. Both sides use only the standard library and neither imports
`discord_bot` nor any `webrunner_*`.
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

try:
    from _shared_files import file_lock
    from _platform_runtime import platform_file
    from _run_progress import _is_unsafe_folder_component, atomic_write_text
except ImportError:  # package path
    from axiomatic._shared_files import file_lock  # type: ignore
    from axiomatic._platform_runtime import platform_file  # type: ignore
    from axiomatic._run_progress import (  # type: ignore
        _is_unsafe_folder_component, atomic_write_text)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
# The platform whose process answers the console. `_dashboard_transport` uses the
# same name; `test_dashboard_console` pins that they agree.
CONSOLE_PLATFORM = "dashboard"


def _console_file(base: Path) -> Path:
    """`<repo>/x` → `state/dashboard/dashboard.x`, whichever platform this process
    serves. A single-argument call on purpose: the gitignore and atomic-write
    guards read the literal file name through exactly one such wrapper."""
    return platform_file(base, platform=CONSOLE_PLATFORM)


CONSOLE_INBOX_DIR = _console_file(PROJECT_ROOT / "dashboard_console_in")
CONSOLE_OUTBOX_FILE = _console_file(PROJECT_ROOT / "dashboard_console_out.json")

# Longest command, in characters. A chat message tops out at 2000 and long pastes
# have the attachment path; the console allows more, but still has a cap: this is
# input going into the host.
MAX_REQUEST_CHARS = 4000
# Most commands waiting to be picked up by the bot. The page can submit while the
# bot is down; without a cap that is an unbounded backlog of possibly stale host
# commands that all run the moment the bot comes up.
MAX_PENDING_REQUESTS = 20
# Messages kept in the outbound file. The page shows only recent ones; older ones
# just make every rewrite slower.
MAX_KEPT_MESSAGES = 200
# Characters kept per reply (longer ones are cut with a note), so one huge reply
# does not make every rewrite of the whole file huge.
MAX_MESSAGE_CHARS = 8000


def _empty_outbox() -> dict:
    return {"rev": 0, "next_seq": 1, "messages": []}


def submit_request(text: str, *, inbox: Path | None = None,
                   now: float | None = None) -> str | None:
    """Put one command into the inbox and return its id; `None` when refused
    (empty, too long, inbox full, cannot write).

    Called by the dashboard. Checks the shape before touching any file. Never raises.
    """
    inbox = CONSOLE_INBOX_DIR if inbox is None else inbox
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text or len(text) > MAX_REQUEST_CHARS:
        return None
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        pending = [p for p in inbox.iterdir() if p.suffix == ".json"]
    except OSError as error:
        print(f"dashboard console: inbox unavailable: {error!r}", file=sys.stderr)
        return None
    if len(pending) >= MAX_PENDING_REQUESTS:
        return None
    request_id = uuid.uuid4().hex
    stamp = time.time() if now is None else now
    record = {"id": request_id, "ts": stamp, "text": text}
    # The name is only a time and a uuid, so its shape is safe already; it still
    # goes through the single-component guard so the join guard can see it.
    name = f"{stamp:017.6f}-{request_id}.json"
    if _is_unsafe_folder_component(name):
        return None
    path = inbox / name
    if not atomic_write_text(path, json.dumps(record, ensure_ascii=False)):
        return None
    return request_id


def take_requests(*, inbox: Path | None = None) -> list[dict]:
    """Read the inbox in submission order, deleting each file, and return
    `[{"id", "ts", "text"}]`.

    Called by the bot. A `.tmp` (half written) is never touched; a file that cannot
    be read or has the wrong shape is deleted all the same, or it would be read
    every round and sit at the front forever. A file that cannot be deleted is not
    returned (next round tries again), so one command never runs twice. Never raises.
    """
    inbox = CONSOLE_INBOX_DIR if inbox is None else inbox
    try:
        paths = sorted(p for p in inbox.iterdir() if p.suffix == ".json")
    except OSError:
        return []
    out = []
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            record = None
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as error:
            print(f"dashboard console: cannot remove a request: {error!r}", file=sys.stderr)
            continue
        if (isinstance(record, dict) and isinstance(record.get("id"), str)
                and isinstance(record.get("text"), str)
                and 0 < len(record["text"].strip()) <= MAX_REQUEST_CHARS):
            out.append({"id": record["id"], "ts": record.get("ts"),
                        "text": record["text"].strip()})
    return out


def _load_outbox(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _empty_outbox()
    except (OSError, UnicodeDecodeError, ValueError):
        return _empty_outbox()
    if not (isinstance(data, dict) and isinstance(data.get("messages"), list)
            and isinstance(data.get("rev"), int) and isinstance(data.get("next_seq"), int)):
        return _empty_outbox()
    return data


def _clip(text: str) -> str:
    text = "" if text is None else str(text)
    if len(text) <= MAX_MESSAGE_CHARS:
        return text
    return text[:MAX_MESSAGE_CHARS] + "\n…（太長，後面截掉了）"


def append_message(text: str, *, outbox: Path | None = None,
                   now: float | None = None) -> int | None:
    """The bot sends one message to the console; returns its `seq`, or `None` when
    it cannot be written. The read-modify-write runs under the cross-process file
    lock, so two concurrent sends both survive with distinct numbers. Never raises."""
    outbox = CONSOLE_OUTBOX_FILE if outbox is None else outbox
    try:
        with file_lock(outbox):
            data = _load_outbox(outbox)
            seq = data["next_seq"]
            data["rev"] += 1
            data["next_seq"] = seq + 1
            data["messages"].append({"seq": seq, "rev": data["rev"],
                                     "ts": time.time() if now is None else now,
                                     "text": _clip(text)})
            data["messages"] = data["messages"][-MAX_KEPT_MESSAGES:]
            if not atomic_write_text(outbox, json.dumps(data, ensure_ascii=False)):
                return None
            return seq
    except OSError as error:
        print(f"dashboard console: write failed: {error!r}", file=sys.stderr)
        return None


def revise_message(seq: int, text: str, *, outbox: Path | None = None) -> bool:
    """Edit a message already sent (the Dorossi live preview); `False` when that
    message is gone (pushed out of the kept window)."""
    outbox = CONSOLE_OUTBOX_FILE if outbox is None else outbox
    try:
        with file_lock(outbox):
            data = _load_outbox(outbox)
            for message in data["messages"]:
                if message.get("seq") == seq:
                    data["rev"] += 1
                    message["rev"] = data["rev"]
                    message["text"] = _clip(text)
                    return atomic_write_text(outbox, json.dumps(data, ensure_ascii=False))
            return False
    except OSError as error:
        print(f"dashboard console: write failed: {error!r}", file=sys.stderr)
        return False


def read_messages(since_rev: int = 0, *, outbox: Path | None = None) -> dict:
    """The dashboard side: `{"rev": current revision, "messages": [those newer than
    since_rev]}`. Never raises."""
    outbox = CONSOLE_OUTBOX_FILE if outbox is None else outbox
    data = _load_outbox(outbox)
    try:
        since = int(since_rev)
    except (TypeError, ValueError):
        since = 0
    return {"rev": data["rev"],
            "messages": [m for m in data["messages"]
                         if isinstance(m, dict) and isinstance(m.get("rev"), int)
                         and m["rev"] > since]}


def pending_count(*, inbox: Path | None = None) -> int:
    """Commands in the inbox the bot has not picked up yet (the page uses it to say
    "not read yet"). Never raises."""
    inbox = CONSOLE_INBOX_DIR if inbox is None else inbox
    try:
        return sum(1 for p in inbox.iterdir() if p.suffix == ".json")
    except OSError:
        return 0
