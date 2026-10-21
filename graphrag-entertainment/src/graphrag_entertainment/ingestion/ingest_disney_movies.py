import csv
import logging
from pathlib import Path

from pgvector.psycopg import register_vector

from graphrag_entertainment.ingestion.db_conn import get_postgres_connection
from graphrag_entertainment.ingestion.document_store import insert_document
from graphrag_entertainment.ingestion.embed_texts import embed_text
from graphrag_entertainment.ingestion.models import Document
from graphrag_entertainment.ingestion.sentence_chunking import (
    chunk_document_sentence,
    insert_chunks_sentence,
)
from graphrag_entertainment.logging_config import setup_logging

logger = logging.getLogger(__name__)

CSV_PATH = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "processed"
    / "movies_with_reviews_cleaned.csv"
)

#: CSV columns copied verbatim into ``document.metadata``. CSV fields are
#: plain strings; missing/empty values normalize to ``""``.
METADATA_COLUMNS = (
    "movie_title",
    "critic_name",
    "publisher_name",
    "review_type",
    "review_score",
    "review_date",
    "production_company",
    "genres",
    "directors",
    "actors",
    "content_rating",
    "runtime",
    "original_release_date",
    "tomatometer_status",
    "tomatometer_rating",
    "audience_status",
    "audience_rating",
)


def ensure_schema() -> None:
    """Create Postgres tables from db/schema.sql (source of truth).

    Per DECISIONS.md §4, Postgres owns documents/chunks/embeddings plus
    entity_mention/claim/query records. Do not maintain inline DDL here;
    apply db/schema.sql so ensure_schema() and migrations never drift.
    """
    logger.info("Ensuring database schema from db/schema.sql")
    schema_path = Path(__file__).resolve().parents[3] / "db" / "schema.sql"
    conn = get_postgres_connection()

    try:
        with conn.cursor() as cur:
            cur.execute(schema_path.read_text(encoding="utf-8"))
        conn.commit()
        logger.info("Schema ensured successfully")
    finally:
        conn.close()


def load_disney_movies(csv_path: Path) -> list[dict[str, str | None]]:
    """Read the review CSV, keeping Disney rows with usable content."""
    with open(csv_path, newline="", encoding="utf-8") as csv_file:
        rows = [
            row
            for row in csv.DictReader(csv_file)
            if "disney" in (row.get("production_company") or "").casefold()
            and row.get("movie_title")
            and (row.get("review_content") or "").strip()
        ]

    logger.info(
        "Found %d Disney review rows across %d movies",
        len(rows),
        len({row["movie_title"] for row in rows}),
    )
    return rows


def build_documents(rows: list[dict[str, str | None]]) -> list[Document]:
    """Turn CSV rows into one Document per review (``movie - critic``)."""
    documents = [
        Document(
            title=(
                f"{row['movie_title']} - {row.get('critic_name') or 'Unknown'}"
            ),
            content=row["review_content"] or "",
            metadata={
                column: row.get(column) or ""
                for column in METADATA_COLUMNS
            },
        )
        for row in rows
    ]
    logger.info("Built %d document objects", len(documents))
    return documents


def ingest_documents_and_chunks(documents: list[Document]) -> None:
    """Insert documents, sentence chunks, and embeddings transactionally."""
    logger.info("Ingesting %d documents with chunks", len(documents))
    conn = get_postgres_connection()

    try:
        register_vector(conn)

        for document in documents:
            document_id = insert_document(conn, document)
            chunks = [
                chunk
                for chunk in chunk_document_sentence(document, document_id)
                # Skip empty chunks so zip(chunks, embeddings) stays
                # aligned (embed_text returns None only for empties).
                if chunk.content.strip()
            ]
            for chunk, embedding in zip(chunks, embed_text(chunks)):
                insert_chunks_sentence(chunk, conn, embedding)

        conn.commit()
        logger.info(
            "Successfully inserted %d documents and their chunks",
            len(documents),
        )
    except Exception:
        logger.exception("Error ingesting documents, rolling back")
        conn.rollback()
        raise
    finally:
        conn.close()


def main() -> None:
    setup_logging()
    logger.info("Starting Disney movie ingestion pipeline")
    ensure_schema()
    documents = build_documents(load_disney_movies(CSV_PATH))
    ingest_documents_and_chunks(documents)
    logger.info("Ingestion pipeline complete")


if __name__ == "__main__":
    main()
