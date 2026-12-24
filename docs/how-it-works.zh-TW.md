# Packwright 運作方式

[English](how-it-works.md) · [README](../README.zh-TW.md) · [全部設定項](configuration.md)

一個建置經過哪些步驟、大多數安裝會用到的設定、Packwright 把資料放在哪裡,以及 Git 憑證怎麼使用。所有設定與預設值見
[configuration.md](configuration.md)(英文)。

## 運作方式

```
管理台 (React + antd)  ──HTTP / WebSocket──▶  FastAPI
                                              │
   auth (JWT + RBAC) ── tasks ── monitoring   │
                                              ▼
                          build dispatcher ──▶ Nuitka / npm / Docker workers
                                              │  (git clone → uv sync → 打包)
                                              ▼
                          產物 + Docker image .tar.gz
```

- **來源。** 一個建置不是*本機路徑*(限制在 `LOCAL_SOURCE_ROOTS` 內)就是 *Git URL*。Git 模式會驗證 URL(拒絕 `file://`、`ssh://`、localhost、link-local、或帶帳密的 URL),把指定的 branch/tag 解析成一個 commit,只 checkout 那個 commit(記在建置上),Python 專案還會先建 `.venv` 再打包。git 只會送出 Packwright 裡存的憑證,絕不使用伺服器帳號自己的 git 設定或登入。
- **Token 注入。** 私有 repo 會依主機查出對應 token、解密,只在那一次呼叫 `git` 時,以限定在該 repo 來源的 HTTP 認證 header 交給它(經由 `GIT_CONFIG_*` 環境變數,所以也不會出現在命令列)。不會出現在網址、保存的建置設定或日誌,API 也不會回傳。
- **併發。** `MAX_CONCURRENT_BUILDS` 以 semaphore 限制同時進行的建置(各種類型都算),其餘排隊;同一個本機資料夾的建置一次一個,等待時不佔名額;行程刻意單一 worker,因為任務狀態、WebSocket 連線與 build semaphore 都在行程記憶體裡。
- **試跑標記。** 試跑中的執行檔會收到 `PACKWRIGHT_SMOKE_TEST=1`,程式可以據此略過只該在正式執行時做的事(專案的 `.env` 無法把它關掉)。
- **清理。** 背景迴圈依狀態與時間刪除各任務工作區與匯出的 image,並可將成功建置的工作區縮到只剩產出。

## 大多數安裝會用到的設定

全部由環境變數驅動,沒有任何必填項。`.env.example` 列出常用的幾項,[docs/configuration.md](configuration.md) 列出全部設定。最重要的幾個:

| 變數 | 預設 | 說明 |
|---|---|---|
| `DATABASE_URL` | *(空 → SQLite)* | 預設用本機 SQLite 檔;設 `postgresql+asyncpg://…` DSN 則改用 PostgreSQL。 |
| `HOST` / `PORT` | `0.0.0.0` / `5018` | 綁定位址。 |
| `JWT_SECRET_KEY` | 自動 | Session 簽章金鑰;留空則首次啟動產生並寫入 `.env`。 |
| `SETTINGS_ENCRYPTION_KEY` | 自動 | 加密儲存的 Git token;留空則自動產生寫入 `.env`。 |
| `CORS_ORIGINS` | 開發埠 | 允許呼叫 API 的瀏覽器來源(CSV)。 |
| `GIT_WORKSPACE_DIR` | `./data/workspace` | clone 與建置工作區位置;每次非 Docker 建置的產物(含本機建置)都另存在這裡,下載也從這裡。 |
| `DOCKER_IMAGES_DIR` | `./data/docker_images` | 匯出的 Docker image(`.tar.gz`)寫入位置。 |
| `NUITKA_CACHE_DIR` | *(空 → `~/.cache/Nuitka`)* | Nuitka 的快取,包含讓重建變快的 ccache 儲存區。 |
| `UV_CACHE_MAX_GB` / `FRONTEND_CACHE_MAX_GB` | `10` / `5` | uv 下載快取,以及 npm、yarn、pnpm、bun 合計下載快取的大小上限(GiB),[詳細說明](configuration.md#download-caches)。 |
| `LOCAL_SOURCE_ROOTS` | *(空)* | 本機來源可讀取的絕對路徑前綴(CSV);留空則停用本機模式。 |
| `UV_BIN` / `PRE_BUILD_PATH` | 自動 | uv 路徑與 subprocess PATH;留空自動偵測。 |
| `BUILD_ENV_PASSTHROUGH` | *(空)* | 額外讓建置看得到的主機環境變數(CSV)。建置只拿得到基本變數、proxy/CA 設定與工具設定(`NPM_CONFIG_*`、`DOCKER_*` 等),拿不到服務自己的密鑰。 |
| `BUILD_ISOLATION` | `auto` | 每個 Git 建置用獨立帳號執行,讀不到 Packwright 的檔案與其他建置;設 `required` 會拒絕無法隔離的建置([詳細說明](manual.zh-TW.md#建置隔離))。 |
| `MAX_CONCURRENT_BUILDS` | `3` | 同時進行的建置數,其餘排隊。 |
| `PUBLIC_URL` | *(空)* | 大家開啟 Packwright 用的網址;建置通知會用它附上建置頁面的連結。 |
| `TRUSTED_PROXY_IPS` | *(空)* | 可信任 `X-Forwarded-For` 的代理 IP;留空最安全。 |
| `WEBHOOK_PER_MINUTE` / `WEBHOOK_MAX_BODY_BYTES` | `60` / `1048576` | 每個用戶端位址每分鐘可送的 webhook 次數,以及收得下的最大內容(超過回 413)。 |
| `SCHEDULES_ENABLED` / `SCHEDULE_TIMEZONE` | `true` / *(伺服器的時區)* | 是否執行排程建置;新排程預設的時區。 |
| `RATE_LIMIT_PER_MINUTE` / `RATE_LIMIT_PER_HOUR` | `300` / `6000` | 每個用戶端位址可以呼叫 API 的次數(同一個 NAT 或代理後面的人共用);登入、註冊與送出建置另有更嚴的上限。 |

## 儲存與資料

Packwright 所有狀態都寫在單一的 `data/` 目錄下。預設這些路徑是**相對於你啟動時的工作目錄**(執行 `uv run python main.py` 的位置),所以預設安裝會把資料全部放在專案內:

```
data/
├── packwright.db       # SQLite 資料庫(使用者、角色、歷史、Git 憑證)
├── workspace/          # 每個建置一個目錄:clone、.venv、以及編譯產物
│   └── .caches/        # 隔離建置的快取,每個專案一份(有大小上限)
├── docker_images/      # 匯出的 Docker image,檔名為 <task-id>.tar.gz
├── build_records/      # 每個建置一個目錄:SHA256SUMS、manifest.json、sbom.cdx.json
├── uv-cache/           # uv 下載的套件(有大小上限,沒有建置在跑時可以直接刪)
└── frontend-cache/     # npm、yarn、pnpm、bun 下載的套件(同上)
```

**建置完成後產物在哪:**
- **二進位 / 打包產物**(後端、前端、全端):留在該次建置的工作區 `data/workspace/<task-id>/`,管理台的 **Download** 按鈕就是從這裡串流下載。
- **Docker 輸出**:image 存成 `data/docker_images/` 下的 `.tar.gz`;之後用 `docker load -i <檔案>` 載入。

**搬移儲存位置**(例如換到更大的磁碟)——在 `.env` 設定絕對路徑後重啟:

```bash
GIT_WORKSPACE_DIR=/srv/packwright/workspace     # clone、建置、可下載的產物
DOCKER_IMAGES_DIR=/srv/packwright/docker_images # 匯出的 image tarball
# 資料庫也可一起搬(SQLite 檔,或改指向 PostgreSQL):
DATABASE_URL=sqlite+aiosqlite:////srv/packwright/packwright.db
```

把 `GIT_WORKSPACE_DIR` 和 `BOOTSTRAP_UV_CACHE_DIR` 放在同一個檔案系統,`uv` 安裝相依時才能用 hardlink 而非複製。

**保留期限**——每個專案保留最近幾次成功建置的產物,不論多舊,預設 10 份(`ARTIFACTS_KEEP_PER_PROJECT`,或專案設定的 *Artifacts to keep*)。更舊的會在該專案下次建置完成後刪除,或由背景清理刪除。不適用份數的建置(失敗的、不屬於任何專案的,以及設為 `0` 的專案)依天數清理:

| 變數 | 預設 | 保留內容 |
|---|---|---|
| `WORKSPACE_SUCCESS_TTL_DAYS` | `7` | 成功的非 Docker 工作區,產物就放在裡面。 |
| `WORKSPACE_FAILED_TTL_DAYS` | `30` | 失敗 / 取消的工作區(保留較久以便除錯)。 |
| `DOCKER_IMAGES_TTL_DAYS` | `30` | 匯出的 image tarball。 |

建置成功時工作區也會自動精簡:非 Docker 建置只留下產物(丟掉 clone、`.venv`、`.git`),Docker 建置則直接刪除整個工作區,因為 image tarball 已保存結果。

## 校驗碼、manifest 與 SBOM

每次成功的建置都會附上三個檔案。它們在下載的壓縮檔裡,放在輸出目錄旁邊;建置頁也能單獨下載,而且產物過期後仍然保留。
Docker 建置下載到的就是 image 本身,所以這三個檔案只在建置頁提供。腳本可以用
`GET /api/history/{id}/records/{name}` 取得。

- **`SHA256SUMS`** 列出壓縮檔裡的每個檔案,或匯出的 image。在解壓縮的位置執行 `sha256sum -c SHA256SUMS` 即可驗證。
- **`manifest.json`** 說明建了什麼、從哪裡來:專案、版本、Git URL、ref 與 commit、觸發來源、打包模式與工具版本。
  不含任何環境變數的值,也不含建置伺服器上的路徑。
- **`sbom.cdx.json`** 是 CycloneDX 1.6 格式的 SBOM。掃描工具在編譯後的執行檔裡幾乎找不到套件,所以清單取自建置過程:

| 部分 | 清單來源 |
|---|---|
| 編譯進執行檔的套件 | Nuitka 的編譯報告 |
| `libs/` 或 `.dist` 目錄(External 模式) | 一起複製過去的套件資訊 |
| 前端 | `node_modules` 裡的正式相依套件,其中有些可能已被打包工具移除 |
| Docker image | 用 Syft 掃描 image,列出系統套件 |

只有專案自己的相依套件會編譯進去。執行 Nuitka 的環境只有 Nuitka 和 zstandard:優先使用目標 Python 版本的
`.venv-pyXYZ`,沒有的話,Packwright 會在 Nuitka 的快取目錄建立一個同樣的環境。zstandard 本身也不會編進程式,除非專案有安裝它。

清單沒有涵蓋的部分,會寫在 SBOM、建置頁與建置日誌裡。如果這些檔案寫不出來,建置仍算成功,建置頁會說明原因。

## 發布到 Release

專案可以把建置結果發布到一個 GitHub 或 Gitea(Forgejo)repo 的 Release,在專案設定的 **Releases** 分頁設定。這個 repo 不必是
原始碼所在的 repo。

- **何時發布。** 從 Git tag 建置成功後,會自動發布到該 tag 的 Release(可以關閉)。其他成功的建置可以在建置頁手動發布,預設用版本號
  當 tag,也可以改;只有專案建立者或有 `project:manage` 權限的人能發布。如果某次建置改用了別的 repo,就算是 tag 建置也不會自動發布。
- **發布哪些檔案。** `<名稱>-<版本>.tar.gz`(內容與下載的壓縮檔相同;Docker 建置則是匯出的 image)、`<名稱>-<版本>.tar.gz.sha256`
  與 `<名稱>-<版本>.sbom.cdx.json`。名稱不同的建置可以放進同一個 Release。
- **新建的 Release** 在檔案全部上傳完之前都是草稿。上傳完後預設仍是草稿,由人確認後公開;專案也可以設定成直接公開。tag 還不存在時,
  伺服器會在 Release 公開時建立:發布到原始碼的 repo 時,tag 會打在這次建置的 commit 上,否則打在預設分支上。
- **已經存在的 Release** 會保留標題、說明與狀態,只加入檔案。如果已經有同名檔案,就完全不上傳:請先刪除舊檔,或換一個版本。
- **發布失敗時,** 建置仍算成功,建置頁會說明原因;這次已上傳的檔案會收回,可以直接重試。GitHub 的單一檔案必須小於 2 GiB,
  Gitea 的上限依伺服器設定。

上傳在建置結束後進行,不佔建置名額,期間產物不會被清理。停止 Packwright 會中斷上傳。

## 推送 image 到 registry

專案可以把建置出來的 Docker image 推送到一個 image repository,在專案設定的 **Registry** 分頁設定。

- **何時推送。** 和 Release 相同:從 Git tag 建置成功後自動推送(可以關閉),其他成功的 image 可以在建置頁手動推送。如果某次建置
  改用了別的 repo,就算是 tag 建置也不會自動推送。
- **推送什麼。** 建置時匯出的那份 image 檔,直接用 registry 的 HTTP API 傳送。Docker 主機上同名的 image 就算已經換掉或刪除也不影響,
  也不需要 `docker login`。
- **標籤。** 用建置的版本號,和 Docker 主機上的標籤相同;tag 建置沒有版本號時用 Git tag。手動推送時可以改。
- **`latest`** 預設不更新。開啟後,tag 建置的版本是正式版(`1.2.0`,不含 `1.3.0-rc1`),而且 registry 上沒有更新的版本時,才會更新。
  沒有更新時,建置頁會說明原因。
- **registry 已經有這個標籤時** 不會覆蓋:內容相同就視為已推送,內容不同就完全不上傳。registry 沒有「不存在才寫入」的功能,所以
  如果別的工具剛好在同一時間推送同一個標籤,仍可能互相覆蓋。
- **推送失敗時,** 建置仍算成功,建置頁會說明原因。整個 image 都傳完,標籤才會出現。

推送期間會在建置輸出旁邊解開 image,請預留 image 完整大小的磁碟空間。

## Docker image

後端或全端開啟 Docker 時,程式先在主機上編譯,image 只把產物複製進精簡的基底映像(預設 `python:3.13-slim`):

- **系統套件。** image 一律安裝 `libpq5 zlib1g libxml2 libxslt1.1`;圖形介面與繪圖函式庫(OpenGL、GLib、X11、xcb、
  fontconfig…)只有在打包進去的擴充模組需要時才裝:Packwright 會讀產物裡每個 `.so` 要載入的函式庫(ELF `DT_NEEDED`)。
  OpenCV、Qt 會帶進它們需要的套件,大多數程式一個都不需要。建置日誌會列出每個額外套件,以及是哪個檔案需要它。
  用 `dlopen()` 或 `ctypes` 載入的函式庫不會出現在任何清單裡,請在 *Custom commands* 加一行 `apt-get` 安裝。
- **壓縮。** 單一執行檔用 zstandard 壓縮(`nuitka[onefile]`,隨 Packwright 安裝,`scripts/setup_nuitka_venvs.sh`
  也會裝);少了它,preflight 的 *Onefile compression* 會提醒。
- **不帶建置殘留。** editable 安裝的 finder(uv 為 Git 專案寫的 `__editable___<名稱>_finder.py`)不會複製進
  `libs/`:程式自己的程式碼已經編進執行檔。
- 建置日誌與建置結果會顯示 image 的大小。
- **狀態與執行身分。** 程式以使用者 `app`(uid 10001)執行,它擁有自己的檔案(在 `COPY` 時就指定,不會多存一份)
  與 `/app`。Docker 設定 → Advanced 的 *Run as root* 可以關掉這個行為。**Volumes** 設定列出程式存放狀態的資料夾
  (相對於 `/app` 或絕對路徑);每個資料夾都會在 image 裡建立、交給 `app`,並宣告成 `VOLUME`。留空時,使用煙霧測試
  期間程式自己建立的資料夾(MCP Gate:`data`、`logs`、`secrets`),並寫回這次建置的設定;專案還沒設定時也寫進專案,
  下次建置欄位就會帶入。建置會建議一個保留這些資料的 `docker run`:

  ```bash
  docker run -d --name mcp_gate -p 4598:4598 -v mcp_gate-data:/app/data -v mcp_gate-secrets:/app/secrets mcp_gate:1.4.0
  ```

  新的 named volume 會帶著 image 裡該資料夾的內容與擁有者,非 root 的程式可以直接寫入。若改用 bind mount,
  請把主機資料夾交給 uid 10001(`chown 10001:10001 <目錄>`)。

- **煙霧測試的對象是 image。** image 建好後,用 `docker run -d` 以不重複的名稱(`<repo>-smoke-<hex>`)啟動,
  Docker ENV 已經在 image 裡,走預設的 bridge 網路(不對外開 port);和執行檔測試一樣等 10 秒,正常結束或仍在執行
  就算通過,之後連同匿名 volume 一起刪除。啟動失敗會讓建置失敗,並附上容器的輸出。建置主機沒有 Docker 時,改在主機上
  測執行檔,日誌會註明。Volumes 留空時,以這次執行建立的資料夾(`docker diff`)為準,用它們再建一次 image(走 layer
  快取,幾秒鐘),並測試這個新 image。
- **Port 檢查。** 煙霧測試期間,Packwright 會記下程式實際監聽的 TCP port(image 從容器內讀;執行檔從 `/proc` 讀它的
  process group 的 socket)。在容器裡只綁 127.0.0.1 的程式也會提醒:對外的 port 連不到它。如果 image 對外的 port 不是它,建置日誌與建置結果會發出警告並建議該用的值(例如「程式監聽 4598,
  image 卻開 8000」)。設定不會被自動修改:一個程式可能監聽好幾個 port。

## Git 憑證

私有 repo 的存取權杖在管理台設定(左側工具列的 **Git credentials**,需要 `user:manage` 權限),不放在 `.env`:

- 每個主機一組,支援 **GitHub**、**GitLab** 或自架實例(任意主機)。
- 以 `SETTINGS_ENCRYPTION_KEY` 加密儲存,API 不回傳——介面只顯示末四碼。
- 建置 clone URL 時,自動選用主機完全相符的 token。
- `.env` 的 `GITLAB_TOKEN` 仍作為沒有相符憑證時的後備,但只會送給 `GITLAB_TOKEN_HOST` 指定的那一台主機(預設 `gitlab.com`;自架 GitLab 請設成該主機名稱)。
