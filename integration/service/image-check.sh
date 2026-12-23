#!/bin/sh
# Optional smoke test on a local Docker engine. All containers share only
# the database container's private loopback. No ports or data volumes published.
set +x
set -eu
image=${1:-processshift:v1}
postgres_image=${2:-postgres:16.16-alpine@sha256:38fc304aa5b136f221507ef048367b45c83eb46f171b72bb944de128966a79d6}
cd "$(dirname "$0")/../.."
test -f acceptance/backend/check.py
endpoint=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
case "$endpoint" in
    unix://*) ;;
    *) echo "Use a local Docker socket" >&2; exit 1 ;;
esac
unset DOCKER_CONTEXT
export DOCKER_HOST="$endpoint"
db=
api=
worker=
cleanup() {
    for id in "$worker" "$api" "$db"; do
        if [ -n "$id" ]; then docker rm -fv "$id" >/dev/null; fi
    done
}
trap cleanup EXIT
trap 'exit 1' INT TERM
random() {
    od -An -N32 -tx1 -v /dev/urandom | tr -d '[:space:]'
}
POSTGRES_PASSWORD=$(random)
migrate_password=$(random)
api_password=$(random)
worker_password=$(random)
import_password=$(random)
export POSTGRES_PASSWORD
db=$(docker run --network none -d -e POSTGRES_PASSWORD "$postgres_image" \
    -c listen_addresses=127.0.0.1 -c log_min_error_statement=panic)
network=container:$db
n=0
until docker exec "$db" pg_isready -q -h 127.0.0.1 -U postgres; do
    n=$((n+1))
    [ "$n" -lt 30 ] || exit 1
    sleep 1
done
docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U postgres <<SQL
SELECT version();
CREATE ROLE ps_migrate LOGIN PASSWORD '$migrate_password';
CREATE ROLE ps_api LOGIN PASSWORD '$api_password';
CREATE ROLE ps_worker LOGIN PASSWORD '$worker_password';
CREATE ROLE ps_import LOGIN PASSWORD '$import_password';
CREATE DATABASE processshift OWNER ps_migrate;
REVOKE ALL ON DATABASE processshift FROM PUBLIC;
GRANT CONNECT ON DATABASE processshift TO ps_api, ps_worker, ps_import;
SQL

PS_DSN="postgresql://ps_migrate:$migrate_password@127.0.0.1/processshift"
PS_A_TOKEN=$(random)
PS_B_TOKEN=$(random)
PS_VIEW_TOKEN=$(random)
export PS_DSN PS_A_TOKEN PS_B_TOKEN PS_VIEW_TOKEN
docker run --rm --network "$network" -e PS_DSN "$image" python -m service.storage.migrate
PS_DSN="postgresql://ps_worker:$worker_password@127.0.0.1/processshift"
worker=$(docker run --network "$network" -d -e PS_DSN "$image" python -m service.worker)
PS_DSN="postgresql://ps_api:$api_password@127.0.0.1/processshift"
api=$(docker run --network "$network" -d -e PS_DSN -e PS_A_TOKEN -e PS_B_TOKEN -e PS_VIEW_TOKEN "$image")
n=0
until docker exec "$api" python -c \
    "from http.client import HTTPConnection; c=HTTPConnection('127.0.0.1',8000,timeout=3); c.request('GET','/ready'); assert c.getresponse().status == 200" 2>/dev/null; do
    n=$((n+1))
    [ "$n" -lt 15 ] || exit 1
    sleep 1
done
docker exec -i "$api" python -B - <<'PY'
from http.client import HTTPConnection
from pathlib import Path

assets = {"index.html", "styles.css", "app.js"}
assert {p.name for p in Path("ui/web").iterdir()} == assets
assert {p.name for p in Path("ui/history").iterdir()} == {"history.js", "history.css"}
for asset in sorted(assets):
    c = HTTPConnection("127.0.0.1", 8000, timeout=3)
    c.request("GET", "/operator/" + ("" if asset == "index.html" else asset))
    response = c.getresponse()
    assert response.status == 200 and response.read() == Path("ui/web", asset).read_bytes()
    c.close()
for path, expected in [("/operator/tests/fixtures.cjs", 404), ("/v1/datasets", 401)]:
    c = HTTPConnection("127.0.0.1", 8000, timeout=3)
    c.request("GET", path)
    assert c.getresponse().status == expected
    c.close()
print("PASS operator HTML, CSS and JS, no test files, API requires authentication")
PY
docker run --rm --network "$network" -e PS_A_TOKEN -e PS_B_TOKEN -e PS_VIEW_TOKEN \
    -v "$PWD/acceptance/backend:/app/acceptance/backend:ro" "$image" \
    python -B acceptance/backend/check.py --port 8000
