"""Start one independent analysis worker."""

import signal

from service.config import database_url
from service.storage.postgres import Jobs, connections
from service.worker.runner import serve


def stop(_signum, _frame):
    # Unwind the active calculation and release database resources on shutdown.
    raise SystemExit(0)


def main():
    signal.signal(signal.SIGTERM, stop)
    with connections(database_url(), size=1) as pool:
        serve(Jobs(pool))


if __name__ == "__main__":
    main()
