"""跨进程显存协调。所有使用者必须共用同一个锁路径。"""

import csv
import os
from pathlib import Path
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class GpuMemory:
    free_mb: int
    total_mb: int
    utilization: int


def query_nvidia_vram(query_fn: Callable | None = None) -> list[GpuMemory]:
    """查询所有 NVIDIA 卡，查询失败时返回中文异常。"""
    try:
        result = (query_fn or subprocess.check_output)(
            ["nvidia-smi", "--query-gpu=memory.free,memory.total,utilization.gpu",
             "--format=csv,noheader,nounits"], text=True, timeout=10
        )
        rows = [GpuMemory(*(int(v.strip()) for v in row))
                for row in csv.reader(result.splitlines()) if row]
        if not rows:
            raise ValueError("没有检测到 GPU")
        return rows
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        raise RuntimeError("查询 NVIDIA 显存失败，请检查驱动和 nvidia-smi") from exc


class GlobalVramLock:
    """使用操作系统文件锁，进程退出后自动释放，锁文件保留。"""

    def __init__(self, path=None, timeout_sec=120, poll_interval=0.1):
        self.path = Path(path or Path(tempfile.gettempdir()) / "city_life_vram.lock")
        self.timeout_sec = timeout_sec
        self.poll_interval = poll_interval
        self._file = None
        if timeout_sec < 0 or poll_interval <= 0:
            raise ValueError("锁超时必须非负，轮询间隔必须为正")

    def acquire(self):
        if self._file is not None:
            raise RuntimeError("同一个锁对象不能重复获取")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + self.timeout_sec
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._file = handle
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    raise TimeoutError("等待全局显存锁超时") from None
                time.sleep(min(self.poll_interval, max(0, deadline - time.monotonic())))

    def release(self):
        if self._file is None:
            return
        handle, self._file = self._file, None
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            handle.close()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()


def wait_for_enough_vram(min_free_mb=5500, timeout_sec=120, poll_interval=5,
                         query_fn=None, gpu_index=0) -> GpuMemory:
    """等待指定卡，避免误把另一张空闲卡当作渲染卡。"""
    if min_free_mb < 0 or timeout_sec < 0 or poll_interval <= 0 or gpu_index < 0:
        raise ValueError("显存、超时和卡号必须非负，轮询间隔必须为正")
    deadline = time.monotonic() + timeout_sec
    while True:
        cards = query_nvidia_vram(query_fn)
        if gpu_index >= len(cards):
            raise ValueError("指定 GPU 卡号不存在")
        card = cards[gpu_index]
        if card.free_mb >= min_free_mb:
            return card
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"等待显存超时，需要 {min_free_mb} MB，当前 {card.free_mb} MB")
        time.sleep(min(poll_interval, remaining))


def check_vram_available(
    min_free_mb: int = 5500,
    max_utilization: int = 75,
    query_fn: Callable | None = None,
    gpu_index: int = 0,
    lock_path: Path | str | None = None,
) -> tuple[bool, str]:
    """Fail-fast check: return (False, reason) immediately if VRAM lock is held, free VRAM is low, or GPU is busy."""
    if lock_path is not None:
        probe = GlobalVramLock(path=lock_path, timeout_sec=0)
        try:
            probe.acquire()
        except TimeoutError:
            return False, "全局显存锁正被其他生图或唱歌任务占用"
        else:
            probe.release()
    try:
        cards = query_nvidia_vram(query_fn)
    except RuntimeError:
        if query_fn is not None:
            return False, "显存查询失败，为保护显卡已放弃"
        return True, "未检测到 nvidia-smi，跳过显存拦截"
    if gpu_index >= len(cards):
        return False, "指定 GPU 卡号不存在"
    card = cards[gpu_index]
    if card.free_mb < min_free_mb:
        return False, f"可用显存不足（剩余 {card.free_mb} MB < 需要 {min_free_mb} MB）"
    if max_utilization > 0 and card.utilization >= max_utilization:
        return False, f"显卡负载过高（当前 {card.utilization}% >= {max_utilization}%）"
    return True, f"显存充足（剩余 {card.free_mb} MB，负载 {card.utilization}%）"
