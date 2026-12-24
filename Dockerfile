FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
WORKDIR /app

ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl unzip tar p7zip-full && rm -rf /var/lib/apt/lists/*

# SHA256SUMS from https://downloads.rclone.org/v1.76.1/
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) sha=76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31 ;; \
      arm64) sha=3eef4b7ed3f71f9d8c37ab63939caafb35f61441819bb91c53b4ce5c1181c698 ;; \
      *) echo "Unsupported architecture: $TARGETARCH"; exit 1 ;; \
    esac; \
    dist="rclone-v1.76.1-linux-$TARGETARCH"; \
    curl -fsSL --retry 3 "https://downloads.rclone.org/v1.76.1/$dist.zip" -o /tmp/rclone.zip; \
    echo "$sha  /tmp/rclone.zip" | sha256sum -c -; \
    unzip -p /tmp/rclone.zip "$dist/rclone" > /usr/local/bin/rclone; \
    chmod 755 /usr/local/bin/rclone; rm /tmp/rclone.zip; rclone version

COPY requirements.txt .
RUN pip install --only-binary=:all: --require-hashes --no-cache-dir -r requirements.txt

# Verify the release asset before decompressing the Restic binary.
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) sha=0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7 ;; \
      arm64) sha=1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef ;; \
      *) exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 "https://github.com/restic/restic/releases/download/v0.20.0/restic_0.20.0_linux_${TARGETARCH}.bz2" -o /tmp/restic.bz2; \
    echo "$sha  /tmp/restic.bz2" | sha256sum -c -; \
    python -c "import bz2, shutil, sys; shutil.copyfileobj(bz2.open('/tmp/restic.bz2'), sys.stdout.buffer)" > /usr/local/bin/restic; \
    chmod 755 /usr/local/bin/restic; rm /tmp/restic.bz2; restic version

ENV PYTHONPATH=/app BACKUP_GUARD_KEY_FILE=/run/guard-keys/secret.key
COPY .streamlit/config.toml .streamlit/config.toml
COPY app/ app/
COPY main.py entrypoint.sh ./
RUN chmod +x entrypoint.sh
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python -m app.healthcheck && curl --fail --max-time 5 http://localhost:8501/_stcore/health || exit 1

CMD ["./entrypoint.sh"]
