"""
Clean up stale, conversational, or credential-prompting rows from the kb_cache table.

Usage:
    python -m scripts.cleanup_kb_cache
"""
import os
import sys
import logging
from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.db import SessionLocal

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def cleanup():
    db = SessionLocal()
    try:
        query_sql = text("""
            SELECT id, query, response
            FROM kb_cache
            WHERE LOWER(TRIM(query)) IN ('yes', 'yeah', 'yep', 'sure', 'ok', 'okay', 'no', 'nope', 'hi', 'hello', 'hey', 'thanks', 'thank you')
               OR LOWER(response) LIKE '%registered phone%'
               OR LOWER(response) LIKE '%phone number%'
               OR LOWER(response) LIKE '%otp%'
        """)
        rows = db.execute(query_sql).fetchall()
        logger.info("Found %d problematic entries in kb_cache to clean up.", len(rows))
        for row in rows:
            logger.info("  Deleting ID %s | Query: %r | Preview: %s", row[0], row[1], repr(row[2][:60]))

        delete_sql = text("""
            DELETE FROM kb_cache
            WHERE LOWER(TRIM(query)) IN ('yes', 'yeah', 'yep', 'sure', 'ok', 'okay', 'no', 'nope', 'hi', 'hello', 'hey', 'thanks', 'thank you')
               OR LOWER(response) LIKE '%registered phone%'
               OR LOWER(response) LIKE '%phone number%'
               OR LOWER(response) LIKE '%otp%'
        """)
        result = db.execute(delete_sql)
        db.commit()
        logger.info("Successfully deleted %d rows from kb_cache.", result.rowcount)
    except Exception as e:
        db.rollback()
        logger.error("Cleanup failed: %s", e)
    finally:
        db.close()


if __name__ == "__main__":
    load_dotenv()
    cleanup()

