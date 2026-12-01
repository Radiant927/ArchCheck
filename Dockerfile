# AgentArts high-code runtime image (ARM64).
# Build from the repository root:
#   docker build -t archcheck-agent:v0.1 .
# The Streamlit app is NOT this image; see app.py for the local UI.
FROM --platform=linux/arm64 docker.m.daocloud.io/library/python:3.10-slim-bookworm
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    AGENT_RUN_PORT=8080 \
    TZ=Asia/Shanghai
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 \
        fonts-noto-cjk \
        fonts-wqy-zenhei \
        curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements-agentarts.txt /app/requirements-agentarts.txt
RUN pip install --no-cache-dir -r /app/requirements-agentarts.txt -i https://mirrors.huaweicloud.com/repository/pypi/simple --trusted-host mirrors.huaweicloud.com
COPY core /app/core
COPY bim /app/bim
COPY agents /app/agents
COPY kb /app/kb
COPY llm /app/llm
COPY risk /app/risk
COPY data/standards /app/data/standards
COPY data/demo_building_data.json /app/data/demo_building_data.json
COPY data/rag_kb /app/data/rag_kb
COPY agent_runtime /app/agent_runtime
COPY agent_runtime/app.py /app/app.py
RUN mkdir -p /app/output && chmod -R 777 /app/output /app/data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/ping || exit 1
ENTRYPOINT ["python", "-u", "/app/app.py"]