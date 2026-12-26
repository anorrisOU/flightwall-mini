FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 WALL_DATA=/data
WORKDIR /srv
COPY requirements.txt .
# 32-bit ARM (Raspberry Pi 2): there is no ready-made Pillow wheel, so pip compiles it and needs these
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev zlib1g-dev libjpeg-dev \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt
COPY fonts ./fonts
COPY app ./app
USER 1000:1000
EXPOSE 8770
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8770/healthz', timeout=4)"
CMD ["python", "-m", "app.server"]
