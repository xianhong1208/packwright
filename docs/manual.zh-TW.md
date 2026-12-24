# Packwright 操作手冊

完整參考。第一次使用請先看 5 分鐘的[快速上手](./quickstart.zh-TW.md);所有設定項與預設值見
[configuration.md](./configuration.md)。介面是英文的,本文提到按鈕、頁面與欄位時一律用介面上的原文。

## 目錄

- [系統概覽](#系統概覽)
- [安裝](#安裝)
- [啟動與部署](#啟動與部署)
- [帳號:首次啟動、註冊與登入](#帳號首次啟動註冊與登入)
- [專案來源](#專案來源)
- [New build 精靈](#new-build-精靈)
- [建置過程](#建置過程)
- [產物與下載](#產物與下載)
- [Docker 輸出](#docker-輸出)
- [使用者、角色與權限](#使用者角色與權限)
- [個人安全設定](#個人安全設定)
- [API token(腳本與 CI)](#api-token腳本與-ci)
- [安全性與信任模型](#安全性與信任模型)
- [資料、保留期限與備份](#資料保留期限與備份)
- [附錄:API 端點](#附錄api-端點)
- [常見問題](#常見問題)

---

## 系統概覽

Packwright 把專案打包成可以直接交付的東西:

| 類型 | 做什麼 | 產出 |
|---|---|---|
| **Backend** | 用 [Nuitka](https://nuitka.net/) 把 Python 編成執行檔 | 執行檔(External 模式另附 `libs/`) |
| **Frontend** | 用 npm / yarn / pnpm / bun 建置 | 靜態檔(`dist/`) |
| **Full stack** | 先建置前端,再把它當資料一起編進後端 | 執行檔 + 前端靜態檔 |

每一種都可以再選擇輸出成 Docker image(匯出為 `.tar.gz`)。來源可以是**伺服器上的本機路徑**,
或 **Git URL**(系統 clone、建立 `.venv`、打包,完成後清理工作區)。

整個系統是一個 FastAPI 行程加上 React 管理台:建置日誌經 WebSocket 即時串流,完成的建置連同
當時的完整設定保存在資料庫,隨時可以用同一份設定重新打包。

> ⚠️ **部署前先讀[安全性與信任模型](#安全性與信任模型)。** Packwright 會在伺服器上執行目標專案
> 的程式碼,所以「誰能建立建置」就等於「誰能在這台機器上執行指令」。

---

## 安裝

**環境需求**

| 項目 | 需求 |
|---|---|
| Python | 3.13 以上 |
| [uv](https://docs.astral.sh/uv/) | 管理後端依賴與各 Python 版本 |
| Node.js | 22.12 以上(建置管理台;前端專案的建置也需要) |
| C 編譯器 | Nuitka 需要(Linux 上一般是 gcc) |
| ccache | 選用但強烈建議:Nuitka 會用它重用沒變的 C 檔,重建快好幾倍(`apt install ccache`,不必重啟服務) |
| Docker | 選用,輸出 Docker image 時才需要 |
| pigz | 選用,多執行緒壓縮 Docker 匯出 |
| PostgreSQL | 選用;預設用 SQLite,不需要任何資料庫設定 |

**步驟**

```bash
git clone https://github.com/xianhong1208/packwright.git
cd packwright
uv sync                                   # 後端依賴
cd frontend && npm install && npm run build && cd ..
cp .env.example .env                      # 選用;全部用預設值可以不建
```

**各 Python 版本的 Nuitka 環境(建議)。** 編出來的執行檔與執行 Nuitka 的直譯器 ABI 綁定:專案的
依賴是 3.12 編的,就要用 3.12 的 Nuitka 來編。`scripts/setup_nuitka_venvs.sh` 會建立
`.venv-py312` / `.venv-py313` / `.venv-py314`,建置時依專案自動挑選;找不到對應版本時會改用服務
自己的 Python 版本(在只有 Nuitka 的獨立環境裡執行,不會混入 Packwright 的套件),並在首頁(**On the bench**)顯示環境降級的警告。

```bash
./scripts/setup_nuitka_venvs.sh
```

資料庫 migration 在每次啟動時自動執行,不需要手動跑 `alembic`。

---

## 啟動與部署

### 用 Docker

```bash
docker compose up -d                                       # 建 image 並在背景啟動
docker compose logs packwright | grep "bootstrap admin"     # 第一次登入的密碼
```

- **資料都在 `/data`**(compose 裡的 `packwright-data` volume):資料庫、第一次啟動產生的金鑰
  (`/data/.env`)、工作區、產出、匯出的 image、編譯快取。刪掉容器重建不會遺失任何東西;
  刪掉 volume 才會。
- **建置以 uid 1000(`packwright`)執行。** 掛進來的主機資料夾要讓 uid 1000 可寫,否則容器會
  在啟動時直接說明。
- **本機資料夾來源**:把資料夾掛進容器(例如 `/srv/projects:/srv/projects`),再設
  `LOCAL_SOURCE_ROOTS=/srv/projects`。專案的 `.venv` 要是在容器裡建的
  (`docker compose exec packwright uv venv --python 3.13 /srv/projects/<專案>/.venv`),
  主機上建的 venv 指向主機的 Python,容器裡用不了。Git 來源不受影響,會自動在容器裡建 venv。
- **Docker 輸出**要把主機的 `/var/run/docker.sock` 掛進來,並用 `group_add` 加入 socket 的 GID。
  這等於讓**每個能建置的帳號都能控制主機的 Docker(也就是主機的 root)**,只在信任所有帳號時才開。
- 升級:`git pull` 後 `docker compose up -d --build`。

### 直接啟動

```bash
uv run python main.py                     # 預設 http://0.0.0.0:5018
PORT=5019 uv run python main.py           # 換 port
```

或用 `./start.sh`:它會先建置管理台(`SKIP_FRONTEND=1` 跳過)、`uv sync`,再啟動;
`--host` / `--port` 可覆寫綁定位址。

> **建議從 Packwright 目錄啟動。** `data/`(資料庫、工作區、image 匯出)預設是相對於啟動目錄的,
> 從別的目錄啟動會變成一個全新的空資料庫;要從別處啟動,請把這幾個路徑設成絕對路徑。
> 自動產生的金鑰不受影響:它們寫在 `main.py` 旁邊的 `.env`,不論從哪裡啟動都會讀到。
> `start.sh` 與 systemd unit 都會先切到正確目錄。

### 常駐(systemd)

`deploy/packwright.service` 是範例 unit,調整其中的 `WorkingDirectory`、`ExecStart` 與 `PATH` 後:

```bash
cp deploy/packwright.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now packwright
journalctl -u packwright -f
```

範例以 root 執行,因為服務要編譯目標專案、寫工作區、呼叫 docker,而且 `.venv` 與 `.venv-py3XX`
的擁有者必須是執行服務的帳號(換帳號會讓 uv 的直譯器連結失效)。若改用其他帳號,上述目錄要一併
交給該帳號。

### 只能有一個 worker

任務狀態、WebSocket 連線與建置名額都在行程記憶體裡,**不能開多個 uvicorn worker**,第二個 worker
看不到第一個的任務。同時進行的建置數由 `MAX_CONCURRENT_BUILDS`(預設 3)限制,超過的會排隊。
同一個本機資料夾一次只建置一個;第二個會先等那個資料夾空出來(「another build of this folder is running」),
等的時候不佔建置名額,其他專案照常開始。

### 放在反向代理後面

建議前面放一層 HTTPS 反向代理。注意兩件事:

- 設定 `TRUSTED_PROXY_IPS` 為代理的位址,否則所有使用者都會被當成代理那一個 IP,限流會過嚴
  (細節見[安全性與信任模型](#網路與限流))。
- 代理要轉送 WebSocket(`/ws/`),建置日誌才會即時更新。

---

## 帳號:首次啟動、註冊與登入

### 首次啟動

資料庫裡還沒有任何使用者時,啟動會自動建立管理員:

- 帳號名稱是 `BOOTSTRAP_ADMIN_USERNAME`(預設 `admin`)。
- `BOOTSTRAP_ADMIN_PASSWORD` **未設定**時,密碼隨機產生,只在啟動 log 印一次:
  `Created bootstrap admin 'admin' with generated password: …`。
- 設成某個值則使用該密碼;**設成空字串**則不建立,改由第一個自行註冊的人成為管理員。

登入後請從左下角頭像選單的 **Security** 改密碼。

### 自行註冊與核准

登入頁的註冊功能永遠開放,但除了資料庫中的第一個帳號,**新註冊的帳號都是停用狀態**,登入會得到
「not active yet」。管理員在 **Users** 頁把帳號改成啟用才算核准。這是刻意的設計:核准帳號就是授予
在伺服器上執行程式碼的能力,見[信任模型](#核心假設建立建置--這台機器的-shell)。

### 登入與工作階段

- Access token 15 分鐘到期,前端會自動換新;登入狀態最長 7 天,勾選 **Remember me** 則 30 天。
- 密碼至少 6 個字元。
- **Forgot password**:設定過安全問題的帳號可以自行重設;沒有設定的要請管理員重設。

### 以 MCP Gate 登入(選用)

設定 `MCP_OAUTH_ENABLED=true`、`MCP_GATE_URL`、`MCP_OAUTH_CLIENT_ID` 等(見
[configuration.md](./configuration.md#mcp-gate-single-sign-on))後,登入頁會多一個
**Sign in with MCP Gate**。帳號本機密碼登入仍然可用。以 SSO 第一次登入的人會得到一個本機帳號,
同樣要等管理員核准;系統只依 MCP Gate 的使用者識別碼對應帳號,**不會**用 email 去綁定既有帳號。

---

## 專案來源

### 本機路徑(Local path)

專案已經在伺服器上時使用。只能讀取 `LOCAL_SOURCE_ROOTS` 列出的目錄底下(逗號分隔的絕對路徑;
解析符號連結後判斷)。**未設定時本機模式停用**,只能用 Git URL。

```ini
LOCAL_SOURCE_ROOTS=/srv/projects,/data/builds
```

本機模式在原地建置,產物寫進專案底下的輸出目錄(預設 `dist`)。External 模式會暫時在進入點檔案
插入一小段載入 `libs/` 的程式碼,建置結束後還原。

- **每次建置前會清空輸出目錄**,所以產物裡不會混進前幾次建置留下的檔案(例如資料夾模式的產物裡
  多出上一次 One-file 的執行檔與 `libs/`)。輸出目錄如果就是專案資料夾本身,或裡面有建置會讀的東西
  (進入點、程式 / 資料 / 前端目錄、`.venv`、`.git`、`pyproject.toml`),就不清空,建置記錄會寫明原因。
  不要把自己的檔案放在輸出目錄裡。
- 建置成功後,輸出會另存一份到 `GIT_WORKSPACE_DIR/<task-id>/<輸出目錄>`(同一個檔案系統時用 hard
  link,不多佔空間),下載的是這一份,不是專案資料夾當下的內容 —— 之後同一個資料夾再建置,也不會
  改變前一次建置下載到的東西。保留規則同 Git 模式。

### Git URL

1. **驗證網址**:只接受 `http(s)`;拒絕網址內嵌帳密、`localhost`,以及指向 loopback、私有網段、
   link-local 的位址。內網 Git 伺服器要加進 `GIT_ALLOWED_HOSTS` 才能使用。
2. **列出分支與標籤**,選一個 ref。
3. **淺層掃描**:不必完整 clone 就能讀出頂層目錄與 `pyproject.toml` 的 `[dependency-groups]`,
   讓你直接勾選要打包的目錄。
4. 開始建置時先把分支或標籤**解析成一個 commit**(`git ls-remote`;annotated tag 取它指向的 commit),
   再**只 checkout 那個 commit**(`git init` + `git fetch --depth 1 <網址> <commit>`,checkout 後比對 `HEAD`)。
   這個 commit 記在建置上:**Builds** 清單與建置頁面顯示前 7 碼(點一下複製完整 ID),通知也會附上。
   API 建置可以用 `git_commit` 指定完整的 commit ID(40 或 64 個小寫十六進位字元),之後的 webhook 會用它
   建置被 push 的那個 commit;只支援舊版 git 協定(v0)的伺服器只給得出分支目前指向的 commit,分支已經往前
   時建置會失敗並寫明分支現在指向哪裡,不會改建另一個 commit。GitHub、GitLab、Gitea 都支援。
   接著 **建立 `.venv`**(`GIT_AUTO_VENV=true` 時跑 `uv sync`)。
5. 完成後依[保留期限](#資料保留期限與備份)清理工作區。

### Git 憑證(私有 repo)

管理員在左側工具列的 **Git credentials** 設定存取權杖(需要 `user:manage` 權限):

- 供應商可選 **GitHub**、**GitLab** 或 **Other (self-hosted)**;每個主機一組。
- 主機只填主機名稱或 IP(例如 `gitlab.example.com`),不要 `https://`、路徑或 port:憑證是依 clone 網址的
  主機名稱比對的,其他寫法永遠對不到,會被拒絕(400)。`localhost` 也會被拒絕(Git 網址本來就不能指向它)。
  以前存進去、永遠對不到的主機,列表上會標示出來,刪掉重加即可。
- 權杖用 `SETTINGS_ENCRYPTION_KEY` 加密儲存,API 不會回傳,介面只顯示末四碼(短於 16 字元的權杖不顯示)。
- clone 時依網址的主機自動選用,只在呼叫 git 的那一刻以 HTTP header 的形式交給 git,
  不會寫進網址、資料庫的建置設定或日誌。
- `.env` 的 `GITLAB_TOKEN` 仍可作為後備,但只會送給 `GITLAB_TOKEN_HOST`(預設 `gitlab.com`)。
- **只會用這裡存的憑證**。伺服器帳號自己的 git 設定與登入(`~/.gitconfig`、`/etc/gitconfig` 裡的
  credential helper,例如 `gh auth git-credential`,以及 `~/.netrc`)一律不讀:以前它們會替任何人輸入的
  網址回答,等於讓所有能建置的人 clone 伺服器帳號看得到的私有 repo。要走 proxy 或私有 CA,改用環境變數
  (`HTTPS_PROXY`、`NO_PROXY`、`GIT_SSL_CAINFO`、`SSL_CERT_FILE` 等),不要寫在服務帳號的 git 設定裡。
- 存的憑證被主機拒絕(過期、撤銷)時,會再匿名試一次:公開 repo 照樣能 clone,建置記錄會提醒更新憑證;
  私有 repo 則照常失敗。

使用者**不需要也不應該**把帳密寫進 Git URL,這種網址會被驗證擋下。

---

## 專案與版本(Projects)

每次建置都會歸到一個**專案**:建置時指定的專案,或「名稱相同、來源(資料夾路徑或 Git URL)也相同」的
既有專案;找不到就在第一次建置時自動建立。同名但來源不同的會變成「名稱 (2)」,不會把兩份程式碼的建置
混在一起。升級到這個版本時,既有的建置紀錄會用同樣的規則自動歸檔。

- **Projects** 頁列出所有專案,最近有建置的在前。
- 專案頁依**版本**列出建置:每個版本的最新結果、建置次數,以及下載該版本最後一次成功的產物。
- **Build a new version**:Git 專案可以選 branch 或 tag;版本會自動讀出(tag 本身、`pyproject.toml` 的
  `[project].version`、或 `package.json` 的 `version`),可以修改;打包方式、單檔或資料夾、試跑、Docker
  可以只改這一次。這個版本以前成功過的話會提醒(仍然可以照建)。
- 專案由所有有建置權限(`task:create`)的人共用;改名、刪除限建立者與有 `project:manage` 權限的人。
  刪除專案不會刪掉它的建置。

專案頁的 **Settings** 是「新版本用什麼設定建置」:分頁 General、Backend、Frontend、Docker、Commands,
欄位跟 New build 精靈相同。專案本身寫得出來的欄位(類型、進入點、前端目錄、建置工具與指令、輸出目錄)
會註明是否「Matches what the project says」,不一致時顯示專案的值並可按 **Use it** 套用——偵測結果
不會自己覆蓋存好的設定。**Commands** 列出建置會執行的 Nuitka、npm、docker 指令(用建置時同一段程式
算出來,不會實際執行),並註明哪些部分要到建置時才知道。只有建立者與 `project:manage` 可以儲存。

版本會被蓋進產物:下載檔名(`shop-1.2.0.tar.gz`)、Docker image 的 tag(`shop:1.2.0`,並加上
`org.opencontainers.image.version` label 與 `PACKWRIGHT_BUILD_VERSION` 環境變數),以及 `VERSION` 檔
——放在產物旁邊,也包進執行檔裡(程式可以用 `os.path.join(os.path.dirname(__file__), "VERSION")` 讀到)。
純前端建置會把 `VERSION` 放進輸出目錄,部署後可以從 `/VERSION` 看到。

### 通知

專案設定的 **Notifications** 分頁可以加上通知對象:Discord、Slack 的 incoming webhook,或任何接受
JSON `POST` 的網址。每個對象可以各自選擇「建置失敗時」與「建置成功時」要不要通知(預設都會)。
失敗的訊息附上錯誤診斷(問題與建議),成功的訊息附上是誰建置、怎麼開始的(console、API、push、tag push、
schedule)、Git 建置的 commit、花了多久;JSON 內容另有 `trigger` 與完整的 `commit`。伺服器有設定 `PUBLIC_URL`
時,訊息會附上建置頁面的連結。

- 誰能改:專案建立者或有 `project:manage` 權限的人;有建置權限的人都看得到清單。
- webhook 網址等同密碼,加密儲存,頁面上只顯示主機名稱與最後 4 個字元;要換網址就貼一個新的。
- 加好之後按 **Send test** 確認訊息送得到;每個對象會顯示最後一次送出的結果,送不出去時會寫原因。
- 通知在建置結束後才送,不佔建置名額;對方沒回應時會再試一次,不影響建置本身。

### 發布到 GitHub 或 Gitea Release

專案設定的 **Releases** 分頁可以指定一個 repo,把建置好的檔案放到它的 Release:

1. 選 **GitHub** 或 **Gitea / Forgejo**,貼上 repo 網址。
2. 貼上能寫入這個 repo 的 token。GitHub 用 fine-grained token,只選這個 repo,權限 *Contents: Read and write*
   (要用還不存在的 tag 手動發布時,再加上 *Workflows: Read and write*);Gitea 的
   repository 權限選 *Read and Write*。
3. 按 **Save**,會順便檢查 token 能不能寫入。之後可以按 **Check access** 再檢查一次。

- **從 tag 建置**成功後會自動發布到該 tag 的 Release,可以在分頁上關閉。
- **其他成功的建置**到建置頁的 **Release** 區塊,確認 tag 後按 **Publish**。
- 新建的 Release 預設是**草稿**,要到 GitHub 或 Gitea 上公開;想直接公開,就關掉 *Create releases as drafts*。
- 已經發布的同名檔案**不會被覆蓋**,建置頁會說明是哪個檔案。
- 誰能設定與手動發布:專案建立者或有 `project:manage` 權限的人。token 加密儲存,只給這個專案用;換成另一台伺服器時要重新輸入。

發布哪些檔案、tag 不存在時怎麼處理,見[運作方式](how-it-works.zh-TW.md#發布到-release)。

### 推送 image 到 registry

專案設定的 **Registry** 分頁可以指定一個 registry,把建置好的 Docker image 推送過去:

1. 填 image 位址,不含標籤:Docker Hub 填 `owner/name`,GitHub 填 `ghcr.io/owner/name`,其他填 `registry.example.com/team/name`。
   沒有 TLS 的 registry 要在前面加 `http://`。
2. 填使用者名稱,以及能推送的 token。Docker Hub 用 *Read & Write* 的 personal access token;GitHub 用有 `write:packages` 的
   classic token;Gitea 的 package 權限選 *Read and Write*。
3. 按 **Save**,會順便檢查能不能推送。之後可以按 **Check access** 再檢查一次。

- **從 tag 建置**成功後會自動推送,標籤是版本號,可以在分頁上關閉。
- **其他成功的建置**到建置頁的 **Registry** 區塊,確認標籤後按 **Push**。
- 想讓 `latest` 跟著最新的正式版,就開啟 *Also tag it latest*。預覽版(例如 `1.3.0-rc1`)和較舊的版本不會動到它。
- registry 上已經有的版本**不會被覆蓋**。
- 誰能設定與手動推送:專案建立者或有 `project:manage` 權限的人。token 加密儲存,只給這個專案用;換成另一個 registry 時要重新輸入。

判斷規則見[運作方式](how-it-works.zh-TW.md#推送-image-到-registry)。

### Webhook(push 或 tag 時自動建置)

專案設定的 **Webhooks** 分頁(只限從 Git URL 建置的專案)。push 到 repo 時,Packwright 會建置**被推上來的那一個
commit**;建置紀錄的觸發方式是 `push`(分支)或 `tag`(tag push,tag 若是合法版本字串也會當成這次的版本)。

1. 選來源:GitHub、GitLab、Gitea(Forgejo 相同)或 **Any script**(通用網址)。
2. 填要建置的**分支樣式**與 **tag 樣式**(一行一個,`*` 可跨 `/`,例如 `release/*`;留空 = 那一類都不建置)。
   分支預設帶入專案的分支,tag 預設 `v*`。
3. 按 **Add webhook**:視窗會顯示 Payload URL 與密鑰(通用網址叫 token),**只顯示這一次**,照視窗裡的步驟貼到 GitHub /
   GitLab / Gitea:
   - GitHub:Settings → Webhooks → Add webhook,Content type 選 `application/json`,Secret 貼密鑰,事件選
     「Just the push event」(分支與 tag 都包含)。
   - GitLab:Settings → Webhooks,Secret token 貼密鑰,勾 Push events 與 Tag push events。GitLab 19 起可以按
     **Generate signing token**,再把它(`whsec_…`)貼回 Packwright 的 **Signing token**;設定之後每次送達都必須有簽章,
     只有 secret token 的請求會被拒絕。
   - Gitea:Settings → Webhooks → Add webhook → Gitea,POST content type 選 `application/json`,Secret 貼密鑰,
     Trigger on 選 Push events。
   - 通用網址:`POST`,token 放 `Authorization: Bearer <token>` 或 `X-Packwright-Token`;內容可省略(建置專案設定的分支),
     或 `{"ref": "main"}`、`{"ref": "refs/tags/v1.2.0", "commit": "<完整 commit id>"}`。只能呼叫網址的工具可以用
     `?token=`,但 token 會留在代理與伺服器的 log 裡。

送達時的處理:

- 驗證失敗(簽章或 token 錯、缺少或空白、webhook 不存在、網址的來源不對)一律回 **401**,原因只記在 deliveries 裡。
  內容超過 `WEBHOOK_MAX_BODY_BYTES`(預設 1 MiB)回 413。比對一律 constant-time,密鑰與內容都不寫進 log。
- 真的來自 forge 但不需要建置的:ping、其他事件、刪除分支或 tag、commit 訊息有 `[skip ci]` / `[ci skip]`、不符合樣式的
  分支或 tag、payload 裡的 repo 不是這個專案的(https / ssh / `.git` 寫法視為同一個)——回 **200 `ignored`** 並附原因。
  GitLab 收到連續的 4xx 會把 webhook 停用,所以這些都不回 4xx。
- 重複送達不會重複建置:同一個 delivery id(`X-GitHub-Delivery`、`X-Gitea-Delivery`、GitLab 的 `webhook-id` /
  `Idempotency-Key`)只處理一次;同一專案、同一分支或 tag、同一個 commit 正在排隊、建置中,或 10 分鐘內剛建置成功,也不再建置。
- 要建置時回 **202** 與建置 id。
- 建置以**設定 webhook 的人**的身分執行,每次都重新檢查:帳號被停用、被刪除,或已沒有 `task:create` 時,webhook 會自動關閉,
  分頁上顯示原因(稽核紀錄 `hook_disabled`),送達回 200「hook disabled」。可以改 webhook 的人按
  **Take it over and turn it on** 接手,之後就以接手的人身分建置。
- 每個 webhook 的 **Deliveries** 列出最近 50 次送達:時間、事件、ref、commit、結果(Built 連到那次建置 / Ignored 原因 /
  Rejected 原因)。
- **New secret** 產生新密鑰(只顯示一次),舊的立刻失效。關閉開關可暫停;**Delete** 之後送到這個網址的請求一律 401。
- 誰能改:專案建立者或有 `project:manage` 的人;有建置權限的人都看得到清單(看不到密鑰)。API token 不能管理 webhook。
- webhook 端點有自己的頻率限制 `WEBHOOK_PER_MINUTE`(每個位址每分鐘 60 次),與一般 API 及送出建置的限制分開。

### 排程建置

專案設定的 **Schedules** 分頁(只限從 Git URL 建置的專案)。排程到了就建置指定的分支或 tag,建置紀錄的觸發方式是
`schedule`。

1. 按 **Add a schedule**。
2. **How often**:Hourly(`0 * * * *`)、Nightly(`0 2 * * *`)、Weeknights(`0 2 * * 1-5`)、Weekly(`0 3 * * 1`),
   或 **Custom** 自己寫 cron:五個欄位依序是分、時、日、月、星期(`@hourly`、`@daily`、`@weekly`、`@monthly`、`@yearly`
   也可以;不接受第六個「秒」欄位)。
3. **Time zone**:cron 以這個時區解讀(IANA 名稱,如 `Asia/Taipei`)。預設是 `SCHEDULE_TIMEZONE`,沒設定就用伺服器的時區,
   再不行就是 UTC。
4. **What to build**:分支或 tag 與名稱,預設帶入專案的。
5. **Skip when unchanged**(預設開):commit 與設定都和上次成功的建置一樣就跳過。
6. 對話框下方會用文字說明這個 cron,並列出接下來 5 次的執行時間(以選的時區顯示);寫錯的 cron 或時區會直接顯示原因,不能儲存。

執行時的處理(每 10 秒檢查一次到期的排程):

- 先以**設定排程的人**的身分檢查:帳號被停用、被刪除,或已沒有 `task:create` 時,排程自動關閉,分頁上顯示原因(稽核紀錄
  `schedule_disabled`)。可以改排程的人按 **Take it over and turn it on** 接手。專案改成本機路徑時也會關閉。
- 這個專案有建置在排隊或進行中 → 跳過(`overlap`),不會疊在一起。
- 用 `git ls-remote` 讀出分支或 tag 當下的 commit,**建置的就是那一個 commit**。
- 開著 Skip when unchanged 時,和這個專案、同一分支或 tag **最近一次成功**的建置比較:commit 相同,而且「實際設定」相同 →
  跳過(`unchanged`,附上那次建置)。「實際設定」= 這次建置會帶的完整設定(專案儲存的設定,加上排程的分支或 tag,
  再加上 `packwright.toml` 的值),整份以 JSON 正規化後取 SHA-256 比較;任何一項設定改了(包括版本字串)就會再建置。
  `packwright.toml` 設定的欄位以檔案為準,所以在專案設定裡改這些欄位不算改變;改了 repo 裡的檔案就是新的 commit,一定會建置。
  失敗的建置不算。
- **錯過的不補跑**:Packwright 停機(或檢查晚了 2 分鐘以上)錯過的時間,只記一筆 `missed`,下一次從「現在」往後算,
  不會一次補一堆。下一次的時間存在資料庫,重新啟動也記得。
- 同一個時間只會執行一次:取得執行權是對 `next_run_at` 做條件式更新,就算有兩個排程迴圈同時檢查也一樣(SQLite 與 PostgreSQL 皆然)。
- 日光節約時間:春天跳過的那一小時裡的時間(例如 02:30,而時鐘從 02:00 直接跳到 03:00)在 03:00 執行一次;秋天重複的那一小時,
  固定時間只執行一次,`*/30` 這類間隔在兩段都會執行。
- 每個排程的 **Runs** 列出最近 50 次執行:預定時間、commit、結果(Built 連到建置 / Skipped 與原因 / Failed 與原因)。
- 關閉開關會暫停(沒有下一次);改了 cron 或時區、重新打開,下一次都從現在算。
- 誰能改:專案建立者或有 `project:manage` 的人;有建置權限的人都看得到排程與執行紀錄。API token 不能管理排程。
- `SCHEDULES_ENABLED=false` 會停掉排程器(排程保留,停的期間錯過的不補)。

### packwright.toml(設定放在 repo 裡)

在原始碼根目錄放一個 `packwright.toml`,建置設定就跟著程式碼走:Git 建置讀**要建置的那個 commit** 裡的檔案,本機路徑讀
資料夾裡的檔案。名稱與管理台的設定相同,只是分組:

```toml
#:schema https://raw.githubusercontent.com/xianhong1208/packwright/main/docs/packwright.schema.json
schema = 1

[project]
type = "backend_only"          # backend_only / frontend_only / fullstack
version = "1.4.0"              # 選用;沒寫就照原本的偵測

[python]
version = "auto"               # 或 "3.13"
entry = "src/app.py"
pack_mode = "external"         # external / full
onefile = true
data_dirs = ["static", "templates"]
dependency_groups = ["server"]

[python.nuitka]
jobs = 0                       # 0 = 自動

[frontend]
dir = "web"
tool = "pnpm"
build_command = "build"
env = { VITE_API_BASE = "/api" }

[docker]
enabled = true
port = 8080
env = { LOG_LEVEL = "info" }
volumes = ["data"]

[smoke]
enabled = true
```

全部的 key 與說明在 [docs/packwright.schema.json](packwright.schema.json)(VS Code 裝 Even Better TOML,檔案第一行寫
`#:schema …` 就有自動完成與檢查)。

- **誰優先**:逐欄位比較,**檔案 > 這次建置自己的修改 > 專案設定 > 偵測**。檔案的值只用在那次建置,**不會寫回專案設定**。
- **Config 階段**:建置的第一個階段(Git 建置在 clone 之後、建立 `.venv` 之前,所以 `[python] version` 與
  `dependency_groups` 會用在 `uv sync`)。下列情況建置會在這裡失敗,錯誤會指出 **key 與行號**(例如
  `packwright.toml:4: python.entyr: unknown key`):
  - 不是合法的 TOML;
  - 未知的 key(打錯字不會被默默忽略);
  - 型別不對(不會自動轉換:`port = "8080"`、`onefile = "yes"` 都不行);
  - `schema` 不是 1(新版格式要更新 Packwright);
  - 管理台也會拒絕的值(例如 `build_command` 含 shell 語法、版本字串不合法);
  - 路徑跑出專案:`..`、絕對路徑,或透過連結指到專案外;
  - **不該放在 repo 的東西**:名稱看起來是密鑰的 key(`password`、`token`、`secret`、`api_key`、`*_KEY`……,任何層都算,
    包括 env 變數名);看起來像憑證的值(含密碼的網址、私鑰、JWT、GitHub / GitLab / Slack / AWS / Google / OpenAI /
    Stripe / Hugging Face / npm / Packwright token 的開頭、32 個以上的十六進位字元、隨機產生的長金鑰);
    來源(`git`、`git_url`……)、專案名稱、通知、webhook、排程、Git 憑證,以及建置使用者、隔離方式與
    `BUILD_ENV_PASSTHROUGH`。這些都只能在 Packwright 裡設定。
  - 一般的 env 變數可以放(`LOG_LEVEL = "info"`、不含密碼的網址);密鑰請放在專案設定的 env 欄位。
- **建置頁**:「Settings and where they came from」列出每項設定與來源:`packwright.toml · line N`(滑過去看那一行;
  若取代了這次建置自己改的值,會寫「instead of this build's …」)、`this build`、`project`、`detected`。
- **專案設定頁**:最近一次讀過原始碼的建置從檔案拿到的欄位會顯示檔案的值、**唯讀**,標「from packwright.toml」並提示
  「edit it in the repo」;頁面上方列出這些 key 與行號。按 Save as defaults 時,這些欄位保留專案自己的值。最近一次建置
  沒有這個檔案時,所有欄位都可以編輯。
- **快速建置**:讀到檔案時,檔案設定的欄位直接用檔案的值,偵測只補檔案沒寫的;檔案有錯時會先列出錯誤。
- Webhook 與排程觸發的建置一樣會讀檔案。
- 目前只讀根目錄的 `packwright.toml`(monorepo 子目錄的路徑設定還沒有)。

## New build

左側工具列或頂端的 **New build**。

### 快速建置

一打開就是快速建置:只要填來源(伺服器上的資料夾,或 Git repo 網址加分支),系統會讀專案結構
(本機用 `/api/git/diagnose`,Git 用 scan-tree 的檔案清單,兩者是同一套判斷):

- 有 Python 進入點(`main.py`、`app/main.py`、`src/main.py`、`run.py`)或 `pyproject.toml` → 後端
- 有 `package.json`(根目錄或 `frontend/`)→ 前端,前端目錄就是 `package.json` 所在處
- 兩者都有 → 全端

偵測結果會逐項出現在「What Packwright found」;類型認錯可以當場點選更正,認不出來時必須自己選一次
才能開始(不會默默用預設值建置)。使用者自己改過的欄位不會被偵測結果覆蓋。

**Settings** 區塊:打包方式、單一檔案或資料夾、試跑、Docker image 可以當場改;其餘設定列出目前的值,
**Change** 會開完整精靈並停在那個設定所在的步驟。來源讀不到(不在 `LOCAL_SOURCE_ROOTS`、不存在、Git
存取失敗)時直接顯示伺服器給的原因,不會被當成「認不出專案」。按 **All settings** 進入
完整精靈,已偵測的值都會帶過去;重新建置一律直接開完整精靈。

### 完整精靈

步驟依專案類型而定:

| 專案類型 | 步驟 |
|---|---|
| Backend (Python) | Basics → Backend → Docker → Review |
| Frontend | Basics → Frontend → Docker → Review |
| Full stack | Basics → Backend → Frontend → Docker → Review |

只有 Basics 是必填的,其他步驟保持預設就能建置。填到一半離開,草稿會自動保存(密鑰類欄位如
Docker 環境變數除外),回來時還原;**Clear draft** 可以清掉。

### Basics

| 欄位 | 說明 |
|---|---|
| Project name | 顯示用名稱 |
| Project type | Backend / Frontend / Full stack |
| Source | **Local path** 或 **Git URL** |
| Project path | Local 模式:伺服器上的絕對路徑(須在 `LOCAL_SOURCE_ROOTS` 底下) |
| Git URL / ref | Git 模式:repo 網址與分支或標籤 |

### Backend

| 欄位 | 說明 |
|---|---|
| Python version | 預設自動偵測。偵測依據是專案 `.venv` 裡編譯好的 `.so` 的 ABI 標籤,而不是宣告檔 |
| Entry point | 主程式,相對於專案根目錄(預設 `main.py`)。必須是專案裡的檔案:絕對路徑、`..`、或指向專案外的符號連結都會被拒絕(400) |
| Binary name | 執行檔名稱;留空時取進入點的檔名(`main.py` → `main`) |
| Nuitka pack mode | **External**(建議):第三方套件放在執行檔旁的 `libs/`,編譯快;**Full**:全部編進執行檔,非常慢 |
| Single-file binary | 輸出單一執行檔或資料夾 |
| Dependency group | `[dependency-groups]` 中的一組(例如不同平台的 PyTorch)。Git 模式不會裝其他群組,連 uv 預設會裝的 `dev` 也不裝,所以 pytest、ruff 這類開發工具不會跟著出貨 |
| CPU jobs | 平行編譯的程序數。0 = 自動:單獨建置時用全部核心,同時有多個建置時平分核心(每個至少 4)。記憶體用量幾乎跟它成正比 |
| Include packages | Nuitka 偵測不到的動態 import(例:`litellm, openai`)。專案沒有 `.venv` 時加這裡沒用:依賴根本沒被打包,失敗診斷會直接說要先建 `.venv`(`uv sync`)再重建 |
| Include package data | 套件內建的非 `.py` 資料檔(例:`certifi`) |
| Output directory | 輸出目錄,相對於專案(預設 `dist`) |
| Extra / data directories | 一起打包的原始碼目錄或資料目錄(輸入路徑後系統會建議) |
| Shrink binary | 移除不需要的相依,主要對 Full 模式有感 |
| Compilation report | 產生 Nuitka 編譯報告,查「執行時缺東西」時用 |
| Verify after build | 編完試跑一次執行檔(建議保持開啟) |

### Frontend

| 欄位 | 說明 |
|---|---|
| Frontend dir | 前端目錄,相對於專案 |
| Build tool | npm / yarn / pnpm / bun;有 lockfile 時以 lockfile 為準 |
| Build command | `package.json` 的 script 名稱(例:`build`、`build:prod`),只能是名稱,不能是任意指令 |
| Output dir | 前端建置的產出目錄(自動從 vite 設定偵測) |
| Env file / content | 建置前寫入的環境變數檔,建置後還原 |

輸入專案路徑後系統會自動偵測建置工具、指令與產出目錄並帶入;lockfile 沒有變動時,下次建置會跳過依賴安裝。

### Docker

不需要就保持關閉。開啟後可以設定 image 名稱、基底映像、對外 port、額外的 `RUN` 指令與環境變數。
image 名稱留空時,Git 來源用 repo 名稱、本機來源用資料夾名稱(轉小寫),tag 是版本。
後端與全端的 image 只裝 `libpq5 zlib1g libxml2 libxslt1.1`,圖形相關的系統函式庫(OpenGL、GLib、X11 等)只有在
打包進去的 `.so` 需要時才裝(OpenCV、Qt 這類),建置日誌會寫出原因;程式用 `ctypes` 自己載入的函式庫請用
`apt-get` 自訂指令補上。單一執行檔用 zstandard 壓縮。建置結果會顯示 image 名稱與大小。

後端與全端 image 預設以非 root 使用者 `app`(uid 10001)執行程式;Advanced 的 **Run as root** 可以改回 root。
**Volumes** 填程式存放狀態的資料夾(例:`data, secrets`,相對於 `/app`),會變成 `VOLUME` 並交給 `app`。
留空時,用煙霧測試期間程式自己建立的資料夾,並寫回設定,下次建置就會帶入。建置日誌與建置結果的 **Run it**
會給一行掛上 named volume 的 `docker run`,容器刪掉重建資料也還在。

開啟 Docker 時,煙霧測試直接啟動建好的 image(容器名稱不重複,測完刪除),用的就是 image 裡的 Docker ENV,所以
`MCP_GATE_CONFIG_DIR=/app/config` 這類容器內路徑可以照填;建置主機沒有 Docker 時才改測執行檔,日誌會說明。

**Exposed port** 要和程式實際監聽的 port 一致。煙霧測試會偵測程式監聽哪些 port,不一致時在建置結果顯示警告與
建議值(不會自動改設定),例如 MCP Gate 監聽 `SERVER_PORT`,而不是預設的 8000。
純前端 + Docker 會包成 nginx image,可以再設定 API 反向代理與 nginx 參數,說明見
[快速上手的 nginx 一節](./quickstart.zh-TW.md#純前端--docker-的-nginx-設定-)。

### Review

確認全部設定後按 **Start build**,建置立刻排隊,頁面跳到該建置的詳情頁。

---

## 建置過程

詳情頁上方顯示目前狀態,後端建置另有階段進度條:

```
Queued → Config → Preflight → Compile → Bundle → Verify
```

| 階段 | 做什麼 |
|---|---|
| **Queued** | 等待建置名額(`MAX_CONCURRENT_BUILDS`) |
| **Config** | 讀原始碼根目錄的 `packwright.toml`(見 [packwright.toml](#packwrighttoml設定放在-repo-裡)),檔案有錯就在這裡失敗並指出 key 與行號 |
| **Preflight** | 檢查專案路徑、進入點、`.venv`、Nuitka 與 Python 版本;有問題立刻失敗,不用等編譯 |
| **Compile** | Nuitka 編譯 |
| **Bundle** | 複製依賴(`libs/`)與資料目錄 |
| **Verify** | 試跑執行檔。缺模組會判定失敗;因為建置機沒有 GPU、連不到資料庫、缺命令列參數或授權檔而結束的,判定為警告,並說明這屬於執行環境而非打包問題。試跑在輸出目錄裡執行,程式在那裡新建的檔案(資料庫、金鑰、log)試跑完會刪掉,不會進到下載檔或 image;改到既有檔案時會在 log 警告 |

- **日誌** 經 WebSocket 即時串流,可搜尋、複製、下載。每個建置保留最後 `MAX_LOG_LINES` 行。
- **Cancel run** 會停止建置行程。
- 完成後的 **Build result** 卡片顯示產物大小、檔案數、SHA-256(單一檔案時)、驗證結果與耗時。
- **Rebuild** 帶著原本的設定回到精靈。

### 失敗時

詳情頁會說明三件事:**在哪個階段失敗**、**自動診斷**(認得的失敗會說明原因與修法,有些附一鍵修正,
例如 **Rebuild with auto-detect**)、以及**日誌中的關鍵錯誤行**。即使系統認不出原因,也一定會有階段與
錯誤行;把它們連同建置連結交給管理員就夠了。

### 任務連結

執行中與剛完成的建置在記憶體裡,網址是 `/task/<id>`;服務重啟或淘汰後,同一個連結會自動轉到
**Builds** 頁裡保存的紀錄(`/history/<id>`)。

---

## 產物與下載

| 類型 | 產物 | 從哪裡下載 |
|---|---|---|
| Backend / Full stack | 執行檔(+ `libs/`、資料目錄) | 建置當下即時打包成 `.tar.gz` 串流下載 |
| Frontend | 靜態檔 | 同上 |
| Docker | image 的 `.tar.gz` | `DOCKER_IMAGES_DIR/<task-id>.tar.gz`,可續傳 |

- 在詳情頁或 **Builds** 頁按 **Download output**。瀏覽器原生下載,不會先把整個檔案讀進網頁記憶體。
- 實作上前端先換一張**下載票證**(30 分鐘有效、只綁定這個建置與這個使用者、不能呼叫其他 API),
  兌換時會重新檢查帳號是否仍啟用、權限是否仍在。
- 非 Docker 產物是從這次建置的工作區即時打包的(本機模式是建置完成時另存的那一份),所以
  **工作區被清掉後就無法下載**:每個專案預設保留最近 10 份,見[自動清理](#自動清理)。
  這個版本以前的本機建置沒有另存,仍從專案的輸出目錄打包。
- 腳本可以直接呼叫 `GET /api/history/{id}/download`(帶 `Authorization` header)。
- 每次成功的建置都附有 `SHA256SUMS`、`manifest.json` 與 SBOM(`sbom.cdx.json`)。非 Docker 的壓縮檔裡就有,放在輸出目錄旁邊;
  也可以在建置頁的 **Checksums and SBOM** 單獨下載,產物過期後仍然保留。
  內容見[運作方式](how-it-works.zh-TW.md#校驗碼manifest-與-sbom)。

---

## Docker 輸出

流程(以 Full stack + Docker 為例):

```
前端建置 → Nuitka 編譯(在主機上) → 產生 Dockerfile → docker build → docker save → .tar.gz
```

- 專案的 `.env` **不會**被打包進 image;執行容器時用 `--env-file` 或 `-e` 傳入。
- 資料目錄會被 `COPY` 進 image。
- 安裝 `pigz` 時以多執行緒壓縮(`DOCKER_EXPORT_COMPRESS_THREADS`),否則退回單執行緒 gzip。
- 每個專案預設保留最近 10 份 image 檔(與其他產物合計),見[自動清理](#自動清理)。

```bash
docker load -i my-service.tar.gz
docker run --rm --env-file .env my-service:latest
```

---

## 使用者、角色與權限

### Users(需要 `user:view`)

查看帳號、狀態、角色、最後登入與登入記錄;有 `user:manage` 可以變更角色、啟用或停用帳號
(**核准新註冊就在這裡**),有 `user:reset_password` 可以替使用者設定新密碼。
系統不允許權限較少的人修改權限比自己多的帳號。

### Roles(需要 `role:view` / `role:manage`)

預設角色:

| 角色 | 權限 |
|---|---|
| `admin` | `*:*`(全部) |
| `user` | `task:create`、`task:view_own`、`task:cancel_own`、`history:view_own`、`history:export` |

自訂角色時可以指定**父角色**繼承其權限。權限碼:

| 權限 | 說明 |
|---|---|
| `task:create` | 建立建置(也用於精靈裡的目錄瀏覽、專案分析、Git 掃描) |
| `task:view_own` / `task:view_all` | 查看自己的 / 所有人的進行中建置 |
| `task:cancel_own` / `task:cancel_all` | 取消自己的 / 所有人的建置 |
| `history:view_own` / `history:view_all` | 查看自己的 / 所有人的建置紀錄 |
| `history:export` | 匯出 CSV(範圍依 view 權限) |
| `user:view` | 查看使用者與角色列表 |
| `user:manage` | 變更角色、啟用/停用帳號、管理 Git 憑證 |
| `user:reset_password` | 重設他人密碼 |
| `role:view` / `role:manage` | 查看 / 管理角色 |

萬用字元 `resource:*`、`*:action`、`*:*` 也可以使用。

為了不讓角色設定把所有人鎖在外面,以下變更會被拒絕(400):

- 讓系統裡**再也沒有任何啟用中的帳號擁有 `role:manage`**(例如把 `admin` 角色的權限清空、
  停用唯一管理者的角色)。要縮減 `admin`,先讓另一個啟用中的帳號透過別的角色擁有 `role:manage`。
- 父角色形成循環(A 繼承 B、B 又繼承 A,任何深度)。
- 不存在的權限碼(以前會被默默丟掉)。

---

## 個人安全設定

左下角頭像選單 → **Security**:

- **Change password**:需要目前的密碼。
- **Security question**:設定後可以透過 **Forgot password** 自行重設密碼。
- **Active sessions**:列出所有登入中的裝置,目前這一個標示 **This device**;其他的可以逐一登出,或按 **Sign out of all devices**。
- **Login history**:自己的登入紀錄(時間、IP、裝置、成功或失敗)。

---

## API token(腳本與 CI)

左下角頭像選單 → **API tokens**(`/settings/api-tokens`)。腳本與 CI 用 token 代替密碼,開始建置、追蹤建置、下載產物。

- **建立**:填名稱(用在哪裡,之後才知道要撤銷哪一個)、勾選範圍、選期限(7 / 30 / 90 天或 1 年,最長 365 天,一定要有期限)。
  token 只在建立當下顯示一次,馬上存到 CI 的 secrets;伺服器只存它的 SHA-256,之後誰都看不到,遺失就撤銷再建一個。
- **格式**:`pwt_` + 43 個英數字(32 bytes 亂數)+ 6 個字的 CRC32 檢查碼。檢查碼讓 secret scanner 與伺服器不查資料庫就能認出
  打錯或亂湊的字串;列表上顯示的是前 12 個字(`pwt_` 加 8 個字)。
- **範圍**:

  | 範圍 | 可以用的端點 |
  |---|---|
  | `builds:read` | `GET /api/tasks`、`/api/tasks/{id}`、`/api/tasks/{id}/logs`、`/api/history`、`/api/history/{id}`、`/api/history/versions`、`/api/history/export`、`/api/history/{id}/download`、`/api/history/{id}/records/{name}`,WebSocket `/ws/tasks`、`/ws/tasks/{id}` |
  | `builds:write` | `POST /api/tasks`、`DELETE /api/tasks/{id}`(取消)、`POST /api/projects/{id}/builds` |
  | `projects:read` | `GET /api/projects`、`/api/projects/{id}` |

  不在表上的端點(使用者、角色、Git 憑證、通知、token 管理、`/auth/*`、精靈輔助、監控等)一律回 **403**,不管 token 有哪些
  範圍、擁有者是不是管理員 —— 1.4 沒有管理用的範圍。
- **權限 = 範圍 ∩ 擁有者目前的角色**,每個請求都重算:角色拿掉 `task:create`,`builds:write` 的 token 也立刻不能建置;
  只有 `*_own` 權限的人,token 也只看得到自己的建置。帳號被停用,他所有的 token 立刻 401。
- **用 token 開始的建置**記為 `api`(Builds 列表、建置頁、CSV、通知都看得到),由伺服器決定,request body 寫什麼都沒用。
- **撤銷**:自己的 token 在列表按 **Revoke**;有 `user:manage` 的人可以切到 **Everyone** 看所有人的 token(看不到 token 本身)
  並撤銷。撤銷、過期、不存在、檢查碼錯的 token 都回同一個 401 `Invalid or expired token`,原因只寫在稽核日誌
  (`api_token_rejected`);缺範圍或碰到不開放的端點是 403(`api_token_denied`)。建立與撤銷也記在稽核日誌。
- **最後使用時間**最多一分鐘寫一次,輪詢建置的 CI 不會每次都寫資料庫。

```bash
export PACKWRIGHT_TOKEN=pwt_...        # 從 CI 的 secrets 讀
H="Authorization: Bearer $PACKWRIGHT_TOKEN"
# 用專案的設定建置新版本
curl -s -X POST -H "$H" -H 'Content-Type: application/json' \
  -d '{"version": "1.2.0"}' https://packwright.example.com/api/projects/3/builds
# 查狀態、下載產物
curl -s -H "$H" https://packwright.example.com/api/history/<task_id>
curl -s -H "$H" -o out.tar.gz https://packwright.example.com/api/history/<task_id>/download
```

即時日誌的 WebSocket 一樣用 `Authorization: Bearer` header(瀏覽器以外的用戶端都能送 header)。token **不能**放在
`?token=` 網址參數裡:token 活好幾個月,網址會留在代理與 access log。

---

## 安全性與信任模型

### 核心假設:建立建置 ≈ 這台機器的 shell

Packwright 的工作就是**執行目標專案的程式碼**:Git 模式會 clone 任意 repo 並執行 `npm install` /
`npm run build`(也就是對方 `package.json` 裡的 scripts),驗證階段會直接執行編出來的執行檔。
這對任何 build server 都是本質性的。結論是:

> **擁有 `task:create` 的使用者,實質上擁有在這台伺服器上執行指令的能力。**

所以真正的安全邊界是**帳號核准**,而不是打包流程裡的檢查:

- 除了第一個帳號,所有註冊都需要管理員核准;預設的 `user` 角色就有 `task:create`。
  核准帳號請當作「授予執行權」來看待。
- Git URL 驗證、本機路徑限制、subprocess 只用 argv、權杖遮罩、限流都是縱深防禦,**不是沙箱**。
  例如 Docker 自訂指令的允許清單只比對開頭,擋手誤,擋不住刻意繞過。

請把 Packwright 跑在隔離的主機上。完整說明與回報漏洞的方式見 [SECURITY.md](../SECURITY.md)。

### 建置隔離

每個 Git 建置都用一個獨立、沒有特權的系統帳號執行專案的程式碼(套件的 scripts、`setup.py`、煙霧測試裡的程式)。這個帳號:

- 打不開 Packwright 的 `.env`、資料庫、匯出的 image 與建置紀錄,也打不開其他建置的檔案;
- 有自己的 HOME 與暫存目錄,建置結束就刪除;留在背景的程序也會一併停止;
- 仍然可以使用網路、CPU、記憶體與磁碟,也讀得到主機上所有帳號都能讀的檔案。

clone、`docker build` 與打包輸出仍由服務自己執行。原始碼或輸出裡指向建置資料夾外面的連結會被移除,日誌會列出是哪些。

**確認有沒有生效。** **Machine** 頁的 *Build isolation* 會顯示目前狀態,管理員還看得到無法隔離的原因;每個建置的頁面也會寫這次有沒有隔離。

| `BUILD_ISOLATION` | 行為 |
|---|---|
| `auto`(預設) | 可以隔離就隔離;不行就照舊用服務帳號建置,並在日誌與 Machine 頁警告 |
| `required` | 無法隔離的建置直接拒絕 |
| `off` | 一律用服務帳號建置 |

**需要的條件**(Docker image 都已備妥):

- 服務以 root 執行,或使用 Packwright 的 Docker image。容器如果加了 `no-new-privileges`、拿掉 `SETUID`、`SETGID` 或 `CHOWN`
  能力,或改用別的使用者執行,就無法隔離。
- 建置工具(uv、Node、`.venv-py3*` 與它們連到的 Python)必須所有帳號都能執行。uv 預設把 Python 裝在安裝者的家目錄,root 的家目錄
  別的帳號進不去,所以建立 `.venv` 與 `.venv-py3*` 時,以及執行服務時,都要設 `UV_PYTHON_INSTALL_DIR=/opt/uv/python`。
- `GIT_WORKSPACE_DIR` 上面的每一層資料夾都要讓所有帳號能進入(`chmod o+x`)。
- 從 `BUILD_UID_START`(預設 50000)開始的 `MAX_CONCURRENT_BUILDS` 個 uid 不能給別的用途:建置結束時,該 uid 的所有程序都會被停止。
  同一台主機跑第二個 Packwright 時,要設不同的範圍。

**和以前不同的地方:**

- 隔離的建置**不會讀服務帳號家目錄裡的設定**,例如 `~/.npmrc`、`~/.netrc`、`~/.config/uv/uv.toml`。私有 registry 請改用
  `NPM_CONFIG_*`、`BUILD_ENV_PASSTHROUGH`,或寫在專案裡。
- **快取每個專案一份**,放在 `GIT_WORKSPACE_DIR/.caches`,專案之間不能互相讀取或竄改。每個專案的第一次建置都要重新下載與編譯。
  同一個專案同時有兩個建置時,只有一個用得到快取,另一個從頭開始。

**本機資料夾的建置不隔離**(`LOCAL_SOURCE_ROOTS`):檔案屬於別人,所以仍用服務帳號執行,建置頁會標示 *Not isolated*;設為 `required`
時會拒絕這種建置。

### 建置看得到哪些主機環境變數

前端建置、Docker 建置與 Nuitka 編譯都會執行專案自己的程式碼,所以**不會**繼承服務的整個環境:
只拿得到 `PATH`、`HOME`、語系、`TZ`、`TMPDIR`、`TERM`、proxy(`HTTP(S)_PROXY`、`NO_PROXY`,含小寫)、
CA 憑證設定(`SSL_CERT_FILE`、`NODE_EXTRA_CA_CERTS` 等)、`CC`/`CXX`,以及開頭為 `NPM_CONFIG_`、`YARN_`、
`PNPM_`、`COREPACK_`、`BUN_`、`DOCKER_`、`BUILDKIT_`、`CCACHE_`、`NUITKA_` 的變數。用 systemd 或容器帶入的
`JWT_SECRET_KEY`、`SETTINGS_ENCRYPTION_KEY` 因此不會被建置拿到。

建置還需要主機上的其他變數時,寫進 `BUILD_ENV_PASSTHROUGH`(逗號分隔的名稱);只有某個專案要用的值,
放在該專案的建置設定裡。

### 建置設定裡的環境變數

使用者常把正式環境的 `.env` 內容貼進建置設定(前端 env、Docker 環境變數),這些內容會隨建置紀錄
永久保存,並**原樣**顯示給看得到該紀錄的人,讓別人能照著重現一個能跑的建置。能看別人紀錄的角色
本來就能建立建置,所以遮罩擋不住什麼,反而會產生壞掉的重建。請據此決定誰能拿到 `history:view_all`,
並保護好資料庫與備份。

### 密鑰

| 密鑰 | 位置 | 說明 |
|---|---|---|
| `JWT_SECRET_KEY` | `.env` | 簽發登入 token;未設定時首次啟動產生並寫入 `.env` |
| `SETTINGS_ENCRYPTION_KEY` | `.env` | 加密 Git 憑證;未設定時自動產生。**遺失後已存的憑證無法解密** |
| Git 憑證 | 資料庫(加密) | 見 [Git 憑證](#git-憑證私有-repo) |
| `DB_PASSWORD` / `DATABASE_URL` | `.env` | 使用 PostgreSQL 時 |

`.env` 必須是 `chmod 600`(系統寫入產生的密鑰時會設定)。若它曾經對其他帳號可讀,請輪替
`JWT_SECRET_KEY`:刪掉那一行再重啟,會產生新的金鑰,代價是所有人被登出一次。

### 網路與限流

- `X-Forwarded-For` 可以被用戶端任意偽造。**`TRUSTED_PROXY_IPS` 為空時完全不採信**,一律用實際連線
  位址;只有實際連線來自列出的代理時才採信,而且取**最右邊**的值(nginx 是把真實位址附加在後面)。
- uvicorn 內建的 proxy headers 處理刻意關閉,`TRUSTED_PROXY_IPS` 是唯一的判斷點。放在代理後面卻沒設定
  時,所有人會被算成同一個 IP、限流過嚴:這是刻意選擇的失敗方向,會立刻被發現,而不是靜默失效。
- 每個用戶端位址每分鐘 `RATE_LIMIT_PER_MINUTE`(300)、每小時 `RATE_LIMIT_PER_HOUR`(6000)次 API 呼叫;
  同一個 NAT 或代理後面的人共用。網頁本身、靜態檔與 Dashboard 輪詢的建置清單不計。
- 登入、註冊等端點有更嚴的限流;送出建置(`POST /api/tasks` 與專案的 Build a new version)合計另有每分鐘上限
  `BUILD_SUBMIT_PER_MINUTE`。
- 被限流時,開頁面的登入狀態檢查會等一下再問,不會把人登出。
- 登入記錄與稽核日誌的 IP 走同一套判斷,攻擊者無法在登入歷史裡寫入任意 IP。

### WebSocket 認證

access token 以子協定傳遞,不放在網址(網址會進 access log 與代理 log):

```js
new WebSocket(url, ['bearer', accessToken])
```

舊版用戶端的 `?token=` 查詢參數目前仍被接受,但不建議使用(API token 不接受這種寫法)。腳本可以改送
`Authorization: Bearer <token>` header,session 與 API token 都可以。

---

## 資料、保留期限與備份

### 資料位置

預設全部在啟動目錄下的 `data/`:

```
data/
├── packwright.db       # SQLite 資料庫(使用者、角色、建置紀錄、Git 憑證)
├── workspace/          # Git 模式每個建置一個目錄
├── docker_images/      # 匯出的 image,<task-id>.tar.gz
├── build_records/      # 每個建置的 SHA256SUMS、manifest 與 SBOM
├── uv-cache/           # uv 下載的套件
└── frontend-cache/     # npm、yarn、pnpm、bun 下載的套件
```

可以用 `DATABASE_URL`、`GIT_WORKSPACE_DIR`、`DOCKER_IMAGES_DIR` 搬到其他磁碟(見[運作方式](how-it-works.zh-TW.md#儲存與資料)的
「儲存與資料」)。`GIT_WORKSPACE_DIR` 與 `BOOTSTRAP_UV_CACHE_DIR` 放在同一個檔案系統,uv 才能用
硬連結而不是複製。

### 自動清理

**每個專案保留最近 N 份產物。** 只算成功建置的產物(下載檔或 Docker image),預設 10 份,不論多舊都能下載。超過的會在該專案下次建置
完成後刪除,或在下一次背景清理時刪除,**刪除後無法復原**;日誌、校驗碼與 SBOM 會一直保留。

- 全站預設:`ARTIFACTS_KEEP_PER_PROJECT`。
- 單一專案:專案設定 → **General** → **Artifacts to keep**(0–1000)。留空就用全站預設。
- 設為 `0` 就不看份數,改依下表的天數清理。

背景排程每 `WORKSPACE_CLEANUP_INTERVAL_HOURS` 小時執行一次。下表標「份數」的項目,只有在不屬於任何專案或份數設為 0 時才看天數:

| 對象 | 保留 |
|---|---|
| Git 模式成功建置(非 Docker) | 完成時立刻只留下輸出;之後依份數,或 `WORKSPACE_SUCCESS_TTL_DAYS`(7 天) |
| 本機模式成功建置(非 Docker)另存的輸出 | 依份數,或 `WORKSPACE_SUCCESS_TTL_DAYS`(7 天)。專案資料夾裡的輸出不會被清理 |
| Git 模式成功建置(Docker) | 完成時立刻刪除工作區(image 檔已另存) |
| 失敗 / 取消的建置 | `WORKSPACE_FAILED_TTL_DAYS`(30 天),留著方便除錯 |
| 找不到對應紀錄的目錄 | `WORKSPACE_ORPHAN_TTL_DAYS`(2 天) |
| Docker image 檔 | 依份數,或 `DOCKER_IMAGES_TTL_DAYS`(30 天) |
| 過期的 refresh token | 失效後 `REFRESH_TOKEN_RETENTION_DAYS`(7 天) |

建置紀錄本身永久保存。

**下載快取有大小上限。** Packwright 讓 uv 與前端工具使用自己的快取目錄,不會動到執行帳號平常用的 `~/.cache/uv`、`~/.npm`。
背景排程發現超過上限時,先用工具自己的指令清掉不再需要的部分;還是超過就整個清空,之後的建置會重新下載。

| 快取 | 上限 |
|---|---|
| uv(`BOOTSTRAP_UV_CACHE_DIR`) | `UV_CACHE_MAX_GB`(10 GiB) |
| npm、yarn、pnpm、bun 合計(`FRONTEND_CACHE_DIR`) | `FRONTEND_CACHE_MAX_GB`(5 GiB) |
| ccache | ccache 自己控制(5 GiB,用 `CCACHE_MAXSIZE` 調整) |

隔離的建置改用每個專案自己的快取(見[建置隔離](#建置隔離)),上限是所有專案合計:uv 與前端沿用上表的設定,C 編譯快取是
`COMPILE_CACHE_MAX_GB`(5 GiB)。超過時,從最久沒建置的專案開始刪除,正在使用的不動。

上表的快取只在沒有建置執行時清理:會等進行中的建置結束,這段時間送出的建置則等清理完才開始。上限設為 `0` 就不清。

### 備份

資料庫裡有無法從程式碼重建的東西:建置紀錄(含每次的完整設定)、使用者與角色、稽核與登入紀錄。
工作區與產物會定期清理,重跑建置就會回來;這些不會。

`scripts/backup_db.sh` 會用服務本身的設定找到資料庫(`DATABASE_URL` → `DB_*` → 預設的 SQLite 檔),
SQLite 與 PostgreSQL 都支援,適合放進 cron:

```bash
bash scripts/backup_db.sh                                   # 存到 ./data/backups,保留 30 天
BACKUP_DIR=/mnt/nas/packwright RETENTION_DAYS=60 bash scripts/backup_db.sh
```

- **SQLite**:用 SQLite 的線上備份,服務執行中也能取得一致的快照,輸出 `<name>-<時間>.sqlite.gz`。
- **PostgreSQL**:用 `pg_dump`(需安裝),輸出 `<資料庫>-<時間>.sql.gz`;密碼經環境變數傳遞,不會出現在命令列。
- 只有備份成功後才會刪除超過 `RETENTION_DAYS` 的舊備份,失敗時以非零狀態結束。1.4 以前預設 SQLite 檔的備份叫
  `build_center-<時間>.sqlite.gz`,它們是同一個資料庫的備份,也照同樣的保留天數到期刪除;其他檔案不會動。

還原前先停止服務:

```bash
gunzip -c packwright-<時間>.sqlite.gz > data/packwright.db            # SQLite
gunzip -c packwright-<時間>.sql.gz | psql -h HOST -U USER -d DBNAME    # PostgreSQL
```

備份檔含密碼雜湊與使用者貼進建置設定的環境變數,請限制存取權限。

---

## 附錄:API 端點

「權限」欄:*公開* 不需登入;*登入* 只需有效的 access token(API token 能用哪些端點見 [API token](#api-token腳本與-ci));其餘為需要的權限碼(`A / B` 表示
有其一即可,只有 `*_own` 的人只看得到自己的資料)。互動式文件在 `/docs`。

### 認證 `/auth`

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/auth/check-first-user` | 公開 | 是否還沒有任何使用者 |
| POST | `/auth/register` | 公開 | 註冊;第一個帳號以外需要核准 |
| POST | `/auth/login` | 公開 | 登入 |
| POST | `/auth/refresh` | 公開(refresh token) | 輪替 refresh token、取得新的 access token |
| POST | `/auth/logout` | 登入 | 登出目前工作階段 |
| POST | `/auth/logout-all` | 登入 | 登出所有工作階段 |
| GET | `/auth/me` | 登入 | 目前使用者與權限 |
| POST | `/auth/change-password` | 登入 | 變更密碼 |
| PUT | `/auth/security-question` | 登入 | 設定安全問題 |
| POST | `/auth/forgot-password` | 公開 | 開始重設密碼,回傳安全問題 |
| POST | `/auth/verify-security-answer` | 公開 | 驗證答案,取得重設 token |
| POST | `/auth/reset-password` | 公開(重設 token) | 完成重設 |
| GET | `/auth/login-history` | 登入 | 自己的登入紀錄 |
| GET | `/auth/active-sessions` | 登入 | 自己的工作階段 |
| DELETE | `/auth/sessions/{id}` | 登入 | 登出指定工作階段 |
| GET | `/auth/oauth/mcp/status` | 公開 | 是否提供 MCP Gate 登入 |
| GET | `/auth/oauth/mcp/login` | 公開 | 開始 MCP Gate 登入 |
| GET | `/auth/oauth/mcp/callback` | 公開 | MCP Gate 回呼 |
| POST | `/auth/oauth/mcp/exchange` | 公開(一次性代碼) | 兌換 SSO 登入 |

### 建置 `/api`

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| POST | `/api/tasks` | `task:create` | 送出建置 |
| GET | `/api/tasks` | `task:view_own / task:view_all` | 進行中的建置 |
| GET | `/api/tasks/{id}` | 同上 | 單一建置(只在記憶體中的) |
| GET | `/api/tasks/{id}/logs` | 同上 | 日誌快照 |
| DELETE | `/api/tasks/{id}` | `task:cancel_own / task:cancel_all` | 取消建置 |
| GET | `/api/history` | `history:view_own / history:view_all` | 建置紀錄 |
| GET | `/api/history/{id}` | 同上 | 單筆紀錄(含設定與結果) |
| GET | `/api/history/users` | `history:view_all` | 有紀錄的使用者 |
| GET | `/api/history/export` | `history:export` | 匯出 CSV |
| POST | `/api/history/{id}/download-ticket` | `history:view_own / history:view_all` | 換取下載票證 |
| GET | `/api/download/{ticket}` | 票證 | 下載產物(瀏覽器用) |
| GET | `/api/history/{id}/download` | `history:view_own / history:view_all` | 下載產物(header 認證,腳本用) |
| GET | `/api/history/{id}/records/{name}` | `history:view_own / history:view_all` | 下載 `SHA256SUMS`、`manifest.json` 或 `sbom.cdx.json` |
| DELETE | `/api/history/{id}/workspace` | 同上 | 手動刪除 Git 建置的工作區 |

### 精靈輔助 `/api`

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/system-info` | 登入 | CPU 數、可用的 Python 編譯版本 |
| GET | `/api/directories` | `task:create` | 列出本機子目錄 |
| GET | `/api/analyze-project` | `task:create` | 分析本機專案、建議要打包的目錄 |
| GET | `/api/pyproject-groups` | `task:create` | 讀取 `[dependency-groups]` |
| GET | `/api/detect-frontend-config` | `task:create` | 偵測前端建置設定 |
| GET | `/api/list-env-files` | `task:create` | 列出 `.env*` |
| GET | `/api/env-file` | `task:create` | 讀取 env 檔 |
| POST | `/api/git/refs` | `task:create` | 列出遠端分支與標籤 |
| POST | `/api/git/scan-tree` | `task:create` | 淺層掃描遠端目錄 |
| POST | `/api/git/preview-frontend` | `task:create` | 讀取遠端前端設定與 env 檔 |
| POST | `/api/git/diagnose` | `task:create` | 目錄結構檢查 |

### 使用者、角色與 Git 憑證

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/users` · `/api/users/count` · `/api/users/{id}` | `user:view` | 使用者 |
| GET | `/api/users/{id}/login-history` | `user:view` | 該使用者的登入紀錄 |
| PUT | `/api/users/{id}/role` | `user:manage` | 變更角色 |
| PUT | `/api/users/{id}/status` | `user:manage` | 啟用 / 停用(核准) |
| POST | `/api/users/{id}/reset-password` | `user:reset_password` | 重設密碼 |
| GET | `/api/users/roles/list` · `/api/users/permissions/list` | `user:view` | 角色與權限列表 |
| GET | `/api/users/roles/{id}` | `role:view` | 單一角色 |
| POST · PUT · DELETE | `/api/users/roles[/{id}]` | `role:manage` | 管理角色 |
| GET · POST · PUT · DELETE | `/api/settings/git-credentials[/{id}]` | `user:manage` | Git 憑證 |

### API token `/api/tokens`

這些端點只接受管理台的登入,用 API token 呼叫一律 403。

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/tokens` | 登入 | 自己的 token(不含 token 本身);`?everyone=true` 列出所有人的,需要 `user:manage` |
| POST | `/api/tokens` | 登入 | 建立:`{"name", "scopes", "expires_in_days"}`,回應裡的 `token` 只出現這一次 |
| DELETE | `/api/tokens/{id}` | 擁有者或 `user:manage` | 撤銷(重複撤銷沒有影響;別人的 token 回 404) |

### Webhook

管理端點只接受管理台的登入(API token 一律 403);接收端點不需要登入,靠 webhook 的密鑰驗證。

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/projects/{id}/hooks` | `task:create` | 專案的 webhook(不含密鑰) |
| POST | `/api/projects/{id}/hooks` | 建立者或 `project:manage` | 新增:`{"provider", "branches", "tags"}`,回應裡的 `secret` 只出現這一次 |
| PATCH | `/api/projects/{id}/hooks/{hid}` | 建立者或 `project:manage` | 改樣式或開關:`{"branches", "tags", "enabled", "take_over"}` |
| POST | `/api/projects/{id}/hooks/{hid}/rotate` | 建立者或 `project:manage` | 換新密鑰(只出現這一次) |
| PUT | `/api/projects/{id}/hooks/{hid}/signing-key` | 建立者或 `project:manage` | GitLab 的 signing token(`null` 移除) |
| DELETE | `/api/projects/{id}/hooks/{hid}` | 建立者或 `project:manage` | 刪除 |
| GET | `/api/projects/{id}/hooks/{hid}/deliveries` | `task:create` | 最近 50 次送達 |
| POST | `/api/hooks/{github,gitlab,gitea,generic}/{webhook id}` | webhook 的密鑰 | 接收送達:202 建置 / 200 ignored / 401 / 413 / 429 |

### 排程

只接受管理台的登入(API token 一律 403)。

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET | `/api/projects/{id}/schedules` | `task:create` | 專案的排程,含下一次與最近一次執行 |
| POST | `/api/projects/{id}/schedules/preview` | `task:create` | `{"cron", "timezone"}` → 文字說明與接下來 5 次時間(錯誤回 422) |
| POST | `/api/projects/{id}/schedules` | 建立者或 `project:manage` | 新增:`{"cron", "timezone", "ref", "ref_type", "skip_unchanged"}` |
| PATCH | `/api/projects/{id}/schedules/{sid}` | 建立者或 `project:manage` | 修改或開關:同上欄位,加 `enabled`、`take_over` |
| DELETE | `/api/projects/{id}/schedules/{sid}` | 建立者或 `project:manage` | 刪除(執行紀錄一起刪,建置保留) |
| GET | `/api/projects/{id}/schedules/{sid}/runs` | `task:create` | 最近 50 次執行 |

### 監控與其他

| 方法 | 路徑 | 權限 | 說明 |
|---|---|---|---|
| GET / POST | `/api/projects/{id}/notifications` | `task:create`(新增限建立者或 `project:manage`) | 專案的通知對象 |
| PATCH / DELETE | `/api/projects/{id}/notifications/{nid}` | 建立者或 `project:manage` | 修改或移除通知對象 |
| POST | `/api/projects/{id}/notifications/{nid}/test` | 建立者或 `project:manage` | 送出測試訊息 |
| GET / PUT / DELETE | `/api/projects/{id}/release-target` | `task:create`(修改限建立者或 `project:manage`) | 專案發布到哪個 repo |
| POST | `/api/projects/{id}/release-target/check` | 建立者或 `project:manage` | 檢查 token 能不能寫入 |
| GET | `/api/history/{id}/release` | 看得到該建置的人 | 發布狀態與上次結果 |
| POST | `/api/history/{id}/release` | 專案建立者或 `project:manage` | 發布這次建置:`{"tag"}` |
| GET / PUT / DELETE | `/api/projects/{id}/image-target` | `task:create`(修改限建立者或 `project:manage`) | 專案把 image 推送到哪裡 |
| POST | `/api/projects/{id}/image-target/check` | 建立者或 `project:manage` | 檢查 token 能不能推送 |
| GET | `/api/history/{id}/image` | 看得到該建置的人 | 推送狀態與上次結果 |
| POST | `/api/history/{id}/image` | 專案建立者或 `project:manage` | 推送這次建置的 image:`{"tag"}` |
| GET | `/api/monitoring/stats` | 登入 | CPU、記憶體、磁碟與編譯環境狀態 |
| GET | `/api/monitoring/isolation` | 登入 | 建置有沒有隔離;只有管理員(`role:manage`)看得到原因 |
| GET | `/api/monitoring/compile-cache` | 登入 | 編譯快取(ccache)是否啟用、大小與位置 |
| GET | `/api/monitoring/build-stats` | `history:view_own / history:view_all` | 首頁的建置統計 |
| GET | `/health` | 公開 | 健康檢查與版本 |
| WS | `/ws/tasks` | `task:view_all` | 所有建置的即時串流 |
| WS | `/ws/tasks/{id}` | 建置擁有者或 `task:view_all` | 單一建置的日誌與進度(只推送連線後的增量,先用 `/logs` 取快照) |

---

## 常見問題

**啟動 log 裡找不到管理員密碼**
只有在資料庫沒有任何使用者時才會產生並印出一次。忘了的話:若還沒有別的管理員,刪掉資料庫
(全新安裝)重來,或設定 `BOOTSTRAP_ADMIN_PASSWORD` 後用新的資料庫啟動;已經有其他管理員就請他重設。

**註冊完登不進去**
新帳號需要管理員在 **Users** 頁啟用(頁面最上方的「waiting to be let in」)。

**每次重啟所有人都被登出、Git 憑證失效**
自動產生的金鑰沒能存下來:啟動 log 會有 `Could not save the generated …` 的警告,通常是
`main.py` 旁邊的 `.env` 不可寫入。修正權限,或自己在 `.env` 設定 `JWT_SECRET_KEY` 與
`SETTINGS_ENCRYPTION_KEY`。

**本機路徑被拒絕(403)或選不到目錄**
路徑必須在 `LOCAL_SOURCE_ROOTS` 底下;未設定時本機模式停用。

**內網 Git 伺服器被拒絕**
私有網段位址預設被擋,把主機加進 `GIT_ALLOWED_HOSTS`。

**首頁出現環境降級警告**
某個 Python 版本沒有專用的 Nuitka 環境,選到它時會用服務自己的 Python 版本編譯,產物可能在執行時壞掉。
執行 `scripts/setup_nuitka_venvs.sh`。

**驗證失敗,說缺某個模組**
Nuitka 沒抓到動態 import:把套件填進 **Include packages**,或關閉 anti-bloat 重試。

**執行時 `FileNotFoundError`,缺的是套件內建的資料檔**
把套件名稱填進 **Include package data**。

**編譯時記憶體不足**
降低 **CPU jobs**,或改用 External 模式。

**下載顯示 This build's output has been cleaned up**
產物已超過專案保留的份數(或天數)而被刪除,重新建置一次。要留更多份,調整專案設定的 **Artifacts to keep**。

**打包出來的前端 Docker 服務回 504**
是 nginx 的閒置逾時,不是後端當掉,見[快速上手的說明](./quickstart.zh-TW.md#逾時到底在算什麼這題最多人踩)。

**Docker 容器讀不到 `.env`**
`.env` 不會被打包進 image,執行時用 `--env-file` 傳入。
