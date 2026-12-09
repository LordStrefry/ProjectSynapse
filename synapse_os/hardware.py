"""Hardware and tool detection, and local-model recommendations.

Used by ``synapse doctor`` and the System Status panel. Everything here is read-only and local:
no network access except an optional probe of a local Ollama server on 127.0.0.1.
"""

from __future__ import annotations

import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

GIB = 1024 ** 3

TOOLS = {
    "ollama": "Local LLM runtime (free) - https://ollama.com",
    "claude": "Claude Code CLI (uses your Claude plan when signed in with a subscription)",
    "tesseract": "OCR for scanned PDFs and images (optional)",
    "ffmpeg": "Audio conversion for voice transcription (optional)",
    "git": "Version history for your vault (optional)",
    "tailscale": "Private network for iPhone access (optional, free personal plan)",
    "piper": "Local neural text-to-speech (optional)",
    "node": "Only needed to rebuild the web interface from source",
}


def _run(cmd: list[str], timeout: float = 5.0) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.returncode == 0:
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def cpu_info() -> dict:
    name = platform.processor() or ""
    system = platform.system()
    if system == "Linux":
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    name = line.split(":", 1)[1].strip()
                    break
        except OSError:
            pass
    elif system == "Darwin":
        name = _run(["sysctl", "-n", "machdep.cpu.brand_string"]) or name
    elif system == "Windows":
        try:
            import winreg  # type: ignore

            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            name = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except Exception:
            pass
    return {"name": name or "unknown", "logical_cores": os.cpu_count() or 1, "arch": platform.machine()}


def memory_info() -> dict:
    total = available = None
    system = platform.system()
    try:
        if system == "Linux":
            values = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, _, rest = line.partition(":")
                values[key] = int(rest.strip().split()[0]) * 1024
            total, available = values.get("MemTotal"), values.get("MemAvailable")
            # Respect container memory limits (cgroup v2) when they are lower than the host's RAM.
            limit_file = Path("/sys/fs/cgroup/memory.max")
            if limit_file.exists():
                raw = limit_file.read_text().strip()
                if raw.isdigit() and total and int(raw) < total:
                    total = int(raw)
        elif system == "Windows":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                total, available = int(stat.ullTotalPhys), int(stat.ullAvailPhys)
        elif system == "Darwin":
            raw = _run(["sysctl", "-n", "hw.memsize"])
            total = int(raw) if raw and raw.isdigit() else None
    except Exception:
        pass
    return {"total_gb": round(total / GIB, 1) if total else None,
            "available_gb": round(available / GIB, 1) if available else None}


def gpu_info() -> list[dict]:
    gpus: list[dict] = []
    if shutil.which("nvidia-smi"):
        out = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
        for line in (out or "").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                try:
                    vram = round(float(parts[1]) / 1024, 1)
                except ValueError:
                    vram = None
                gpus.append({"name": parts[0], "vram_gb": vram, "vendor": "nvidia", "cuda": True})
    system = platform.system()
    if system == "Darwin" and platform.machine() == "arm64":
        mem = memory_info()["total_gb"]
        gpus.append({"name": "Apple Silicon GPU (unified memory)", "vram_gb": mem, "vendor": "apple",
                     "unified_memory": True})
    elif system == "Windows" and not gpus:
        out = _run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"], timeout=10)
        for line in (out or "").splitlines():
            if line.strip():
                vendor = "amd" if re.search(r"AMD|Radeon", line, re.I) else "intel" if "Intel" in line else "other"
                # Win32 reports VRAM capped at 4 GB, so it is not used for recommendations.
                gpus.append({"name": line.strip(), "vram_gb": None, "vendor": vendor})
    return gpus


def disk_info(path: Path) -> dict:
    try:
        target = path if path.exists() else path.parent
        usage = shutil.disk_usage(target)
        return {"path": str(target), "free_gb": round(usage.free / GIB, 1), "total_gb": round(usage.total / GIB, 1)}
    except OSError:
        return {"path": str(path), "free_gb": None, "total_gb": None}


def tool_info() -> dict:
    return {name: {"found": bool(shutil.which(name)), "path": shutil.which(name), "purpose": purpose}
            for name, purpose in TOOLS.items()}


def recommend_models(ram_gb: float | None, gpus: list[dict]) -> dict:
    """Suggest open-weight models for Ollama.

    Recommendations favour permissively licensed (Apache-2.0) models. Model names follow the Ollama
    library naming at the time of writing; verify them with ``ollama list``/the library page before
    pulling, because the catalogue changes often.
    """
    vram = max((g.get("vram_gb") or 0) for g in gpus) if gpus else 0
    unified = any(g.get("unified_memory") for g in gpus)
    ram = ram_gb or 8
    if unified:
        vram = ram * 0.65  # macOS lets the GPU use roughly two thirds of unified memory
    if vram >= 20:
        tier, chat, light, note = "high", "qwen3:30b-a3b", "qwen3:4b", "GPU with plenty of memory"
    elif vram >= 11:
        tier, chat, light, note = "high", "qwen3:14b", "qwen3:4b", "GPU acceleration"
    elif vram >= 7:
        tier, chat, light, note = "medium", "qwen3:8b", "qwen3:4b", "GPU acceleration"
    elif ram >= 30:
        tier, chat, light, note = "medium", "qwen3:30b-a3b", "qwen3:4b", (
            "CPU only: a mixture-of-experts model keeps answers reasonably fast with enough RAM")
    elif ram >= 15:
        tier, chat, light, note = "low", "qwen3:4b", "qwen3:1.7b", "CPU only: small models keep latency tolerable"
    elif ram >= 7:
        tier, chat, light, note = "minimal", "qwen3:1.7b", "qwen3:1.7b", "Limited memory: very small models only"
    else:
        tier, chat, light, note = "none", "", "", "Not enough memory for useful local models; SYNAPSE runs in extractive mode"
    return {
        "tier": tier, "chat_model": chat, "light_model": light, "embed_model": "nomic-embed-text" if chat else "",
        "rationale": note,
        "alternatives": ["gpt-oss:20b (needs ~16 GB)", "gemma3:12b", "llama3.1:8b"] if chat else [],
        "verify_note": "Model names change often. Check the Ollama library before pulling.",
    }


def probe_ollama(base_url: str, timeout: float = 2.0) -> dict:
    """Ask a local Ollama server which models are installed. Never contacts the internet."""
    import httpx

    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            version = client.get(f"{base_url.rstrip('/')}/api/version").json().get("version")
            models = client.get(f"{base_url.rstrip('/')}/api/tags").json().get("models", [])
        return {"reachable": True, "version": version,
                "models": [{"name": m.get("name"), "size_gb": round((m.get("size") or 0) / GIB, 1)} for m in models]}
    except Exception as exc:  # noqa: BLE001 - any failure simply means "not available"
        return {"reachable": False, "error": type(exc).__name__}


def detect(home: Path | None = None, vault: Path | None = None, ollama_url: str | None = None) -> dict:
    mem = memory_info()
    gpus = gpu_info()
    report = {
        "os": {"system": platform.system(), "release": platform.release(), "version": platform.version(),
               "machine": platform.machine()},
        "python": sys.version.split()[0],
        "cpu": cpu_info(),
        "memory": mem,
        "gpus": gpus,
        "disk": {"home": disk_info(home) if home else None, "vault": disk_info(vault) if vault else None},
        "tools": tool_info(),
        "recommendation": recommend_models(mem.get("total_gb"), gpus),
    }
    if ollama_url:
        report["ollama"] = probe_ollama(ollama_url)
    return report
