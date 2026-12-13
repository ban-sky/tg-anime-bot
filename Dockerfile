FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

# UID 1000 matches the default PUID on most NAS setups; override with
# `user:` in docker-compose.yml when your media owner differs.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data /session /downloads "/media/动漫" \
    && chown -R app:app /data /session /downloads /media

USER app
WORKDIR /app

# Use CMD (not ENTRYPOINT) so that
#   docker compose run --rm animebot animebot-login
# can replace the default command.
CMD ["python", "-m", "animebot"]
