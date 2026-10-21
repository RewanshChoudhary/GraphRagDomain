"""Ordinary RAG read path: Postgres pgvector top-k -> context string.

Per DECISIONS.md §4, Postgres owns chunks/embeddings; this is the
working read-path proving ingestion output is retrievable.
"""

from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from sentence_transformers import SentenceTransformer

from graphrag_entertainment.ingestion.db_conn import get_postgres_connection

_EMBED_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
_model = None


def get_embed_model() -> SentenceTransformer:
    global _model
    if _model is None:
        _model = SentenceTransformer(_EMBED_MODEL_NAME)
    return _model


def process_query(query: str, k: int = 5):
    query_embed = get_embed_model().encode(query).tolist()
    res_rows = similarity_search(query_embed, k=k)

    context = build_context(res_rows)
    return context


def build_context(results):

    context_parts = []

    for result in results:

        context_parts.append(
            f"""
            Chunk_content:
            {result["content"]}

            {result["metadata"]}
            {result["title"]}
            """
        )

    return "\n\n".join(context_parts)



def similarity_search(query_embed: list[float], k: int = 5):
    conn = get_postgres_connection()
    try:
        register_vector(conn)
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT c.id AS chunk_id,
                       c.document_id,
                       c.content,
                       d.title,
                       d.metadata,
                       1 - (c.embedding <=> %s) AS similarity
                FROM chunk c
                         JOIN document d
                              ON c.document_id = d.id
                WHERE c.embedding IS NOT NULL
                ORDER BY c.embedding <=> %s
                LIMIT %s;
                """,
                (Vector(query_embed), Vector(query_embed), k),
            )
            return cur.fetchall()
    finally:
        conn.close()
