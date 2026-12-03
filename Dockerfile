FROM alpine:3.20

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EXM_CONFIG=/data/config.json \
    EXM_WEB_HOST=0.0.0.0 \
    EXM_WEB_PORT=18090

WORKDIR /app

# Use Alpine's prebuilt native py3-cryptography package across amd64, arm64, and armv7
RUN apk add --no-cache python3 py3-cryptography \
 && python3 -c "from cryptography.hazmat.primitives.ciphers.aead import AESCCM, ChaCha20Poly1305"

COPY pyproject.toml README.md /app/
COPY xiaomi_mesh /app/xiaomi_mesh

RUN mkdir -p /data

EXPOSE 18090

ENTRYPOINT ["python3", "-m", "xiaomi_mesh"]
