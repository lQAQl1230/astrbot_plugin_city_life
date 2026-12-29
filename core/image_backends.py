"""Unified dual-backend image generation adapter (Local ComfyUI + Cloud OpenAI-compatible)."""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Redirect disabled for security", headers, fp)


@dataclass
class ImageGenRequest:
    character_id: str
    date_str: str
    kind: str  # "daily" | "comic"
    source_id: str
    prompt: str
    size: str = "1024x1024"
    reference_path: Path | None = None
    use_reference: bool = True
    composition: dict[str, str] = field(default_factory=dict)


@dataclass
class ImageGenResult:
    ok: bool
    backend: str  # "comfy" | "cloud"
    model: str = ""
    image_bytes: bytes = b""
    ext: str = ".png"
    error_code: str = ""
    error_message: str = ""


def _detect_image_ext(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if raw.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    return None


def _safe_url(url: str) -> str:
    raw = str(url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("云端生图接口地址须为有效的 http:// 或 https:// 地址")
    return raw


def _encode_multipart(fields: dict[str, str], file_field: str, file_path: Path) -> tuple[bytes, str]:
    boundary = f"----CityLifeImg{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    mime = mimetypes.guess_type(file_path.name)[0] or "image/png"
    chunks.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{file_path.name}\"\r\n"
        f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
    )
    chunks.append(file_path.read_bytes())
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _chat_image(data):
    """Normalize inline chat images without following arbitrary links in model text."""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("images") or message.get("content")
    for part in content if isinstance(content, list) else [content]:
        if isinstance(part, dict):
            part = part.get("image_url") or part.get("text")
        if isinstance(part, dict):
            part = part.get("url")
        if isinstance(part, str):
            match = re.search(r"data:image/(?:png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=]+)", part)
            if match:
                return [{"b64_json": match[1]}]
    return None


class CloudOpenAIImageBackend:
    """OpenAI-compatible cloud image backend (/images/generations & /images/edits)."""

    def __init__(
        self,
        api_base: str,
        api_key: str,
        model: str = "gpt-image-1",
        timeout_sec: float = 90.0,
        http_fn: Callable[..., tuple[int, bytes]] | None = None,
        before_post: Callable[[], None] | None = None,
    ):
        self.api_base = _safe_url(api_base) if api_base else ""
        self._api_key = str(api_key or "").strip()
        self.model = str(model or "gpt-image-1").strip() or "gpt-image-1"
        self.timeout_sec = max(10.0, min(180.0, float(timeout_sec)))
        self._http_fn = http_fn
        self._before_post = before_post

    def _request(self, url: str, headers: dict[str, str], body: bytes | None = None, method: str = "POST") -> tuple[int, bytes]:
        if method == "POST" and self._before_post:
            self._before_post()
        if self._http_fn is not None:
            return self._http_fn(url, headers, body, method, self.timeout_sec)
        opener = urllib.request.build_opener(_NoRedirect())
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with opener.open(req, timeout=self.timeout_sec) as resp:
                return int(getattr(resp, "status", 200)), resp.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read() if hasattr(exc, "read") else b""

    def _extract_image(self, raw_json: bytes) -> tuple[bytes, str] | tuple[None, str]:
        try:
            data = json.loads(raw_json.decode("utf-8", errors="replace"))
        except Exception:
            return None, "云端返回的 JSON 无法解析"
        items = data.get("data") if isinstance(data, dict) else None
        if not items and isinstance(data, dict):
            items = _chat_image(data)
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            return None, "云端未返回图片数据"
        first = items[0]
        if first.get("b64_json"):
            try:
                raw_img = base64.b64decode(first["b64_json"], validate=True)
            except Exception:
                return None, "云端图片 Base64 解码失败"
            ext = _detect_image_ext(raw_img)
            if not ext:
                return None, "云端返回的图片格式无效"
            return raw_img, ext
        if first.get("url"):
            img_url = _safe_url(str(first["url"]))
            code, raw_img = self._request(img_url, {"User-Agent": "CityLifeImage/1.0"}, None, "GET")
            if code != 200 or not raw_img:
                return None, f"下载云端生成图失败 (HTTP {code})"
            ext = _detect_image_ext(raw_img)
            if not ext:
                return None, "下载的图片内容格式无效"
            return raw_img, ext
        return None, "云端响应缺少 b64_json 或 url"

    def generate(self, req: ImageGenRequest) -> ImageGenResult:
        if not self.api_base or not self._api_key:
            return ImageGenResult(
                ok=False, backend="cloud", model=self.model,
                error_code="missing_config", error_message="云端生图未配置接口地址或 API Key",
            )
        base, sep, query = self.api_base.partition("?")
        auth_hdr = {"Authorization": f"Bearer {self._api_key}", "User-Agent": "CityLifeImage/1.0"}
        size = req.size if req.size in ("1024x1024", "1024x1536", "1536x1024") else "1024x1024"

        # Try /images/edits when reference image exists and use_reference is enabled
        if req.use_reference and req.reference_path and req.reference_path.is_file():
            try:
                body, ctype = _encode_multipart(
                    {"model": self.model, "prompt": req.prompt, "size": size},
                    "image",
                    req.reference_path,
                )
                code, resp_bytes = self._request(f"{base}/images/edits" + sep + query, {**auth_hdr, "Content-Type": ctype}, body, "POST")
                if code == 200:
                    img, ext_or_err = self._extract_image(resp_bytes)
                    if img is not None:
                        return ImageGenResult(ok=True, backend="cloud", model=self.model, image_bytes=img, ext=ext_or_err)
                    return ImageGenResult(ok=False, backend="cloud", model=self.model, error_code="bad_payload", error_message=ext_or_err)
                if code not in (404, 405, 501):
                    return ImageGenResult(ok=False, backend="cloud", model=self.model, error_code=f"http_{code}", error_message=f"云端参考图生图失败 (HTTP {code})")
            except Exception as exc:
                return ImageGenResult(ok=False, backend="cloud", model=self.model, error_code="request_error", error_message=f"云端生图请求异常 ({type(exc).__name__})")

        # Standard /images/generations
        endpoint = base
        if endpoint.endswith("/chat/completions"):
            fields = dict(model=self.model, messages=[dict(role="user", content=req.prompt)],
                          modalities=["text", "image"])
        else:
            if not endpoint.endswith("/images/generations"):
                endpoint += "/images/generations"
            fields = dict(model=self.model, prompt=req.prompt, size=size)
        endpoint += sep + query
        payload = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        try:
            code, resp_bytes = self._request(
                endpoint,
                {**auth_hdr, "Content-Type": "application/json; charset=utf-8"},
                payload,
                "POST",
            )
        except Exception as exc:
            return ImageGenResult(ok=False, backend="cloud", model=self.model, error_code="request_error", error_message=f"云端生图请求异常 ({type(exc).__name__})")
        if code != 200:
            return ImageGenResult(ok=False, backend="cloud", model=self.model, error_code=f"http_{code}", error_message=f"云端生图接口返回异常 (HTTP {code})")
        img, ext_or_err = self._extract_image(resp_bytes)
        if img is None:
            return ImageGenResult(ok=False, backend="cloud", model=self.model, error_code="bad_payload", error_message=ext_or_err)
        return ImageGenResult(ok=True, backend="cloud", model=self.model, image_bytes=img, ext=ext_or_err)
