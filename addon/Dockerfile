ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base:3.20
FROM ${BUILD_FROM}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EXM_CONFIG=/data/config.json \
    S6_CMD_RECEIVE_SIGNALS=1 \
    S6_KILL_GRACETIME=10000

WORKDIR /app

# Install Alpine's matched python3 + prebuilt native py3-cryptography + dbus + pure-Python bleak (amd64/aarch64/armv7)
RUN apk add --no-cache python3 py3-cryptography dbus \
 && apk add --no-cache --virtual .build-deps py3-pip \
 && SKIP_CYTHON=1 PIP_BREAK_SYSTEM_PACKAGES=1 pip3 install --no-cache-dir --no-binary dbus-fast "bleak>=0.21.0" \
 && apk del .build-deps \
 && rm -rf /root/.cache \
 && python3 -c "from cryptography.hazmat.primitives.ciphers.aead import AESCCM, ChaCha20Poly1305; import bleak, dbus_fast"

COPY xiaomi_mesh /app/xiaomi_mesh
COPY addon/run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
