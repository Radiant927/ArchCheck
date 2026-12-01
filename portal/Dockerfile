ARG BASE_IMAGE=python:3.10-slim-bookworm
FROM ${BASE_IMAGE}

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --index-url https://repo.huaweicloud.com/repository/pypi/simple \
        --trusted-host repo.huaweicloud.com -r /app/requirements.txt

COPY app.py /app/app.py
COPY static /app/static

ENV PORTAL_PORT=8081
EXPOSE 8081
ENTRYPOINT ["python", "-u", "/app/app.py"]
