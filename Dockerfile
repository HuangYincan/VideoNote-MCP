# VideoNote-Mcp —— MCP server（stdio）
# 本地 Docker 部署使用 stdio。Glama 托管构建的步骤与代理命令见 CONTRIBUTING.md。
FROM python:3.12-slim

# FFmpeg（音频/视频处理必需）
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 安装 uv
RUN pip install --no-cache-dir uv

# 代码或文档变化时复用依赖层，避免重新下载转写引擎。
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache --no-install-project

COPY README.md ./
COPY videonote_mcp/ videonote_mcp/
COPY app/ app/

# 在构建时安装本项目，并验证实际启动入口。
RUN uv sync --frozen --no-dev --no-cache \
    && /app/.venv/bin/videonote --version \
    && ffmpeg -version && ffprobe -version

# 保持源码部署的数据路径。运行用户只需写入数据目录和自己的 HOME。
RUN useradd --create-home --uid 1000 videonote \
    && install -d -o videonote -g videonote -m 0700 /app/data

USER videonote
ENV HOME=/home/videonote \
    VIDEONOTE_DATA_DIR=/app/data \
    VIDEONOTE_MODEL_DIR=/app/data/models \
    PYTHONDONTWRITEBYTECODE=1

# 直接用已安装的 stdio 入口，离线启动也不会重新解析依赖。
CMD ["/app/.venv/bin/videonote"]
