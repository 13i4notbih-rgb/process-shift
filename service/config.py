"""One fixed demo endpoint. PostgreSQL credentials are process-specific."""

import os

HOST = "127.0.0.1"
DEFAULT_PORT = 8000
TOKEN_NAMES = ("PS_A_TOKEN", "PS_B_TOKEN", "PS_VIEW_TOKEN")
LEASE_SECONDS = 60
HEARTBEAT_SECONDS = 15


def database_url() -> str:
    value = os.environ.get("PS_DSN")
    if not value:
        raise SystemExit("Set PS_DSN for this process")
    return value
