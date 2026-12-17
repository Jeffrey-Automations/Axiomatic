# 安裝與啟動

這一頁是**全新 clone 到 bot 上線**的完整路徑。照順序做完就會有一個能用的機器人。

預設會先接起有原生斜線選單的那個平台；要同時接第二、第三個平台（一個平台一個
行程）請接著看 [其他對話平台](platforms.md)。

## 0. 先決條件

| 需要 | 為什麼 | 沒有的話 |
|---|---|---|
| **Windows 10/11** | 桌面自動化、Chrome 視窗、工作排程器都是 Windows API | 其他平台上大部分功能不會動 |
| **Python 3.13+** | 建議用 `py -3` 啟動器 | — |
| **Google Chrome** | webrunner 用 Selenium 驅動真的瀏覽器 | 批次產圖用不了 |
| **至少一個聊天平台的 bot 帳號與 token** | bot 要有地方上線；預設是有原生斜線選單的那個平台 | bot 起不來 |
| **出圖服務的帳號** | webrunner 要登入才能產圖 | 批次產圖用不了 |

下面四項是**選用**的，缺了只會少一組功能，不影響其他部分：

| 選用 | 給哪個功能 | 怎麼裝 |
|---|---|---|
| 對話後端 CLI（`claude` 之類） | `/dorossi` 對話問答的 `claude_code` 後端 | 裝好它自己的 CLI 並登入；或改用 `api` 後端（`ANTHROPIC_API_KEY` 環境變數） |
| 公開聊天的 API 金鑰 | 非擁有者標記 bot 的單輪聊天與擁有者的 `/chat` | 設 `NVIDIA_API_KEY` 環境變數，或用 `NVIDIA_API_KEY_FILE` 指到 repo 外的純文字金鑰檔 |
| Tesseract OCR | `/screen text`、`/locate text` 之類的畫面文字辨識 | 裝 Tesseract，或設 `TESSERACT_CMD` 指到它的 exe |
| Discord 桌面版 | 本機 Rich Presence（把你自己的狀態換成正在跑的遊戲／音樂） | 開著並登入，再填 `presence_rpc.json` |

## 1. 取得原始碼並安裝相依套件

```powershell
git clone <this repo> Axiomatic
cd Axiomatic
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```{note}
兩個啟動器（`start_webrunner.py`、`start_discord_bot.py`）的直譯器探索順序是：
本機 `.venv` → `py -3` → `sys.executable`。先建好 `.venv` 能讓全新 clone
「直接就能跑」，之後也不必每次都先 activate。
```

## 2. 建立預設平台的 application 與 bot

以下是有原生斜線選單的那個平台（Discord）的步驟。其他平台各自的取 token 方式
寫在 {doc}`platforms`。

1. 到 <https://discord.com/developers/applications> → **New Application**。
2. 左邊 **Bot** → **Reset Token** → 複製那一串。**它只會顯示一次。**
3. 同一頁往下，打開兩個特權 intent：
   - **MESSAGE CONTENT INTENT** — `!` 與 `@bot` 相容層要讀訊息內容；
   - **PRESENCE INTENT** ＋ **SERVER MEMBERS INTENT** — 狀態鏡像要用。
     沒開的話 bot 啟動時會直接丟 `PrivilegedIntentsRequired`。
4. 左邊 **OAuth2 → URL Generator**：scope 勾 `bot` 與 `applications.commands`
   （沒有第二個就不會有斜線指令），權限至少勾 **Send Messages**、
   **Attach Files**、**Read Message History**。用產生的網址把 bot 邀進你的
   伺服器。
5. 在 Discord 的 **設定 → 進階 → 開發者模式** 打開，之後才能右鍵複製 ID。

## 3. 複製範本、填好設定

repo **刻意不帶**任何憑證或設定實檔——它們全部在 `.gitignore` 裡。每一個都有一份
`*.example.*` 範本，第一步就是複製它：

```powershell
copy auth.example.md                auth.md
copy discord_bot_token.example.md   discord_bot_token.md
copy bot_config.example.json        bot_config.json
# 以下選用
copy telegram_bot_token.example.md  telegram_bot_token.md
copy presence_games.example.json    presence_games.json
copy presence_music.example.json    presence_music.json
copy presence_rpc.example.json      presence_rpc.json
```

### `<平台>_bot_token.md` — 各平台的 bot token

憑證檔的命名是約定：一個平台一個檔，`<平台>_bot_token.md`。整個檔案就是 token，
或者一行 `Token: <值>`。

預設平台（有原生斜線選單的那一個）的 `discord_bot_token.md` 是**必填**，沒有它
bot 不會啟動（會印一行說明叫你複製範本，不是 traceback）。其餘平台的 token 檔
**不存在或是空的就等於那個平台關著**——那是缺席，不是失敗。要同時接第二個平台
請看 {doc}`platforms`。

### `auth.md` — 出圖服務帳密

兩行，以**第一個冒號**分隔（所以密碼裡可以有冒號）：

```
username: your-account@example.com
password: your-password-here
```

**批次產圖需要**。缺了的話 webrunner 會印一行說明並乾淨結束（rc=5），監督者認得
這個回傳碼並直接收工，不會無限重生。

### `bot_config.json` — bot 執行期設定

範本裡每一個鍵上面都有一段 `_..._comment` 說明。**最少要填兩個**：

| 鍵 | 怎麼拿 |
|---|---|
| `channel_id` | 右鍵你要用的頻道 → 複製頻道 ID。限頻道指令只在這裡生效。 |
| `owner_user_id` | 右鍵自己的名字 → 複製使用者 ID。操作主機的指令群與 `/dorossi` 只認這個 ID。 |

兩個都留 0 的話 bot 啟動時會擋下來並告訴你缺什麼。`owner_user_id` 沒填時，
桌面控制那一整群指令對**所有人**一律拒絕——那是刻意的 fail-closed 預設。

其餘的鍵都有堪用的預設值，可以之後再調；完整清單見 {doc}`config`。

### presence 三個檔（選用）

不複製就是整組停用，不影響其他功能。細節見 {doc}`config`。

### 佇列與提示詞檔（產圖才需要）

四條佇列（`todo_prompt.md`、`todo_character1.md`、`todo_character2.md`、
`todo_undesired.md`）通常由 bot 的 `/todo prompt add`、`/todo char1 add` 這類指令寫，不必手動建立。每一條佇列空掉
時，webrunner 會退回同名的 fallback 檔（`prompt.md`、`character1.md`、
`character2.md`、`undesired.md`）。想直接跑批次而不透過 bot，就把這幾個 fallback
從範本複製過來再填：

```powershell
copy prompt.example.md      prompt.md
copy character1.example.md  character1.md
copy undesired.example.md   undesired.md
```

格式是**一行一筆**，不切逗號——一筆裡面可以有逗號。`todo_character2.md` 是
**位置對應**的：空白行代表「這一對不要第二個角色」，所以它的空行要保留。

## 4. 啟動 bot

```powershell
py -3 start_platforms.py         # 把每個開著的平台各起一個行程
py -3 start_discord_bot.py       # 或者只起預設平台那一個
```

**一個平台一個行程**：`start_platforms.py` 讀設定，對每個「開著而且填了憑證」的
平台各起一支監督者；`--list` 只列出哪些會起來、哪些不會與原因。要指定單一平台就
`py -3 start_discord_bot.py --platform <名稱>`。詳見 {doc}`platforms`。

多台主機共用同一個 Discord bot 帳號時，負責回覆的主機照常啟動，其餘主機執行：

```powershell
py -3 start_discord_bot.py --platform discord --no-chat --no-mention-replies
```

`--no-chat` 關閉該實例的 `/chat` 回覆，`--no-mention-replies` 關閉 bot 被標記時的回覆。
兩個選項可分開用、只支援 Discord 平台，監督程式重啟 bot 時會沿用；`start_platforms.py`
不轉交它們，所以那台主機的 Discord 行程要直接用 `start_discord_bot.py` 起。要變更執行中的
實例，請以新參數重新啟動該主機的監督程式。若使用登入自動啟動，用
`py -3 install_autostart.py --install --no-chat --no-mention-replies` 重新註冊：選項只寫進
Discord 平台那一筆 bot 工作，下次登入或透過 `wake_autostart.py` 叫醒該工作時就會套用。

`start_discord_bot.py` 是**監督式啟動器**：bot 崩潰就重啟，第一次等 5 秒，若
60 秒內又崩潰則退避加倍（上限 300 秒），活滿 60 秒就重置回 5 秒。不要把它改成
固定間隔重啟——壞掉的 token 在緊密迴圈裡會狂打平台的連線端點而被封鎖。

兩種情況啟動器會**直接收工而不重試**，因為重試不會有結果：

- **已經有一個 bot 在跑**（單一實例鎖擋下來，rc=3）；
- **設定還沒填好**（rc=5）——訊息會說缺哪一個檔、該複製哪個範本。

bot 上線後在設定的頻道打 `/help` 看完整指令清單（可選 `tw` / `cn` / `en`）。
在有原生斜線選單的平台上，斜線指令要幾分鐘才會出現，這是平台端的同步延遲。

## 5. 啟動批次產圖

兩種方式**擇一**（不要同時用，會搶 Chrome profile 鎖）：

1. **從聊天平台**：在設定的頻道打 `/run`。
2. **獨立啟動器**：

   ```powershell
   py -3 start_webrunner.py          # 單一 je 入口
   py -3 start_webrunner.py je       # je 變體
   ```

   或者用一鍵入口 `py -3 run_batch.py`，它會先做前置檢查、印出這一輪的計畫，
   再交棒給 `start_webrunner.py`。

```{warning}
不要同時跑 `start_webrunner.py` 和 bot 的 `/run`——兩者都會 spawn webrunner，
會搶 `.chrome_profile/` 的鎖；bot 的 `/run` / `/stop` 還會「全機清掉所有
Chrome」，而它不知道獨立啟動器的子行程。
```

第一次跑會開一個真的 Chrome 視窗去登入並儲存 session（`.chrome_profile/`，
gitignored）。之後就不必再登入。

## 6. 確認可以動

```powershell
# 從 repo 根目錄做 import 煙霧測試，應印出 OK
py -3 -c "import sys; sys.path.insert(0, 'axiomatic'); import discord_bot, webrunner_je_only; print('OK')"

# 隔離的瀏覽器驗證（不碰正式設定檔與正式 profile）
py -3 axiomatic/verify_browser.py

# 整套測試
py -3 -m pytest
```

## 7.（選用）開機自動啟動

```powershell
py -3 install_autostart.py --install    # 註冊（可重複執行，冪等）
py -3 install_autostart.py --status     # 看目前註冊了什麼
py -3 install_autostart.py --remove     # 移除
```

它在 Windows 工作排程器底下註冊的是「現在開著的東西」：**每個開著的平台各一筆**
（`\Axiomatic\Bot-<平台>`），加上批次那一筆（`\Axiomatic\Batch`）。觸發條件是
**目前這個使用者登入時**。為什麼不是「開機時」：批次要開一個
有桌面的 Chrome 視窗，而開機觸發的工作跑在 session 0、沒有互動桌面，Chrome 在
那裡起不來。代價是機器重開後停在鎖定畫面、沒有人登入的話工作不會觸發。

已經註冊過的話，`py -3 wake_autostart.py` 可以直接從排程器叫醒**已註冊的每一筆**，
拿到的環境和登入自動啟動那一份一樣。只要平台那幾筆就加 `--bot-only`，只要批次那一筆
就加 `--batch-only`。

要讓這一次叫醒的行程改用另一個產圖版本時，先執行
`py -3 wake_autostart.py --list-profiles` 查看名稱。停止所有平台的 bot、批次及其監督者
（`py -3 wake_autostart.py --stop` 會一次全部停掉，加 `--bot-only`／`--batch-only` 只停一側）後，執行 `py -3 wake_autostart.py --profile v4_5`，即可用 v4_5 叫醒已註冊的工作，也能
搭配 `--bot-only` 或 `--batch-only`。這個選擇**只管這一次**：叫醒起來的行程從頭到尾用
v4_5（含當機重生與 bot 用 `/run` 開始的批次），`generation_config.json` 不會被改寫，
之後的登入、重新開機與不帶 `--profile` 的叫醒都回到 `active_profile` 的預設；監督者本身
當機、在同一次開機與登入裡被排程器重新拉起來時沿用這一次的版本。完整規則見 {doc}`config`。
在終端機直接執行 `py -3 wake_autostart.py` 而不帶 `--profile` 時，會先列出版本讓你選
（Enter 用預設），效果與 `--profile` 相同；排程器等非互動執行或已有行程在跑時不會詢問。

先只叫醒 bot、稍後再開始產圖時，可依序執行：

```powershell
py -3 wake_autostart.py --list-profiles
py -3 wake_autostart.py --profile v4_5 --bot-only
```

第一行只顯示版本，`*` 是預設。第二行用 v4_5 啟動已註冊的平台 bot；之後用 `/run` 開始
產圖，bot 開始的批次沿用 v4_5。bot 已經在跑時再執行 `--profile v4_5 --batch-only`，只有在
確認監督批次的那個 bot 也用 v4_5、而且沒有其他本專案行程（含別的平台的 bot）在跑時才會只叫醒
批次，否則照樣拒絕。若要改成其他版本，須再次停止所有平台 bot、
批次及監督者（`py -3 wake_autostart.py --stop`）。`--list-profiles` 與 `--profile` 不能同時使用。列出名稱成功只表示設定
可列舉，不代表排程已註冊、提示詞已備妥或網站支援所有設定。

## 建置本文件（選用）

```powershell
pip install -r docs/requirements.txt
py -3 -m sphinx -b html docs docs/_build/html
```

完成後開 `docs/_build/html/index.html`。

### 只啟用狀態偵測與更新


```powershell
py -3 install_autostart.py --install --presence-only
py -3 start_discord_bot.py --platform discord --presence-only
py -3 wake_autostart.py --presence-only
```

使用 `--presence-only` 讓 Discord 的 bot 只執行本機狀態偵測、bot 活動更新與本機 RPC。這個行程不受理指令（`/3d` 除外，它只貼 3D 模型網址），也不做批次監督與排程，自己不產圖。此旗標只支援 Discord，也只說明 Discord 的 bot，不限制批次產圖：註冊時只寫進 Discord 那一筆 bot 工作，其他平台與批次照常註冊、照常啟用，所以登入後批次照常產圖。叫醒時先確認 Discord 工作已註冊為此模式，再依 `--bot-only`／`--batch-only` 叫醒對應的工作，預設全部叫醒；生成版本（`--profile` 或選單）只交給其他被叫醒的工作。只要平台 bot、不要批次就加 `--bot-only`；`--presence-only` 不能搭配 `--batch-only`。舊版註冊此模式時會停用其他登入工作，被停用的工作要再次以 `--install` 註冊才會恢復，叫醒時碰到會直接說明。直接執行 `start_discord_bot.py` 時省略旗標即可完整執行。
