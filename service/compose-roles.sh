#!/bin/sh
# Runs once when the Compose database is created. Passwords come from .env.
set -eu
psql -X -q -v ON_ERROR_STOP=1 -U postgres \
    -v migrate="$MIGRATE_PASSWORD" -v api="$API_PASSWORD" \
    -v worker="$WORKER_PASSWORD" -v import="$IMPORT_PASSWORD" <<'SQL'
CREATE ROLE ps_migrate LOGIN PASSWORD :'migrate';
CREATE ROLE ps_api LOGIN PASSWORD :'api';
CREATE ROLE ps_worker LOGIN PASSWORD :'worker';
CREATE ROLE ps_import LOGIN PASSWORD :'import';
CREATE DATABASE processshift OWNER ps_migrate;
REVOKE ALL ON DATABASE processshift FROM PUBLIC;
GRANT CONNECT ON DATABASE processshift TO ps_api, ps_worker, ps_import;
SQL
