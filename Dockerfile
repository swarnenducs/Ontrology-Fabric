# Multi-target image for Ontrology-Fabric (Phase 14).
# Build:  docker build --target api -t ontrology-api .
#         docker build --target mcp -t ontrology-mcp .
#         docker build --target ui  -t ontrology-ui .
# Runtime needs ODBC Driver 18 for Fabric / Azure SQL (api + mcp azure mode).

FROM python:3.12-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        curl gnupg apt-transport-https ca-certificates unixodbc \
    && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc \
        | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg \
    && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft-prod.gpg] https://packages.microsoft.com/debian/12/prod bookworm main" \
        > /etc/apt/sources.list.d/mssql-release.list \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN useradd --create-home --uid 10001 appuser

# -------------------- MCP server --------------------
FROM base AS mcp
COPY mcp_server/requirements.txt /app/mcp_server/requirements.txt
RUN pip install -r /app/mcp_server/requirements.txt
COPY mcp_server /app/mcp_server
COPY ontology /app/ontology
COPY scripts/startup.sh /app/scripts/startup.sh
COPY scripts/check_fabric_drift.py /app/scripts/check_fabric_drift.py
WORKDIR /app/mcp_server
ENV PYTHONPATH=/app/mcp_server \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8001
USER appuser
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import socket; s=socket.create_connection(('127.0.0.1',8001),2); s.close()"
CMD ["python", "-m", "fabric_mcp.server"]

# -------------------- API --------------------
FROM base AS api
COPY api/requirements.txt /app/api/requirements.txt
RUN pip install -r /app/api/requirements.txt
COPY api /app/api
COPY eval /app/eval
COPY scripts/startup.sh /app/scripts/startup.sh
WORKDIR /app/api
ENV PYTHONPATH=/app/api
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:8000/health" || exit 1
# Migrate then serve: /app/scripts/startup.sh api
CMD ["python", "-m", "nl2sql_api.rest", "--host", "0.0.0.0", "--port", "8000"]

# -------------------- UI --------------------
FROM base AS ui
COPY ui/requirements.txt /app/ui/requirements.txt
RUN pip install -r /app/ui/requirements.txt
COPY ui /app/ui
WORKDIR /app/ui
ENV PYTHONPATH=/app/ui \
    UI_HOST=0.0.0.0 \
    UI_PORT=7860
USER appuser
EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:7860/" || exit 1
CMD ["python", "-m", "nl2sql_ui"]
