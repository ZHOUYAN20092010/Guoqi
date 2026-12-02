# 默认用 DaoCloud 镜像，绕开这台机器连不上 Docker Hub 的问题。
# 想回官方只改这一行：docker.io/library/python:3.13-slim
ARG BUILD_FROM=docker.m.daocloud.io/library/python:3.13-slim
FROM ${BUILD_FROM}

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PORT=8100 \
    DB_PATH=/data/expiry.db \
    STATIC_DIR=/app/static

WORKDIR /app

COPY backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY backend /app/backend
COPY frontend/dist /app/static

EXPOSE 8100

CMD ["python", "/app/backend/app.py"]
