"""When background research may run: the schedule window, power, idleness, full-screen apps and system load.

Every reading says where it came from. A reading that this computer cannot provide is reported as unknown, and an
unknown reading never counts as permission: if you asked for research only while the computer is idle and idleness
cannot be measured here, background research waits (the status explains why).

Readings:

* CPU, memory and battery: ``psutil`` (Windows, macOS, Linux).
* GPU load and temperature: ``nvidia-smi`` when an NVIDIA driver is installed.
* Idle time: Windows ``GetLastInputInfo``. Other systems: unknown.
* Full-screen game or presentation: Windows ``SHQueryUserNotificationState``. Other systems: unknown.

The Windows readings are implemented with ``ctypes`` and have not been tested on Windows yet.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

QUEUES = {"interactive": "Interactive", "background": "Background learning", "deep": "Deep research",
          "ingest": "Document imports"}


@dataclass
class Reading:
    cpu_percent: float | None = None
    memory_percent: float | None = None
    on_battery: bool | None = None
    battery_percent: float | None = None
    idle_seconds: float | None = None
    fullscreen: bool | None = None
    fullscreen_detail: str | None = None
    gpu: list[dict] = field(default_factory=list)
    gpu_source: str | None = None
    taken: float = 0.0

    def as_dict(self) -> dict:
        out = asdict(self)
        out.pop("taken", None)
        return out


def _psutil():
    try:
        import psutil  # noqa: PLC0415 - optional at import time so SYNAPSE still starts without it

        return psutil
    except ImportError:  # pragma: no cover - psutil is a declared dependency
        return None


def _windows_idle_seconds() -> float | None:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    millis = ctypes.windll.kernel32.GetTickCount() - info.dwTime
    return max(0.0, millis / 1000.0)


# SHQueryUserNotificationState results: 2 busy (full-screen app), 3 running a Direct3D full-screen app (games),
# 4 presentation mode. 5 (Windows Store app) and 1, 6, 7 (screen saver, quiet time, accepts notifications) are not.
_QUNS = {2: "a full-screen application", 3: "a full-screen game (Direct3D)", 4: "presentation mode"}


def _windows_fullscreen() -> tuple[bool | None, str | None]:  # pragma: no cover - Windows only
    import ctypes

    state = ctypes.c_int(0)
    try:
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    except (AttributeError, OSError):
        return None, None
    if hr != 0:
        return None, None
    detail = _QUNS.get(state.value)
    return detail is not None, detail


def _nvidia() -> list[dict] | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=4,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    gpus = []
    for line in out.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 5:
            continue

        def num(value):
            try:
                return float(value)
            except ValueError:
                return None

        gpus.append({"name": parts[0], "utilization_percent": num(parts[1]), "temperature_c": num(parts[2]),
                     "memory_used_mb": num(parts[3]), "memory_total_mb": num(parts[4])})
    return gpus


class Sensors:
    """Cached system readings (taking them costs a little; they are refreshed at most every few seconds)."""

    def __init__(self, ttl: float = 5.0):
        self.ttl = ttl
        self._lock = threading.Lock()
        self._last: Reading | None = None
        self._cpu_primed = False

    def read(self, *, fresh: bool = False) -> Reading:
        with self._lock:
            if not fresh and self._last and time.monotonic() - self._last.taken < self.ttl:
                return self._last
            reading = Reading(taken=time.monotonic())
            ps = _psutil()
            if ps is not None:
                try:
                    reading.cpu_percent = ps.cpu_percent(interval=None if self._cpu_primed else 0.2)
                    self._cpu_primed = True
                    reading.memory_percent = ps.virtual_memory().percent
                    battery = ps.sensors_battery() if hasattr(ps, "sensors_battery") else None
                    if battery is not None:
                        reading.on_battery = not battery.power_plugged
                        reading.battery_percent = battery.percent
                    else:
                        reading.on_battery = False  # no battery: a desktop computer on mains power
                except Exception:  # noqa: BLE001 - a sensor failure must not stop SYNAPSE
                    log.debug("psutil reading failed", exc_info=True)
            if os.name == "nt":  # pragma: no cover - Windows only
                try:
                    reading.idle_seconds = _windows_idle_seconds()
                except Exception:  # noqa: BLE001
                    reading.idle_seconds = None
                try:
                    reading.fullscreen, reading.fullscreen_detail = _windows_fullscreen()
                except Exception:  # noqa: BLE001
                    reading.fullscreen = None
            gpus = _nvidia()
            if gpus is not None:
                reading.gpu, reading.gpu_source = gpus, "nvidia-smi"
            self._last = reading
            return reading


def parse_hhmm(value: str) -> tuple[int, int]:
    hours, minutes = value.split(":")
    return max(0, min(23, int(hours))), max(0, min(59, int(minutes)))


def in_window(now: datetime, start: str, end: str) -> bool:
    """Whether local time ``now`` is inside the daily window [start, end) (which may cross midnight)."""
    sh, sm = parse_hhmm(start)
    eh, em = parse_hhmm(end)
    minutes = now.hour * 60 + now.minute
    a, b = sh * 60 + sm, eh * 60 + em
    if a == b:
        return True
    return a <= minutes < b if a < b else (minutes >= a or minutes < b)


def next_window_start(now: datetime, start: str, end: str, days: list[int] | None = None) -> datetime:
    """The next moment (local time) the window opens, or ``now`` if it is open already."""
    days = days if days else list(range(7))
    if in_window(now, start, end) and now.weekday() in days:
        return now
    sh, sm = parse_hhmm(start)
    for offset in range(0, 8):
        day = (now + timedelta(days=offset)).replace(hour=sh, minute=sm, second=0, microsecond=0)
        if day > now and day.weekday() in days:
            return day
    return now + timedelta(days=1)


def schedule_allows(cfg, now: datetime) -> tuple[bool, str]:
    if cfg.schedule == "always":
        return True, "the schedule allows research at any time"
    if cfg.schedule == "weekends":
        ok = now.weekday() >= 5
        return ok, "it is the weekend" if ok else "background research is set to run at weekends"
    days = cfg.days if cfg.schedule == "custom" else list(range(7))
    window = f"{cfg.window_start}–{cfg.window_end}"
    if now.weekday() not in days:
        return False, "today is not one of the research days you chose"
    if in_window(now, cfg.window_start, cfg.window_end):
        return True, f"inside the research window ({window})"
    return False, f"outside the research window ({window})"


def evaluate(cfg, queue: str, reading: Reading, *, now: datetime | None = None, force: bool = False) -> dict:
    """Whether a task in ``queue`` may run now. Returns {"ok", "reasons": [{"check", "ok", "detail"}]}."""
    now = now or datetime.now().astimezone()
    checks: list[dict] = []

    def add(check: str, ok: bool, detail: str) -> None:
        checks.append({"check": check, "ok": ok, "detail": detail})

    # Document imports are your own request and use no outside service, so they do not depend on the research
    # queue being switched on, and (unless you chose otherwise) not on the research window, power or idleness. The
    # computer's own use below (full-screen games, processor, memory, graphics) still comes first.
    imports_free = queue == "ingest" and not getattr(cfg, "imports_follow_schedule", False)
    if not cfg.enabled and queue != "ingest":
        add("enabled", False, "the research queue is switched off")
        return {"ok": False, "reasons": checks}
    interactive = queue == "interactive" or imports_free or force  # not bound to the schedule window, power or idleness
    if interactive:
        add("schedule", True, "runs as soon as possible" if queue == "interactive" else
            "document imports run whenever the computer is free" if imports_free else "you chose Run now")
    else:
        ok, why = schedule_allows(cfg, now)
        add("schedule", ok, why)
    if cfg.only_on_ac_power and not interactive:
        if reading.on_battery is None:
            add("power", False, "cannot tell whether this computer is plugged in")
        else:
            add("power", not reading.on_battery,
                "on battery power" if reading.on_battery else "plugged in (or no battery)")
    if cfg.only_when_idle and not interactive:
        if reading.idle_seconds is None:
            add("idle", False, "idle time cannot be measured on this system, and you asked for research only "
                               "while the computer is idle")
        else:
            idle_min = reading.idle_seconds / 60
            add("idle", idle_min >= cfg.idle_minutes, f"no input for {idle_min:.0f} min (needs {cfg.idle_minutes})")
    # The computer's own use comes first, for every queue: only Run now overrides these checks.
    if cfg.pause_when_fullscreen and not force and reading.fullscreen:
        add("fullscreen", False, f"{reading.fullscreen_detail or 'a full-screen application'} is running")
    if not force:
        if reading.cpu_percent is not None and reading.cpu_percent > cfg.max_cpu_percent:
            add("cpu", False, f"processor busy ({reading.cpu_percent:.0f}% > {cfg.max_cpu_percent}%)")
        if reading.memory_percent is not None and reading.memory_percent > cfg.max_memory_percent:
            add("memory", False, f"memory in use {reading.memory_percent:.0f}% > {cfg.max_memory_percent}%")
        for gpu in reading.gpu:
            util, temp = gpu.get("utilization_percent"), gpu.get("temperature_c")
            if util is not None and util > cfg.max_gpu_percent:
                add("gpu", False, f"{gpu['name']} busy ({util:.0f}% > {cfg.max_gpu_percent}%), probably a game")
            if temp is not None and temp > cfg.max_gpu_temperature_c:
                add("gpu-temperature", False, f"{gpu['name']} at {temp:.0f} °C (limit {cfg.max_gpu_temperature_c} °C)")
    return {"ok": all(c["ok"] for c in checks), "reasons": checks}
