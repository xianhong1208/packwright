"""Application configuration using Pydantic Settings."""

import logging
import os
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# The .env next to main.py. Secrets generated on first start are written here, so
# it has to be read no matter which directory the service is launched from: with
# only a relative ".env", a service started elsewhere never read its generated
# JWT / encryption keys back and minted new ones on every start (everyone logged
# out, stored Git credentials undecryptable).
APP_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def append_generated_setting(key: str, value: str, comment: str) -> bool:
    """Persist a generated secret to APP_ENV_FILE (owner-only). Returns success.

    On failure the value lives only in this process, so the next start generates
    another one — say so loudly instead of failing silently.
    """
    try:
        fd = os.open(APP_ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(f"\n# {comment}\n{key}={value}\n")
        os.chmod(APP_ENV_FILE, 0o600)
        return True
    except OSError as e:
        logger.warning(
            "Could not save the generated %s to %s (%s). It will change on every restart; "
            "set %s yourself.", key, APP_ENV_FILE, e, key,
        )
        return False


# The default SQLite file. Up to 1.4 it kept the name from before the rename
# (data/build_center.db); move_legacy_sqlite_file() renames such a file once.
SQLITE_FILE_NAME = "packwright.db"
LEGACY_SQLITE_FILE_NAME = "build_center.db"
# Moved before the database file itself: the WAL holds committed transactions
# not yet copied into the main file, and SQLite finds it only by name
# ("<db>-wal"). A run interrupted after this loop still finds the old main file
# and finishes the move on the next start.
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


class LegacyDatabaseConflict(RuntimeError):
    """Both data/build_center.db and data/packwright.db exist: refuse to guess."""


def move_legacy_sqlite_file(target: Path) -> bool:
    """Rename the pre-rename default database to ``target`` (data/packwright.db).

    Called only for the default SQLite file (DATABASE_URL and DB_HOST unset), and
    before any engine opens it: the files are renamed as they are, so the WAL's
    committed content moves with them byte for byte. Returns True when moved.

    Raises LegacyDatabaseConflict when both files exist: which one holds the real
    data cannot be told from here, and starting on the wrong one would look like
    lost history.
    """
    legacy = target.with_name(LEGACY_SQLITE_FILE_NAME)
    if not legacy.is_file():
        return False
    if target.exists():
        raise LegacyDatabaseConflict(
            f"Both {legacy} and {target} exist. Packwright's database file is now {target.name}; "
            f"keep the one that holds your data under that name and move the other away, "
            f"or set DATABASE_URL=sqlite:///{legacy} to keep using the old file."
        )
    pairs = [(Path(f"{legacy}{s}"), Path(f"{target}{s}")) for s in _SQLITE_SIDECARS]
    clashes = [str(new) for old, new in pairs if old.exists() and new.exists()]
    if clashes:
        raise LegacyDatabaseConflict(
            f"Cannot move {legacy} to {target}: {', '.join(clashes)} already exist. "
            "Move or delete them, or set DATABASE_URL to the old file."
        )
    for old, new in pairs:
        if old.exists():
            os.rename(old, new)
    os.rename(legacy, target)
    logger.warning("Database file renamed: %s -> %s (Packwright's default name)", legacy, target)
    return True


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        # Later files win: a .env in the launch directory can override the one
        # next to main.py, which holds the generated secrets.
        env_file=(APP_ENV_FILE, ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Database. Empty (the default) uses a local SQLite file — zero setup. Set
    # DATABASE_URL to a PostgreSQL DSN (postgresql+asyncpg://user:pass@host/db)
    # to use Postgres instead. The DB_* fields build that DSN when DATABASE_URL
    # is left empty but DB_HOST is pointed at a real server.
    database_url: str = ""
    db_host: str = ""
    db_port: int = 5432
    db_name: str = "packwright"
    db_user: str = "postgres"
    db_password: str = "admin"

    # Server
    host: str = "0.0.0.0"
    port: int = 5018
    debug: bool = False
    # CSV of browser origins allowed to call the API (the frontend dev server and
    # any deployed console URL). Defaults to the common Vite / CRA dev ports.
    cors_origins: str = "http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173,http://127.0.0.1:3000"

    # Task settings
    max_log_lines: int = 3000
    # Minutes to keep finished (completed/failed/cancelled) tasks in the
    # in-memory task map before eviction. History stays in the DB forever;
    # this only bounds RAM growth of the live-task dict (incl. log buffers).
    finished_task_retention_minutes: int = 60

    # Build concurrency — how many builds (of any kind) run at once; the rest queue
    max_concurrent_builds: int = 3

    # JWT settings (optional - if not set, a random key is generated on startup)
    jwt_secret_key: str | None = None

    # Bootstrap admin: created on first startup when the database has no users, so
    # you can sign in immediately. Unset password = a random one, printed once in the
    # startup log (a fixed default like "password123" is a published credential on a
    # service that listens on 0.0.0.0). Set BOOTSTRAP_ADMIN_PASSWORD empty to disable
    # and use the self-registration flow instead.
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str | None = None
    # Fernet key used to encrypt stored secrets (Git credentials) at rest. If not
    # set, one is generated on first use and appended to .env, like the JWT secret.
    settings_encryption_key: str | None = None

    # === MCP Gate single sign-on (optional) ===
    # When enabled, the login page offers "Sign in with MCP Gate". Packwright
    # runs the OAuth 2.1 authorization-code + PKCE flow against MCP Gate, then
    # issues its own session — local email/password sign-in stays available.
    mcp_oauth_enabled: bool = False
    # MCP Gate's issuer (its OAUTH_ISSUER).
    mcp_gate_url: str = Field(
        "http://localhost:4568",
        validation_alias=AliasChoices("MCP_GATE_URL", "mcp_gate_url"),
    )
    mcp_oauth_client_id: str = ""
    mcp_oauth_client_secret: str = ""  # blank for a public client (PKCE only)
    # Where MCP Gate sends the browser back — must be registered on the client.
    mcp_oauth_redirect_uri: str = "http://localhost:5018/auth/oauth/mcp/callback"
    mcp_oauth_scopes: str = "openid"

    # Application log level. Nothing configures the root logger by default —
    # uvicorn only sets up its own "uvicorn.*" loggers — so app logger.info()
    # calls were being discarded entirely and warnings arrived through Python's
    # lastResort handler with no timestamp or module name.
    log_level: str = "INFO"

    # === Rate limiting ===
    # CSV of reverse-proxy IPs whose X-Forwarded-For header may be believed.
    # EMPTY (the default) means XFF is never trusted and the limiter keys on
    # the real peer address — the safe choice for a directly-exposed service.
    # Only populate this when a proxy in front actually rewrites/appends XFF;
    # trusting it otherwise lets any client forge a new identity per request
    # and walk straight through the login limiter.
    trusted_proxy_ips: str = ""
    # Per-minute cap on build submissions. A build costs minutes of saturated
    # CPU, so this is the expensive endpoint to protect — MAX_CONCURRENT_BUILDS
    # bounds what runs at once but not how deep the queue grows.
    build_submit_per_minute: int = 20
    # Requests a client address may make to the API per minute / per hour, outside
    # the endpoints with their own limit (sign-in, registration, build submission).
    # Everyone behind one NAT or proxy address shares it.
    rate_limit_per_minute: int = 300
    rate_limit_per_hour: int = 6000
    # Webhook deliveries (/api/hooks/...) a client address may send per minute.
    # They are unauthenticated until the signature is checked, so they get their
    # own budget, apart from the console's and the build-submit one.
    webhook_per_minute: int = 60
    # Largest webhook body read, in bytes. A push payload carries at most 20
    # commits (GitHub) and is usually a few kilobytes; anything bigger is refused
    # with 413 before it is read into memory.
    webhook_max_body_bytes: int = 1_048_576
    # Scheduled builds (app/services/schedules). Off stops the scheduler loop;
    # schedules keep their settings and the console still shows them.
    schedules_enabled: bool = True
    # Time zone a new schedule is read in unless the person picks another (an IANA
    # name such as Asia/Taipei). Empty: the server's own zone (TZ, /etc/timezone or
    # /etc/localtime), or UTC when it cannot be told.
    schedule_timezone: str = ""

    # === Git source mode ===
    # Legacy single-token fallback. Git credentials are now managed in the console
    # (see app/services/git_credentials.py) and stored encrypted; this is only used
    # when no matching credential exists, and may be left unset.
    gitlab_token: str | None = None
    # The one host GITLAB_TOKEN may be sent to. Matching any host whose name
    # *contains* "gitlab" sent the token to e.g. gitlab.attacker.example.
    gitlab_token_host: str = "gitlab.com"
    # Where clones and build workspaces live. Override with GIT_WORKSPACE_DIR.
    git_workspace_dir: str = "./data/workspace"
    git_allowed_hosts: str = ""  # CSV; empty = allow any http/https host
    git_clone_timeout: int = 600  # seconds
    # CSV of absolute path prefixes a local-source build may read from. EMPTY (the
    # default) means local-source mode is disabled and only Git-URL sources are
    # allowed — set LOCAL_SOURCE_ROOTS to enable it for trusted directories.
    local_source_roots: str = ""

    # === Auto venv bootstrap (git mode only) ===
    # After clone, run `uv sync --frozen` (or fallback) in the clone dir
    # to create the .venv that nuitka_worker relies on.
    git_auto_venv: bool = True
    # Path to the uv binary. Empty (the default) auto-detects it on PATH; set
    # UV_BIN only when uv lives somewhere the service PATH does not include.
    uv_bin: str = ""
    # PATH used when running pre-build / venv-bootstrap subprocesses. Empty (the
    # default) inherits the service's own PATH; override only to pin one.
    pre_build_path: str = ""
    # Max seconds for the auto-venv bootstrap step.
    venv_bootstrap_timeout: int = 900
    # uv cache dir used ONLY by the bootstrap subprocess. Lives on the
    # same filesystem as git_workspace_dir so uv can hardlink instead of
    # copying package bytes. Empty uses the account's default cache, which
    # is never swept.
    bootstrap_uv_cache_dir: str = "./data/uv-cache"
    # The caches of npm, yarn, pnpm and bun, one directory each. Empty leaves
    # each tool its own default, which is never swept.
    frontend_cache_dir: str = "./data/frontend-cache"
    # Size caps in GiB, applied by a background sweep while no build runs
    # (app/services/download_caches.py). 0 = no cap.
    uv_cache_max_gb: float = 10
    frontend_cache_max_gb: float = 5
    # Extra host environment variables a build may see, comma-separated (e.g.
    # "ARTIFACTORY_URL,SENTRY_AUTH_TOKEN"). Builds get only the basics, proxy and
    # CA settings and tool configuration (app/services/build_env.py); list here
    # what else your builds read from the host.
    build_env_passthrough: str = ""

    # === Build isolation (app/services/isolation.py) ===
    # Run each Git build as its own unprivileged system account, so that its code
    # cannot read the service's files or another build's. "auto": where the service
    # may switch users, and as the service's account, with a warning, where it may
    # not. "required": refuse a build that cannot be isolated, a build of a folder
    # on this server among them. "off": never.
    build_isolation: Literal["auto", "required", "off"] = "auto"
    # The first of the MAX_CONCURRENT_BUILDS uids (and gids) builds run as. Nothing
    # else on the host may use them: every process of such a uid is killed when its
    # build ends. A second Packwright on the host needs a range of its own.
    build_uid_start: int = 50000
    # Size cap in GiB of the C compile caches of isolated builds, one per project,
    # together. Uncapped (0) each is still held to ccache's own limit, 5 GiB.
    compile_cache_max_gb: float = 5

    # === Compile cache ===
    # Nuitka's cache directory (NUITKA_CACHE_DIR), which holds the ccache store
    # that lets a rebuild reuse unchanged C files. Empty (the default) leaves
    # Nuitka's own choice: ~/.cache/Nuitka of the user running the service.
    # Set it when that home is not persistent (a container) or too small.
    nuitka_cache_dir: str = ""

    # === Notifications ===
    # The address people open Packwright at (e.g. https://packwright.example.com).
    # Build notifications link to the build's page with it; empty sends them
    # without a link, since the server cannot know its own public address.
    public_url: str = ""

    # === Workspace cleanup (git mode only) ===
    # Periodic background sweep of git_workspace_dir that deletes per-task
    # clones according to task status + age. Never touches running/pending.
    workspace_cleanup_enabled: bool = True
    # Days to keep successful task workspaces before deleting. Note: for
    # non-Docker tasks, downloading the output depends on the workspace
    # still existing — so this doubles as "how long output is downloadable".
    workspace_success_ttl_days: int = 7
    # Days to keep failed / cancelled task workspaces (kept longer so users
    # have time to debug).
    workspace_failed_ttl_days: int = 30
    # Days to keep "orphan" workspaces (dirs under git_workspace_dir that
    # have no matching row in the history table — usually crashed clones).
    workspace_orphan_ttl_days: int = 2
    # How often the background sweep runs, in hours.
    workspace_cleanup_interval_hours: int = 6
    # On successful NON-Docker build: delete everything in the workspace
    # except the output_dir. Lets the download endpoint keep working while
    # reclaiming source / .venv / .git bytes (typically 90% of workspace).
    workspace_shrink_on_success: bool = True
    # On successful DOCKER build: fully delete the workspace — the image
    # tar.gz already lives in docker_images_dir so nothing else
    # is needed from the workspace.
    workspace_docker_delete_on_success: bool = True

    # === Artifacts per project ===
    # The newest N outputs of a project's successful builds (exported images
    # included) are kept however old they are, and older ones are deleted. A project
    # can set its own number. 0 keeps them by age instead: workspace_success_ttl_days
    # and docker_images_ttl_days, which always apply to builds of no project.
    artifacts_keep_per_project: int = 10

    # === Refresh token retention ===
    # Token rotation mints a new row on every refresh (~1 per 15 min per open
    # tab) and revokes the old one, so this table only ever grows without a
    # sweep, almost all of it long expired. Rows are
    # deleted once they have been unusable for this many days; the window keeps
    # recently ended sessions visible in the active-session view.
    refresh_token_retention_days: int = 7

    # === Docker image exports ===
    # Threads for compressing the exported image, when pigz is installed.
    # `docker save | gzip` is single-threaded, so a multi-GB image spends
    # minutes on one core of a many-core host.
    #
    # Size it for real images (several GB), not a small test archive: measured
    # throughput was roughly gzip 32 MB/s, pigz -p 8 236 MB/s, pigz -p 32
    # 577 MB/s, so for a 16 GB image
    #
    #     gzip 8.4 min  |  -p 8 1.2 min  |  -p 32 28 s
    #
    # and the step from 8 to 32 threads is worth tens of seconds on large
    # images, while a sub-GB test makes it look like ~1 s. Still capped rather
    # than "every core": the host runs up to MAX_CONCURRENT_BUILDS Nuitka
    # compiles, disk write throughput becomes the limit long before that, and
    # the export is a burst at the end of a build rather than a sustained load.
    #
    # Ignored entirely when pigz is absent — the export falls back to gzip
    # rather than failing an image that is already built.
    docker_export_compress_threads: int = 32

    # Where exported Docker images (.tar.gz) are written by docker_worker.
    docker_images_dir: str = "./data/docker_images"
    # Periodically delete exported images older than the TTL (by mtime).
    # Runs on the same background loop as the workspace sweep.
    docker_images_cleanup_enabled: bool = True
    docker_images_ttl_days: int = 30

    # Each build's SHA256SUMS, manifest and SBOM (build_records.py). Never swept:
    # they say what an old release was made of after its output has expired.
    build_records_dir: str = "./data/build_records"

    @property
    def uv_binary(self) -> str:
        """Absolute path to uv: the configured value, else the one found on PATH."""
        return self.uv_bin or shutil.which("uv") or "uv"

    @property
    def subprocess_path(self) -> str:
        """PATH for build subprocesses: the configured value, else the current PATH."""
        return self.pre_build_path or os.environ.get("PATH", "")

    @property
    def build_env_passthrough_names(self) -> list[str]:
        """BUILD_ENV_PASSTHROUGH as a list of names."""
        return [n.strip() for n in self.build_env_passthrough.split(",") if n.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse the CSV CORS allowlist into a list of origins."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def local_source_root_list(self) -> list[str]:
        """Parse the CSV local-source allowlist into normalised absolute prefixes."""
        roots = []
        for r in self.local_source_roots.split(","):
            r = r.strip()
            if r:
                roots.append(str(Path(r).resolve()).rstrip("/") + "/")
        return roots

    @property
    def allowed_git_hosts(self) -> list[str]:
        """Parse the CSV allowlist into a list of hostnames (lowercased)."""
        return [h.strip().lower() for h in self.git_allowed_hosts.split(",") if h.strip()]

    @property
    def trusted_proxies(self) -> set[str]:
        """Parse the CSV trusted-proxy list into a set of IP strings."""
        return {p.strip() for p in self.trusted_proxy_ips.split(",") if p.strip()}

    def _resolve_url(self, *, async_driver: bool) -> str:
        """Resolve the database URL. Precedence: DATABASE_URL, then DB_* (Postgres),
        then a local SQLite file. `async_driver` selects the async vs sync driver."""
        if self.database_url:
            url = self.database_url
            # Normalise the driver to match the requested (a)sync mode.
            if url.startswith("postgresql"):
                base = url.split("://", 1)[1]
                return f"postgresql+asyncpg://{base}" if async_driver else f"postgresql://{base.replace('+asyncpg', '')}"
            if url.startswith("sqlite"):
                base = url.split("://", 1)[1]
                return f"sqlite+aiosqlite://{base}" if async_driver else f"sqlite://{base}"
            return url
        if self.db_host:
            driver = "postgresql+asyncpg" if async_driver else "postgresql"
            return f"{driver}://{self.db_user}:{self.db_password}@{self.db_host}:{self.db_port}/{self.db_name}"
        # Default: a local SQLite file (created on first use).
        db_path = Path("./data", SQLITE_FILE_NAME).resolve()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        move_legacy_sqlite_file(db_path)
        driver = "sqlite+aiosqlite" if async_driver else "sqlite"
        return f"{driver}:///{db_path}"

    @property
    def async_database_url(self) -> str:
        """Async SQLAlchemy URL (used by the app engine and alembic)."""
        return self._resolve_url(async_driver=True)

    @property
    def sync_database_url(self) -> str:
        """Sync SQLAlchemy URL (for tooling that needs a sync driver)."""
        return self._resolve_url(async_driver=False)

    @property
    def is_sqlite(self) -> bool:
        return self.async_database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
