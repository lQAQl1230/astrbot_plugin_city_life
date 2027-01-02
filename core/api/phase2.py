"""Phase 2 routes run only after the common private v2 request checks."""
import sqlite3
from urllib.parse import parse_qs, urlparse

from ..home_service import HomeService
from ..models import now_in_tz
from ..wish_service import WishService


class Phase2:
    def __init__(self, engine):
        self.engine = engine
        self.home = HomeService(engine)
        self.wishes = WishService(engine.storage)

    def today(self, cid):
        engine = self.engine
        weather = engine.storage.load_weather(now_in_tz(engine.tz_name).date().isoformat())
        story = "天气还没更新，出门前再看一眼窗外。"
        if weather:
            story = weather.condition + ("，留在窗边听雨吧。" if weather.severity == "rain" else
                                         "，回家一起吃点热的吧。")
        hub = self.home.get_home_hub()
        cid = cid or next(iter(hub["light"]["waiting_for"]), next(iter(hub["members"])))
        return dict(weather=story, home_hub=hub, wishes=self.wishes.list_wishes(status="active"),
                    homebound=self.home.plan_homebound_route(cid), timeline=self.home.list_recent_events(5),
                    render=dict(engine.comfy.last_render, enabled=engine.is_comfy_enabled()))

    def route(self, method, parts, path, data):
        try:
            query = dict((k, v[0]) for k, v in parse_qs(urlparse(path).query).items())
            return self._dispatch(method, parts, query, data)
        except KeyError:
            return 404, "Resource not found"
        except (TypeError, ValueError, OverflowError, sqlite3.ProgrammingError):
            return 400, "Invalid request"

    def _dispatch(self, method, parts, query, data):
        if parts == ["today"] and method == "GET":
            return 200, self.today(query.get("character_id"))
        if parts == ["home", "hub"] and method == "GET":
            return 200, self.home.get_home_hub()
        if parts == ["home", "live"] and method == "GET":
            return 200, self.home.get_home_live()
        if parts == ["home", "theme"] and method == "POST":
            return 200, self.home.set_home_theme(data.get("theme", ""))
        if parts == ["home", "session", "start"] and method == "POST":
            return 200, self.home.start_co_presence(**data)
        if parts == ["home", "session", "end"] and method == "POST":
            if not isinstance(data.get("session_id"), str) or not data["session_id"].strip():
                return 400, "Missing session_id"
            return 200, self.home.end_co_presence(**data)
        if parts == ["home", "theater", "trigger"] and method == "POST":
            return 200, self.home.trigger_mini_theater(data.get("character_id", ""))
        if parts == ["wishes"]:
            if method == "GET":
                return 200, self.wishes.list_wishes(query.get("character_id"), query.get("status"))
            if method == "POST":
                return 201, self.wishes.create_wish(**data)
        if len(parts) == 2 and parts[0] == "wishes":
            if method == "PATCH":
                return 200, self.wishes.update_wish(parts[1], **data)
            if method == "DELETE":
                return 200, self.wishes.delete_wish(parts[1])
        if len(parts) == 3 and parts[0] == "places":
            if parts[2] == "timeline" and method == "GET":
                return 200, self.home.list_place_timeline(parts[1], query.get("limit", 30))
            if parts[2] == "scene-prompt" and method == "POST":
                return 200, self.engine.scenes.get_scene_prompt(parts[1], **data)
        if len(parts) == 3 and parts[:2] == ["home", "items"] and method == "DELETE":
            return 200, self.home.delete_home_item(parts[2])
        if method == "POST":
            actions = {"home/guestbook": self.home.add_guestbook_note,
                       "home/zone": self.home.set_member_zone, "home/homecoming": self.home.record_homecoming,
                       "home/items": self.home.add_home_item, "routes/homebound": self.home.plan_homebound_route}
            action = actions.get("/".join(parts))
            if action:
                return (201 if parts == ["home", "items"] else 200), action(**data)
        return 404, "Unknown v2 route"
