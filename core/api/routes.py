"""One entry per HTTP method and path template. OPTIONS is implicit."""
import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable

from .. import bili_mode, bookstores, local_books, music_live, post_friends, qq_inbox
from . import places

MIB = 1024 * 1024
DEFAULT_LIMIT = 14 * MIB


@dataclass(frozen=True)
class Route:
    domain: str
    endpoint: str | Callable  # v1 method on the server handler, or v2 callable
    limit: int = DEFAULT_LIMIT
    access: str = "default"
    body: str = "auto"  # legacy JSON, explicit application/json, or JSON/binary photo


ROUTES = {}
_TEMPLATES = {}


def register(domain, methods, paths, endpoint, *, limit=DEFAULT_LIMIT, access="default", body="auto"):
    route = Route(domain, endpoint, limit, access, body)
    for path in paths.split():
        if "{" in path:
            pattern = "/".join("[^/]+" if part.startswith("{") else re.escape(part)
                               for part in path.split("/"))
            _TEMPLATES[path] = re.compile(pattern)
        for method in methods.split():
            if (method, path) in ROUTES:
                raise ValueError(f"Duplicate route: {method} {path}")
            ROUTES[method, path] = route


def resolve(method, path):
    # These resource handlers historically split path.strip("/") into segments.
    if path.startswith(("/api/v2/places/", "/api/v2/home/", "/api/v2/wishes/", "/api/v2/routes/",
                        "/api/v2/map/", "/api/v2/owner/", "/api/v2/onboarding/", "/api/v2/today/")):
        path = path.rstrip("/")
    if (method, path) in ROUTES:
        return ROUTES[method, path]
    for template, pattern in _TEMPLATES.items():
        if pattern.fullmatch(path):
            return ROUTES.get((method, template))
    return None


# state
register("state", "GET", "/healthz", "_get_healthz")
register("state", "GET", "/state", "_get_state")
register("state", "POST", "/owner_state/observe", "_post_owner_state_observe", access="local")
register("state", "POST", "/backup", "_post_backup")
register("state", "POST", "/memory/record", "_post_memory_record")
register("state", "GET", "/api/v2/health/diagnose", places.health)
register("state", "GET", "/api/v2/presence/state /api/v2/presence/probe /api/v2/presence/couse/state", places.presence, access="private")
register("state", "POST", "/api/v2/presence/action", places.presence, limit=8192)
register("state", "POST", "/api/v2/presence/couse/action", places.presence, limit=1024 * 1024)
register("state", "POST", "/api/v2/presence/couse/decide", places.presence, limit=32768, access="local")
register("state", "POST", "/api/v2/presence/couse/complete", places.presence, limit=4096, access="local")
register("state", "GET POST", "/api/v2/owner/state", places.phase3)
register("state", "POST", "/api/v2/digital", places.digital)
register("state", "GET", "/api/v2/voice/stt/state", places.voice)
register("state", "POST", "/api/v2/voice/stt/action", places.voice, body="json", limit=6 * 1024 * 1024)
register("state", "GET", "/api/v2/voice/state /api/v2/voice/audio/{clip_id}", places.voice)
register("state", "POST", "/api/v2/voice/action", places.voice, body="json", limit=65536)
register("state", "GET", "/api/v2/real-game/state", places.real_game)
register("state", "POST", "/api/v2/real-game/action", places.real_game, body="json", limit=16384)
register("state", "POST", "/api/v2/real-game/buckshot/decide /api/v2/real-game/buckshot/event",
         places.real_game, access="local", body="json", limit=16384)

# settings
register("settings", "GET", "/settings", "_get_settings")
register("settings", "POST", "/settings", "_post_settings")
register("settings", "GET", "/api/v2/api-center/state", places.api_center, access="private")
register("settings", "POST", "/api/v2/api-center/action", places.api_center, limit=131072)
register("settings", "POST", "/api/v2/onboarding/complete", places.phase3)
register("settings", "GET POST", "/api/v2/phone/autonomy /api/v2/pc/autonomy", places.phone)

# plans
register("plans", "GET", "/plan/status", "_get_plan_status")
register("plans", "GET", "/owner_schedule", "_get_owner_schedule")
register("plans", "GET", "/travel/resolve", "_get_travel_resolve")
register("plans", "GET", "/transports", "_get_transports")
register("plans", "GET", "/week/summary", "_get_week_summary")
register("plans", "GET", "/map", "_get_map")
register("plans", "POST", "/travel/start", "_post_travel_start")
register("plans", "POST", "/v240/place/sync-to-map", "_post_v240_place_sync_to_map")
register("plans", "POST", "/festivals", "_post_festivals")
register("plans", "POST", "/owner_schedule", "_post_owner_schedule")
register("plans", "POST", "/transports", "_post_transports")
register("plans", "POST", "/map/auto_import", "_post_map_auto_import")
register("plans", "POST", "/map/poi", "_post_map_poi")
register("plans", "POST", "/map/poi/delete", "_post_map_poi_delete")
register("plans", "POST", "/week/summary", "_post_week_summary")
register("plans", "POST", "/plan/generate /plan/start", "_post_plan")
register("plans", "POST", "/plan/unexpected_event", "_post_plan_unexpected_event")
register("plans", "POST", "/plan/reject", "_post_plan_reject")
register("plans", "POST", "/schedule/adjust", "_post_schedule_adjust")
register("plans", "POST", "/map/save", "_post_map_save")
register("plans", "POST", "/weather/refresh", "_post_weather_refresh")
register("plans", "GET", "/api/v2/today /api/v2/places/{id}/timeline", places.phase2)
register("plans", "POST", "/api/v2/routes/homebound", places.phase2)
register("plans", "GET", "/api/v2/map/client-config", places.phase3)
register("plans", "POST", "/api/v2/map/reverse-geocode", places.phase3)
register("plans", "GET POST", "/api/v2/places", places.places, body="json")
register("plans", "GET PATCH DELETE", "/api/v2/places/{id}", places.places, body="json")
register("plans", "GET", "/api/v2/phone/commute", places.phone)
register("plans", "POST", "/api/v2/trip-desk", places.trip_desk)

# economy
register("economy", "GET", "/career", "_get_career")
register("economy", "GET", "/economy", "_get_economy")
register("economy", "POST", "/career/autonomy_tick", "_post_career_autonomy_tick")
register("economy", "POST", "/career/job", "_post_career_job")
register("economy", "POST", "/career/apply", "_post_career_apply")
register("economy", "POST", "/career/gig", "_post_career_gig")
register("economy", "POST", "/career/settle_week", "_post_career_settle_week")
register("economy", "POST", "/career/dream", "_post_career_dream")
register("economy", "POST", "/career/imagine", "_post_career_imagine")
register("economy", "POST", "/bank/borrow /bank/repay", "_post_bank")
register("economy", "POST", "/v240/wardrobe/acquire", "_post_v240_wardrobe_acquire")
register("economy", "POST", "/economy", "_post_economy")
register("economy", "POST", "/gifts/deliver", "_post_gifts_deliver")
register("economy", "GET POST", "/api/v2/phone/takeout /api/v2/phone/market /api/v2/pc/store /api/v2/pc/stocks",
         places.phone)
register("economy", "GET", "/api/v2/phone/market/image", places.market_image)

# media
register("media", "GET", "/media", "_get_media", access="image")
register("media", "GET", "/comics", "_get_comics")
register("media", "GET", "/comics/image", "_get_comics_image", access="image")
register("media", "POST", "/v240/wardrobe/ootd", "_post_v240_wardrobe_ootd")
register("media", "POST", "/comics", "_post_comics")
register("media", "POST", "/media/ensure", "_post_media_ensure")
register("media", "POST", "/api/v2/album", places.album)
register("media", "GET", "/api/v2/draw/state", places.draw, access="private")
register("media", "POST", "/api/v2/draw/action", places.draw, limit=16384)
register("media", "GET", "/api/v2/stickers/state /api/v2/stickers/image", places.stickers)
register("media", "POST", "/api/v2/stickers/action", places.stickers)
register("media", "GET POST", "/api/v2/phone/wallpaper /api/v2/pc/wallpaper", places.wallpaper)
register("media", "GET POST", "/api/v2/phone/novel /api/v2/phone/memo /api/v2/phone/music /api/v2/phone/douyin",
         places.phone)
register("media", "GET", "/api/v2/phone/music/audio", places.music_audio, access="local")
register("media", "GET", "/api/v2/open-read/state", places.open_reader, access="private", limit=32768)
register("media", "POST", "/api/v2/open-read/action", places.open_reader, limit=32768)
register("media", "GET", "/api/v2/open-read/edge-extension.zip", places.open_reader, access="extension", limit=32768)
register("media", "POST", "/api/v2/open-read/edge-share", places.open_reader, access="pair", limit=65536)
register("media", "POST", "/api/v2/bookstores", bookstores.handle, access="panel", limit=8192)
register("media", "POST", "/api/v2/local-books", local_books.handle, access="panel", limit=5700000)
register("media", "POST", "/api/v2/bili-mode", bili_mode.handle, access="same-origin", limit=512)
register("media", "POST", "/api/v2/phone/music/live", music_live.live_request, access="panel", limit=8192)
register("media", "POST", "/api/v2/today/photo /api/v2/places/{id}/capture-streetview", places.phase3)
register("media", "POST", "/api/v2/places/{id}/scene-prompt", places.phase2)
register("media", "GET POST", "/api/v2/places/{id}/photos", places.places, body="photo")
register("media", "GET DELETE", "/api/v2/places/{id}/photos/{photo}", places.places)

# social
register("social", "GET", "/tavern /trpg", "_get_table")
register("social", "GET", "/tavern/avatar/{name}", "_get_avatar", access="image")
register("social", "GET", "/tea_house/status", "_get_tea_house_status")
register("social", "GET", "/starpost/board", "_get_starpost_board")
register("social", "POST", "/tavern /trpg", "_post_table", limit=7 * MIB)
register("social", "POST", "/v240/home/furniture", "_post_v240_home_furniture")
register("social", "POST", "/tea_house/claim", "_post_tea_house_claim")
register("social", "POST", "/tea_house/release", "_post_tea_house_release")
register("social", "POST", "/meetup/precheck", "_post_meetup_precheck")
register("social", "POST", "/starpost/board", "_post_starpost_board")
register("social", "GET", "/api/v2/home/hub", places.phase2)
register("social", "GET", "/api/v2/home/live", places.phase2)
register("social", "POST", "/api/v2/home/theme", places.phase2)
register("social", "POST", "/api/v2/home/session/start", places.phase2)
register("social", "POST", "/api/v2/home/session/end", places.phase2)
register("social", "POST", "/api/v2/home/theater/trigger", places.phase2)
register("social", "POST", "/api/v2/home/quick-chat",
         lambda handler, app, data, reply: handler._post_home_quick_chat(handler.parsed, data))
register("social", "POST", "/api/v2/home/zone /api/v2/home/guestbook /api/v2/home/homecoming /api/v2/home/items", places.phase2)
register("social", "DELETE", "/api/v2/home/items/{id}", places.phase2)
register("social", "GET POST", "/api/v2/wishes", places.phase2)
register("social", "PATCH DELETE", "/api/v2/wishes/{id}", places.phase2)
register("social", "GET POST", "/api/v2/pc/lobby", places.phone)
register("social", "GET POST", "/api/v2/tv/wallpaper", places.wallpaper)
register("social", "GET", "/api/v2/tv/state", places.tv)
register("social", "POST", "/api/v2/tv/action", places.tv, limit=512 * 1024)
register("social", "POST", "/api/v2/starpost-status", places.starpost_status)
register("social", "POST", "/api/v2/post-friends", post_friends.handle, access="same-origin", limit=512)
register("social", "POST", "/api/v2/real-qq", qq_inbox.handle, access="panel", limit=512)

# creator
register("creator", "POST", "/api/v2/materials", places.materials)
register("creator", "GET", "/api/v2/creator/state", places.creator, access="private", limit=0)
register("creator", "POST", "/api/v2/creator/action", places.creator, limit=56 * MIB)
register("creator", "GET", "/api/v2/creator/asset", places.creator, limit=0)
register("creator", "GET", "/api/v2/creator/export.zip", places.creator, access="export", limit=0)

ROUTE_DOMAINS = dict(Counter(route.domain for route in ROUTES.values()))
