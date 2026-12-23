"""Start the loopback API with API-role credentials only."""

import argparse
import os
import socket

import uvicorn

from service.api.app import build
from service.api.auth import Identities
from service.config import DEFAULT_PORT, HOST, TOKEN_NAMES, database_url
from service.history.store import PostgresHistory
from service.storage.postgres import Postgres, connections


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--port", type=int, default=DEFAULT_PORT)
    source.add_argument("--fd", type=int, help="Pre-bound loopback socket from the demo launcher")
    parser.add_argument(
        "--in-container",
        action="store_true",
        help="Listen on the container network. Publish the port on the host's loopback only",
    )
    args = parser.parse_args()
    address = "0.0.0.0" if args.in_container else HOST
    identities = Identities(*(os.getenv(k, "") for k in TOKEN_NAMES))
    listener = socket.socket(fileno=args.fd) if args.fd is not None else socket.socket()
    with listener, connections(database_url()) as pool:
        if args.fd is None:
            listener.bind((address, args.port))
        if listener.getsockname()[0] != address:
            raise SystemExit("Loopback required")
        app = build(Postgres(pool), identities, PostgresHistory(pool))
        config = uvicorn.Config(app, host=address, ws="none", proxy_headers=False, access_log=False)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
