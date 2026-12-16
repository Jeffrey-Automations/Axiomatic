"""儀表板指令主控台：磁碟契約（`_dashboard_console`）、transport（`_dashboard_transport`）、
儀表板端點（`dashboard_server`）三段，各自守一件會安靜壞掉的事。

* 契約：一則一檔、讀完就刪、壞檔也要刪（否則永遠卡在最前面）、收件夾有上限、寄件檔的版本號
  讓「編輯過的舊訊息」也被頁面拿回去。
* transport：斜線寫法換成一對一的文字指令、沒有一對一寫法的不猜；身分只由
  `resolve_identity` 決定，沒列 `local` 就不是擁有者（fail-closed）。
* 端點：沒有權杖、跨來源、不是 JSON、主控台沒開——四種都要被擋，而且是真的開一個埠送進去，
  純函式測得再細，接線斷掉也是全綠。
* 位置：兩個檔一律落在 `dashboard` 平台自己的狀態目錄，不管讀它的行程服務哪個平台——儀表板
  行程與主控台的 bot 行程是兩個行程，路徑只要差一個平台名，指令就送進一個沒有人讀的收件夾。
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import discord
import pytest

import _dashboard_console as console
import _dashboard_transport as transport_mod
import _platform_runtime as pr
import dashboard_server as ds
from _chat_platform import TransportContext


@pytest.fixture(autouse=True)
def _isolate_console_files(tmp_path, monkeypatch):
    """收件夾與寄件檔一律指到 tmp——正式的那兩個是 bot 與儀表板之間的真管道。"""
    monkeypatch.setattr(console, "CONSOLE_INBOX_DIR", tmp_path / "in")
    monkeypatch.setattr(console, "CONSOLE_OUTBOX_FILE", tmp_path / "out.json")
    return tmp_path


# ---------------------------------------------------------------------------
# 位置：一個平台一個行程，兩邊要算出同一個路徑
# ---------------------------------------------------------------------------
def test_the_console_files_belong_to_the_dashboard_platform_whoever_reads_them(monkeypatch):
    """儀表板行程可能用 `--platform telegram` 起（看別的平台的狀態），主控台的 bot 行程則是
    `--platform dashboard`。兩邊都必須算出 `state/dashboard/` 底下同一組路徑。"""
    assert console.CONSOLE_PLATFORM == transport_mod.PLATFORM_NAME == "dashboard"
    expected = {}
    for active in ("discord", "telegram", "dashboard"):
        monkeypatch.setenv(pr.PLATFORM_ENV_VAR, active)
        got = (console._console_file(console.PROJECT_ROOT / "dashboard_console_in"),
               console._console_file(console.PROJECT_ROOT / "dashboard_console_out.json"))
        expected.setdefault("paths", got)
        assert got == expected["paths"], active
    inbox, outbox = expected["paths"]
    assert inbox.parent == outbox.parent == pr.STATE_ROOT / "dashboard"
    assert outbox.name == "dashboard.dashboard_console_out.json"


def test_the_dashboard_platform_needs_no_credential_file():
    """本機主控台沒有外部帳號可填，所以設定開著就起；沒有這一條它永遠是「憑證沒填、缺席」。"""
    assert not pr.needs_credentials(transport_mod.PLATFORM_NAME)


# ---------------------------------------------------------------------------
# 磁碟契約
# ---------------------------------------------------------------------------
def test_a_request_round_trips_once_and_is_deleted():
    request_id = console.submit_request("  /gen progress  ")
    assert request_id
    taken = console.take_requests()
    assert [(r["id"], r["text"]) for r in taken] == [(request_id, "/gen progress")]
    assert console.take_requests() == []          # 讀完就刪，不會跑第二次


def test_requests_come_back_in_submission_order():
    first = console.submit_request("one", now=100.0)
    second = console.submit_request("two", now=200.0)
    assert [r["id"] for r in console.take_requests()] == [first, second]


@pytest.mark.parametrize("text", ["", "   ", "x" * (console.MAX_REQUEST_CHARS + 1), None])
def test_a_bad_request_is_refused_before_touching_disk(text, _isolate_console_files):
    assert console.submit_request(text) is None
    assert not (_isolate_console_files / "in").exists()


def test_the_inbox_is_capped():
    for n in range(console.MAX_PENDING_REQUESTS):
        assert console.submit_request(f"cmd {n}")
    assert console.submit_request("one too many") is None
    assert console.pending_count() == console.MAX_PENDING_REQUESTS


def test_a_garbled_request_file_is_removed_not_retried_forever(_isolate_console_files):
    inbox = _isolate_console_files / "in"
    inbox.mkdir()
    (inbox / "0001-bad.json").write_text("{not json", encoding="utf-8")
    (inbox / "0002-half.json.tmp").write_text("{}", encoding="utf-8")   # 寫到一半的不碰
    assert console.take_requests() == []
    assert sorted(p.name for p in inbox.iterdir()) == ["0002-half.json.tmp"]


def test_an_edited_message_comes_back_to_a_reader_that_already_saw_it():
    first = console.append_message("thinking…")
    seen = console.read_messages(0)
    assert [m["text"] for m in seen["messages"]] == ["thinking…"]
    assert console.revise_message(first, "final answer")
    again = console.read_messages(seen["rev"])
    assert [(m["seq"], m["text"]) for m in again["messages"]] == [(first, "final answer")]


def test_the_outbox_keeps_only_the_recent_messages():
    for n in range(console.MAX_KEPT_MESSAGES + 5):
        console.append_message(f"m{n}")
    messages = console.read_messages(0)["messages"]
    assert len(messages) == console.MAX_KEPT_MESSAGES
    assert messages[-1]["text"] == f"m{console.MAX_KEPT_MESSAGES + 4}"


# ---------------------------------------------------------------------------
# transport
# ---------------------------------------------------------------------------
_HINTS = {"/gen pause": "!pause", "/todo prompt add": "!todo_prompt_add"}


@pytest.mark.parametrize("typed, expected", [
    ("/gen pause", "!pause"),
    ("/todo prompt add 1girl, solo", "!todo_prompt_add 1girl, solo"),
    ("/gen pauses", None),                     # 前綴後面不是空白，不能吃
    ("/win state close", None),                # 沒有一對一寫法，不猜
    ("今天天氣如何", "今天天氣如何"),            # 不是斜線寫法：自由提問
    ("!pause", "!pause"),
])
def test_slash_input_maps_to_the_one_to_one_text_command(typed, expected):
    assert transport_mod.to_text_command(typed, _HINTS) == expected


def _transport(owner_ids=()):
    received = []

    async def handle(message):
        received.append(message)

    context = TransportContext(config={}, owner_uid=4242, command_channel_id=99,
                               handle_message=handle)
    built = transport_mod.DashboardTransport(context=context, owner_ids=tuple(owner_ids))
    built.text_commands = dict(_HINTS)
    return built, received


def test_the_console_is_the_owner_only_when_local_is_listed():
    built, received = _transport(owner_ids=("local",))
    asyncio.run(built._handle({"id": "r1", "text": "/gen pause"}))
    message = received[0]
    assert message.content == "!pause"
    assert message.author.id == 4242 and message.author.is_owner
    assert message.channel.is_command_chat and message.channel.id == 99

    stranger, got = _transport(owner_ids=())
    asyncio.run(stranger._handle({"id": "r2", "text": "/gen pause"}))
    assert got[0].author.id < 0 and not got[0].author.is_owner


def test_an_unmappable_slash_command_gets_a_reply_and_is_not_dispatched():
    built, received = _transport(owner_ids=("local",))
    asyncio.run(built._handle({"id": "r3", "text": "/win state close"}))
    assert received == []
    texts = [m["text"] for m in console.read_messages(0)["messages"]]
    assert texts == [transport_mod.NO_TEXT_FORM_REPLY]
    assert "!" not in transport_mod.NO_TEXT_FORM_REPLY       # 不教文字寫法（DoD #3）


def test_replies_land_in_the_outbox_and_edits_update_them():
    built, _ = _transport()
    sent = asyncio.run(built.deliver(built.conversation_for("console"), "預覽中…"))
    assert sent is not None
    asyncio.run(sent.edit("完成"))
    assert [m["text"] for m in console.read_messages(0)["messages"]] == ["完成"]


def test_the_transport_is_quietly_absent_unless_enabled(capsys):
    assert transport_mod.build(TransportContext(config={})) is None
    assert transport_mod.build(TransportContext(config={"dashboard": {"enabled": False}})) is None
    assert capsys.readouterr().err == ""
    built = transport_mod.build(TransportContext(config={"dashboard": {"enabled": True}}))
    assert built is not None
    assert "owner-only commands will be refused" in capsys.readouterr().err


def _feed(monkeypatch, batches):
    """`take_requests` 依序交出 `batches`（例外就丟出來），用完回空清單；輪詢間隔歸零。"""
    calls = []

    def take():
        calls.append(1)
        item = batches.pop(0) if batches else []
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(console, "take_requests", take)
    monkeypatch.setattr(transport_mod, "POLL_INTERVAL_SEC", 0)
    return calls


async def _stop(task):
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def test_the_poll_loop_dispatches_requests_and_survives_a_read_failure(monkeypatch, capsys):
    """輪詢迴圈本身就是主控台的整條管道，所以要真的跑一次。"""
    built, received = _transport(owner_ids=("local",))
    calls = _feed(monkeypatch, [[{"id": "r1", "text": "/gen pause"}], OSError("inbox gone"), []])

    async def scenario():
        loop_task = asyncio.create_task(built.run())
        for _ in range(300):                      # 上限 3 秒：迴圈壞掉時是失敗，不是卡住
            await asyncio.sleep(0.01)
            if len(calls) >= 3 and received:
                break
        await _stop(loop_task)

    asyncio.run(scenario())
    assert [m.content for m in received] == ["!pause"]
    assert len(calls) >= 3, "讀取失敗之後迴圈要繼續輪詢"
    assert "reading requests failed" in capsys.readouterr().err


def test_close_cancels_a_request_still_in_flight(monkeypatch):
    _feed(monkeypatch, [[{"id": "r1", "text": "/gen pause"}]])

    async def scenario():
        started = asyncio.Event()

        async def slow(_message):
            started.set()
            await asyncio.sleep(3600)

        context = TransportContext(config={}, owner_uid=1, command_channel_id=2,
                                   handle_message=slow)
        built = transport_mod.DashboardTransport(context=context, owner_ids=("local",))
        built.text_commands = dict(_HINTS)
        loop_task = asyncio.create_task(built.run())
        await asyncio.wait_for(started.wait(), 3)
        inflight = list(built._inflight)
        await built.close()
        await _stop(loop_task)
        # 有上限：`close()` 沒取消的話這裡要失敗，不是陪那個 3600 秒的 sleep 卡住整套測試。
        # 用 `asyncio.wait` 而不是 `wait_for(gather(...))`：後者逾時會**自己**取消那些工作，
        # 於是「close() 什麼都沒做」也會讀成已取消（變異測試實際撞到過）。
        await asyncio.wait(inflight, timeout=3)
        cancelled = [task.cancelled() for task in inflight]
        for task in inflight:
            task.cancel()
        return cancelled

    assert asyncio.run(scenario()) == [True]


def test_a_failing_handler_is_logged_not_raised(capsys):
    async def broken(_message):
        raise RuntimeError("handler bug")

    context = TransportContext(config={}, owner_uid=1, command_channel_id=2,
                               handle_message=broken)
    built = transport_mod.DashboardTransport(context=context, owner_ids=())
    built.text_commands = dict(_HINTS)
    asyncio.run(built._handle({"id": "r9", "text": "/gen pause"}))
    assert "a request failed" in capsys.readouterr().err


def test_attachments_are_named_and_empty_replies_send_nothing():
    built, _ = _transport()
    conversation = built.conversation_for("console")
    picture = discord.File(io.BytesIO(b"png-bytes"), filename="a.png")
    sent = asyncio.run(built.deliver(conversation, "結果", file=picture))
    assert sent is not None
    assert asyncio.run(built.deliver(conversation, "")) is None
    assert [m["text"] for m in console.read_messages(0)["messages"]] == [
        "結果\n（附了 1 個檔案，主控台不顯示附件）"]


def test_a_full_outbox_or_a_foreign_message_id_is_tolerated(monkeypatch):
    built, _ = _transport()
    conversation = built.conversation_for("console")
    monkeypatch.setattr(console, "append_message", lambda _text: None)
    assert asyncio.run(built.deliver(conversation, "x")) is None
    revised = []
    monkeypatch.setattr(console, "revise_message", lambda seq, text: revised.append(seq))
    foreign = transport_mod.SentChatMessage(conversation, "not-a-number", "old")
    asyncio.run(built.revise(foreign, "new"))
    assert revised == []
    assert built.conversation_for("elsewhere") is None


# ---------------------------------------------------------------------------
# 儀表板端點（真的開一個埠）
# ---------------------------------------------------------------------------
class _Enabled(ds.Handler):
    console_enabled = True
    console_token = "test-token"


def _serve(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _request(port, path, *, method="GET", body=None, headers=None):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                     data=body)
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


def _post(port, payload, **headers):
    base = {"Content-Type": "application/json", "X-Console-Token": "test-token"}
    base.update(headers)
    return _request(port, "/api/console", method="POST",
                    body=json.dumps(payload).encode("utf-8"), headers=base)


def test_a_console_post_with_the_token_lands_in_the_inbox():
    server = _serve(_Enabled)
    try:
        code, body = _post(server.server_address[1], {"text": "/gen progress"})
        assert code == 202, body
        assert [r["text"] for r in console.take_requests()] == ["/gen progress"]
    finally:
        server.shutdown()


@pytest.mark.parametrize("headers, expected", [
    ({"X-Console-Token": "wrong"}, 403),
    ({"Origin": "http://evil.example"}, 403),
    ({"Content-Type": "text/plain"}, 415),
])
def test_a_console_post_is_refused_without_every_check(headers, expected):
    server = _serve(_Enabled)
    try:
        code, _body = _post(server.server_address[1], {"text": "/gen progress"}, **headers)
        assert code == expected
        assert console.take_requests() == []
    finally:
        server.shutdown()


def test_the_console_endpoints_do_not_exist_while_disabled():
    server = _serve(ds.Handler)          # 預設：沒開
    try:
        port = server.server_address[1]
        assert _post(port, {"text": "/gen progress"})[0] == 404
        assert _request(port, "/api/console",
                        headers={"X-Console-Token": "test-token"})[0] == 404
        assert "test-token" not in _request(port, "/")[1]
    finally:
        server.shutdown()


def test_a_console_post_without_any_token_header_is_refused():
    """上面那組都帶著標頭（錯的值）；這支是**完全沒帶**——任何拿得到頁面卻拿不到啟動連結的程式
    就是這個樣子。"""
    server = _serve(_Enabled)
    try:
        code, _body = _request(server.server_address[1], "/api/console", method="POST",
                               body=json.dumps({"text": "/gen progress"}).encode("utf-8"),
                               headers={"Content-Type": "application/json"})
        assert code == 403
        assert console.take_requests() == []
    finally:
        server.shutdown()


def test_the_console_feed_needs_the_token():
    console.append_message("hello")
    server = _serve(_Enabled)
    try:
        port = server.server_address[1]
        code, body = _request(port, "/api/console?since=0",
                              headers={"X-Console-Token": "test-token"})
        assert code == 200 and [m["text"] for m in json.loads(body)["messages"]] == ["hello"]
        assert _request(port, "/api/console?since=0")[0] == 403      # 沒帶權杖
        assert _request(port, "/api/console?since=0",
                        headers={"X-Console-Token": "wrong"})[0] == 403
    finally:
        server.shutdown()


@pytest.mark.parametrize("path", ["/", "/whatever", "/#token=x"])
def test_the_page_never_carries_the_console_token(path):
    """任何本機程式、別的 Windows 帳號都 GET 得到這一頁，所以權杖不得在裡面——連「替換的
    佔位字串」都不該留著，那代表某處還在等著把它填進去。"""
    server = _serve(_Enabled)
    try:
        code, page = _request(server.server_address[1], path)
        assert code == 200
        assert "test-token" not in page
        assert "__CONSOLE_TOKEN__" not in page
    finally:
        server.shutdown()


def test_the_page_reads_the_token_from_the_fragment_and_clears_it():
    """頁面腳本的三件事：從 `location.hash` 讀、存進 sessionStorage、用 replaceState 從網址列
    拿掉；請求照舊帶 `X-Console-Token`。少了 replaceState，權杖會留在網址列與瀏覽紀錄裡。"""
    script = ds.HTML.split("<script>", 1)[1]
    for needed in ("location.hash", "token=", "sessionStorage.setItem",
                   "history.replaceState", "'X-Console-Token'"):
        assert needed in script, needed
    # 沒有權杖時要說明怎麼打開主控台，而不是一片空白。
    assert 'id="console-locked"' in ds.HTML
    assert "lockConsole" in script


class _FakeConnection:
    def settimeout(self, _seconds):
        pass


def _bare_handler(body: bytes, headers: dict):
    """不開埠的 `Handler`：只裝 `do_POST` 用得到的那幾樣，量「拒絕之前有沒有先讀完本體」。"""
    import email.message
    handler = _Enabled.__new__(_Enabled)
    message = email.message.Message()
    for name, value in headers.items():
        message[name] = value
    handler.headers = message
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.connection = _FakeConnection()
    handler.path = "/api/console"
    handler.command = "POST"
    handler.request_version = "HTTP/1.1"
    handler.requestline = "POST /api/console HTTP/1.1"
    handler.client_address = ("127.0.0.1", 0)
    handler.log_message = lambda *args: None
    return handler


@pytest.mark.parametrize("headers, expected", [
    ({"X-Console-Token": "wrong"}, 403),
    ({"X-Console-Token": "test-token", "Origin": "http://evil.example"}, 403),
    ({"X-Console-Token": "test-token", "Content-Type": "text/plain"}, 415),
    ({"X-Console-Token": "test-token", "Host": "evil.com"}, 403),
])
def test_a_refused_console_post_reads_its_body_before_answering(headers, expected):
    """**真缺陷**：拒絕時本體還沒讀就回應並關掉連線，Windows 會把連線重設而不是正常關閉，
    客戶端看到的是網路錯誤而不是 403——實測四十次約一次。頁面靠那個 403 分辨「權杖被拒」（收起
    主控台並說明怎麼重開）與「連不上儀表板」。用真的埠只能偶爾重現，所以這裡直接量：回應寫出去的
    時候，本體已經整個讀完。"""
    body = json.dumps({"text": "/gen progress"}).encode("utf-8")
    base = {"Host": "127.0.0.1:8765", "Content-Type": "application/json",
            "Content-Length": str(len(body))}
    base.update(headers)
    handler = _bare_handler(body, base)
    handler.do_POST()
    assert handler.rfile.tell() == len(body), "回應之前本體沒有讀完"
    assert handler.wfile.getvalue().split(b"\r\n", 1)[0].split()[1] == str(expected).encode()
    assert console.take_requests() == []


def test_an_oversized_console_post_is_refused_without_reading_it():
    """宣告的長度超過上限就不讀（不替任何人緩衝一個超大的本體），直接 413。"""
    body = b"x" * (ds.CONSOLE_MAX_BODY_BYTES + 1)
    handler = _bare_handler(body, {"Host": "127.0.0.1:8765", "X-Console-Token": "test-token",
                                   "Content-Type": "application/json",
                                   "Content-Length": str(len(body))})
    handler.do_POST()
    assert handler.rfile.tell() == 0
    assert handler.wfile.getvalue().split(b"\r\n", 1)[0].split()[1] == b"413"
