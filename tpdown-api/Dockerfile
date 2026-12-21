FROM python:3.12-slim

WORKDIR /app
COPY tpdown_api.py /app/tpdown_api.py

ENV HOST=0.0.0.0 \
    PORT=8000 \
    PYTHONUNBUFFERED=1

EXPOSE 8000
USER 65534

CMD ["python3", "/app/tpdown_api.py"]
