from __future__ import annotations

import sqlite3
from .database import database_transaction

from .embeddings import DEFAULT_MODEL_NAME, EmbeddingSource, Embedder, upsert_embeddings, framework_embedding_sources
from .mapping_text import build_mapping_text_record, upsert_mapping_text


def pending_framework_embeddings(connection, model_name=DEFAULT_MODEL_NAME):
    existing = {row['source_id']: row['source_text'] for row in connection.execute(
        "SELECT source_id, source_text FROM embeddings WHERE source_type = 'framework' AND model_name = ?",
        (model_name,),
    )}
    return [source for source in framework_embedding_sources(connection)
            if existing.get(source.source_id) != source.source_text]


def prepare_pd_intelligence(
    connection: sqlite3.Connection,
    position_description_id: int,
    embedder: Embedder,
    *,
    model_name: str = DEFAULT_MODEL_NAME,
) -> dict[str, int | str]:
    """Create mapping text and embedding for a single validated/imported PD."""
    record = build_mapping_text_record(connection, position_description_id)
    with database_transaction(connection):
        upsert_mapping_text(connection, record)
    embedded = 0
    if record.full_text.strip():
        embedded = upsert_embeddings(
            connection,
            [EmbeddingSource("pd", str(position_description_id), record.full_text)],
            embedder,
            model_name=model_name,
            batch_size=1,
        )
    framework_count = upsert_embeddings(
        connection, pending_framework_embeddings(connection, model_name), embedder,
        model_name=model_name,
    )
    return {
        "position_description_id": position_description_id,
        "mapping_texts": 1,
        "pd_embeddings": embedded,
        "framework_embeddings": framework_count,
        "model_name": model_name,
    }
