ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM ${BUILD_FROM}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EXM_CONFIG=/data/config.json

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN apk add --no-cache py3-cryptography || pip3 install --no-cache-dir -r /app/requirements.txt

COPY xiaomi_mesh /app/xiaomi_mesh
COPY addon/run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
