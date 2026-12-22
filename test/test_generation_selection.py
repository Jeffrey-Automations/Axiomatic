"""這一次叫醒用哪一套生成設定。

`generation_config.json` 的 `active_profile` 是**持久的預設值**。`wake_autostart.py
--profile NAME` 只讓那一次叫醒起來的監督者與它們整個生命週期的子孫用 NAME：子行程重生、
瀏覽器週期重啟、bot 自己 spawn 的批次都一樣；之後沒有指定的啟動（不帶旗標的叫醒、登入
觸發、重新開機）回到預設。

排程器的 `/Run` 不轉送環境變數與參數，所以選擇經由磁碟交棒：叫醒端每支監督者各寫一個
一次性選擇檔（`_supervisor.write_generation_selection`），監督者拿到單一實例鎖之後讀掉、
刪掉，放進自己的 `os.environ`（`apply_generation_selection`），`stream_child` 每次 spawn
都從那裡複製。產圖兩端（`_generation_config`）讀同一個環境變數。bot 的監督者一個平台
一支，所以 bot 那一份是一個平台一個檔。

這裡釘的是交棒的每一段：環境變數真的蓋過 `active_profile`、重讀比對的是同一套、選擇檔
只認自己那一支（含平台）而且有時效、每支啟動器各吃各的、變數真的進到子行程而且撐過重生、
沒有選擇時呼叫端環境裡的值不會被沿用。

啟動器一律在行程內跑 `main()`，`stream_child` 換成會丟例外的替身（與 `test_supervisor`
同一個理由：真的 spawn 出 webrunner 會 nuclear sweep 掉正式批次的瀏覽器）。選擇檔一律導到
`tmp_path`。
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import _generation_config as gc  # noqa: E402
import _platform_runtime as pr  # noqa: E402
from axiomatic import _supervisor as sup  # noqa: E402  啟動器 import 的就是這一個模組物件

ENV = sup.GENERATION_PROFILE_ENV


def _clear_env(monkeypatch):
    """把覆寫值拿掉，**而且測試結束時一定還原**。

    只寫 `monkeypatch.delenv(ENV, raising=False)` 不夠：變數本來就不在的話 monkeypatch
    什麼都不記，之後被測程式（`apply_generation_selection`）自己設進去的值就會漏到下一支
    測試，後面的 `test_generation_config` 會整批載入成另一套。先 `setenv` 讓它記下原狀，
    再刪。"""
    monkeypatch.setenv(ENV, "placeholder")
    monkeypatch.delenv(ENV)


# ---- 產圖端：環境變數蓋過 `active_profile` -----------------------------------

def _config(tmp_path, *, active="v5", v4_steps=28):
    path = tmp_path / "generation_config.json"
    path.write_text(json.dumps({"active_profile": active, "profiles": {
        "v5": {"settings": {"steps": 23}},
        "v4_5": {"settings": {"steps": v4_steps},
                 "todo": {"prompt": "todo_prompt_v4_5.md"}},
    }}), encoding="utf-8")
    return path


def test_both_ends_name_the_same_environment_variable():
    """兩邊刻意不互相 import（見 `_generation_config.PROFILE_OVERRIDE_ENV` 的註解），
    所以名字只能靠這支釘住：改了一邊，監督者設的變數就沒有人讀，安靜地全部跑預設。"""
    assert sup.GENERATION_PROFILE_ENV == gc.PROFILE_OVERRIDE_ENV


def test_the_override_replaces_active_profile(tmp_path, monkeypatch):
    path = _config(tmp_path)
    _clear_env(monkeypatch)
    assert gc.load_generation_profile(path).name == "v5"
    monkeypatch.setenv(ENV, " v4_5 ")
    profile = gc.load_generation_profile(path)
    assert profile.name == "v4_5"
    assert profile.settings.steps == 28
    assert profile.todo.prompt == tmp_path / "todo_prompt_v4_5.md"


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_override_means_the_default(tmp_path, monkeypatch, blank):
    monkeypatch.setenv(ENV, blank)
    assert gc.load_generation_profile(_config(tmp_path)).name == "v5"


def test_an_unknown_override_is_an_error_not_a_silent_default(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, "absent")
    with pytest.raises(ValueError, match="selected profile"):
        gc.load_generation_profile(_config(tmp_path))


def test_an_explicit_profile_beats_the_environment(tmp_path, monkeypatch):
    """`wake_autostart` 驗證的是 NAME 本身，不是呼叫端殼裡剛好帶著的值。"""
    monkeypatch.setenv(ENV, "v5")
    assert gc.load_generation_profile(_config(tmp_path), profile="v4_5").name == "v4_5"


def test_the_default_is_still_validated_under_an_override(tmp_path, monkeypatch):
    """預設是之後每一次沒有指定的啟動要用的；壞掉要現在講，不是等下一次開機。"""
    monkeypatch.setenv(ENV, "v4_5")
    with pytest.raises(ValueError, match="active_profile"):
        gc.load_generation_profile(_config(tmp_path, active="absent"))


def test_the_override_on_a_missing_config_only_accepts_legacy(tmp_path, monkeypatch):
    absent = tmp_path / "absent.json"
    monkeypatch.setenv(ENV, "legacy")
    assert gc.load_generation_profile(absent).name == "legacy"
    monkeypatch.setenv(ENV, "v4_5")
    with pytest.raises(ValueError, match="selected profile"):
        gc.load_generation_profile(absent)


def _pinned_reload(monkeypatch, path, override):
    """讓 `require_current_profile` 重讀暫存設定檔，行程啟動時的覆寫值是 `override`。"""
    real = gc.load_generation_profile
    monkeypatch.setattr(gc, "STARTUP_PROFILE_OVERRIDE", override)
    monkeypatch.setattr(gc, "load_generation_profile",
                        lambda _path=None, **kwargs: real(path, **kwargs))
    return real(path, profile=override)


def test_a_process_started_on_an_override_does_not_see_a_change(tmp_path, monkeypatch):
    """同一套比同一套：用 `--profile` 叫醒的行程重讀時不得被「預設是另一套」誤判成變更
    ——那會讓 bot 拒絕動佇列、批次在第一個角色就停下來。"""
    path = _config(tmp_path)
    _clear_env(monkeypatch)         # 重讀時環境裡有沒有都不影響
    running = _pinned_reload(monkeypatch, path, "v4_5")
    gc.require_current_profile(running)
    _config(tmp_path, active="v4_5")               # 預設改了：不是這個行程的事
    gc.require_current_profile(running)
    _config(tmp_path, v4_steps=31)                 # 它自己那一套被改了：要停
    with pytest.raises(gc.GenerationProfileChanged, match="changed"):
        gc.require_current_profile(running)


def test_a_process_on_the_default_still_sees_the_default_change(tmp_path, monkeypatch):
    """沒有覆寫的行程照舊：預設被改＝它正在用的那一套變了，要停下來重啟。"""
    path = _config(tmp_path)
    _clear_env(monkeypatch)
    running = _pinned_reload(monkeypatch, path, None)
    gc.require_current_profile(running)
    _config(tmp_path, active="v4_5")
    with pytest.raises(gc.GenerationProfileChanged, match="changed"):
        gc.require_current_profile(running)


def test_the_bot_hands_its_environment_to_the_batch_it_spawns():
    """bot 自己 spawn 的批次（`/run`、監督者重生、一次性伺服器）要用 bot 那一套：
    靠的是 spawn 的 env 從 `os.environ` 展開（監督者放進去的覆寫值就在那裡），再加上
    `WEBRUNNER_GENERATION_IDENTITY` 讓子行程自己核對。少了展開，子行程會照預設啟動，
    然後因為身分不符而停下來。"""
    tree = ast.parse((REPO_ROOT / "axiomatic" / "discord_bot.py").read_text(encoding="utf-8"))
    envs = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != "env" or not isinstance(keyword.value, ast.Dict):
                continue
            keys = [k.value for k in keyword.value.keys if isinstance(k, ast.Constant)]
            if "WEBRUNNER_GENERATION_IDENTITY" in keys:
                envs.append(keyword.value)
    assert envs, "找不到 bot spawn 批次時帶 WEBRUNNER_GENERATION_IDENTITY 的那個 env"
    for env in envs:
        spreads = [v for k, v in zip(env.keys, env.values) if k is None]
        assert any(ast.unparse(v) == "os.environ" for v in spreads), ast.unparse(env)
        assert "WEBRUNNER_GENERATION_PROFILE" not in [
            k.value for k in env.keys if isinstance(k, ast.Constant)], (
            "bot 不該自己重設覆寫值；繼承它的監督者給的就對了")


# ---- 選擇檔 ---------------------------------------------------------------

@pytest.fixture
def files(tmp_path, monkeypatch):
    bot = tmp_path / ".generation_selection_bot.json"
    batch = tmp_path / ".generation_selection_batch.json"
    monkeypatch.setattr(sup, "BOT_GENERATION_SELECTION_FILE", bot)
    monkeypatch.setattr(sup, "BATCH_GENERATION_SELECTION_FILE", batch)
    _clear_env(monkeypatch)
    return {"discord": tmp_path / ".generation_selection_bot.discord.json",
            "telegram": tmp_path / ".generation_selection_bot.telegram.json",
            "batch": batch}


def test_the_selection_files_are_separate_per_supervisor_and_platform():
    """一支一個：共用的話先起來的那支會把另一支的選擇吃掉，幾支同時起來還會搶同一個檔。
    bot 的監督者一個平台一支，所以平台之間也要分開。"""
    paths = {sup.generation_selection_file("batch"),
             sup.generation_selection_file("bot", "discord"),
             sup.generation_selection_file("bot", "telegram")}
    assert len(paths) == 3
    assert all(path.parent == sup.BOT_GENERATION_SELECTION_FILE.parent for path in paths)


@pytest.mark.parametrize("key, platform", [
    ("dashboard", None),           # 不認得的鍵
    ("bot", None),                 # bot 一定要帶平台
    ("batch", "discord"),          # 批次不分平台
    ("bot", "../escape"),          # 會變成路徑的字串
    ("bot", "Discord"),            # 沒正規化過的名字
    ("bot", ""),
])
def test_an_unknown_key_or_platform_is_refused(key, platform):
    """寫錯的鍵不該安靜地寫到一個沒有人讀的檔，更不能寫到 repo 外面。"""
    with pytest.raises(KeyError):
        sup.generation_selection_file(key, platform)


def test_the_platform_name_shape_matches_the_platform_runtime():
    """`_supervisor` 刻意不 import `_platform_runtime`（批次的 import 閉包），所以平台名字的
    形狀抄了一份；兩份不一樣的話，某個合法平台的監督者會拿不到選擇。"""
    assert sup._PLATFORM_NAME.pattern == pr._VALID_NAME.pattern


def test_a_fresh_selection_is_taken_once_and_removed(files):
    sup.write_generation_selection("bot", "v4_5", platform="discord", now=1000.0)
    assert json.loads(files["discord"].read_text(encoding="utf-8")) == {
        "task": "bot:discord", "profile": "v4_5", "created": 1000.0}
    profile, note = sup.take_generation_selection("bot", platform="discord", now=1010.0)
    assert profile == "v4_5"
    assert "v4_5" in note
    assert not files["discord"].exists(), "讀過要刪掉，否則下一次啟動又會撿到"
    assert sup.take_generation_selection("bot", platform="discord", now=1011.0) == (None, None)


def test_no_selection_file_means_default_and_touches_nothing(files):
    assert sup.take_generation_selection("batch") == (None, None)
    assert not files["batch"].exists()


@pytest.mark.parametrize("age", [sup.GENERATION_SELECTION_TTL_SEC + 1, -60.0])
def test_a_stale_or_future_selection_is_ignored_and_removed(files, age):
    """叫醒失敗、監督者沒起來的話，那個選擇不得在下一次登入或開機時冒出來。"""
    sup.write_generation_selection("batch", "v4_5", now=1000.0)
    profile, note = sup.take_generation_selection("batch", now=1000.0 + age)
    assert profile is None
    assert "過期" in note
    assert not files["batch"].exists()


def test_the_edges_of_the_freshness_window_are_accepted(files):
    for age in (sup.GENERATION_SELECTION_TTL_SEC, -sup._GENERATION_SELECTION_SKEW_SEC):
        sup.write_generation_selection("bot", "v4_5", platform="discord", now=1000.0)
        assert sup.take_generation_selection(
            "bot", platform="discord", now=1000.0 + age)[0] == "v4_5"


@pytest.mark.parametrize("content", [
    "not json",
    json.dumps(["v4_5"]),
    json.dumps({"task": "batch", "profile": "v4_5", "created": 1000.0}),          # 寫給批次的
    json.dumps({"task": "bot:telegram", "profile": "v4_5", "created": 1000.0}),   # 寫給別的平台的
    json.dumps({"task": "bot", "profile": "v4_5", "created": 1000.0}),            # 沒帶平台
    json.dumps({"task": "bot:discord", "profile": "  ", "created": 1000.0}),
    json.dumps({"task": "bot:discord", "profile": 5, "created": 1000.0}),
    json.dumps({"task": "bot:discord", "profile": "v4_5", "created": True}),
    json.dumps({"task": "bot:discord", "profile": "v4_5", "created": "1000"}),
    json.dumps({"task": "bot:discord", "profile": "v4_5"}),
    '{"task": "bot:discord", "profile": "v4_5", "created": NaN}',
])
def test_a_malformed_selection_falls_back_to_the_default_and_is_removed(files, content):
    files["discord"].write_text(content, encoding="utf-8")
    profile, note = sup.take_generation_selection("bot", platform="discord", now=1000.0)
    assert profile is None
    assert "格式不對" in note
    assert not files["discord"].exists()


def test_an_unreadable_selection_falls_back_and_says_it_could_not_be_removed(files):
    """讀不出來（這裡用「同名的是一個目錄」造）→ 預設；連刪都刪不掉也要講。"""
    files["discord"].mkdir()
    profile, note = sup.take_generation_selection("bot", platform="discord", now=1000.0)
    assert profile is None
    assert "讀不出來" in note and "刪不掉" in note


def test_a_fresh_selection_that_cannot_be_removed_is_still_used(files, monkeypatch):
    sup.write_generation_selection("bot", "v4_5", platform="discord", now=1000.0)

    def denied(_key, **_kwargs):
        raise PermissionError("denied")
    monkeypatch.setattr(sup, "discard_generation_selection", denied)
    profile, note = sup.take_generation_selection("bot", platform="discord", now=1001.0)
    assert profile == "v4_5"
    assert "刪不掉" in note


def test_a_failed_write_leaves_no_file_and_no_temp(files, monkeypatch):
    def denied(*_a):
        raise PermissionError("denied")
    monkeypatch.setattr(sup.os, "replace", denied)
    with pytest.raises(PermissionError):
        sup.write_generation_selection("batch", "v4_5")
    assert not files["batch"].exists()
    assert not list(files["batch"].parent.glob(".generation-selection-*.tmp"))


def test_discard_reports_whether_anything_was_there(files):
    assert sup.discard_generation_selection("bot", platform="discord") is False
    sup.write_generation_selection("bot", "v4_5", platform="discord")
    sup.write_generation_selection("bot", "v4_5", platform="telegram")
    assert sup.discard_generation_selection("bot", platform="discord") is True
    assert not files["discord"].exists()
    assert files["telegram"].exists(), "只刪這個平台的那一份"


class _Log:
    def __init__(self):
        self.lines = []

    def write(self, line):
        self.lines.append(line)


def test_apply_puts_a_fresh_selection_into_the_environment(files, monkeypatch, capsys):
    sup.write_generation_selection("batch", "v4_5")
    log = _Log()
    assert sup.apply_generation_selection("batch", log) == "v4_5"
    assert os.environ[ENV] == "v4_5"
    assert any("v4_5" in line for line in log.lines), "記錄檔要看得出這次用了哪一套"
    capsys.readouterr()


def test_apply_without_a_selection_drops_an_inherited_override(files, monkeypatch, capsys):
    """沒有選擇＝預設，**不管**是誰、從哪個殼把監督者點起來。"""
    monkeypatch.setenv(ENV, "v4_5")
    log = _Log()
    assert sup.apply_generation_selection("bot", log, platform="discord") is None
    assert ENV not in os.environ
    assert any(ENV in line for line in log.lines), "丟掉呼叫端的值要講一聲"
    capsys.readouterr()


def test_apply_without_anything_is_silent(files, capsys):
    log = _Log()
    assert sup.apply_generation_selection("bot", log, platform="discord") is None
    assert ENV not in os.environ
    assert log.lines == []
    assert capsys.readouterr().out == ""


def test_stream_child_hands_the_override_to_a_real_child(files, monkeypatch, tmp_path):
    """端到端：監督者放進 `os.environ` 的值真的出現在子行程裡（`stream_child` 每次 spawn
    都從 `os.environ` 複製環境）。子行程只印一行，不碰任何專案檔案。"""
    monkeypatch.setenv(ENV, "v4_5")
    log_path = tmp_path / "child.log"
    with log_path.open("w", encoding="utf-8") as log:
        rc = sup.stream_child(
            [sys.executable, "-c",
             f"import os; print('PROFILE=' + str(os.environ.get({ENV!r})))"],
            log, cwd=str(tmp_path))
    assert rc == 0
    assert "PROFILE=v4_5" in log_path.read_text(encoding="utf-8")


def test_real_child_uses_parent_models_despite_disk_change(files, tmp_path):
    """子行程拿父行程交下來的模型清單，不再自己讀可能已經改過的 `batch_config.json`。

    這裡用**這個 checkout 的預設 profile**（沒有覆寫變數）：子行程從 repo 根目錄讀生成設定，
    而散布版的 repo 裡不一定有 `generation_config.json`。"""
    profile = gc.load_generation_profile()
    models = ("Pinned A", "Pinned B")
    env = {gc.MODELS_ENV: json.dumps(models),
           "WEBRUNNER_GENERATION_IDENTITY": profile.identity(models)}
    script = (
        f"import sys; sys.path.insert(0, {str(REPO_ROOT / 'axiomatic')!r}); "
        "import _webrunner_shared as ws; "
        "ws.require_expected_profile(ws.GENERATION_IDENTITY); "
        f"assert ws.GENERATION_MODELS == {models!r}"
    )
    assert sup.stream_child([sys.executable, "-c", script], None,
                            extra_env=env, cwd=str(tmp_path)) == 0


# ---- 啟動器 -----------------------------------------------------------------

def _load_launcher(name):
    path = REPO_ROOT / name
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Lock:
    degraded = False

    def release(self):
        pass


class _Clock:
    """假時間：只有 `sleep` 會讓它前進，退避不會真的睡。"""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _Stop(Exception):
    """假子行程的上限：丟例外拆掉監督迴圈（回 rc 的話 bot 那支會一直重生）。"""


class _Slot:
    def acquire(self, *_a, **_k):
        return True

    def release(self, *_a, **_k):
        pass


def _launcher(name, tmp_path, monkeypatch, rounds=2, platform="discord"):
    """在替身上架好 `name` 那支啟動器，回 `(module, 每一輪子行程看到的覆寫值)`。

    假的 `stream_child` 記下**當下** `os.environ` 裡的覆寫值（真的 `stream_child` 就是從
    那裡複製環境，上面那支端到端測試釘住了這一段），第一輪回 rc=1 讓監督者重生，
    跑滿 `rounds` 輪就丟 `_Stop`。bot 那支服務哪個平台由 `platform` 決定。"""
    module = _load_launcher(name)
    monkeypatch.setattr(module, "LOCK_FILE", tmp_path / f"{name}.lock")
    monkeypatch.setattr(module, "WEBRUNNER_LOG" if "webrunner" in name else "BOT_LOG",
                        tmp_path / f"{name}.log")
    monkeypatch.setattr(module, "acquire_single_instance_lock", lambda _path: _Lock())
    monkeypatch.setattr(module, "time", _Clock())
    monkeypatch.setattr(sys, "argv", [name])
    if "webrunner" in name:
        # 批次監督者啟動時會載入一次生成設定（`load_generation_profile`），而散布版的 repo
        # 不帶 `generation_config.json`；改讀 `tmp_path` 裡那份，讓 v5／v4_5 兩套都在。
        # 匯入時會照環境變數載入一次預設 profile，先把覆寫值拿掉再匯入。
        override = os.environ.pop(ENV, None)
        try:
            import axiomatic._generation_config as launcher_gc
        finally:
            if override is not None:
                os.environ[ENV] = override
        config = _config(tmp_path)
        real_load = launcher_gc.load_generation_profile
        monkeypatch.setattr(launcher_gc, "load_generation_profile",
                            lambda _path=None, **kw: real_load(config, **kw))
        monkeypatch.setattr(module, "_chrome_slot", _Slot())
        monkeypatch.setattr(module, "_live_webrunner_pid", lambda: (None, True))
        monkeypatch.setattr(module, "_save_pid", lambda _pid: None)
        monkeypatch.setattr(module, "_clear_pid_if_ours", lambda _pid: None)
        monkeypatch.setattr(module, "_network_is_up", lambda: True)
        # 放棄門檻寫死得比測試的輪數高，不跟著正式設定檔走。
        monkeypatch.setattr(module, "load_bot_config", lambda: {
            "log_retention_days": 0.0, "webrunner_supervisor": {
            "respawn_backoff_min_sec": 5, "respawn_backoff_max_sec": 300,
            "healthy_threshold_sec": 60, "rapid_fail_threshold_sec": 30,
            "rapid_fail_giveup_count": 99, "zero_progress_giveup_count": 99}})
    else:
        monkeypatch.setattr(module, "PLATFORM", platform)
        # 平台的狀態目錄不建在 repo 裡（鎖檔與記錄檔都已經導到 tmp_path）。
        monkeypatch.setattr(module._platform_runtime, "ensure_state_dir",
                            lambda *_a, **_k: tmp_path)
    seen = []

    def child(_cmd, _log, **_kwargs):
        seen.append(os.environ.get(ENV))
        if len(seen) >= rounds:
            raise _Stop
        return 1
    monkeypatch.setattr(module, "stream_child", child)
    return module, seen


# (啟動器, 它讀的選擇檔, 不該被它碰到的另外幾份)
_LAUNCHERS = [
    ("start_discord_bot.py", "discord", ("telegram", "batch")),
    ("start_webrunner.py", "batch", ("discord", "telegram")),
]


def test_launcher_pins_preflight_profile_and_models_across_restarts(files, tmp_path, monkeypatch):
    sup.write_generation_selection("batch", "v4_5")
    module, _ = _launcher("start_webrunner.py", tmp_path, monkeypatch)
    profile = gc.load_generation_profile(_config(tmp_path), profile="v5")
    models = ("Original model", "Backup model")
    monkeypatch.setattr(sys, "argv", ["start_webrunner.py", *profile.launcher_args(models)])
    seen = []

    def child(_cmd, _log, **kwargs):
        env = kwargs["extra_env"]
        resolved = profile.resolve_models(["Disk changed"], env[gc.MODELS_ENV])
        assert env["WEBRUNNER_GENERATION_IDENTITY"] == profile.identity(models)
        seen.append((os.environ[ENV], resolved))
        return 1 if len(seen) == 1 else 0

    monkeypatch.setattr(module, "stream_child", child)
    assert module.main() == 0
    assert seen == [("v5", models)] * 2
    assert not files["batch"].exists()


def _write(target, profile):
    if target == "batch":
        sup.write_generation_selection("batch", profile)
    else:
        sup.write_generation_selection("bot", profile, platform=target)


@pytest.mark.parametrize("name, own, others", _LAUNCHERS)
def test_each_launcher_takes_only_its_own_selection(name, own, others, files, tmp_path,
                                                    monkeypatch, capsys):
    _write(own, "v4_5")
    for other in others:
        _write(other, "other")
    module, seen = _launcher(name, tmp_path, monkeypatch, rounds=1)
    assert module.GENERATION_SELECTION_KEY == ("batch" if own == "batch" else "bot")
    with pytest.raises(_Stop):
        module.main()
    assert seen == ["v4_5"]
    assert not files[own].exists(), "自己的選擇讀過就要刪"
    for other in others:
        assert files[other].exists(), f"{other} 的選擇不得被吃掉"
    capsys.readouterr()


def test_a_bot_supervisor_reads_the_selection_of_the_platform_it_serves(
        files, tmp_path, monkeypatch, capsys):
    """一個平台一支 bot 監督者：telegram 那支只讀 telegram 那一份。"""
    _write("discord", "other")
    _write("telegram", "v4_5")
    module, seen = _launcher("start_discord_bot.py", tmp_path, monkeypatch, rounds=1,
                             platform="telegram")
    with pytest.raises(_Stop):
        module.main()
    assert seen == ["v4_5"]
    assert not files["telegram"].exists()
    assert files["discord"].exists()
    capsys.readouterr()


@pytest.mark.parametrize("name, own, _others", _LAUNCHERS)
def test_the_selection_survives_a_child_restart(name, own, _others, files, tmp_path,
                                                monkeypatch, capsys):
    """只在啟動時讀一次，之後每一輪重生的子行程都拿到同一套——選擇檔第一輪就刪掉了，
    所以「每輪重讀」的寫法第二輪會變回預設。"""
    _write(own, "v4_5")
    module, seen = _launcher(name, tmp_path, monkeypatch, rounds=3)
    with pytest.raises(_Stop):
        module.main()
    assert seen == ["v4_5", "v4_5", "v4_5"]
    capsys.readouterr()


@pytest.mark.parametrize("name, _own, _others", _LAUNCHERS)
def test_a_launch_without_a_selection_uses_the_default(name, _own, _others, files,
                                                        tmp_path, monkeypatch, capsys):
    """不帶旗標的叫醒、登入觸發、重新開機：沒有選擇檔 → 子行程裡沒有覆寫值 → 預設。
    呼叫端環境裡帶著的值也不沿用。"""
    monkeypatch.setenv(ENV, "v4_5")
    module, seen = _launcher(name, tmp_path, monkeypatch, rounds=2)
    with pytest.raises(_Stop):
        module.main()
    assert seen == [None, None]
    capsys.readouterr()


@pytest.mark.parametrize("name, own, _others", _LAUNCHERS)
def test_a_launcher_refused_by_the_lock_leaves_the_selection_alone(name, own, _others,
                                                                   files, tmp_path,
                                                                   monkeypatch, capsys):
    """被單一實例鎖擋掉的那一份不得把選擇吃掉——它不會 spawn 任何東西。"""
    _write(own, "v4_5")
    module, seen = _launcher(name, tmp_path, monkeypatch)
    monkeypatch.setattr(module, "acquire_single_instance_lock", lambda _path: None)
    monkeypatch.setattr(module, "other_launcher_pids", lambda *_a, **_k: [])
    if hasattr(module, "_other_launcher_pids"):
        monkeypatch.setattr(module, "_other_launcher_pids", lambda: [])
    assert module.main() == 1
    assert seen == []
    assert files[own].exists()
    capsys.readouterr()


# ---- 監督者本身重啟時沿用這一次叫醒的選擇 ---------------------------------------------
# 一次性選擇檔第一次啟動就讀掉了；監督者採用它的那一刻另外寫一份沿用紀錄，綁著這次開機
# （開機時間＋開機序號）與這個登入工作階段。批次一份、bot 一個平台一份。這裡的指紋一律
# 是替身，不看真的主機。

_HERE = {"boot_time": 1_000_000.0, "boot_id": 105, "logon": 1815232}


@pytest.fixture
def carry(files, tmp_path, monkeypatch):
    """選擇檔（`files`）之外，再把沿用紀錄與 bot 的發布導到暫存目錄，指紋固定成 `_HERE`。"""
    bot = tmp_path / ".generation_carryover_bot.json"
    batch = tmp_path / ".generation_carryover_batch.json"
    marker = dict(_HERE)
    # bot 以頂層名字 `_supervisor` 匯入同一個檔案（可能是另一個模組物件），兩個都要換。
    import _supervisor as flat
    for module in {id(sup): sup, id(flat): flat}.values():
        monkeypatch.setattr(module, "BOT_GENERATION_CARRYOVER_FILE", bot)
        monkeypatch.setattr(module, "BATCH_GENERATION_CARRYOVER_FILE", batch)
        monkeypatch.setattr(module, "BOT_GENERATION_PUBLISHED_FILE",
                            tmp_path / ".bot_generation.json")
        monkeypatch.setattr(module, "session_marker", lambda: dict(marker))
    return {"discord": tmp_path / ".generation_carryover_bot.discord.json",
            "telegram": tmp_path / ".generation_carryover_bot.telegram.json",
            "batch": batch, "marker": marker}


def _carry_args(target):
    """`files`／`carry` 的鍵 → `(key, platform)`。"""
    return ("batch", None) if target == "batch" else ("bot", target)


def test_the_carryover_files_are_separate_per_supervisor_and_platform(carry):
    paths = {sup.generation_carryover_file("batch"),
             sup.generation_carryover_file("bot", "discord"),
             sup.generation_carryover_file("bot", "telegram")}
    assert paths == {carry["batch"], carry["discord"], carry["telegram"]}
    assert paths.isdisjoint({sup.generation_selection_file("batch"),
                             sup.generation_selection_file("bot", "discord")})
    for key, platform in [("dashboard", None), ("bot", None), ("bot", "../escape")]:
        with pytest.raises(KeyError):
            sup.generation_carryover_file(key, platform)


def test_a_carryover_from_this_session_is_reused_and_kept(carry):
    sup.record_generation_carryover("batch", "v4_5")
    recorded = json.loads(carry["batch"].read_text(encoding="utf-8"))
    assert recorded["boot_id"] == 105 and recorded["task"] == "batch"
    for _restart in range(2):
        profile, note = sup.take_generation_carryover("batch")
        assert profile == "v4_5" and "沿用" in note
        assert carry["batch"].exists(), "下一次重新啟動還要用，不能讀過就刪"


def test_a_bot_carryover_is_per_platform(carry):
    """一個平台一支 bot 監督者：telegram 那支不會撿到 discord 那一份。"""
    sup.record_generation_carryover("bot", "v4_5", platform="discord")
    assert json.loads(carry["discord"].read_text(encoding="utf-8"))["task"] == "bot:discord"
    assert sup.take_generation_carryover("bot", platform="telegram") == (None, None)
    assert sup.take_generation_carryover("bot", platform="discord")[0] == "v4_5"


@pytest.mark.parametrize("now, reason", [
    ({**_HERE, "boot_time": _HERE["boot_time"] + 3600, "boot_id": 106}, "上一次開機"),
    ({**_HERE, "boot_id": 106}, "上一次開機"),                  # 序號變了，開機時間碰巧接近
    ({**_HERE, "boot_time": _HERE["boot_time"] + 301}, "上一次開機"),   # 序號沒變，時間差太多
    ({**_HERE, "boot_time": _HERE["boot_time"] + 20, "boot_id": None}, "上一次開機"),
    ({**_HERE, "logon": 999}, "上一個登入工作階段"),             # 登出再登入
    ({**_HERE, "logon": None}, "無法確認"),                      # 讀不到登入工作階段
    ({**_HERE, "boot_time": None}, "讀不到"),                    # 讀不到開機時間
])
def test_a_carryover_from_another_boot_or_logon_is_ignored_and_removed(carry, now, reason):
    """重新開機、登出再登入、判不出來：都回預設，而且刪掉——否則下一次登入觸發的監督者會把
    那一次叫醒的版本帶回來。"""
    sup.record_generation_carryover("bot", "v4_5", platform="discord")
    carry["marker"].clear()
    carry["marker"].update(now)
    profile, note = sup.take_generation_carryover("bot", platform="discord")
    assert profile is None
    assert reason in note
    assert not carry["discord"].exists()


@pytest.mark.parametrize("now", [
    {**_HERE, "boot_time": _HERE["boot_time"] + 299},           # 序號對得上：容得下開機後的大幅校時
    {**_HERE, "boot_time": _HERE["boot_time"] + 9, "boot_id": None},   # 只有開機時間：一般抖動
])
def test_the_same_boot_is_recognised_within_tolerance(carry, now):
    sup.record_generation_carryover("bot", "v4_5", platform="discord")
    carry["marker"].clear()
    carry["marker"].update(now)
    assert sup.take_generation_carryover("bot", platform="discord")[0] == "v4_5"


@pytest.mark.parametrize("content", [
    "not json",
    json.dumps(["v4_5"]),
    json.dumps({**_HERE, "task": "batch", "profile": "v4_5"}),        # 寫給另一支的
    json.dumps({**_HERE, "task": "bot:telegram", "profile": "v4_5"}),  # 寫給另一個平台的
    json.dumps({**_HERE, "task": "bot:discord", "profile": "  "}),
    json.dumps({**_HERE, "task": "bot:discord", "profile": 5}),
    json.dumps({**_HERE, "task": "bot:discord", "profile": "v4_5", "boot_time": True}),
    json.dumps({**_HERE, "task": "bot:discord", "profile": "v4_5", "boot_time": "1000000"}),
    json.dumps({"task": "bot:discord", "profile": "v4_5"}),
])
def test_a_malformed_carryover_falls_back_to_the_default_and_is_removed(carry, content):
    carry["discord"].write_text(content, encoding="utf-8")
    assert sup.take_generation_carryover("bot", platform="discord")[0] is None
    assert not carry["discord"].exists()


def test_no_carryover_means_default_and_touches_nothing(carry):
    assert sup.take_generation_carryover("bot", platform="discord") == (None, None)
    assert not carry["discord"].exists()


def test_the_real_session_marker_is_stable_and_shared_with_a_child(tmp_path):
    """真的指紋：同一個行程讀兩次一樣，子行程（同一個登入工作階段）讀到的也一樣——排程器
    拉起來的監督者與叫醒的人是同一個帳號、同一個工作階段，靠的就是這一點。"""
    first, second = sup.session_marker(), sup.session_marker()
    if os.name == "nt":
        assert isinstance(first["logon"], int) and first["logon"] > 0
        assert isinstance(first["boot_id"], int)
    assert first["boot_time"] is not None
    assert sup._same_session(first, second) == (True, "")
    script = (f"import sys, json; sys.path.insert(0, {str(REPO_ROOT / 'axiomatic')!r}); "
              "import _supervisor; print(json.dumps(_supervisor.session_marker()))")
    import subprocess
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60, cwd=str(tmp_path),
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=True)
    child = json.loads(done.stdout)
    assert child["logon"] == first["logon"] and child["boot_id"] == first["boot_id"]
    assert sup._same_session(child, first)[0]


def test_apply_records_a_fresh_selection_for_a_later_restart(carry, capsys):
    sup.write_generation_selection("batch", "v4_5")
    assert sup.apply_generation_selection("batch", _Log()) == "v4_5"
    recorded = json.loads(carry["batch"].read_text(encoding="utf-8"))
    assert recorded["profile"] == "v4_5" and recorded["task"] == "batch"
    assert recorded["logon"] == _HERE["logon"]
    capsys.readouterr()


def test_apply_without_a_selection_reuses_the_carryover(carry, capsys):
    sup.record_generation_carryover("bot", "v4_5", platform="discord")
    log = _Log()
    assert sup.apply_generation_selection("bot", log, platform="discord") == "v4_5"
    assert os.environ[ENV] == "v4_5"
    assert any("沿用" in line for line in log.lines), "記錄檔要看得出這次是沿用來的"
    capsys.readouterr()


def test_a_newer_but_unusable_selection_beats_the_carryover(carry, capsys):
    """選擇檔在＝有一次比沿用紀錄更新的叫醒；它不能用時回預設，不是回到更舊的那一次。"""
    sup.record_generation_carryover("bot", "v4_5", platform="discord")
    sup.write_generation_selection("bot", "v5", platform="discord", now=1.0)   # 早就過期
    assert sup.apply_generation_selection("bot", _Log(), platform="discord") is None
    assert not carry["discord"].exists()
    capsys.readouterr()


def test_an_explicit_profile_neither_reuses_nor_records_a_carryover(carry, capsys):
    """`start_webrunner.py --profile`（bot 的 `/launcher start`、`run_batch.py`）不是排程器那一串。"""
    sup.record_generation_carryover("batch", "v4_5")
    assert sup.apply_generation_selection("batch", _Log(), explicit="v5") == "v5"
    assert not carry["batch"].exists()
    capsys.readouterr()


def test_a_carryover_that_cannot_be_written_does_not_stop_the_launch(carry, monkeypatch,
                                                                     capsys):
    def denied(*_a, **_k):
        raise PermissionError("denied")
    monkeypatch.setattr(sup, "record_generation_carryover", denied)
    sup.write_generation_selection("bot", "v4_5", platform="discord")
    log = _Log()
    assert sup.apply_generation_selection("bot", log, platform="discord") == "v4_5"
    assert any("寫不進去" in line for line in log.lines)
    capsys.readouterr()


def test_end_generation_carryover_removes_it_and_never_raises(carry, monkeypatch, capsys):
    sup.record_generation_carryover("bot", "v4_5", platform="discord")
    log = _Log()
    sup.end_generation_carryover("bot", log, platform="discord")
    assert not carry["discord"].exists()
    assert any("正常結束" in line for line in log.lines)
    sup.end_generation_carryover("bot", log, platform="discord")     # 沒有東西可清：安靜

    def denied(_key, **_kwargs):
        raise PermissionError("denied")
    monkeypatch.setattr(sup, "discard_generation_carryover", denied)
    sup.end_generation_carryover("bot", log, platform="discord")
    assert any("刪不掉" in line for line in log.lines)
    capsys.readouterr()


@pytest.mark.parametrize("name, own, _others", _LAUNCHERS)
def test_a_crashed_supervisor_restarted_in_the_same_session_keeps_the_choice(
        name, own, _others, carry, tmp_path, monkeypatch, capsys):
    """叫醒時指定 v4_5 → 監督者**本身**崩潰（例外穿出 `main()`）→ 排程器重新拉起來的那一份
    沒有選擇檔，仍然是 v4_5。"""
    _write(own, "v4_5")
    first, seen = _launcher(name, tmp_path, monkeypatch, rounds=1)
    with pytest.raises(_Stop):
        first.main()
    assert seen == ["v4_5"]
    assert not sup.generation_selection_file(*_carry_args(own)).exists()
    monkeypatch.delenv(ENV)                    # 新的行程：環境裡沒有上一個監督者設的值
    second, seen = _launcher(name, tmp_path, monkeypatch, rounds=2)
    with pytest.raises(_Stop):
        second.main()
    assert seen == ["v4_5", "v4_5"]
    capsys.readouterr()


@pytest.mark.parametrize("name, own, _others", _LAUNCHERS)
def test_a_restart_after_a_reboot_uses_the_default(name, own, _others, carry, tmp_path,
                                                   monkeypatch, capsys):
    _write(own, "v4_5")
    first, _ = _launcher(name, tmp_path, monkeypatch, rounds=1)
    with pytest.raises(_Stop):
        first.main()
    carry["marker"].update(boot_time=_HERE["boot_time"] + 7200, boot_id=106)
    monkeypatch.delenv(ENV)
    second, seen = _launcher(name, tmp_path, monkeypatch, rounds=1)
    with pytest.raises(_Stop):
        second.main()
    assert seen == [None]
    assert not carry[own].exists(), "上一次開機的紀錄要刪掉"
    capsys.readouterr()


@pytest.mark.parametrize("name, own, _others", _LAUNCHERS)
def test_a_clean_stop_ends_the_carryover(name, own, _others, carry, tmp_path, monkeypatch,
                                         capsys):
    """rc=0 正常結束（bot 那支只有 Ctrl+C；批次那支是佇列跑完或 Ctrl+C）：排程器不會重新拉起
    來，之後在同一次登入裡沒有指定的啟動要回到預設，不得把那一次的選擇復活。"""
    _write(own, "v4_5")
    first, _ = _launcher(name, tmp_path, monkeypatch, rounds=1)

    def clean_exit(_cmd, _log, **_kwargs):
        if own != "batch":
            raise KeyboardInterrupt
        return 0
    monkeypatch.setattr(first, "stream_child", clean_exit)
    assert first.main() == 0
    assert not carry[own].exists()
    monkeypatch.delenv(ENV)
    second, seen = _launcher(name, tmp_path, monkeypatch, rounds=1)
    with pytest.raises(_Stop):
        second.main()
    assert seen == [None]
    capsys.readouterr()


def test_a_batch_supervisor_that_stands_aside_keeps_the_carryover(carry, tmp_path,
                                                                  monkeypatch, capsys):
    """非 0 結束（讓位、放棄）會被排程器重試——那仍是同一次叫醒，紀錄留著。"""
    sup.record_generation_carryover("batch", "v4_5")
    module, seen = _launcher("start_webrunner.py", tmp_path, monkeypatch)
    monkeypatch.setattr(module, "_live_webrunner_pid", lambda: (4321, True))
    assert module.main() == 1
    assert seen == []
    assert carry["batch"].exists()
    capsys.readouterr()


@pytest.mark.parametrize("name, own, _others", _LAUNCHERS)
def test_a_launcher_refused_by_the_lock_leaves_the_carryover_alone(name, own, _others, carry,
                                                                   tmp_path, monkeypatch,
                                                                   capsys):
    """被鎖擋掉的那一份不是那一串的主人——真正的主人還在跑，它的紀錄不能被刪。"""
    key, platform = _carry_args(own)
    sup.record_generation_carryover(key, "v4_5", platform=platform)
    module, _ = _launcher(name, tmp_path, monkeypatch)
    monkeypatch.setattr(module, "acquire_single_instance_lock", lambda _path: None)
    monkeypatch.setattr(module, "other_launcher_pids", lambda *_a, **_k: [])
    if hasattr(module, "_other_launcher_pids"):
        monkeypatch.setattr(module, "_other_launcher_pids", lambda: [])
    assert module.main() == 1
    assert carry[own].exists()
    capsys.readouterr()


# ---- 監督批次的 bot 發布自己的生成設定 -----------------------------------------------

def test_a_publication_by_a_live_process_is_confirmed(carry):
    sup.publish_bot_generation("v4_5", "ID", override="v4_5", platform="discord")
    data, problem = sup.read_bot_generation()
    assert problem == ""
    assert (data["pid"], data["profile"], data["identity"], data["override"],
            data["platform"]) == (os.getpid(), "v4_5", "ID", "v4_5", "discord")


def test_a_missing_publication_is_not_a_confirmation(carry):
    assert sup.read_bot_generation() == (None, "bot 沒有發布它的生成設定")


def _dead_pid():
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_a_publication_by_a_dead_bot_is_not_a_confirmation(carry):
    """崩潰留下的殘檔：記錄的 pid 已經不在。"""
    sup.publish_bot_generation("v4_5", "ID", override="v4_5")
    path = sup.BOT_GENERATION_PUBLISHED_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    data["pid"] = _dead_pid()
    path.write_text(json.dumps(data), encoding="utf-8")
    published, problem = sup.read_bot_generation()
    assert published is None and "不在" in problem


def test_a_publication_whose_pid_was_reused_is_not_a_confirmation(carry):
    """PID 被重用：那個 pid 活著，但出生時間不是發布時記下的那一個。"""
    sup.publish_bot_generation("v4_5", "ID", override="v4_5")
    path = sup.BOT_GENERATION_PUBLISHED_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    data["create_time"] -= 3600
    path.write_text(json.dumps(data), encoding="utf-8")
    published, problem = sup.read_bot_generation()
    assert published is None and "別的行程" in problem


@pytest.mark.parametrize("content", [
    "not json",
    json.dumps(["v4_5"]),
    json.dumps({"pid": True, "create_time": 1.0, "profile": "v4_5", "identity": "ID"}),
    json.dumps({"pid": 123, "create_time": None, "profile": "v4_5", "identity": "ID"}),
    json.dumps({"pid": 123, "create_time": 1.0, "profile": " ", "identity": "ID"}),
    json.dumps({"pid": 123, "create_time": 1.0, "profile": "v4_5"}),
    json.dumps({"pid": 123, "create_time": 1.0, "profile": "v4_5", "identity": "ID",
                "override": 5}),
])
def test_a_malformed_publication_is_not_a_confirmation(carry, content):
    sup.BOT_GENERATION_PUBLISHED_FILE.write_text(content, encoding="utf-8")
    published, problem = sup.read_bot_generation()
    assert published is None and "格式不對" in problem


def test_an_unreadable_publication_is_not_a_confirmation(carry):
    sup.BOT_GENERATION_PUBLISHED_FILE.mkdir()
    published, problem = sup.read_bot_generation()
    assert published is None and "讀不出來" in problem


def test_withdraw_removes_only_its_own_publication(carry):
    sup.publish_bot_generation("v4_5", "ID", override=None)
    path = sup.BOT_GENERATION_PUBLISHED_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    data["pid"] = os.getpid() + 1                       # 另一個 bot 後來發布的
    path.write_text(json.dumps(data), encoding="utf-8")
    assert sup.withdraw_bot_generation() is False
    assert path.exists()
    sup.publish_bot_generation("v4_5", "ID", override=None)
    assert sup.withdraw_bot_generation() is True
    assert not path.exists()
    assert sup.withdraw_bot_generation() is False


class _Gui:
    """`discord_bot._gui` 的替身：`main()` 收尾會放開按住的輸入，不能碰真的桌面。"""

    @staticmethod
    def shell_stop_all():
        return 0

    @staticmethod
    def job_stop_all():
        return 0

    @staticmethod
    def release_all_inputs():
        return None


def _bot_main(monkeypatch, *, lock, batch_lock):
    """在替身上架好 `discord_bot.main()`：不連任何平台、不碰桌面、狀態目錄不建在 repo。
    `lock` 是 bot 本體的單一實例鎖，`batch_lock` 是批次監督權那一把（None ＝ 別的平台握著）。"""
    import discord_bot as bot
    for name in ("_PRESENCE_ONLY", "_CHAT_ENABLED", "_MENTION_REPLIES_ENABLED"):
        monkeypatch.setattr(bot, name, getattr(bot, name))
    monkeypatch.setattr(bot, "_batch_supervisor_lock", None)
    monkeypatch.setattr(bot, "_batch_supervision_attempted", False)
    monkeypatch.setattr(bot._platform_runtime, "ensure_state_dir", lambda *_a, **_k: None)
    monkeypatch.setattr(bot, "acquire_single_instance_lock",
                        lambda path: batch_lock if path == bot.BATCH_SUPERVISOR_LOCK_FILE
                        else lock)
    monkeypatch.setattr(bot, "read_token", lambda _path: "token")
    monkeypatch.setattr(bot, "check_setup", lambda: None)
    monkeypatch.setattr(bot, "_gui", _Gui())
    for name in ("_log_code_fingerprint", "_install_reconnect_log_filter"):
        monkeypatch.setattr(bot, name, lambda: None)
    during = []

    class _Client:
        def run(self, _token):
            during.append(sup.read_bot_generation())

    async def transport_only():
        during.append(sup.read_bot_generation())
        return True
    monkeypatch.setattr(bot, "client", _Client())
    monkeypatch.setattr(bot, "raise_own_priority", lambda **_kw: [])
    monkeypatch.setattr(bot, "_run_transport_only", transport_only)
    return bot, during


def test_the_batch_supervising_bot_publishes_while_running_and_withdraws_on_exit(
        carry, monkeypatch):
    """`discord_bot.main()`：拿到批次監督權之後發布自己的生成設定，結束時收回。"""
    bot, during = _bot_main(monkeypatch, lock=_Lock(), batch_lock=_Lock())
    assert bot.main([]) == 0
    (published, problem), = during
    assert problem == ""
    assert published["profile"] == bot.GENERATION_PROFILE.name
    assert published["identity"] == bot.GENERATION_IDENTITY
    assert published["override"] == bot.STARTUP_PROFILE_OVERRIDE
    assert published["platform"] == bot.ACTIVE_PLATFORM
    assert not sup.BOT_GENERATION_PUBLISHED_FILE.exists(), "正常結束要收回"


class _Degraded(_Lock):
    degraded = True


@pytest.mark.parametrize("lock, batch_lock", [
    (_Lock(), None),                # 另一個平台的行程握著批次監督權：它才是要比對的那一個
    (_Lock(), _Degraded()),         # 判不出有沒有別的監督者：可能蓋掉真正那一個的發布
])
def test_a_bot_without_a_sure_hold_on_the_batch_publishes_nothing(carry, monkeypatch,
                                                                   lock, batch_lock):
    bot, during = _bot_main(monkeypatch, lock=lock, batch_lock=batch_lock)
    assert bot.main([]) == 0
    assert during == [(None, "bot 沒有發布它的生成設定")]


def test_launcher_stop_forgets_the_batch_carryover(carry, monkeypatch):
    """`/launcher stop`：被終止的監督者來不及自己清，由 bot 清——掃不到監督者也清。"""
    import asyncio
    import discord_bot as bot
    sup.record_generation_carryover("batch", "v4_5")
    sup.record_generation_carryover("bot", "v4_5", platform="discord")
    replies = []

    async def scan():
        return [], True

    async def reply(_message, text, **_kwargs):
        replies.append(text)
    monkeypatch.setattr(bot, "_launcher_scan", scan)
    monkeypatch.setattr(bot, "safe_reply", reply)
    asyncio.run(bot._launcher_stop(object()))
    assert replies
    assert not carry["batch"].exists()
    assert carry["discord"].exists(), "bot 那一串不是這個指令停的"


def test_stop_forgets_the_batch_carryover():
    """`/stop` 的停止步驟裡要呼叫 `_forget_batch_carryover`（整個 `cmd_stop` 在行程內跑要
    替換十幾個協作者，這裡用 AST 釘住呼叫本身，行為由上面那支 `/launcher stop` 的測試量）。"""
    tree = ast.parse((REPO_ROOT / "axiomatic" / "discord_bot.py").read_text(encoding="utf-8"))
    stop = next(node for node in ast.walk(tree)
                if isinstance(node, ast.AsyncFunctionDef) and node.name == "cmd_stop")
    called = {ast.unparse(arg) for node in ast.walk(stop) if isinstance(node, ast.Call)
              for arg in node.args}
    assert "_forget_batch_carryover" in called
