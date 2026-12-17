"""直接叫醒工作排程器裡的監督者（`\\Axiomatic\\` 底下那些工作）。

用法（repo 根目錄）::

    py -3 wake_autostart.py                  # 全部叫醒（已經在跑的略過）
    py -3 wake_autostart.py --bot-only       # 只叫醒平台的監督者（每個平台一支）
    py -3 wake_autostart.py --batch-only     # 只叫醒批次的監督者（會開始產圖）
    py -3 wake_autostart.py --presence-only  # discord 是只偵測狀態的 bot，其餘照常（批次照常產圖）
    py -3 wake_autostart.py --presence-only --bot-only  # 只叫醒平台的監督者，批次不叫醒
    py -3 wake_autostart.py --list-profiles  # 列出生成設定並標出預設，不啟動工作
    py -3 wake_autostart.py --profile v4_5   # 這次叫醒的監督者改用 v4_5（不改預設）
    py -3 wake_autostart.py --stop           # 結束本專案目前所有的行程（不叫醒）
    py -3 wake_autostart.py --stop --batch-only  # 只結束批次那一側

在終端機直接執行、沒帶 `--profile` 時會先列出生成 profile 讓人選（Enter ＝ 預設）；
選到的等同 `--profile NAME`。不是互動終端機（排程器、bot 的主機指令、管線）時不問，
照預設；這次叫醒的只有只偵測狀態的 bot 時不產圖，也不問；本專案已有行程在跑時也不問
（選別套會被拒）。

**`--presence-only` 只說明 discord 平台的 bot 是哪一種，不限制產圖。** 它核對
`\\Axiomatic\\Bot-discord` 確實註冊成只偵測狀態模式；叫醒範圍跟沒帶它時一樣由
`--bot-only`／`--batch-only` 決定，預設排程器裡有的全部叫醒，所以批次照常產圖。只偵測
狀態的 bot 不產圖，生成設定（`--profile`、版本選單）只交給其他要叫醒的工作；它也不受理
`/run`，所以在跑的這種 bot 不會擋任何一套生成設定（`_profile_processes`）。

**叫醒的是排程器裡現在真的有的工作**，不是設定檔算出來的那一份。bot 的工作是
**一個平台一筆**（`\\Axiomatic\\Bot-<平台>`），而剛被關掉的平台，它的工作仍然留在
排程器裡——用「現在開著哪些」去算要叫醒誰，那一筆就會變成永遠叫不醒也刪不掉。

工作本身由 `install_autostart.py --install` 註冊；這支只負責「現在就跑一次」，
跟登入時自動觸發的是同一份工作、同一個直譯器、同一個工作目錄。

**為什麼不直接執行 `start_discord_bot.py`。** 從某個終端機或 IDE 直接啟動時，監督者
和它底下的 bot、webrunner 都會繼承那個終端機的環境變數（`PYCHARM_HOSTED`、IDE 塞進來
的 `PYTHONPATH`、開發工具自己的工作階段變數……），bot 再原樣傳給後端 CLI 子行程。
透過排程器啟動，拿到的是登入工作的乾淨環境，和重新開機後自動拉起來的那一份完全一樣。

**`/sys restart` 需要監督者。** 它只是結束 bot、等監督者重生；bot 若是直接啟動、
沒有監督者，就只會關掉（2026-09-22 實際發生）。那時用這支把監督者叫起來。

**預設兩支都叫醒**（擁有者 2026-09-22 裁定），和登入時自動啟動的那一組一樣。批次一起來
就開始消耗佇列產圖，所以刻意用 `/stop` 停掉批次、只想把 bot 拉回來時，要用 `--bot-only`。

**`--profile NAME` 只管這一次叫醒。** `generation_config.json` 的 `active_profile` 是
持久的預設值，這支腳本不改它；NAME 經由每支監督者各一個一次性選擇檔交過去（排程器
不轉送環境變數），bot 的監督者一個平台一支，所以也是一個平台一份。監督者啟動時讀掉，
整個生命週期的子孫（重生的子行程、週期重啟的瀏覽器、bot 自己 spawn 的批次）都用 NAME。
之後沒有指定的叫醒、登入觸發、重新開機一律照預設。監督者**本身**掛掉、在同一次開機與
同一個登入工作階段裡被排程器重新拉起來時，沿用那一次的 NAME（`_supervisor` 的沿用紀錄，
批次一份、bot 一個平台一份）；任何一次叫醒都會先清掉它要叫醒的那幾支的沿用紀錄。

叫醒預設版本前，會先確認正在執行的專案行程也用預設。bot 已經在跑時，
`--profile NAME --batch-only` 只有在能正面確認**監督批次的那個 bot**就是用 NAME（它發布的
生成設定、模型清單與這次批次會用的完全相同），而且在跑的本專案行程全都是那個 bot 與它上面
那一串監督者時才放行；其他平台的行程也在跑、或任何一項確認不了，照舊拒絕。
需要沿用現有 bot 的設定時，也可以在 bot 上使用 `/run` 或 `/launcher start`。

**`--stop` 是反方向**：結束這個工作樹目前所有的 bot、批次與監督者（每個平台的那一支、
`start_platforms.py`、bot 自己開始的批次、獨立監督者、直接啟動而沒有監督者的那些），
不叫醒任何工作。先要求排程器結束工作（不會被當成失敗再拉起來），再強制終止，監督者先；
同時清掉一次性的生成設定選擇，之後的叫醒回到預設。換 profile 前「先全部停止」用的就是這個。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import os
import shlex
from xml.etree import ElementTree
import sys
import time

from install_autostart import (BATCH_TASK, bot_task, _schtasks,
                               _wanted_task_names)
from axiomatic._supervisor import (
    GENERATION_PROFILE_ENV, GENERATION_SELECTION_TTL_SEC, discard_generation_carryover,
    discard_generation_selection, other_launcher_pids, read_bot_generation,
    write_generation_selection,
)
from axiomatic._process_control import (
    _run_taskkill, _still_runs_script, cmdline_runs_script, looks_like_python_process,
    python_script_argument,
)

REPO_ROOT = Path(__file__).resolve().parent
GENERATION_CONFIG_FILE = REPO_ROOT / "generation_config.json"
_PROFILE_PROCESS_PATHS = (
    REPO_ROOT / "start_discord_bot.py", REPO_ROOT / "start_webrunner.py",
    REPO_ROOT / "run_batch.py", REPO_ROOT / "wake_autostart.py",
    REPO_ROOT / "start_platforms.py",
    REPO_ROOT / "axiomatic" / "discord_bot.py",
    REPO_ROOT / "axiomatic" / "webrunner_je_only.py",
)


# 叫醒之後等啟動器出現在行程表的上限與輪詢間隔（秒）。排程器接受 `/Run` 之後，
# 啟動器通常一兩秒內就看得到；等不到不算失敗（可能只是慢，或被單一實例鎖擋掉），
# 改成叫人去看 `install_autostart.py --status` 的「上次結果」。
APPEAR_TIMEOUT_SEC = 15.0
APPEAR_POLL_SEC = 0.5


def _pid_text(pids: list[int]) -> str:
    return "、".join(str(pid) for pid in pids)


# 工作被停用時 `/Run` 只會回「已被停用，因此無法執行」，不說是誰停的、怎麼恢復。最常見的原因是
# **舊版**的 `install_autostart.py --install --presence-only`：它會停用 discord 以外的所有自動啟動
# 工作（批次與其他平台）。新版不再停用，但已經停用的工作不會自己恢復。`--install` 用 `/F` 以 XML
# 重新註冊、XML 裡 `Enabled=true`，所以重新註冊就是恢復的路；那也會恢復登入時自動啟動，所以要
# 講出來讓人自己決定。
_DISABLED_HINT = {
    "bot": "  這份工作已停用——舊版的 install_autostart.py --install --presence-only 會停用 discord 以外"
           "平台的自動啟動。要恢復請重新註冊：py -3 install_autostart.py --install --bot-only"
           "（discord 要維持只偵測狀態模式就加 --presence-only）。",
    "batch": "  這份工作已停用——舊版的 install_autostart.py --install --presence-only 註冊只偵測狀態的"
             " bot 時會停用批次自動啟動。要恢復批次請重新註冊：py -3 install_autostart.py --install "
             "--batch-only（登入時也會再自動啟動批次）。",
}
_TASK_XML_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"


def _task_disabled(task_name: str, run=_schtasks) -> bool:
    """排程器回報這份工作已停用（`Settings/Enabled` 是 false）；查不到或解析不了一律回 False。

    讀 XML 而不是 `/V` 的「狀態」欄：那一欄的字樣跟著系統語言走，XML 的元素名不會。
    只在 `/Run` 被拒絕之後才問，叫醒成功的路不多一次排程器呼叫。
    """
    result = run("/Query", "/TN", task_name, "/XML")
    if result.returncode != 0 or not result.stdout:
        return False
    try:
        root = ElementTree.fromstring(result.stdout)
    except ElementTree.ParseError:
        return False
    enabled = root.findtext(f"{_TASK_XML_NS}Settings/{_TASK_XML_NS}Enabled", default="")
    return enabled.strip().lower() == "false"


# bot 工作名的固定前綴（`\Axiomatic\Bot-`），從 `bot_task` 本身推出來，不另抄一份字面值。
_BOT_TASK_PREFIX = bot_task("x")[0].removesuffix("x")


def task_script(task_name: str) -> tuple[str, str | None]:
    """工作名 →（那筆工作跑的腳本, 用來分辨平台的那個參數）。

    bot 那幾筆共用同一個腳本檔名，所以「它在跑嗎」不能只比檔名——否則其中一個平台
    的那一支會替別的平台回答「在跑」。平台名是工作名去掉固定前綴之後的**整段**：
    平台名本身可以含 `-`（`my-plat`），從最後一個 `-` 切的話會取成 `plat`，選擇檔與
    「是否在跑」都會對到別的平台。認不出來的工作名直接報錯，不猜。
    """
    if task_name == BATCH_TASK[0]:
        return BATCH_TASK[1], None
    if not task_name.startswith(_BOT_TASK_PREFIX) or task_name == _BOT_TASK_PREFIX:
        raise ValueError(f"不是本專案的 bot 或批次工作：{task_name!r}")
    return "start_discord_bot.py", task_name[len(_BOT_TASK_PREFIX):]


def selection_target(task_name: str) -> tuple[str, str | None]:
    """工作名 → 那支監督者讀的選擇檔（`_supervisor.generation_selection_file` 的引數）。

    批次 → `("batch", None)`；bot → `("bot", 平台)`：bot 的監督者一個平台一支，各讀
    自己那個平台的那一份。"""
    _script, platform = task_script(task_name)
    return ("batch", None) if platform is None else ("bot", platform)


def wake(task_name: str, *, run=_schtasks, running=other_launcher_pids,
         sleep=time.sleep, clock=time.monotonic,
         timeout: float = APPEAR_TIMEOUT_SEC) -> int:
    """叫醒 `task_name` 那一份工作；回傳 0＝已經在跑或已叫醒，1＝沒註冊或排程器拒絕。

    `run`（排程器呼叫）、`running`（找啟動器行程）、`sleep`、`clock` 都可以注入，
    測試因此不必碰真的工作排程器與行程表。排程器只會被要求執行**一次**：等不到
    啟動器出現時不重試，因為第二次 `/Run` 在 `IgnoreNew` 之下什麼都不會做，只會讓
    訊息變得難懂。
    """
    script, platform = task_script(task_name)
    label = script if platform is None else f"{script} --platform {platform}"
    already = running(script, also_contains=platform)
    if already:
        print(f"{task_name}：{label} 已經在跑（pid {_pid_text(already)}），不再叫醒。")
        return 0
    if run("/Query", "/TN", task_name).returncode != 0:
        print(f"{task_name}：這份工作還沒註冊。先執行 "
              "py -3 install_autostart.py --install", file=sys.stderr)
        return 1
    done = run("/Run", "/TN", task_name)
    if done.returncode != 0:
        print(f"{task_name}：排程器拒絕執行：{done.stdout.strip()} "
              f"{done.stderr.strip()}", file=sys.stderr)
        if _task_disabled(task_name, run):
            print(_DISABLED_HINT["bot" if platform else "batch"], file=sys.stderr)
        return 1
    deadline = clock() + timeout
    while clock() < deadline:
        pids = running(script, also_contains=platform)
        if pids:
            print(f"{task_name}：已叫醒，{label} 在跑（pid {_pid_text(pids)}）。")
            return 0
        sleep(APPEAR_POLL_SEC)
    print(f"{task_name}：排程器已經接受，但 {timeout:.0f} 秒內沒看到 {label}。"
          "用 py -3 install_autostart.py --status 看「上次結果」。")
    return 0


# `--stop` 各範圍要結束的腳本。bot 自己開始的批次（`/run`）是 bot 的子行程，`/T` 會一起帶走，
# 所以 `--bot-only --stop` 也會停掉它；獨立監督者（`/launcher start`）跑的是 `start_webrunner.py`，
# 屬於批次那一側。`start_platforms.py` 起完各平台的監督者就結束，平常掃不到，列著是為了它還在起的那幾秒。
_STOP_SCRIPTS = {
    "bot": ("start_platforms.py", "start_discord_bot.py", "discord_bot.py"),
    "batch": ("start_webrunner.py", "run_batch.py", "webrunner_je_only.py"),
}
# 監督者先結束：先結束子行程的話，監督者會照退避再生一個新的。
_SUPERVISOR_SCRIPTS = frozenset({"start_platforms.py", "start_discord_bot.py",
                                 "start_webrunner.py", "run_batch.py"})
# 強制終止之後等行程從行程表消失的上限與輪詢間隔（秒）。
STOP_TIMEOUT_SEC = 10.0
STOP_POLL_SEC = 0.5


def _processes_to_stop(which: list[str]) -> tuple[list[tuple[int, str]], bool]:
    """`which` 範圍內、這個工作樹正在執行的行程：`([(pid, 腳本檔名), …], 掃描完整嗎)`。

    跟預設叫醒同一套寬鬆掃描：讀不到命令列、還認不出是誰的 Python 行程不是我們的
    （排程工作與叫醒的人同一個帳號，本專案的行程一定讀得到）。只認這個工作樹的路徑，
    別的 clone 不受影響。bot 這一側涵蓋每一個平台。
    """
    names = {name for key in which for name in _STOP_SCRIPTS[key]}
    found, complete = _scan_project_processes(lenient=True)
    return [(pid, script.name) for pid, script, _proc, _cmdline in found
            if script.name in names], complete


def _own_ancestors() -> set[int]:
    """這個行程的所有祖先 pid（讀不到就回空集合）。

    bot 的主機指令也可能執行 `--stop`：那時 bot 與它的監督者是這支腳本的祖先，用 `/T`
    結束它們會連這支腳本一起砍掉，收尾就做不完。所以祖先留到最後、只結束它本身。
    """
    try:
        import psutil
        return {parent.pid for parent in psutil.Process().parents()}
    except Exception:  # pylint: disable=broad-except
        return set()


def _kill(pid: int, script: str, *, tree: bool) -> bool:
    """確認 `pid` 還在跑 `script` 才強制終止（PID 可能已被重用）；回有沒有動手。"""
    if not _still_runs_script(pid, script):
        return False
    _run_taskkill(["taskkill", "/F", *(["/T"] if tree else []), "/PID", str(pid)])
    return True


def _supervisors_first(targets: list[tuple[int, str]]) -> list[tuple[int, str]]:
    return sorted(targets, key=lambda target: target[1] not in _SUPERVISOR_SCRIPTS)


def _task_side(task_name: str) -> str:
    return "batch" if task_name == BATCH_TASK[0] else "bot"


def stop(which: list[str], tasks: list[str], *, run=_schtasks, scan=None, kill=_kill,
         ancestors=None, sleep=time.sleep, clock=time.monotonic,
         timeout: float = STOP_TIMEOUT_SEC) -> int:
    """結束 `which` 範圍內這個工作樹的所有行程；回傳 0＝全部結束（或本來就沒有），1＝沒把握。

    `tasks` 是排程器裡這個範圍的工作（`_wanted_task_names`）。順序是刻意的：

    1. 清掉這些工作的一次性生成設定選擇與沿用紀錄——停下來就是回到預設，跟 `/stop`、
       `/launcher stop` 一樣。
    2. 要求排程器結束對應的工作（`/End`）。排程器因此記成「使用者終止」，不會當成失敗
       照 `RestartOnFailure` 一分鐘後再拉起來。
    3. 強制終止掃到的行程，**監督者先**，連子孫（`/T`：瀏覽器、後端 CLI）一起。
    4. 重新掃描，等它們真的從行程表消失；等不到或掃描不完整都回 1，不假裝成功。
    5. 最後才處理這支腳本自己的祖先（見 `_own_ancestors`），它們那一側的工作也到這時才 `/End`。

    這是強制終止，跟 `/launcher stop` 一樣：批次的收尾不會跑，只剩已經原子寫好的進度。
    """
    scan = scan or (lambda: _processes_to_stop(which))
    ancestors = _own_ancestors() if ancestors is None else ancestors
    targets, complete = scan()
    own_line = [target for target in targets if target[0] in ancestors]
    own_sides = {key for key in which
                 if any(script in _STOP_SCRIPTS[key] for _pid, script in own_line)}
    _discard_selections(tasks)
    for task_name in tasks:
        if _task_side(task_name) not in own_sides:
            _end_task(task_name, run)
    for pid, script in _supervisors_first(
            [target for target in targets if target[0] not in ancestors]):
        if kill(pid, script, tree=True):
            print(f"已結束 {script}（pid {pid}）。")
    survivors: list[tuple[int, str]] = []
    deadline = clock() + timeout
    while True:
        remaining, scan_ok = scan()
        complete = complete and scan_ok
        survivors = [target for target in remaining if target[0] not in ancestors]
        if not survivors or clock() >= deadline:
            break
        sleep(STOP_POLL_SEC)
    if survivors:
        print(f"{timeout:.0f} 秒內仍有行程沒有結束："
              + "、".join(f"{script}（pid {pid}）" for pid, script in survivors),
              file=sys.stderr)
    elif not complete:
        print("行程清單沒有掃完整，可能還有本專案的行程在執行；"
              "用工作管理員或 py -3 install_autostart.py --status 再確認。", file=sys.stderr)
    elif not targets:
        print("本專案沒有行程在執行。")
    else:
        print("本專案的行程都已結束。")
    rc = 0 if complete and not survivors else 1
    if own_line:
        print("最後結束執行這支腳本的行程："
              + "、".join(f"{script}（pid {pid}）" for pid, script in own_line))
        sys.stdout.flush()
        for task_name in tasks:
            if _task_side(task_name) in own_sides:
                _end_task(task_name, run)
        for pid, script in _supervisors_first(own_line):
            kill(pid, script, tree=False)
    return rc


def _end_task(task_name: str, run) -> None:
    """要求排程器結束這份工作；沒在跑時排程器回錯誤，那不是失敗，不說話。"""
    if run("/End", "/TN", task_name).returncode == 0:
        print(f"{task_name}：已要求排程器結束這份工作。")


def _registered_presence_only() -> bool:
    task_name, _script, _extra = bot_task("discord")
    result = _schtasks("/Query", "/TN", task_name, "/XML")
    if result.returncode != 0:
        return False
    try:
        root = ElementTree.fromstring(result.stdout)
        arguments = root.findtext(
            ".//{http://schemas.microsoft.com/windows/2004/02/mit/task}Arguments",
            default="")
        return "--presence-only" in shlex.split(arguments, posix=False)
    except (ElementTree.ParseError, ValueError):
        return False


def _read_profile_config() -> tuple[bytes, dict]:
    raw = GENERATION_CONFIG_FILE.read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    if (not isinstance(data, dict) or not isinstance(data.get("profiles"), dict)
            or not data["profiles"]):
        raise ValueError("generation_config.json 必須包含非空的 profiles 物件。")
    return raw, data


def _uses_current_default(proc, script: Path, cmdline: list[str], *,
                          check_config_age: bool = True) -> bool:
    """只對已核實屬於本專案的行程判斷：它是不是照目前的預設跑。

    兩種問法，嚴格程度不同（2026-12-16 修）：

    * `check_config_age=True`（明確 `--profile NAME`、NAME 就是預設）：使用者點名要
      NAME，所以要能**證明**在跑的行程也是 NAME。行程比 `generation_config.json` 舊的話，
      它載入的可能是編輯前的 `active_profile`，判不出來 → 當作不是。
    * `check_config_age=False`（沒帶 `--profile` 的叫醒）：只擋**明確**指定了別套的行程
      （啟動參數 `--profile X` 或環境變數覆寫成 X，X 不是預設）。設定檔的 mtime 不算——
      任何 `/config set` 都會改寫 `batch_config.json`，`generation_config.json` 也只有人手
      改，拿 mtime 當證據會讓預設叫醒在 bot 跑了一陣子之後就永遠被拒。

    `batch_config.json` 的 mtime 兩種問法都不看：它記的是批次參數，不是用哪一套 profile。
    """
    if script.name == "wake_autostart.py":
        return False
    _, config = _read_profile_config()
    default = config.get("active_profile")
    if not default or default not in config["profiles"]:
        return False
    if check_config_age and GENERATION_CONFIG_FILE.stat().st_mtime > proc.create_time():
        return False
    if script.name == "start_webrunner.py":
        for index, arg in enumerate(cmdline):
            if arg == "--profile":
                return index + 1 < len(cmdline) and cmdline[index + 1] == default
            if arg.startswith("--profile="):
                return arg.partition("=")[2] == default
    env = proc.environ()
    if not env:
        return False
    override = env.get(GENERATION_PROFILE_ENV, "").strip()
    return not override or override == default


def _profile_processes(*, allow_default: bool = False,
                       default_wake: bool = False) -> tuple[list[int], bool]:
    """本工作樹的 bot／批次／監督者／叫醒程序中，會擋住這次叫醒的那些 pid，以及掃得完不完整。

    `default_wake=True` 是沒帶 `--profile` 的叫醒（隱含 `allow_default`），兩處放寬：

    * 行程的 profile 只看明確覆寫，不看設定檔 mtime（`_uses_current_default`）。
    * **認不出是誰**的 Python 行程（名稱、命令列讀不到）直接略過，不讓掃描變成不完整。
      理由：排程工作是 `LeastPrivilege`、與叫醒的人同一個帳號，本專案的行程命令列一定
      讀得到；讀不到的是別的帳號、系統或提權的行程，不可能是排程叫起來的監督者。把它們
      算成「判不出來」的話，主機上任何一個無關的提權 Python 都會讓預設叫醒永遠失敗。
      **已經認出是本專案的行程**之後再出錯（讀不到環境變數、工作目錄）仍然算不完整——
      那是我們自己的行程，判不出它用哪一套就保守地拒絕。

    指定別套 profile 與版本選單用嚴格的那一套：任何讀不到的 Python 行程都算不完整。
    """
    try:
        import psutil
    except ImportError:
        return [], False
    allow_default = allow_default or default_wake
    found, complete = _scan_project_processes(lenient=default_wake)
    pids = []
    for pid, script, proc, cmdline in found:
        if _is_presence_only_bot(script, cmdline):
            continue
        if allow_default:
            try:
                if _uses_current_default(proc, script, cmdline,
                                         check_config_age=not default_wake):
                    continue
            except psutil.NoSuchProcess:
                continue
            except (psutil.AccessDenied, OSError, ValueError):
                # 已經認出是本專案的行程，判不出它用哪一套 → 保守地算不完整。
                complete = False
                continue
        pids.append(pid)
    return pids, complete


def _is_presence_only_bot(script: Path, cmdline: list[str]) -> bool:
    """只偵測狀態的 bot（或它的監督者、轉接殼）：不受理 `/run`、不產圖，不擋任何生成設定。

    監督者每次重生都把 `--presence-only` 原樣轉給 bot（`start_discord_bot.py`），`.venv` 的
    轉接殼帶著同一串參數，所以三者的命令列都看得到這個旗標。
    """
    return script.name in _BOT_SCRIPTS and "--presence-only" in cmdline[1:]


def _scan_project_processes(*, lenient: bool = False) -> tuple[list[tuple], bool]:
    """本工作樹的 bot／批次／監督者／叫醒程序：`([(pid, 腳本路徑, proc, cmdline), …], 掃描完整嗎)`。

    `lenient=True`：認不出是誰的 Python 行程（名稱、命令列讀不到）略過，不讓掃描變成
    不完整——理由見 `_profile_processes`。已經認出是本專案的行程之後再出錯仍然算不完整。

    兩個呼叫端：`_profile_processes`（判斷能不能叫醒、能不能換 profile）與 `--stop`
    （`_processes_to_stop`，掃到的會被強制終止）。所以自己這個行程、以及自己的 `.venv`
    轉接殼一定要排除。
    """
    try:
        import psutil
    except ImportError:
        return [], False
    found = []
    complete = True
    targets = {path.resolve() for path in _PROFILE_PROCESS_PATHS}
    try:
        for proc in psutil.process_iter(attrs=["pid", "name"]):
            if proc.info.get("pid") == os.getpid():
                continue
            verdict = _identify_project_process(proc, targets, psutil)
            if verdict is _UNREADABLE_OURS or (verdict is _UNIDENTIFIABLE and not lenient):
                complete = False
            elif isinstance(verdict, tuple):
                found.append(verdict)
    except (psutil.Error, OSError):
        return found, False
    return found, complete


# `_identify_project_process` 的兩種「判不出來」：還認不出是誰（寬鬆掃描可以略過），
# 以及已經認出是本專案、卻讀不完它的資料（一律算掃描不完整）。
_UNIDENTIFIABLE = object()
_UNREADABLE_OURS = object()


def _identify_project_process(proc, targets: set[Path], psutil):
    """一個行程是不是這個工作樹的目標腳本。

    回 `(pid, 腳本路徑, proc, cmdline)`＝是；None＝不是（或已經結束）；`_UNIDENTIFIABLE`／
    `_UNREADABLE_OURS`＝判不出來，由呼叫端決定算不算掃描不完整。結果一律走回傳值，
    不在這裡吞掉（`test_exception_handlers` 的列舉規則）。
    """
    ours = False                      # 命令列已經指向本專案的腳本或模組了嗎
    try:
        name = proc.info.get("name")
        if name is None:
            return _UNIDENTIFIABLE
        if not looks_like_python_process(name):
            return None
        cmdline = proc.cmdline()
        if not cmdline:
            return _UNIDENTIFIABLE
        if cmdline_runs_script(cmdline, tuple(path.name for path in targets)):
            ours = True
            script = Path(python_script_argument(cmdline).strip('"'))
            if not script.is_absolute():
                script = Path(proc.cwd()) / script
        else:
            module = _python_module_argument(cmdline)
            known_modules = {path.stem for path in targets}
            known_modules.update(".".join(path.relative_to(REPO_ROOT).with_suffix("").parts)
                                 for path in targets if path.is_relative_to(REPO_ROOT))
            if module not in known_modules:
                return None
            ours = True
            script = Path(proc.cwd()).joinpath(*module.split(".")).with_suffix(".py")
            if script.resolve() not in targets and not script.is_file():
                return _UNREADABLE_OURS
        script = script.resolve()
        if proc.info["pid"] == os.getppid() and script == Path(__file__).resolve():
            return None                       # 自己的 `.venv` 轉接殼
        return (proc.info["pid"], script, proc, cmdline) if script in targets else None
    except psutil.NoSuchProcess:
        return None
    except (psutil.AccessDenied, OSError, ValueError):
        # 還沒認出是本專案的行程就讀不到 → 寬鬆掃描時不是我們的（見 `_profile_processes`）。
        return _UNREADABLE_OURS if ours else _UNIDENTIFIABLE


def _python_module_argument(cmdline: list[str]) -> str | None:
    index = 1
    while index < len(cmdline):
        argument = cmdline[index]
        if not isinstance(argument, str) or not argument.startswith("-") or argument == "-":
            return None
        if argument in {"-X", "-W", "--check-hash-based-pycs"}:
            index += 2
            continue
        if not argument.startswith("--"):
            for offset, flag in enumerate(argument[1:], 2):
                if flag == "c":
                    return None
                if flag == "m":
                    return argument[offset:] or (cmdline[index + 1] if index + 1 < len(cmdline) else None)
                if flag in "XW":
                    break
        index += 1
    return None


# The scripts that make up a bot's chain of processes: the bot itself, its per-platform
# supervisor, and `start_platforms.py`, which starts every platform's supervisor.
_BOT_SCRIPTS = ("start_platforms.py", "start_discord_bot.py", "discord_bot.py")
# How many levels to climb from the bot: bot → `.venv` shim → supervisor → shim →
# `start_platforms.py` → shim.
_BOT_LINEAGE_DEPTH = 6
# A parent may not be born after its child (Windows keeps a stale ppid after the parent exits,
# and the PID may have been reused).
_LINEAGE_BIRTH_SLACK_SEC = 1.0


def _require_compatible_profile(*, allow_default: bool, default_wake: bool = False,
                                batch_only_profile: tuple[str, dict] | None = None) -> None:
    """Raise `RuntimeError` if a project process would block this wake.

    `batch_only_profile=(NAME, config)`: wake only the batch, on a non-default NAME. Then a
    running bot does not necessarily block: when the batch-supervising bot's publication
    positively confirms NAME, that bot, its shims and the supervisors above it are let through.
    Every other project process (the batch, another platform's bot) still blocks, and so does an
    incomplete scan.
    """
    # A running supervisor may still be on the profile it was given last time. The default
    # alone cannot prove they use the same one.
    pids, complete = _profile_processes(allow_default=allow_default, default_wake=default_wake)
    if not pids and complete:
        return
    if batch_only_profile is not None and complete:
        name, config = batch_only_profile
        lineage = _confirmed_bot_lineage(name, config)
        unexplained = sorted(set(pids) - lineage)
        if not unexplained:
            print(f"執行中的 bot 也使用生成 profile {name}，只叫醒批次。")
            return
        raise RuntimeError("除了監督批次、使用同一套設定的 bot 之外，還有本專案行程在執行"
                           f"（pid {_pid_text(unexplained)}；其他平台的行程也算）。"
                           "先停止它們再叫醒批次。")
    raise RuntimeError("已有專案行程在使用其他設定，或無法確認行程狀態。"
                       "要沿用現有 bot 的生成設定請用 /run，"
                       "要換設定請先用 py -3 wake_autostart.py --stop 全部停止。")


def _batch_identity(name: str, config: dict) -> str:
    """The generation identity this wake's batch supervisor will compute (the same recipe as
    `start_webrunner.main` without `--models-json`)."""
    from axiomatic._batch_config import load_batch_config
    from axiomatic._generation_config import parse_generation_profile
    profile = parse_generation_profile(config, GENERATION_CONFIG_FILE.parent, profile=name)
    return profile.identity(profile.resolve_models(load_batch_config()["model_candidates"]))


def _confirmed_bot_lineage(name: str, config: dict) -> set[int]:
    """When "the running batch-supervising bot is on NAME" can be positively confirmed, return
    the pids of that bot and the chain of supervisors above it.

    Raises `RuntimeError` naming the check that failed. All of these must hold:

    * the bot's publication can be read, its recorded pid is alive and the creation time
      matches (`read_bot_generation`);
    * the published profile is NAME, **and** the override the bot inherited at startup is NAME
      too — the latter means its supervisor's environment is NAME, so the bot it respawns next
      is on NAME as well (a bot with no override whose default merely happens to be NAME would
      switch profile after a respawn once the default changes);
    * the published identity equals the one this batch will compute (same settings, same model
      list). Otherwise the bot would treat this batch as "other settings" and refuse to adopt it.
    """
    published, problem = read_bot_generation()
    if published is None:
        raise RuntimeError(f"bot 已在執行，但無法確認它的生成設定：{problem}。"
                           "要沿用 bot 的設定請用 /run，"
                           "要換設定請先用 py -3 wake_autostart.py --stop 全部停止。")
    if published["profile"] != name or published.get("override") != name:
        raise RuntimeError(f"執行中的 bot 使用的生成設定不是 {name}。"
                           "要沿用 bot 的設定請用 /run，"
                           "要換設定請先用 py -3 wake_autostart.py --stop 全部停止。")
    try:
        expected = _batch_identity(name, config)
    except (OSError, ValueError) as error:
        raise RuntimeError(f"無法算出這次批次的生成設定：{error}") from error
    if published["identity"] != expected:
        raise RuntimeError(f"執行中的 bot 載入的 {name} 與現在的設定（或模型清單）不同。"
                           "重新啟動 bot，或用 bot 的 /run。")
    return _bot_process_lineage(published["pid"])


def _bot_process_lineage(pid: int) -> set[int]:
    """`pid` (the publishing bot) plus the consecutive ancestors that run the bot, its
    supervisor or `start_platforms.py`.

    Only walks edges where the parent was born before the child, and stops at the first step it
    cannot read — a process left out is treated by the caller as an unexplained project process
    and blocks, so stopping early only makes it more conservative.
    """
    lineage = {pid}
    try:
        import psutil
    except ImportError:
        return lineage
    try:
        child = psutil.Process(pid)
        for _depth in range(_BOT_LINEAGE_DEPTH):
            parent = child.parent()
            if parent is None:
                break
            cmdline = parent.cmdline()
            if not (cmdline and looks_like_python_process(parent.name())
                    and cmdline_runs_script(cmdline, _BOT_SCRIPTS)):
                break
            if parent.create_time() > child.create_time() + _LINEAGE_BIRTH_SLACK_SEC:
                break
            lineage.add(parent.pid)
            child = parent
    except (psutil.Error, OSError, ValueError):
        pass                    # stop here; the caller blocks any ancestor left out
    return lineage


def _prepare_profile(name: str, targets: list[str]) -> list[str]:
    """驗證 NAME，替這次要叫醒的每一筆工作的監督者各寫一個一次性選擇檔，回寫了哪些工作。

    **不改 `generation_config.json`**：`active_profile` 是持久的預設值，`--profile` 只管
    這一次叫醒起來的行程。排程器的 `/Run` 不轉送環境變數與參數，所以選擇經由磁碟交給
    監督者（`_supervisor.write_generation_selection`）；監督者啟動時讀掉、刪掉，放進自己
    的環境變數，整個生命週期的子孫都繼承它。bot 的監督者一個平台一支，所以一個平台一份。

    NAME 就是預設時什麼都不寫，只把殘留的選擇清掉——跟沒有指定一樣。
    """
    _raw, data = _read_profile_config()
    if name not in data["profiles"]:
        raise ValueError(f"找不到 profile {name!r}；請用 --list-profiles 查看名稱。")
    from axiomatic._generation_config import parse_generation_profile
    parse_generation_profile(data, GENERATION_CONFIG_FILE.parent, profile=name)
    default = data.get("active_profile")
    batch_only = targets == [BATCH_TASK[0]] and name != default
    _require_compatible_profile(
        allow_default=name == default,
        batch_only_profile=(name, data) if batch_only else None)
    if default == name:
        _discard_selections(targets)
        print(f"生成 profile {name} 就是預設，照預設啟動。")
        return []
    for task_name in targets:
        if _schtasks("/Query", "/TN", task_name).returncode != 0:
            raise RuntimeError("要叫醒的工作尚未註冊或無法查詢，沒有指定生成設定。")
    written: list[str] = []
    try:
        for task_name in targets:
            key, platform = selection_target(task_name)
            # An old carryover record belongs to a supervisor chain that is gone; the new one is
            # written by the supervisor when it reads the selection.
            discard_generation_carryover(key, platform=platform)
            write_generation_selection(key, name, platform=platform)
            written.append(task_name)
    except OSError:
        _discard_selections(written)
        raise
    print(f"這次叫醒的行程使用生成 profile {name}（監督者本身在這次開機裡被重新啟動也沿用）；"
          f"之後沒有指定 --profile 的叫醒、登入與重新開機照預設 {default} 啟動。")
    return written


def _interactive() -> bool:
    """有人在終端機前面：stdin 與 stdout 都是主控台。

    排程器、bot 的主機指令、管線、`pythonw` 都不是——那些情境絕不能停下來等輸入，
    否則叫醒就卡死在一個沒有人會回答的提示上。
    """
    try:
        return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def _ask_profile() -> str | None:
    """直接執行、沒有 `--profile` 時讓人選這次叫醒的生成 profile。

    回傳選到的名字，交給 `_prepare_profile` 照 `--profile` 的路走（驗證、只管這一次）。
    回傳 None ＝ 不顯示選單、照預設：設定讀不到、只有一套、或本專案已有行程在跑——
    那時選別套也只會被 `_prepare_profile` 拒絕，先問再拒只是白問一次。
    Enter 選預設；EOF／Ctrl+C 往上拋，由呼叫端當作取消。
    """
    try:
        _raw, config = _read_profile_config()
    except (OSError, ValueError) as error:
        print(f"讀不到生成設定（{error}），不顯示版本選單，照預設啟動。", file=sys.stderr)
        return None
    names = list(config["profiles"])
    default = config.get("active_profile")
    if len(names) < 2:
        return None
    pids, complete = _profile_processes()
    if pids or not complete:
        print("本專案的 bot、批次或監督者已在執行（或無法確認行程狀態），不顯示版本選單。")
        return None
    print("這次叫醒要用哪一套生成 profile？（直接按 Enter 用預設）")
    for number, name in enumerate(names, 1):
        print(f"  {number}) {name}{'（預設）' if name == default else ''}")
    while True:
        answer = input(f"編號或名稱 [{default}]：").strip()
        if not answer:
            return default if default in names else None
        if answer in names:
            return answer
        if answer.isdecimal() and 1 <= int(answer) <= len(names):
            return names[int(answer) - 1]
        print(f"沒有 {answer!r} 這個選項。", file=sys.stderr)


def _psutil_available() -> bool:
    try:
        import psutil  # noqa: F401
    except ImportError:
        return False
    return True


# 沒有 psutil 時掃描只能回「不完整」，叫醒被當成「已有行程在用別套設定，或無法確認」而拒絕——
# `py -3` 指到另一個沒裝相依套件的直譯器時，什麼行程都沒在跑，訊息卻叫人先全部停止。
# 真正的原因是直譯器，所以在動手之前直接講出來。
_PSUTIL_MISSING = ("這個直譯器（{exe}）沒有安裝 psutil，無法確認本專案有哪些行程在執行，"
                   "所以沒有叫醒、也沒有結束任何工作。請執行 \"{exe}\" -m pip install -r "
                   "requirements.txt，或改用 .venv\\Scripts\\python.exe 執行這支腳本。")


def _recognised(targets: list[str]) -> list[str]:
    """排程器裡可能有手動建立或舊式命名、認不出平台的工作：略過並講出來，不讓整次叫醒當掉。"""
    recognised = []
    for task_name in targets:
        try:
            task_script(task_name)
        except ValueError:
            print(f"略過認不出平台的工作：{task_name}", file=sys.stderr)
            continue
        recognised.append(task_name)
    return recognised


def _discard_selections(targets: list[str]) -> None:
    """Clear the selection files and carryover records of these tasks' supervisors
    (best-effort; a failure only prints a line).

    A selection file expires on its own; a carryover record only expires with the boot or the
    logon session — left in place, a supervisor relaunched in this sign-in would still reuse it,
    so that failure is said out loud.
    """
    for task_name in targets:
        key, platform = selection_target(task_name)
        try:
            discard_generation_selection(key, platform=platform)
        except OSError as error:
            print(f"{task_name}：舊的生成設定選擇刪不掉（{error!r}），"
                  f"{GENERATION_SELECTION_TTL_SEC:.0f} 秒後會自動失效。", file=sys.stderr)
        try:
            discard_generation_carryover(key, platform=platform)
        except OSError as error:
            print(f"{task_name}：舊的生成設定沿用紀錄刪不掉（{error!r}），"
                  "重新開機或重新登入之後才會失效。", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="直接叫醒工作排程器裡的監督者（預設全部叫醒）。")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--bot-only", action="store_true",
                       help="只叫醒平台的監督者（每個平台一支）")
    scope.add_argument("--batch-only", action="store_true",
                       help="只叫醒批次的監督者（會開始產圖）")
    parser.add_argument("--presence-only", action="store_true",
                        help="discord 平台的 bot 是已註冊為只偵測與更新狀態的那一份；"
                             "其餘工作照常叫醒（批次照常產圖，配 --bot-only 就不叫醒批次）")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--profile", metavar="NAME",
                           help="這次叫醒的行程改用生成 profile NAME（不改預設；"
                                "之後沒有指定的啟動照預設）")
    selection.add_argument("--list-profiles", action="store_true",
                           help="列出生成 profile 並標出預設，不啟動工作")
    selection.add_argument("--stop", action="store_true",
                           help="結束本專案目前所有的 bot、批次與監督者，不叫醒任何工作"
                                "（可配 --bot-only／--batch-only 只停一側）")
    args = parser.parse_args(argv or [])
    if args.presence_only and args.batch_only:
        parser.error("--presence-only 說明的是 discord 平台的 bot，不能搭配 --batch-only")

    if args.list_profiles:
        try:
            _raw, config = _read_profile_config()
            for name in config["profiles"]:
                default = name == config.get("active_profile")
                print(f"* {name}（預設）" if default else f"  {name}")
            return 0
        except (OSError, ValueError) as error:
            print(f"無法讀取生成設定：{error}", file=sys.stderr)
            return 1
    if os.name != "nt":
        print("這支腳本只支援 Windows 工作排程器。", file=sys.stderr)
        return 1

    which = (["bot"] if args.bot_only
             else ["batch"] if args.batch_only
             else ["bot", "batch"])
    targets = _recognised(_wanted_task_names(which))
    if args.stop:
        # 停的是行程，不是排程器裡的工作：一筆工作都沒有也照樣掃、照樣停。
        if not _psutil_available():
            print(_PSUTIL_MISSING.format(exe=sys.executable), file=sys.stderr)
            return 1
        return stop(which, targets)
    if not targets:
        print("`\\Axiomatic\\` 底下沒有符合的工作。先執行 "
              "py -3 install_autostart.py --install", file=sys.stderr)
        return 1
    presence_task = bot_task("discord")[0] if args.presence_only else None
    # 只偵測狀態的 bot 不產圖：生成設定只交給這次叫醒的其他工作。
    generating = [task_name for task_name in targets if task_name != presence_task]
    # 要產圖的叫醒得掃行程；只叫醒只偵測狀態的 bot 不用（`wake` 自己的探測缺 psutil 時不擋）。
    if generating and not _psutil_available():
        print(_PSUTIL_MISSING.format(exe=sys.executable), file=sys.stderr)
        return 1
    if args.presence_only and (presence_task not in targets
                               or not _registered_presence_only()):
        print("discord 的 bot 尚未註冊為只偵測狀態模式，或無法確認設定。請先執行 "
              "py -3 install_autostart.py --install --presence-only。", file=sys.stderr)
        return 1
    if args.profile is not None and not generating:
        print("只偵測狀態的 bot 不產圖，--profile 沒有作用；要產圖請拿掉 --bot-only。",
              file=sys.stderr)
        return 1
    selected: list[str] = []
    profile = args.profile
    # 直接執行（有人在終端機前、沒帶 --profile）→ 問一次。這次沒有要產圖的就不問。
    if profile is None and generating and _interactive():
        try:
            profile = _ask_profile()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消，沒有叫醒任何工作。", file=sys.stderr)
            return 1
    try:
        if profile is not None:
            selected = _prepare_profile(profile, generating)
        else:
            if generating:
                _require_compatible_profile(allow_default=True, default_wake=True)
            # 沒有指定 → 這次照預設。先前某次叫醒失敗留下、還沒過期的選擇不得冒出來。
            _discard_selections(generating)
        _discard_selections([task_name for task_name in targets if task_name not in generating])
    except (OSError, ValueError, RuntimeError) as error:
        print(f"無法指定生成設定：{error}", file=sys.stderr)
        return 1
    rc = 0
    for task_name in targets:
        result = wake(task_name)
        if result != 0 and task_name in selected:
            # 排程器沒接受（或工作不見了）：監督者不會起來讀它，留著只會讓下一次啟動撿到。
            _discard_selections([task_name])
        rc |= result
    return rc

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
