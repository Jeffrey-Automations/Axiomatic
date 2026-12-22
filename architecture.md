# Axiomatic 架構

> 短版總覽：這個 repo 由哪些部分組成、從哪裡啟動、要擴充時該動哪個檔案。使用者面的
> 說明在 [`README.md`](README.md)、[`COMMANDS.md`](COMMANDS.md) 與 [`docs/`](docs/index.md)；
> 常駐硬規則在 [`CLAUDE.md`](CLAUDE.md)。
> 撰寫慣例：散文用泛稱指涉外部服務，檔名與程式符號照實寫。

## 1. 目的

一台**用聊天操作的自動化主機**：從任何一個接上的聊天平台對這台機器下指令，由它執行
桌面與視窗自動化、主機指令與檔案進出、定時工作、對話問答，以及一條長駐的瀏覽器批次。
**沒有任何單一平台是這個專案的身分**——聊天表面是介接層，一個平台一個行程。

兩種長駐行程：

- **平台行程**（意圖層）：接指令、判斷身分、編輯佇列檔、spawn 並監督工作、回報結果。
  **一個聊天平台一個行程**，各有自己的鎖、記錄檔與狀態，彼此不共用可變狀態。
- **webrunner**（執行層，出圖這個工作負載）：以瀏覽器操作出圖服務，依佇列檔批次產圖
  ——登入、填提示詞、按產生、下載圖檔，並把續跑檢查點與事件寫回磁碟。

兩者**只透過磁碟上的檔案溝通**，永遠不互相 `import`，所以任一邊重啟、崩潰或被殺，
另一邊都不會壞掉。

## 2. 分層與目錄

```
使用者（任一個接上的聊天平台）
   │  指令（斜線或文字，視平台而定）
   ▼
平台行程（一個平台一個；`discord_bot.py` ＋ `_chat_platform` ＋ `_*_transport`）
   │
   ├─ 同行程內：桌面／視窗控制、主機指令、對話後端
   │
   └─磁碟檔案（todo_*.md、*_request.json、webrunner.pid/pause、events.ndjson）── webrunner_*.py
        └──────── 被動共用模組（_batch_config、_webrunner_shared、_queue_consume …）────┘
```

| 路徑 | 職責 |
| --- | --- |
| `axiomatic/discord_bot.py` | 意圖層（模組名是歷史遺留，它不綁任何平台）：指令樹與文字相容層、身分閘、佇列編輯、webrunner 監督、單張產圖佇列、Dorossi 編排、presence 與背景任務 |
| `axiomatic/_webrunner_shared.py` | 瀏覽器流程核心，不 import 任何 driver：DOM 操作、佇列 I/O、輸出資料夾分配、產圖迴圈、單圖服務、`run_batch` |
| `axiomatic/_generation_config.py`、`axiomatic/_batch_config.py`、`_bot_config.py`、`_queue_consume.py`、`_run_progress.py`、`_supervisor.py`、`_chrome_slot.py`、`_code_fingerprint.py`、`_warn_dedup.py`、`_process_job.py`、`_webrunner_location.py`、`_shared_files.py` | 無狀態的共用模組：設定載入、佇列消耗決策、續跑檢查點、退避與單一實例鎖、跨行程瀏覽器槽鎖、程式碼指紋、警告去重、跨行程檔案鎖與原子寫入（`file_lock`／`atomic_text`／`replace_retry`）（允許當第三通道的完整清單以 `CLAUDE.md`「Module boundaries」為準） |
| `axiomatic/_process_control.py`、`_gui_control.py`、`_external_apis.py`、`_help_strings.py`、`_bot_prompts.py`、`dorossi_backend.py`、`_dorossi_gemini.py`、`presence_probe.py`、`discord_rpc.py`、`_resource_report.py`、`_reply_card.py`、`_reply_pager.py`、`_reply_confirm.py`、`_deepseek_chat.py` | bot 專屬模組：行程探查與終止、桌面自動化門面、外部圖庫／web API、說明文字資料、外部化 prompt 載入、Dorossi 後端與工作階段、Gemini CLI 串流與用量解析、本機狀態探測、本機 Rich Presence、依角色分組的行程數與資源占用（`/proc usage`，只讀作業系統行程表，只回數字與角色代號、不組送出字串）、回覆的卡片原語與分頁回覆（見 §4「回覆版面」）、獨立的單輪公開聊天與附圖驗證（見 §4「公開聊天」） |
| `axiomatic/_chat_platform.py`、`_telegram_transport.py`、`_dashboard_transport.py`、`_dashboard_console.py`、`_platform_runtime.py` | bot 專屬的對話平台層：介接接縫（身分映射、能力旗標——含 `slash_commands` 與 `buttons`，每個 transport 都明寫——、送出引數正規化與嵌入訊息攤平、沒有斜線選單時的指令提示改寫、transport 註冊表）、逐平台 transport（一個平台一個 `_*_transport.py`；`dashboard` 是本機儀表板的指令主控台，管道是磁碟檔，契約在 `_dashboard_console`，儀表板與那個平台的行程都讀它）、行程的平台身分與它自己的狀態／鎖／記錄檔位置（含不需要憑證檔的平台清單 `CREDENTIAL_FREE_PLATFORMS`） |
| `start_platforms.py`、`start_discord_bot.py`、`start_webrunner.py`、`run_batch.py`、`install_autostart.py`、`wake_autostart.py` | repo 根目錄的啟動器：把每個開著的平台各起一個受監督行程、單一平台的監督迴圈（`--platform`）、批次監督迴圈、一鍵批次入口、Windows 工作排程器自動啟動的註冊與手動叫醒 |
| `axiomatic/verify_*.py`、`dashboard_server.py` | 手動驗證腳本（瀏覽器、外部 API、額度對話框、後端 CLI）與本機狀態儀表板與指令主控台 |
| `axiomatic/gen_command_docs.py`、`audit_dependencies.py`、`audit_simplified_chars.py`、`mutation_harness.py` | 文件產生、相依與字形稽核、變異測試骨架 |
| `test/test_*.py`、`test/conftest.py`、`test/_test_*.py`；`axiomatic/_browser_killguard.py`；`pytest.ini` | pytest 測試（大量是把硬規則變成靜態守門）、全套共用的守門夾具與兩支手動 e2e；防止測試誤殺正式瀏覽器的執行期防線（留在套件裡，repo 外的探針也要 import 它）；`testpaths = test`、`pythonpath = axiomatic .` 讓測試照舊用頂層名字匯入正式模組 |
| `todo_prompt.md`、`todo_character1.md`、`todo_character2.md`、`todo_undesired.md`；`prompt.md`、`character1.md`、`character2.md`、`undesired.md`；`default_prompt.md` | 四條佇列、各自的 fallback 提示詞、主提示詞範本（bot 寫、webrunner 讀）。全部是**使用者內容**：repo 只帶 `*.example.md` 範本，實際檔案 gitignored |
| `generation_config.example.json`、`batch_config.json`（追蹤）、`bot_config.example.json`、`presence_*.example.json`、`bot_prompts/` | 設定檔與外部化 prompt 文字。帶 `.example` 的要先複製成同名的正式檔再填 |
| `auth.md`、`discord_bot_token.md` | 憑證，**永不追蹤**（`.gitignore`）；範本是 `*.example.md` |
| `README.md`、`README.zh-TW.md`、`README.zh-CN.md`、`README.ja.md`、`COMMANDS.md`、`commands/`、`docs/` | 使用者文件。README 是**四種語言的同一份文件**（英文為主，其餘三份由語言切換器互連），章節結構與指令表由 `test/test_readme_parity.py` 兩向對帳；`commands/*.md` 由指令樹產生，`docs/` 是 Sphinx 原始碼 |
| `CLAUDE.md`、`architecture.md` | 常駐硬規則與本檔 |
| `state/<平台>/` | **逐平台**的執行期狀態：該行程的工作階段、佇列、事件、稽核、收藏、排程、實例鎖與記錄檔，檔名再帶一次平台名。整個目錄 gitignored（一條規則蓋住所有平台與它們的 `.tmp`） |
| `output/`、`.chrome_profile*/`、`*.log`、`*.ndjson`、`webrunner.pid`、`.batch_supervisor.lock` 等 | 全機共用的執行期產物（gitignored）。批次那一側**刻意不逐平台**——批次只有一份 |

## 3. 進入點與對外介面

| 指令 | 用途 |
| --- | --- |
| `py -3 start_platforms.py [--list]` | 把**每個開著的平台**各起一個受監督行程（一個平台一個行程）；`--list` 只列出哪些會起來與原因 |
| `py -3 start_discord_bot.py [--platform <名稱>]` | **單一平台**的 bot 監督迴圈（逐平台的單一實例鎖與記錄檔、致命 rc 不重試、輸出 tee 進 `state/<平台>/`） |
| `py -3 start_webrunner.py [je]` | webrunner 監督迴圈（退避、快速失敗放棄、參與瀏覽器槽協定） |
| `py -3 run_batch.py [je] [--clear-pause]` | 本機一鍵批次：前置檢查 → 印 run-plan → 交棒給 `start_webrunner.py` |
| `py -3 install_autostart.py --install\|--status\|--remove` | 登入時自動拉起**開著的每個平台**與批次監督者（Windows 工作排程器，`\Axiomatic\Bot-<平台>`／`\Axiomatic\Batch`；名稱由 `_platform_runtime.autostart_task_names()` 算，`/sys doctor` 查的是同一份） |
| `py -3 axiomatic/dashboard_server.py [--platform <名稱>]` | 本機狀態儀表板與指令主控台（批次、佇列、Dorossi、系統；一個平台一份，見 `docs/dashboard.md`） |
| `py -3 axiomatic/verify_browser.py [--full] [--variant je]` | 隔離瀏覽器驗證，不碰正式設定檔 |
| `py -3 -m pytest` | 全部測試（`pytest.ini` 的 `testpaths` 指向 `test/`；單檔 `py -3 -m pytest test/test_x.py`） |

對外介面：

- **斜線指令樹**是唯一對外宣傳的介面；逐群參考在 `commands/*.md`。`!` 與 `@bot` 是隱藏
  相容層。標記 bot **不是**提問入口（不是控制字的文字只回一張預設圖），提問只留
  `/dorossi ask`；沒有斜線選單的平台上，不是指令的文字就是提問。
- **磁碟契約**：四條佇列檔（換行分隔，格式見 `CLAUDE.md`「todo file format」）、`single_image_request.json`、
  `dom_request.json`、`webrunner.pause`、`webrunner.pid`、`events.ndjson`、
  `webrunner_progress.json`、`webrunner_generation.json`。
- **webrunner 回傳碼**：`0` 乾淨收工、`1` 無事可做、`2` session setup 失敗、`3` 零產出
  （`RC_ZERO_PROGRESS`）、`4` 被擋住不重生（`RC_GENERATION_BLOCKED`；登入出現人機驗證題時丟的 `LoginChallengeRequired` 是它的子類，同樣走這個碼，`with_retry` 對這一族直接往上丟、不重送帳密）、`5` 設定／憑證
  還沒填（`RC_SETUP_INCOMPLETE`，同樣不重生）、`6` 單圖伺服器收工（`RC_SERVED_ONESHOT`，批次監督者重生並計入零產出閘）、`7` 生成設定讀不到或在執行中被換掉（`RC_PROFILE_CHANGED`，不重生、等人處理；上游用 6，這裡 5 與 6 已經有主）、`8` 產圖途中佇列被重排、剛完成的那一筆定位不出來（`RC_QUEUE_REORDERED`，不重生、等人處理；上游用 7，這裡 7 已經有主）。設定檔只是這一刻讀不到
  （`GenerationProfileUnreadable`，例如編輯器存檔的空窗，重讀幾次仍是 `OSError`）時回一般失敗 `1`，照退避重生。常數在 `_supervisor.py`。
- **bot 回傳碼**：`3` 已經有另一個實例在跑（`RC_ALREADY_RUNNING`）、`5` 設定還沒填
  （`RC_SETUP_INCOMPLETE`，非預設平台「沒有可用的 transport」也走這個碼）。兩者都讓
  監督啟動器直接收工，不進退避重試（`child_exit_is_fatal`）——否則一個沒設定好的平台
  會讓監督者每 5～300 秒重生一個註定什麼都不做的行程。

## 4. 主要流程

0. **一個平台一個行程**：`start_platforms.py` 讀 `bot_config.json` → 對每個「開著且填了憑證」
   （`CREDENTIAL_FREE_PLATFORMS` 裡的平台只看開關）的平台各 spawn 一支 `start_discord_bot.py --platform <名稱>` → 那支取**逐平台**的監督者
   實例鎖、把輸出 tee 進 `state/<平台>/`，再 spawn `discord_bot.py --platform <名稱>` →
   bot 取逐平台的本體實例鎖，所有自己的狀態檔都落在 `state/<平台>/<平台>.<檔名>`。
   平台之間沒有共用的可變狀態，所以不需要跨行程鎖；一個平台崩潰或重啟不影響其他平台。
   **批次是唯一的共用資源**：誰拿到 `.batch_supervisor.lock` 誰監督它，沒拿到的行程對
   批次控制指令回一句讓位訊息（`BATCH_STAND_ASIDE_NOTICE`），不另外 spawn 監督者。
   **預設平台的連線由它自己那個行程持有**：其餘平台的行程不讀憑證、不登入它，而是走
   `_run_transport_only()`——一個只有自己那個平台 transport 的事件迴圈（兩條路互斥，
   見 `main()`）。同一個憑證上兩條連線會讓每則訊息被處理兩次、互動被兩邊搶著回覆。
   代價是那些行程沒有預設平台的頻道，所以背景迴圈主動貼出去的東西（批次事件回報、
   每日健康報告、狀態鏡像）只發生在預設平台那個行程上；單輪的問答與指令不受影響。
   **行程優先權**：工作排程器的預設優先權 7 會把 CPU、I/O、記憶體三項一起降，子行程全部繼承，
   主機一忙平台連線就一直斷。登入工作註冊成 4；監督啟動器在第一次 spawn 之前、bot 在事件迴圈
   起來之前各叫一次 `_supervisor.raise_own_priority()`（bot 用 AboveNormal，不會傳給子行程）。
   **記錄檔依時間清（`log_retention_days`）**：每支監督啟動器用 `_supervisor.RetainedLog`
   在啟動時與每小時清自己的記錄檔（逐平台那份 bot 記錄檔、`webrunner.log`）；批次那一側全機
   一份的記錄檔只由**拿到批次監督權的行程**清（`_prune_logs_by_age_if_due`，預設平台掛在
   `_daily_health_loop`、其他平台掛在 `_run_transport_only`），驅動程式還寫著的檔只在沒有批次時碰。
1. **批次產圖（`/run`）**：bot 取瀏覽器槽鎖（`_chrome_slot`）→ 清掃既有實例 → spawn webrunner、
   寫 `webrunner.pid`、放鎖 → `_watch_for_fallback` 監督 → webrunner `main()` →
   `run_preflight` → 建立 driver、登入與設定 → `ws.run_batch`：每個角色重讀四條佇列 →
   `_queue_consume.decide` → `generate_loop`（圖先下載成 `.part`，確認不是重複的才改名進資料夾）→
  達門檻才 pop 佇列（`_commit_pop`：在 `todo_character1` 的檔案鎖裡先把「要改哪幾條、改前改後的雜湊」
  與每一欄預定寫入的內容（`written`）記進 `webrunner_progress.json`，再就地覆寫佇列；中途被砍時下一輪由
  `_recover_pending_pop` 只補還沒寫的——寫到一半的檔一定是預定位元組的前綴，`_finish_pop` 用 `written` 認出來補完——
  佇列在那之間被人改過就拒絕而不是蓋掉。產圖途中佇列被重排時，`_commit_pop` 依四欄身分在目前的佇列裡找剛完成的
  那一列：恰好一列就在那一列 pop、其他檢查點依身分重新定位；好幾列（或一列都沒有但舊列跑到游標後面）就不猜，
  在進度檔留 `reordered` 標記（不寫雜湊日誌，所以不會每次重啟都卡住）並以 `RC_QUEUE_REORDERED` 停下，下一次
  啟動由 `_resolve_reordered` 再找一次）→ `emit_event` 寫
   `events.ndjson` → bot `_event_watcher` / `_handle_event` 回報頻道。設定階段的
   `configure_sampler_settings` 套用啟動時載入的 `GenerationProfile`。
   `generation_config.json` 以 `active_profile` 選擇模型候選、產圖設定、todo 與 fallback 路徑，
   所有平台與批次共用同一份設定。`ensure_generation_options` 與數值讀回在每次產圖前驗證；
   設了 `noise_schedule` 時，Noise Schedule 下拉在取樣器之後核對（`select_noise_schedule`，
   頁面沒有這個控制項時警告一次並略過），它與 Rescale 同在 Advanced Settings，任一有設定就展開。
   後加的設定欄位預設 `null`，值為 `null` 時不列入識別值（`_IDENTITY_OMIT_WHEN_NONE`），
   既有 profile 的識別值因此不變；
   續跑檢查點包含模型、設定及路徑的識別值，避免混用不同設定的圖片。設定變更後須先停止
   批次並重啟所有平台行程及批次入口；程序間的預期識別與 `webrunner_generation.json`
   防止新舊設定合作。明確無效的設定停止啟動，缺檔則沿用預設。
   `active_profile` 是持久的預設值；`wake_autostart.py --profile NAME` 只管那一次叫醒，
   不改寫設定檔。不指定（或指定的就是預設）時，若本專案已有行程在跑，會先確認它們也用目前的
   預設（`_uses_current_default`）：不帶 `--profile` 時只擋明確覆寫成別套的行程、略過認不出身分的
   Python 行程；明寫 `--profile <預設>` 時另外要求行程比 `generation_config.json` 新。確認不了就不叫醒。批次監督者
   在啟動時決定一次版本與模型清單（`/launcher start` 由 bot 以 `--profile`／`--models-json` 交棒），
   每次重生都經 `stream_child(extra_env=...)` 帶給子行程。指定非預設時，它驗證 NAME 與已註冊工作、確認本專案的 bot、批次與監督者已停止，再替
   每一筆要叫醒的工作的監督者原子寫一個一次性選擇檔（`_supervisor.write_generation_selection`；
   批次一份、bot 一個平台一份，120 秒時效），然後叫醒。排程器不轉送呼叫端環境，所以經由
   磁碟交棒：每支監督者拿到單一實例鎖之後讀掉並刪除自己那一份
   （`apply_generation_selection`），放進環境變數 `WEBRUNNER_GENERATION_PROFILE`；沒有新鮮
   選擇時連呼叫端帶著的值也拿掉。`stream_child` 每次 spawn 都從 `os.environ` 複製，所以
   重生的子行程與 bot 自己 spawn 的批次都用同一套，`_generation_config` 以這個變數蓋過
   `active_profile`，`require_current_profile` 也拿啟動時的同一個值重讀。監督者採用選擇時另寫一份
   **沿用紀錄**（`record_generation_carryover`，批次一份、bot 一個平台一份，記開機時間、`BootId` 與
   登入工作階段 LUID），沒有選擇檔時才看（`take_generation_carryover`），三項都對得上才沿用——
   監督者本身當機被排程器重新拉起來時拿回同一套；rc=0 結束、bot 的 `/stop`／`/launcher stop`
   （批次那一份）、每一次叫醒、以參數指定的啟動與不能用的選擇檔都會清掉，判不出來一律回預設。
   拿到批次監督權的 bot 行程啟動時原子寫 `.bot_generation.json`（`publish_bot_generation`：pid、出生
   時間、版本、識別值、啟動時的覆寫值），正常結束只刪自己寫的；`--profile NAME --batch-only` 在
   bot 已執行時只有發布確認得了、版本與覆寫值都是 NAME、識別值等於這次批次會算出的，而且掃到的
   行程都在那個 bot 的祖先鏈（含 `start_platforms.py`）裡時才放行。`--list-profiles`
   只讀取設定。在互動終端機（`_interactive()`：stdin 與 stdout 都是主控台）直接執行、沒帶
   `--profile`、這次有要產圖的工作（不是只叫醒只偵測狀態的 bot）時，`_ask_profile()` 先列出 profile 讓人選，結果交給
   `_prepare_profile`，與 `--profile NAME` 同一條路；Enter ＝ 預設，EOF／Ctrl+C ＝ 取消、一筆都
   不叫醒。本專案已有行程在跑（或掃描不完整）時不問。非互動執行（排程器、bot 的主機指令、
   管線）絕不能停下來等輸入，否則叫醒會卡死在沒人回答的提示上。
   `wake_autostart.py --stop` 是反方向：用與預設叫醒同一套寬鬆掃描（`_scan_project_processes`，
   每個行程的判定由 `_identify_project_process` 以回傳值交代）找出這個工作樹 `_STOP_SCRIPTS`
   範圍內的行程（bot 那一側含每個平台與 `start_platforms.py`），先清選擇檔與沿用紀錄、對已註冊
   的工作 `schtasks /End`（排程器記成使用者終止，不觸發 `RestartOnFailure`），再
   `taskkill /F /T`，監督者先；重新掃描直到行程消失，逾時或掃描不完整回 1。從 bot 的主機指令
   執行時，自己的祖先留到最後、不帶 `/T`，它那一側的 `/End` 也延到最後。`--stop` 與要產圖的
   叫醒在掃描前先確認 psutil（`_psutil_available`），缺的話直接點名直譯器、回 1，不報成
   「已有專案行程在使用其他設定」。
2. **單張產圖（`/gen image`）**：bot 以記憶體 FIFO 序列化請求 → 寫 `single_image_request.json`
   （單槽）→ 正在跑的批次帶內服務、既有單圖伺服器接手，或 bot 以
   `SINGLE_IMAGE_SERVER_FLAG` spawn 新的單圖伺服器 → 發 `single_image_done` 並刪除請求檔 →
   bot 送出下一筆。
3. **Dorossi 對話（`/dorossi ask`；沒有斜線選單的平台是一段不是指令的文字）**：解析開頭的微調 token → 決定工作
   階段 slot → 取 per-session 鎖 → `dorossi_backend.py` 串流叫用後端並套兩段式看門狗 →
   即時更新單一訊息 → 記錄用量（帳本每列帶後端與模型，`/dorossi tokens` 由它算近 7 日各模型消耗與各後端比較；codex 回報的是整個 thread 的累計，由 `_dorossi_codex_round_usage` 換成每輪差值，累計基準只存在記憶體裡，重啟後第一個 resume 輪記 0 而不重算整段）、存 `dorossi_session.json`。`/dorossi abort` 中止進行中的單輪回合或自走
   迴圈：設旗標，當場砍掉後端行程與它已經起的子孫行程（`dorossi_backend._dorossi_kill_backend_tree`，是 `_process_control.kill_child_process_tree` 的別名）。後端逾時、取消、查詢收尾與主機指令逾時也共用這支；每條父子邊比出生時間，先列再砍根與子孫，避免 PID 重用誤殺。看門狗指定 `raise_backend_error=True`，根 kill 失敗時仍先清子孫再拋出錯誤。
3a. **公開聊天（非擁有者標記＋文字、擁有者的 `/chat`）**：只在原生平台的標記路徑（`question_entry=False`）
   對非擁有者生效，控制字也當聊天文字；擁有者的 `/chat` 由 `_OWNER_ONLY_SLASH` 在派發前限制、
   `_chat_request` 再驗身分。`_deepseek_chat.completion` 單輪串流，不讀工作階段、沒有工具，
   金鑰由 `NVIDIA_API_KEY`／`NVIDIA_API_KEY_FILE` 讀，錯誤只帶固定分類代碼。附圖由
   `_read_chat_image` 限平台 CDN，以 `Attachment.read()` 下載（不另開 session，所以不必在呼叫點
   帶 UA、也不必讓外部 API 驗證腳本照抄逾時），受 `CHAT_IMAGE_DOWNLOAD_TIMEOUT_SEC` 約束，
   再由 `prepare_image` 在執行緒驗格式／像素並重編碼成 JPEG。`mode=image` 經
   `generation_prompt` 取得單一提示詞後交給 `mcmd_generate`，結果沿既有 `single_image_done`
   回傳，不改磁碟協定。
3b. **`/3d`**：只貼網址，不碰主機或佇列。網站來自 `bot_config` 的 `models_site_url`；`model` 的自動完成與比對讀
   網站根目錄的 `models.json`（經 `_http_get_json`、快取 `_MODELS_LIST_TTL_SEC` 秒），模型頁是
   `<網站>models/<name>/`。沒設定網站時回一句泛用說明，只有擁有者看得到要設哪個鍵。
4. **回覆版面**：狀態類回覆（`/sys health`、`/gen plan`、`/dorossi running`、`/out stats`）由
   `_reply_card.card(title, status=, description=, fields=, footer=)` 組成卡片——狀態決定顏色
   （`ok`／`warn`／`bad`／`info`／`idle`），平台的長度上限在這裡一次處理，放不下的欄位不送、頁尾講
   還有幾項沒顯示（`overflow="drop"` 時太長的欄位整項拿掉，`from_bullets` 把 `- **名稱**: 值`
   的條列報告排成卡片）。超過一張卡片的清單交給 `_reply_pager.send_paged(safe_reply, message, pages)`：
   平台有按鈕（`PlatformCapabilities.buttons`，沒有 `capabilities` 的原生平台視為有）而且取得到
   發起人時，一則訊息帶 ◀ ▶ 按鈕，只有發起人按得動、`PAGE_TIMEOUT_SEC` 後停用；其他情況每一頁
   依序送出（上限 `MAX_PAGES`，截掉的頁數寫在最後一頁）。沒有嵌入訊息的平台由
   `_chat_platform.flatten_embed` 把同一張卡片攤成「標題／描述／名稱: 值／頁尾」，不另寫文字版。
   兩個模組都不 import `discord_bot`；送出那一步由呼叫端注入。
5. **儀表板的指令主控台**：`dashboard` 是一個不需要憑證檔的平台（`_platform_runtime.CREDENTIAL_FREE_PLATFORMS`），
   開著時 `start_platforms.py` 照常替它起一個 transport-only 行程。頁面 → `dashboard_server` 的
   `POST /api/console`（`Host` 擋 DNS rebinding、每次啟動產生的權杖、`Origin`、JSON 四道關卡；只在綁
   loopback 時開）→ `_dashboard_console.submit_request` 在 `state/dashboard/` 的收件夾一則一檔原子寫入 →
   `dashboard` 行程的 `DashboardTransport.run` 輪詢讀走並刪除 → 斜線寫法換成一對一的文字指令 →
   `dispatch_external_message`（身分由 `resolve_identity` 對 `platforms.dashboard.owner_user_ids` 判，發話者是
   `local`）→ 回覆經 `append_message`／`revise_message` 寫進寄件檔（`CONSOLE_OUTBOX_FILE`，跨行程檔案鎖＋原子
   重寫，每則帶 `rev`）→ 頁面帶著看過的 `rev` 輪詢 `GET /api/console`。兩個檔的路徑明指 `dashboard` 平台，
   不跟著儀表板行程自己的 `--platform` 走。權杖**不在頁面裡**：只在儀表板啟動時於 stdout 印一次
   `http://<位址>:<埠>/#token=<權杖>`，頁面從 `location.hash` 讀進 sessionStorage 再從網址列拿掉。

## 5. 擴充點

| 要新增 | 動這些檔案 |
| --- | --- |
| 斜線指令 | `axiomatic/discord_bot.py` 指令樹；同步 `axiomatic/_help_strings.py`（三語）、`README.md`、`COMMANDS.md`、`docs/commands_*.md`；再跑 `py -3 axiomatic/gen_command_docs.py` 重建 `commands/*.md` 與機器可讀的 `commands/commands.json`（編輯說明放 `NOTES` / `COMMAND_NOTES`）。操作主機的指令歸入 `_OWNER_ONLY_GROUPS` 的群組 |
| 批次設定鍵／bot 設定鍵 | `axiomatic/_batch_config.py` 或 `axiomatic/_bot_config.py` 的 `_COERCERS`；bot 設定鍵同時寫進 `bot_config.example.json`（使用者會打開的那一份，常調的才放）與 `docs/config.md`（巢狀鍵用 `區段.鍵` 的寫法），`test_docs_sync` 兩向對帳文件與範本／載入器預設 |
| webrunner 事件 | `_webrunner_shared.emit_event` 發出 ＋ `discord_bot._handle_event` 接住（`test_webrunner_shared.py` 兩邊對帳） |
| DOM／產圖行為 | 共用的放 `axiomatic/_webrunner_shared.py`；driver 專屬的兩個變體都要改 |
| 跨行程檔案 | 原子寫入，並同時加進 `CLAUDE.md` 原子寫入清單與 `test/test_atomic_writes.py` 的 `_CROSS_PROCESS_CONSTANTS`；新的根目錄檔案要分類為追蹤的專案資產或 gitignored 的執行期產物（`test/test_gitignore_coverage.py`） |
| 外部 API | `axiomatic/_external_apis.py`（唯一外送出口 `_http_json`，由 `_http_get_json`／`_http_post_json` 呼叫）＋ `axiomatic/verify_external_apis.py` |
| 對話平台 | 新增 `axiomatic/_<平台>_transport.py`，列進 `_chat_platform.TRANSPORT_MODULES`，在 `_bot_config` 的 `_DEFAULT_PLATFORMS` / `_PLATFORM_COERCERS` 各加一列，憑證檔照 `<平台>_bot_token.md` 的約定命名（連同範本與 `.gitignore`、`test_gitignore_coverage._IGNORED_RUNTIME`；不連任何外部帳號的平台改列進 `_platform_runtime.CREDENTIAL_FREE_PLATFORMS`，`test_platform_transports` 兩向對帳），並在 `docs/platforms.md` 寫使用說明。要讓延後的回報（`/run in`、斷網接續、排程回報）回到原對話，transport 要實作 `conversation_for(platform_chat_id)`；送不出去時丟 `_chat_platform.DeliveryFailed`，連線恢復時呼叫 `TransportContext.on_recovered`，擁有者的回覆才會先留著、之後補送 |
| 使用者說明（README） | 四份 README 一起改：章節用 `<!-- section: <key> -->` 標記對齊，指令表四份逐字相同，切換器四份互連；數字引用在 `test_docs_sync._README_NUMBER_PATTERNS` 每種語言各一組。簡體與日文那兩份整份豁免語言守門，名單同時列在 `test_language._NON_TRADITIONAL_MARKDOWN` 與 `audit_simplified_chars.DELIBERATE_FILES`（兩向對帳） |
| 桌面控制功能 | `axiomatic/_gui_control.py`，錯誤以泛用訊息的 `GuiError` 拋出 |
| 狀態類回覆／長清單 | 用 `_reply_card.card(...)` 組卡片（不自己挑顏色、不自己處理長度上限）；超過一張卡片就交給 `_reply_pager.send_paged`，**不要自己傳 `view=`**——transport 會安靜地丟掉不認得的引數，使用者只看得到第一頁。翻頁按鈕之外的按鈕（會做事的那種）要在 callback 裡重新套擁有者閘與角色閘，因為元件互動不經 `tree.interaction_check` |
| prompt 文字／presence 規則 | `bot_prompts/`（由 `_bot_prompts.py` 載入）；`presence_games.json`、`presence_music.json`、`presence_rpc.json`（各自的 `.example.json` 是範本） |

## 6. 跨專案邊界

- **瀏覽器函式庫**：單一 `axiomatic/webrunner_je_only.py` 入口；最低版本 `je_web_runner>=0.0.95`。`_webrunner_location.py` 依序解析環境變數、`webrunner_path` 設定、同層工作樹與已安裝套件；未設定且沒有工作樹時直接使用套件。
- **桌面函式庫**：最低版本 `je-auto-control>=1.0.4`。`axiomatic/_gui_control.py` 將辨識健康、語言、多擊、拖曳與鍵名交給函式庫；測試停用它的 pytest 外掛。
- **變異測試的探針腳本**：`axiomatic/mutation_harness.py` 是被 repo **外**的一次性腳本
  import 的骨架；快照目錄預設在系統暫存區底下，可用 `AXIOMATIC_MUTATION_SNAPSHOT_DIR`
  覆寫。repo 裡刻意不放那些一次性腳本。
- **外部服務**：出圖服務（瀏覽器操作）、對話平台、外部圖庫／web API、Dorossi 對話後端
  （多種後端）、Windows 工作排程器。

## 7. 設計約束

以下只是摘要，正本是 `CLAUDE.md`：

- bot 與 webrunner 不得互相 import，只透過磁碟檔案與被動共用模組溝通（「Module boundaries」）。
- todo 檔換行分隔、不切逗號，`todo_character2.md` 的空行具位置意義（「todo file format」）。
- 操作主機的指令只限擁有者，以群組制 `_OWNER_ONLY_GROUPS` 在派發前把關（「Host control is owner-only」）。
- 送往對話平台的字串不得含外部服務名、主機路徑、PID 或原始例外文字；擁有者例外走
  `_owner_detail` 單一決策點；憑證值在任何表面都不得送出（「Secrecy」）。
- 所有中文使用台灣繁體詞彙，由 `test/test_language.py` 守門（「Language」）。各生成 profile 的佇列與備援提示詞是使用者資料，掃描時依 `generation_config.json` 與範例設定排除其路徑，包含尚未啟用的 profile。
- Windows 上不得用 `os.kill(pid, 0)` 判斷行程存活（「Windows PID liveness」）。
- 跨行程檔案一律同目錄暫存檔 → `os.replace` 原子寫入（「Atomic writes for cross-process files」）。唯一刻意的例外是
  批次寫 todo 佇列：`write_todo_characters` **就地覆寫**（換掉 inode 會讓開著佇列檔的編輯器每次 pop 都跳重新載入），
  寫到一半被砍時由 pop 日誌的 `written` 補完；讀改寫仍在 `file_lock` 裡，bot 的佇列編輯與批次的 pop 共用
  `todo_character1` 那一把鎖。
- 文字 I/O 一律明寫 `encoding="utf-8"`，產生 Python 子行程時同時設定 `PYTHONIOENCODING`（「Text I/O always names its encoding」）。
- 每次變更：冒煙 import、新斜線指令同步五份文件、`requirements.txt` 只設下限不釘版本、保留直譯器
  探索順序（「Definition of Done」）。
- commit 不得透露作者身分、逐檔 `git add`；憑證檔永不進版本庫，
  新的根目錄執行期檔案必須分類（「Git Commits」）。
- 新工作一律放 `axiomatic/`；測試一律放 repo 根目錄的 `test/`，不放回套件（「Project structure」）。

## 8. 何時更新本檔

- 新增、刪除或改名一個長駐模組、被動共用模組或啟動器，或其職責改變；
- 進入點、回傳碼契約、磁碟契約的種類，或 bot↔webrunner 的溝通方式改變；
- 擴充點（§5）的位置改變，或出現新的跨專案相依；
- `CLAUDE.md` 的硬規則新增、刪除或改名。

本檔只寫總覽；單一模組的細節與陷阱寫在該模組自己的 docstring 與對應的測試裡。


Dorossi tuning now resolves model aliases across providers and stores the matching provider with the model. Running calls retain their snapshot; subsequent rounds re-read model and effort. The second CLI receives model_reasoning_effort through its config override. _claude_local_usage.py reads local transcript usage and deduplicates repeated blocks and copied histories. A local SQLite index holds only identifiers, timestamps and counters, and resumes at complete-line offsets. The report keeps bot and all-session totals separate; cache tokens are included and API-rate estimates never imply subscription charges.

`/locate gone` 的圖片樣板以選填 `template` 附件傳入，`target` 可填門檻（預設 0.9），文字／視窗仍須有目標。安裝下限是 Python 3.13；排程狀態依主控台輸出代碼頁解碼，無主控台才退回 OEM。

Windows 子行程由 `_process_job.py` 的工作物件管理，先指派、再以具名事件放行。CLI 保留 stdin/stdout；背景程式使用合作式閘門保留腳本及 PID 身分。關閉工作物件會清掉自己的子孫，不清掃其他瀏覽器。例外是 `/host sh run` 與背景工作的直譯器：它們用一般的 `subprocess.Popen` 起、**不經**工作物件，正常結束時指令啟動的程式照一般 shell 的行為留著，只有逾時與 `/host sh stop`／`job_stop` 用 `_kill_tree` 砍整棵樹（市集版 `pwsh` 本來就不在工作物件裡，經工作物件的話逾時砍不到指令）；輸出由 `_gui_control._pump_output` 以不阻塞的方式讀（`PeekNamedPipe`／`select`），直譯器結束後最多再收 `SHELL_DRAIN_GRACE_SEC` 就停手。`_reply_confirm.py` 提供 60 秒確認／取消，執行前重新套用權限閘。後端號誌等待與 API 呼叫均可立即中止；日誌經管線附加寫入。桌面多擊、拖曳、鍵名與辨識狀態皆委派函式庫。

一般後端隨父行程結束清理；由 bot 啟動的獨立批次會持有自己的不繼承工作物件 handle，保留 bot 重啟後重新收養的能力。明確停止透過 `TerminateJobObject` 結束整組，批次結束後不留瀏覽器子孫。單圖伺服器回傳 `RC_SERVED_ONESHOT`，批次監督者計為零進度而重生，單圖收尾不重生批次。

額度對話框驗證保留無焦點事件退路，另驗證有焦點 modal 收到可信任 Escape；真 DOM 共 136 項。單一入口的驗證提示與操作文件同步，工作物件、回覆確認及依賴下限均有回歸。

### Presence-only startup

`--presence-only` is a process startup mode for Discord. The supervisor forwards it to every child restart. The bot reuses its presence initialization and probe loop, including local RPC, and blocks command and reaction entry points except the commands in `_PRESENCE_ONLY_COMMANDS` (today only `/3d`, which posts a 3D model link); before the presence start it trims the command tree to that set and syncs it through `_sync_slash_commands`, the same helper the full start uses. Ready and resumed events cannot restore batch or conversation jobs in this mode. The flag describes the Discord bot only and does not limit generation: registration writes it into the Discord bot task alone and registers the other platforms and the batch as usual (scope follows `--bot-only` / `--batch-only`, and `install()` refuses it without the bot). Nothing is disabled any more. An older version disabled every other task, and a task disabled that way stays disabled until `--install` registers it again (`/F`, `Enabled=true` in the XML); `wake_autostart.py` points that out when `/Run` is refused (`_task_disabled` reads `Settings/Enabled` from the task XML, because the `/V` status column follows the system language). Wake validates the stored mode of the Discord task and then wakes the selected scope, everything by default. Generation profiles go only to the other woken tasks, and a running presence-only bot (`_is_presence_only_bot`: a bot-chain script whose command line carries the flag) never blocks a profile, since it accepts no `/run`. `--presence-only` with `--batch-only` is a parser error.

In full mode, `--no-chat` and `--no-mention-replies` (Discord only, `_supervisor.add_bot_reply_arguments`) make this instance skip `/chat` interactions and native mentions respectively, for several hosts sharing one bot account. The command registration is shared by every instance of the account, so `/chat` stays registered and the switch only governs local dispatch (`_tree_check` refuses it before autocomplete, metrics and audit; the mention check sits in `on_message`, because other transports call `_handle_mention` directly for their own text). The supervisor forwards the flags to every child start; autostart registration writes them into the Discord bot task only.

產圖設定範例見 `docs/config.md`；分段啟動指令見 `docs/setup.md`。`docs/workflow.md` 的預設佇列名稱對應目前 profile 的 todo 與 fallback 路徑。四語 README 提供相同啟動指令。
