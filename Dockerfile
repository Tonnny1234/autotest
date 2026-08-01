# ---------------------------------------------------------------------------
# AI Test Automation Platform
#
# Built on the official Playwright image: it already ships Node, the browser
# binaries and every system library Chromium/Firefox/WebKit need - which is the
# part that is painful to get right by hand.
#
# PLAYWRIGHT_VERSION must match "@playwright/test" in runner/package.json.
# ---------------------------------------------------------------------------
ARG PLAYWRIGHT_VERSION=1.62.1
FROM mcr.microsoft.com/playwright:v${PLAYWRIGHT_VERSION}-noble

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    NODE_ENV=production \
    # browsers live here in the base image; keep Playwright pointed at them
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# --- Python runtime --------------------------------------------------------
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-pip python3-venv curl tini \
 && rm -rf /var/lib/apt/lists/*

# --- Python dependencies (own layer, changes rarely) -----------------------
COPY requirements.txt ./
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

# --- Node dependencies (own layer) -----------------------------------------
COPY runner/package.json runner/package-lock.json* ./runner/
RUN cd runner && npm ci --no-audit --no-fund 2>/dev/null || npm install --no-audit --no-fund

# Belt and braces: if the pinned npm version disagrees with the image's
# bundled browsers, fetch the matching build now rather than at first run.
RUN cd runner && npx playwright install chromium

# --- Application source ----------------------------------------------------
COPY backend/ ./backend/
COPY frontend/ ./frontend/
COPY runner/helpers/ ./runner/helpers/
COPY runner/playwright.config.ts runner/tsconfig.json ./runner/
COPY samples/ ./samples/
COPY tests/ ./tests/
COPY cli.py ./

# --- Runtime user ----------------------------------------------------------
# pwuser ships with the Playwright image. Run artifacts go to /data (a volume);
# generated specs go to /app/runner/tests and are deleted after each run.
ENV RUNS_DIR=/data/runs
RUN mkdir -p /data/runs /app/runner/tests \
 && chown -R pwuser:pwuser /data /app/runner/tests
USER pwuser

EXPOSE 8000
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

# tini reaps the browser processes Playwright leaves behind.
ENTRYPOINT ["/usr/bin/tini", "--"]

# IMPORTANT: one worker only. Run state (the SSE queues and the run registry)
# lives in process memory, so a second worker would not see the first one's runs.
CMD ["python3", "-m", "uvicorn", "backend.main:app", \
     "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-keep-alive", "75"]
