# Packwright

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/xianhong1208/packwright/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/xianhong1208/packwright/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/xianhong1208/packwright)](https://github.com/xianhong1208/packwright/releases/latest)

**自架的建置伺服器：在網頁管理台裡，把 Python 後端和它的網頁前端打包成一個獨立執行的程式，或一個 Docker image。**

[5 分鐘上手](docs/quickstart.zh-TW.md) · [操作手冊](docs/manual.zh-TW.md) · [English](README.md) ·
[發展路線圖](ROADMAP.zh-TW.md) · [變更紀錄](CHANGELOG.md)

指定伺服器上的一個資料夾或一個 Git URL，Packwright 就用 [Nuitka](https://nuitka.net/) 把 Python 編成獨立執行檔、用 npm、yarn、
pnpm 或 bun 建置前端、把兩者打包在一起，還能把結果匯出成 Docker image `.tar.gz`；建置日誌即時顯示，並有專案與版本、帳號與角色權限。

![Packwright 首頁：依日期列出進行中與最近的建置、過去 30 天的統計與機器負載](docs/images/dashboard.png)

## 最新消息

**1.5.0**（2026-12-23）讓每次建置都附上 `SHA256SUMS`、manifest 與 CycloneDX SBOM，Packwright image 可以做 Docker 建置，編譯出來的
程式也不會再混入 Packwright 自己的套件。1.4.0 加入 webhook、排程建置、API token 與 `packwright.toml`。預設資料庫改了名稱，升級前請先看
升級說明。詳見
[CHANGELOG.md](CHANGELOG.md)，接下來的計畫見 [ROADMAP.zh-TW.md](ROADMAP.zh-TW.md)。

## 主要功能

- **四種打包模式。** 純後端（Nuitka）、純前端（任一 Node 套件管理器）、全端（前端產出作為 data 一起編進 Nuitka），以及 Docker
  輸出（打包成 image 並匯出 `.tar.gz`）。image 只裝程式的擴充模組實際會載入的系統函式庫，單一執行檔會壓縮；程式以非 root 使用者執行，煙霧測試找到的狀態資料夾會宣告成 volume，並附上保留資料的 `docker run` 建議指令；煙霧測試直接啟動 image，程式監聽的 port 和 image 對外的不同時會提醒。
- **快速建置。** 指定資料夾或 Git URL，系統會自己讀出專案內容：後端、前端還是全端、進入點、`package.json` 在哪、Python 版本與依賴
  群組。按一下就開始建置；所有設定仍可在 *All settings* 調整。
- **專案與版本。** 每次建置都歸到一個專案（同名稱、同來源）。專案頁列出所有版本，一個對話框就能建置新版本；版本從 Git tag、
  `pyproject.toml` 或 `package.json` 讀出，用在下載檔名、Docker image 的 tag，並寫進 `VERSION` 檔。專案由所有有建置權限的人共用。
- **每次建置都附校驗碼、manifest 與 SBOM。** `SHA256SUMS`、從哪個 commit 建了什麼，以及 CycloneDX 格式的內容清單：Nuitka
  編譯進去的套件、前端套件，還有 Docker image 的系統套件。產物過期後，仍可在建置頁下載。
- **本機路徑或 Git URL 來源。** Git 模式先把分支或標籤解析成一個 commit，只 checkout 那個 commit（記在建置上、顯示在建置旁），
  再用 `uv sync` 建立 `.venv`、打包，完成後清理工作區。URL 驗證做了 SSRF 防護、
  subprocess 一律用參數列表，每次 clone 都有逾時上限。
- **Git 憑證在管理台設定。** GitHub、GitLab 與自架服務的 token 加密儲存，依 clone URL 的主機自動選用；`.env` 裡不放任何密鑰。
- **給腳本與 CI 用的 API token。** 個人 token（`pwt_…`）以 `Authorization: Bearer` 開始建置、追蹤建置（含即時日誌
  WebSocket）、下載產物。每個 token 有範圍（`builds:read`、`builds:write`、`projects:read`）與最長一年的期限，只存雜湊值，
  永遠碰不到帳號與設定的端點，能做的也不會超過擁有者當下角色允許的。隨時可以在管理台撤銷。
- **push 或 tag 時自動建置。** 每個專案可以設定 GitHub、GitLab、Gitea 的 webhook，各有自己的密鑰（只顯示一次、加密儲存），
  每次送達都驗證：內容的 HMAC-SHA256、GitLab 的 secret token 或它的簽章。push 會建置被推上來的那一個 commit，只有符合
  webhook 分支與 tag 樣式的才建置，並以設定它的人的身分執行。ping、刪除與 `[skip ci]` 會回應但不建置，重複送達只建置一次，
  每次送達都列出結果。另有附 token 的通用網址，讓其他工具也能觸發建置。
- **排程建置。** 專案可以依 cron 排程、在自己的時區建置某個分支或 tag，以設定它的人的身分執行；儲存前管理台會列出接下來的
  執行時間。每次執行都建置分支當下指向的那一個 commit；專案有建置在跑時跳過，commit 與設定都和上次成功的建置一樣時也跳過
  （可關閉）；伺服器停機時錯過的不會補跑。每次執行的結果都列出來。
- **設定可以放在 repo 裡。** 原始碼根目錄的 `packwright.toml` 用管理台同樣的名稱設定建置（`[python] entry`、`[docker] port`
  ……）。檔案逐欄位優先於單次建置的修改與專案設定，讀的是要建置的那個 commit，而且不能放任何密鑰：未知的 key、型別錯誤、
  專案外的路徑與看起來像密鑰的內容，都會讓建置在第一個階段失敗，並指出 key 與行號。每次建置都會列出每項設定與它的來源，
  專案設定頁會把檔案設定的欄位標示為唯讀。附 [JSON Schema](docs/packwright.schema.json) 讓編輯器自動完成。
- **依份數保留產物。** 每個專案保留最近 10 次成功建置的產物，份數可以調整，放多久都能下載；更舊的會刪除，磁碟不會一直長大。
- **即時日誌與歷史。** 每個建置都透過 WebSocket 串流；完成的建置保留當時完整的設定，重新打包會做一模一樣的事。
- **通知。** 專案可以把建置結果送到 Discord、Slack 或任何接收 JSON 的網址：失敗的附上診斷，成功的附上花了多久。
- **發布到 Release。** 從 Git tag 建置成功後，檔案連同 SHA-256 與 SBOM 自動放到 GitHub 或 Gitea 的 Release；其他建置也能手動發布。
  新的 Release 預設是草稿，已發布的檔案不會被覆蓋。
- **推送 image。** Docker image 用同樣的方式推送到 Docker Hub、GHCR、Gitea 或私有 registry，標籤是版本號，也可以同時更新 `latest`。
- **重建更快。** 裝了 [ccache](https://ccache.dev/)，Nuitka 會重用沒變的 C 檔；同時進行的建置會分攤機器的核心。
- **帳號、角色、權限。** JWT session 與 refresh token 輪替、角色與權限、登入歷史與稽核日誌。首次啟動時建立管理員。
- **建置隔離。** 每個 Git 建置都用獨立的系統帳號執行：專案的程式碼讀不到 Packwright 的密鑰與資料庫，也讀不到其他建置的檔案。
- **可長期無人值守。** 背景排程定期回收工作區與匯出 image 的磁碟空間，systemd unit 或 Docker 讓服務保持常駐。

## 安裝

### 用 Docker

image 裡已經有建置需要的一切：Python 3.12 到 3.14 的 Nuitka 工具鏈、ccache、Node.js（npm，yarn 與 pnpm 透過 corepack）、git 與
docker CLI。

```bash
git clone https://github.com/xianhong1208/packwright.git
cd packwright
docker compose up -d
docker compose logs packwright | grep "bootstrap admin"   # 第一次登入的密碼
```

Packwright 保存的一切（資料庫、自動產生的金鑰、工作區、產出、建置快取）都在 `packwright-data` volume 裡，所以 `git pull` 後
`docker compose up -d --build` 就能升級，不會遺失資料。建置在容器裡以 uid 1000 執行。`docker-compose.yml` 裡有說明怎麼讓建置讀取
主機上的資料夾，以及（在信任所有帳號時）讓 Docker 輸出使用主機的 Docker。

### 從原始碼

**環境需求：** Python 3.13+、[uv](https://docs.astral.sh/uv/)、Node.js 22.12+（建置管理台與前端建置用）、Nuitka 需要的 C 編譯器，
以及 Docker（Docker 輸出用）。資料庫預設是本機 SQLite 檔；PostgreSQL 為選用（設 `DATABASE_URL`）。`pigz` 選用，可加速 image 壓縮。
ccache 選用但強烈建議：重建可以快好幾倍（**Machine** 頁會顯示有沒有啟用）。

```bash
git clone https://github.com/xianhong1208/packwright.git
cd packwright
uv sync                       # 後端相依
cd frontend && npm install && npm run build && cd ..
cp .env.example .env          # 選用;用 SQLite 完全免設定
```

## 快速開始

```bash
uv run python main.py         # 先套用 migration,再於 http://0.0.0.0:5018 提供服務
```

1. 開啟 `http://localhost:5018`，以 **`admin`** 登入，密碼在啟動 log 裡（`Created bootstrap admin 'admin' with generated
   password: …`）。密碼於首次啟動時隨機產生且只顯示一次：登入後請改密碼，或在首次啟動前設定 `BOOTSTRAP_ADMIN_USERNAME` /
   `BOOTSTRAP_ADMIN_PASSWORD`。
2. 要從伺服器上的資料夾建置，把 `LOCAL_SOURCE_ROOTS` 設成建置可以讀取的資料夾（留空則停用本機建置）。私有 repo 請在左側工具列的
   **Git credentials** 加入 token（GitHub、GitLab 或自架伺服器）。
3. 選 **New build**，給它資料夾或 Git URL，看一下快速建置讀出的內容，按 **Start build**。日誌即時串流；完成的程式可以在建置頁面
   下載，或匯出成 Docker image `.tar.gz`。

逐步操作教學見 [docs/quickstart.zh-TW.md](docs/quickstart.zh-TW.md)。

## 部署方式

- **Docker Compose**（見上方）：一個容器裝好所有建置工具，資料放在 volume。
- **系統服務：** `deploy/packwright.service` 是範例 systemd unit，調整其中的 `WorkingDirectory`、`ExecStart` 與 `PATH` 後執行
  `systemctl enable --now packwright`。
- **放在反向代理後面：** 前面放 HTTPS，轉送 WebSocket（`/ws/`）讓日誌即時更新，並把 `TRUSTED_PROXY_IPS` 設成代理的位址。
- **只能有一個 worker。** 任務狀態、WebSocket 連線與建置名額都在行程記憶體裡，所以只跑一個 uvicorn worker；`MAX_CONCURRENT_BUILDS`
  （預設 3）限制同時進行的建置數，其餘排隊。

所有設定都是環境變數，沒有任何必填項：大多數安裝會用到的設定與資料放在哪裡，見[運作方式](docs/how-it-works.zh-TW.md)；所有設定與
預設值見 [docs/configuration.md](docs/configuration.md)（英文）。

**安全性。** Packwright 會執行它所建置專案裡的建置指令，所以任何能啟動建置的人，都能在這台伺服器上執行程式碼：**帳號核准才是
真正的安全邊界**。用 Docker image 或以 root 執行時，每個 Git 建置都有[獨立的帳號](docs/manual.zh-TW.md#建置隔離)；其他情況仍用服務
帳號執行，Machine 頁會標示。URL 驗證、路徑限制、過濾過的建置環境與速率限制是縱深防禦，不是沙箱。請跑在隔離的主機上、前面掛 HTTPS，除非真的
有代理改寫 `X-Forwarded-For`，否則 `TRUSTED_PROXY_IPS` 保持空白。信任模型、已知限制與回報漏洞的方式見 [SECURITY.md](SECURITY.md)。

## 文件

| | |
|---|---|
| [5 分鐘上手](docs/quickstart.zh-TW.md) | 五分鐘完成第一次建置 |
| [操作手冊](docs/manual.zh-TW.md) | 管理台的每個頁面與流程、部署、疑難排解 |
| [運作方式](docs/how-it-works.zh-TW.md) | 建置經過哪些步驟、主要設定、資料放在哪裡、Git 憑證 |
| [設定參考](docs/configuration.md)（英文） | 所有設定與預設值 |
| [SECURITY.md](SECURITY.md)（英文） | 信任模型、已知限制、回報漏洞 |
| [發展路線圖](ROADMAP.zh-TW.md) | 已發布與接下來的內容 |

## 參與開發

環境設定、CI 會跑的檢查、分支與 commit 慣例、發布步驟見 [CONTRIBUTING.md](CONTRIBUTING.md)。變更紀錄見
[CHANGELOG.md](CHANGELOG.md)。

## 授權

[MIT](LICENSE)

### 第三方授權

Packwright 本身的程式碼是 MIT。它以獨立程式的方式執行 [Nuitka](https://nuitka.net) 來編譯 Python 專案。
Nuitka 是 **AGPL-3.0**,Docker 映像原封不動地附帶它,以及建置工具鏈(GCC、patchelf、ccache,GPL)。

Packwright 建置出來的程式**不受** AGPL 約束:Nuitka 的 *Runtime Library Exception*(Nuitka 套件內的
`LICENSE-RUNTIME.txt`)允許以任何授權散布編譯後的程式,包括閉源;GCC 的 runtime library exception
對它的執行期函式庫也是如此。AGPL 規範的是 Nuitka 本身,例如散布修改過的 Nuitka 時。
