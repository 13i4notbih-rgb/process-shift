ARG PYTHON_IMAGE=python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2
FROM ${PYTHON_IMAGE}

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY service/requirements.txt ./service/
# Optional wheel mirror for a disconnected build.
ARG PIP_NO_INDEX
ARG PIP_FIND_LINKS
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r service/requirements.txt \
    && python -m pip check

COPY starter/__init__.py starter/core.py ./starter/
COPY examples/demo.csv ./examples/
COPY service/__init__.py service/config.py ./service/
COPY service/contracts/*.py service/contracts/openapi.json ./service/contracts/
COPY service/api/*.py ./service/api/
COPY service/history/*.py ./service/history/
COPY bpi_replay.py ./
COPY data/profile_bpi.py ./data/
COPY service/storage/*.py ./service/storage/
COPY service/storage/migrations/*.sql ./service/storage/migrations/
COPY service/worker/*.py ./service/worker/
COPY ui/web/index.html ui/web/styles.css ui/web/app.js ./ui/web/
COPY ui/history/history.js ui/history/history.css ./ui/history/

USER 10001:10001
CMD ["python", "-m", "service.api"]
