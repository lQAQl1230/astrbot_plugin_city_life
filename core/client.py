"""Unified gateway allowing AstrBot plugin or Coopanion to talk to embedded or HTTP engine."""

from __future__ import annotations

import asyncio
import os
import tempfile
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import stickers, voice_hub
from .engine import CityLifeEngine
from .owner_observer import observation_fields


class EngineGateway:
    """Routes state, schedule, memory, and tea-house operations to local or remote engine."""

    def __init__(self, engine: CityLifeEngine | None = None, remote_url: str = "") -> None:
        self.engine = engine
        self.remote_url = remote_url.rstrip("/")
        self._reports: set[asyncio.Task] = set()

    @property
    def is_remote(self) -> bool:
        return self.engine is None and bool(self.remote_url)

    def _http_get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        req = urllib.request.Request(f"{self.remote_url}{path}{qs}", method="GET")
        with urllib.request.urlopen(req, timeout=1.5 if path in ("/state", "/api/v2/stickers/state") else 10) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def _http_post(self, path: str, payload: dict[str, Any], *, timeout=20) -> dict[str, Any]:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.remote_url}{path}",
            data=raw,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def trpg_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.engine is not None:
            from .server import trpg_action
            return dict(ok=True, **trpg_action(self.engine, payload))
        return self._http_post("/trpg", payload, timeout=30)

    def tavern_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        # The AstrBot author tool supplies its configured pet ID as author_id.
        if (payload.get("action") in ("create_pet_card", "update_pet_card")
                and "character_id" not in payload and "author_id" in payload):
            payload = dict(payload, character_id=payload["author_id"])
        if self.engine is not None:
            from .server import tavern_action
            return dict(ok=True, **tavern_action(self.engine, payload))
        return self._http_post("/tavern", payload, timeout=6)

    def observe_owner_state(self, *, is_home=None, location=None, activity=None, mood=None) -> dict:
        fields = dict(is_home=is_home, location=location, activity=activity, mood=mood)
        payload = observation_fields({k: v for k, v in fields.items() if v is not None})
        try:
            return self._http_post("/owner_state/observe", payload, timeout=3)
        except urllib.error.HTTPError as exc:
            if exc.code != 403:
                raise
            with exc:
                result = json.load(exc)
            if result == {"ok": False, "updated": False, "error": "owner_observation_disabled"}:
                return result
            raise

    def report_owner_message(self, text: dict | str) -> None:
        if not self.is_remote:
            return
        fields = observation_fields({"text": text} if isinstance(text, str) else text)
        if not fields:
            return

        async def send():
            try:
                await asyncio.to_thread(self.observe_owner_state, **fields)
            except Exception:
                pass  # Best effort only. Never log private messages.

        task = asyncio.create_task(send())
        self._reports.add(task)
        task.add_done_callback(self._reports.discard)

    async def _life_action(
        self, path: str, character_id: str, action: str, payload: dict[str, Any],
        autonomous: bool,
    ) -> dict[str, Any]:
        if self.engine is not None:
            def execute() -> dict[str, Any]:
                result = self.engine.execute_life_action(
                    character_id, action, payload, autonomous=autonomous,
                )
                return {"ok": True, **result, **self.engine.get_career_panel_state(character_id)}

            return await asyncio.to_thread(execute)
        return await asyncio.to_thread(self._http_post, path, {
            **payload, "character_id": character_id, "autonomous": autonomous,
        })

    async def bank_action(
        self, character_id: str, action: str, amount: float, *, autonomous: bool = False,
    ) -> dict[str, Any]:
        """借款或还款。"""
        if action not in {"borrow", "repay"}:
            raise ValueError("未知银行操作")
        return await self._life_action(
            f"/bank/{action}", character_id, f"{action}_bank", {"amount": amount}, autonomous,
        )

    async def career_action(
        self, character_id: str, action: str, payload: dict[str, Any], *,
        autonomous: bool = False,
    ) -> dict[str, Any]:
        """面试、兼职或管理梦想。"""
        if action == "dream" and payload.get("action") in {"switch", "custom", "practice", "attempt"}:
            operation = f"{payload['action']}_dream"
        elif action in {"apply", "gig"}:
            operation = "apply_job" if action == "apply" else "part_time_gig"
        else:
            raise ValueError("未知职业操作")
        return await self._life_action(
            f"/career/{action}", character_id, operation, payload, autonomous,
        )

    async def travel_action(
        self, character_id: str, destination_name: str, mode: str,
        companions: list[str] | None = None, visit_days: int = 2, allow_debt: bool = False,
        *, autonomous: bool = False,
    ) -> dict[str, Any]:
        """按目的地名称查询路线并购票。"""
        return await self._life_action("/travel/start", character_id, "start_travel", {
            "destination_name": destination_name, "mode": mode, "companions": companions,
            "visit_days": visit_days, "allow_debt": allow_debt,
        }, autonomous)

    async def get_state(self, character_id: str) -> dict[str, Any]:
        if self.engine is not None:
            return await asyncio.to_thread(
                self.engine.get_structured_widget_state, character_id
            )
        return await asyncio.to_thread(
            self._http_get, "/state", {"character_id": character_id}
        )

    async def trigger_unexpected_event(
        self, character_id: str, force: bool = True,
    ) -> dict[str, Any]:
        """从本地或远程引擎触发当天的突发事件。"""
        if self.engine is not None:
            result = await self.engine.trigger_unexpected_event(character_id, force=force)
            return {"ok": True, **result}
        return await asyncio.to_thread(self._http_post, "/plan/unexpected_event", {
            "character_id": character_id, "force": force,
        })

    async def adjust_schedule(
        self, character_id: str, poi_name: str, new_activity: str
    ) -> dict[str, Any]:
        if self.engine is not None:
            ok, msg, detail = await asyncio.to_thread(
                self.engine.adjust_today_from_chat,
                character_id,
                poi_name,
                new_activity,
            )
            return {"ok": ok, "message": msg, "detail": detail}
        return await asyncio.to_thread(
            self._http_post,
            "/schedule/adjust",
            {
                "character_id": character_id,
                "poi_name": poi_name,
                "new_activity": new_activity,
            },
        )

    async def record_memory(
        self,
        character_id: str,
        category: str,
        event_type: str,
        summary: str,
        poi_id: str = "",
        dedup_key: str = "",
    ) -> dict[str, Any]:
        if self.engine is not None:
            ok, info = await asyncio.to_thread(
                self.engine.memory.record_long_term_memory,
                character_id,
                category,
                event_type,
                summary,
                poi_id,
                dedup_key,
            )
            return {"ok": ok, "message": info}
        return await asyncio.to_thread(
            self._http_post,
            "/memory/record",
            {
                "character_id": character_id,
                "category": category,
                "event_type": event_type,
                "summary": summary,
                "poi_id": poi_id,
                "dedup_key": dedup_key,
            },
        )

    async def claim_tea_house_slot(
        self, group_id: str, character_id: str, slot_key: str, content: str
    ) -> dict[str, Any]:
        if self.engine is not None:
            allowed, reason, info = await asyncio.to_thread(
                self.engine.tea_house.acquire_post_slot,
                group_id,
                character_id,
                slot_key,
                content,
            )
            return {"ok": True, "allowed": allowed, "reason": reason, "info": info}
        return await asyncio.to_thread(
            self._http_post,
            "/tea_house/claim",
            {
                "group_id": group_id,
                "character_id": character_id,
                "slot_key": slot_key,
                "content": content,
            },
        )

    async def get_tea_house_status(self, group_id: str) -> dict[str, Any]:
        if self.engine is not None:
            return {
                "ok": True,
                "status": await asyncio.to_thread(self.engine.tea_house.status, group_id),
            }
        return await asyncio.to_thread(
            self._http_get, "/tea_house/status", {"group_id": group_id}
        )

    async def release_tea_house_slot(self, group_id: str, slot_key: str) -> dict[str, Any]:
        if self.engine is not None:
            released = await asyncio.to_thread(
                self.engine.tea_house.release_post_slot, group_id, slot_key
            )
            return {"ok": released, "released": released}
        return await asyncio.to_thread(
            self._http_post,
            "/tea_house/release",
            {"group_id": group_id, "slot_key": slot_key},
        )


    async def deliver_gift(self, character_id: str, gift_id: str) -> dict[str, Any]:
        if self.engine is not None:
            gift = await asyncio.to_thread(self.engine.deliver_gift, character_id, gift_id)
            return {"ok": True, "gift": gift}
        return await asyncio.to_thread(self._http_post, "/gifts/deliver", {"character_id": character_id, "gift_id": gift_id})

    def _v2_post(self, path: str, payload: dict[str, Any], *, timeout: int = 15) -> dict[str, Any]:
        sid = getattr(self, "_cached_server_id", "")
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for attempt in range(2):
            if not sid or attempt == 1:
                diag = self._http_get("/api/v2/health/diagnose")
                sid = str((diag.get("data") or {}).get("server_id") or "")
                self._cached_server_id = sid
            req = urllib.request.Request(
                f"{self.remote_url}{path}",
                data=raw,
                method="POST",
                headers={"Content-Type": "application/json", "X-CityLife-Server-Id": sid},
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as exc:
                if exc.code == 409 and attempt == 0:
                    continue
                raise
        raise RuntimeError("v2 server identity mismatch")

    def voice_action(self, data):
        if self.engine is not None:
            result = voice_hub.handle_action(self.engine, data)
            if data["action"] == "pet_control":
                return None
            return voice_hub.read_audio(self.engine, result["id"])[0]
        if voice_hub.legacy_detected():
            state = self._http_get("/api/v2/voice/state").get("data", {})
            if not state.get("takeover_legacy_voice_switch"):
                raise voice_hub.VoiceError("旧语音插件正在接管")
        result = self._v2_post("/api/v2/voice/action", data, timeout=210)["data"]
        if data["action"] == "pet_control":
            return None
        clip = result["id"]
        if len(clip) != 32 or any(c not in "0123456789abcdef" for c in clip):
            raise ValueError("invalid clip")
        with urllib.request.urlopen(f"{self.remote_url}/api/v2/voice/audio/{clip}", timeout=15) as res:
            raw = res.read(voice_hub.MAX_BYTES + 1)
            if not raw or len(raw) > voice_hub.MAX_BYTES or res.headers.get_content_type() not in ("audio/mpeg", "audio/wav"):
                raise ValueError("invalid audio")
            return raw

    def sticker_state(self, character_id: str) -> dict[str, Any]:
        if self.engine is not None:
            return stickers.get_state(self.engine, character_id)
        res = self._http_get("/api/v2/stickers/state", {"character_id": character_id})
        return res.get("data") or {}

    def sticker_file_path(self, character_id: str, sticker_id: str, cache_dir: Path | None = None) -> Path:
        if self.engine is not None:
            path, _ = stickers.get_sticker_file(self.engine, character_id, sticker_id)
            return path
        qs = urllib.parse.urlencode({"character_id": character_id, "id": sticker_id})
        req = urllib.request.Request(f"{self.remote_url}/api/v2/stickers/image?{qs}", method="GET")
        with urllib.request.urlopen(req, timeout=15) as resp:
            mime = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if not mime.startswith("image/") or not mime[6:]:
                raise ValueError("invalid sticker MIME")
            limit = 12 * 1024 * 1024
            raw = resp.read(limit + 1)
            size = resp.headers.get("Content-Length")
            if not raw or len(raw) > limit or (size is not None and int(size) != len(raw)):
                raise ValueError("invalid sticker size")
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(mime, ".png")
        dest_dir = cache_dir if cache_dir is not None else Path.cwd() / "sticker_cache"
        dest_dir.mkdir(parents=True, exist_ok=True)
        safe_cid = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in character_id)
        safe_sid = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in sticker_id)
        dest = dest_dir / f"{safe_cid}_{safe_sid}{ext}"
        tmp = tempfile.NamedTemporaryFile(dir=dest_dir, delete=False)
        try:
            with tmp:
                tmp.write(raw)
            os.replace(tmp.name, dest)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        return dest

    def sticker_mark_used(self, character_id: str, sticker_id: str) -> None:
        if self.engine is not None:
            stickers.mark_used(self.engine, character_id, sticker_id)
            return
        self._v2_post("/api/v2/stickers/action", {
            "character_id": character_id, "action": "mark_used", "id": sticker_id,
        })

    def sticker_collect_real(self, character_id: str, caption: str, raw: bytes) -> bool:
        import base64
        if self.engine is not None:
            return bool(stickers.collect_real(self.engine, character_id, caption, raw))
        res = self._v2_post("/api/v2/stickers/action", {
            "character_id": character_id,
            "action": "collect_real",
            "caption": caption[:240],
            "data": base64.b64encode(raw).decode("ascii"),
        })
        return bool((res.get("data") or {}).get("accepted"))

    async def resolve_block_photo(
        self,
        character_id: str,
        date_str: str,
        block: dict[str, Any],
        weather_summary: str = "",
        *,
        allow_render: bool = True,
        cache_dir: Path | None = None,
    ) -> Path | None:
        """Resolve rendered or fallback photo for a life block across embedded/remote modes."""
        if self.engine is not None:
            return await asyncio.to_thread(
                self.engine.comfy.ensure_block_image,
                character_id,
                date_str,
                block,
                weather_summary,
                settings=self.engine.get_panel_settings(),
                allow_render=allow_render,
            )
        res = await asyncio.to_thread(
            self._http_post,
            "/media/ensure",
            {
                "character_id": character_id,
                "date": date_str,
                "block": block,
                "weather_summary": weather_summary,
                "allow_render": allow_render,
            },
        )
        local_raw = str(res.get("local_path") or "").strip()
        if local_raw:
            local_p = Path(local_raw)
            if local_p.is_file():
                return local_p
        rel_url = str(res.get("image_url") or "").strip()
        if rel_url and cache_dir is not None:
            def _download() -> Path | None:
                req = urllib.request.Request(f"{self.remote_url}{rel_url}", method="GET")
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read()
                cache_dir.mkdir(parents=True, exist_ok=True)
                bid = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(block.get("block_id") or "photo"))
                dest = cache_dir / f"{character_id}_{date_str}_{bid}.png"
                dest.write_bytes(raw)
                return dest
            return await asyncio.to_thread(_download)
        return None
