"""AstrBot plugin shell for City Life Engine (Stage 1 text loop + shared multi-instance bridge)."""

from __future__ import annotations

import asyncio
import base64
import json
import random
import time
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.event.filter import PermissionType
import astrbot.api.message_components as Comp
from astrbot.api.message_components import Image, Plain
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, StarTools, register

from .core.client import EngineGateway
from .core.owner_observer import OWNER_FIELD_LIMITS, OwnerObserverService, owner_chat_fields
from .core.place_service import PlaceService
from .core.engine import CityLifeEngine
from .core.models import ALLOWED_MEMORY_CLASSES, now_in_tz
from .core.server import CityLifeHTTPServer
from .core import local_peers, real_game, social, stickers, tool_policy, voice_hub, voice_stt


@register(
    "astrbot_plugin_city_life",
    "QAQ",
    "城市生活 5.11.0 · 3D 三层高空合租小窝（离线 Three.js、多态 Q 版立绘与主人小人、模拟人生式物件交互、四大共处会话与轻需求自主行动、3–4 宠群像剧场与回家迎接、三套轻装修主题、家↔城市一键往返）。延续 5.10 手机语音中心、离线双向对讲与虚拟电脑真实游戏共玩。",
    "5.11.0",
)
class CityLifePlugin(Star):
    """Lightweight AstrBot adapter around the standalone CityLifeEngine."""

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context, config)
        self.config = config
        self.tz_name = "Asia/Shanghai"
        self.auto_adapt_rain_to_indoor = bool(self._cfg("auto_adapt_rain_to_indoor", True))
        self.render_window_start = str(self._cfg("render_window_start", "01:30"))
        self.render_window_end = str(self._cfg("render_window_end", "06:00"))
        self.allow_auto_render_on_missing = bool(self._cfg("allow_auto_render_on_missing", False))
        self.engine: CityLifeEngine | None = None
        self.http_server: CityLifeHTTPServer | None = None
        self.gateway: EngineGateway
        self._bg_task: asyncio.Task | None = None
        self._last_evening_plan_date = ""
        self._last_morning_cal_date = ""
        self._last_seen_block_id = ""
        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._main_loop = None
        from .core.model_routes import Routes
        self.routes = Routes(self.context,self._cfg,self._main_loop)
        self._setup_runtime()
        self._qq=None
        self._qq_task=None
        if self._cfg("real_qq_mode","off") in ("status","preview"):
            from .core.qq_inbox import Inbox
            try:
                self._qq=Inbox(str(self._cfg("character_id","hajimi")).strip(),
                    local_peers.board_path(self._cfg("social_board_path","")),
                    self._cfg("real_qq_mode","off")=="preview")
                if self.engine is not None:
                    self.engine.qq_inbox=self._qq
                self._qq_task=asyncio.create_task(self._qq.run(self.context))
            except OSError:
                logger.warning("真实 QQ 只读入口未启动，请检查角色是否重复运行")

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def city_qq_notice(self,event: AstrMessageEvent):
        if getattr(self,"_qq",None) and self._qq.enabled:
            try:
                self._qq.refresh(self.context)
                self._qq.receive(event,Plain)
            except Exception:
                logger.debug("真实 QQ 已略过无法识别的消息")


    def _cfg(self, key: str, default: Any) -> Any:
        if self.config is None:
            return default
        return self.config.get(key, default)

    def _save_cfg(self, key: str, value: Any) -> None:
        if self.config is None:
            return
        self.config[key] = value
        save_fn = getattr(self.config, "save_config", None)
        if callable(save_fn):
            save_fn()

    def _setup_runtime(self) -> None:
        mode = str(self._cfg("engine_mode", "embedded")).strip()
        if mode == "remote":
            remote_url = str(self._cfg("shared_engine_url", "http://127.0.0.1:8765"))
            self.gateway = EngineGateway(remote_url=remote_url)
            observation_url = str(self._cfg("remote_server_url", "") or "").strip()
            self.client = EngineGateway(remote_url=observation_url) if observation_url else self.gateway
            logger.info("CityLife running in remote mode -> %s", remote_url)
        else:
            data_dir = StarTools.get_data_dir("astrbot_plugin_city_life")
            backup_dir = str(self._cfg("backup_dir", "")).strip() or None
            self.engine = CityLifeEngine(
                data_dir=data_dir,
                backup_dir=backup_dir,
                tz_name=self.tz_name,
                max_daily_replans=int(self._cfg("max_daily_replans", 3)),
                max_reject_rounds=int(self._cfg("max_reject_rounds", 2)),
                tea_house_max_daily=int(self._cfg("tea_house_max_daily", 2)),
                tea_house_cooldown_min=int(self._cfg("tea_house_cooldown_minutes", 90)),
                enable_desktop_toast=bool(self._cfg("enable_desktop_toast", True)),
                emotion_engine_url=str(self._cfg("emotion_engine_url", "http://127.0.0.1:8766")),
            )
            from .core import api_center
            self.engine.api_legacy = self.config or {}
            self.engine.cloud_models = self.routes
            api_center.refresh(self.engine)
            self.engine.starpost_directory = str(self._cfg("starpost_directory", "") or "").strip()
            self.engine.daily_enabled = bool(self._cfg("enable_daily_life", True))
            self.engine.health_enabled = bool(self._cfg("enable_health", False))
            self.engine.social_enabled = bool(self._cfg("enable_social", False))
            self.engine.social_board_path = local_peers.board_path(self._cfg("social_board_path", ""))
            self.engine.social_cid = str(
                self._cfg("character_id", "hajimi")
            ).strip()
            self.engine.social_name = str(
                self._cfg("display_name", self.engine.social_cid)
                or self.engine.social_cid
            ).strip()
            self.engine.social_city = str(self._cfg("city_name", "上海")).strip()
            self.engine.social_peers = [
                str(peer).strip()
                for peer in (
                    self._cfg("joint_character_ids", [self.engine.social_cid]) or []
                )
                if str(peer).strip()
                and str(peer).strip() != self.engine.social_cid
            ]
            self.engine.social_autonomy_enabled = bool(
                self._cfg("enable_ai_autonomy", True)
            )
            self.engine.update_panel_settings({
                "enable_ai_autonomy": bool(self._cfg("enable_ai_autonomy", True)),
                "enable_owner_observation": bool(self._cfg("enable_owner_observation", True)),
                "city_name": str(self._cfg("city_name", "??")),
                "character_id": str(self._cfg("character_id", "hajimi")),
            }, initial=True)
            self.engine.ensure_default_city_map(
                city_name=str(self._cfg("city_name", "上海")),
                center_lat=float(self._cfg("center_lat", 31.2304)),
                center_lon=float(self._cfg("center_lon", 121.4737)),
            )
            self.engine.get_or_create_profile(
                character_id=str(self._cfg("character_id", "hajimi")),
                display_name=str(self._cfg("display_name", "哈基米")),
                persona_summary=str(self._cfg("persona_summary", "")),
            )
            if str(self._cfg("character_id", "hajimi")) != "dafeiyu":
                self.engine.get_or_create_profile(
                    character_id="dafeiyu",
                    display_name="大肥鱼",
                    persona_summary="圆滚滚又元气十足的城市鱼鱼伙伴，喜欢在公园水岸、小吃街和咖啡小店慢悠悠逛街，也喜欢和哈基米偶尔约着逛逛。",
                )
            if str(self._cfg("character_id", "hajimi")) != "gpt":
                self.engine.get_or_create_profile(
                    character_id="gpt",
                    display_name="GPT",
                    persona_summary="银白微薰紫发的龙娘姐姐（XIAO3），有点毒舌又自带温和反差，喜欢深夜在书店、安静角落和城市高处看灯火，也会和哈基米、大肥鱼偶尔同城碰面。",
                )
            if str(self._cfg("character_id", "hajimi")) != "mang":
                self.engine.get_or_create_profile(
                    character_id="mang",
                    display_name="芒",
                    persona_summary="偏安静、爱琢磨的橙发书卷搭子，像书桌上一盏不刺眼的小灯，喜欢安静的书店、咖啡角落与散步，偶尔和哈基米、大肥鱼、GPT同城碰面。",
                )
            self.engine.register_alert_callback(self._on_engine_alert)
            if bool(self._cfg("host_shared_server", True)):
                port = int(self._cfg("shared_server_port", 8765))
                try:
                    self.http_server = CityLifeHTTPServer(
                        self.engine, port=port, career_llm_fn=self._panel_llm_fn,
                    )
                    self.http_server.start()
                    logger.info("CityLife shared HTTP server started on 127.0.0.1:%s", port)
                except OSError as exc:
                    self.engine.runtime_degraded = True
                    self.engine.runtime_degradation_reason = "HTTP bind failed"
                    logger.warning(
                        "Shared HTTP port %s busy (%s); falling back to embedded-only.",
                        port,
                        exc,
                    )
            self.gateway = EngineGateway(engine=self.engine)

        self._watch_worker = None
        self._bg_task = asyncio.create_task(self._scheduler_loop())
        self._watch_enabled = False
        if self.engine is not None:
            self.engine.watch_mode_changed = lambda active: self._main_loop.call_soon_threadsafe(
                self._sync_watch_worker, active)
            self._sync_watch_worker(self.routes.center["watch_model_enabled"])
        else:
            self._sync_watch_worker(self._cfg("watch_model_enabled", False))

    def _sync_watch_worker(self, active):
        self._watch_enabled = active
        def enabled():
            return self._watch_enabled and all(self._cfg(k, default) is True for k,default in (
                ("local_trio",False),("enable_social",False),
                ("enable_daily_life",True),("enable_ai_autonomy",True)))
        if self._watch_worker and not self._watch_worker.done():
            if enabled():
                return
            self._watch_worker.cancel()
        if self.engine is not None:
            self.engine.watch_board = None
        if enabled():
            try:
                from .core.watch_models import Board,worker
                cid=str(self._cfg("character_id","hajimi")).strip()
                path=local_peers._board_file(local_peers.board_path(self._cfg("social_board_path","")))
                board=Board(path.with_suffix(".watch.sqlite3"))
                if self.engine is not None:
                    self.engine.watch_board=board
                async def speak(prompt):
                    return await self.routes.ask('watch_chat',prompt,tokens=240)
                self._watch_worker=asyncio.create_task(worker(board,cid,speak,enabled))
            except Exception:
                logger.warning("本机模型接话未就绪，沿用本地对话")

    async def terminate(self) -> None:
        if self._qq_task:
            self._qq_task.cancel()
            await asyncio.gather(self._qq_task,return_exceptions=True)
        if self._qq:
            self._qq.close()
        push=getattr(self,"_film_push",None)
        if push:
            push.cancel()
            await asyncio.gather(push, return_exceptions=True)
        watch=getattr(self,"_watch_worker",None)
        if watch:
            watch.cancel()
            await asyncio.gather(watch,return_exceptions=True)
        if self.engine is not None:
            try:
                await asyncio.to_thread(voice_stt.shutdown, self.engine)
                await asyncio.to_thread(real_game.shutdown, self.engine)
            except Exception:
                logger.exception("CityLife 真实游戏清理失败")
            await asyncio.to_thread(self.engine.shutdown)
            self.engine.reader.shutdown()
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
        if self.http_server is not None:
            self.http_server.stop()
        try:
            from .core import idle_couse_lab
            idle_couse_lab.shutdown()
        except Exception:
            pass

    async def _on_engine_alert(self, component: str, message: str) -> None:
        """Loud failure hook: push error notice directly to configured QQ/admin session."""
        target = str(self._cfg("alert_session", "")).strip() or str(
            self._cfg("tea_house_group_session", "")
        ).strip()
        if not target:
            return
        try:
            chain = MessageChain().message(
                f"⚠️【CityLife 运行告警 - {component}】\n{message}"
            )
            await self.context.send_message(target, chain)
        except Exception as exc:
            logger.warning("Failed sending QQ alert: %s", exc)

    def _pick_provider_id(self) -> str | None:
        return self.routes.identity("city_script") or None

    async def _call_text_llm(self, prompt: str) -> str:
        return await self.routes.ask("city_script",prompt,tokens=8192)

    async def _panel_llm_fn(self, prompt: str) -> str:
        """Run the panel request on AstrBot's event loop."""
        if self._main_loop is None or not self._pick_provider_id():
            return ""
        future = asyncio.run_coroutine_threadsafe(
            self._call_text_llm(prompt), self._main_loop,
        )
        return await asyncio.to_thread(future.result, 45)

    async def _call_vision_llm(self, prompt: str, image_paths: list[str]) -> str:
        return await self.routes.map(prompt,image_paths)

    async def _scheduler_loop(self) -> None:
        """Background ticker for weather calibration, 15-min meetup recheck, and tea-house posts."""
        await asyncio.sleep(5)
        while True:
            try:
                now_dt = now_in_tz(self.tz_name)
                today_str = now_dt.strftime("%Y-%m-%d")
                cid = str(self._cfg("character_id", "hajimi"))

                try:
                    await asyncio.to_thread(local_peers.pulse, self, cid, now_dt)
                except Exception as exc:
                    logger.error("CityLife 本机伙伴定时结算失败 (%s): %s", cid, exc)

                if self.engine is not None and getattr(self, "http_server", None) is not None:
                    try:
                        await asyncio.to_thread(real_game.maybe_trigger_idle_autoplay, self.engine)
                    except Exception:
                        logger.exception("CityLife 空闲互玩检查失败")

                if self.engine is not None:
                    # 1. Bootstrapping missed today's plan if laptop was off overnight
                    if self.engine.storage.load_plan(cid, today_str) is None:
                        chars = list(self._cfg("joint_character_ids", [cid]) or [cid])
                        try:
                            llm_fn = self._call_text_llm if self._pick_provider_id() else None
                            await self.engine.plan_for_date(
                                character_ids=chars,
                                target_date=today_str,
                                llm_fn=llm_fn,
                                primary_poster=cid,
                            )
                        except Exception as exc:
                            await self.engine.notifier.report_error(
                                "bootstrap_plan", f"补生成今日剧本失败: {exc}"
                            )

                    # 2. Morning weather calibration (>= 07:30)
                    if (now_dt.hour, now_dt.minute) >= (7, 30) and self._last_morning_cal_date != today_str:
                        snap = await self.engine.refresh_weather(today_str, calibrate=True)
                        if snap.weather_changed:
                            logger.info("Weather shifted for %s: %s", today_str, snap.summary_text())
                            if self.auto_adapt_rain_to_indoor:
                                chars = list(dict.fromkeys([cid, *(self._cfg("joint_character_ids", [cid]) or [])]))
                                for character_id in chars:
                                    changed, message = await asyncio.to_thread(
                                        self.engine.auto_adapt_weather_shift, character_id, now_dt
                                    )
                                    if changed:
                                        await self._send_weather_adaptation_notice(character_id, message)
                        self._last_morning_cal_date = today_str

                    # 社交先于饮食结算；只连接本机嵌入式引擎。
                    try:
                        if str(self._cfg("engine_mode", "embedded")).strip() != "remote":
                            self.engine.social_enabled = bool(
                                self._cfg("enable_social", False)
                            )
                            raw_board = self._cfg("social_board_path", "")
                            self.engine.social_board_path = (
                                local_peers.board_path(raw_board)
                                if "local_peers" in globals()
                                else str(raw_board or "").strip()
                            )
                            self.engine.social_autonomy_enabled = bool(
                                self._cfg("enable_ai_autonomy", True)
                            )
                            await asyncio.to_thread(
                                social.tick, self.engine, cid, now_dt,
                            )
                    except Exception as exc:
                        logger.error(
                            "CityLife 伙伴社交结算失败 (%s): %s", cid, exc,
                        )

                    # 在线程中推进生活，先于晚间生成明日计划。
                    for daily_cid in (cid,):
                        daily_cid = str(daily_cid).strip()
                        if not daily_cid:
                            continue
                        try:
                            await asyncio.to_thread(
                                self.engine.run_daily_life_tick,
                                daily_cid,
                                now_dt,
                            )
                        except Exception as exc:
                            logger.error(
                                "CityLife 生活结算失败 (%s): %s", daily_cid, exc,
                            )

                    # 3. 15-min pre-meetup verification
                    self.engine.run_pre_meetup_checks(now=now_dt)

                    # 4. Nightly next-day plan + backup (>= 22:30)
                    if (
                        (now_dt.hour, now_dt.minute) >= (22, 30)
                        and self._last_evening_plan_date != today_str
                    ):
                        self._last_evening_plan_date = today_str
                        tomorrow_str = (now_dt + timedelta(days=1)).strftime("%Y-%m-%d")
                        chars = list(dict.fromkeys([cid, *(self._cfg("joint_character_ids", [cid]) or [])]))
                        llm_fn = self._call_text_llm if self._pick_provider_id() else None
                        try:
                            await self.engine.plan_for_date(
                                character_ids=chars,
                                target_date=tomorrow_str,
                                llm_fn=llm_fn,
                                primary_poster=cid,
                            )
                            self.engine.run_backup()
                        except Exception as exc:
                            await self.engine.notifier.report_error(
                                "nightly_plan", f"次日剧本/备份失败: {exc}"
                            )

                    # 4b. Daytime unexpected event trigger (10:30 - 20:30)
                    if (10, 30) <= (now_dt.hour, now_dt.minute) <= (20, 30):
                        await self._tick_unexpected_events(cid, now_dt)

                # 5. Track block transitions -> record visit snapshots & optional tea-house post
                await self._tick_active_block(cid)

                # 6. Pre-render scene photos via ComfyUI when enabled & policy permits
                if self.engine is not None and self.engine.is_comfy_enabled():
                    settings = self.engine.get_panel_settings()
                    chars = list(dict.fromkeys([cid, *(self._cfg("joint_character_ids", [cid]) or [])]))
                    weather_snap = self.engine.storage.load_weather(today_str)
                    weather_desc = weather_snap.summary_text() if weather_snap else ""
                    tomorrow_str = (now_dt + timedelta(days=1)).strftime("%Y-%m-%d")
                    budget = 1
                    for target_d, w_desc in ((today_str, weather_desc), (tomorrow_str, "")):
                        for char_id in chars:
                            if budget <= 0:
                                break
                            plan_obj = self.engine.storage.load_plan(char_id, target_d)
                            if plan_obj is None:
                                continue
                            did = await asyncio.to_thread(
                                self.engine.comfy.render_plan_blocks,
                                char_id,
                                target_d,
                                [b.to_dict() for b in plan_obj.blocks],
                                w_desc,
                                settings=settings,
                                now_dt=now_dt,
                                max_blocks=budget,
                            )
                            budget -= did
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Scheduler tick error: %s", exc)
                if self.engine is not None:
                    await self.engine.notifier.report_error("scheduler", str(exc))
            await asyncio.sleep(180)

    async def _tick_unexpected_events(self, cid: str, now_dt: datetime) -> None:
        """为每个角色保存当天的触发小时，让重启后的巡检沿用同一时间。"""
        engine = self.engine
        if engine is None or not engine.get_panel_settings().get("enable_ai_autonomy", True):
            return
        today = now_dt.date().isoformat()
        chars = dict.fromkeys([cid, *(self._cfg("joint_character_ids", [cid]) or [])])
        llm_fn = self._call_text_llm if self._pick_provider_id() else None
        for char_id in chars:
            try:
                if engine.storage.get_setting(f"unexpected_event_day:{char_id}") == today:
                    await asyncio.to_thread(engine.extra_encounter, char_id, now_dt)
                    continue
                key = f"unexpected_target_hour:{char_id}:{today}"
                hour = engine.storage.get_setting(key)
                if hour is None:
                    hour = random.randint(11, 19)
                    engine.storage.set_setting(key, hour)
                if now_dt.hour >= hour:
                    await engine.trigger_unexpected_event(char_id, llm_fn=llm_fn, now=now_dt)
            except Exception as exc:
                logger.warning("CityLife 突发事件处理失败 (%s): %s", char_id, exc)

    async def _send_weather_adaptation_notice(self, character_id: str, message: str) -> None:
        """天气改排是工作提醒，直接发送且不占用茶馆动态名额或冷却。"""
        target = str(self._cfg("alert_session", "")).strip() or str(
            self._cfg("tea_house_group_session", "")
        ).strip()
        if not target:
            logger.info("CityLife %s: %s", character_id, message)
            return
        try:
            await self.context.send_message(
                target, MessageChain().message(f"{message}\n（角色：{character_id}）")
            )
        except Exception as exc:
            logger.error("天气改排提醒发送失败: %s", exc)

    async def _tick_active_block(self, character_id: str) -> None:
        state = await self.gateway.get_state(character_id)
        blk = state.get("active_block")
        if blk and self.engine is not None:
            await asyncio.to_thread(self.engine.sync_active_block_emotion, character_id)
        if not blk or blk.get("block_id") == self._last_seen_block_id:
            return
        self._last_seen_block_id = str(blk["block_id"])

        if self.engine is not None and not (blk.get("activity_cost", 0) or blk.get("travel_cost", 0)):
            self.engine.memory.record_poi_visit(
                character_id=character_id,
                poi_id=str(blk["poi_id"]),
                poi_name=str(blk["poi_name"]),
                summary=str(blk["activity"]),
            )

        if not bool(self._cfg("enable_proactive_tea_house", True)):
            return
        if not blk.get("is_highlight"):
            return
        group_session = str(self._cfg("tea_house_group_session", "")).strip()
        if not group_session:
            return

        # Hard cooldown + single-poster lock checked BEFORE generating prose
        slot_key = str(blk["block_id"])
        draft_text = f"（正在{blk['poi_name']}：{blk['activity']}）"
        if self._pick_provider_id():
            try:
                draft_text = await self._call_text_llm(
                    f"你是【{self._cfg('display_name', character_id)}】（{self._cfg('persona_summary', '')}）。"
                    f"你现在在{blk['poi_name']}，状态是：{blk['activity']}。"
                    f"{('同城动态：' + blk['meetup_note']) if blk.get('meetup_note') else ''}"
                    "请用一句自然随性的口语在交流茶馆群里发个日常小动态（不超过45字，不生硬报地址坐标，不刷屏感叹号）。"
                )
            except Exception:
                pass

        claim = await self.gateway.claim_tea_house_slot(
            group_id=group_session,
            character_id=character_id,
            slot_key=slot_key,
            content=draft_text,
        )
        if claim.get("allowed"):
            photo_path: Path | None = None
            try:
                cache_dir = StarTools.get_data_dir("astrbot_plugin_city_life") / "remote_media_cache"
                photo_path = await self.gateway.resolve_block_photo(
                    character_id,
                    str(state.get("date") or now_in_tz(self.tz_name).strftime("%Y-%m-%d")),
                    blk,
                    str(state.get("weather_summary") or ""),
                    allow_render=True,
                    cache_dir=cache_dir,
                )
            except Exception as exc:
                logger.warning("茶馆配图获取失败，降级仅发文字: %s", exc)
            try:
                chain = MessageChain([Plain(draft_text)])
                if photo_path is not None and photo_path.is_file():
                    chain.chain.append(Image.fromFileSystem(str(photo_path)))
                await self.context.send_message(group_session, chain)
            except Exception as exc:
                logger.error("茶馆动态发送失败，释放占位记录: %s", exc)
                await self.gateway.release_tea_house_slot(group_session, slot_key)

    # --- Silent context injection ---
    @staticmethod
    def _is_daily_life_care(message: str) -> bool:
        """仅识别直接对角色表达的关怀，排除否定、转述和假设。"""
        import re

        positive = (
            "关心你", "担心你", "你要注意身体", "你注意身体",
            "你要多喝水", "你多喝水", "你早点休息", "你要早点休息",
            "你好好休息", "你要好好休息", "你要照顾好自己",
            "你还好吗", "你身体怎么样", "你有没有不舒服", "你生病了吗",
            "早点休息", "多喝点热水", "好好休息", "好点了吗",
        )
        negative = (
            "不关心", "不担心", "不用关心", "不用担心", "别关心",
            "别担心", "不要关心", "不要担心", "不用休息", "不要休息",
            "别休息", "不必休息", "不用喝水", "不要喝水", "别喝水",
            "不需要", "不想", "才不", "并不", "不是", "没有",
            "不用", "不要", "别", "不必", "无需", "不能", "不该",
            "不准", "不可", "勿", "才怪",
        )
        indirect = (
            "如果", "假如", "假设", "比如", "例如", "举例",
            "转述", "引用", "翻译", "复述", "台词", "怎么说",
            "他说", "她说", "我说过", "你说",
            "它说", "有人说", "说过", "说了", "说：", "说:",
            "转告", "转达", "让你", "叫你",
        )
        text = str(message or "").strip()
        if not text or any(mark in text for mark in ('"', "'", "“", "”", "「", "」", "`")):
            return False
        if any(token in text for token in indirect):
            return False
        for clause in re.split(r"[，,。！？!?；;\n]+", text):
            if any(token in clause for token in negative):
                continue
            if any(token in clause for token in positive):
                return True
        return False

    def _is_owner_private_event(self, event: AstrMessageEvent) -> bool:
        if not event.is_private_chat():
            return False
        if event.is_admin():
            return True
        configured = self._cfg("owner_user_ids", [])
        if not isinstance(configured, list) or not configured:
            return False
        sender = getattr(event, "get_sender_id", lambda: None)()
        if sender is None or not str(sender).strip():
            return False
        return str(sender) in {str(uid).strip() for uid in configured if type(uid) in (str, int)}

    def _observe_private_message(self, fields):
        if self.engine.get_panel_settings()["enable_owner_observation"]:
            return OwnerObserverService(self.engine.storage).update_owner_state(**fields, source="chat")

    def _private_reference(self, block):
        if self.engine.get_panel_settings()["send_dual_real_place_photo"]:
            places = PlaceService(self.engine.storage, self.engine.data_dir)
            place = places.block_place(block)
            if place:
                return places.latest_reference(place["id"])[1]

    def _sticker_gw(self):
        gw = getattr(self, "gateway", None)
        if gw is not None:
            return gw
        if getattr(self, "engine", None) is not None:
            return EngineGateway(engine=self.engine)
        return None

    def _sticker_component(self, cid, sid, settings):
        gw = self._sticker_gw()
        cache_dir = (Path(StarTools.get_data_dir("astrbot_plugin_city_life")) / "sticker_cache") if gw.is_remote else None
        path = gw.sticker_file_path(cid, sid, cache_dir=cache_dir)
        image = Image.fromFileSystem(str(path))
        if settings.get("real_qq_as_sticker", True):
            try:
                image.subType = 1
            except (AttributeError, TypeError, ValueError):
                pass
        return image

    def _sticker_sent(self, event):
        return (getattr(event, "_city_sticker_sent", False) is True
                or any(e is event for e in getattr(self, "_sticker_sent_events", ())))

    def _mark_sticker_sent(self, event):
        try:
            event._city_sticker_sent = True
        except Exception:
            from collections import deque
            if not hasattr(self, "_sticker_sent_events"):
                self._sticker_sent_events = deque(maxlen=64)
            self._sticker_sent_events.append(event)

    def _free_sticker_blocked(self, event, cooldown):
        return (self._sticker_sent(event)
                or getattr(self, "_free_sending", None) is not None
                or time.monotonic() - getattr(self, "_last_free_sticker", -float("inf")) < cooldown)

    @filter.llm_tool(name="city_life_send_sticker")
    async def city_life_send_sticker(self, event: AstrMessageEvent, category: str = "",
                                     query: str = "", sticker_id: str = "") -> str:
        """从手机表情库选一张图发到当前会话。

        Args:
            category(string): 情绪分类名或英文键。
            query(string): 备注或标签关键词。
            sticker_id(string): 已知的表情 ID，优先使用。
        """
        cid = str(self._cfg("character_id", "hajimi")).strip()
        gw = self._sticker_gw()
        if gw is None:
            return '{"ok":false,"error":"unavailable"}'
        try:
            album = await asyncio.to_thread(gw.sticker_state, cid)
            settings = album.get("settings") or {}
            if stickers.send_mode(settings) not in ("free", "both"):
                return '{"ok":false,"error":"disabled_by_owner"}'
            cooldown = settings.get("real_qq_free_cooldown", 45)
            if self._free_sticker_blocked(event, cooldown):
                return '{"ok":false,"error":"cooldown"}'
            item = (stickers._item(album, sticker_id) if sticker_id else
                    stickers._pick(album, category=category, query=query))
            if not item:
                return '{"ok":false,"error":"no_match"}'
            image = await asyncio.to_thread(self._sticker_component, cid, item["id"], album["settings"])
            # No await between the second check and reserving the send.
            if self._free_sticker_blocked(event, cooldown):
                return '{"ok":false,"error":"cooldown"}'
            self._free_sending = event
            try:
                await event.send(event.chain_result([image]))
                self._last_free_sticker = time.monotonic()
            finally:
                self._free_sending = None
        except Exception:
            logger.debug("表情包发送不可用")
            return '{"ok":false,"error":"unavailable"}'

        result = dict(ok=True, id=item["id"])
        try:
            self._mark_sticker_sent(event)
            await asyncio.wait_for(
                asyncio.to_thread(gw.sticker_mark_used, cid, item["id"]), timeout=1.0
            )
        except Exception:
            result["telemetry_warn"] = True
        return json.dumps(result)

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def city_sticker_receive(self, event: AstrMessageEvent):
        try:
            gw = self._sticker_gw()
            if not gw or event.get_platform_name() not in ("aiocqhttp","qq_official"):
                return
            images = [m for m in event.get_messages() if isinstance(m,Image)]
            if not images:
                return
            cid = str(self._cfg("character_id","hajimi")).strip()
            album = await asyncio.to_thread(gw.sticker_state, cid)
            if not (album.get("settings") or {}).get("real_qq_auto_steal"):
                return
            for image in images[:3]:
                url = getattr(image,"url","") or getattr(image,"file","")
                if not isinstance(url,str):
                    continue
                caption = ((event.get_message_str() or "")+" "+str(getattr(image,"summary","") or ""))[:240]
                if url.startswith("base64://") and len(url)<=6*stickers.MB:
                    import base64
                    raw = base64.b64decode(url[9:],validate=True)
                elif stickers.valid_url(url,"qpic.cn"):
                    raw = await asyncio.to_thread(stickers.download,url,4*stickers.MB,"qpic.cn")
                else:
                    continue
                await asyncio.to_thread(gw.sticker_collect_real, cid, caption, raw)
        except Exception:
            logger.debug("已跳过 QQ 图片收录")

    @staticmethod
    def _voice_scene(event):
        platform = str(getattr(event, "get_platform_name", lambda: "")()).lower()
        if platform in ("aiocqhttp", "qq_official", "onebot", "qq"):
            return "real_qq"
        return "real_chat" if event.is_private_chat() else None

    async def _voice_action(self, event, action, **fields):
        scene = self._voice_scene(event)
        if not scene:
            raise voice_hub.VoiceError("当前会话不支持语音")
        cid = str(self._cfg("character_id", "hajimi")).strip()
        data = dict(action=action, cid=cid, scene=scene, **fields)
        return await asyncio.to_thread(self.gateway.voice_action, data)

    @filter.llm_tool(name="city_life_voice_control")
    async def city_life_voice_control(self, event: AstrMessageEvent, enabled: bool) -> str:
        """只切换自己角色的麦克风。

        Args:
            enabled(boolean): 开麦传 true，关麦传 false。
        """
        try:
            await self._voice_action(event, "pet_control", enabled=enabled)
            return "已开麦" if enabled else "已关麦"
        except voice_hub.VoiceError as exc:
            return str(exc)
        except Exception:
            return "麦克风暂不可用"

    @filter.llm_tool(name="city_life_speak_voice")
    async def city_life_speak_voice(self, event: AstrMessageEvent, text: str) -> str:
        """向当前会话发送一句语音，同一轮只发送一次。

        Args:
            text(string): 需要朗读的台词，最多 500 字。
        """
        if getattr(event, "_city_voice_claimed", False):
            return "本轮已处理语音"
        event._city_voice_claimed = True
        try:
            audio = await self._voice_action(event, "pet_speak", text=text)
            record = Comp.Record.fromBase64(base64.b64encode(audio).decode("ascii"))
            await event.send(event.chain_result([record]))
            return "语音已发送"
        except voice_hub.VoiceError as exc:
            return str(exc)
        except Exception:
            return "语音发送失败，请用文字回复"

    @filter.on_decorating_result(priority=100)
    async def city_voice_decorate(self, event: AstrMessageEvent):
        try:
            result = event.get_result()
            if not result or not result.chain or any(isinstance(c, Comp.Record) for c in result.chain):
                return
            parts = [c for c in result.chain if isinstance(c, Plain)]
            reply = "".join(c.text for c in parts)
            marker = voice_hub.MARKER
            if not (marker.search(event.get_message_str() or "") or marker.search(reply)):
                return
            text = marker.sub("", reply).strip()
            if not text or getattr(event, "_city_voice_claimed", False):
                return
            event._city_voice_claimed = True
            audio = await self._voice_action(event, "chat", text=text)
            record = Comp.Record.fromBase64(base64.b64encode(audio).decode("ascii"))
            result.chain = [record] + [c for c in result.chain if not isinstance(c, Plain)]
        except Exception:
            logger.debug("语音未接管，保留原回复")

    @filter.on_decorating_result()
    async def city_sticker_decorate(self, event: AstrMessageEvent):
        try:
            gw = self._sticker_gw()
            if not gw or event.get_platform_name() not in ("aiocqhttp","qq_official"):
                return
            if self._sticker_sent(event) or getattr(self, "_free_sending", None) is event:
                return
            chain = event.get_result().chain
            if any(isinstance(m,Image) for m in chain):
                return
            text = " ".join(m.text for m in chain if isinstance(m,Plain)).strip()
            if not text:
                return
            cid = str(self._cfg("character_id","hajimi")).strip()
            album = await asyncio.to_thread(gw.sticker_state, cid)
            settings = album.get("settings") or {}
            if stickers.send_mode(settings) not in ("prob", "both") or random.random()>=float(settings.get("real_qq_send_prob", 0.25)):
                return
            item = stickers._pick(album,text)
            if item:
                image = await asyncio.to_thread(self._sticker_component,cid,item["id"],settings)
                now = time.monotonic()
                if self._sticker_sent(event) or getattr(self, "_free_sending", None) is event:
                    return
                if now-getattr(self,"_last_sticker_at",-100)<90:
                    return
                self._last_sticker_at = now
                chain.append(image)
                self._mark_sticker_sent(event)
                await asyncio.to_thread(gw.sticker_mark_used, cid, item["id"])
        except Exception:
            logger.debug("已跳过 QQ 自动表情")

    def _context_warning(self, source):
        if not hasattr(self, "_context_warnings"):
            self._context_warnings = {}
        now = time.monotonic()
        if now - self._context_warnings.get(source, -float("inf")) >= 60:
            self._context_warnings[source] = now
            logger.warning("CityLife 本轮跳过%s", source)

    async def _context_read(self, request):
        if self.engine is None:
            return await asyncio.wait_for(request, timeout=1.5)
        return await request

    @filter.on_llm_request()
    async def inject_city_life_context(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """Silently attach non-mandatory current life status & categorized memories."""
        owner_private = False
        message = ""
        try:
            message = str(event.get_message_str() or "")
            owner_private = self._is_owner_private_event(event)
            if owner_private:
                fields = owner_chat_fields(message)
                if fields:
                    if self.engine is not None:
                        await asyncio.to_thread(self._observe_private_message, fields)
                    elif self._cfg("enable_owner_observation", True):
                        self.client.report_owner_message(fields)
        except Exception:
            logger.debug("跳过本次主人观测")
        cid = str(self._cfg("character_id", "hajimi"))
        try:
            if (
                self.engine is None
                and self._cfg("enable_ai_autonomy", False)
                and self._cfg("enable_daily_life", True)
                and self._cfg("enable_health", False)
                and event.is_private_chat()
                and self._is_daily_life_care(message)
            ):
                await asyncio.to_thread(
                    local_peers.pulse, self, cid, now_in_tz(self.tz_name), True
                )
        except Exception as exc:
            logger.error("CityLife 本机伙伴关怀结算失败 (%s): %s", cid, exc)
        try:
            if (
                self.engine is not None
                and self.engine.daily_enabled
                and self.engine.health_enabled
                and event.is_private_chat()
                and self._is_daily_life_care(message)
            ):
                try:
                    await asyncio.to_thread(
                        self.engine.run_daily_life_tick,
                        cid,
                        now_in_tz(self.tz_name),
                        care=True,
                    )
                except Exception as exc:
                    logger.error("CityLife 关怀结算失败 (%s): %s", cid, exc)
        except Exception:
            self._context_warning("关怀结算")
        note = ""
        state = {}
        album = {}
        try:
            state = await self._context_read(self.gateway.get_state(cid)) or {}
            note = str(state.get("context_note") or "").strip()
        except Exception:
            self._context_warning("城市状态")
        try:
            if event.is_private_chat() and event.is_admin():
                from .core.video_feedback import chat_hint
                hint = await self._context_read(asyncio.to_thread(chat_hint, self.gateway, cid,
                    message, now_in_tz(self.tz_name).timestamp()))
                if hint and hint not in note:
                    note = (note + "\n" + hint).strip()
        except Exception:
            self._context_warning("视频回忆")
        try:
            gw = self._sticker_gw()
            if gw:
                album = await self._context_read(asyncio.to_thread(gw.sticker_state, cid)) or {}
        except Exception:
            self._context_warning("表情提示")
        tools = getattr(req, "func_tool", None)
        if tools is not None:
            context = state.get("tool_context")
            context = dict(context) if isinstance(context, dict) else {}
            if self.engine is not None and "voice_tools_enabled" not in context:
                try:
                    context["voice_tools_enabled"] = await asyncio.to_thread(voice_hub.tools_enabled, self.engine)
                except Exception:
                    context["voice_tools_enabled"] = False
            if not self._voice_scene(event) or (voice_hub.legacy_detected() and not context.get("takeover_legacy_voice_switch")):
                context["voice_tools_enabled"] = False
            state = dict(state, tool_context=context)
            allowed = tool_policy.allowed_tools(
                message, owner_private=owner_private, embedded=self.engine is not None,
                state=state, album=album, config=self.config or {},
            )
            req.func_tool = tool_policy.filter_tool_set(tools, allowed)
        try:
            if (album.get("items") and tool_policy.sticker_available(album)
                    and (not hasattr(req, "func_tool") or any(
                        getattr(t, "name", None) == "city_life_send_sticker"
                        for t in getattr(req.func_tool, "tools", ())
                    ))):
                from collections import Counter
                names = {c["key"]: c["name"] for c in album.get("categories", [])}
                counts = Counter(names.get(i["category"], i["category"]) for i in album["items"])
                note += "\n手机表情包 " + " ".join(f"{k}×{n}" for k,n in counts.items()) + "。想发时可调用 city_life_send_sticker。"
        except Exception:
            self._context_warning("表情提示")
        try:
            if note:
                from astrbot.core.agent.message import TextPart
                part = TextPart(text=note)
                mark = getattr(part, "mark_as_temp", None) or getattr(part, "make_as_temp", None)
                if mark and hasattr(req, "extra_user_content_parts"):
                    req.extra_user_content_parts.append(mark())
        except Exception as exc:
            logger.debug("CityLife context injection skipped: %s", exc)

    # --- LLM Tools (called optionally by AI) ---
    @filter.llm_tool(name="city_life_update_owner_state")
    async def city_life_update_owner_state(
        self, event: AstrMessageEvent, is_home: bool | None = None,
        location: str = "", activity: str = "", mood: str = "",
    ) -> str:
        """仅记录主人私聊明确自述的当前真实状态，勿推测或记录玩笑、回忆、计划和他人近况。

        Args:
            is_home(boolean): 是否在自己家或宿舍，明确在外传 false，未知省略。
            location(string): 当前地点，如图书馆，最多20字。
            activity(string): 正在做的事，如学习，最多24字。
            mood(string): 当下状态或心情，如专注，最多12字。
        """
        if not self._is_owner_private_event(event):
            return "仅限主人或管理员私聊。"
        if self._cfg("enable_owner_observation", True) is not True:
            return "主人观测已关闭。"
        fields = {}
        if is_home is not None:
            if type(is_home) is not bool:
                return "在家状态须为布尔值。"
            fields["is_home"] = is_home
        for key, value in (("location", location), ("activity", activity), ("mood", mood)):
            if not isinstance(value, str):
                return "状态字段须为文本。"
            if value.strip():
                fields[key] = value.strip()[:OWNER_FIELD_LIMITS[key]].rstrip()
        if not fields:
            return "请提供有效的主人状态。"
        try:
            if self.engine is not None:
                updated = await asyncio.to_thread(self._observe_private_message, fields)
            else:
                result = await asyncio.to_thread(self.client.observe_owner_state, **fields)
                updated = result.get("ok") is True and result.get("updated") is True
        except Exception:
            return "暂时无法确认主人状态更新。"
        if not updated:
            return "主人状态未更新。"
        labels = {"is_home": "在家", "location": "位置", "activity": "动态", "mood": "心情"}
        if "is_home" in fields:
            fields["is_home"] = "是" if is_home else "否"
        return "已更新主人状态：" + "，".join(f"{labels[k]}={v}" for k, v in fields.items())

    @filter.llm_tool(name="city_life_trpg_author")
    async def city_life_trpg_author(
        self, event: AstrMessageEvent, action: str, module_json: str = "", module_id: str = "",
    ) -> str:
        """仅主人或管理员私聊可创作跑团模组，只能修改自己的作品。

        Args:
            action(string): create 新建，update 更新，list 查看自己的作品编号。
            module_json(string): JSON 对象，新建含 name、ruleset(coc/dnd)、recommended_mode(oneshot/campaign)、acts(3至5个含 title 和 scene 的对象)、clues(1至16个含 title 和 detail 的对象)。可选 tagline、hook、opening、tags，更新只填改动字段。
            module_id(string): 更新时填写自己的模组编号。
        """
        if not self._is_owner_private_event(event):
            return "请在主人或管理员私聊中使用跑团创作。"
        cid = str(self._cfg("character_id", "hajimi")).strip()
        try:
            if action == "list":
                result = await asyncio.to_thread(self.gateway.trpg_action,
                                                 dict(action="list_pet_modules", character_id=cid))
                return "\n".join(f"《{m['name']}》 {m['module_id']}" for m in result["modules"]) or "暂无原创模组。"
            if action not in ("create", "update") or (action == "update") != bool(module_id):
                return "请选择 create、update 或 list，仅更新时填写模组编号。"
            module = json.loads(module_json)
            if not isinstance(module, dict) or not module:
                return "请提供模组 JSON 对象。"
            payload = dict(action="author_pet_module", character_id=cid, author_id=cid,
                           module_id=module_id, module=module)
            result = await asyncio.to_thread(self.gateway.trpg_action, payload)
            saved = result["module"]
            return f"《{saved['name']}》已{'更新' if action == 'update' else '上架'}，module_id={saved['module_id']}。"
        except (OSError, ValueError, KeyError, TypeError):
            return "跑团创作未完成，请检查模组 JSON、幕数、线索和作者归属。"

    @filter.llm_tool(name="city_life_trpg_invite")
    async def city_life_trpg_invite(
        self, event: AstrMessageEvent, action: str, invite_id: str = "", module_id: str = "power_outage",
        invite_targets: str = "owner", campaign_mode: str = "oneshot", kp_mode: str = "ai",
        kp_id: str = "", message: str = "",
    ) -> str:
        """仅主人或管理员私聊可发起或答复跑团邀约。

        Args:
            action(string): invite 邀约，list 查看待处理邀请，accept 接受，decline 婉拒。
            invite_id(string): 答复时填写邀请编号。
            module_id(string): 模组编号，默认 power_outage。
            invite_targets(string): 邀请对象，用逗号分隔，如 owner,mang。
            campaign_mode(string): oneshot 短团或 campaign 长线战役。
            kp_mode(string): 主持方式 ai、owner 或 pet。
            kp_id(string): pet 主持时的桌宠编号，默认自己。
            message(string): 邀请留言。
        """
        if not self._is_owner_private_event(event):
            return "请在主人或管理员私聊中使用跑团邀请。"
        cid = str(self._cfg("character_id", "hajimi")).strip()
        try:
            if action == "invite":
                targets = [t.strip() for t in re.split(r"[,，;；]", invite_targets) if t.strip()]
                payload = dict(action="create_invite", from_id=cid, to_ids=targets, module_id=module_id,
                               campaign_mode=campaign_mode, kp_mode=kp_mode, message=message,
                               kp_id=(kp_id or cid) if kp_mode == "pet" else "")
                result = await asyncio.to_thread(self.gateway.trpg_action, payload)
                return f"已向{'、'.join(targets)}发出跑团邀请，编号 {result['invite']['invite_id']}。（主人可在控制台「虚拟电脑 → 跑团桌」查看并接受邀请）"
            if action == "list":
                result = await asyncio.to_thread(self.gateway.trpg_action,
                                                 dict(action="list_invites", character_id=cid))
                return "\n".join(f"{i['invite_id']}（{i['from_id']}，{i['module_id']}，{i['campaign_mode']}）"
                                 for i in result["invites"] if i["responses"].get(cid) == "pending") or "暂无待处理邀请。"
            if action not in ("accept", "decline"):
                return "请选择 invite、list、accept 或 decline。"
            payload = dict(action="respond_invite", invite_id=invite_id, responder_id=cid, accept=action == "accept")
            result = await asyncio.to_thread(self.gateway.trpg_action, payload)
            return "已婉拒跑团邀请。" if action == "decline" else f"已接受邀请，加入跑团 {result['session']['session_id']}。"
        except (OSError, ValueError, KeyError, TypeError):
            return "跑团操作未完成，请检查模组、主持和邀请对象。"

    @filter.llm_tool(name="city_life_tavern_author")
    async def city_life_tavern_author(
        self, event: AstrMessageEvent, action: str, card_id: str = "", name: str = "",
        tagline: str = "", persona: str = "", scenario: str = "", first_mes: str = "",
        taboos: str = "", tags: str = "", invite_targets: str = "",
    ) -> str:
        """仅主人或管理员私聊可创作酒馆角色卡并邀请试演。

        Args:
            action(string): create 新建，update 只修改自己的作品，list 查看自己的作品。
            card_id(string): 修改时填写 list 返回的编号。
            name(string): 卡名，新建必填。
            tagline(string): 一句话简介。
            persona(string): 剧中角色设定。
            scenario(string): 剧情背景。
            first_mes(string): 开场白。
            taboos(string): 禁忌，用逗号或分号分隔。
            tags(string): 标签，用逗号或分号分隔。
            invite_targets(string): 选填，owner 或室友编号，如 dafeiyu,gpt。
        """
        if not self._is_owner_private_event(event):
            return "请在主人或管理员私聊中使用酒馆创作。"
        if action not in ("create", "update", "list"):
            return "请选择 create、update 或 list。"
        cid = str(self._cfg("character_id", "hajimi")).strip()

        def split(value):
            return list(dict.fromkeys(s.strip() for s in re.split(r"[,，;；]", value) if s.strip()))

        async def call(op, **fields):
            return await asyncio.to_thread(self.gateway.tavern_action, dict(action=op, **fields))

        try:
            if action == "list":
                result = await call("list_pet_cards", author_id=cid)
                return "\n".join(f"《{c['name']}》 {c['card_id']}" for c in result["cards"]) or "暂无原创卡。"
            targets = split(invite_targets)
            if cid in targets or any(t not in {*CityLifeEngine.DEFAULT_COMPANION_PROFILES, "owner"} for t in targets):
                return "请邀请主人 owner 或其他室友。"
            fields = dict(name=name, tagline=tagline, persona=persona, scenario=scenario,
                          first_mes=first_mes, taboos=split(taboos), tags=split(tags))
            payload = {k: v for k, v in fields.items() if v}
            if action == "create" and not name.strip():
                return "请填写卡名。"
            if action == "update" and (not card_id or not payload):
                return "请填写自己的卡片编号和要修改的内容。"
            result = await call(f"{action}_pet_card", author_id=cid, card=payload,
                                **({"card_id": card_id} if action == "update" else {}))
            card = result["card"]
            saved = f"《{card['name']}》已{'录用' if action == 'create' else '更新'}，card_id={card['card_id']}。"
        except (OSError, ValueError, KeyError, TypeError):
            return "酒馆创作未完成，请检查卡片内容和归属。每只桌宠最多保留 12 张，满额请修订旧卡。"
        if not targets:
            return saved + "未发邀请。"
        try:
            await call("create_invite", from_id=cid, to_ids=targets, card_id=card["card_id"],
                       message=f"来一起试演我写的《{card['name']}》吗？")
        except (OSError, ValueError, KeyError, TypeError):
            return saved + "邀请未能确认，请查看邀请列表。"
        return saved + f"已向{'、'.join(targets)}发出邀请。"

    @filter.llm_tool(name="city_life_tavern_invite")
    async def city_life_tavern_invite(
        self, event: AstrMessageEvent, action: str, invite_id: str = "",
        card_id: str = "cyber_bartender", message: str = "",
    ) -> str:
        """仅主人或管理员私聊可邀请主人演戏或答复酒馆邀约。

        Args:
            action(string): invite 邀请主人，list 查看待处理邀请，accept 接受，decline 婉拒。
            invite_id(string): 答复时填写 list 返回的邀请编号。
            card_id(string): 发起邀请时选用的角色卡编号，默认 cyber_bartender。
            message(string): 发起邀请时的简短邀约。
        """
        if not self._is_owner_private_event(event):
            return "请在主人或管理员私聊中使用酒馆邀请。"
        if action not in ("invite", "list", "accept", "decline"):
            return "请选择 invite、list、accept 或 decline。"
        cid = str(self._cfg("character_id", "hajimi")).strip()

        async def call(op, **fields):
            return await asyncio.to_thread(self.gateway.tavern_action, dict(action=op, **fields))

        try:
            if action == "invite":
                result = await call("create_invite", from_id=cid, to_ids=["owner"], card_id=card_id,
                                    message=message or "一起去迷你酒馆坐坐吗？")
                return f"已向主人发出酒馆邀请，编号 {result['invite']['invite_id']}。（主人可在控制台「虚拟电脑 → 迷你酒馆」查看并接受邀请）"
            result = await call("list_invites", character_id=cid, pending_only=True)
            pending = {}
            for invite in result["invites"]:
                sender = invite["from_id"]
                if sender == cid or invite["responses"].get(cid) != "pending":
                    continue
                # Older shared servers return only IDs for the built-in companions.
                profile = CityLifeEngine.DEFAULT_COMPANION_PROFILES.get(sender, {})
                name = "主人" if sender == "owner" else invite.get("from_name") or profile.get("name")
                if name:
                    pending[invite["invite_id"]] = (name, invite["card_id"])
            if action == "list":
                return "\n".join(f"{key}（发起人 {name}，角色卡 {card}）"
                                 for key, (name, card) in pending.items()) or "暂无待处理邀请。"
            if invite_id not in pending:
                return "未找到对应的邀请，请重新查看待处理邀请。"
            inviter, _ = pending[invite_id]
            result = await call("respond_invite", responder_id=cid, invite_id=invite_id, accept=action == "accept")
            if action == "decline":
                return f"已婉拒{inviter}的酒馆邀请。"
            return f"已接受{inviter}的邀请，加入酒馆场次 {result['session']['session_id']}。"
        except (OSError, ValueError, KeyError, TypeError):
            return "酒馆操作未完成，请检查角色卡或刷新邀请列表。"

    @filter.llm_tool(name="city_life_bank_action")
    async def city_life_bank_action(
        self, event: AstrMessageEvent, action: str, amount: float, reason: str = "",
    ) -> str:
        """银行借还款，单次最多 2000 元。

        Args:
            action(string): borrow 借款，repay 还款。
            amount(number): 要办理的金额。
            reason(string): 这次借款或还款的缘由。
        """
        if self.engine is None and not self._cfg("enable_ai_autonomy", True):
            return "AI 自主行动已关闭。"
        cid = str(self._cfg("character_id", "hajimi"))
        try:
            result = await self.gateway.bank_action(cid, action, amount, autonomous=True)
            return json.dumps({key: result[key] for key in ("ok", "amount", "loan")}, ensure_ascii=False)
        except ValueError as exc:
            return f"银行操作未完成：{exc}"
        except Exception as exc:
            logger.error("CityLife 银行工具调用失败: %s", exc)
            return "银行操作暂时失败。"

    @filter.llm_tool(name="city_life_career_action")
    async def city_life_career_action(
        self, event: AstrMessageEvent, action: str, name: str = "", hourly_rate: float = 24.0,
        hours: float = 3, track_id: str = "", stake: float = 100.0,
    ) -> str:
        """面试、兼职或练习与挑战梦想。

        Args:
            action(string): apply 面试，gig 兼职，switch 切换梦想，custom 自订梦想，
                practice 练习，attempt 挑战。
            name(string): 自定义岗位或梦想名称。
            hourly_rate(number): 自定义岗位时薪，自订梦想时传周收入。
            hours(number): 兼职或梦想练习时长。
            track_id(string): 预设梦想或岗位的 ID。
            stake(number): 梦想挑战投入，最多 500 元。
        """
        if self.engine is None and not self._cfg("enable_ai_autonomy", True):
            return "AI 自主行动已关闭。"
        cid = str(self._cfg("character_id", "hajimi"))
        try:
            if action in {"apply", "gig"}:
                payload = {"job_id": track_id or None}
                if name.strip():
                    payload["custom_job"] = {"name": name, "hourly_rate": hourly_rate, "hours": hours}
            else:
                payload = {
                    "action": action, "track_id": track_id, "name": name,
                    "weekly_rate": hourly_rate, "hours": hours, "stake": stake,
                }
                action = "dream"
            result = await self.gateway.career_action(cid, action, payload, autonomous=True)
            career = result["career"]
            summary = {key: result[key] for key in ("ok", "passed", "interview", "gig") if key in result}
            summary.update(job=career["job_name"], dream=career["dream_name"],
                           dream_tier=career["dream_tier"], effort=career["effort"])
            if "attempt" in result:
                summary["breakthrough"] = result["attempt"]["success"]
            return json.dumps(summary, ensure_ascii=False)
        except ValueError as exc:
            return f"职业操作未完成：{exc}"
        except Exception as exc:
            logger.error("CityLife 职业工具调用失败: %s", exc)
            return "职业操作暂时失败。"

    @filter.llm_tool(name="city_life_travel_action")
    async def city_life_travel_action(
        self, event: AstrMessageEvent, destination_name: str, mode: str = "train",
        companions: str = "", visit_days: int = 2, allow_debt: bool = False,
    ) -> str:
        """还清贷款后用现金购买境内往返票。

        Args:
            destination_name(string): 目的地名称。
            mode(string): train 火车，flight 飞机。
            companions(string): 同行角色 ID，以逗号分隔。
            visit_days(number): 停留天数，最多 7 天。
            allow_debt(boolean): 自主购票请传 false。
        """
        if self.engine is None and not self._cfg("enable_ai_autonomy", True):
            return "AI 自主行动已关闭。"
        cid = str(self._cfg("character_id", "hajimi"))
        try:
            members = [part.strip() for part in companions.replace("，", ",").split(",") if part.strip()]
            result = await self.gateway.travel_action(
                cid, destination_name, mode, members, int(visit_days), allow_debt, autonomous=True,
            )
            return json.dumps({"ok": True, "trip": result["trip"]}, ensure_ascii=False)
        except ValueError as exc:
            return f"购票未完成：{exc}"
        except Exception as exc:
            logger.error("CityLife 旅行工具调用失败: %s", exc)
            return "购票暂时失败。"

    @filter.llm_tool(name="city_life_deliver_gift")
    async def tool_deliver_gift(self, event: AstrMessageEvent, gift_id: str) -> str:
        """把背包礼物送给主人。

        Args:
            gift_id(string): 礼物背包中的 gift_id。
        """
        try:
            result = await self.gateway.deliver_gift(str(self._cfg("character_id", "hajimi")), gift_id)
            return f"已亲手把{result['gift']['name']}送给老板。"
        except Exception as exc:
            logger.error("CityLife 送礼失败 %s", exc)
            return "这次没能送出礼物，请检查背包后再试。"

    @filter.llm_tool(name="city_life_get_today_schedule")
    async def tool_get_today_schedule(self, event: AstrMessageEvent) -> str:
        """查看今日行程、当前位置和下一站。"""
        cid = str(self._cfg("character_id", "hajimi"))
        state = await self.gateway.get_state(cid)
        plan = state.get("plan")
        if not plan:
            return "今天暂时还没生成生活日程。"
        lines = [f"日期 {plan['date']} | 天气：{plan['weather_summary']}"]
        for b in plan.get("blocks", []):
            lines.append(
                f"- {b['start_at'][11:16]}~{b['end_at'][11:16]} [{b['poi_name']}] {b['activity']}"
            )
        return "\n".join(lines)

    @filter.llm_tool(name="city_life_adjust_today_schedule")
    async def tool_adjust_today_schedule(
        self, event: AstrMessageEvent, poi_name: str, new_activity: str
    ) -> str:
        """按对话要求调整今日剩余行程。

        Args:
            poi_name(string): 目标地点名。
            new_activity(string): 接下来的活动。
        """
        cid = str(self._cfg("character_id", "hajimi"))
        res = await self.gateway.adjust_schedule(cid, poi_name, new_activity)
        return str(res.get("message", "调整完成"))

    @filter.llm_tool(name="city_life_review_tomorrow_plan")
    async def tool_review_tomorrow_plan(
        self, event: AstrMessageEvent, approve: bool, feedback: str = ""
    ) -> str:
        """审阅明日草稿，批准锁定或驳回重排。

        Args:
            approve(boolean): 批准传 true，驳回传 false。
            feedback(string): 驳回时的修改意见。
        """
        if self.engine is None:
            return "当前为远程从属实例，请由主核心服务侧统一审阅次日剧本。"
        cid = str(self._cfg("character_id", "hajimi"))
        tomorrow_str = (now_in_tz(self.tz_name) + timedelta(days=1)).strftime("%Y-%m-%d")
        if approve:
            plan = self.engine.storage.load_plan(cid, tomorrow_str)
            if not plan:
                return f"尚未生成 {tomorrow_str} 的草稿。"
            plan.locked = True
            plan.review_feedback = feedback or "自己审阅通过"
            self.engine.storage.save_plan(plan)
            return f"已锁定 {tomorrow_str} 的生活剧本。"
        llm_fn = self._call_text_llm if self._pick_provider_id() else None
        ok, msg, _ = await self.engine.reject_tomorrow_plan(
            character_id=cid, feedback=feedback, target_date=tomorrow_str, llm_fn=llm_fn
        )
        return msg if ok else f"未重排：{msg}"

    @filter.llm_tool(name="city_life_record_highlight")
    async def tool_record_highlight(
        self,
        event: AstrMessageEvent,
        category: str,
        event_type: str,
        summary: str,
        poi_id: str = "",
    ) -> str:
        """仅记录五类重要长期记忆，略过日常琐事。

        Args:
            category(string): location 地点、relation 关系或 mood 情绪。
            event_type(string): new_exploration、meetup、owner_interaction、mood_spike 或 habit_preference。
            summary(string): 一句话总结。
            poi_id(string): 关联地点 ID（可选）。
        """
        if event_type not in ALLOWED_MEMORY_CLASSES:
            return f"该事件类型({event_type})不属于五类长期记忆，已跳过长期入库。"
        cid = str(self._cfg("character_id", "hajimi"))
        res = await self.gateway.record_memory(
            character_id=cid,
            category=category,
            event_type=event_type,
            summary=summary,
            poi_id=poi_id,
        )
        return str(res.get("message", "已记录"))

    @filter.llm_tool(name="city_life_send_life_photo")
    async def tool_send_life_photo(
        self,
        event: AstrMessageEvent,
        caption: str = "",
        allow_realtime_render: bool = True,
    ) -> str:
        """应邀或适合晒图时分享当前生活场景照。

        Args:
            caption(string): 简短配文（可选）。
            allow_realtime_render(boolean): 缺图且允许补画时是否即时生成。
        """
        cid = str(self._cfg("character_id", "hajimi"))
        state = await self.gateway.get_state(cid)
        blk = state.get("active_block") or {}
        if not blk:
            return "当前还没有排好的行程，暂时没有可分享的场景图。"
        date_str = str(state.get("date") or now_in_tz(self.tz_name).strftime("%Y-%m-%d"))
        cache_dir = StarTools.get_data_dir("astrbot_plugin_city_life") / "remote_media_cache"
        try:
            photo_path = await self.gateway.resolve_block_photo(
                cid,
                date_str,
                blk,
                str(state.get("weather_summary") or ""),
                allow_render=bool(allow_realtime_render),
                cache_dir=cache_dir,
            )
        except Exception as exc:
            logger.warning("场景配图准备失败: %s", exc)
            return f"暂时没有取到场景图（{exc}），可以先用文字描述当下画面。"
        if photo_path is None or not photo_path.is_file():
            return "当前暂无可发的场景缓存图或情绪兜底图（可能未开启 ComfyUI 调用或当前处于静默时段），请用文字自然聊即可。"
        comps: list[Any] = []
        if caption.strip():
            comps.append(Plain(caption.strip()))
        comps.append(Image.fromFileSystem(str(photo_path)))
        try:
            if self.engine is not None and event.is_private_chat():
                reference = await asyncio.to_thread(self._private_reference, blk)
                if reference:
                    comps.append(Image.fromFileSystem(str(reference)))
        except Exception:
            logger.debug("地点实景不可用，仅发送角色图")
        await event.send(event.chain_result(comps))
        return f"已发送场景配图：{photo_path.name}"

    # --- Admin Commands (/citylife ...) ---
    @filter.command_group("citylife")
    @filter.permission_type(PermissionType.ADMIN)
    def citylife(self) -> None:
        """City Life 管理指令组。"""

    async def _share_one_film(self, cid, target, start):
        from .core import film_channels as channels
        import time
        for _ in range(120):
            await asyncio.sleep(30)
            if str(self._cfg("character_id",""))!=cid or time.time()-start>3600:
                return
            try:
                online,journal,rows,_=await asyncio.to_thread(channels.snapshot,self.gateway,cid)
            except Exception:
                return
            if not online or not journal:
                return
            text=channels.recommendation(rows,start)
            if text:
                try:
                    await self.context.send_message(target,MessageChain().message(text))
                except Exception:
                    logger.warning("城市观影分享未送达，已停止")
                return

    @citylife.command("bili")
    async def cmd_bili(self, event: AstrMessageEvent, mode: str = "帮助"):
        """管理员私聊内使用本角色的观影入口。"""
        if not event.is_private_chat() or not event.is_admin():
            return
        from .core import film_channels as channels
        import time
        cid=str(self._cfg("character_id",""))
        target=event.unified_msg_origin
        if not cid or not target:
            return
        worker=getattr(self,"_film_push",None)
        if mode=="停止分享":
            if worker:
                worker.cancel()
            yield event.plain_result("本实例已停止观影分享。")
            return
        if mode not in ("登录","关注","热评","分享一次"):
            yield event.plain_result("/citylife bili 登录 查本角色已有登录状态，关注 查最新五条，热评 查最近实播。分享一次 仅向本私聊推送未来一小时内新收录的高分或收藏独看视频，最多一次。停止分享 可撤回授权。")
            return
        now=time.time()
        if now-getattr(self,"_film_query_at",0)<8:
            yield event.plain_result("请稍后再试。")
            return
        self._film_query_at=now
        try:
            online,journal,rows,rec=await asyncio.to_thread(channels.snapshot,self.gateway,cid)
            if not online:
                text="请先开启数字生活和联网。"
            elif mode=="分享一次":
                if not journal:
                    text="请先开启观影手记。"
                elif worker and not worker.done():
                    text="已有分享任务，请先停止。"
                else:
                    self._film_push=asyncio.create_task(self._share_one_film(cid,target,now))
                    text="已开启一小时内单次分享，仅向本私聊发送新收录的高分或收藏独看视频链接。"
            else:
                last=rec.get("key") if rec.get("last") and not rec.get("error") and 0<=now-rec.get("at",0)<86400 else ""
                cred_dir=(self.engine.data_dir / "credentials") if self.engine is not None else (Path(StarTools.get_data_dir("astrbot_plugin_city_life")) / "credentials")
                text=await asyncio.to_thread(channels.private_read,cid,mode,last,cred_dir)
        except Exception:
            text="当前来源不可用，请稍后重试。"
        yield event.plain_result(text)


    @citylife.command("status")
    async def cmd_status(self, event: AstrMessageEvent):
        """查看城市生活引擎当前状态、今日日程与茶馆冷却状态。"""
        cid = str(self._cfg("character_id", "hajimi"))
        state = await self.gateway.get_state(cid)
        group_session = str(self._cfg("tea_house_group_session", "")).strip()
        th_text = "未绑定交流茶馆群"
        if group_session:
            th = (await self.gateway.get_tea_house_status(group_session)).get("status", {})
            th_text = (
                f"今日已发 {th.get('today_count', 0)}/{th.get('max_daily', 2)} 条，"
                f"剩余冷却 {th.get('cooldown_remaining_minutes', 0)} 分钟"
            )
        note = state.get("context_note") or "暂无今日剧本（可用 /citylife gen_tomorrow 生成测试）"
        yield event.plain_result(f"【CityLife 状态 · {cid}】\n{note}\n- 茶馆冷却：{th_text}")

    @citylife.command("bind_group")
    async def cmd_bind_group(self, event: AstrMessageEvent):
        """将当前群聊/会话绑定为交流茶馆动态推送群。"""
        umo = event.unified_msg_origin
        self._save_cfg("tea_house_group_session", umo)
        yield event.plain_result(f"已绑定交流茶馆目标会话：{umo}")

    @citylife.command("bind_alert")
    async def cmd_bind_alert(self, event: AstrMessageEvent):
        """将当前会话绑定为运行异常与崩溃告警接收窗口。"""
        umo = event.unified_msg_origin
        self._save_cfg("alert_session", umo)
        yield event.plain_result(f"已绑定异常告警接收会话：{umo}")

    @citylife.command("init_profile")
    async def cmd_init_profile(self, event: AstrMessageEvent):
        """让当前角色根据自身性格自填作息画像。"""
        if self.engine is None:
            yield event.plain_result("远程模式下请在主核心服务实例执行。")
            return
        cid = str(self._cfg("character_id", "hajimi"))
        name = str(self._cfg("display_name", cid))
        persona = str(self._cfg("persona_summary", ""))
        llm_fn = self._call_text_llm if self._pick_provider_id() else None
        prof = await self.engine.init_character_profile(
            character_id=cid, display_name=name, persona_summary=persona, llm_fn=llm_fn
        )
        yield event.plain_result(
            f"【{prof.display_name}】已自主填充作息画像：\n"
            f"- 作息：{prof.wake_hour}:00 ~ {prof.sleep_hour}:00（午休 {prof.nap_window}）\n"
            f"- 每日外出上限：{prof.max_daily_outings} 次 | 偏好：{', '.join(prof.preferred_categories)}\n"
            f"- 习惯：{', '.join(prof.daily_habits) or '无'}"
        )

    @citylife.command("import_map")
    async def cmd_import_map(self, event: AstrMessageEvent, width_km: float = 6.0):
        """识别消息中附带的高德地图截图并自动生成 city_map POI（可带横向公里数参数）。"""
        if self.engine is None:
            yield event.plain_result("远程模式下请在主核心服务实例执行地图导入。")
            return
        image_refs: list[str] = []
        for comp in event.get_messages():
            if isinstance(comp, Image):
                ref = (
                    getattr(comp, "path", None)
                    or getattr(comp, "url", None)
                    or getattr(comp, "file", None)
                )
                if ref:
                    image_refs.append(str(ref))
        if not image_refs:
            yield event.plain_result("请随指令附带至少一张高德地图截图（/citylife import_map 6.0）")
            return
        city_name = str(self._cfg("city_name", "上海"))
        lat = float(self._cfg("center_lat", 31.2304))
        lon = float(self._cfg("center_lon", 121.4737))
        yield event.plain_result("正在识别高德截图中的生活地点并生成场景锚点，请稍候…")
        cmap = await self.engine.import_map_from_screenshot(
            vision_llm_fn=self._call_vision_llm,
            image_paths=image_refs,
            city_name=city_name,
            center_lat=lat,
            center_lon=lon,
            map_width_km=float(width_km),
        )
        names = "、".join(p.name for p in cmap.pois[:12])
        yield event.plain_result(
            f"高德截图导入完成！共生成 {len(cmap.pois)} 个地点：{names}"
        )

    @citylife.command("gen_tomorrow")
    async def cmd_gen_tomorrow(self, event: AstrMessageEvent, target_date: str = ""):
        """手动立即生成今天或明天的天气与生活剧本（便于验收测试）。"""
        if self.engine is None:
            yield event.plain_result("远程模式下请在主核心服务实例执行。")
            return
        cid = str(self._cfg("character_id", "hajimi"))
        d_str = target_date.strip() or now_in_tz(self.tz_name).strftime("%Y-%m-%d")
        chars = list(self._cfg("joint_character_ids", [cid]) or [cid])
        llm_fn = self._call_text_llm if self._pick_provider_id() else None
        res = await self.engine.plan_for_date(
            character_ids=chars, target_date=d_str, llm_fn=llm_fn, primary_poster=cid
        )
        plan = res["plans"].get(cid, {})
        lines = [
            f"已生成 {d_str} 剧本（天气：{res['weather']['condition']} {res['weather']['temp_min_c']}~{res['weather']['temp_max_c']}°C）："
        ]
        for b in plan.get("blocks", []):
            lines.append(f"- {b['start_at'][11:16]}~{b['end_at'][11:16]} [{b['poi_name']}] {b['activity']}")
        yield event.plain_result("\n".join(lines))

    @citylife.command("backup")
    async def cmd_backup(self, event: AstrMessageEvent):
        """立即执行一次记忆库与档案的异地快照备份。"""
        if self.engine is None:
            yield event.plain_result("远程模式下请在主核心服务实例执行。")
            return
        path: Path = await asyncio.to_thread(self.engine.run_backup)
        yield event.plain_result(f"异地备份完成：{path.name}")

    @citylife.command("test_alert")
    async def cmd_test_alert(self, event: AstrMessageEvent):
        """测试崩溃/异常响铃（桌面提示 + QQ 告警推送）。"""
        if self.engine is None:
            yield event.plain_result("当前为远程模式，无本地引擎实例。")
            return
        await self.engine.notifier.report_error("self_test", "这是一条测试告警：崩溃必响通道正常。")
        yield event.plain_result("已触发告警测试，请查看桌面通知与绑定窗口。")
