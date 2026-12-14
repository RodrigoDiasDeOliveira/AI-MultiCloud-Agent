# Multi-cloud MCP runtime (Streamable HTTP)
FROM python:3.12-slim

WORKDIR /app

# Copy project metadata and source before installation because the package
# metadata references README.md and the runtime imports the src package.
COPY pyproject.toml README.md ./
COPY src/ ./src/

# This image is intended to expose the four provider tool catalogs.
# Credentials are supplied at runtime; no cloud API calls happen at build time.
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir ".[aws,azure,gcp,oci]"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

# Probe the health route served by the same FastMCP HTTP process.
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read()"]

CMD ["python", "-m", "ai_multicloud_agent.main", "run", "--host", "0.0.0.0", "--port", "8000"]
