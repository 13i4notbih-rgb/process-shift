"""Write random credentials for the local Compose demo to .env, which Git ignores.

python3 -B service/demo_env.py && docker compose up --build --wait
"""

import os
import secrets
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / ".env"
NAMES = (
    "POSTGRES_PASSWORD",
    "MIGRATE_PASSWORD",
    "API_PASSWORD",
    "WORKER_PASSWORD",
    "IMPORT_PASSWORD",
    "PS_A_TOKEN",
    "PS_B_TOKEN",
    "PS_VIEW_TOKEN",
)


def main() -> None:
    try:
        # O_EXCL keeps an existing file, which may belong to a running demo.
        handle = os.open(TARGET, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        sys.exit(".env already exists. Keep it, or delete it after `docker compose down -v`.")
    with os.fdopen(handle, "w") as file:
        file.writelines(f"{name}={secrets.token_hex(32)}\n" for name in NAMES)
    print("Wrote .env. Sign in with the value of PS_A_TOKEN.")


if __name__ == "__main__":
    main()
