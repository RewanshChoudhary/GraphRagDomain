import json
import logging

from .models import Document

logger = logging.getLogger(__name__)


def insert_document(conn, document: Document) -> int:
    """Insert one document row and return its new BIGINT id."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO document (
                title,
                content,
                metadata
            )
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (
                document.title,
                document.content,
                json.dumps(document.metadata),
            ),
        )
        document_id = cur.fetchone()[0]

    logger.info("Inserted document %d (%s)", document_id, document.title)
    return document_id
