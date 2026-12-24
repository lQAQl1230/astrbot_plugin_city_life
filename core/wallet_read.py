"""Bounded queries for a single wallet. Cursors never replace the character filter."""
from contextlib import contextmanager


@contextmanager
def opened(storage, cid):
    # Existing wallets don't require a reserved writer lock. Only creation retries.
    with storage._connect() as db:
        row = db.execute("SELECT * FROM wallets WHERE character_id=?", (cid,)).fetchone()
        if row is not None:
            yield db, dict(row)
            return
    with storage._connect(immediate=True) as db:
        storage._ensure_wallet(db, cid, storage._now())
        yield db, dict(db.execute("SELECT * FROM wallets WHERE character_id=?", (cid,)).fetchone())


def snapshot(storage, cid, *, limit=0, before=None):
    """Zero skips history, None preserves the old full-history API."""
    if limit is not None and not 0 <= limit <= 100:
        raise ValueError("每页最多 100 条流水")
    if before is not None and not 0 < before <= 9223372036854775807:
        raise ValueError("无效流水位置")
    with storage._connect() as db:
        wallet = storage.peek_wallet(db, cid)
        gifts = [dict(r) for r in db.execute(
            "SELECT * FROM gift_inventory WHERE character_id=? ORDER BY bought_at", (cid,))]
        latest = db.execute("SELECT MAX(id) FROM ledger_entries WHERE character_id=?", (cid,)).fetchone()[0]
        entries, cursor = [], None
        if limit != 0:
            sql, args = "SELECT * FROM ledger_entries WHERE character_id=?", [cid]
            if before is not None:
                sql += " AND id<?"
                args.append(before)
            sql += " ORDER BY id DESC"
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit + 1)
            entries = [dict(row) for row in db.execute(sql, args)]
            if limit and len(entries) > limit:
                entries.pop()
                cursor = entries[-1]["id"]
    for row in entries:
        row["income_source"] = storage.income_source(row)
    return dict(wallet=wallet, gifts=gifts, ledger_entries=entries,
                latest_id=latest or 0, next_before=cursor)
