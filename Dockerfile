# Packwright — the build server and everything its builds need, in one image.
#
#   docker compose up -d          # see docker-compose.yml
#
# Everything Packwright keeps (database, generated secrets, clones, outputs,
# exported images, the compile cache) lives under /data: mount a volume there.
# The service runs as the unprivileged user "packwright" (uid 1000), and each Git
# build as an account of its own (uid 50000 and up). Read SECURITY.md: anyone who
# can start a build can run code inside this container.

# ---- Console (React) ---------------------------------------------------------
FROM node:22-bookworm-slim AS console
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# prebuild syncs the version shown in the console from ../pyproject.toml.
COPY pyproject.toml /src/pyproject.toml
RUN npm run build

# ---- Tools copied in as single binaries --------------------------------------
FROM ghcr.io/astral-sh/uv:0.13.8 AS uv
FROM docker:28-cli AS dockercli
# Lists the system packages of the images Packwright builds, for their SBOM.
FROM ghcr.io/anchore/syft:v1.58.0 AS syft
FROM node:22-bookworm-slim AS node

# ---- Runtime -------------------------------------------------------------------
FROM python:3.13-slim-bookworm

# gcc/g++ + patchelf: Nuitka standalone builds. ccache: rebuilds reuse unchanged
# C files. git: Git-source builds. pigz: faster image export. tini: reaps the
# compilers and test runs builds start.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential patchelf ccache git ca-certificates pigz tini \
 && rm -rf /var/lib/apt/lists/*

# Node for frontend builds (npm; yarn and pnpm through corepack) and the docker
# CLI for Docker output. Copied rather than installed: no extra repositories.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
 && corepack enable
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
# Docker builds run with BuildKit, which the CLI refuses without its buildx plugin.
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=syft /syft /usr/local/bin/syft

RUN useradd --create-home --uid 1000 packwright \
 && mkdir -p /app /data /opt/uv \
 && chown packwright:packwright /app /data /opt/uv

# How the service starts a build as another account (app/services/isolation.py): a
# copy of setpriv that may switch users, for the service's group only. A container
# started with no-new-privileges or without the SETUID and SETGID capabilities
# cannot use it, and then builds run as the service (BUILD_ISOLATION).
# The names are for tools that look their user up; more builds at once work too.
RUN apt-get update && apt-get install -y --no-install-recommends libcap2-bin \
 && install -D -m 0750 -o root -g packwright /usr/bin/setpriv /usr/local/libexec/packwright/setpriv \
 && setcap cap_setuid,cap_setgid+ep /usr/local/libexec/packwright/setpriv \
 && apt-get purge -y --auto-remove libcap2-bin && rm -rf /var/lib/apt/lists/* \
 && for uid in $(seq 50000 50015); do \
      groupadd --gid "$uid" "pwbuild$uid" \
      && useradd --uid "$uid" --gid "$uid" --no-create-home --home-dir /nonexistent \
           --shell /usr/sbin/nologin "pwbuild$uid" || exit 1; \
    done

# Interpreters uv installs (for the Nuitka venvs below, and found by builds on
# their PATH) live in the image.
ENV UV_PYTHON_INSTALL_DIR=/opt/uv/python \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PATH=/app/.venv/bin:$PATH

USER packwright
WORKDIR /app

# The service's own dependencies first, so code changes reuse this layer.
COPY --chown=packwright:packwright pyproject.toml uv.lock .python-version ./
RUN UV_PYTHON_DOWNLOADS=never uv sync --locked --no-dev --no-install-project --no-cache

# One Nuitka venv per Python version a build can target (3.12, 3.13, 3.14): an
# executable is bound to the Python that compiled it.
COPY --chown=packwright:packwright scripts/setup_nuitka_venvs.sh scripts/
# The interpreters come from GitHub releases (python-build-standalone), which
# answer 504 now and then under load: retry harder than uv's default 3.
RUN UV_CACHE_DIR=/tmp/uv-cache UV_HTTP_RETRIES=10 bash scripts/setup_nuitka_venvs.sh && rm -rf /tmp/uv-cache

COPY --chown=packwright:packwright main.py alembic.ini ./
COPY --chown=packwright:packwright alembic/ alembic/
COPY --chown=packwright:packwright app/ app/
COPY --chown=packwright:packwright deploy/docker/entrypoint.sh deploy/docker/
COPY --chown=packwright:packwright --from=console /src/frontend/dist frontend/dist

# Every default path is ./data/... (database, workspace, images); generated
# secrets are appended to /app/.env. Both point into the /data volume.
RUN ln -s /data /app/data && ln -s /data/.env /app/.env

ENV HOST=0.0.0.0 \
    PORT=5018 \
    NUITKA_CACHE_DIR=/data/nuitka-cache \
    BOOTSTRAP_UV_CACHE_DIR=/data/uv-cache \
    UV_CACHE_DIR=/data/uv-cache

VOLUME ["/data"]
EXPOSE 5018
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"5018\")}/health', timeout=4)"

ENTRYPOINT ["tini", "--", "deploy/docker/entrypoint.sh"]
CMD ["python", "main.py"]
