# Security policy

## Report a vulnerability

Please report security issues privately through GitHub's
[security advisories](https://github.com/xianhong1208/packwright/security/advisories/new), not in a
public issue. Include the version (`/health` reports it), what you did and what happened.

## Supported versions

Only the latest release on `main` receives security fixes.

## Trust model

Packwright builds other people's code, so **`task:create` is effectively code execution on the build
host**: a Git build clones a repository and runs its `npm install` scripts, and the smoke test runs
the compiled binary. That is inherent to a build server.

The security boundary is therefore **account approval**: self-registered accounts start inactive
and an administrator must activate them. Path confinement, Git URL validation, argv-only
subprocesses, token masking and rate limiting are defence in depth, not a sandbox.

Where the server allows it, each Git build runs as an unprivileged account of its own (see
[Build isolation](docs/configuration.md#build-isolation)). It cannot read Packwright's `.env` and
database or the files of other builds, and cannot signal the service. It can still use the network,
the CPU, memory and disk, and read what every account on the host may read. It is a separate user,
not a virtual machine.

Run Packwright on a dedicated host or VM, behind HTTPS, and only for people you would give a shell.

## Known limitations

- **Single process.** Task state, WebSocket connections and the build semaphore live in memory, so
  run one server process (no multiple uvicorn workers).
- **Build environment values are stored in plain text.** The `.env` content and Docker runtime
  variables entered for a build are kept in the build history and shown to whoever can read that
  history, unmasked, by design: the history is how users see how a working build was configured,
  and anyone who can read it can already run a build. Treat the database and its backups as
  secrets.
- **Some builds run as the service user:** builds of a folder on the server (`LOCAL_SOURCE_ROOTS`),
  and every build where isolation is not possible or is switched off. They can read any file that
  account can, including `.env` and the database. The Machine page, the startup log and each build's
  page say when this is so; `BUILD_ISOLATION=required` refuses such builds.
- **Builds do not inherit the service's environment**, isolated or not: only the basics, proxy and CA
  settings, tool configuration and what `BUILD_ENV_PASSTHROUGH` lists. `JWT_SECRET_KEY` or
  `SETTINGS_ENCRYPTION_KEY` passed through systemd or a container stays out of them.
- **Isolation needs a service that may switch users.** In the Docker image the service runs as uid
  1000, and a copy of `setpriv` with `cap_setuid` and `cap_setgid`, for the service's group only, starts
  the builds. Whoever takes over the service itself can therefore become root inside the container.
- **`docker build` is not isolated by this.** The service runs it, and its `RUN` lines run in Docker's
  own containers.
- **First start.** Without `BOOTSTRAP_ADMIN_PASSWORD`, a random admin password is printed once in the
  startup log; sign in and change it.
- **Behind a proxy.** `X-Forwarded-For` is honoured only from addresses in `TRUSTED_PROXY_IPS`; leave
  it empty unless a proxy really sets the header.
- **SSRF.** Without `GIT_ALLOWED_HOSTS`, Git URLs that are IP literals in private, loopback or
  link-local ranges are refused, but host names are not resolved first. Set `GIT_ALLOWED_HOSTS` to
  the Git servers you use for a strict allow-list.
