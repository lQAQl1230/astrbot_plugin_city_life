import asyncio
import json
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from core.home_lifestyle import list_home_furniture, place_furniture, toggle_furniture
from core import home_autonomy, home_session, home_state
from core.home_service import HomeService, _corner, _owner_actor
from core.storage import CityLifeStorage


class DollhouseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = CityLifeStorage(Path(tmp.name) / "home.db", "UTC")
        self.home = HomeService(SimpleNamespace(
            storage=self.db, _career_now=lambda _: datetime.now(),
            get_panel_settings=lambda: {"companion_profiles": {"gpt": {}}}))

    def hub(self):
        with patch.object(self.home, "sync_live_household"):
            return self.home.get_home_hub()

    def test_state_priority_and_eta(self):
        now = datetime(2027, 1, 2, 14, 40, tzinfo=timezone.utc)
        raw = {c: dict(is_home=True, zone_id="kitchen") for c in "abcdef"}
        raw["a"].update(door_state="sleeping", is_home=False)
        raw["b"].update(is_home=False)
        raw["c"].update(door_state="dnd")
        raw["d"].update(busy=True)

        def party(states):
            for st in states.values():
                st.update(is_home=True, zone_id="living_room", activity="共同观影")

        states, places, details = home_state.resolve_member_states(
            raw, now=now, party_overlay_fn=party,
            contexts={"b": dict(away_place="车站", away_activity="回家路上", eta_min=30)},
            active_session=dict(participants=list("abcde"), session_type="study",
                                zone_id="study", pet_activity="自习"))
        self.assertEqual([s["state_source"] for s in states.values()],
                         ["forced_rest", "away", "forced_rest", "routine", "co_presence", "party"])
        self.assertEqual([s["pose_hint"] for s in states.values()],
                         ["sleep", "idle", "idle", "sit", "study", "sit"])
        self.assertEqual(states["a"]["zone_id"], "bedroom:a")
        self.assertFalse(raw["a"]["is_home"])
        self.assertEqual(places, {"b": "车站"})
        self.assertEqual(details["b"], states["b"]["away_detail"])
        self.assertEqual(details["b"]["eta_clock"], "15:10")
        self.assertEqual(details["b"]["status_label"], "返程途中")
        self.assertEqual(states["d"]["state_updated_at"], now.isoformat())
        for invalid in (-1, None, "bad", True, float("inf")):
            self.assertEqual(home_state.format_eta_clock(now, invalid), "")

    def test_pose_vitals_and_session(self):
        state = dict(character_id="gpt", is_home=True, zone_id="kitchen", activity="做饭")
        pose = home_state.derive_pose_hint
        self.assertEqual(pose(state), "cook")
        self.assertEqual(pose(state, {"fullness": 25}), "sit")
        self.assertEqual(pose(dict(state, zone_id="bedroom:gpt"), {"energy": 20}), "sit")
        for kind, expected in (("game", "happy"), ("watch", "sit"), ("supper", "sit"), ("study", "study")):
            self.assertEqual(pose(state, session=dict(session_type=kind, participants=["gpt"])), expected)

    def test_owner_presence_sources(self):
        live = dict(active=True, category="media")
        owner = dict(presence_live=live, source="presence", activity="正在玩游戏")
        actor = _owner_actor(owner, None)
        self.assertEqual((actor["presence_source"], actor["activity"]), ("default", "客厅休闲"))
        live["category"] = "game"
        self.assertEqual(_owner_actor(owner, None)["presence_source"], "presence")
        owner["source"] = "manual"
        self.assertEqual(_owner_actor(owner, None)["presence_source"], "manual")
        session = dict(home_session.SESSION_SPECS["watch"], session_type="watch")
        self.assertEqual(_owner_actor(owner, session)["presence_source"], "session")

    def test_chat_recent_two_rounds(self):
        self.home.set_member_zone("gpt")
        llm = AsyncMock(return_value="好呀")
        history = [dict(role="user", text="旧话题"), dict(role="assistant", text="旧回复"),
                   dict(role="user", text="带本书"), dict(role="assistant", text="读哪本"),
                   dict(role="user", text="茶" * 81), dict(role="assistant", text="刚刚泡好")]
        with patch.object(self.home, "sync_live_household"):
            session = self.home.start_co_presence("study")
            self.assertEqual(session["members"]["gpt"]["pose_hint"], "study")
            asyncio.run(self.home.quick_chat("gpt", "继续", llm_fn=llm, history=history))
            prompt = llm.call_args.args[0]
            for text in ("刚才聊到", "带本书", "读哪本", "茶" * 80, "刚刚泡好", "书房书桌安静自习"):
                self.assertIn(text, prompt)
            for text in ("旧话题", "旧回复", "茶" * 81):
                self.assertNotIn(text, prompt)
            asyncio.run(self.home.quick_chat("gpt", "继续", llm_fn=llm,
                                            history=[None, dict(role="system", text="日志")]))
            self.assertNotIn("刚才聊到", llm.call_args.args[0])

    def test_visit_segments_and_short_stay(self):
        from core.planner import schedule_travel_blocks
        plan = SimpleNamespace(date="2027-01-02")
        trip = SimpleNamespace(trip_id="t", mode="train", destination_id="x", destination_name="海城",
                               departure_at="2027-01-01T10:00", arrival_at="2027-01-01T12:00",
                               return_at="2027-01-03T10:00", completed_at="2027-01-03T12:00",
                               souvenir="贝壳", attraction="沙滩", local_weather="晴", scene_hint_en="",
                               transit_hours=2)

        def schedule():
            blocks = schedule_travel_blocks(plan, SimpleNamespace(pois=[]), trip, "UTC")
            self.assertEqual([b.end_at for b in blocks[:-1]], [b.start_at for b in blocks[1:]])
            self.assertEqual(len({b.block_id for b in blocks}), len(blocks))
            return blocks

        blocks = schedule()
        self.assertEqual([b.start_at[11:16] for b in blocks], ["00:00", "08:30", "12:30", "18:00", "22:30"])
        self.assertEqual(blocks[-1].end_at, "2027-01-03T00:00:00+00:00")
        self.assertEqual([b.is_indoor for b in blocks], [True, False, False, False, True])
        for b, label in zip(blocks, ("睡个好觉", "上午", "下午", "晚上", "洗漱")):
            self.assertIn(label, b.activity)
        trip.arrival_at, trip.return_at = "2027-01-02T10:00", "2027-01-02T16:00"
        self.assertEqual(len(schedule()), 4)
        trip.return_at = "2027-01-02T15:59"
        self.assertEqual(len(schedule()), 3)
        self.assertIn("游览沙滩", schedule()[1].activity)

    def test_gift_age_context(self):
        from core.engine import CityLifeEngine
        with tempfile.TemporaryDirectory() as tmp:
            engine = CityLifeEngine(data_dir=Path(tmp) / "data", backup_dir=Path(tmp) / "backup",
                                    enable_desktop_toast=False)
            now = datetime(2027, 1, 2, 12, tzinfo=timezone(timedelta(hours=8)))
            with engine.storage._connect() as db:
                db.executemany("INSERT INTO gift_inventory VALUES (?, 'gpt', '茶', 1, 'shop', ?, 'held', '')",
                               [(str(n), (now - timedelta(days=n)).astimezone(timezone.utc).isoformat())
                                for n in (0, 1, 3)])
            note = engine.build_silent_context_note("gpt", now)
            self.assertNotIn("已放 0 天", note)
            self.assertIn("已放 1 天", note)
            self.assertIn("已放 3 天", note)
            self.assertIn("别忘了找机会送给主人", note)

    def test_temperature_thresholds(self):
        from core.planner import planning_weather
        weather = SimpleNamespace(temp_min_c=5, temp_max_c=33, summary_text=lambda **_: "晴")
        self.assertIn("多添件外套保暖", planning_weather(weather))
        self.assertIn("注意防晒补水", planning_weather(weather))
        weather.temp_min_c, weather.temp_max_c = 6, 32
        self.assertEqual(planning_weather(weather), "晴")

    def test_theme_route_registered(self):
        from core.api.routes import ROUTES
        self.assertIs(ROUTES["POST", "/api/v2/home/theme"].endpoint,
                      ROUTES["POST", "/api/v2/home/session/start"].endpoint)

    def test_theme_persists_across_snapshots(self):
        from core.api.phase2 import Phase2
        api = Phase2(self.home.engine)
        with patch.object(self.home, "sync_live_household"):
            self.assertEqual(self.home.get_home_hub()["home_theme"], "warm_wood")
            self.assertEqual(self.home.get_home_live()["home_theme"], "warm_wood")
            for theme in ("cream_morning", "starry_retro", "warm_wood"):
                self.assertEqual(api.route("POST", ["home", "theme"], "", {"theme": theme}),
                                 (200, dict(ok=True, home_theme=theme)))
                self.assertEqual(self.home.get_home_hub()["home_theme"], theme)
                self.assertEqual(self.home.get_home_live()["home_theme"], theme)

    def test_invalid_theme_keeps_previous_choice(self):
        from core.api.phase2 import Phase2
        api = Phase2(self.home.engine)
        self.home.set_home_theme("starry_retro")
        with self.assertRaisesRegex(ValueError, "Invalid home theme"):
            self.home.set_home_theme("unknown")
        for data in ({}, {"theme": "unknown"}, {"theme": None}, {"theme": []}):
            self.assertEqual(api.route("POST", ["home", "theme"], "", data)[0], 400)
        self.assertEqual(self.hub()["home_theme"], "starry_retro")

    def test_theme_live_budget(self):
        with patch.object(self.home, "sync_live_household"):
            for theme in ("warm_wood", "cream_morning", "starry_retro"):
                self.home.set_home_theme(theme)
                live = self.home.get_home_live()
                self.assertEqual(live["home_theme"], theme)
                self.assertLessEqual(len(json.dumps(live, ensure_ascii=False).encode()), 30_000)

    def test_routine_windows(self):
        day = datetime(2027, 1, 2)
        def zones(hour, count):
            return {_corner("星", "在家", {}, day.replace(hour=hour) + timedelta(minutes=30*i))[0]
                    for i in range(count)}
        self.assertEqual(zones(7, 3), {"bathroom", "kitchen"})
        self.assertEqual(zones(21, 4), {"bathroom", "kitchen", "study"})
        self.assertEqual(_corner("hajimi", "", {"has_rain": True}, day.replace(hour=10))[0], "study")
        self.assertEqual(_corner("gpt", "在二层外挑小书吧听雨发呆", {}, day.replace(hour=21))[0], "study")
        self.assertEqual(_corner("gpt", "客厅喝茶", {}, day.replace(hour=7))[0], "living_room")

    def test_scene_traces(self):
        start = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
        self.home.engine._career_now = lambda _: start
        with patch.object(self.db, "_now", return_value=start.isoformat()):
            for zone, text in (("kitchen", "做饭"), ("study", "自习"), ("bathroom", "泡泡澡"),
                               ("living_room", "看剧"), ("kitchen", "喝茶"), ("study", "喝咖啡")):
                self.home.set_member_zone("gpt", zone_id=zone, activity=text)
        traces = self.hub()["scene_traces"]
        self.assertEqual(len(traces), 6)
        self.assertEqual({t["kind"] for t in traces}, {"hot_soup", "warm_mug", "bath_steam", "open_book"})
        with patch.object(self.db, "_now", return_value=(start + timedelta(minutes=5)).isoformat()):
            self.home.set_member_zone("gpt", zone_id="kitchen", activity="温牛奶")
        self.assertEqual(len(self.db.get_setting("home_traces_v1")), 6)
        self.home.engine._career_now = lambda _: start + timedelta(minutes=25)
        trace, = self.hub()["scene_traces"]
        self.assertEqual(trace["id"], traces[0]["id"])
        self.assertEqual(trace["expires_at"], (start + timedelta(minutes=30)).isoformat())
        self.home.engine._career_now = lambda _: start + timedelta(minutes=30)
        self.assertEqual(self.hub()["scene_traces"], [])
        self.assertEqual(self.db.get_setting("home_traces_v1"), [])

    def test_guestbook_returns(self):
        profiles = {c: {"name": c} for c in ("gpt", "mang", "星")}
        self.home.engine.get_panel_settings = lambda: {"companion_profiles": profiles}
        self.home.set_member_zone("mang", is_home=False)
        self.home.add_guestbook_note("今天晚归", "大家")
        self.home.add_guestbook_note("天冷", "mang")
        self.home.record_homecoming("gpt")
        self.home.record_homecoming("gpt")
        self.home.set_member_zone("mang")
        self.home.record_homecoming("星")
        shared, personal = self.hub()["guestbook"]
        self.assertEqual(shared["read_by"], ["gpt", "mang"])
        self.assertEqual([r["character_id"] for r in shared["replies"]], shared["read_by"])
        self.assertIn("留", shared["replies"][0]["text"])
        self.assertEqual(personal["read_by"], ["mang"])
        with self.assertRaises(ValueError):
            self.home.reply_guestbook_note(personal["id"], "mang", "重复")
        note = self.home.add_guestbook_note("辛苦", "星")["note"]
        with self.assertRaises(ValueError):
            self.home.reply_guestbook_note(note["id"], "gpt", "代答")
        reply = self.home.reply_guestbook_note(note["id"], "星", "抱抱")
        self.assertEqual(self.hub()["guestbook"][-1]["replies"], [reply])

    def test_awake_sync_and_old_notes(self):
        engine = self.home.engine
        now = datetime(2027, 1, 2, 8, tzinfo=timezone.utc)
        engine.tz_name = "UTC"
        engine._career_now = lambda _: now
        engine.get_structured_widget_state = lambda *_: dict(poi_id="home", activity="在家", wallet={"balance": 0})
        old = [dict(id=str(i), author="主人", target_cid="", text="早睡", created_at=(now - timedelta(minutes=5)).isoformat())
               for i in range(6)]
        self.db.set_setting("home_guestbook_v1", old)
        with patch.object(self.db, "load_plan", return_value=True):
            self.home.sync_live_household()
            with patch.object(self.db, "_now", return_value=now.isoformat()):
                self.home.add_guestbook_note("辛苦", "gpt")
            now += timedelta(seconds=299)
            self.home.sync_live_household()
            self.assertEqual(self.hub()["guestbook"][-1]["replies"], [])
            now += timedelta(seconds=1)
            self.home.sync_live_household()
        notes = self.hub()["guestbook"]
        self.assertEqual(notes[0]["replies"], [])
        self.assertTrue(all(n["read_by"] == ["gpt"] and len(n["replies"]) == 1 for n in notes[1:]))

    def test_quick_chat(self):
        self.home.set_member_zone("gpt", zone_id="study", activity="整理笔记")
        chat = self.home.quick_chat
        line = "窗边的灯还亮着呢，等我把笔记收好就来陪你。"
        for fn in (Mock(return_value=line), AsyncMock(return_value=line)):
            with patch("core.voice_hub.speak_for_scene") as speak:
                result = asyncio.run(chat("gpt", "在吗", llm_fn=fn))
                speak.assert_not_called()
            self.assertIn("2F 二层书房", fn.call_args.args[0])
            self.assertIn("整理笔记", fn.call_args.args[0])
            self.assertEqual(result["reply"], line)
            self.assertLessEqual(len(result["bubble_text"]), 20)
            self.assertFalse(result["voice_played"])
            self.assertEqual(result["audio_url"], "")
        self.assertEqual(self.hub()["timeline"][0]["event_type"], "owner_interaction")
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def slow_voice(*args, **kwargs):
            started.set()
            release.wait(3)
            finished.set()
            raise RuntimeError("offline")

        with patch("core.voice_hub.speak_for_scene", side_effect=slow_voice) as voice:
            try:
                result = asyncio.run(chat("gpt", "嗨", llm_fn=Mock(side_effect=TimeoutError),
                                          speak=True, request_id="chat-1"))
                self.assertTrue(started.wait(1))
                self.assertFalse(finished.is_set())
                self.assertIn("书房", result["reply"])
                self.assertEqual(result["request_id"], "chat-1")
                self.assertTrue(result["voice_queued"])
                self.assertFalse(result["voice_played"])
                self.assertEqual(result["audio_url"], "")
                voice.assert_called_once_with(self.home.engine, "gpt", result["reply"], scene="real_chat", play_local=True)
            finally:
                release.set()
                self.assertTrue(finished.wait(1))
        for cid, message in (("nobody", "嗨"), ("gpt", " "), ("gpt", "哈"*241)):
            with self.assertRaises(ValueError):
                asyncio.run(chat(cid, message))

    def test_shared_upper_rooms(self):
        for zone, label, name in (("study", "二层书房", "画册"), ("bathroom", "三层洗漱间", "浴盐")):
            with self.subTest(zone=zone):
                self.home.set_member_zone("gpt", zone_id=zone)
                item = self.home.add_home_item(name=name, zone_id=zone)
                hub = self.hub()
                room = hub["public_zones"][zone]
                self.assertEqual(room["name"], label)
                self.assertEqual(room["members"], [hub["members"]["gpt"]])
                self.assertEqual(hub["members"]["gpt"]["zone_id"], zone)
                self.assertEqual(room["items"], [item])
                self.home.delete_home_item(item["id"])
                self.assertFalse(self.hub()["public_zones"][zone]["items"])

    def test_upper_room_activities(self):
        now = datetime(2027, 1, 2, 15)
        for text, zone in (("泡澡", "bathroom"), ("刷牙", "bathroom"), ("在书房查资料", "study"),
                           ("整理笔记", "study"), ("读书", "bedroom:gpt"), ("喝茶", "kitchen")):
            with self.subTest(activity=text):
                self.assertEqual(_corner("gpt", text, {}, now)[0], zone)
        self.assertEqual(_corner("gpt", "自习", {}, now.replace(hour=2))[:2], ("bedroom:gpt", "sleeping"))

    def test_daily_activity_routes(self):
        now = datetime(2027, 1, 2, 15)
        for zone, activities in {
            "bathroom": ("泡澡", "吹头发", "敷面膜", "沐浴", "洗衣服"),
            "study": ("书房阅读", "阅读", "看书", "写稿"),
            "kitchen": ("做饭温牛奶", "温牛奶", "早餐", "晚餐", "喝热汤", "烘焙", "点心"),
            "balcony": ("阳台浇花", "晾衣", "夜景", "观星", "吊篮"),
            "bedroom:gpt": ("补丁", "竹编", "午休", "换衣", "穿搭", "写日记"),
            "living_room": ("客厅看剧", "追剧", "电影", "电视", "刷 B 站", "唱片", "桌游", "游戏", "留灯"),
            "entryway": ("玄关写便签",),
        }.items():
            for activity in activities:
                with self.subTest(activity=activity):
                    self.assertEqual(_corner("gpt", activity, {}, now)[0], zone)

    def test_private_items(self):
        add = self.home.add_home_item
        with self.assertRaises(ValueError):
            add(name="书", scope="private", zone_id="bedroom:unknown", owner_character_id="unknown")
        with self.assertRaises(ValueError):
            add(name="书", scope="private", zone_id="bedroom:owner", owner_character_id="gpt")
        for cid in ("", "owner"):
            item = add(name="书", scope="private", zone_id="bedroom:owner", owner_character_id=cid)
            hub = self.hub()
            self.assertEqual([item], hub["owner_bedroom"]["items"])
            self.assertFalse(hub["bedrooms"]["bedroom:gpt"]["items"])
            self.home.delete_home_item(item["id"])
            self.assertFalse(self.hub()["owner_bedroom"]["items"])

    def test_furniture(self):
        with self.db._connect(immediate=True) as conn:
            place_furniture(conn, "study_desk", "bedroom:owner", "owner")
            for placed in (False, True):
                toggle_furniture(conn, "bedroom:owner", "study_desk", placed)
                row, = list_home_furniture(conn, ["gpt"])
                self.assertEqual(row["owner_id"], "owner")
                self.assertIs(row["placed"], placed)
            with self.assertRaises(ValueError):
                place_furniture(conn, "study_desk", "bedroom:gpt", "owner")

    def test_links(self):
        empty = self.hub()
        self.assertEqual(empty["owner_bedroom"]["zone_id"], "bedroom:owner")
        links = empty["scene_links"]
        self.assertEqual(links["draw_works"], [])
        self.assertEqual(links["gifts"], [])
        self.assertEqual(len(links["media"]), 6)
        self.assertFalse(any(links["media"].values()))
        self.db.set_setting("draw_studio:v1:works:gpt", [
            dict(id=i, url="/media?x" if i < 5 else "", created_at=str(i)) for i in range(6)])
        self.db.set_setting("music:v1:gpt", dict(tracks=[dict(title="雨", playing=True)]))
        self.db.set_setting("tv_hub:v1:gpt", dict(watch_history=[dict(title="电影")]))
        self.db.set_setting("digital:v1:gpt", dict(article=dict(title="夜读")))
        with self.db._connect(immediate=True) as db:
            db.execute("INSERT INTO gift_inventory VALUES ('1','gpt','茶',1,'','','held','')")
        links = self.hub()["scene_links"]
        self.assertEqual([w["id"] for w in links["draw_works"]], list("4321"))
        self.assertEqual(links["gifts"][0]["name"], "茶")
        self.assertTrue(links["media"]["music_active"])
        self.assertEqual(links["media"]["tv_title"], "电影")
        self.assertEqual(links["media"]["reading_title"], "夜读")
        with self.db._connect(immediate=True) as db:
            db.execute("DROP TABLE gift_inventory")
            db.execute("UPDATE meta SET value='bad' WHERE key IN ('music:v1:gpt','draw_studio:v1:works:gpt')")
        self.assertEqual(self.hub()["scene_links"]["media"]["tv_title"], "电影")

    def test_dynamic_members_and_vitals(self):
        for count in range(1, 6):
            profiles = {f"星-{i}": {} for i in range(count)}
            self.home.engine.get_panel_settings = lambda: {"companion_profiles": profiles}
            self.db.set_setting("daily_life:星-0", dict(day=datetime.now().date().isoformat(),
                                                       choices=dict(fullness=43, meals_today=2)))
            hub = self.hub()
            self.assertEqual(set(hub["members"]), set(profiles))
            self.assertEqual(set(hub["companion_vitals"]), set(profiles))
            self.assertEqual(set(hub["bedrooms"]), {"bedroom:" + cid for cid in profiles})
            vitals = hub["companion_vitals"]["星-0"]
            self.assertEqual(vitals["fullness"], 43)
            self.assertEqual(vitals["meals_today"], 2)
            for key in ("mood", "valence", "energy"):
                self.assertIsNone(vitals[key])

    def test_shared_mood_cache(self):
        from core.emotion_growth_bridge import read_live_mood_bucket, read_live_mood_snapshot
        engine = self.home.engine
        engine.emotion_engine_url = "http://localhost"
        engine._fetch_emotion_mood_hint = lambda _: dict(tendency="explore", axes=dict(valence=0, energy=86.5))
        with patch("core.emotion_growth_bridge.Thread") as thread:
            self.assertIsNone(read_live_mood_bucket(engine, "gpt"))
            self.assertIsNone(read_live_mood_snapshot(engine, "gpt")["energy"])
            thread.assert_called_once()
            thread.call_args.kwargs["target"]()
            self.assertEqual(read_live_mood_bucket(engine, "gpt"), "high")
            with patch("core.daily_life.snapshot", side_effect=ValueError):
                v = self.hub()["companion_vitals"]["gpt"]
            self.assertEqual((v["valence"], v["energy"], v["fullness"]), (0, 86.5, None))

    def test_guestbook(self):
        from core.api.phase2 import Phase2
        route = Phase2(self.home.engine).route
        for data in (dict(text="  "), dict(text="hi", target_cid="unknown")):
            self.assertEqual(route("POST", ["home", "guestbook"], "", data)[0], 400)
        for i in range(51):
            self.home.add_guestbook_note(str(i))
        status, result = route("POST", ["home", "guestbook"], "", dict(text="星"*201, target_cid="gpt"))
        self.assertEqual(status, 200)
        hub = self.hub()
        notes = hub["guestbook"]
        self.assertEqual(notes, result["guestbook"])
        self.assertEqual(len(notes), 50)
        self.assertEqual(notes[0]["text"], "2")
        self.assertEqual(notes[-1], result["note"])
        self.assertEqual(notes[-1]["text"], "星"*200)
        self.assertEqual(hub["timeline"][0]["id"], notes[-1]["id"])
        with patch("core.home_service._record", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.home.add_guestbook_note("rollback")
        self.assertEqual(self.hub()["guestbook"], notes)

    def test_chat_out_of_order(self):
        async def run():
            ready, release = asyncio.Event(), asyncio.Event()

            async def slow(prompt):
                ready.set()
                await release.wait()
                return "较早的消息"

            old = asyncio.create_task(self.home.quick_chat("gpt", "先", llm_fn=slow,
                                                            request_id="old", speak=True))
            await ready.wait()
            new = await self.home.quick_chat("gpt", "后", request_id="new")
            release.set()
            return await old, new

        with patch.object(self.home, "_queue_voice") as queue:
            old, new = asyncio.run(run())
            queue.assert_not_called()
        self.assertEqual((old["request_id"], new["request_id"]), ("old", "new"))

    def direct_scene(self, states, now, **kwargs):
        from core.home_theater import resolve
        with self.db._connect(immediate=True) as db:
            return resolve(self.home.engine, db, states=states, now=now, members={c: {} for c in states},
                           owner=kwargs.pop("owner", {}), traces=kwargs.pop("traces", []), **kwargs)

    def test_group_scripts_and_eligibility(self):
        now = datetime(2027, 1, 2, 10, tzinfo=timezone.utc)
        for i, (zone, title, poses) in enumerate((
                ("living_room", "客厅热聊局", "sit happy sit happy"),
                ("study", "书房静音接力", "study study idle study"),
                ("kitchen", "中岛夜宵局", "cook happy sit happy"),
                ("balcony", "高空夜风小聚", "idle happy idle happy"))):
            states = {c: dict(is_home=True, zone_id=zone) for c in ("gpt", "mang", "hajimi", "dafeiyu")}
            states["busy"] = dict(is_home=True, zone_id=zone, busy=True)
            states["dafeiyu"]["door_state"] = "sleeping" if i == 0 else "open"
            when = now + timedelta(hours=i)
            scene = self.direct_scene(states, when)
            self.assertEqual(scene["trigger"], "group:" + zone)
            self.assertEqual(scene["title"], title)
            expected = list(states)[:3 if i == 0 else 4]
            self.assertEqual(scene["actors"], expected)
            self.assertEqual([line["cid"] for line in scene["lines"]], expected)
            self.assertEqual([line["pose"] for line in scene["lines"]], poses.split()[:len(expected)])
            self.assertEqual(self.direct_scene(states, when), scene)
            self.assertIsNone(self.direct_scene(states, when + timedelta(minutes=2)))

    def test_group_yields_to_party(self):
        now = datetime.now(timezone.utc)
        states = {c: dict(is_home=True, zone_id="living_room") for c in ("gpt", "mang", "hajimi")}
        for kind in ("date", "screening"):
            party = dict(status="active", type=kind, members=["mang", "hajimi"])
            scene = self.direct_scene(states, now, party_info=party, force=True)
            self.assertEqual(scene["trigger"], kind)
            self.assertEqual(scene["actors"], party["members"])
        for cid in ("mang", "hajimi"):
            states[cid]["activity"] = "客厅电视 · 2 人共同观影"
        scene = self.direct_scene(states, now, force=True)
        self.assertEqual(scene["actors"], ["mang", "hajimi"])

    def test_owner_welcome_sizes(self):
        from core.home_theater import PREFIX
        now = datetime.now(timezone.utc)
        states = {"away": dict(is_home=False), "busy": dict(is_home=True, busy=True),
                  "sleep": dict(is_home=True, door_state="sleeping")}
        for i, cid in enumerate(PREFIX, 1):
            states[cid] = dict(is_home=True, zone_id="study")
            when = now + timedelta(hours=i)
            event = dict(event_type="owner_homecoming", occurred_at=when.isoformat())
            scene = self.direct_scene(states, when, recent_event=event)
            self.assertEqual(scene["trigger"], "owner_homecoming")
            self.assertEqual(scene["title"], "欢迎回家")
            self.assertEqual(scene["actors"], list(PREFIX)[:i])
            self.assertEqual(len(scene["lines"]), i)
            for line in scene["lines"]:
                self.assertEqual(line["pose"], "happy")
                self.assertTrue(line["text"].startswith(PREFIX[line["cid"]]))

    def test_owner_presence_edges(self):
        now = datetime(2027, 1, 2, 10, tzinfo=timezone.utc)
        self.home.engine._career_now = lambda _: now
        owner = dict(is_home=True)
        with patch.object(self.home, "sync_live_household"), patch(
                "core.home_service.OwnerObserverService.get_owner_state", return_value=owner):
            def poll(present):
                owner["is_home"] = present
                return self.home.get_home_live()["mini_theater"] or {}
            self.assertNotEqual(poll(True).get("trigger"), "owner_homecoming")
            poll(False)
            first = poll(True)
            self.assertEqual(first["trigger"], "owner_homecoming")
            self.assertEqual(poll(True)["id"], first["id"])
            poll(False)
            self.assertNotEqual(poll(True).get("trigger"), "owner_homecoming")
            now += timedelta(seconds=1799)
            poll(False)
            self.assertNotEqual(poll(True).get("trigger"), "owner_homecoming")
            now += timedelta(seconds=1)
            poll(False)
            second = poll(True)
            self.assertEqual(second["trigger"], "owner_homecoming")
            self.assertNotEqual(second["id"], first["id"])

    def test_away_details_eta(self):
        now = datetime(2027, 1, 2, 10, tzinfo=timezone.utc)
        engine = self.home.engine
        engine.tz_name = "UTC"
        engine._career_now = lambda _: now
        block = dict(poi_id="shop", poi_name="露台书店", activity="读" * 80)
        engine.get_structured_widget_state = lambda *_: dict(active_block=block, wallet={"balance": 0})
        with patch.object(self.db, "load_plan", return_value=True):
            for seconds, expected in ((1800, 30), (1, 1), (86400, 720), (0, None), (-1, None), (None, None)):
                block["end_at"] = "bad" if seconds is None else (now + timedelta(seconds=seconds)).isoformat()
                self.home.sync_live_household()
                with patch.object(self.home, "sync_live_household"):
                    live = self.home.get_home_live()
                    links = live["scene_links"]
                    self.assertEqual(live["members"]["gpt"]["away_detail"], links["away_details"]["gpt"])
                self.assertEqual(links["away_places"]["gpt"], "露台书店")
                self.assertEqual(links["away_details"]["gpt"],
                                 dict(place="露台书店", activity="读" * 60, eta_min=expected,
                                      status_label="在外", eta_clock=home_state.format_eta_clock(now, expected)))

    def test_tabletop_scene_links(self):
        def links():
            with self.db._connect() as db:
                return self.home._scene_links(db, {})["trpg"]
        empty = dict(active=False, title="", mode="")
        self.assertEqual(links(), empty)
        self.db.set_setting("tavern:sessions:v1", [dict(status="active", card_name="夜航", play_mode="self")])
        self.assertEqual(links(), dict(active=True, title="夜航", mode="self"))
        self.db.set_setting("trpg:sessions:v1", ["missing", "abc"])
        self.db.set_setting("trpg:session:abc:v1", dict(status="active", module=dict(name="旧城"),
                                                       campaign_mode="campaign", messages=["私聊"]))
        self.assertEqual(links(), dict(active=True, title="旧城", mode="campaign"))
        with self.db._connect() as db:
            db.execute("UPDATE meta SET value='broken' WHERE key LIKE 'tavern:%' OR key LIKE 'trpg:%'")
        self.assertEqual(links(), empty)

    def test_live_payload_budget(self):
        self.home.engine.get_panel_settings = lambda: dict(companion_profiles={
            c: {} for c in ("gpt", "mang", "hajimi", "dafeiyu")})
        self.db.set_setting("home_guestbook_v1", [
            dict(id=str(i), author="主人", target_cid="", text="茶" * 300, created_at="2027-01-02")
            for i in range(50)])
        with self.db._connect() as db:
            db.executemany("INSERT INTO gift_inventory VALUES (?, 'gpt', '茶', 1, 'shop', ?, 'held', ?)",
                           [(str(i), str(i), "礼" * 1000) for i in range(9)])
        with patch.object(self.home, "sync_live_household"):
            live = self.home.get_home_live()
            self.assertEqual(len(self.home.get_home_hub()["guestbook"]), 50)
        links = live["scene_links"]
        self.assertTrue({"trpg", "media", "gifts", "starpost_unread"} <= links.keys())
        self.assertEqual(len(links["gifts"]), 8)
        self.assertEqual(links["gifts"][0]["gift_id"], "8")
        self.assertEqual(live["guestbook"][-1]["id"], "49")
        self.assertLessEqual(len(json.dumps(live, ensure_ascii=False).encode()), 30_000)

    def test_live_oversized_owner_text(self):
        owner = dict(is_home=True, activity="读" * 20000)
        with patch.object(self.home, "sync_live_household"), patch(
                "core.home_service.OwnerObserverService.get_owner_state", return_value=owner):
            live = self.home.get_home_live()
        self.assertLessEqual(len(json.dumps(live, ensure_ascii=False).encode()), 30_000)
        self.assertTrue(live["owner"]["is_home"])
        self.assertIn("gpt", live["members"])
        self.assertIn("trpg", live["scene_links"])

    def test_theater_identity_limits_and_priority(self):
        now = datetime(2027, 1, 2, 10, tzinfo=timezone.utc)
        states = {c: dict(is_home=True, zone_id="living_room", activity="电影") for c in ("gpt", "星")}
        event = dict(id="arrival", character_id="星", event_type="homecoming", occurred_at=now.isoformat())
        first = self.direct_scene(states, now, recent_event=event)
        self.assertEqual(first["trigger"], "homecoming")
        self.assertEqual(first["actors"], ["gpt", "星"])
        self.assertEqual(self.direct_scene(states, now + timedelta(seconds=89)), first)
        self.assertIsNone(self.direct_scene(states, now + timedelta(seconds=90)))
        states["mang"] = dict(states["星"])
        self.assertIsNone(self.direct_scene(states, now + timedelta(seconds=899)))
        other = self.direct_scene(states, now + timedelta(minutes=15), recent_event=event)
        self.assertEqual(other["trigger"], "screening")
        self.assertIn("mang", other["actors"])
        del states["mang"]
        self.assertIsNone(self.direct_scene(states, now + timedelta(minutes=44)))
        self.assertIsNotNone(self.direct_scene(states, now + timedelta(minutes=45)))
        meta = self.db.get_setting("home_theater_v1")
        meta["daily_count"] = 12
        self.db.set_setting("home_theater_v1", meta)
        self.assertIsNone(self.direct_scene(states, now + timedelta(hours=2)))
        self.assertIsNotNone(self.direct_scene(states, now + timedelta(days=1)))
        self.assertEqual(self.db.get_setting("home_theater_v1")["daily_count"], 1)

    def test_theater_eligibility_and_soup(self):
        now = datetime.now(timezone.utc)
        states = {c: dict(is_home=True, zone_id="kitchen") for c in ("gpt", "mang", "星", "hajimi", "澜", "鱼")}
        states["星"]["is_home"] = False
        states["hajimi"]["door_state"] = "sleeping"
        states["澜"]["door_state"] = "dnd"
        states["鱼"].update(zone_id="bathroom", activity="泡泡澡")
        scene = self.direct_scene(states, now, traces=[dict(kind="hot_soup", zone_id="kitchen", character_id="mang")])
        self.assertEqual(scene["trigger"], "hot_soup")
        self.assertEqual(scene["actors"], ["mang", "gpt"])
        self.assertEqual(scene["lines"][0]["pose"], "cook")
        for line in scene["lines"]:
            self.assertTrue(8 <= len(line["text"]) <= 22)
            self.assertEqual(line["ms"], 3200)
        states["mang"]["is_home"] = False
        solo = self.direct_scene(states, now + timedelta(minutes=15))
        self.assertEqual(solo["actors"], ["gpt"])
        self.assertTrue(all(line["cid"] == "gpt" for line in solo["lines"]))
        states["gpt"]["door_state"] = "sleeping"
        self.assertIsNone(self.direct_scene(states, now + timedelta(minutes=16)))
        quiet = self.direct_scene(states, now, force=True)
        self.assertEqual(quiet["trigger"], "night_whisper")
        self.assertEqual(quiet["actors"], [])

    def test_theater_atomic_poll(self):
        now = datetime.now(timezone.utc)
        states = {c: dict(is_home=True, zone_id="study") for c in ("gpt", "mang")}
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.direct_scene(states, now), range(4)))
        self.assertEqual(len({s["id"] for s in results}), 1)
        self.assertEqual(results[0]["trigger"], "study")
        self.assertEqual(self.db.get_setting("home_theater_v1")["daily_count"], 1)

    def test_session_seating_replay_and_end(self):
        now = datetime(2027, 1, 2, 19, tzinfo=timezone.utc)
        states = {c: dict(is_home=True) for c in "abcdef"}
        states["a"]["busy"] = True
        states["b"]["door_state"] = "dnd"
        states["c"]["is_home"] = False
        with self.db._connect(immediate=True) as db:
            def start():
                return home_session.start_session(
                    db, session_type="supper", participants=["owner", "unknown", *"fedcbaed"],
                    idempotency_key="dinner", now=now, members=states, states=states)

            session = start()["session"]
            self.assertEqual(session["participants"], ["owner", "d", "e"])
            replay = start()
            self.assertTrue(replay["replayed"])
            self.assertEqual(replay["session"], session)
            states["d"]["door_state"] = "sleeping"
            active = home_session.get_active_session(db, now=now, states=states)["active_session"]
            self.assertEqual(active["participants"], ["owner", "e"])
            self.assertGreater(active["revision"], session["revision"])
            self.assertIsNone(home_session.end_session(db, "stale", now=now)["ended_session"])
            ended = home_session.end_session(db, session["id"], now=now)
            self.assertEqual(ended["ended_session"]["id"], session["id"])
            self.assertEqual(ended["end_traces"][0][1], "supper_bowls")
            self.assertEqual(home_session.end_session(db, session["id"], now=now)["end_traces"], [])
            self.assertIsNone(start()["session"])

    def test_co_presence_welcome_and_expiry(self):
        now = datetime(2027, 1, 2, 19, tzinfo=timezone.utc)
        self.home.engine._career_now = lambda _: now
        self.home.set_member_zone("gpt", zone_id="living_room")
        with patch.object(self.home, "sync_live_household"):
            for kind, trace in (("supper", "supper_bowls"), ("study", "open_book")):
                live = self.home.start_co_presence(kind, idempotency_key=kind)
                session = live["active_session"]
                self.assertEqual(live["members"]["gpt"]["zone_id"], session["zone_id"])
                scene = live["mini_theater"]
                self.assertEqual(scene["trigger"], "co_presence")
                self.assertEqual(scene["session_id"], session["id"])
                self.assertEqual(scene["actors"], ["gpt"])
                self.assertEqual({line["cid"] for line in scene["lines"]}, {"gpt"})
                self.assertEqual(self.home.start_co_presence(kind, idempotency_key=kind)["mini_theater"], scene)
                now = datetime.fromisoformat(session["expires_at"])
                expired = self.home.get_home_live()
                self.assertIsNone(expired["active_session"])
                self.assertFalse(expired["owner_actor"]["in_session"])
                self.assertGreater(expired["revision"], live["revision"])
                self.assertIn(trace, [t["kind"] for t in expired["scene_traces"]])
                self.assertEqual(self.home.get_home_live()["scene_traces"], expired["scene_traces"])

    def test_end_requires_current_id(self):
        from core.api.phase2 import Phase2
        api = Phase2(self.home.engine)
        now = datetime.now(timezone.utc)
        states = {"gpt": dict(is_home=True)}
        with self.db._connect(immediate=True) as db:
            active = home_session.start_session(db, session_type="study", members=states,
                                                states=states, now=now)["session"]
            for bad in ("", "   ", None, 1):
                with self.assertRaisesRegex(ValueError, "Missing session_id"):
                    home_session.end_session(db, bad, now=now)
            self.assertEqual(home_session.end_session(db, "old", now=now),
                             dict(ended_session=None, end_traces=[]))
            self.assertEqual(home_session.read_meta(db, home_session.KEY)["active"], active)
        for body in ({}, {"session_id": ""}, {"session_id": 1}):
            self.assertEqual(api.route("POST", ["home", "session", "end"], "", body)[0], 400)

    def test_invalid_group_and_replaced_replay(self):
        now = datetime.now(timezone.utc)
        states = {"gpt": dict(is_home=True), "mang": dict(is_home=True, busy=True)}
        with self.db._connect(immediate=True) as db:
            def start(kind, group=None, key=""):
                return home_session.start_session(db, session_type=kind, participants=group,
                    members=states, states=states, now=now, idempotency_key=key)
            first = start("study", key="first")["session"]
            self.assertEqual(first["object_id"], "study_desk")
            for group in ([], ["owner", "unknown", "mang"]):
                with self.assertRaisesRegex(ValueError, "当前没有可参与"):
                    start("watch", group)
                self.assertEqual(home_session.read_meta(db, home_session.KEY)["active"], first)
            second = start("supper")["session"]
            self.assertEqual(second["object_id"], "kitchen_island")
            self.assertEqual(start("study", key="first"), dict(replayed=True, stale=True, session=None,
                                                               ended_session=None, end_traces=[]))
            self.assertEqual(home_session.read_meta(db, home_session.KEY)["active"], second)

    def test_sleep_and_dnd_override_manual_invite(self):
        self.home.engine.tz_name = "UTC"
        for door in ("sleeping", "dnd"):
            self.home.set_member_zone("gpt", door_state="open")
            with self.db._connect() as db:
                stamp = db.execute("SELECT value FROM meta WHERE key='home_manual:gpt'").fetchone()[0]
            self.home._save_transition([], "gpt", True, "private", "bedroom:gpt", "休息", door,
                                       None, None, live_at=datetime.fromisoformat(stamp)+timedelta(minutes=1))
            with self.db._connect() as db:
                self.assertIsNone(db.execute("SELECT value FROM meta WHERE key='home_manual:gpt'").fetchone())
                self.assertEqual(self.home._house(db)[0]["gpt"]["door_state"], door)
            with self.assertRaisesRegex(ValueError, "暂不打扰"):
                self.home.set_member_zone("gpt", zone_id="study")
            with patch.object(self.home, "sync_live_household"), self.assertRaisesRegex(ValueError, "没有可参与"):
                self.home.start_co_presence("watch")

    def test_quick_chat_uses_session(self):
        self.home.set_member_zone("gpt")
        with patch.object(self.home, "sync_live_household"):
            self.home.start_co_presence("study")
        llm = AsyncMock(return_value="好呀")
        reply = asyncio.run(self.home.quick_chat("gpt", "在哪", llm_fn=llm))
        self.assertEqual(reply["zone_id"], "study")
        self.assertIn("陪主人在二层书房书桌安静自习", llm.call_args.args[0])

    def test_busy_and_departed_theater_actors(self):
        now = datetime.now(timezone.utc)
        states = {c: dict(is_home=True, zone_id="study") for c in ("gpt", "mang")}
        states["mang"]["busy"] = True
        session = dict(id="one", participants=["owner", "gpt", "mang"], session_type="study", zone_id="study")
        scene = self.direct_scene(states, now, session=session, welcome=True)
        self.assertEqual(scene["actors"], ["gpt"])
        session["participants"].remove("gpt")
        self.assertIsNone(self.direct_scene(states, now, session=session))
        states["gpt"]["busy"] = True
        self.assertEqual(self.direct_scene(states, now, force=True)["actors"], [])

    def test_expired_trace_remaining_lifetime(self):
        now = datetime.now(timezone.utc)
        self.home.engine._career_now = lambda _: now
        self.home.set_member_zone("gpt")
        with patch.object(self.home, "sync_live_household"):
            for delay in (26, 12):
                live = self.home.start_co_presence("game")
                expiry = datetime.fromisoformat(live["active_session"]["expires_at"])
                now = expiry + timedelta(minutes=delay)
                traces = self.home.get_home_live()["scene_traces"]
                if delay == 26:
                    self.assertEqual(traces, [])
                else:
                    self.assertEqual(len(traces), 1)
                    self.assertEqual(datetime.fromisoformat(traces[0]["created_at"]), expiry)
                    self.assertEqual(datetime.fromisoformat(traces[0]["expires_at"]), expiry+timedelta(minutes=25))

    def test_owner_actor(self):
        self.assertFalse(_owner_actor({"is_home": False}, None)["visible"])
        for owner, pose in (({}, "idle"), (dict(activity="午休"), "sleep"),
                            (dict(activity="写代码"), "computer"),
                            (dict(presence_live=dict(active=True)), "computer")):
            self.assertEqual(_owner_actor(owner, None)["pose"], pose)
        for kind, zone, pose in [("study", "study", "study"), ("watch", "living_room", "sit"),
                                 ("game", "bedroom:owner", "computer"), ("supper", "kitchen", "sit")]:
            actor = _owner_actor(dict(activity="睡觉"), dict(home_session.SESSION_SPECS[kind], session_type=kind))
            self.assertTrue(actor["in_session"])
            self.assertEqual((actor["zone_id"], actor["pose"]), (zone, pose))

    def test_autonomy_priority_and_offline_reset(self):
        now = datetime(2027, 1, 2, 19, tzinfo=timezone.utc)
        fallback = ("entryway", "open", "整理便签")
        vitals = dict(fullness=10, health_sick=True)
        with self.db._connect(immediate=True) as db:
            def choose(**flags):
                return home_autonomy.choose_home_activity(
                    db, "gpt", now=now, fallback=fallback, vitals=vitals, **flags)

            for flags in (dict(busy=True), dict(together=True), dict(is_home=False)):
                self.assertEqual(choose(**flags), fallback)
            self.assertEqual(choose()[0], "bedroom:gpt")
            vitals["health_sick"] = False
            self.assertEqual(choose()[0], "kitchen")
            self.assertEqual(choose(mood="low")[0], "bedroom:gpt")
            vitals["fullness"] = 90
            now += timedelta(days=7)
            self.assertEqual(choose(), fallback)
            state = home_session.read_meta(db, home_autonomy.KEY)["gpt"]
            self.assertEqual(state["wash_at"], now.timestamp())
            self.assertEqual(state["fun_at"], now.timestamp())
            self.assertEqual(vitals, dict(fullness=90, health_sick=False))

    def test_live_route_and_trigger(self):
        from core.api.phase2 import Phase2
        api = Phase2(self.home.engine)
        with patch.object(api.home, "sync_live_household") as sync, patch(
                "core.home_lifestyle.ensure_starter_furniture", side_effect=AssertionError):
            status, live = api.route("GET", ["home", "live"], "", {})
            self.assertEqual(status, 200)
            self.assertEqual(set(live), set("owner light members public_zones bedrooms owner_bedroom "
                                           "companion_vitals scene_traces guestbook mini_theater timeline "
                                           "schema_version revision server_time owner_actor active_session "
                                           "scene_links scene_links_rev home_theme".split()))
            self.assertTrue({"real_game", "away_places", "starpost_unread"} <= live["scene_links"].keys())
            self.assertNotIn("items", live["public_zones"]["study"])
            self.assertIsNone(live["active_session"])
            sync.assert_called_once()
            api.home.set_member_zone("gpt", zone_id="study", activity="阅读")
            with patch.object(api.home, "_vitals", return_value=dict(fullness=41, mood="高兴")):
                changed = api.home.get_home_live()
            self.assertEqual(changed["members"]["gpt"]["zone_id"], "study")
            self.assertEqual(changed["companion_vitals"]["gpt"]["fullness"], 41)
            status, result = api.route("POST", ["home", "theater", "trigger"], "", {"character_id": "gpt"})
            self.assertEqual(status, 200)
            scene = result["mini_theater"]
            self.assertEqual(scene["zone_id"], "study")
            with patch("core.home_service._record", side_effect=RuntimeError), self.assertRaises(RuntimeError):
                api.home.trigger_mini_theater()
            live = api.home.get_home_live()
            self.assertEqual(live["mini_theater"], scene)
            self.assertEqual(live["timeline"][0]["id"], scene["id"])
            sync.assert_called_once()
        self.assertEqual(self.hub()["mini_theater"], scene)
