"""Five-state lifecycle, global single lease, epoch cancellation, hard guards, and redacted audit."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable
import uuid

from .config import (
    ALLOWED_ACTIONS,
    BudgetPolicy,
    FORBIDDEN_EXES,
    LOGS_DIR,
    PET_PROFILES,
    contains_forbidden_keyword,
)
from .win_dpi import WindowIdentity


class LeaseState(str, Enum):
    IDLE = "IDLE"
    BORROWING = "BORROWING"
    PLAYING = "PLAYING"
    DONE = "DONE"
    HANDBACK = "HANDBACK"
    REPORT = "REPORT"


@dataclass(frozen=True)
class ActionIR:
    """Validated intermediate representation separating decision from execution."""

    action_id: str
    epoch: int
    pet_id: str
    action: str
    target_hwnd: int
    target_pid: int
    target_proc_start: int
    locator_kind: str = "uia"  # "uia" | "vision" | "window"
    label: str = ""
    x: int | None = None
    y: int | None = None
    scroll_delta: int = 0
    text: str = ""
    is_password: bool = False
    snapshot_ts: float = field(default_factory=time.time)
    monitor_dpi: int = 96

    @staticmethod
    def new(
        *,
        epoch: int,
        pet_id: str,
        action: str,
        target: WindowIdentity,
        locator_kind: str = "uia",
        label: str = "",
        x: int | None = None,
        y: int | None = None,
        scroll_delta: int = 0,
        text: str = "",
        is_password: bool = False,
        snapshot_ts: float | None = None,
    ) -> "ActionIR":
        return ActionIR(
            action_id=uuid.uuid4().hex[:12],
            epoch=epoch,
            pet_id=pet_id,
            action=action,
            target_hwnd=target.hwnd,
            target_pid=target.pid,
            target_proc_start=target.proc_start_filetime,
            locator_kind=locator_kind,
            label=label,
            x=x,
            y=y,
            scroll_delta=scroll_delta,
            text=text,
            is_password=is_password,
            snapshot_ts=time.time() if snapshot_ts is None else snapshot_ts,
            monitor_dpi=target.dpi,
        )


@dataclass
class ActiveLease:
    lease_id: str
    epoch: int
    pet_id: str
    target: WindowIdentity
    started_at: float
    steps_done: int = 0
    no_change_streak: int = 0
    last_frame_hash: str = ""
    last_action_at: float = 0.0
    summary_items: list[str] = field(default_factory=list)


class RedactedAuditLog:
    """Append-only JSONL audit log that strips secrets, full paths, and private content."""

    def __init__(self, log_dir: Path = LOGS_DIR):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.log_dir / "actions.jsonl"
        self._lock = threading.Lock()

    def write(self, event: str, **fields: Any) -> dict[str, Any]:
        safe_fields: dict[str, Any] = {}
        for k, v in fields.items():
            if k in {"token", "secret", "password", "raw_text", "text", "exe_path"}:
                if k == "text" and isinstance(v, str):
                    safe_fields["text_len"] = len(v)
                    safe_fields["text_sha8"] = hashlib.sha256(v.encode("utf-8")).hexdigest()[:8]
                continue
            safe_fields[k] = v
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
            **safe_fields,
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        return record


class BrokerCoordinator:
    """Thread-safe global single-lease state machine with hard guardrails."""

    def __init__(
        self,
        policy: BudgetPolicy | None = None,
        audit: RedactedAuditLog | None = None,
        clock: Callable[[], float] | None = None,
        on_state_change: Callable[[LeaseState, dict[str, Any]], None] | None = None,
    ):
        self.policy = policy or BudgetPolicy()
        self.audit = audit or RedactedAuditLog()
        self._clock = clock or time.monotonic
        self._on_state_change = on_state_change
        self._lock = threading.RLock()

        self._state = LeaseState.IDLE
        self._epoch = 0
        self._lease: ActiveLease | None = None
        self._cooldown_until = 0.0
        self._last_reason = ""
        self._seen_action_ids: set[str] = set()
        self._last_report: dict[str, Any] | None = None

    @property
    def state(self) -> LeaseState:
        with self._lock:
            return self._state

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    @property
    def active_lease(self) -> ActiveLease | None:
        with self._lock:
            return self._lease

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            lease_info = None
            if self._lease is not None:
                l = self._lease
                lease_info = {
                    "lease_id": l.lease_id,
                    "epoch": l.epoch,
                    "pet_id": l.pet_id,
                    "pet_name": PET_PROFILES.get(l.pet_id, {}).get("name", l.pet_id),
                    "target_hwnd": l.target.hwnd,
                    "target_exe": l.target.exe_name,
                    "target_dpi": l.target.dpi,
                    "steps_done": l.steps_done,
                    "max_steps": self.policy.max_steps,
                    "elapsed_sec": round(max(0.0, now - l.started_at), 2),
                    "max_duration_sec": self.policy.max_duration_sec,
                    "no_change_streak": l.no_change_streak,
                }
            return {
                "state": self._state.value,
                "epoch": self._epoch,
                "last_reason": self._last_reason,
                "cooldown_remaining_sec": round(max(0.0, self._cooldown_until - now), 1),
                "lease": lease_info,
                "last_report": self._last_report,
            }

    def _emit(self, state: LeaseState, extra: dict[str, Any] | None = None) -> None:
        if self._on_state_change:
            try:
                self._on_state_change(state, extra or {})
            except Exception:
                pass

    def _validate_target_exe(self, target: WindowIdentity) -> str | None:
        exe = (target.exe_name or "").casefold()
        if not exe:
            return "missing_exe_identity"
        if exe in FORBIDDEN_EXES:
            return f"forbidden_exe:{exe}"
        if exe not in self.policy.allowed_exes:
            return f"not_in_allowlist:{exe}"
        if target.exe_path:
            low_path = target.exe_path.replace("/", "\\").casefold()
            if exe == "notepad.exe" and "\\windows\\" not in low_path and "\\program files\\windowsapps\\microsoft.windowsnotepad" not in low_path:
                return f"unexpected_exe_path:{exe}"
            if exe == "msedge.exe" and "\\microsoft\\edge\\application\\msedge.exe" not in low_path:
                return f"unexpected_exe_path:{exe}"
        kw = contains_forbidden_keyword(target.title)
        if kw:
            return f"forbidden_window_keyword:{kw}"
        return None

    def begin_borrow(
        self,
        pet_id: str,
        target: WindowIdentity,
        *,
        desktop_locked: bool = False,
        ignore_cooldown: bool = False,
    ) -> tuple[bool, str, int]:
        """Request global single lease (only one pet can hold control at a time)."""
        with self._lock:
            now = self._clock()
            if desktop_locked:
                self.audit.write("borrow_denied", pet_id=pet_id, reason="desktop_locked")
                return False, "desktop_locked", self._epoch
            if pet_id not in PET_PROFILES:
                return False, "unknown_pet", self._epoch
            if self._state in {LeaseState.BORROWING, LeaseState.PLAYING}:
                self.audit.write("borrow_denied", pet_id=pet_id, reason="lease_busy")
                return False, "lease_busy", self._epoch
            if not ignore_cooldown and now < self._cooldown_until:
                return False, "cooldown_active", self._epoch
            err = self._validate_target_exe(target)
            if err:
                self.audit.write("borrow_denied", pet_id=pet_id, app=target.exe_name, reason=err)
                return False, err, self._epoch

            self._epoch += 1
            self._seen_action_ids.clear()
            self._lease = ActiveLease(
                lease_id=uuid.uuid4().hex[:10],
                epoch=self._epoch,
                pet_id=pet_id,
                target=target,
                started_at=now,
            )
            self._state = LeaseState.BORROWING
            self._last_reason = "borrowing"
            self.audit.write(
                "lease_borrowing",
                epoch=self._epoch,
                lease_id=self._lease.lease_id,
                pet_id=pet_id,
                app=target.exe_name,
                dpi=target.dpi,
            )
            self._emit(LeaseState.BORROWING, {"pet_id": pet_id, "epoch": self._epoch})
            return True, "ok", self._epoch

    def activate_lease(self, expected_epoch: int, *, desktop_locked: bool = False) -> tuple[bool, str]:
        with self._lock:
            if desktop_locked:
                self.revoke("desktop_locked", handback=True)
                return False, "desktop_locked"
            if self._state != LeaseState.BORROWING or self._lease is None or expected_epoch != self._epoch:
                return False, "stale_epoch"
            self._lease.started_at = self._clock()
            self._state = LeaseState.PLAYING
            self._last_reason = "playing"
            self.audit.write("lease_playing", epoch=self._epoch, pet_id=self._lease.pet_id)
            self._emit(LeaseState.PLAYING, {"pet_id": self._lease.pet_id, "epoch": self._epoch})
            return True, "ok"

    def authorize_action(
        self,
        action: ActionIR,
        *,
        current_fg: WindowIdentity | None,
        desktop_locked: bool = False,
        now_wall: float | None = None,
    ) -> tuple[bool, str]:
        """Hard-validate an ActionIR before any real input is injected."""
        with self._lock:
            now_mono = self._clock()
            wall = time.time() if now_wall is None else now_wall

            if desktop_locked:
                self.revoke("desktop_locked", handback=True)
                return False, "desktop_locked"
            if self._state != LeaseState.PLAYING or self._lease is None:
                return False, "no_active_lease"
            lease = self._lease
            if action.epoch != self._epoch or action.pet_id != lease.pet_id:
                return False, "stale_epoch_or_pet"
            if action.action_id in self._seen_action_ids:
                return False, "duplicate_action_id"
            if action.action not in ALLOWED_ACTIONS:
                return False, f"disallowed_action:{action.action}"
            if action.is_password:
                self.revoke("password_field_hit", handback=True)
                return False, "password_field_hit"
            if contains_forbidden_keyword(action.label):
                kw = contains_forbidden_keyword(action.label)
                self.audit.write("action_blocked", epoch=self._epoch, action=action.action, reason=f"forbidden_label:{kw}")
                return False, f"forbidden_label:{kw}"
            if action.action == "type_sandbox" and len(action.text) > self.policy.max_type_chars:
                return False, "type_text_too_long"

            # Budget limits (steps, wall duration, rate limit)
            if lease.steps_done >= self.policy.max_steps:
                self.finish("max_steps_reached")
                return False, "max_steps_reached"
            if (now_mono - lease.started_at) >= self.policy.max_duration_sec:
                self.finish("max_duration_reached")
                return False, "max_duration_reached"
            if lease.last_action_at and (now_mono - lease.last_action_at) < self.policy.min_action_interval_sec:
                return False, "rate_limited"
            if (wall - action.snapshot_ts) > self.policy.snapshot_max_age_sec:
                return False, "stale_snapshot"

            # Strict target & foreground identity check (prevents PID reuse / popup hijack / DPI drift)
            if current_fg is None:
                self.revoke("no_foreground_window", handback=True)
                return False, "no_foreground_window"
            err = self._validate_target_exe(current_fg)
            if err:
                self.revoke(err, handback=True)
                return False, err
            if (
                current_fg.hwnd != lease.target.hwnd
                or current_fg.pid != lease.target.pid
                or current_fg.proc_start_filetime != lease.target.proc_start_filetime
                or action.target_hwnd != lease.target.hwnd
                or action.target_pid != lease.target.pid
                or action.target_proc_start != lease.target.proc_start_filetime
            ):
                self.revoke("foreground_or_identity_changed", handback=True)
                return False, "foreground_or_identity_changed"
            if current_fg.dpi != action.monitor_dpi:
                return False, "dpi_changed_resnapshot_required"

            if action.action == "click":
                if action.x is None or action.y is None:
                    return False, "missing_click_coords"
                if not current_fg.rect.contains(action.x, action.y):
                    self.revoke("coord_outside_target_window", handback=True)
                    return False, "coord_outside_target_window"

            self._seen_action_ids.add(action.action_id)
            return True, "ok"

    def record_action_result(
        self,
        action: ActionIR,
        *,
        frame_hash: str = "",
        note: str = "",
    ) -> tuple[bool, str]:
        """Advance counters after execution; auto-stop if UI stays unchanged for N steps."""
        with self._lock:
            if self._state != LeaseState.PLAYING or self._lease is None or action.epoch != self._epoch:
                return False, "stale_epoch"
            lease = self._lease
            lease.steps_done += 1
            lease.last_action_at = self._clock()
            if note:
                lease.summary_items.append(note[:60])

            if frame_hash:
                if frame_hash == lease.last_frame_hash:
                    lease.no_change_streak += 1
                else:
                    lease.no_change_streak = 0
                    lease.last_frame_hash = frame_hash

            self.audit.write(
                "action_executed",
                epoch=self._epoch,
                action_id=action.action_id,
                pet_id=lease.pet_id,
                action=action.action,
                locator=action.locator_kind,
                step=lease.steps_done,
                no_change_streak=lease.no_change_streak,
                text=action.text if action.action == "type_sandbox" else None,
            )

            if lease.no_change_streak >= self.policy.max_no_change_steps:
                self.finish("no_change_loop_guard")
                return False, "no_change_loop_guard"
            if lease.steps_done >= self.policy.max_steps:
                self.finish("max_steps_reached")
                return False, "max_steps_reached"
            return True, "ok"

    def revoke(self, reason: str, *, handback: bool = True) -> int:
        """Idempotent immediate cancellation: bump epoch, drop lease, enter HANDBACK -> IDLE."""
        with self._lock:
            prev_lease = self._lease
            self._epoch += 1
            self._last_reason = reason
            self._lease = None
            self._cooldown_until = self._clock() + self.policy.cooldown_sec
            self._state = LeaseState.HANDBACK if handback else LeaseState.IDLE
            self.audit.write(
                "lease_revoked",
                epoch=self._epoch,
                prev_pet=prev_lease.pet_id if prev_lease else None,
                steps_done=prev_lease.steps_done if prev_lease else 0,
                reason=reason,
            )
            self._emit(self._state, {"reason": reason, "epoch": self._epoch})
            return self._epoch

    def finish(self, reason: str = "completed") -> dict[str, Any] | None:
        """Normal completion: build lightweight report card summary."""
        with self._lock:
            if self._lease is None:
                return None
            lease = self._lease
            report = {
                "pet_id": lease.pet_id,
                "pet_name": PET_PROFILES.get(lease.pet_id, {}).get("name", lease.pet_id),
                "app": lease.target.exe_name,
                "steps_done": lease.steps_done,
                "elapsed_sec": round(max(0.0, self._clock() - lease.started_at), 1),
                "reason": reason,
                "items": lease.summary_items[-3:],
            }
            self._last_report = report
            self._last_reason = reason
            self._epoch += 1
            self._lease = None
            self._cooldown_until = self._clock() + self.policy.cooldown_sec
            self._state = LeaseState.REPORT
            self.audit.write(
                "lease_done",
                epoch=self._epoch,
                pet_id=report["pet_id"],
                steps_done=report["steps_done"],
                elapsed_sec=report["elapsed_sec"],
                reason=reason,
            )
            self._emit(LeaseState.REPORT, report)
            return report

    def settle_idle(self) -> None:
        with self._lock:
            if self._state in {LeaseState.HANDBACK, LeaseState.DONE, LeaseState.REPORT}:
                self._state = LeaseState.IDLE
                self._emit(LeaseState.IDLE, {"reason": "settled"})
