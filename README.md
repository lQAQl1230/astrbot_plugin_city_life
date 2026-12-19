# astrbot_plugin_city_life

AI 伙伴真实城市动态生活插件（**阶段一 MVP：纯文字闭环 + 独立解耦核心引擎**）。

## 核心特性（阶段一）
1. **独立核心 + 轻量插件壳**：核心引擎在 `core/` 目录（零 AstrBot 依赖，零第三方 pip 包），既可以嵌在单个 AstrBot 里开箱即用，也能开启本地 `127.0.0.1:8765` HTTP 服务供第二个 AstrBot 实例或桌面端 **Coopanion** 共用。
2. **高德地图截图识图导入**：发送 `/citylife import_map [横向公里数]` 附带高德截图，自动识别 POI 并计算步行/通勤防瞬移耗时。
3. **免费天气联动**：接入 Open-Meteo 按经纬度拉取逐小时预报与早间校准。
4. **角色自填作息与四条硬卡**：支持 `/citylife init_profile` 由角色自填作息画像；硬控作息范围、防瞬移通勤、每晚剧本驳回最多 2 轮、白天重排每天最多 3 次。
5. **交流茶馆硬冷却**：同群每日最多主动发 2 条、间隔强制 >= 90 分钟、同群单发文者原子锁。
6. **双猫偶遇前 15 分钟复核**：一旦被临时改约，自动生成自然口语圆场（“说人话”），避免穿帮。
7. **五类长期记忆 + 打卡快照 + 异地备份**：仅 `new_exploration` / `meetup` / `owner_interaction` / `mood_spike` / `habit_preference` 进长期库，其余仅记打卡计数和每日快照。

## 独立启动核心服务（供多实例或 Coopanion 共享）
```bash
python -m core.server --data-dir ./city_life_data --port 8765
```

分享或打包插件时请排除 `__pycache__/`、`*.pyc` 和本地 SQLite 数据文件。
