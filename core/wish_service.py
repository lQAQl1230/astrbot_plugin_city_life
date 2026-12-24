"""Savings goals reflect the wallet without reserving or spending money."""
from math import isfinite
from uuid import uuid4

from .emotion_growth_bridge import emit_item_or_wish_emotion
from .models import WishGoal


def amount(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value < 0:
        raise ValueError("Invalid amount")
    return round(value, 2)


def describe(row):
    goal = dict(row)
    left = round(max(0, goal["target_amount"] - goal["progress"]), 2)
    title = f'「{goal["title"]}」'
    goal["narrative"] = (f"距离{title}还差 ¥{left:g}" if left else
                         f"{title}已经攒够啦" if goal["target_amount"] else f"记挂着{title}")
    return goal


class WishService:
    def __init__(self, storage):
        self.storage = storage

    def _celebrate(self, cid, title):
        engine = getattr(self.storage, "growth_engine", None)
        if engine is not None:
            emit_item_or_wish_emotion(engine, cid, kind="wish", title=title)

    @staticmethod
    def _achieved(goal):
        return goal["status"] == "completed" or (
            goal["status"] == "active" and 0 < goal["target_amount"] <= goal["progress"])

    def list_wishes(self, character_id=None, status=None):
        with self.storage._connect() as db:
            return [describe(r) for r in db.execute(
                "SELECT * FROM wish_goals WHERE (? IS NULL OR character_id=?) "
                "AND (? IS NULL OR status=?) ORDER BY created_at DESC",
                (character_id, character_id, status, status))]

    def create_wish(self, character_id, title, **fields):
        return self._save(None, character_id, dict(fields, title=title))

    def update_wish(self, wish_id, **fields):
        return self._save(wish_id, None, fields)

    def _save(self, wish_id, cid, fields):
        if fields.keys() - {"title", "place_id", "target_amount", "progress", "status", "note"}:
            raise ValueError("Unknown wish field")
        with self.storage._connect(immediate=True) as db:
            now = self.storage._now()
            if wish_id is None:
                goal = WishGoal(uuid4().hex, cid, "", created_at=now).to_dict()
            else:
                row = db.execute("SELECT * FROM wish_goals WHERE id=?", (wish_id,)).fetchone()
                if not row:
                    raise KeyError(wish_id)
                goal = dict(row)
            achieved = self._achieved(goal)
            goal.update(fields, updated_at=now)
            for key in ("character_id", "title", "note"):
                if not isinstance(goal[key], str) or (key != "note" and not goal[key].strip()):
                    raise ValueError(key)
            if goal["status"] not in ("active", "paused", "completed", "cancelled"):
                raise ValueError("Invalid status")
            for key in ("target_amount", "progress"):
                goal[key] = amount(goal[key])
            if goal["place_id"] is not None and not db.execute(
                    "SELECT 1 FROM places WHERE id=?", (goal["place_id"],)).fetchone():
                raise KeyError(goal["place_id"])
            if (goal["target_amount"] and goal["status"] == "active" and "progress" not in fields
                    and (not wish_id or fields.keys() & {"status", "target_amount"})):
                self.storage._ensure_wallet(db, goal["character_id"], now)
                wallet = db.execute("SELECT balance FROM wallets WHERE character_id=?",
                                    (goal["character_id"],)).fetchone()
                if wallet:
                    goal["progress"] = max(0, wallet[0])
            db.execute("""INSERT OR REPLACE INTO wish_goals
                (id,character_id,title,place_id,target_amount,progress,status,note,created_at,updated_at)
                VALUES (:id,:character_id,:title,:place_id,:target_amount,:progress,:status,:note,:created_at,:updated_at)""", goal)
        if not achieved and self._achieved(goal):
            self._celebrate(goal["character_id"], goal["title"])
        return describe(goal)

    def delete_wish(self, wish_id):
        with self.storage._connect(immediate=True) as db:
            if not db.execute("DELETE FROM wish_goals WHERE id=?", (wish_id,)).rowcount:
                raise KeyError(wish_id)

    def sync_wallet_progress(self, character_id, balance):
        progress = amount(balance)
        with self.storage._connect(immediate=True) as db:
            reached = db.execute("""SELECT title FROM wish_goals
                WHERE character_id=? AND status='active' AND progress<target_amount
                AND target_amount<=?""", (character_id, progress)).fetchall()
            db.execute("""UPDATE wish_goals SET progress=?,updated_at=?
                WHERE character_id=? AND status='active' AND target_amount>0 AND progress<>?""",
                       (progress, self.storage._now(), character_id, progress))
        for row in reached:
            self._celebrate(character_id, row["title"])
        return self.list_wishes(character_id, "active")
