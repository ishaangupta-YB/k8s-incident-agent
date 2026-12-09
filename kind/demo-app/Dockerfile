# Demo service for the kind tier. Builds for the host architecture (no --platform).
# make up builds it once per version tag: the versions differ only in APP_VERSION, and the
# faults come from the environment the chaos scripts set (ALLOC_MB, REDIS_URL, LOG_INJECTION).
FROM python:3.12-alpine
ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION} PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY server.py /app/server.py
USER 10001:10001
EXPOSE 8080
CMD ["python", "/app/server.py"]
