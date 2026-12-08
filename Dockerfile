FROM alpine:3.20

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONOPTIMIZE=2 \
    MALLOC_ARENA_MAX=2 \
    EXM_CONFIG=/data/config.json \
    EXM_WEB_HOST=0.0.0.0 \
    EXM_WEB_PORT=18090

WORKDIR /app

# Use Alpine's prebuilt native py3-cryptography package across amd64, arm64, and armv7
RUN apk add --no-cache python3 py3-cryptography \
 && rm -rf /usr/lib/python3.*/test /usr/lib/python3.*/unittest /usr/lib/python3.*/idlelib /usr/lib/python3.*/tkinter /usr/lib/python3.*/pydoc_data /usr/lib/python3.*/ensurepip /usr/lib/python3.*/lib2to3 \
 && find /usr/lib/python3.* -type d -name '__pycache__' -exec rm -rf {} + \
 && python3 -OO -c "from cryptography.hazmat.primitives.ciphers.aead import AESCCM, ChaCha20Poly1305"

COPY xiaomi_mesh /app/xiaomi_mesh

RUN mkdir -p /data \
 && PYTHONDONTWRITEBYTECODE= python3 -OO -m compileall -q -f /app/xiaomi_mesh

EXPOSE 18090

ENTRYPOINT ["python3", "-OO", "-m", "xiaomi_mesh"]
