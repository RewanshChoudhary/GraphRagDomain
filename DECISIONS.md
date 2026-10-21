# GraphRagDomain — Grill Decisions Log

Date: 2026-10-16
Purpose of this grill: direct the project to completion (not interview prep).

## Locked Decisions

1. **Chunking strategy: sentence-based is real**
   - Source: `src/graphrag_entertainment/ingestion/sentence_chunking.py::chunk_document_sentence`
   - Config: ~5 sentences / 1500 chars via spaCy sentencizer (`sentence_splitter.py`)
   - Rejected/dead: `ingestion/review_chunking.py::chunk_document` (whole-review single chunk) — marked for deletion.
   - Implication: all future work assumes sentence groups, with `token_count` via `token_counter.py` (`all-MiniLM-L6-v2` tokenizer).

2. **Schema source of truth: `db/schema.sql` (with updates pending)**
   - `db/schema.sql` is declared accurate over `ingest_disney_movies.ensure_schema()`.
   - Known drift to fix: `ensure_schema()` creates a smaller `document/chunk` table (missing `start_sentence/end_sentence`, `entity/*`, `community/*`, `query/*`).
   - Action: make `ensure_schema()` apply `db/schema.sql` OR delete `ensure_schema()` DDL and migrate via `db/schema.sql` only.
   - Also: `chunk_document_sentence()` currently does NOT populate `start_sentence/end_sentence` — must add if `schema.sql` keeps those columns.

3. **Entity types: keep expanded set, update `schema.sql`**
   - Decision: keep `MOVIE/PERSON/CONCEPT/LOCATION` etc., not shrink to current `schema.sql` CHECK (`FILM, ACTOR, DIRECTOR, WRITER, CHARACTER, GENRE, STUDIO, CRITIC, PUBLICATION`).
   - Action: update `db/schema.sql` `entity.type CHECK` to match canonical list.
   - Canonical list still to freeze (currently 3 sources disagree):
     - `db/schema.sql`: 9 types
     - `graph/extraction.py ENTITY_TYPES`: 12 types
     - `models/schema.py EntityType`: 13 types
     - `models/extraction.py RelationshipType`: 24 rel types vs `extraction.py RELATIONSHIP_TYPES`: 11 types.

4. **Storage ownership: LOCKED (2026-10-16 plan)**
   - Postgres = source of truth: `document`, `chunk` (+ `embedding vector`), `entity_mention`, `claim`, `query` / `query_community_answer`. Owns source text, chunk boundaries, evidence, confidence, app state.
   - Neo4j = rebuildable graph projection: canonical `(:Entity {entity_id, name, entity_type})`, typed edges (`:DIRECTED`, `:ACTED_IN`, `:HAS_GENRE`, … — NOT single `RELATED_TO`), `(:Community)` + membership, `[:MENTIONED_IN]` / `[:SUPPORTED_BY]` back-links. Owns topology + graph-derived summaries/indexes.
   - Intentional overlap only: `document_id`, `chunk_id`, canonical `entity_id` (stable UUID, same value both stores), `name/title`, `entity_type`, `relationship_id` + `source_chunk_id` provenance refs, `community_id` (only if both persist communities).
   - Rules: (1) PG owns text/evidence, (2) Neo4j owns structure, (3) share stable IDs, (4) copy only what graph traversal needs, (5) Neo4j rebuildable from PG, (6) explicit retryable sync, no dual-write atomicity assumption.
   - Claim ≠ edge: PG keeps every `claim` row; Neo4j merges one typed edge per resolved entity-pair and ACCUMULATES supporting `source_chunk_id`s — never overwrites provenance on upsert. Many mentions → one entity; many claims → one edge.
   - Gaps vs current code (to fix for completion):
     - IDs: PG `entity.id UUID` vs Neo4j `MERGE {name,type}` with no `entity_id` → introduce canonical `entity_id` everywhere; stop `MERGE` on name alone.
     - Chunk content duplicated in Neo4j `WRITE_CHUNKS` → keep canonical content in PG; keep in Neo4j only `id/document_id/chunk_index` (+ content only if graph-side retrieval needs it — default: drop it).
     - Embeddings: currently PG-only — KEEP that; do not add Neo4j vector index unless retrieval requires it.
     - Edges collapsed to `RELATED_TO {type}` → switch to typed edges with `relationship_id + source_chunk_id` accumulation.
     - `extraction.py` extracts no claims/descriptions but Pydantic requires them; `neo4j_pipeline.py` expects claims — unify output contract to entities+relationships+claims with descriptions.
     - `EntityMention` table never written; canonical-vs-mention not separated — add resolution step before Neo4j `MERGE`.
     - No sync/rebuild path — add one `PG → resolve → PG canonical write → Neo4j projection` function with retry, instead of per-chunk direct writes to both.

## Pending / Unanswered (blocks completion sequencing)

- **Q8 — v1 “complete” definition:** pick smallest end-to-end loop:
  - (a) Ordinary RAG working via API (`query → pgvector top-k → answer with citations`), OR
  - (b) Graph extraction persisted once (PG canonical + Neo4j projection per ownership above) + one graph-only query, OR
  - (c) Both (a)+(b) + side-by-side comparison on same 3 questions.
  - Plus scale: 10 / 100 / all Disney reviews?

## Known Breaks Found During Grill (current code only)

- `experiments/ordinary_rag/process_query.py`: `SentenceTransformer.embed_text` does not exist (use `encode`); `pgvector.asyncpg.register_vector` used on sync `psycopg` conn; `conn.execute(...).fetchall()` is not psycopg API (needs cursor).
- `graph/extraction.py:307-311`: `agent = get_agent(...)` + `conn = get_postgres_connection()` at import time (crashes import without DB/keys); pipeline validates but never persists (`# save_entities...` TODO).
- `graph/neo4j_pipeline.py`: `source_chunk_id: str(chunk_id)` override; `MATCH (source:Entity {name})` ignores `type` while `MERGE` uses `{name,type}`; all rel types collapsed to `RELATED_TO`; single-chunk calls (no batching / resolution).
- `models/schema.py Chunk(text, document_id:str)` vs `ingestion/models.py Chunk(content, document_id:int)` — field name + type drift.
- `extraction.py` prompt output shape (`{name,type}` only, no description/claims) contradicts `models/extraction.py GraphExtraction` (requires `description`).
- `src/.../main.py` is Hello World; second API lives in `experiments/ordinary_rag/query_api.py` — two entrypoints.
- `embed_texts.py` filters empty chunks but `ingest_disney_movies.py:195` `zip(chunks, embedding_list)` assumes equal length — misalignment bug if any chunk empty.
- `document` granularity = one row per review (`title="{movie} - {critic}"`), so `group_chunks_by_document` groups by review, not movie — cross-review resolution claim in prompt does not hold for batched path.

## Next Grill Step

Answer Q8 so build order can be frozen and turned into a sequenced TODO.

## Fixes Applied (2026-10-16, per §4 ownership)

- Canonical types frozen: `db/schema.sql` CHECK expanded to 13 types; `graph/extraction.py` ENTITY/REL lists aligned to `models/schema.py` + `models/extraction.py` (27 rel types).
- PG truth: `ensure_schema()` now applies `db/schema.sql`; `Chunk` models aligned to PG BIGINT + `content`; `sentence_splitter.group_sentences` returns `(text,start,end)` and `chunk_document_sentence` + `insert_chunks_sentence` persist `start/end_sentence`.
- Embeddings PG-only kept; `embed_text` preserves order (None for empty) and ingest skips empties — no more zip misalignment. `ingestion/models.Chunk.vector` renamed to `embedding`.
- `review_chunking.py` marked DEPRECATED (§1).
- Extraction contract unified: prompt requires `description` + `claims`; `ExtractedRelationship.source_chunk_id: int`; `validate_extraction` checks claims; `graph/extraction.py` lazy `get_extraction_agent()`/`get_connection()` — safe import.
- Neo4j projection rebuilt: `MERGE (:Entity {entity_id})` with `canonical_entity_id()` (uuid5 type+name); typed edges per allowlist with `relationship_id` + accumulating `source_chunk_ids`; `(:Chunk)` keeps refs only (no content copy); `project_extraction()` retryable; `WRITE_CLAIMS` matches on `entity_id`/`claim_id`.
- Ordinary RAG read-path fixed: `encode` (not `embed_text`), `pgvector.psycopg.register_vector` + cursor `dict_row`, connection closed, lazy model.

## Cleanup (2026-10-19)

- Deleted `graph/extraction.py` — unimplemented pipeline (validated and
  printed extractions but never persisted; zero importers; batching role
  superseded by `graph/neo4j_pipeline.py`). Canonical entity/relationship
  enums stay in `models/schema.py` and `models/extraction.py`.
- Deleted `experiments/ordinary_rag/model_interface.py` — stale Gemini-only
  duplicate of `src/.../model_interface.py`; `query_extract.py` now imports
  the package interface (respects `LLM_PROVIDER` in `.env`).
- Removed dead `model_interface.get_llm()` (no callers) and unused
  `ingestion.models.Chunk.embedding` field (embedding is passed as a
  parameter to `insert_chunks_sentence`).
- Removed unused dependencies `pandas`, `pandas-stubs`, `numpy`; replaced
  the PyPI `dotenv` 0.9.9 fork with `python-dotenv` (what `from dotenv
  import load_dotenv` actually resolves to).
- Repo hygiene: untracked `.env` (secrets were committed), `.idea/`, and a
  stale tracked `__pycache__/*.pyc`; added `.vscode/` to `.gitignore`;
  deleted all local `__pycache__` dirs.
- Same-day ingestion simplification: deleted deprecated
  `review_chunking.py`, removed dead `sanitize_metadata()`/`str()` casts in
  `ingest_disney_movies.py`, simplified `insert_documents` ->
  `insert_document`.
- Fixed `ingest_disney_movies.py` Disney filter (needle `"Disney"` tested
  against `.casefold()`ed haystack → always False; now `"disney"`).
- Fixed langchain 1.x agent invocation in `neo4j_pipeline.py` (dict input +
  `structured_response` output) and corrected `NEO4J_URI` scheme/host and
  `LLM_MODEL` id in `.env`.
- Fixed ordinary-RAG `similarity_search`: query vectors must be wrapped in
  `pgvector.Vector` — plain lists dump as `double precision[]` and the
  `<=>` operator then fails to resolve (assignment cast makes INSERT work,
  which masked the bug during ingestion).
