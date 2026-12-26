FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git g++ make zlib1g-dev libjpeg-dev libffi-dev && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "platformio==6.1.*" "esptool>=5,<6" Pillow
# PlatformIO's ESP32-S3 compiler for 32-bit ARM is built for the old soft-float ABI (armel), but this image is armhf.
# These add the armel loader (/lib/ld-linux.so.3) and libraries it needs, next to the normal ones.
RUN dpkg --add-architecture armel && apt-get update \
    && apt-get install -y --no-install-recommends libc6:armel libgcc-s1:armel libstdc++6:armel \
    && rm -rf /var/lib/apt/lists/*
ENV PLATFORMIO_CORE_DIR=/pio PLATFORMIO_SETTING_ENABLE_TELEMETRY=no
WORKDIR /fw
