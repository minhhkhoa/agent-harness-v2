#//- export các contract và client lõi của tầng knowledge (slice 8)
from app.knowledge.cache import RagCache, normalize_rag_query
from app.knowledge.client import RagflowKnowledgeClient
from app.knowledge.contract import (
    KnowledgeChunk,
    KnowledgeClient,
    KnowledgeSearchResult,
)

__all__ = [
    "KnowledgeChunk",
    "KnowledgeClient",
    "KnowledgeSearchResult",
    "RagCache",
    "RagflowKnowledgeClient",
    "normalize_rag_query",
]
