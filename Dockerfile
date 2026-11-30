FROM python:3.12-slim

LABEL org.opencontainers.image.title="NRKarr" \
      org.opencontainers.image.source="https://github.com/mostafty/NRKarr" \
      org.opencontainers.image.licenses="GPL-3.0-only"

# ffmpeg: nrkdownload uses it to save NRK's streams. fonts: text posters. tzdata: local dates for "new episodes from today".
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Inside the container: settings and database in /data, the library in /media (both mounted from the host).
ENV NRKARR_DATA_DIR=/data \
    NRKARR_SHOWS_DIR=/media/Shows \
    NRKARR_MOVIES_DIR=/media/Movies \
    NRKARR_STAGING_DIR=/media/.staging \
    NRKARR_DOCKER=1 \
    PYTHONUNBUFFERED=1

EXPOSE 8899
HEALTHCHECK --interval=1m --timeout=10s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8899/api/status', timeout=8)"
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8899"]
