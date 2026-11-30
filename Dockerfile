FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EXM_CONFIG=/data/config.json \
    EXM_WEB_HOST=0.0.0.0 \
    EXM_WEB_PORT=18090

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY pyproject.toml README.md /app/
COPY xiaomi_mesh /app/xiaomi_mesh

RUN mkdir -p /data

EXPOSE 18090

ENTRYPOINT ["python3", "-m", "xiaomi_mesh"]
