import logging

from sentence_transformers import SentenceTransformer

from .models import Chunk
from .token_counter import EMBEDDING_MODEL_NAME

logger = logging.getLogger(__name__)
model = SentenceTransformer(EMBEDDING_MODEL_NAME)

def embed_text(chunks: list[Chunk]) -> list[list[float] | None]:
    """Embed chunks, preserving input order per DECISIONS.md §4.

    Postgres owns embeddings. Returns one entry per input chunk:
    the embedding vector, or None for empty content so callers can
    skip the row instead of misaligning zip(chunks, embeddings).
    """
    logger.info("Embedding %d chunks", len(chunks))

    valid_indexes: list[int] = []
    valid_texts: list[str] = []
    for i, chunk in enumerate(chunks):
        if chunk is not None and chunk.content != "":
            valid_indexes.append(i)
            valid_texts.append(chunk.content)

    if not valid_texts:
        return [None] * len(chunks)

    embeddings = model.encode(valid_texts)
    logger.info("Embeddings shape: %s", embeddings.shape)

    result: list[list[float] | None] = [None] * len(chunks)
    for idx, emb in zip(valid_indexes, embeddings.tolist()):
        result[idx] = emb
    return result






