# e3-sdk

[English](README.md) | 繁體中文

專為**陽明交大 E3** 及相容的台灣大專校院 **Moodle** 系統打造的無頭（Headless）、嚴格唯讀 Python SDK 與 CLI 工具。

本專案將 [EM3](https://github.com/elvisdragonmao/EM3)（Apache License 2.0）經過實測驗證的 API 邏輯與協議知識抽離出來，完全去除 React / DOM / 瀏覽器狀態耦合，可用於一鍵 Git 版控課程備份、定時增量同步腳本、自動化工具，以及 AI / MCP Tool 底層呼叫。

## 功能特色

- **無狀態 Core SDK（`e3_sdk.core`）**：以可實例化的 `MoodleClient(base_url, token)` 封裝連線狀態，支援 PHP 風格表單編碼（`a[0][b]=c`、布林轉 `1`/`0`）、`tool_mobile_call_external_functions` 批次打包、HTTP 200 JSON 錯誤判定、`/pluginfile.php` → `/webservice/pluginfile.php` 改寫與 token 附加，以及預設啟用的唯讀保護機制。
- **多校與認證支援**：內建 EM3 收錄的台灣大專校院站台清單、支援自訂 HTTPS 根網址（含 `/moodle` 子目錄路徑）、帳密登入（`/login/token.php`）、SSO 單一登入（`admin/tool/mobile/launch.php` 搭配 passport 與 MD5 校驗），以及選用 `browser-cookie3` 讀取本機 session。
- **完整領域層（`e3_sdk.domains`）**：
  - `courses`：解析交大 / 中正課號與學期、自動過濾個人測試區課程（`ICT.0112-NN`）、剝離過大的 Base64 SVG 縮圖、讀取不含 `{mlang}` 雜訊的角色代碼。
  - `materials`：教材檔案清單、補抓 `mod_folder_get_folders_by_courses` 遺漏的資料夾說明與內嵌檔案、保留 `filepath` 子目錄結構、一律依副檔名判斷檔案類型、支援 `core_course_get_updates_since` 增量更新檢查，並明確標記略過 `mod_supervideo`。
  - `assignments`：作業說明、教師附檔、開放與截止時間（標記凌晨 `00:00` 慣例）、遲交判定、個人繳交與教師回饋，以及 Moodle `filetypeslist` 群組展開。
  - `announcements`：新聞公告、Q&A 討論區與全站公告（`forumid=1`），依 `parentid` 重組討論串、清理交大作者系所前綴、辨識 E3 內部連結。
  - `grades`：跨課總覽成績與單課成績項目（學生帳號自動帶入 `userid`）。
  - `quizzes`：測驗設定、作答紀錄、檢閱 HTML 結構化解析、題目清理與限制規則（嚴格禁止呼叫 `mod_quiz_get_attempt_data`）。
  - `mail`：支援 `local_dcpcmail`（陽明交大）與 `local_mail`（中正）唯讀讀取介面。
  - `teaching`：教師 / 助教權限判定、透過 `core_grades_get_gradable_users` 補齊真實學號與失效選課名單、全班繳交打包與 UTF-8 BOM / Big5 CSV 處理。
  - `timetable` 與 `notifications`：交大 / 中正節次表與解析、交大公開課綱 API、行事曆待辦與近期事件、唯讀彈出通知查詢。
- **歸檔與 Git 同步層（`e3_sdk.archive`）**：HTML 清理與轉 Markdown（含裸網址補連結與本地資產相對路徑改寫）、限制併發數的串流大檔下載（預設 4 執行緒）、增量同步狀態紀錄，以及依 `[course](type): msg` 格式分批產生的 Git commit。
- **互動式 CLI 瀏覽器與本地快取（`e3`、`e3 open`、`e3 cache`）**：在 TTY 下直接執行 `e3` 會開啟按鍵零阻塞的雙欄 TUI（非 TTY 則印出說明），無頭領域查詢統一收斂於 `e3 get ...`（純靜態輸出或 `--json`）。附 spinner / loading 狀態、Moodle `call_many_safe` 原生 batching、游標暫停 `250ms` 後才觸發的單槽視窗 batch 預載，以及僅限 CLI 層的兩層唯讀快取（L1 記憶體 + L2 SQLite `0600` + zlib 壓縮 + 分級 TTL + TUI SWR；可加 `--no-cache` 跳過）。實測 NYCU E3（唯讀，20 門課、21 個論壇、59 則討論）：

  | 項目 | 優化前 | Batching / Inline 後 | 快取命中（L2 SQLite / L1） |
  | :--- | ---: | ---: | ---: |
  | `get_all_announcements`（`all_pages=True`, `qa=True`） | `4.634s` (24 req) | `3.254s` (4 req) / `0.637s` (2 req)\* | `3.4ms` / `1.5ms` (0 req) |
  | 公告預覽切換（10 則新貼文） | `1.755s` (10 req) | `0.145s` (1 req) | — |
  | 課程預覽切換（5 門新課） | `0.463s` (10 req) | `0.000s` (0 req) | `0.000s` (0 req) |
  | `get_course_materials`（單課） | `0.311s` (2 req) | `0.180s` (1 req) | — |
  | `get_enrolled_courses` | `2.885s` (2 req) | `0.302s` (2 req) | `1.4ms` / `0.6ms` (0 req) |
  | 成績總覽（Grades overview） | `0.523s` (3 req) | `0.412s` (3 req) | `0.8ms` / `0.7ms` (0 req) |

  \* `0.637s` (2 req) 為同一輪 benchmark 中 `site_info` 與 `get_enrolled_courses` 已於 L1 命中時的冷公告查詢耗時。

## 安裝

一鍵安裝腳本（macOS / Linux；若尚未安裝 `uv` 會自動安裝）：

```sh
curl -LsSf https://raw.githubusercontent.com/ericshen19555/e3-sdk/main/install.sh | sh
```

或直接使用 `uv` 全域安裝：

```sh
uv tool install --upgrade "e3-sdk[cli] @ git+https://github.com/ericshen19555/e3-sdk.git"
```

開發者 / 貢獻者本地環境：

```sh
uv sync --extra dev          # 安裝核心 SDK、CLI、pytest 與 mypy
uv sync --extra cookies      # 選用：安裝 browser-cookie3 讀取瀏覽器 cookie
```

執行期核心依賴僅包含 `requests` 與 `beautifulsoup4`。

> **Windows / WSL2**：建議在 WSL2 搭配 Windows Terminal 執行 `e3`，即可使用完整的互動式 TUI。開啟 WSL interop 時，剪貼簿複製（文字與檔案）及開啟網址／本機檔案會自動橋接至 Windows 宿主機。建議將 `e3 archive` 歸檔目錄放在 WSL 原生 Linux 檔案系統（例如 `~/...`）而非 `/mnt/c/...`，以維持最佳 Git 效能。

## 快速開始

```sh
# 列出內建支援的學校站台
uv run e3 sites

# 互動式帳密登入，儲存 Token 供後續指令使用
uv run e3 login --site nycu --username YOUR_ID

# 輸出 Token 給 Shell pipeline，不儲存本機憑證
uv run e3 login --site nycu --username YOUR_ID --print-token

# SSO 登入流程（例如中正 eCourse2）
uv run e3 sso --site ccu

# 開啟互動式 TUI 瀏覽器（亦可指定課程 `uv run e3 open [COURSE]`）
uv run e3

# 無頭領域查詢（靜態輸出或 --json）
uv run e3 get grades --json
uv run e3 get announcements --short

# 互動式歸檔設定精靈（建立 ~/.config/e3-sdk/config.toml 與登入設定）
e3 archive init

# 檢視生效設定、查看預設註解模板或編輯 config.toml
e3 config show
e3 config show --default
e3 config edit

# 執行課程歸檔（預設讀取 ~/.config/e3-sdk/config.toml，TTY 下會詢問 [y/N]，
# 內建 <output_dir>/.e3-archive.lock 防重入鎖；加 -y/--yes 可略過確認）
e3 archive

# 安裝跨平台背景定時同步（systemd / launchd / Task Scheduler）
e3 schedule install --every 30m
e3 schedule status
e3 schedule uninstall

# 直接呼叫唯讀 Moodle Web Service 函式
uv run e3 ws core_course_get_contents courseid=25283

# 檢查或更新 CLI（uv tool Git 安裝）
e3 update --check
e3 update
```

### Shell 自動補全

確認 `e3` 位於 PATH 後，依使用的 Shell 執行對應指令。

```sh
# Bash
eval "$(e3 completion bash)"
# Zsh，需先執行 compinit
eval "$(e3 completion zsh)"
# Fish
e3 completion fish | source
```

將對應指令加入 Shell 啟動設定，即可在之後的工作階段使用補全。補全在本機執行，不需登入 E3。

### Python SDK 範例

```python
from e3_sdk.core import MoodleClient
from e3_sdk.domains import get_enrolled_courses
from e3_sdk.archive import ArchiveOptions, CourseArchiver

client = MoodleClient.login("https://e3p.nycu.edu.tw", "USER", "PASS")
for course in get_enrolled_courses(client):
    print(course["archive_path"], course["display_title"])

report = CourseArchiver(client, ArchiveOptions(output_dir="./my-e3-archive")).run()
print(f"下載 {report.files_downloaded} 個檔案，建立 {len(report.commits)} 筆 commit")
```

## 唯讀安全邊界

所有 SDK 與 CLI 操作預設 `read_only=True`：
- 不會儲存個人偏好設定、不星號 / 隱藏課程、不標記通知或公告已讀、不提交作業或開啟測驗作答。
- 主動封鎖看似讀取實則會改變作答頁面的 `mod_quiz_get_attempt_data`。
- 明確略過 `mod_supervideo`（未提供來源網址且現有 API 皆會寫入觀看進度）。

### TODO / 規劃中

- 提供 GitHub Actions 定時同步範本（適合同步至私有 repo）。

## 上游追蹤與授權

本專案沿用 **Apache License 2.0** 授權，詳見 [`LICENSE`](LICENSE)、[`NOTICE`](NOTICE) 與 [`scripts/upstream_manifest.json`](scripts/upstream_manifest.json)。

啟用 commit 前自動檢查上游 EM3 異動的 Git hook：

```sh
git config core.hooksPath .githooks
```

手動檢查上游白名單檔案異動（若有設定 `EM3_REPO` 會優先使用本機 clone，否則自動改用 GitHub Compare API）：

```sh
python3 scripts/sync_upstream.py --check --diff
```

若要提高 GitHub API 速率上限（60 → 5,000 req/hr），或指定本機 EM3 clone 進行離線檢查，可將 `.env.example` 複製為 `.env.local`（已列入 `.gitignore`）並填入 `GITHUB_TOKEN`（或 `GH_TOKEN`）及／或 `EM3_REPO`：

```sh
cp .env.example .env.local
```

Shell 環境變數會覆蓋 `.env.local` 設定；也可透過 `--remote` 強制走 GitHub API，或以 `--upstream /path/to/EM3` 指定本機路徑。
