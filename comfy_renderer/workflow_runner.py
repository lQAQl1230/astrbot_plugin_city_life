"""同步离线渲染接口。异步插件应使用 asyncio.to_thread 调用。"""

from datetime import date, datetime, time as clock_time
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from urllib.parse import urlencode
import uuid

from .vram_guard import GlobalVramLock, wait_for_enough_vram
from .comfy_process import ComfyProcess


def safe_component(value: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."}:
        raise ValueError("目录标识不能为空")
    if any(c in value for c in '/\\:<>"|?*') or value.endswith((" ", ".")):
        raise ValueError("目录标识含有非法字符")
    return value


def cache_folder(cache_dir, date_str, character_id) -> Path:
    if date.fromisoformat(date_str).isoformat() != date_str:
        raise ValueError("日期应为 YYYY-MM-DD")
    return Path(cache_dir) / date_str / safe_component(character_id)


def schedule_time(value, date_str) -> datetime:
    """支持当天 HH:MM[:SS] 或不含时区的 ISO 日期时间。"""
    if isinstance(value, datetime):
        result = value
    elif "T" in value or " " in value:
        result = datetime.fromisoformat(value)
    else:
        result = datetime.combine(date.fromisoformat(date_str), clock_time.fromisoformat(value))
    if result.tzinfo is not None:
        raise ValueError("日程时间请统一使用当地无时区时间")
    return result


def read_manifest(folder: Path) -> list:
    path = folder / "manifest.json"
    if not path.exists():
        return []
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(records, list) or any(not isinstance(r, dict) for r in records):
            raise ValueError("manifest 应为记录数组")
        return records
    except (OSError, ValueError) as exc:
        raise RuntimeError("读取图片清单失败，请检查 manifest.json") from exc


def atomic_json(path: Path, value):
    """先写临时文件再原子替换，避免半份 JSON。"""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError("保存图片清单失败") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class WorkflowRunner:
    def __init__(self, comfy, workflow_path, *, positive_node_id, negative_node_id,
                 seed_node_id, anchor_image_node_id=None, cache_dir="daily_cache",
                 lock_path=None, min_free_mb=5500, vram_timeout_sec=120,
                 query_fn=None, gpu_index=0, model_family="anima"):
        if model_family not in {"anima", "sdxl"}:
            raise ValueError("model_family 只能是 anima 或 sdxl")
        self.model_family = model_family
        self.comfy = comfy
        self.workflow_path = Path(workflow_path)
        self.node_ids = (str(positive_node_id), str(negative_node_id), str(seed_node_id))
        self.anchor_node_id = (str(anchor_image_node_id)
                               if anchor_image_node_id is not None else None)
        self.cache_dir = Path(cache_dir)
        self.lock_path = lock_path
        self.min_free_mb = min_free_mb
        self.vram_timeout_sec = vram_timeout_sec
        self.query_fn = query_fn
        self.gpu_index = gpu_index

    def prepare_workflow(self, positive, negative, seed=None, anchor_image=None) -> dict:
        if self.model_family not in {"anima", "sdxl"}:
            raise ValueError("model_family 只能是 anima 或 sdxl")
        try:
            workflow = json.loads(self.workflow_path.read_text(encoding="utf-8-sig"))
            if not isinstance(workflow, dict):
                raise ValueError("需要 API Node dict")
            if isinstance(workflow.get("nodes"), list):
                raise ValueError("请在 ComfyUI 开发者模式下使用「导出 (API)」保存成 workflow_api.json")
            families = set()
            for node in workflow.values():
                if not isinstance(node, dict):
                    continue
                markers = [node.get("class_type", "")]
                inputs = node.get("inputs", {})
                if isinstance(inputs, dict):
                    markers.extend(value for key, value in inputs.items()
                                   if isinstance(value, str) and (key.endswith("_name") or key in {"model", "ckpt"}))
                for marker in markers:
                    marker = str(marker).lower()
                    if "anima" in marker:
                        families.add("anima")
                    if "sdxl" in marker or "illustrious" in marker:
                        families.add("sdxl")
            if families - {self.model_family}:
                raise ValueError(f"工作流模型特征与 model_family={self.model_family} 不一致，禁止混用")
            values = [(self.node_ids[0], "text", positive),
                      (self.node_ids[1], "text", negative),
                      (self.node_ids[2], "seed", secrets.randbits(63) if seed is None else seed)]
            if anchor_image is not None:
                if self.anchor_node_id is None:
                    raise ValueError("参考图需要配置 anchor_image_node_id")
                values.append((self.anchor_node_id, "image", str(anchor_image)))
            for node_id, field, value in values:
                inputs = workflow[node_id]["inputs"]
                if field not in inputs:
                    raise ValueError(f"节点 {node_id} 缺少 inputs.{field}")
                inputs[field] = value
            return workflow
        except ValueError:
            raise
        except (OSError, KeyError, TypeError) as exc:
            raise RuntimeError("读取或替换工作流失败，请检查节点 ID 和输入字段") from exc

    def _json_request(self, path, payload=None, timeout=None):
        try:
            return json.loads(self.comfy.request(path, payload, timeout=timeout))
        except ValueError as exc:
            raise RuntimeError("ComfyUI 返回了无效 JSON") from exc

    def _wait_history(self, prompt_id, timeout_sec, poll_interval):
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            history = self._json_request("/history/" + prompt_id, timeout=min(
                self.comfy.request_timeout, max(0.001, deadline - time.monotonic())))
            entry = history.get(prompt_id)
            if entry:
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    raise RuntimeError("ComfyUI 工作流执行失败")
                if status.get("completed"):
                    return entry
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
        raise TimeoutError(f"渲染看门狗超时，任务 {prompt_id} 可能仍在服务端运行")

    def render(self, *, date_str, character_id, block_id, poi_id, view_mode, mood,
               start_at, positive, negative="", seed=None, anchor_image=None,
               timeout_sec=300, poll_interval=1) -> list[dict]:
        """渲染一个日程块并追加清单，返回本次图片记录。"""
        if view_mode not in {"first_person", "third_person"}:
            raise ValueError("view_mode 必须是 first_person 或 third_person")
        if timeout_sec <= 0 or poll_interval <= 0:
            raise ValueError("渲染超时和轮询间隔必须为正")
        folder = cache_folder(self.cache_dir, date_str, character_id)
        start_at = schedule_time(start_at, date_str).isoformat()
        workflow = self.prepare_workflow(positive, negative, seed, anchor_image)
        with GlobalVramLock(self.lock_path, timeout_sec=self.vram_timeout_sec) as lock:
            pending_path = lock.path.with_suffix(".pending.json")
            if pending_path.exists():
                try:
                    pending = json.loads(pending_path.read_text(encoding="utf-8"))
                    previous_id = pending["prompt_id"]
                    previous_client = ComfyProcess(pending["base_url"])
                    status = {}
                    if previous_id is not None:
                        try:
                            previous = json.loads(previous_client.request("/history/" + previous_id))
                            reported_status = previous.get(previous_id, {}).get("status")
                            if isinstance(reported_status, dict):
                                status = reported_status
                        except (OSError, RuntimeError, ValueError, AttributeError):
                            # 服务重启后，队列仍可用来确认任务是否存在。
                            pass
                    if not status.get("completed") and status.get("status_str") != "error":
                        try:
                            queue = json.loads(previous_client.request("/queue"))
                        except (OSError, RuntimeError, ValueError) as exc:
                            raise ValueError("任务仍在运行") from exc
                        if not isinstance(queue, dict):
                            raise ValueError("任务仍在运行")
                        running, queued = queue.get("queue_running"), queue.get("queue_pending")
                        if not isinstance(running, list) or not isinstance(queued, list):
                            raise ValueError("任务仍在运行")
                        if previous_id is not None and any(
                            item == previous_id
                            or (isinstance(item, (list, tuple)) and len(item) > 1 and item[1] == previous_id)
                            for item in running + queued
                        ):
                            raise ValueError("任务仍在运行")
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise RuntimeError("上次任务状态未确认，请检查待处理任务记录") from exc
                pending_path.unlink()
            wait_for_enough_vram(self.min_free_mb, self.vram_timeout_sec,
                                 query_fn=self.query_fn, gpu_index=self.gpu_index)
            atomic_json(pending_path, {"base_url": self.comfy.base_url, "prompt_id": None})
            response = self._json_request("/prompt", {"prompt": workflow})
            prompt_id = response.get("prompt_id")
            if not isinstance(prompt_id, str) or not prompt_id:
                raise RuntimeError("ComfyUI 未返回 prompt_id")
            atomic_json(pending_path, {"base_url": self.comfy.base_url, "prompt_id": prompt_id})
            entry = self._wait_history(prompt_id, timeout_sec, poll_interval)
            pending_path.unlink()
            records = []
            folder.mkdir(parents=True, exist_ok=True)
            written = []
            try:
                for output in entry.get("outputs", {}).values():
                    for image in output.get("images", []):
                        suffix = Path(image["filename"]).suffix.lower()
                        if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                            raise ValueError("服务端图片扩展名不受支持")
                        data = self.comfy.request("/view?" + urlencode({
                            "filename": image["filename"],
                            "subfolder": image.get("subfolder", ""),
                            "type": image.get("type", "output")}))
                        path = folder / (uuid.uuid4().hex + suffix)
                        written.append(path)
                        path.write_bytes(data)
                        records.append(dict(block_id=block_id, poi_id=poi_id,
                                            view_mode=view_mode, mood=mood,
                                            start_at=start_at, image_path=str(path.resolve()),
                                            valid=True))
                if not records:
                    raise ValueError("任务已完成但没有生成图片")
                with GlobalVramLock(folder / ".manifest.lock"):
                    atomic_json(folder / "manifest.json", read_manifest(folder) + records)
                return records
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                for path in written:
                    path.unlink(missing_ok=True)
                raise
