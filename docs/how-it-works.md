# How Packwright works

[繁體中文](how-it-works.zh-TW.md) · [README](../README.md) · [Every setting](configuration.md)

What happens to a build, the settings most installs touch, where Packwright keeps its data, and how
Git credentials are used. Every setting with its default is in [configuration.md](configuration.md).

## How it works

```
Console (React + antd)  ──HTTP / WebSocket──▶  FastAPI
                                                 │
   auth (JWT + RBAC) ── tasks ── monitoring      │
                                                 ▼
                          build dispatcher ──▶ Nuitka / npm / Docker workers
                                                 │  (git clone → uv sync → build)
                                                 ▼
                          artifacts + Docker image .tar.gz
```

- **Sources.** A build is either a *local path* (confined to `LOCAL_SOURCE_ROOTS`) or a *Git URL*. Git mode validates the URL (no `file://`, `ssh://`, localhost, link-local or credential-bearing URLs), resolves the branch or tag to one commit and checks out exactly that commit (recorded on the build), and — for Python projects — bootstraps a `.venv` before building. git sends only the credentials stored in Packwright, never the server account's own git configuration or login.
- **Token injection.** For a private repo the token for that host is looked up, decrypted, and handed to `git` only for that call, as an HTTP auth header scoped to the repository's origin (through `GIT_CONFIG_*` environment variables, so it is not on the command line either). It never appears in the URL, the stored build config or the log, and the API never returns it.
- **Concurrency.** `MAX_CONCURRENT_BUILDS` bounds simultaneous builds (of every kind) behind a semaphore, and the rest queue; builds of one local folder run one at a time and wait for it without holding a slot; the process is intentionally single-worker because task state, WebSocket connections and the build semaphore live in process memory.
- **Smoke test marker.** A binary being smoke-tested runs with `PACKWRIGHT_SMOKE_TEST=1`, so a program can skip work it should only do for real (a project's `.env` cannot turn it off).
- **Cleanup.** A background loop deletes per-task workspaces and exported images by status and age, and (optionally) shrinks a successful build's workspace to just its output.

## The settings most installs touch

Everything is environment-driven, and nothing is required. `.env.example` lists the essentials and [docs/configuration.md](configuration.md) documents every setting. The most important ones:

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | *(empty → SQLite)* | A local SQLite file by default; set a `postgresql+asyncpg://…` DSN to use PostgreSQL. |
| `HOST` / `PORT` | `0.0.0.0` / `5018` | Bind address. |
| `JWT_SECRET_KEY` | auto | Session signing key; generated to `.env` on first start if empty. |
| `SETTINGS_ENCRYPTION_KEY` | auto | Encrypts stored Git tokens; generated to `.env` if empty. |
| `CORS_ORIGINS` | dev ports | CSV of browser origins allowed to call the API. |
| `GIT_WORKSPACE_DIR` | `./data/workspace` | Where clones and build workspaces live, and where each non-Docker build's output is kept and downloaded from (local builds included). |
| `DOCKER_IMAGES_DIR` | `./data/docker_images` | Where exported Docker images (`.tar.gz`) are written. |
| `NUITKA_CACHE_DIR` | *(empty → `~/.cache/Nuitka`)* | Nuitka's cache, including the ccache store that makes rebuilds faster. |
| `UV_CACHE_MAX_GB` / `FRONTEND_CACHE_MAX_GB` | `10` / `5` | Size caps in GiB for the download caches of uv and of npm, yarn, pnpm and bun ([details](configuration.md#download-caches)). |
| `LOCAL_SOURCE_ROOTS` | *(empty)* | CSV of absolute prefixes a local-source build may read; empty disables local mode. |
| `UV_BIN` / `PRE_BUILD_PATH` | auto | uv binary and subprocess PATH; auto-detected when empty. |
| `BUILD_ENV_PASSTHROUGH` | *(empty)* | CSV of extra host variables builds may see. Builds get only the basics, proxy/CA settings and tool configuration (`NPM_CONFIG_*`, `DOCKER_*`, …), never the service's secrets. |
| `BUILD_ISOLATION` | `auto` | Run each Git build as an account of its own that cannot read Packwright's files or other builds; `required` refuses builds that cannot be isolated ([details](configuration.md#build-isolation)). |
| `MAX_CONCURRENT_BUILDS` | `3` | Simultaneous builds; the rest wait in the queue. |
| `PUBLIC_URL` | *(empty)* | The address people open Packwright at; build notifications link to the build with it. |
| `TRUSTED_PROXY_IPS` | *(empty)* | Proxy IPs whose `X-Forwarded-For` may be trusted; empty is safest. |
| `WEBHOOK_PER_MINUTE` / `WEBHOOK_MAX_BODY_BYTES` | `60` / `1048576` | Webhook deliveries one client address may send per minute, and the largest body accepted (413 above it). |
| `SCHEDULES_ENABLED` / `SCHEDULE_TIMEZONE` | `true` / *(server's zone)* | Run scheduled builds; the time zone new schedules start in. |
| `RATE_LIMIT_PER_MINUTE` / `RATE_LIMIT_PER_HOUR` | `300` / `6000` | API requests one client address may make (everyone behind one NAT or proxy shares it); sign-in, registration and build submission have their own, stricter limits. |

## Storage & data

Packwright writes everything under a single `data/` directory. By default these paths are **relative to the working directory you launch from** (where you run `uv run python main.py`), so a default install keeps all state inside the project:

```
data/
├── packwright.db       # SQLite database (users, roles, history, Git credentials)
├── workspace/          # one dir per build: clone, .venv, and the compiled output
│   └── .caches/        # caches of isolated builds, one dir per project (size-capped)
├── docker_images/      # exported Docker images, as <task-id>.tar.gz
├── build_records/      # one dir per build: SHA256SUMS, manifest.json, sbom.cdx.json
├── uv-cache/           # packages uv downloaded (size-capped, safe to delete while no build runs)
└── frontend-cache/     # packages npm, yarn, pnpm and bun downloaded (likewise)
```

**Where a finished build ends up:**
- **Binary / bundle** (backend, frontend, full-stack): stays in that build's workspace under `data/workspace/<task-id>/`, and the console's **Download** button streams it from there.
- **Docker output**: the image is saved to `data/docker_images/` as a `.tar.gz`; load it later with `docker load -i <file>`.

**Relocating storage** (e.g. onto a larger disk) — set absolute paths in `.env` and restart:

```bash
GIT_WORKSPACE_DIR=/srv/packwright/workspace     # clones, builds, downloadable outputs
DOCKER_IMAGES_DIR=/srv/packwright/docker_images # exported image tarballs
# Move the database too (SQLite file, or point at PostgreSQL):
DATABASE_URL=sqlite+aiosqlite:////srv/packwright/packwright.db
```

Put `GIT_WORKSPACE_DIR` on the same filesystem as `BOOTSTRAP_UV_CACHE_DIR` so `uv` can hardlink instead of copying during dependency install.

**Retention** — each project keeps the artifacts of its newest successful builds, 10 unless set otherwise (`ARTIFACTS_KEEP_PER_PROJECT`, or *Artifacts to keep* in the project's settings), however old they are. Older ones are deleted after the project's next build or by a background sweep. Builds the count does not cover (failed ones, those filed under no project, and all of a project set to `0`) go by age:

| Variable | Default | What it keeps |
|---|---|---|
| `WORKSPACE_SUCCESS_TTL_DAYS` | `7` | Successful non-Docker workspaces, which hold the output. |
| `WORKSPACE_FAILED_TTL_DAYS` | `30` | Failed / cancelled workspaces (kept longer for debugging). |
| `DOCKER_IMAGES_TTL_DAYS` | `30` | Exported image tarballs. |

On a successful build the workspace is also trimmed automatically: a non-Docker build's workspace is shrunk to just its output (dropping the clone, `.venv` and `.git`), and a Docker build's workspace is deleted outright since the image tarball already holds the result.

## Checksums, manifest and SBOM

Every successful build gets three files. They are in the download, beside the output directory, and on the build's
page, where they stay after the output has expired. A Docker build's download is the image itself, so there they are
only on the build's page. Scripts read them from `GET /api/history/{id}/records/{name}`.

- **`SHA256SUMS`** lists every file in the archive, or the exported image. Run `sha256sum -c SHA256SUMS` where you
  unpacked it.
- **`manifest.json`** says what was built and from what: project, version, Git URL, ref and commit, what started the
  build, the pack mode and the tool versions. It holds no environment values and no paths of the build server.
- **`sbom.cdx.json`** is a CycloneDX 1.6 SBOM. Scanners find almost nothing in a compiled binary, so the list comes
  from the build:

| Part | Where the list comes from |
|---|---|
| Compiled into the binary | Nuitka's compilation report |
| `libs/` or the `.dist` folder (External mode) | The package metadata copied there |
| Frontend | The production dependencies in `node_modules`. The bundler may have dropped some of them. |
| Docker image | Syft's scan of the image, for the system packages |

Only the project's own dependencies are compiled in. Nuitka runs in an environment that holds nothing but Nuitka and
zstandard: the `.venv-pyXYZ` for the target Python or, without one, an equivalent that Packwright creates in Nuitka's
cache directory. zstandard itself is left out unless the project installs it.

What a list does not cover is written in the SBOM, on the build's page and in the build log. If the files cannot be
written, the build still succeeds and its page says why they are missing.

## Releases

A project can publish its builds to the releases of one GitHub or Gitea (Forgejo) repository, set in the **Releases** tab of its
settings. It need not be the repository the source comes from.

- **When.** A passed build of a Git tag is published to that tag's release by itself (this can be turned off). Any other passed build
  can be published from its page, under its version or another tag, by the project's creator or a holder of `project:manage`. A tag
  build that an override pointed at a different repository is not published by itself.
- **What.** `<name>-<version>.tar.gz` (the same content as the download, or the exported image of a Docker build),
  `<name>-<version>.tar.gz.sha256` and `<name>-<version>.sbom.cdx.json`. Builds with different names can share a release.
- **A new release** is a draft until every file is uploaded. It then stays a draft for a person to publish, or becomes public if
  the project says so. If the tag does not exist yet, the server creates it when the release is published: on the commit that was
  built when the repository is the source, and otherwise on the default branch.
- **An existing release** keeps its title, text and state and gains the files. If it already has a file of the same name, nothing is
  uploaded: delete the old file first, or use another version.
- **When it fails,** the build stays passed, its page says why, and what the attempt had uploaded is removed so that it can be
  repeated. GitHub takes files under 2 GiB; the limit of a Gitea is its own setting.

Uploads run after the build, outside its slot, and the output is not cleaned up while they do. Stopping Packwright stops them.

## Image registry

A project can push the Docker images it builds to one image repository, set in the **Registry** tab of its settings.

- **When.** As for releases: a passed build of a Git tag by itself (this can be turned off), any other passed image from its build's
  page. A tag build that an override pointed at a different repository is not pushed by itself.
- **What.** The image file the build exported, sent over the registry's HTTP API. The Docker host may have another image under that name
  by then, or none; no `docker login` is involved.
- **Tag.** The build's version, as on the Docker host; for a tag build without a version, the Git tag. By hand, any other.
- **`latest`** is off by default. When it is on, a tag build moves it if its version is a release (`1.2.0`, not `1.3.0-rc1`) and the
  registry has no newer one. The build's page says why it was left alone.
- **A tag the registry has** is not replaced: with the same image it counts as pushed, with another one nothing is uploaded. Registries
  have no way to write a tag only if it is absent, so a push from another tool in the same seconds can still get in between.
- **When it fails,** the build stays passed and its page says why. A tag appears only once the whole image is there.

Pushing unpacks the image next to the build outputs for as long as it takes: allow for the image's full size there.

## Docker images

A backend or full-stack build with Docker on is compiled on the host first, and the image only copies
the result into a slim base image (`python:3.13-slim` by default):

- **System packages.** The image installs `libpq5 zlib1g libxml2 libxslt1.1`, plus a GUI or graphics
  library (OpenGL, GLib, X11, xcb, fontconfig…) only when a shipped extension needs it: Packwright reads
  the libraries each `.so` in the output asks for (ELF `DT_NEEDED`). OpenCV or Qt bring theirs; most
  programs need none. The build log names each extra package and the file that needs it. A library a
  program loads with `dlopen()` or `ctypes` is not listed anywhere: add it with an `apt-get` line under
  *Custom commands*.
- **Compression.** A onefile binary is compressed with zstandard (`nuitka[onefile]`, installed with
  Packwright and by `scripts/setup_nuitka_venvs.sh`); without it the preflight check *Onefile compression*
  says so.
- **No build leftovers.** The finder of an editable install (`__editable___<name>_finder.py`, which uv
  writes for a Git project) is left out of `libs/`: the program's own code is compiled into the binary.
- The build log and the build result show the image's size.
- **State and user.** The program runs as the user `app` (uid 10001), which owns its files (given on
  the `COPY`, so nothing is stored twice) and `/app`. *Run as root* (Docker settings → Advanced) turns
  this off. The **Volumes** setting lists the folders the program keeps its state in (relative to `/app`
  or absolute); each is created in the image, owned by `app`, and declared as a `VOLUME`. Left empty,
  the folders the program created during the smoke test are used (MCP Gate: `data`, `logs`, `secrets`)
  and saved into the build's settings, and into the project's while it has none, so the field shows them
  next time. The build suggests a `docker run` that keeps them:

  ```bash
  docker run -d --name mcp_gate -p 4598:4598 -v mcp_gate-data:/app/data -v mcp_gate-secrets:/app/secrets mcp_gate:1.4.0
  ```

  A new named volume starts with the image folder's contents and owner, so the non-root program can
  write to it. For a bind mount, give the host folder to uid 10001 (`chown 10001:10001 <dir>`).

- **The image is what is smoke-tested.** Once built, the image is started with `docker run -d` under a
  unique name (`<repo>-smoke-<hex>`), with its Docker ENV baked in, on the default bridge network (no
  published ports); after the same 10 seconds as the binary test it passes if it exited 0 or is still
  running, and is then removed with its anonymous volumes. A failed exit fails the build with the
  container's output. Without Docker on the build host, the binary is tested on the host instead and the
  log says so. Volumes left empty are taken from the folders this run created (`docker diff`); the image
  is then built again with them (from the layer cache, seconds) and that image is tested.
- **Port check.** During the smoke test Packwright notes the TCP ports the program listens on (inside
  the container for an image; its process group's sockets in `/proc` for a binary). In a container, a
  program bound only to 127.0.0.1 is reported too: a published port cannot reach it. When the image exposes another port, the build log and the build
  result warn with the port to use ("The program listens on 4598, but the image exposes 8000"). The
  setting is not changed for you: a program can listen on several ports.

## Git credentials

Access tokens for private repositories are managed in the console (**Git credentials** in the left rail, `user:manage` permission), not in `.env`:

- One token per host, for **GitHub**, **GitLab**, or a self-hosted instance (any host).
- Tokens are encrypted at rest with `SETTINGS_ENCRYPTION_KEY` and never returned by the API — the UI shows only the last four characters.
- When a build clones a URL, the token whose host matches exactly is selected automatically.
- `GITLAB_TOKEN` in `.env` remains a fallback when no stored credential matches, sent only to the exact host in `GITLAB_TOKEN_HOST` (default `gitlab.com`; set it to your server's name for a self-hosted GitLab).
