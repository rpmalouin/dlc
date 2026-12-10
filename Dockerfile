#
# dlc — one yt-dlp engine, one job store, a CLI and a web view over it.
#
# Pinned by digest for reproducible rebuilds; .github/dependabot.yml carries a
# docker-ecosystem entry so the digest is bumped when the tag moves.
FROM python:alpine@sha256:016508ba505da24f7139765bc4bb669df4e88eb2f12eeadd571bf2f88d7533df

# JS runtime for YouTube's challenge scripts: deno where the arch has it, nodejs
# otherwise. deno's permission model is default-deny and is what yt-dlp prefers.
RUN apk add --no-cache ffmpeg tzdata && \
  ARCH=$(apk --print-arch) && \
  case "$ARCH" in \
    x86_64|aarch64) \
      apk add --no-cache deno \
      ;; \
    *) \
      apk add --no-cache nodejs && \
      mkdir -p /etc/yt-dlp && \
      echo "--js-runtimes node" > /etc/yt-dlp/config \
      ;; \
  esac

RUN mkdir -p /usr/src/app
WORKDIR /usr/src/app

COPY pyproject.toml ./
COPY dlc ./dlc

# Build deps are needed only while installing (some wheels are sdist-only on alpine).
RUN apk --update-cache add --virtual build-dependencies gcc libc-dev make \
  && pip install --no-cache-dir . \
  && apk del build-dependencies \
  && rm -rf /root/.cache /usr/src/app/dlc.egg-info

# pip is not needed at runtime and its vendored libraries are the only CVE findings
# scanners report for this base; removing it also means nothing can be installed
# inside the container.
RUN python -m pip uninstall -y pip \
  && rm -rf /usr/local/lib/python*/ensurepip/_bundled/*.whl \
  && python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('pip') is None else 1)"

# Unprivileged, and owner of nothing but its two data paths.
RUN adduser -D -u 1000 -h /home/dlc dlc \
  && mkdir -p /data /out \
  && chown -R 1000:1000 /data /out /home/dlc /usr/src/app

USER dlc

ENV PYTHONDONTWRITEBYTECODE=1 \
  PYTHONUNBUFFERED=1 \
  HOME=/home/dlc \
  DLC_STATE_DIR=/data \
  DLC_OUTPUT_DIR=/out

VOLUME ["/data", "/out"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import socket; socket.create_connection(('127.0.0.1', 8080), 3)"

CMD ["dlc", "serve"]
