from dataclasses import dataclass
from typing import Any


@dataclass
class Document:
    title: str
    content: str
    metadata: dict[str, Any]
@dataclass
class Chunk:
    # Mirrors Postgres chunk table per DECISIONS.md §4 (PG owns chunks).
    # document_id/chunk id are BIGINT ints; entity/relationship/claim ids
    # are stable UUID strings shared with Neo4j.
    document_id: int
    chunk_index: int
    content: str
    token_count: int | None = None
    start_sentence: int | None = None
    end_sentence: int | None = None
    id: int | None = None
