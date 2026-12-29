"""
VALE link usage - a small, separate record of which individual saved
links (by url_hash) have actually been used as real evidence recently,
and when.

This is different from source_reliability.py, which only tracks a named
SOURCE as a whole ("Wikipedia", "Economic Times Markets") - not which
specific links. cleanup.py needs to know about individual links, so it
never deletes one that's actually been used, no matter how old it is.

Same small-table pattern as source_state.py, allowance_counter.py and
source_reliability.py: its own table (vale_link_usage), one row per
url_hash, using the same DATABASE_URL as the rest of VALE (NOT the
multi-shelf search_documents storage - this table only ever needs to
answer "was this link used lately?", which stays small and simple on
one database).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Set

from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, select, update
from sqlalchemy.engine import Engine


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _database_url() -> str:
    raw = (os.getenv("DATABASE_URL") or "").strip()
    if raw:
        if raw.startswith("postgres://"):
            raw = "postgresql+psycopg2://" + raw[len("postgres://"):]
        elif raw.startswith("postgresql://"):
            raw = "postgresql+psycopg2://" + raw[len("postgresql://"):]
        return raw
    # Local fallback only - NOT durable across Render deploys/restarts.
    return "sqlite:///" + os.path.abspath(os.getenv("VALE_LINK_USAGE_DB", "vale_link_usage.db"))


_engine: Optional[Engine] = None
_metadata = MetaData()
usage = Table(
    "vale_link_usage",
    _metadata,
    Column("url_hash", String(64), primary_key=True),
    Column("times_used", Integer, nullable=False, default=0),
    Column("last_used_at", String(40), nullable=True, index=True),
)


def _get_engine() -> Engine:
    global _engine
    if _engine is None:
        url = _database_url()
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        _engine = create_engine(url, pool_pre_ping=True, pool_recycle=300, connect_args=connect_args)
        _metadata.create_all(_engine)
    return _engine


def record_used(urls: List[str]) -> None:
    """
    Mark these URLs as used, right now - called from DRIVER's
    gather_evidence() with whatever actually made it into a real answer.
    Hashes them the exact same way storage.py does (plain sha256 of the
    stripped URL) so the two line up. Never raises.
    """

    try:
        from search_engine.storage import url_hash
    except Exception as error:
        print("LINK USAGE: could not import url_hash:", type(error).__name__, flush=True)
        return

    hashes = {url_hash(url) for url in (urls or []) if (url or "").strip()}
    if not hashes:
        return

    try:
        engine = _get_engine()
        now = _now()
        with engine.begin() as connection:
            for digest in hashes:
                existing = connection.execute(
                    select(usage.c.times_used).where(usage.c.url_hash == digest)
                ).first()

                if existing:
                    connection.execute(
                        update(usage)
                        .where(usage.c.url_hash == digest)
                        .values(times_used=int(existing[0]) + 1, last_used_at=now)
                    )
                else:
                    connection.execute(
                        usage.insert().values(url_hash=digest, times_used=1, last_used_at=now)
                    )

    except Exception as error:
        print("LINK USAGE: could not record usage:", type(error).__name__, flush=True)


def recently_used_hashes(within_days: int = 30) -> Optional[Set[str]]:
    """
    Every url_hash used as real evidence within the last within_days days.

    Returns None (never an empty set standing in for failure) if this
    could not be read for any reason - cleanup.py treats None as "cannot
    confirm what's in use" and deletes nothing that run, rather than ever
    risk guessing "nothing is in use" and deleting something that really
    is. An empty set() is only ever returned when the read genuinely
    succeeded and found zero rows.
    """

    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=within_days)).isoformat(timespec="seconds")
        engine = _get_engine()
        with engine.connect() as connection:
            rows = connection.execute(
                select(usage.c.url_hash).where(usage.c.last_used_at >= cutoff)
            ).all()
        return {row[0] for row in rows}

    except Exception as error:
        print("LINK USAGE: could not read recently-used hashes:", type(error).__name__, flush=True)
        return None
