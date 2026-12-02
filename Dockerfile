FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --create-home app

COPY pyproject.toml requirements-cloud.txt ./
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir torch==2.8.0 --index-url https://download.pytorch.org/whl/cpu \
    && python -m pip install --no-cache-dir -r requirements-cloud.txt

COPY src ./src
COPY docs/onet-boilerplate-exclusions-v1.json docs/onet-dwa-scoring-prompt-draft.md ./docs/
COPY data/reference ./data/reference
COPY data/work-items ./data/work-items
COPY migrations ./migrations
COPY scripts/apply_postgres_migrations.py ./scripts/apply_postgres_migrations.py
COPY scripts/copy_explorer_to_postgres.py ./scripts/copy_explorer_to_postgres.py
COPY scripts/postgres_connection.py ./scripts/postgres_connection.py
RUN mkdir -p /app/data/generated /app/runtime \
    && chown -R app:app /app

USER app

# Bake the existing embedding model into the image; uploads need no workstation.
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-mpnet-base-v2', device='cpu')"

CMD ["python", "-m", "pd_extractor.web_app"]
