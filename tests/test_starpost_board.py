"""Tests for Private Owner StarPost Listening Board (星邮树洞留言板)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer
from core.starpost_board import (
    add_owner_followup,
    create_post,
    delete_post,
    invite_listener_reply,
    list_board,
    save_post_to_memory,
    toggle_pin,
    unseal_capsule,
)


class StarpostBoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.engine = CityLifeEngine(data_dir=self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_silent_default_max_two_listeners_capsule_seal_and_explicit_memory(self) -> None:
        # 1. Default post stays silent (0 replies, 0 LLM calls, lamp lit on '有点累')
        post = create_post(self.engine, content="今天剪完视频好累，但是片头做得很满意", mood_tag="有点累")
        self.assertTrue(post["lamp_mode"])
        self.assertEqual(post["replies"], [])
        self.assertFalse(post["saved_to_memory"])

        # 2. Invite 2 distinct listeners (1st via fake LLM, 2nd via fallback); 3rd rejected
        seen_prompts: list[str] = []
        async def fake_llm(prompt: str) -> str:
            seen_prompts.append(prompt)
            return "片头做得很满意就值啦，今晚先泡杯热茶早点歇着，我陪你守着小灯。"

        p1 = asyncio.run(invite_listener_reply(self.engine, post["post_id"], "dafeiyu", llm_fn=fake_llm))
        self.assertEqual(len(p1["replies"]), 1)
        self.assertEqual(p1["replies"][0]["speaker"], "dafeiyu")
        self.assertIn("严禁客服腔", seen_prompts[0])

        # Duplicate same companion rejected
        with self.assertRaises(ValueError):
            asyncio.run(invite_listener_reply(self.engine, post["post_id"], "dafeiyu", llm_fn=fake_llm))

        # 2nd companion allowed
        p2 = asyncio.run(invite_listener_reply(self.engine, post["post_id"], "mang", llm_fn=None))
        self.assertEqual(len(p2["replies"]), 2)

        # 3rd companion blocked (max 2 per post)
        with self.assertRaises(ValueError):
            asyncio.run(invite_listener_reply(self.engine, post["post_id"], "gpt", llm_fn=None))

        # 3. Owner follow-up, pin, and explicit opt-in save_to_memory
        p3 = add_owner_followup(self.engine, post["post_id"], "谢谢澜和芒，心情好多了")
        self.assertEqual(len(p3["replies"]), 3)
        p4 = toggle_pin(self.engine, post["post_id"])
        self.assertTrue(p4["pinned"])
        p5 = save_post_to_memory(self.engine, post["post_id"], "mang")
        self.assertTrue(p5["saved_to_memory"])

        # 4. Future time capsule stays wax-sealed & hides content before unlock_date
        cap = create_post(self.engine, content="写给明年的秘密愿望", mood_tag="小心愿", unlock_date="2099-01-01")
        self.assertTrue(cap["is_sealed"])
        self.assertEqual(cap["content"], "")
        with self.assertRaises(ValueError):
            unseal_capsule(self.engine, cap["post_id"])
        with self.assertRaises(ValueError):
            asyncio.run(invite_listener_reply(self.engine, cap["post_id"], "hajimi"))

        # 5. HTTP GET/POST smoke + delete
        srv = CityLifeHTTPServer(self.engine, host="127.0.0.1", port=0)
        srv.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/starpost/board", timeout=5) as r:
                data = json.loads(r.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(len(data["posts"]), 2)
        finally:
            srv.stop()

        self.assertTrue(delete_post(self.engine, cap["post_id"]))
        self.assertEqual(len(list_board(self.engine)["posts"]), 1)

    def test_idle_autonomous_check_leaves_single_line_once_per_day(self) -> None:
        from core.starpost_board import idle_check_owner_posts
        # Quiet note ('悄悄话') is skipped by idle check; normal note gets 1-line reply once/day
        create_post(self.engine, content="只给自己看的悄悄话", mood_tag="悄悄话")
        res_skip = asyncio.run(idle_check_owner_posts(self.engine, "hajimi"))
        self.assertIsNone(res_skip)

        normal = create_post(self.engine, content="下午晒了会儿太阳，心情真好", mood_tag="开心事")
        res_hit = asyncio.run(idle_check_owner_posts(self.engine, "hajimi"))
        self.assertIsNotNone(res_hit)
        self.assertEqual(len(res_hit["replies"]), 1)
        self.assertEqual(res_hit["replies"][0]["speaker"], "hajimi")
        self.assertLessEqual(len(res_hit["replies"][0]["text"]), 80)

        # Second check on the same day is capped (0 extra calls)
        create_post(self.engine, content="晚上又写了条新的", mood_tag="碎碎念")
        self.assertIsNone(asyncio.run(idle_check_owner_posts(self.engine, "hajimi")))


if __name__ == "__main__":
    unittest.main()
