ARG PYTHON_IMAGE=python:3.11-slim

# ─── Stage 1: builder ────────────────────────────────────────────────────────
FROM ${PYTHON_IMAGE} AS builder

WORKDIR /build

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        g++ \
        libffi-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies into a prefix directory
COPY requirements.txt constraints.txt ./
COPY --from=platform_common /packages/platform-core ./platform-core
COPY --from=platform_common /packages/platform-ui ./platform-ui
COPY --from=platform_common /constraints/platform-constraints.txt ./platform-constraints.txt
RUN pip install --prefix=/install --no-cache-dir \
        -c constraints.txt -c platform-constraints.txt -r requirements.txt \
        ./platform-core ./platform-ui

# ─── Stage 2: final ──────────────────────────────────────────────────────────
FROM ${PYTHON_IMAGE} AS final

# Install curl for the healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
    && rm -rf /var/lib/apt/lists/*

# Copy installed packages from builder
COPY --from=builder /install /usr/local

# Create non-root user (UID/GID 10001 matches Kubernetes pod securityContext)
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser

# Create app, data, and shared DuckDB extension directories
# Keep /app owned by root:root (read-only code) and only allow appuser write access to writable mount points.
RUN mkdir -p /app /data /demo-handoff /opt/duckdb_extensions \
    && chown 10001:10001 /data /demo-handoff /opt/duckdb_extensions

WORKDIR /app

# Copy application source owned by root:root (immutable at runtime)
COPY app.py         ./app.py
COPY src/           ./src/
COPY scripts/       ./scripts/
COPY locale/        ./locale/
COPY assets/        ./assets/
COPY design_system/ ./design_system/
COPY .streamlit/    ./.streamlit/

ENV HOME=/tmp \
    DUCKDB_EXTENSION_DIRECTORY=/opt/duckdb_extensions \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none

USER 10001:10001

# Pre-cache the DuckDB vss extension for offline usage under readOnlyRootFilesystem
RUN python -c "import duckdb; con = duckdb.connect(':memory:', config={'extension_directory': '/opt/duckdb_extensions'}); con.execute('INSTALL vss;')" \
    && chmod -R a+rX /opt/duckdb_extensions

# The same image is used for three workloads:
#   - dd-app          (default CMD)                  — Streamlit UI on 8501
#   - dd-sync-worker  (CMD overridden by Helm/Compose) — `python -m src.sync.daemon` on 8765
#   - dd-api          (CMD overridden by Helm/Compose) — uvicorn src.api.main:app on 8080
EXPOSE 8501 8765 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:8501/_stcore/health || exit 1

CMD ["python", "-m", "src.streamlit_app", \
     "--server.port=8501", \
     "--server.address=0.0.0.0", \
     "--server.headless=true", \
     "--server.fileWatcherType=none"]

# Compatibility target used by the joint demo.
FROM final AS platform-auth

FROM final AS default
