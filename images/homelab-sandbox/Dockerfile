# Toolbox image for the homelab chat's code sandbox (docs/sandbox.md).
# Used by the private sandbox (sidecar next to LibreChat, no internet) and
# the online sandbox (namespace sandbox, internet but no home network).
# Built by .github/workflows/sandbox-image.yaml; bump VERSION to publish.
FROM python:3.13.18-slim-bookworm

# Command-line tools a model commonly reaches for. iptables is only used by
# the online sandbox's init container (as root, with NET_ADMIN) to block
# the home network and the cluster; the sandbox itself never has NET_ADMIN.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bash coreutils findutils grep sed gawk bc file less tree procps \
      zip unzip xz-utils bzip2 p7zip-full \
      curl wget ca-certificates jq sqlite3 git \
      imagemagick ffmpeg poppler-utils qpdf libimage-exiftool-perl \
      tesseract-ocr tesseract-ocr-eng pandoc \
      fonts-dejavu-core fonts-liberation fonts-noto-core fonts-noto-color-emoji \
      iptables openssl \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY app/ /app/
RUN python3 -m compileall -q /app \
 && useradd --uid 10001 --user-group --home-dir /nonexistent --no-create-home sandbox

USER 10001
WORKDIR /app
ENV PYTHONUNBUFFERED=1 MPLBACKEND=Agg
LABEL org.opencontainers.image.source=https://github.com/antodoms/homelab \
      org.opencontainers.image.description="Homelab chat code sandbox toolbox"
