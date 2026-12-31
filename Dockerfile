FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CREDENTIALS_DIRECTORY=/run/nault-credentials NAULT_PUSH_CONTAINER=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check \
    && groupadd -g 10001 nault && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin nault \
    && install -d -m 0700 -o nault -g nault /var/lib/nault-push /var/lib/nault-push-test
COPY backend/ /app/
COPY LICENSE /app/LICENSE
USER 10001:10001
EXPOSE 7085 7086
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s CMD python -c "import urllib.request; from settings import PORT; urllib.request.urlopen(f'http://127.0.0.1:{PORT}/healthz', timeout=8).close()"
CMD ["python", "nault_push.py"]
