#!/usr/bin/env bash
# End-to-end check of the Docker image: start it, build a real program twice
# through the API, then recreate the container on the same volume and check
# nothing was lost. Run from the repository root:
#
#   bash scripts/docker_smoke.sh            # builds packwright:smoke first
#   IMAGE=packwright:local SKIP_BUILD=1 bash scripts/docker_smoke.sh
set -euo pipefail

IMAGE="${IMAGE:-packwright:smoke}"
NAME=packwright-smoke
VOLUME=packwright-smoke-data
REGISTRY=packwright-smoke-registry
PORT="${SMOKE_PORT:-5918}"
BASE="http://127.0.0.1:$PORT"
PASSWORD="smoke-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
WORK="$(mktemp -d)"

cleanup() {
    status=$?
    if [ $status -ne 0 ]; then
        echo "---- container log (last 200 lines) ----"
        docker logs --tail 200 "$NAME" 2>&1 || true
    fi
    docker rm -fv "$NAME" "$NAME-nnp" "$REGISTRY" >/dev/null 2>&1 || true
    docker volume rm "$VOLUME" >/dev/null 2>&1 || true
    # The builds wrote into the mounted folder as the container's uid 1000;
    # remove those files as root inside a container, or rm here is refused.
    docker run --rm --user 0 --entrypoint rm -v "$WORK:/work" "$IMAGE" -rf /work/projects >/dev/null 2>&1 || true
    rm -rf "$WORK" 2>/dev/null || true
    exit $status
}
trap cleanup EXIT

json() { python3 -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {}, {'d': d}))" "$1"; }

if [ "${SKIP_BUILD:-0}" != "1" ]; then
    docker build -t "$IMAGE" .
fi

# A small program with one stdlib-heavy import, so there are C files to cache.
mkdir -p "$WORK/projects/hello"
cat > "$WORK/projects/hello/main.py" <<'PY'
import json


def main() -> None:
    print(json.dumps({"hello": "packwright"}))


if __name__ == "__main__":
    main()
PY
printf '[project]\nname = "hello"\nversion = "0.1.0"\nrequires-python = ">=3.13"\ndependencies = []\n' \
    > "$WORK/projects/hello/pyproject.toml"
chmod -R a+rwX "$WORK/projects"   # the container runs as uid 1000

start() {
    docker run -d --name "$NAME" -p "127.0.0.1:$PORT:5018" \
        -v "$VOLUME:/data" -v "$WORK/projects:/srv/projects" \
        -e BOOTSTRAP_ADMIN_PASSWORD="$PASSWORD" -e LOCAL_SOURCE_ROOTS=/srv/projects \
        -e GIT_ALLOWED_HOSTS=127.0.0.1 -v /var/run/docker.sock:/var/run/docker.sock \
        --group-add "$(stat -c %g /var/run/docker.sock)" \
        "$IMAGE" >/dev/null
    for _ in $(seq 1 90); do
        if curl -fsS "$BASE/health" >/dev/null 2>&1; then return 0; fi
        sleep 1
    done
    echo "service did not become healthy" >&2
    return 1
}

start
echo "ok: service is up ($(curl -fsS "$BASE/health" | json "d.get('version')"))"

TOKEN=$(curl -fsS -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
    -d "{\"username\":\"admin\",\"password\":\"$PASSWORD\"}" | json "d['access_token']")
AUTH=(-H "Authorization: Bearer $TOKEN")

# The project's .venv, made inside the container as a real user would.
docker exec "$NAME" uv venv --python 3.13 /srv/projects/hello/.venv >/dev/null

cache=$(curl -fsS "${AUTH[@]}" "$BASE/api/monitoring/compile-cache")
[ "$(echo "$cache" | json "d['enabled']")" = "True" ] || { echo "compile cache is off: $cache" >&2; exit 1; }
echo "ok: compile cache on, store in $(echo "$cache" | json "d['directory']")"

build() {   # build [more config fields, as JSON starting with a comma] [project name]
    local body id status
    body='{"project_name":"'"${2:-hello}"'","config":{"project_name":"hello","project_type":"backend_only",
      "source_type":"local","project_path":"/srv/projects/hello","entry_point":"main.py",
      "python_version":"auto","pack_mode":"external","onefile":true,"verify_after_build":true'"${1:-}"'}}'
    id=$(curl -fsS -X POST "${AUTH[@]}" -H 'Content-Type: application/json' "$BASE/api/tasks" -d "$body" | json "d['id']")
    for _ in $(seq 1 600); do
        status=$(curl -fsS "${AUTH[@]}" "$BASE/api/tasks/$id" | json "d['status'].lower()")
        case "$status" in completed|failed|cancelled) break ;; esac
        sleep 2
    done
    if [ "$status" != completed ]; then
        echo "build $id ended $status" >&2
        curl -fsS "${AUTH[@]}" "$BASE/api/tasks/$id/logs" | tail -c 4000 >&2 || true
        return 1
    fi
    echo "$id"
}

first=$(build)
result=$(curl -fsS "${AUTH[@]}" "$BASE/api/history/$first" | json "d['result']")
echo "ok: first build passed: $result" | cut -c1-300
[ "$(curl -fsS "${AUTH[@]}" "$BASE/api/history/$first" | json "d['result']['verify']['status']")" = pass ]

second=$(build)
hits=$(curl -fsS "${AUTH[@]}" "$BASE/api/history/$second" | json "(d['result'].get('compile_cache') or {}).get('hits', 0)")
[ "$hits" -gt 0 ] || { echo "the rebuild reused no C files" >&2; exit 1; }
echo "ok: rebuild reused $hits C files from the compile cache"

# A Git build is isolated: code of the project tries to read the service's files, as
# its package script and as the program in the smoke test. Its repository is served
# from inside the container, the only place a build of this container can reach.
isolation=$(curl -fsS "${AUTH[@]}" "$BASE/api/monitoring/isolation")
[ "$(echo "$isolation" | json "d['available']")" = True ] || { echo "builds are not isolated: $isolation" >&2; exit 1; }
docker cp -q scripts/smoke_hostile.sh "$NAME:/tmp/smoke_hostile.sh"
docker exec -d "$NAME" bash /tmp/smoke_hostile.sh
for _ in $(seq 1 30); do
    docker exec "$NAME" git ls-remote http://127.0.0.1:5999/hostile.git >/dev/null 2>&1 && break
    sleep 1
done
hostile=$(build ',"project_type":"fullstack","source_type":"git","project_path":"","git_url":"http://127.0.0.1:5999/hostile.git",
  "git_ref":"main","frontend_dir":"web","frontend_output_dir":"dist","frontend_build_tool":"pnpm",
  "frontend_build_command":"build","python_version":"3.12"' hostile)
[ "$(curl -fsS "${AUTH[@]}" "$BASE/api/history/$hostile" | json "d['result']['isolation']['isolated']")" = True ]
curl -fsS "${AUTH[@]}" "$BASE/api/tasks/$hostile/logs" > "$WORK/hostile.log"
grep -q "npm script: tried everything" "$WORK/hostile.log" || { cat "$WORK/hostile.log" >&2; exit 1; }
if grep -q "GOT IN" "$WORK/hostile.log"; then grep "GOT IN" "$WORK/hostile.log" >&2; exit 1; fi
mkdir "$WORK/hostile"
curl -fsS "${AUTH[@]}" "$BASE/api/history/$hostile/download" | tar -xz -C "$WORK/hostile"
[ -f "$WORK/hostile/dist/web/dist/index.html" ] || { find "$WORK/hostile" | head -50 >&2; exit 1; }
[ -z "$(find "$WORK/hostile" -type l)" ] || { echo "a link out of the build reached the download" >&2; exit 1; }
[ -z "$(docker exec --user 0 "$NAME" find /data -uid +49999)" ] || { echo "files of a build account were left" >&2; exit 1; }
[ -z "$(docker exec "$NAME" sh -c 'cat /proc/[0-9]*/status 2>/dev/null | grep "^Uid:.*500[01][0-9]"')" ] \
    || { echo "a process of a build was left" >&2; exit 1; }
echo "ok: a hostile Git build was isolated and left nothing"

# Without the right to switch users, it still builds, and says that it does not isolate.
docker run -d --name "$NAME-nnp" --security-opt no-new-privileges -e BOOTSTRAP_ADMIN_PASSWORD="$PASSWORD" "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
    docker logs "$NAME-nnp" 2>&1 | grep -q "Builds are not isolated" && break
    sleep 1
done
docker logs "$NAME-nnp" 2>&1 | grep "Builds are not isolated"
docker rm -fv "$NAME-nnp" >/dev/null
echo "ok: a container that may not switch users says so"

# Every build's archive verifies where it is unpacked.
mkdir "$WORK/unpacked"
curl -fsS "${AUTH[@]}" "$BASE/api/history/$first/download" | tar -xz -C "$WORK/unpacked"
(cd "$WORK/unpacked" && sha256sum -c --strict --quiet SHA256SUMS)
json "[c['purl'] for c in d['components'] if c['name'] == 'python'][0]" < "$WORK/unpacked/sbom.cdx.json" >/dev/null
echo "ok: the download's SHA256SUMS verifies and its SBOM names the interpreter"

# A Docker build: the exported image matches its sum, and Syft (in this image)
# read the built image from the Docker daemon.
image=$(build ',"version":"0.1.0","docker_enabled":true,"docker_image_name":"packwright-smoke-hello"')
mkdir "$WORK/image"
(cd "$WORK/image" && curl -fsSOJ "${AUTH[@]}" "$BASE/api/history/$image/download")
for name in SHA256SUMS manifest.json sbom.cdx.json; do
    curl -fsS "${AUTH[@]}" -o "$WORK/image/$name" "$BASE/api/history/$image/records/$name"
done
docker rmi -f packwright-smoke-hello:0.1.0 >/dev/null 2>&1 || true

# Push that image to a real registry that wants a password, and run what Docker
# pulls from it: the only check that what `docker save` writes here goes through.
mkdir "$WORK/registry"
docker run --rm --entrypoint python "$IMAGE" -c \
    "import bcrypt,sys; print('ci:' + bcrypt.hashpw(sys.argv[1].encode(), bcrypt.gensalt(prefix=b'2a')).decode())" \
    "$PASSWORD" > "$WORK/registry/htpasswd"
docker run -d --name "$REGISTRY" -p 127.0.0.1:0:5000 -v "$WORK/registry:/auth:ro" \
    -e REGISTRY_AUTH=htpasswd -e REGISTRY_AUTH_HTPASSWD_REALM=smoke -e REGISTRY_AUTH_HTPASSWD_PATH=/auth/htpasswd \
    registry:3 >/dev/null
inside="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$REGISTRY"):5000"
outside="$(docker port "$REGISTRY" 5000/tcp | head -1)"
for _ in $(seq 1 30); do
    curl -s -o /dev/null "http://$outside/v2/" && break
    sleep 1
done
project=$(curl -fsS "${AUTH[@]}" "$BASE/api/projects" | json "[p['id'] for p in d if p['name'] == 'hello'][0]")
curl -fsS -X PUT "${AUTH[@]}" -H 'Content-Type: application/json' "$BASE/api/projects/$project/image-target" \
    -d "{\"image\":\"http://$inside/team/hello\",\"username\":\"ci\",\"token\":\"$PASSWORD\"}" >/dev/null
curl -fsS -X POST "${AUTH[@]}" -H 'Content-Type: application/json' "$BASE/api/history/$image/image" -d '{"tag":"0.1.0"}' >/dev/null
for _ in $(seq 1 60); do
    pushed=$(curl -fsS "${AUTH[@]}" "$BASE/api/history/$image/image")
    [ "$(echo "$pushed" | json "d['pushing']")" = False ] && break
    sleep 1
done
[ "$(echo "$pushed" | json "d['last']['ok']")" = True ] || { echo "the image was not pushed: $pushed" >&2; exit 1; }
export DOCKER_CONFIG="$WORK/docker-config"   # not the login of whoever runs this
echo "$PASSWORD" | docker login "$outside" -u ci --password-stdin >/dev/null 2>&1
docker pull -q "$outside/team/hello@$(echo "$pushed" | json "d['last']['digest']")" >/dev/null
docker pull -q "$outside/team/hello:0.1.0" >/dev/null
unset DOCKER_CONFIG
docker run --rm "$outside/team/hello:0.1.0" | grep -q '"hello": "packwright"'
docker rmi -f "$outside/team/hello:0.1.0" >/dev/null 2>&1 || true
docker rm -fv "$REGISTRY" >/dev/null
echo "ok: the image pushed to a registry can be pulled and runs"
(cd "$WORK/image" && sha256sum -c --strict --quiet SHA256SUMS)
debs=$(json "sum(c.get('purl', '').startswith('pkg:deb/') for c in d['components'])" < "$WORK/image/sbom.cdx.json")
[ "$debs" -gt 20 ] || { echo "the image's SBOM lists $debs Debian packages" >&2; cat "$WORK/image/manifest.json" >&2; exit 1; }
echo "ok: the image matches its checksum and its SBOM lists $debs Debian packages"

# Recreate the container on the same volume: builds, the database and the
# generated session secret must survive, or every upgrade signs everyone out.
docker rm -f "$NAME" >/dev/null
start
count=$(curl -fsS "${AUTH[@]}" "$BASE/api/history" | json "len(d)")
[ "$count" -ge 2 ] || { echo "history lost after recreating the container ($count builds)" >&2; exit 1; }
echo "ok: after recreating the container the old session still works and $count builds are listed"
docker rm -f "$NAME" >/dev/null

# docker-compose.yml as shipped: the first start must create "admin" with a
# random password printed in the log, and that password must sign in.
docker tag "$IMAGE" packwright:local
export COMPOSE_PROJECT_NAME=packwright-smoke
trap 'docker compose logs --tail 100 || true; docker compose down -v >/dev/null 2>&1 || true; cleanup' EXIT
docker compose up -d --no-build >/dev/null
for _ in $(seq 1 90); do
    curl -fsS http://127.0.0.1:5018/health >/dev/null 2>&1 && break
    sleep 1
done
generated=$(docker compose logs packwright 2>&1 | sed -n "s/.*Created bootstrap admin 'admin' with generated password: \([^ ]*\).*/\1/p" | head -1)
[ -n "$generated" ] || { echo "compose start printed no admin password" >&2; exit 1; }
curl -fsS -X POST http://127.0.0.1:5018/auth/login -H 'Content-Type: application/json' \
    -d "{\"username\":\"admin\",\"password\":\"$generated\"}" | json "d['access_token'][:8]" >/dev/null
echo "ok: docker compose up creates admin with the password from the log"
docker compose down -v >/dev/null
trap cleanup EXIT

echo "docker smoke test passed"
