"""
Semantic cache for knowledge base queries using pgvector.
Stores query-embedding -> response pairs in Supabase PostgreSQL.
"""
import asyncio
from collections import OrderedDict
import logging
import os
import threading
import time
from openai import AsyncOpenAI
from sqlalchemy import text
from data.db import SessionLocal
from data.models import KnowledgeBaseCache
from agent.pii import mask_text
from agent.semaphores import DB_SEMAPHORE, OPENAI_EMBEDDING_SEMAPHORE

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = "text-embedding-3-small"
CACHE_THRESHOLD = float(os.getenv("KB_CACHE_THRESHOLD", "0.89"))
L1_CACHE_MAX_SIZE = int(os.getenv("KB_L1_CACHE_MAX_SIZE", "512"))
L1_CACHE_TTL_SECONDS = int(os.getenv("KB_L1_CACHE_TTL_SECONDS", "600"))

_NON_CACHEABLE_TERMS = {
    "yes", "yeah", "yep", "sure", "ok", "okay", "fine", "no", "nope",
    "hi", "hello", "hey", "thanks", "thank you", "bye", "goodbye",
    "please", "help",
}

_PII_PLACEHOLDERS = (
    "[PHONE_", "[EMAIL_", "[NAME_", "[POLICY_NO_", "[CLAIM_NO_", "[CUSTOMER_ID_",
)

_CREDENTIAL_PROMPT_PHRASES = (
    "phone number", "registered phone", "otp", "one-time password",
    "share it with me", "could you please share", "could you provide",
    "please provide your",
)


def is_cacheable_query(query: str) -> bool:
    """Return True if query is a substantive knowledge-base question, not conversational chit-chat."""
    if not query or not query.strip():
        return False
    if any(placeholder in query for placeholder in _PII_PLACEHOLDERS):
        return False
    cleaned = query.strip().lower()
    words = [w.strip(".,!?:;\"'()[]{}") for w in cleaned.split()]
    words = [w for w in words if w]
    if not words:
        return False
    if len(words) < 3 or " ".join(words) in _NON_CACHEABLE_TERMS:
        return False
    if all(w in _NON_CACHEABLE_TERMS for w in words):
        return False
    return True


def is_cacheable_response(response: str) -> bool:
    """Return True if the response is general knowledge, not asking for credentials or phone."""
    if not response or not response.strip():
        return False
    resp_lower = response.lower()
    if any(phrase in resp_lower for phrase in _CREDENTIAL_PROMPT_PHRASES):
        return False
    return True


class SemanticCache:

    def __init__(self, openai_client):
        # Accept either sync or async client; store an async client for use
        if isinstance(openai_client, AsyncOpenAI):
            self._async_client = openai_client
        else:
            # Build an AsyncOpenAI from the sync client's api_key
            self._async_client = AsyncOpenAI(api_key=openai_client.api_key)
        # Keep a reference to the original sync client for health checks
        self._sync_client = openai_client
        # L1 in-memory TTL/LRU cache: normalized query -> (expires_at, response)
        self._l1_lock = threading.Lock()
        self._l1_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()

    @staticmethod
    def _normalize_key(query: str) -> str:
        return " ".join(query.strip().lower().split())

    def _l1_get(self, query: str) -> str | None:
        if L1_CACHE_MAX_SIZE <= 0 or L1_CACHE_TTL_SECONDS <= 0:
            return None
        key = self._normalize_key(query)
        now = time.monotonic()
        with self._l1_lock:
            entry = self._l1_cache.get(key)
            if entry is None:
                return None
            expires_at, response = entry
            if now >= expires_at:
                del self._l1_cache[key]
                return None
            self._l1_cache.move_to_end(key)
            return response

    def _l1_put(self, query: str, response: str) -> None:
        if L1_CACHE_MAX_SIZE <= 0 or L1_CACHE_TTL_SECONDS <= 0:
            return
        if not is_cacheable_query(query) or not is_cacheable_response(response):
            return
        key = self._normalize_key(query)
        expires_at = time.monotonic() + L1_CACHE_TTL_SECONDS
        with self._l1_lock:
            self._l1_cache[key] = (expires_at, response)
            self._l1_cache.move_to_end(key)
            while len(self._l1_cache) > L1_CACHE_MAX_SIZE:
                self._l1_cache.popitem(last=False)

    async def _embed(self, text: str) -> list[float]:
        async with OPENAI_EMBEDDING_SEMAPHORE:
            response = await self._async_client.embeddings.create(
                input=text, model=EMBEDDING_MODEL
            )
            return response.data[0].embedding

    def _embed_sync(self, text: str) -> list[float]:
        """Synchronous embedding for health checks (called at startup)."""
        from openai import OpenAI
        if hasattr(self._sync_client, 'embeddings'):
            response = self._sync_client.embeddings.create(input=text, model=EMBEDDING_MODEL)
        else:
            client = OpenAI(api_key=self._async_client.api_key)
            response = client.embeddings.create(input=text, model=EMBEDDING_MODEL)
        return response.data[0].embedding

    def check_health(self) -> bool:
        """Validate that the kb_cache table exists and the embedding service is reachable.

        Called at startup to fail fast on misconfiguration.
        Returns True if healthy, raises on failure.
        """
        # 1. Check DB table exists
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1 FROM kb_cache LIMIT 1"))
        except Exception as e:
            logger.error("Semantic cache health check failed (kb_cache table): %s", e)
            raise RuntimeError(
                f"kb_cache table is not accessible: {e}. "
                "Run the migration or check POSTGRES_URI."
            ) from e
        finally:
            db.close()

        # 2. Check embedding service reachable (lightweight probe)
        self._embed_sync("health check")
        logger.info("  [ OK ] Semantic cache (kb_cache table + embedding service)")
        return True

    async def lookup(self, query: str) -> str | None:
        if not is_cacheable_query(query):
            logger.debug("KB cache lookup skipped for non-cacheable query: %r", query)
            return None

        l1_hit = self._l1_get(query)
        if l1_hit is not None:
            if is_cacheable_response(l1_hit):
                logger.info("KB cache HIT (L1 memory)")
                return l1_hit
            with self._l1_lock:
                self._l1_cache.pop(self._normalize_key(query), None)

        masked_query = mask_text(query)
        embedding = await self._embed(masked_query)

        def _db_lookup(emb):
            db = SessionLocal()
            try:
                row = (
                    db.query(
                        KnowledgeBaseCache.id,
                        KnowledgeBaseCache.response,
                        (1 - KnowledgeBaseCache.embedding.cosine_distance(emb)).label("similarity"),
                    )
                    .filter(KnowledgeBaseCache.embedding.isnot(None))
                    .order_by(KnowledgeBaseCache.embedding.cosine_distance(emb))
                    .first()
                )
                if row and row.similarity >= CACHE_THRESHOLD:
                    if not is_cacheable_response(row.response):
                        logger.warning(
                            "KB cache: matched entry id=%s contains credential prompt — ignoring",
                            row.id,
                        )
                        return None
                    db.query(KnowledgeBaseCache).filter(
                        KnowledgeBaseCache.id == row.id
                    ).update(
                        {KnowledgeBaseCache.hit_count: KnowledgeBaseCache.hit_count + 1},
                        synchronize_session=False,
                    )
                    db.commit()
                    logger.info("KB cache HIT (pgvector, similarity=%.4f)", row.similarity)
                    return row.response
                logger.info("KB cache MISS (pgvector)")
            except Exception as e:
                logger.warning("Cache lookup failed: %s", e)
                db.rollback()
            finally:
                db.close()
            return None

        async with DB_SEMAPHORE:
            hit = await asyncio.to_thread(_db_lookup, embedding)
        if hit is not None:
            self._l1_put(query, hit)
        return hit

    async def store(self, query: str, response: str) -> None:
        if not is_cacheable_query(query):
            logger.debug("KB cache store skipped for non-cacheable query: %r", query)
            return
        if not is_cacheable_response(response):
            logger.info("KB cache store skipped for response requesting credentials or conversational prompt")
            return

        masked_query = mask_text(query)
        masked_response = mask_text(response)
        self._l1_put(query, masked_response)
        embedding = await self._embed(masked_query)

        def _db_store(emb):
            db = SessionLocal()
            try:
                row = (
                    db.query(
                        (1 - KnowledgeBaseCache.embedding.cosine_distance(emb)).label("similarity"),
                    )
                    .filter(KnowledgeBaseCache.embedding.isnot(None))
                    .order_by(KnowledgeBaseCache.embedding.cosine_distance(emb))
                    .first()
                )
                if row and row.similarity >= CACHE_THRESHOLD:
                    logger.info("KB cache: skipping duplicate store (similarity=%.4f)", row.similarity)
                    return
                entry = KnowledgeBaseCache(query=masked_query, response=masked_response, embedding=emb)
                db.add(entry)
                db.commit()
                logger.info("Stored in KB cache (pgvector)")
            except Exception as e:
                logger.warning("Cache store failed: %s", e)
                db.rollback()
            finally:
                db.close()

        async with DB_SEMAPHORE:
            await asyncio.to_thread(_db_store, embedding)
