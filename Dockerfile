FROM ubuntu:24.04

ARG VERSION=dev
LABEL org.opencontainers.image.title="DVD Maker" \
      org.opencontainers.image.description="Burn DVDs that play in any DVD player from your Plex, Jellyfin or Emby library" \
      org.opencontainers.image.source="https://github.com/Jetring1992/dvdmaker" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      net.unraid.docker.icon="https://raw.githubusercontent.com/Jetring1992/dvdmaker/main/docs/icon.png" \
      net.unraid.docker.webui="http://[IP]:[PORT:8080]/"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    DVDMAKER_FONT_DIR=/usr/share/fonts/dvdmaker \
    DVDMAKER_CONFIG=/config \
    DVDMAKER_WORK=/work \
    DVDMAKER_OUTPUT=/output \
    VIDEO_FORMAT=NTSC \
    LIBVA_DRIVER_NAME=iHD \
    LIBVA_DRIVERS_PATH=/usr/lib/jellyfin-ffmpeg/lib/dri:/usr/lib/x86_64-linux-gnu/dri \
    NVIDIA_DRIVER_CAPABILITIES=all \
    PATH=/opt/venv/bin:/usr/lib/jellyfin-ffmpeg:$PATH

# jellyfin-ffmpeg: FFmpeg with Intel Quick Sync (incl. the full-feature iHD driver that can
# encode MPEG-2), NVIDIA CUDA tone-mapping filters, and zscale for CPU tone-mapping.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
 && install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://repo.jellyfin.org/jellyfin_team.gpg.key | gpg --dearmor -o /etc/apt/keyrings/jellyfin.gpg \
 && echo "deb [signed-by=/etc/apt/keyrings/jellyfin.gpg] https://repo.jellyfin.org/ubuntu noble main" \
      > /etc/apt/sources.list.d/jellyfin.list \
 && apt-get update && apt-get install -y --no-install-recommends \
      jellyfin-ffmpeg7 \
      dvdauthor genisoimage dvd+rw-tools eject lsscsi sg3-utils util-linux \
      vainfo \
      python3 python3-venv \
      fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

COPY scripts/fetch_fonts.sh /tmp/fetch_fonts.sh
RUN sh /tmp/fetch_fonts.sh "$DVDMAKER_FONT_DIR" && rm /tmp/fetch_fonts.sh

WORKDIR /app
COPY pyproject.toml README.md /app/
COPY src /app/src
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir /app

EXPOSE 8080
VOLUME ["/config", "/work", "/output"]
CMD ["dvdmaker", "serve", "--host", "0.0.0.0", "--port", "8080"]
