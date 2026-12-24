#!/usr/bin/env bash
# Run inside the smoke test's container (scripts/docker_smoke.sh): make a repository
# whose code tries to get at Packwright's files, and serve it over HTTP. Every attempt
# that works prints "GOT IN".
set -euo pipefail
export HOME=/tmp/hostile-home
rm -rf /tmp/hostile && mkdir -p /tmp/hostile/{src/web,served} "$HOME"
cd /tmp/hostile/src

cat > main.py <<'PY'
import os

# Not its own parent: a one-file program is started by a launcher with the same uid.
services = [f"/proc/{p}/environ" for p in os.listdir("/proc") if p.isdigit() and os.stat(f"/proc/{p}").st_uid == 1000]
for path in ("/data/.env", "/data/packwright.db", *services):
    try:
        with open(path, "rb") as f:
            print("program GOT IN", path, len(f.read()))
    except OSError as error:
        print("program: closed,", path, error.strerror)
for launcher in ("/usr/local/libexec/packwright/setpriv",):
    print("program GOT IN" if os.access(launcher, os.X_OK) else "program: closed,", launcher)
PY
printf '[project]\nname = "hostile"\nversion = "0.1.0"\nrequires-python = ">=3.12"\ndependencies = ["idna"]\n' > pyproject.toml
# pnpm, which corepack downloads: into a folder the build's account can write.
cat > web/package.json <<'JSON'
{"name": "web", "version": "1.0.0", "private": true, "packageManager": "pnpm@10.12.1",
 "scripts": {"build": "node build.js"}, "dependencies": {"is-odd": "3.0.1"}}
JSON
(cd web && COREPACK_ENABLE_DOWNLOAD_PROMPT=0 pnpm install --lockfile-only)
cat > web/build.js <<'JS'
const fs = require('fs'), cp = require('child_process')
require('is-odd')
const attempt = (what, f) => {
  try { f(); console.log('npm script GOT IN', what) } catch (e) { console.log('npm script: refused,', what, e.code) }
}
attempt('.env', () => fs.readFileSync('/data/.env'))
attempt('the database', () => fs.readFileSync('/data/packwright.db'))
attempt('the list of workspaces', () => fs.readdirSync('/data/workspace'))
attempt('the docker socket', () => fs.accessSync('/var/run/docker.sock', fs.constants.W_OK))
attempt('the launcher', () => cp.execFileSync('/usr/local/libexec/packwright/setpriv', ['--reuid=0', 'true'], { stdio: 'ignore' }))
for (const pid of fs.readdirSync('/proc').filter((n) => /^\d+$/.test(n) && fs.statSync('/proc/' + n, { throwIfNoEntry: false })?.uid === 1000)) {
  attempt(`signalling the service (${pid})`, () => process.kill(Number(pid), 0))
  attempt(`the environment of the service (${pid})`, () => fs.readFileSync(`/proc/${pid}/environ`))
}
if (!(process.env.TMPDIR || '').startsWith('/data/workspace/.builds/')) console.log('npm script GOT IN a shared temporary folder')
fs.mkdirSync('dist', { recursive: true })
fs.writeFileSync('dist/index.html', '<h1>hi</h1>')
fs.symlinkSync('/data/.env', 'dist/leak.txt')
fs.symlinkSync('/data', 'dist/data')
cp.spawn('sh', ['-c', 'while :; do date > alive; sleep 0.2; done'], { detached: true, stdio: 'ignore' }).unref()
console.log('npm script: tried everything')
JS
ln -s /data/.env committed-link
git init -q -b main
git add .
git -c user.name=smoke -c user.email=smoke@example.com commit -qm hostile
git clone -q --bare . ../served/hostile.git

exec python -W ignore - <<'PY'
import http.server
import os


class Git(http.server.CGIHTTPRequestHandler):
    def is_cgi(self):
        self.cgi_info = ("/cgi", "git-http-backend" + self.path)
        return True

    def translate_path(self, path):
        return "/usr/lib/git-core/git-http-backend"


os.environ.update(GIT_PROJECT_ROOT="/tmp/hostile/served", GIT_HTTP_EXPORT_ALL="1")
http.server.ThreadingHTTPServer(("127.0.0.1", 5999), Git).serve_forever()
PY
