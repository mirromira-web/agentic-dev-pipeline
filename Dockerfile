FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    nodejs \
    npm \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml pipeline.config.yaml ./
COPY orchestrator/ ./orchestrator/
COPY prompts/ ./prompts/

RUN pip install --no-cache-dir -e . \
    && npm install -g @the-open-engine-company/zeroshot || true

ENTRYPOINT ["app-factory"]
CMD ["run-next", "--auto-rollover-local"]
