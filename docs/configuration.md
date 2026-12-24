# Configuration reference

Every setting Packwright reads, with its default and what it does. For an overview and the
handful of settings most installs touch, see [The settings most installs
touch](how-it-works.md#the-settings-most-installs-touch) and [Storage & data](how-it-works.md#storage--data)
in How Packwright works.

## How settings are loaded

- Settings come from **environment variables** or **`.env` files**: the `.env` next to
  `main.py` is always read, then a `.env` in the directory you launch from, which overrides
  it. A real environment variable wins over both. Relative paths in settings (`./data/...`)
  are resolved against the launch directory, so launch from the Packwright directory
  (`start.sh` and the systemd unit do) unless you set absolute paths.
- The variable name is the setting name in upper case (`MAX_CONCURRENT_BUILDS`); matching is
  case-insensitive. `MCP_CENTER_URL`, MCP Gate's name before its rename, is no longer read:
  set `MCP_GATE_URL`.
- Lists (`CORS_ORIGINS`, `TRUSTED_PROXY_IPS`, `GIT_ALLOWED_HOSTS`, `LOCAL_SOURCE_ROOTS`) are
  comma-separated; surrounding spaces and empty entries are ignored.
- Booleans accept `true`/`false`, `1`/`0`, `yes`/`no`, `on`/`off`.
- **Nothing is required.** With no `.env` at all, Packwright uses a local SQLite database,
  generates its secrets on first start (appending them to the `.env` next to `main.py`) and
  creates an admin account.
- `.env` holds signing and encryption keys, so keep it owner-only: `chmod 600 .env`.
  Packwright creates it with that mode when it writes a generated secret.
- Settings are read once at startup; restart the service after changing them.

`.env.example` in the repository root is a commented starting point.

## Database

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | *(empty)* | Full SQLAlchemy URL of the database. Empty uses a local SQLite file, `./data/packwright.db` (relative to the launch directory), created on first use. A file from 1.4 or earlier, `./data/build_center.db`, is renamed to it (with its `-wal` / `-shm`) on the first start; if both files exist the service refuses to start and says so. Set a PostgreSQL DSN such as `postgresql+asyncpg://user:password@localhost:5432/packwright` to use PostgreSQL; `postgresql://` and `sqlite:///…` URLs also work, as the right async/sync driver is substituted automatically. Takes precedence over every `DB_*` setting. |
| `DB_HOST` | *(empty)* | PostgreSQL host, used only when `DATABASE_URL` is empty. Setting it switches from SQLite to PostgreSQL with a DSN built from the `DB_*` settings below. |
| `DB_PORT` | `5432` | PostgreSQL port for the `DB_*` form. Ignored unless `DB_HOST` is set and `DATABASE_URL` is empty. |
| `DB_NAME` | `packwright` | PostgreSQL database name for the `DB_*` form. Up to 1.4 the default was `build_center`: set `DB_NAME=build_center` to keep using that database. |
| `DB_USER` | `postgres` | PostgreSQL user for the `DB_*` form. |
| `DB_PASSWORD` | `admin` | PostgreSQL password for the `DB_*` form. The default is a placeholder: always set a real password when you use `DB_HOST`. |

Migrations run automatically on every start (`uv run python main.py`), whichever database is
configured.

## Server

| Variable | Default | Description |
|---|---|---|
| `HOST` | `0.0.0.0` | Address the HTTP server binds to. Use `127.0.0.1` to accept only local connections (for example behind a reverse proxy on the same host). |
| `PORT` | `5018` | TCP port the HTTP server listens on. If you change it and use MCP Gate sign-in, update `MCP_OAUTH_REDIRECT_URI` to match. |
| `DEBUG` | `false` | Development mode: enables uvicorn auto-reload on code changes and echoes every SQL statement to the log. Leave off in production. |
| `CORS_ORIGINS` | `http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173,http://127.0.0.1:3000` | Comma-separated browser origins allowed to call the API with credentials. The defaults cover the Vite and CRA dev servers; the built console is served from Packwright's own origin and does not need an entry. Add an origin only when a console on a different origin calls this API. |
| `LOG_LEVEL` | `INFO` | Level for the application's own log output (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). An unrecognised value falls back to `INFO`. |

## Tasks and builds

| Variable | Default | Description |
|---|---|---|
| `MAX_LOG_LINES` | `3000` | Maximum number of log lines kept in memory per running task; older lines are dropped first. Raise it if long builds lose their early output in the live log view. |
| `FINISHED_TASK_RETENTION_MINUTES` | `60` | Minutes a finished (completed, failed or cancelled) task stays in the in-memory live-task list, with its log buffer, before it is evicted. Build history in the database is not affected; this only bounds memory use. |
| `MAX_CONCURRENT_BUILDS` | `3` | How many builds run at the same time. Further submissions wait in the queue ("Queued — waiting for build slot") until a slot frees. Each build can saturate several CPU cores, so size this to the machine. |

## Build isolation

A build runs code of the project it builds: package scripts, `setup.py`, the program itself in the smoke
test. Each Git build runs that code as an unprivileged system account of its own, with a home and temporary
folder that are deleted when it ends. It cannot open Packwright's `.env`, database, exported images or build
records, or another build's files, and every process it leaves behind is stopped. Cloning, `docker build` and
packing the output stay with the service. Links in the source or the output that lead out of the build's
folder are removed, and the build's log names them.

| Variable | Default | Description |
|---|---|---|
| `BUILD_ISOLATION` | `auto` | `auto`: isolate builds where this server can, and build as the service's account, with a warning, where it cannot. `required`: refuse a build that cannot be isolated. `off`: build as the service's account. |
| `BUILD_UID_START` | `50000` | The first uid (and gid) builds run as; `MAX_CONCURRENT_BUILDS` of them are used. **Nothing else on the host may use them**: all processes of the uid are killed when its build ends. A second Packwright on the same host needs another range. They need no entry in `/etc/passwd`, but some tools fail for an account without a name (`os.userInfo()` in Node); the Docker image has names for the first 16. |
| `COMPILE_CACHE_MAX_GB` | `5` | Cap in GiB of the C compile caches of isolated builds, all projects together. `0` = no cap. |

The **Machine** page shows whether builds are isolated and, to administrators, what stands in the way. Packwright
tries it before each build: as a build account, it starts the tools and tries to open its own files. To isolate builds,

- the service runs as root, or from the Docker image. A container started with `no-new-privileges`, without the
  `SETUID`, `SETGID` or `CHOWN` capability, or as another user cannot isolate builds;
- the build tools (uv, Node, the `.venv-py3*` toolchains and the Python they link to) are readable by every account.
  uv puts Python under the home of whoever installs it, which is closed to others for root: set
  `UV_PYTHON_INSTALL_DIR=/opt/uv/python` when creating `.venv` and `.venv-py3*`, and for the service;
- every folder above `GIT_WORKSPACE_DIR` can be entered by every account (`chmod o+x`).

What changes for an isolated build:

- **It does not read configuration in the service account's home**, such as `~/.npmrc`, `~/.netrc` or
  `~/.config/uv/uv.toml`. Give builds a private registry with `NPM_CONFIG_*` or `BUILD_ENV_PASSTHROUGH`, or in the
  project.
- **Caches are kept per project**, in `GIT_WORKSPACE_DIR/.caches`, so that no project can read or change what another
  one uses. The first build of each project downloads and compiles everything. `UV_CACHE_MAX_GB`,
  `FRONTEND_CACHE_MAX_GB` and `COMPILE_CACHE_MAX_GB` each cap all projects together; over the cap, the caches of the
  projects built longest ago are deleted. One build at a time uses a project's caches: another build of the same project
  that runs meanwhile starts without.

**Builds of a folder on this server** (`LOCAL_SOURCE_ROOTS`) run as the service's account, since the files belong to
someone else, and `required` refuses them.

## Compile cache

Nuitka compiles every module it includes into C and runs the C compiler on each file. When
[ccache](https://ccache.dev/) is installed on the build host, Nuitka routes the compiler through
it on its own and a rebuild only compiles the files that changed: a Full-mode build of a small
Starlette app took 123 s the first time and 21 s when rebuilt from a fresh clone, reusing 80 of
its 81 C files. Install it with the system package manager (`apt install ccache`,
`dnf install ccache`); the next build picks it up without a restart. The **Machine** page shows
whether it is on, how big the store is and where it lives, and each build's log and result say
how many C files came from it.

| Variable | Default | Description |
|---|---|---|
| `NUITKA_CACHE_DIR` | *(empty)* | Nuitka's cache directory, which holds the ccache store (`<dir>/ccache`). Empty leaves Nuitka's default, `~/.cache/Nuitka` of the user running the service. Set it when that home is not persistent (a container) or too small. |

ccache caps its store at 5 GiB by default and evicts the oldest files itself. Change the cap with
`CCACHE_MAXSIZE` in the service's environment (e.g. `CCACHE_MAXSIZE=20G`), or clear the store with
`CCACHE_DIR=<dir>/ccache ccache -C`. `NUITKA_CCACHE_BINARY` points Nuitka at a ccache that is not
on `PATH`.

## Download caches

This section is about builds that are not [isolated](#build-isolation); an isolated build uses caches of its project.

uv and the frontend tools (npm, yarn, pnpm, bun) keep every package they download, and none of them limits how much. Packwright
gives them cache directories of their own and keeps those under a cap. A minute after the start and then every
`WORKSPACE_CLEANUP_INTERVAL_HOURS`, a cache over its cap is cleaned with the tools' own commands (`uv cache prune`,
`npm cache verify`, `pnpm store prune`). If it is still over, it is emptied and the next builds download again.

This happens only while no build runs: the sweep waits for the running ones, and a build submitted meanwhile waits for the sweep. A
cache can therefore pass its cap for a while, for as long as builds overlap without a break.

| Variable | Default | Description |
|---|---|---|
| `UV_CACHE_MAX_GB` | `10` | Cap in GiB for `BOOTSTRAP_UV_CACHE_DIR`. `0` = no cap. |
| `FRONTEND_CACHE_DIR` | `./data/frontend-cache` | The caches of npm, yarn, pnpm and bun, one directory each. Cache locations the host sets for them (`NPM_CONFIG_CACHE`, `YARN_CACHE_FOLDER`, …) are not used. Empty leaves each tool its usual cache, without a cap. |
| `FRONTEND_CACHE_MAX_GB` | `5` | Cap in GiB for the four together. `0` = no cap. |

Give Packwright directories nothing else uses, since they get emptied. One that is, holds or lies in a cache the account uses
by default (`~/.cache/uv`, `~/.npm`, …) is not swept; the log says so. `WORKSPACE_CLEANUP_ENABLED=false` turns the caps off too.
Frontend installs inside a `docker build` use Docker's build cache, which Packwright does not clean.

## Notifications

A project's settings have a **Notifications** tab: Discord and Slack incoming webhooks, or any URL
that accepts a JSON `POST`, each sent when a build of the project fails, passes, or both. Its
creator and holders of `project:manage` change them; everyone who may build sees them. Webhook URLs
are credentials, so they are stored encrypted with `SETTINGS_ENCRYPTION_KEY` and only their host and
last characters are ever shown. Messages are sent after the build, outside its build slot; a
destination that does not answer is retried once and its last result is shown on the tab.

| Variable | Default | Description |
|---|---|---|
| `PUBLIC_URL` | *(empty)* | The address people open Packwright at, e.g. `https://packwright.example.com`. Messages link to the build's page with it; empty sends them without a link. |

The plain webhook receives:

```json
{"event": "failed", "project": "shop", "version": "1.2.0", "build_id": "…", "status": "failed",
 "triggered_by": "mei", "duration_seconds": 252.4,
 "diagnosis": {"problem": "…", "suggestion": "…"}, "url": "https://…/history/…", "title": "shop 1.2.0 failed"}
```

`event` is `passed`, `failed` or `test` (the tab's *Send test*); `diagnosis` is `null` unless the
build failed.

## Publishing to a release

A project's settings have a **Releases** tab: one GitHub, GitHub Enterprise, Gitea or Forgejo repository and a token that can write
to it. There are no environment variables for it. The token is stored encrypted with `SETTINGS_ENCRYPTION_KEY`, is used for this
project only, and only its last characters are ever shown. Changing the address to another server needs a new token.

| Service | Token |
|---|---|
| GitHub | Fine-grained, for this one repository, *Contents: Read and write*. Add *Workflows: Read and write* to publish by hand under tags that do not exist yet |
| Gitea, Forgejo | Repository scope, *Read and Write* |

See [How it works](how-it-works.md#releases) for what is published, and when.

## Pushing images to a registry

A project's settings have a **Registry** tab: one image address, a user name and a token that can push to it. There are no environment
variables for it, and the token is stored as for releases. Another registry, or `http://` instead of TLS, needs the token entered again.

| Registry | Image | User name | Token |
|---|---|---|---|
| Docker Hub | `owner/name` | Docker ID | Personal access token, *Read & Write* |
| GitHub | `ghcr.io/owner/name` | GitHub user | Classic personal access token with `write:packages` |
| Gitea, Forgejo | `gitea.example.com/owner/name` | Its user | Token with *package: Read and Write* |
| Another | `registry.example.com:5000/team/name` | As for `docker login` | As for `docker login` |

- Put `http://` in front of the address of a registry without TLS. Packwright talks to the registry itself, so Docker's
  `insecure-registries` has no effect here.
- A registry with a private CA: set `SSL_CERT_FILE` for the Packwright service to a bundle that includes it and the public CAs.
- A token that expires after hours, such as Amazon ECR's, has to be entered again each time.

See [How it works](how-it-works.md#image-registry) for what is pushed, and when.

## Secrets

| Variable | Default | Description |
|---|---|---|
| `JWT_SECRET_KEY` | *(generated)* | Key that signs session tokens (HS256). When unset, a random key is generated on first start and appended to `.env` so sessions survive restarts. Changing it signs every user out. |
| `SETTINGS_ENCRYPTION_KEY` | *(generated)* | Fernet key that encrypts stored Git credentials at rest. When unset, one is generated on first use and appended to `.env`. Keep it with your backups: if it changes, stored credentials can no longer be decrypted and must be re-entered. Set it explicitly if you ever run more than one process. |

## Bootstrap admin

On first start, when the database has no users at all, Packwright creates an administrator
account so you can sign in immediately. Nothing happens on later starts, so these settings
never reset an existing password.

| Variable | Default | Description |
|---|---|---|
| `BOOTSTRAP_ADMIN_USERNAME` | `admin` | Username of the account created on first start. |
| `BOOTSTRAP_ADMIN_PASSWORD` | *(unset)* | **Unset**: a random password is generated and printed once in the startup log (it is not stored anywhere else). **Set to a value**: that password is used; change it after first sign-in. **Set to an empty string**: no bootstrap account is created, and you use self-registration instead (new accounts await administrator approval). |

## MCP Gate single sign-on

Optional. When enabled, the sign-in page offers **Sign in with MCP Gate**: Packwright runs the
OAuth 2.1 authorization-code flow with PKCE against MCP Gate and then issues its own session.
Local username/password sign-in stays available. An account created through SSO starts inactive
with the `user` role and needs administrator approval, like a self-registration (unless it is the
very first account in the database, which becomes an active administrator).

| Variable | Default | Description |
|---|---|---|
| `MCP_OAUTH_ENABLED` | `false` | Turns MCP Gate sign-in on. It is only offered when this is true **and** `MCP_GATE_URL` and `MCP_OAUTH_CLIENT_ID` are both set. |
| `MCP_GATE_URL` | `http://localhost:4568` | MCP Gate's issuer URL (its `OAUTH_ISSUER`); the browser is sent to `<MCP_GATE_URL>/oauth/authorize`. Must match the issuer exactly, including `localhost` vs `127.0.0.1`. |
| `MCP_OAUTH_CLIENT_ID` | *(empty)* | Client ID of the OAuth client registered for Packwright in MCP Gate. |
| `MCP_OAUTH_CLIENT_SECRET` | *(empty)* | Client secret for a confidential client. Leave empty for a public client (PKCE only). |
| `MCP_OAUTH_REDIRECT_URI` | `http://localhost:5018/auth/oauth/mcp/callback` | Callback URL MCP Gate redirects back to; it must be registered on the client exactly. Packwright also derives its own public origin from it (where users land after sign-in) and marks the SSO cookies `Secure` when it starts with `https`. Update it when you change `PORT` or put Packwright behind a domain. |
| `MCP_OAUTH_SCOPES` | `openid` | Space-separated scopes requested from MCP Gate. |

## Rate limiting

The rate limiter is always on: per client address, `RATE_LIMIT_PER_MINUTE` and
`RATE_LIMIT_PER_HOUR` API requests, with stricter limits on sign-in, registration and
password-recovery endpoints and on build submission. Static files and the console itself are
never counted, nor is the build list the dashboard polls. These settings tune how clients are
identified and how much they may do.

| Variable | Default | Description |
|---|---|---|
| `TRUSTED_PROXY_IPS` | *(empty)* | Comma-separated IP addresses of reverse proxies whose `X-Forwarded-For` header is believed. **Empty means `X-Forwarded-For` is never trusted** and every request is attributed to its real peer address, the safe setting for a directly exposed service. Set it to your proxy's address (for example `127.0.0.1` for nginx on the same host) only when a proxy really sits in front; the rightmost forwarded address is then used. This also determines the IP recorded in the audit log and login history. |
| `BUILD_SUBMIT_PER_MINUTE` | `20` | Per-client cap on build submissions per minute: `POST /api/tasks` and a project's *Build a new version* (`POST /api/projects/{id}/builds`) together. `MAX_CONCURRENT_BUILDS` limits how many builds run at once; this limits how fast the queue can grow. |
| `RATE_LIMIT_PER_MINUTE` | `300` | API requests a client address may make per minute outside the endpoints above. A page of the console makes one to five (Roles one per role), and everyone behind one NAT or proxy address shares the allowance, so keep it well above a person's browsing. When the console's session check is refused, it waits and asks again instead of signing the person out. |
| `RATE_LIMIT_PER_HOUR` | `6000` | The same, per hour. |
| `WEBHOOK_PER_MINUTE` | `60` | Webhook deliveries (`/api/hooks/…`) a client address may send per minute. They have their own budget, apart from the two above: they are unauthenticated until their signature is checked. A forge sends one delivery per push. |
| `SCHEDULES_ENABLED` | `true` | Runs scheduled builds. `false` stops the scheduler: schedules keep their settings and runs missed meanwhile are not made up. |
| `SCHEDULE_TIMEZONE` | *(empty)* | The time zone a new schedule starts in (an IANA name such as `Asia/Taipei`). Empty: the server's own (`TZ`, `/etc/timezone` or `/etc/localtime`), or UTC. Each schedule keeps the zone it was saved with. |
| `WEBHOOK_MAX_BODY_BYTES` | `1048576` | The largest webhook body read; a bigger one is refused with 413 before it is read. A push payload is usually a few kilobytes (GitHub lists at most 20 commits). |

## Git source mode

| Variable | Default | Description |
|---|---|---|
| `GITLAB_TOKEN` | *(unset)* | Legacy single access token, used only when no Git credential stored in the console (Settings → Git credentials) matches the repository host. May be left unset; prefer console-managed credentials. |
| `GITLAB_TOKEN_HOST` | `gitlab.com` | The one exact host name `GITLAB_TOKEN` may be sent to. Set it to your server's name for a self-hosted GitLab; the token is never sent to any other host. |
| `GIT_WORKSPACE_DIR` | `./data/workspace` (relative to the launch directory) | Where Git-mode builds clone into: one directory per task holding the clone, its `.venv` and the build output. A successful local-mode build keeps its own copy of the output here too (hard links when on the same filesystem as the project). Non-Docker outputs are downloaded from here, so it must persist between restarts. Set an absolute path to move it to a larger disk. |
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `ALL_PROXY` (and lower-case), `GIT_SSL_CAINFO`, `GIT_SSL_CAPATH`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `CURL_CA_BUNDLE` | *(unset)* | Passed to git when set. git runs without the service account's configuration — no `/etc/gitconfig`, no `~/.gitconfig`, no credential helper, an empty `HOME` (so no `~/.netrc`) — so that only the credentials stored in Packwright are ever sent. A proxy or private CA set in that git configuration therefore no longer applies; set these variables instead. |
| `GIT_ALLOWED_HOSTS` | *(empty)* | Comma-separated host names (or IP addresses) Git URLs may point at. **Empty allows any `http`/`https` host**, except IP literals in loopback, private, link-local and other reserved ranges. When set, only the listed hosts are allowed, and listing an internal IP address explicitly permits it. `localhost` is always rejected. |
| `GIT_CLONE_TIMEOUT` | `600` | Maximum seconds a `git clone` may take before the build fails. |
| `LOCAL_SOURCE_ROOTS` | *(empty)* | Comma-separated absolute directory prefixes that local-path builds (and the directory browser in the build wizard) may read. **Empty disables local-source mode** so only Git URLs can be built. List only directories you trust every user with `task:create` to read. |

## Auto venv bootstrap (Git mode)

After cloning a Python project, Packwright creates its virtual environment with uv: `uv sync
--frozen --no-default-groups` when a `uv.lock` exists, otherwise `uv sync --no-default-groups`, or
`uv venv` plus `uv pip install -r requirements.txt`. Projects with neither `pyproject.toml` nor
`requirements.txt` skip this step. `--no-default-groups` keeps development groups such as `dev`
(pytest, ruff, …) out of the build: in External mode everything in the `.venv` is copied to `libs/` and
shipped. A group the program needs is chosen per build (*Dependency group*) and added with `--group`.

| Variable | Default | Description |
|---|---|---|
| `GIT_AUTO_VENV` | `true` | Run the venv bootstrap after cloning. Turn it off only if your projects do not need one; the Nuitka build expects a usable `.venv` in the project. |
| `UV_BIN` | *(auto-detected)* | Path to the `uv` executable. Empty finds `uv` on the service's `PATH`; set an absolute path when uv is installed somewhere that `PATH` does not include (common under systemd). |
| `PRE_BUILD_PATH` | *(inherited)* | `PATH` given to pre-build and venv-bootstrap subprocesses. Empty uses the service's own `PATH`; set it to pin the tools those steps can find. |
| `BUILD_ENV_PASSTHROUGH` | *(empty)* | Extra host environment variables builds may see, comma-separated. Frontend builds, Docker builds and the Nuitka compile run project code, so they get only `PATH`, `HOME`, locale, `TZ`, `TMPDIR`, `TERM`, proxy variables (`HTTP(S)_PROXY`, `NO_PROXY`, lower-case too), CA bundles (`SSL_CERT_FILE`, `NODE_EXTRA_CA_CERTS`, …), `CC`/`CXX` and names starting with `NPM_CONFIG_`, `YARN_`, `PNPM_`, `COREPACK_`, `BUN_`, `DOCKER_`, `BUILDKIT_`, `CCACHE_` or `NUITKA_` (`app/services/build_env.py`). List anything else your builds read from the host here. Values a single project needs belong in its build settings instead. |
| `VENV_BOOTSTRAP_TIMEOUT` | `900` | Maximum seconds for the venv bootstrap step. Raise it for projects with very large dependency sets. |
| `BOOTSTRAP_UV_CACHE_DIR` | `./data/uv-cache` | uv cache directory used only by the bootstrap step, kept under a [size cap](#download-caches). Empty uses the account's own uv cache, without a cap. Put it on the **same filesystem as `GIT_WORKSPACE_DIR`** so uv can hardlink packages instead of copying them into every clone. Created if missing. |

## Workspace cleanup (Git mode)

A background sweep deletes per-task workspaces under `GIT_WORKSPACE_DIR` by task status and
age. It first runs about a minute after start-up and never touches running or queued tasks.

| Variable | Default | Description |
|---|---|---|
| `WORKSPACE_CLEANUP_ENABLED` | `true` | Run the periodic workspace sweep. Disabling it means workspaces accumulate until deleted by hand. |
| `WORKSPACE_SUCCESS_TTL_DAYS` | `7` | For builds that `ARTIFACTS_KEEP_PER_PROJECT` does not cover: days after a successful build ends before its workspace (for a local-mode build, its kept copy of the output) is deleted. Because a non-Docker output is downloaded from there, **this is also how long that output stays downloadable**. |
| `WORKSPACE_FAILED_TTL_DAYS` | `30` | Days to keep the workspace of a failed or cancelled build, longer by default so there is time to investigate. |
| `WORKSPACE_ORPHAN_TTL_DAYS` | `2` | Days to keep directories under `GIT_WORKSPACE_DIR` that have no matching build in history (usually left by an interrupted clone), judged by modification time. |
| `WORKSPACE_CLEANUP_INTERVAL_HOURS` | `6` | Hours between sweeps (minimum 1). The Docker-image and refresh-token cleanups and the [download cache caps](#download-caches) follow it too. |
| `WORKSPACE_SHRINK_ON_SUCCESS` | `true` | After a successful non-Docker build, delete everything in its workspace except the output directory (source, `.venv`, `.git`), keeping the download working while reclaiming most of the space. |
| `WORKSPACE_DOCKER_DELETE_ON_SUCCESS` | `true` | After a successful Docker build, delete the whole workspace, since the exported image in `DOCKER_IMAGES_DIR` already holds the result. |

## Artifacts per project

| Variable | Default | Description |
|---|---|---|
| `ARTIFACTS_KEEP_PER_PROJECT` | `10` | How many artifacts of its successful builds each project keeps: the newest stay downloadable however old they are, and older ones are deleted for good after the project's next build or at the next sweep. A project can set its own number (Settings → General → *Artifacts to keep*). `0` keeps artifacts by age instead (`WORKSPACE_SUCCESS_TTL_DAYS`, `DOCKER_IMAGES_TTL_DAYS`), which is always the rule for builds filed under no project. An exported image and any other output count alike. Logs, checksums and SBOMs are never deleted. `WORKSPACE_CLEANUP_ENABLED` and `DOCKER_IMAGES_CLEANUP_ENABLED` turned off stop this deletion too. |

## Refresh token retention

| Variable | Default | Description |
|---|---|---|
| `REFRESH_TOKEN_RETENTION_DAYS` | `7` | Days an expired or revoked refresh token is kept before the background sweep deletes it (minimum 1). Every token refresh creates a new row and revokes the old one, so without this the table only grows; the window keeps recently ended sessions visible in the session list. Does not change how long sessions last. |

## Docker image exports

A successful Docker build is saved as a gzip-compressed tarball that users download and load
with `docker load -i <file>`.

| Variable | Default | Description |
|---|---|---|
| `DOCKER_EXPORT_COMPRESS_THREADS` | `32` | Threads used to compress the exported image when `pigz` is installed. Plain `gzip` is single-threaded and takes minutes on multi-GB images. Kept below "all cores" so exports do not starve concurrent builds; ignored (falls back to `gzip`) when `pigz` is not installed. |
| `DOCKER_IMAGES_DIR` | `./data/docker_images` (relative to the launch directory) | Where exported images (`<task-id>.tar.gz`) are written and downloaded from. Set an absolute path to move them to a larger disk. |
| `DOCKER_IMAGES_CLEANUP_ENABLED` | `true` | Periodically delete exported images beyond the number their project keeps, or older than `DOCKER_IMAGES_TTL_DAYS`. Runs in the same background loop as the workspace sweep. |
| `DOCKER_IMAGES_TTL_DAYS` | `30` | For builds that `ARTIFACTS_KEEP_PER_PROJECT` does not cover: days an exported image stays available for download, judged by file modification time (the export time). |

## Checksums, manifest and SBOM

Every successful build gets a `SHA256SUMS`, a `manifest.json` and a CycloneDX 1.6 `sbom.cdx.json`. See
[how it works](how-it-works.md#checksums-manifest-and-sbom).

| Variable | Default | Description |
|---|---|---|
| `BUILD_RECORDS_DIR` | `./data/build_records` (relative to the launch directory) | Where they are kept, one directory per build. Nothing deletes them, so they stay readable after the output has expired. |

The system packages of a Docker image are listed by [Syft](https://github.com/anchore/syft), which the Packwright
image includes. When you run Packwright without Docker, install `syft` on the service's `PATH`; without it, a Docker
build's SBOM lists only the application's own packages and says so. During the scan Syft copies the image to the
temporary directory, so that needs free space for the largest image you build.
