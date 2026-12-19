"""仅管理自己创建的 ComfyUI 进程。"""

import json
import subprocess
import time
from urllib.request import Request, urlopen
from urllib.error import URLError


class ComfyProcess:
    def __init__(self, base_url="http://127.0.0.1:8189", request_timeout=5):
        self.base_url = base_url.rstrip("/")
        self.request_timeout = request_timeout
        self._process = None

    @property
    def owned_pid(self):
        return self._process.pid if self._process else None

    def request(self, path, payload=None, timeout=None):
        """有界 HTTP 请求，统一报告连接和数据错误。"""
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(self.base_url + path, data=data,
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=timeout or self.request_timeout) as response:
                return response.read()
        except (OSError, URLError) as exc:
            raise RuntimeError("ComfyUI 请求失败，请检查服务状态") from exc

    def wait_ready(self, timeout_sec=120, poll_interval=0.2):
        if timeout_sec <= 0 or poll_interval <= 0:
            raise ValueError("就绪超时和轮询间隔必须为正")
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if self._process and self._process.poll() is not None:
                raise RuntimeError("托管 ComfyUI 在就绪前退出")
            try:
                json.loads(self.request("/system_stats", timeout=min(
                    self.request_timeout, max(0.001, deadline - time.monotonic()))))
                return self
            except (RuntimeError, ValueError):
                time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
        raise TimeoutError("等待 ComfyUI 就绪超时")

    def connect_existing(self, timeout_sec=120):
        return self.wait_ready(timeout_sec)

    def spawn_headless(self, python_exe, main_py, extra_args=(), *,
                       host="127.0.0.1", port=8189, timeout_sec=120):
        if self._process is not None:
            raise RuntimeError("已经存在托管进程，请先停止")
        if any(arg in {"--listen", "--port"} or arg.startswith(("--listen=", "--port="))
               for arg in extra_args):
            raise ValueError("请通过 host 和 port 配置监听地址")
        self.base_url = f"http://{host}:{port}"
        try:
            # 预先占用检查，防止把已有服务误判为新进程就绪。
            self.request("/system_stats")
        except RuntimeError:
            pass
        else:
            raise RuntimeError("目标端口已有服务，请使用 connect_existing")
        try:
            self._process = subprocess.Popen(
                [str(python_exe), str(main_py), "--listen", host, "--port", str(port),
                 "--disable-auto-launch", *extra_args],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return self.wait_ready(timeout_sec)
        except (OSError, RuntimeError, TimeoutError):
            self.stop()
            raise

    def stop(self, timeout_sec=5):
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=timeout_sec)
        self._process = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stop()
