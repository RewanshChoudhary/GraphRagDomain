# Implemented — Done Work Log

Tracks what is **built, fixed, and verified** (decisions live in `DECISIONS.md`).
Update this file as items land; move items to the bottom section only if reverted.

Last updated: 2026-10-20

## 1. Ingestion (Postgres)

- [x] Sentence-based chunking via spaCy sentencizer (`sentence_splitter.py`,
      `sentence_chunking.py`) — ~5 sentences / 1500 chars.
- [x] `start_sentence` / `end_sentence` persisted on chunks.
- [x] Token counting with `all-MiniLM-L6-v2` tokenizer (`token_counter.py`).
- [x] Disney review ingestion (`ingest_disney_movies.py`); Disney filter
      casefold bug fixed.
- [x] `ensure_schema()` applies `db/schema.sql` (single schema source of truth).
- [x] Embeddings stored PG-only (pgvector); empty-chunk zip misalignment fixed
      (`embed_texts.py` preserves order, skips empties).
- [x] Deprecated `review_chunking.py` deleted; `insert_documents` simplified
      to `insert_document`.

## 2. Shared Contract / Models

- [x] Canonical `EntityType` (13 types) in `models/schema.py`; `schema.sql`
      CHECK expanded to match.
- [x] `RelationshipType` (27 types) in `models/extraction.py`; extraction
      module lists aligned.
- [x] `Chunk` models unified: PG BIGINT ids + `content` field across
      `models/schema.py` and `ingestion/models.py`.

## 3. Graph Extraction (LLM)

- [x] Structured extraction contract: `GraphExtraction` = entities +
      relationships (with `source_chunk_id: int`) + claims, all with grounded
      descriptions.
- [x] Provider-agnostic LLM interface (`model_interface.py`): supports
      `LLM_PROVIDER=lmstudio` (ChatOpenAI) and `gemini`
      (ChatGoogleGenerativeAI), configured via `.env`.
- [x] **Explicit extraction SYS_PROMPT** (`neo4j_pipeline.py`): step-by-step
      procedure, allowed entity/relationship types embedded from the enums,
      canonical-naming rules, referential-integrity rule set, grounding
      rules, worked example. (2026-10-20)
- [x] **Referential-integrity guard**: `find_dangling_references()` +
      `drop_dangling_references()` — detects relationships/claims referencing
      undeclared entities. (2026-10-20)
- [x] **Retry-then-drop extraction**: `extract_chunk()` re-asks the model up
      to 2× on dangling references, then drops invalid rows and projects the
      remainder instead of aborting the run. One bad chunk no longer kills
      the pipeline. (2026-10-20)

## 4. Neo4j Projection (per DECISIONS.md §4 ownership)

- [x] Canonical stable `entity_id` = `uuid5(type, normalized name)` shared by
      both stores; `MERGE` on `entity_id` (not name alone).
- [x] Typed edges per allowlist (`_typed_edge_query`), no `RELATED_TO`
      collapsing; label interpolation validated against `ALLOWED_REL_TYPES`.
- [x] Provenance accumulation: `relationship_id` (stable uuid5 per pair+type)
      + `source_chunk_ids` list grows on re-runs, never overwrites.
- [x] `(:Chunk)` nodes keep refs only — canonical text stays in Postgres.
- [x] Claims: `(:Claim)-[:SUPPORTED_BY]->(:Chunk)`, all claims matched or
      hard error (count verified per chunk).
- [x] `project_extraction()` explicit retryable projection (3 attempts) —
      no dual-write atomicity assumption.

## 5. Environment / LM Studio (2026-10-20)

- [x] LM Studio verified working end-to-end with the pipeline: server on
      `localhost:1234`, model `qwen/qwen3.5-9b`, structured-output
      (`json_schema`) confirmed via `get_agent` + `structured_response`.
- [x] `.env` config confirmed: `LLM_PROVIDER=lmstudio`, `LLM_MODEL`,
      `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_TEMPERATURE=0.0`.

## 6. Ordinary RAG (experiments)

- [x] Read-path fixed: `SentenceTransformer.encode`, pgvector psycopg
      registration, dict-row cursor, `pgvector.Vector` wrapping for `<=>`.
- [x] Single package `model_interface` (Gemini-only duplicate deleted;
      respects `LLM_PROVIDER`).

## 7. Repo Hygiene

- [x] Dead code deleted: `graph/extraction.py`, `review_chunking.py`,
      `get_llm()`, unused `Chunk.embedding` field.
- [x] `.env` untracked (secrets removed from git); `.idea/`, `.vscode/`,
      stale `.pyc` handled in `.gitignore`.
- [x] Dependencies trimmed: `pandas`, `numpy` removed; PyPI `dotenv` fork
      replaced with `python-dotenv`.

## Verified (2026-10-20)

- `neo4j_pipeline.py` compiles/imports cleanly.
- Unit-level: dangling-reference detection/removal; `extract_chunk` retry
  behavior (recover-on-retry, drop-after-exhaustion, single-call clean path).
- Live: LM Studio structured-output call through `get_agent` returns typed
  `structured_response`.

## Not Yet Done / Known Open

- [ ] Full pipeline run not yet completed end-to-end (Postgres → extraction →
      Neo4j) — recommend starting with a small `LIMIT` slice.
- [ ] No resume/checkpoint: reruns recompute chunks (add skip of
      already-projected chunks before the full 1000-chunk run).
- [ ] No retry around the LLM call itself (only referential-integrity
      retries; transient connection errors still propagate).
- [ ] Model latency: Qwen3.5-9B is a reasoning model — minutes per chunk;
      consider non-reasoning variant or disabling thinking for throughput.
- [ ] `EntityMention` table still never written (canonical-vs-mention
      separation incomplete).
- [ ] `main.py` still Hello World; two API entrypoints remain
      (`main.py`, `experiments/ordinary_rag/query_api.py`).
