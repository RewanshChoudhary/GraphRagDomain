"""Neo4j graph projection (rebuildable from Postgres) per DECISIONS.md §4.

Ownership:
- Postgres owns documents/chunks/embeddings/mentions/claims (canonical text + evidence).
- Neo4j owns canonical entity nodes, typed relationships, community graph.
- Shared contract: document_id + chunk_id (Postgres BIGINT ints),
  canonical entity_id (stable UUID string, same value both stores),
  relationship_id + source_chunk_id provenance refs, plus copied
  name/entity_type for graph filtering.

Neo4j is a rebuildable projection: rerunning projection over the same
Postgres rows must converge (stable entity_id, accumulated provenance,
no overwrite of earlier evidence).
"""

import logging
import uuid
from collections import defaultdict
from typing import Any

from neo4j import ManagedTransaction
from graphrag_entertainment.ingestion.db_conn import (
    get_neo4j_driver,
    get_postgres_connection,
)
from graphrag_entertainment.ingestion.models import Chunk
from graphrag_entertainment.models.extraction import GraphExtraction, RelationshipType
from graphrag_entertainment.models.schema import EntityType
from graphrag_entertainment.model_interface import get_agent
from psycopg.rows import class_row

logger = logging.getLogger(__name__)

SYS_PROMPT = f"""You are a Knowledge Graph Information Extraction system for a movie
domain. You are given exactly ONE text chunk. Return a single structured
object with three lists: entities, relationships, and claims.

STEP-BY-STEP PROCEDURE (follow in this order):
1. Read the chunk carefully.
2. List the real-world entities explicitly named or unambiguously implied
   by the chunk (films, people, characters, genres, studios, publications,
   locations, concepts). Use only these entity types:
   {', '.join(t.value for t in EntityType)}.
3. List relationships that are DIRECTLY stated or strongly implied
   between pairs of those entities. Use only these relationship types:
   {', '.join(t.value for t in RelationshipType)}.
4. List factual claims grounded in the chunk, each about ONE declared
   entity.
5. Before finishing, verify rule set A below. Output nothing extra.

NAMING RULES (critical - the application joins on these names):
- Entity names must be canonical, full, proper-noun forms: "Walt Disney
   Pictures", "Pirates of the Caribbean: The Curse of the Black Pearl",
   "Johnny Depp", "Jack Sparrow". Never use pronouns ("it", "he", "this
   one"), generic descriptors ("the director", "the ticket price", "the
   sequel"), partial titles, or abbreviations as entity names.
- The SAME name string must be reused verbatim everywhere that entity is
   referenced. Do not vary spelling, order, or casing between the
   entities list and relationship endpoints.

REFERENTIAL INTEGRITY RULE SET A (hard requirements):
1. Every relationship's source and target MUST each be an EXACT copy of
   a name declared in the entities list of THIS response. No exceptions.
2. Every claim's entity_name MUST be an EXACT copy of a declared entity
   name.
3. If a relationship endpoint is not a declared entity, you have two
   valid choices only: (a) first ADD that entity to the entities list,
   or (b) OMIT the relationship. Never emit a dangling endpoint.
4. Set source_chunk_id on EVERY relationship and EVERY claim to the
   CHUNK_ID integer supplied in the user message, copied exactly. Never
   guess or invent a different number.

GROUNDING RULES (hard requirements):
- Every description must be a factual statement supported by the chunk
   text. No outside knowledge, no speculation, no plot details from
   memory of the film.
- Descriptions must be self-contained: name the entities rather than
   using pronouns ("Johnny Depp portrays Jack Sparrow", not "He plays
   the character").
- Extract only what the chunk contains. Empty lists are valid output;
   a fabricated entity is worse than a missing one.

EXAMPLE of valid referential integrity:
  entities: [{{name: "Aladdin", type: FILM, ...}},
             {{name: "Ron Clements", type: DIRECTOR, ...}}]
  relationships: [{{source: "Ron Clements", target: "Aladdin",
                   type: DIRECTED_BY, source_chunk_id: <CHUNK_ID>, ...}}]
Note: source and target are exact copies of entity names above - never
"the director" or "this one"."""

ALLOWED_REL_TYPES = frozenset(t.value for t in RelationshipType)

# Postgres owns chunk content; Neo4j keeps only refs for traversal.
WRITE_CHUNKS = """
UNWIND $rows AS row
MERGE (c:Chunk {id: row.id})
SET c.document_id = row.document_id,
    c.chunk_index = row.chunk_index
"""

WRITE_ENTITIES = """
UNWIND $rows AS row
MERGE (e:Entity {entity_id: row.entity_id})
SET e.name = row.name,
    e.entity_type = row.type,
    e.description = row.description
"""

# Typed edges are built per relationship type (label cannot be a
# parameter in Cypher, so callers group by type and we interpolate
# only after allowlist validation). Provenance accumulates: repeated
# evidence appends source_chunk_id instead of overwriting it.
def _typed_edge_query(rel_type: str) -> str:
    if rel_type not in ALLOWED_REL_TYPES:
        raise ValueError(f"Invalid relationship type for projection: {rel_type}")
    return f"""
UNWIND $rows AS row
MATCH (source:Entity {{entity_id: row.source_entity_id}})
MATCH (target:Entity {{entity_id: row.target_entity_id}})
MERGE (source)-[r:{rel_type} {{relationship_id: row.relationship_id}}]->(target)
SET r.description = row.description,
    r.source_chunk_ids = CASE
        WHEN r.source_chunk_ids IS NULL THEN [row.source_chunk_id]
        WHEN NOT row.source_chunk_id IN r.source_chunk_ids
            THEN r.source_chunk_ids + row.source_chunk_id
        ELSE r.source_chunk_ids
    END
"""

WRITE_CLAIMS = """
UNWIND $rows AS row
MATCH (e:Entity {entity_id: row.entity_id})
MATCH (c:Chunk {id: row.source_chunk_id})
MERGE (claim:Claim {claim_id: row.claim_id})
SET claim.description = row.description,
    claim.entity_id = row.entity_id,
    claim.source_chunk_id = row.source_chunk_id
MERGE (e)-[:HAS_CLAIM]->(claim)
MERGE (claim)-[:SUPPORTED_BY]->(c)
RETURN count(claim) AS written
"""


def canonical_entity_id(name: str, entity_type: str) -> str:
    """Stable UUID for (type, normalized name) so reruns resolve together.

    This is the minimal EntityMention -> canonical Entity resolution step:
    many surface mentions map to one canonical node in both stores.
    """
    normalized = " ".join(name.strip().lower().split())
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{entity_type}::{normalized}"))


def find_dangling_references(response: GraphExtraction) -> list[str]:
    """Names referenced by relationships/claims but missing from entities."""
    declared = {entity.name for entity in response.entities}
    dangling: list[str] = []
    for rel in response.relationships:
        if rel.source not in declared:
            dangling.append(rel.source)
        if rel.target not in declared:
            dangling.append(rel.target)
    for claim in response.claims:
        if claim.entity_name not in declared:
            dangling.append(claim.entity_name)
    return dangling


def drop_dangling_references(response: GraphExtraction) -> GraphExtraction:
    """Remove relationships/claims whose entity names are not declared."""
    declared = {entity.name for entity in response.entities}
    return response.model_copy(
        update={
            "relationships": [
                rel
                for rel in response.relationships
                if rel.source in declared and rel.target in declared
            ],
            "claims": [
                claim
                for claim in response.claims
                if claim.entity_name in declared
            ],
        }
    )


def build_projection_rows(
    chunk_id: int,
    response: GraphExtraction,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Map an LLM extraction to Neo4j projection rows with shared IDs."""
    name_to_id: dict[tuple[str, str], str] = {}
    entities: list[dict[str, Any]] = []
    for entity in response.entities:
        key = (entity.name, str(entity.type))
        if key not in name_to_id:
            eid = canonical_entity_id(entity.name, str(entity.type))
            name_to_id[key] = eid
            entities.append(
                {
                    "entity_id": eid,
                    "name": entity.name,
                    "type": str(entity.type),
                    "description": entity.description,
                }
            )

    grouped_rels: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rel in response.relationships:
        # Resolve by entity name (unique per batch key).
        source_eid = next(
            (eid for (n, _t), eid in name_to_id.items() if n == rel.source),
            None,
        )
        target_eid = next(
            (eid for (n, _t), eid in name_to_id.items() if n == rel.target),
            None,
        )
        if source_eid is None or target_eid is None:
            raise ValueError(
                f"Relationship references unknown entity: {rel.source} -> {rel.target}"
            )
        rel_type = str(rel.type)
        grouped_rels[rel_type].append(
            {
                # Stable edge id per entity-pair + type so re-runs merge.
                "relationship_id": str(
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"{source_eid}->{rel_type}->{target_eid}",
                    )
                ),
                "source_entity_id": source_eid,
                "target_entity_id": target_eid,
                "description": rel.description,
                "source_chunk_id": int(chunk_id),
            }
        )

    claims: list[dict[str, Any]] = []
    for claim in response.claims:
        eid = next(
            (eid for (n, _t), eid in name_to_id.items() if n == claim.entity_name),
            None,
        )
        if eid is None:
            raise ValueError(f"Claim references unknown entity: {claim.entity_name}")
        claims.append(
            {
                "claim_id": str(uuid.uuid4()),
                "entity_id": eid,
                "description": claim.description,
                "source_chunk_id": int(chunk_id),
            }
        )

    return entities, grouped_rels, claims


def write_extraction(
    tx: ManagedTransaction,
    chunk_row: dict[str, Any],
    entities: list[dict[str, Any]],
    grouped_relationships: dict[str, list[dict[str, Any]]],
    claims: list[dict[str, Any]],
) -> None:
    # Chunk projection keeps refs only; canonical content lives in Postgres.
    tx.run(WRITE_CHUNKS, rows=[chunk_row]).consume()
    if entities:
        tx.run(WRITE_ENTITIES, rows=entities).consume()
    for rel_type, rows in grouped_relationships.items():
        tx.run(_typed_edge_query(rel_type), rows=rows).consume()

    if claims:
        result = tx.run(WRITE_CLAIMS, rows=claims)
        record = result.single(strict=True)
        written = record["written"]
        if written != len(claims):
            raise ValueError(
                f"Could not link all claims for chunk {chunk_row['id']}: "
                f"matched {written} of {len(claims)} claim(s)."
            )


def project_extraction(
    session,
    chunk: Chunk,
    response: GraphExtraction,
    max_retries: int = 3,
) -> None:
    """Explicit retryable PG -> Neo4j projection for one chunk.

    Per DECISIONS.md §4 rule 6: synchronize through an explicit retryable
    process rather than assuming dual-write atomicity.
    """
    if chunk.id is None:
        raise ValueError(
            "Cannot project an extracted chunk without its persisted PostgreSQL id."
        )
    entities, grouped_rels, claims = build_projection_rows(chunk.id, response)
    chunk_row = {
        "id": int(chunk.id),
        "document_id": int(chunk.document_id),
        "chunk_index": int(chunk.chunk_index),
    }
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            session.execute_write(
                write_extraction,
                chunk_row,
                entities,
                grouped_rels,
                claims,
            )
            return
        except Exception as exc:  # retry transient driver errors
            last_exc = exc
            logger.warning(
                "Projection retry %d/%d for chunk %s: %s",
                attempt,
                max_retries,
                chunk.id,
                exc,
            )
    assert last_exc is not None
    raise last_exc


def create_graph():
    conn = get_postgres_connection()
    try:
        with conn.cursor(row_factory=class_row(Chunk)) as cur:
            cur.execute(
                """SELECT id, document_id, chunk_index, content, token_count
                   FROM chunk
                   LIMIT 1000"""
            )
            data: list[Chunk] = cur.fetchall()
            process_chunks(data)
    except Exception:
        logger.exception("Error creating the graph in create_graph()")
        conn.rollback()
        raise
    finally:
        conn.close()


def extract_chunk(agent, chunk: Chunk, max_retries: int = 2) -> GraphExtraction:
    """LLM extraction with retry-then-drop for referential-integrity errors.

    A small model occasionally emits relationships/claims whose entity
    names are not declared in the same response. Re-ask the model a few
times; if it still produces dangling references, drop only those rows
    and project the rest rather than aborting the whole run.
    """
    prompt = (
        f"CHUNK_ID: {chunk.id}\n"
        f"CHUNK_INDEX: {chunk.chunk_index}\n"
        f"TEXT:\n{chunk.content}"
    )
    response: GraphExtraction | None = None
    dangling: list[str] = []
    for attempt in range(1, max_retries + 2):  # 1 initial + max_retries retries
        # LLM REQUEST (create_agent expects a messages dict; the
        # typed GraphExtraction comes back as structured_response).
        result = agent.invoke(
            {"messages": [{"role": "user", "content": prompt}]}
        )
        response = result["structured_response"]
        dangling = find_dangling_references(response)
        if not dangling:
            return response
        logger.warning(
            "Chunk %s: extraction references unknown entities %s "
            "(attempt %d/%d)",
            chunk.id,
            sorted(set(dangling)),
            attempt,
            max_retries + 1,
        )
    assert response is not None
    logger.warning(
        "Chunk %s: dropping %d dangling reference(s) after %d attempts "
        "and projecting the remainder",
        chunk.id,
        len(dangling),
        max_retries + 1,
    )
    return drop_dangling_references(response)


def process_chunks(data: list[Chunk]):
    agent = get_agent(GraphExtraction, SYS_PROMPT)

    with get_neo4j_driver() as driver:
        with driver.session() as session:
            for chunk in data:
                if chunk.id is None:
                    raise ValueError(
                        "Cannot write an extracted chunk without its persisted PostgreSQL id."
                    )
                response = extract_chunk(agent, chunk)
                project_extraction(session, chunk, response)


if __name__ == "__main__":
    create_graph()
