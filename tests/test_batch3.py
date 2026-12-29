import re
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

from core import creator_studio, digital_echo, draw_studio


def test_shutdown_before_workers_start():
    engine = SimpleNamespace(_shutdown_event=Event(), _creator_worker=Thread(),
                             _draw_jobs=SimpleNamespace(worker=Thread()))
    draw_studio.shutdown(engine)
    creator_studio.shutdown(engine)
    assert engine._shutdown_event.is_set()


def test_panel_echo_quota_excludes_diagnostics():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        day = "2026-12-29"
        rows = [dict(kind="drawing", status="角色未匹配"), dict(kind="creator", status="已取消")]
        digital_echo.save(db, "pet", dict(day=day, rows=rows))
        result = digital_echo.panel(db, "pet", {}, day)
        assert result["today"] == [] and result["used"] == 0 and len(result["skipped"]) == 2
        rows.extend([dict(kind="reading", status="已接收"), dict(kind="listening", status="未确认，不重试")])
        digital_echo.save(db, "pet", dict(day=day, rows=rows))
        result = digital_echo.panel(db, "pet", {}, day)
        assert result["used"] == len(result["today"]) == 2
        assert [r["status"] for r in result["skipped"]] == ["角色未匹配", "已取消"]
        assert digital_echo.panel(db, "pet", {}, "2026-12-30")["skipped"] == []


def test_sandbox_uses_only_awaited_page_dialogs():
    panel = Path(__file__).parents[1] / "views" / "city_life_panel"
    for script in panel.rglob("*.js"):
        text = script.read_text(encoding="utf-8")
        assert not re.search(r"\b(?:confirm|alert|prompt)\s*\(", text), script.name
        assert not re.search(r"(?<!await )window\.cityLifeConfirm\(", text), script.name
    helper = (panel / "api.js").read_text(encoding="utf-8")
    assert 'document.createElement("dialog")' in helper and "showModal()" in helper
