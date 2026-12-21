FROM python:3.12-slim

WORKDIR /app
COPY tpdown_api.py /app/tpdown_api.py

ENV HOST=0.0.0.0 \
    PORT=8000 \
    TPDOWN_DATABASE_PATH=/data/tpdown.sqlite3 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN mkdir -p /data && chown 65534:65534 /data
USER 65534

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python3 -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status==200 else 1)"

CMD ["python3", "/app/tpdown_api.py"]
