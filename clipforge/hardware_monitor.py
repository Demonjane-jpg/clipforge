"""Live Hardware Monitoring, Model VRAM Compatibility, Memory Management, Performance Profiles & Benchmarks.

Uses zero-subprocess native OS APIs (direct NVML ctypes on Windows/Linux, Win32
GetSystemTimes/GlobalMemoryStatusEx, Linux /proc & /sys/class/hwmon) with clean
fallbacks so 1-second live telemetry runs with negligible CPU overhead.
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
IS_MACOS = sys.platform == "darwin"

_MAX_HISTORY_POINTS = 60
_MAX_BENCHMARK_RUNS = 20
_MAX_JOB_BENCHMARKS = 40

# Accurate peak VRAM & system RAM estimates (GB) for built-in MODEL_SPECS models
_MODEL_VRAM_ESTIMATES: dict[str, tuple[float, float]] = {
    # Video models (peak_vram_gb, rec_ram_gb)
    "wan22_5b": (7.5, 16.0),
    "wan22_i2v": (12.0, 24.0),
    "wan22_remix_i2v": (12.0, 24.0),
    "wan22_smoothmix_i2v": (12.0, 24.0),
    "wan22_t2v": (12.0, 24.0),
    "wan22_s2v": (13.0, 24.0),
    "ltx23": (13.5, 24.0),
    # Image models
    "z_image_turbo": (6.5, 16.0),
    "krea2_turbo": (7.5, 16.0),
    "chroma_hd": (9.5, 16.0),
    "flux2_klein": (7.0, 16.0),
    "flux2_klein_9b": (11.5, 24.0),
    "qwen_edit": (11.0, 24.0),
    "qwen_edit_2511": (12.0, 24.0),
    "lustify_sdxl": (6.5, 16.0),
    "pony_realism": (6.5, 16.0),
    "illustrious_xl": (6.5, 16.0),
    # Audio / Utility models
    "ace_step_music": (10.5, 16.0),
    "ace_step_music_xl": (14.5, 24.0),
    "kokoro_tts": (0.8, 4.0),
    "face_swap": (1.5, 8.0),
    "upscale_ultrasharp": (2.0, 8.0),
    "rife_vfi": (2.5, 8.0),
}

PERFORMANCE_PROFILES: dict[str, dict[str, Any]] = {
    "auto": {
        "id": "auto",
        "label": "Auto-Detected",
        "description": "Uses ClipForge's smart VRAM defaults matched automatically to your GPU.",
        "vram_mode": "auto",
        "reserve_vram_gb": None,
        "auto_free_after_job": False,
        "auto_free_vram_pct": 94.0,
        "auto_free_idle_sec": 0,
    },
    "max_performance": {
        "id": "max_performance",
        "label": "Max Performance",
        "description": "Keeps models resident in VRAM (--highvram) with minimal reserve for fastest back-to-back runs.",
        "vram_mode": "highvram",
        "reserve_vram_gb": 1.0,
        "auto_free_after_job": False,
        "auto_free_vram_pct": 0.0,
        "auto_free_idle_sec": 0,
    },
    "balanced": {
        "id": "balanced",
        "label": "Balanced",
        "description": "Standard VRAM allocation with automatic idle VRAM cleanup after 3 minutes.",
        "vram_mode": "normalvram",
        "reserve_vram_gb": 2.0,
        "auto_free_after_job": False,
        "auto_free_vram_pct": 92.0,
        "auto_free_idle_sec": 180,
    },
    "eco_quiet": {
        "id": "eco_quiet",
        "label": "Eco / Quiet",
        "description": "Lower VRAM pressure and aggressive post-job unloading to keep thermals and fans calm.",
        "vram_mode": "lowvram",
        "reserve_vram_gb": 2.5,
        "auto_free_after_job": True,
        "auto_free_vram_pct": 85.0,
        "auto_free_idle_sec": 60,
    },
    "low_vram": {
        "id": "low_vram",
        "label": "Low-VRAM Safe",
        "description": "Optimized for 6–10 GB GPUs (--lowvram) with automatic model unloading after every job.",
        "vram_mode": "lowvram",
        "reserve_vram_gb": 1.5,
        "auto_free_after_job": True,
        "auto_free_vram_pct": 82.0,
        "auto_free_idle_sec": 30,
    },
    "custom": {
        "id": "custom",
        "label": "Custom",
        "description": "User-tuned VRAM mode, reserve headroom, and automatic memory cleanup thresholds.",
        "vram_mode": "normalvram",
        "reserve_vram_gb": 2.0,
        "auto_free_after_job": False,
        "auto_free_vram_pct": 92.0,
        "auto_free_idle_sec": 180,
    },
}


def _no_window_kwargs() -> dict[str, Any]:
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


# ---------------------------------------------------------------------------
# Direct NVML Ctypes Reader (Zero-Subprocess NVIDIA GPU Telemetry)
# ---------------------------------------------------------------------------
class _NvmlUtil(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvmlReader:
    """Lightweight ctypes binding to NVML (nvml.dll / libnvidia-ml.so.1) with automatic nvidia-smi fallback."""

    def __init__(self) -> None:
        self._lib: Any = None
        self._handle: Any = None
        self._ready = False
        self._name = ""
        self._driver = ""
        self._init_nvml()

    def _init_nvml(self) -> None:
        candidates = (
            [r"C:\Windows\System32\nvml.dll", "nvml.dll"]
            if IS_WINDOWS
            else ["libnvidia-ml.so.1", "libnvidia-ml.so"]
        )
        for cand in candidates:
            try:
                lib = ctypes.CDLL(cand)
                init_fn = getattr(lib, "nvmlInit_v2", None) or getattr(lib, "nvmlInit", None)
                if not init_fn or init_fn() != 0:
                    continue
                get_h = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(lib, "nvmlDeviceGetHandleByIndex", None)
                if not get_h:
                    continue
                handle = ctypes.c_void_p()
                if get_h(ctypes.c_uint(0), ctypes.byref(handle)) != 0:
                    continue
                self._lib = lib
                self._handle = handle
                self._ready = True
                # Static GPU name & driver version
                buf = ctypes.create_string_buffer(128)
                if hasattr(lib, "nvmlDeviceGetName") and lib.nvmlDeviceGetName(handle, buf, ctypes.c_uint(128)) == 0:
                    self._name = buf.value.decode("utf-8", errors="replace").strip()
                dbuf = ctypes.create_string_buffer(80)
                if hasattr(lib, "nvmlSystemGetDriverVersion") and lib.nvmlSystemGetDriverVersion(dbuf, ctypes.c_uint(80)) == 0:
                    self._driver = dbuf.value.decode("utf-8", errors="replace").strip()
                return
            except Exception:
                continue

    def sample(self) -> dict[str, Any] | None:
        if self._ready and self._lib is not None and self._handle is not None:
            try:
                lib = self._lib
                h = self._handle
                util = _NvmlUtil()
                gpu_pct = 0.0
                if hasattr(lib, "nvmlDeviceGetUtilizationRates") and lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(util)) == 0:
                    gpu_pct = float(util.gpu)

                mem = _NvmlMemory()
                vram_used_mb = 0.0
                vram_total_mb = 0.0
                if hasattr(lib, "nvmlDeviceGetMemoryInfo") and lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(mem)) == 0:
                    vram_used_mb = mem.used / (1024.0 * 1024.0)
                    vram_total_mb = mem.total / (1024.0 * 1024.0)

                temp_c: float | None = None
                t_val = ctypes.c_uint()
                if hasattr(lib, "nvmlDeviceGetTemperature") and lib.nvmlDeviceGetTemperature(h, ctypes.c_uint(0), ctypes.byref(t_val)) == 0:
                    temp_c = float(t_val.value)

                power_w: float | None = None
                p_mw = ctypes.c_uint()
                if hasattr(lib, "nvmlDeviceGetPowerUsage") and lib.nvmlDeviceGetPowerUsage(h, ctypes.byref(p_mw)) == 0:
                    power_w = round(p_mw.value / 1000.0, 1)

                power_lim_w: float | None = None
                pl_mw = ctypes.c_uint()
                if hasattr(lib, "nvmlDeviceGetPowerManagementLimit") and lib.nvmlDeviceGetPowerManagementLimit(h, ctypes.byref(pl_mw)) == 0:
                    power_lim_w = round(pl_mw.value / 1000.0, 1)

                fan_pct: float | None = None
                f_val = ctypes.c_uint()
                if hasattr(lib, "nvmlDeviceGetFanSpeed") and lib.nvmlDeviceGetFanSpeed(h, ctypes.byref(f_val)) == 0:
                    fan_pct = float(f_val.value)

                return {
                    "available": True,
                    "vendor": "NVIDIA",
                    "name": self._name or "NVIDIA GPU",
                    "driver_version": self._driver,
                    "util_pct": round(min(100.0, max(0.0, gpu_pct)), 1),
                    "vram_used_mb": round(vram_used_mb, 1),
                    "vram_total_mb": round(vram_total_mb, 1),
                    "vram_pct": round((vram_used_mb / vram_total_mb) * 100.0, 1) if vram_total_mb > 0 else 0.0,
                    "temp_c": round(temp_c, 1) if temp_c is not None else None,
                    "power_w": power_w,
                    "power_limit_w": power_lim_w,
                    "fan_pct": round(fan_pct, 1) if fan_pct is not None else None,
                }
            except Exception:
                pass

        # Fallback: nvidia-smi
        smi = shutil.which("nvidia-smi")
        if smi:
            try:
                res = subprocess.run(
                    [
                        smi,
                        "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,driver_version",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                    **_no_window_kwargs(),
                )
                if res.returncode == 0 and res.stdout.strip():
                    parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
                    if len(parts) >= 7:
                        def _f(s: str) -> float | None:
                            try:
                                return float(s)
                            except ValueError:
                                return None

                        used = _f(parts[2]) or 0.0
                        total = _f(parts[3]) or 0.0
                        return {
                            "available": True,
                            "vendor": "NVIDIA",
                            "name": parts[0],
                            "driver_version": parts[7] if len(parts) > 7 else "",
                            "util_pct": round(_f(parts[1]) or 0.0, 1),
                            "vram_used_mb": round(used, 1),
                            "vram_total_mb": round(total, 1),
                            "vram_pct": round((used / total) * 100.0, 1) if total > 0 else 0.0,
                            "temp_c": _f(parts[4]),
                            "power_w": _f(parts[5]),
                            "power_limit_w": _f(parts[6]),
                            "fan_pct": None,
                        }
            except Exception:
                pass
        return None


# ---------------------------------------------------------------------------
# Zero-Subprocess CPU Utilization, RAM & Thermal Readers
# ---------------------------------------------------------------------------
class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _CpuRamReader:
    def __init__(self) -> None:
        self._prev_idle = 0
        self._prev_total = 0
        self._cpu_name = self._detect_cpu_name()
        self._logical_cores = os.cpu_count() or 1
        # Prime baseline CPU delta
        self.read_cpu_pct()

    @staticmethod
    def _detect_cpu_name() -> str:
        if IS_WINDOWS:
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                    val, _ = winreg.QueryValueEx(k, "ProcessorNameString")
                    if str(val).strip():
                        return " ".join(str(val).split())
            except Exception:
                pass
        elif IS_LINUX:
            try:
                for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.lower().startswith("model name"):
                        _, rhs = line.split(":", 1)
                        if rhs.strip():
                            return " ".join(rhs.split())
            except Exception:
                pass
        return platform.processor() or platform.machine() or "CPU"

    def read_cpu_pct(self) -> float:
        if IS_WINDOWS:
            try:
                idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
                if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                    i_val = (idle.dwHighDateTime << 32) | idle.dwLowDateTime
                    k_val = (kernel.dwHighDateTime << 32) | kernel.dwLowDateTime
                    u_val = (user.dwHighDateTime << 32) | user.dwLowDateTime
                    total = k_val + u_val
                    d_idle = i_val - self._prev_idle
                    d_total = total - self._prev_total
                    self._prev_idle = i_val
                    self._prev_total = total
                    if d_total > 0:
                        busy = max(0.0, min(100.0, (1.0 - (d_idle / d_total)) * 100.0))
                        return round(busy, 1)
            except Exception:
                pass
            return 0.0

        if IS_LINUX:
            try:
                first = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
                nums = [int(x) for x in first[1:8]]
                idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                total = sum(nums)
                d_idle = idle - self._prev_idle
                d_total = total - self._prev_total
                self._prev_idle = idle
                self._prev_total = total
                if d_total > 0:
                    return round(max(0.0, min(100.0, (1.0 - (d_idle / d_total)) * 100.0)), 1)
            except Exception:
                pass
            return 0.0

        try:
            load1 = os.getloadavg()[0]
            return round(min(100.0, (load1 / max(1, self._logical_cores)) * 100.0), 1)
        except Exception:
            return 0.0

    def read_ram(self) -> tuple[float, float, float]:
        """Return `(used_gb, total_gb, pct)`."""
        if IS_WINDOWS:
            try:
                st = _MemoryStatusEx()
                st.dwLength = ctypes.sizeof(_MemoryStatusEx)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                    total_gb = st.ullTotalPhys / (1024.0**3)
                    used_gb = (st.ullTotalPhys - st.ullAvailPhys) / (1024.0**3)
                    pct = (used_gb / total_gb) * 100.0 if total_gb > 0 else 0.0
                    return round(used_gb, 2), round(total_gb, 2), round(pct, 1)
            except Exception:
                pass
            return 0.0, 0.0, 0.0

        if IS_LINUX:
            try:
                info: dict[str, int] = {}
                for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    parts = v.strip().split()
                    if parts and parts[0].isdigit():
                        info[k] = int(parts[0])  # KiB
                total_kb = info.get("MemTotal", 0)
                avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
                if total_kb > 0:
                    total_gb = total_kb / (1024.0 * 1024.0)
                    used_gb = max(0.0, (total_kb - avail_kb) / (1024.0 * 1024.0))
                    return round(used_gb, 2), round(total_gb, 2), round((used_gb / total_gb) * 100.0, 1)
            except Exception:
                pass
        return 0.0, 0.0, 0.0


def probe_cpu_temperature() -> tuple[float | None, str]:
    """Best-effort cross-platform CPU temperature probe -> `(temp_c, source_label)`."""
    if IS_LINUX:
        # 1. hwmon coretemp / k10temp / zenpower
        hwmon_root = Path("/sys/class/hwmon")
        if hwmon_root.exists():
            preferred: list[Path] = []
            fallback: list[Path] = []
            for d in sorted(hwmon_root.glob("hwmon*")):
                try:
                    nm = (d / "name").read_text(encoding="utf-8", errors="ignore").strip().lower()
                except Exception:
                    nm = ""
                if any(k in nm for k in ("coretemp", "k10temp", "zenpower", "cpu", "acpitz")):
                    preferred.append(d)
                else:
                    fallback.append(d)
            for d in [*preferred, *fallback]:
                for tf in sorted(d.glob("temp*_input")):
                    try:
                        val = int(tf.read_text(encoding="utf-8").strip()) / 1000.0
                        if 5.0 < val < 125.0:
                            nm = (d / "name").read_text(encoding="utf-8", errors="ignore").strip()
                            return round(val, 1), f"hwmon ({nm or d.name})"
                    except Exception:
                        continue
        # 2. thermal_zone
        tz_root = Path("/sys/class/thermal")
        if tz_root.exists():
            for tz in sorted(tz_root.glob("thermal_zone*")):
                try:
                    val = int((tz / "temp").read_text(encoding="utf-8").strip()) / 1000.0
                    if 5.0 < val < 125.0:
                        return round(val, 1), tz.name
                except Exception:
                    continue
        return None, "Unavailable"

    if IS_WINDOWS:
        # Check LibreHardwareMonitor -> OpenHardwareMonitor -> ThermalZoneInformation in one fast PowerShell call
        ps = (
            "$r = $null; "
            "foreach ($ns in @('root/LibreHardwareMonitor','root/OpenHardwareMonitor')) { "
            "  try { $s = Get-CimInstance -Namespace $ns -ClassName Sensor -ErrorAction Stop | "
            "    Where-Object { $_.SensorType -eq 'Temperature' -and $_.Name -match 'CPU Package|Core Max|Tctl|Tdie|CPU' } | "
            "    Select-Object -First 1; if ($s -and $s.Value -gt 5 -and $s.Value -lt 125) { $r = \"LHM|$($s.Value)\"; break } } catch {} "
            "}; "
            "if (-not $r) { "
            "  try { $tz = Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation -ErrorAction Stop | Select-Object -First 1; "
            "    if ($tz -and $tz.HighPrecisionTemperature -gt 2000) { $c = [math]::Round(($tz.HighPrecisionTemperature / 10.0) - 273.15, 1); "
            "      if ($c -gt 5 -and $c -lt 125) { $r = \"ACPI|$c\" } } "
            "    elseif ($tz -and $tz.Temperature -gt 200) { $c = [math]::Round($tz.Temperature - 273.15, 1); "
            "      if ($c -gt 5 -and $c -lt 125) { $r = \"ACPI|$c\" } } "
            "  } catch {} "
            "}; "
            "if ($r) { Write-Output $r }"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=4.0,
                check=False,
                **_no_window_kwargs(),
            )
            out = (res.stdout or "").strip()
            if "|" in out:
                src_tag, val_s = out.split("|", 1)
                val = float(val_s)
                if 5.0 < val < 125.0:
                    lbl = "CPU Package (LHM)" if src_tag == "LHM" else "ACPI Thermal Zone"
                    return round(val, 1), lbl
        except Exception:
            pass
        return None, "Unavailable (no OS thermal sensor)"

    return None, "Unavailable"


# ---------------------------------------------------------------------------
# Hardware Settings & Performance Profile State
# ---------------------------------------------------------------------------
@dataclass
class HardwareSettings:
    profile: str = "auto"  # auto | max_performance | balanced | eco_quiet | low_vram | custom
    vram_mode: str = "auto"  # auto | highvram | normalvram | lowvram
    reserve_vram_gb: float = 2.0
    auto_free_after_job: bool = False
    auto_free_vram_pct: float = 92.0  # 0 = disabled
    auto_free_idle_sec: int = 0       # 0 = disabled

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "vram_mode": self.vram_mode,
            "reserve_vram_gb": round(max(0.5, min(12.0, float(self.reserve_vram_gb))), 1),
            "auto_free_after_job": bool(self.auto_free_after_job),
            "auto_free_vram_pct": round(max(0.0, min(99.0, float(self.auto_free_vram_pct))), 1),
            "auto_free_idle_sec": max(0, min(3600, int(self.auto_free_idle_sec))),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> HardwareSettings:
        s = cls()
        if not isinstance(raw, dict):
            return s
        prof = str(raw.get("profile") or "auto")
        if prof in PERFORMANCE_PROFILES:
            s.profile = prof
        vm = str(raw.get("vram_mode") or "auto")
        if vm in ("auto", "highvram", "normalvram", "lowvram"):
            s.vram_mode = vm
        if raw.get("reserve_vram_gb") is not None:
            try:
                s.reserve_vram_gb = max(0.5, min(12.0, float(raw["reserve_vram_gb"])))
            except (TypeError, ValueError):
                pass
        if "auto_free_after_job" in raw:
            s.auto_free_after_job = bool(raw["auto_free_after_job"])
        if raw.get("auto_free_vram_pct") is not None:
            try:
                s.auto_free_vram_pct = max(0.0, min(99.0, float(raw["auto_free_vram_pct"])))
            except (TypeError, ValueError):
                pass
        if raw.get("auto_free_idle_sec") is not None:
            try:
                s.auto_free_idle_sec = max(0, min(3600, int(raw["auto_free_idle_sec"])))
            except (TypeError, ValueError):
                pass
        return s


# ---------------------------------------------------------------------------
# Central HardwareMonitor Service
# ---------------------------------------------------------------------------
class HardwareMonitor:
    """Background 1s live hardware telemetry, compatibility advisor, auto memory manager & benchmarker."""

    def __init__(self, workspace_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self.workspace_dir: Path = workspace_dir or (Path.cwd() / "workspace")
        self._nvml = _NvmlReader()
        self._cpu_ram = _CpuRamReader()

        self.settings = HardwareSettings()
        self._running = False
        self._thread: threading.Thread | None = None

        # Latest sample & rolling 60s sparkline history
        self._latest_gpu: dict[str, Any] = {
            "available": False,
            "vendor": "",
            "name": "No NVIDIA GPU detected",
            "driver_version": "",
            "util_pct": 0.0,
            "vram_used_mb": 0.0,
            "vram_total_mb": 0.0,
            "vram_pct": 0.0,
            "temp_c": None,
            "power_w": None,
            "power_limit_w": None,
            "fan_pct": None,
        }
        self._cpu_util_pct: float = 0.0
        self._cpu_temp_c: float | None = None
        self._cpu_temp_source: str = "Probing…"
        self._last_cpu_temp_ts: float = 0.0
        self._ram_used_gb: float = 0.0
        self._ram_total_gb: float = 0.0
        self._ram_pct: float = 0.0
        self._storage: list[dict[str, Any]] = []
        self._last_sample_ts: float = 0.0

        self._history: dict[str, list[float]] = {
            "gpu_util": [],
            "vram_pct": [],
            "cpu_util": [],
            "ram_pct": [],
            "gpu_temp": [],
            "gpu_power": [],
        }

        # Memory management tracking
        self._last_job_finished_ts: float = 0.0
        self._last_auto_free_ts: float = 0.0
        self._last_free_result: dict[str, Any] | None = None
        self._free_count: int = 0

        # Benchmarks state
        self._bench_running: bool = False
        self._bench_stage: str = ""
        self._bench_pct: float = 0.0
        self._bench_runs: list[dict[str, Any]] = []
        self._job_benchmarks: list[dict[str, Any]] = []

        # Initial synchronous sample so first API call has real data immediately
        self.sample_once(probe_temp=False)

    @property
    def settings_file(self) -> Path:
        return self.workspace_dir / "hardware_settings.json"

    @property
    def benchmarks_file(self) -> Path:
        return self.workspace_dir / "hardware_benchmarks.json"

    def configure_workspace(self, workspace_dir: Path) -> None:
        with self._lock:
            self.workspace_dir = workspace_dir
        self._load_persisted()

    def _load_persisted(self) -> None:
        with self._lock:
            if self.settings_file.exists():
                try:
                    raw = json.loads(self.settings_file.read_text(encoding="utf-8"))
                    self.settings = HardwareSettings.from_dict(raw)
                except Exception:
                    pass
            if self.benchmarks_file.exists():
                try:
                    raw_b = json.loads(self.benchmarks_file.read_text(encoding="utf-8"))
                    if isinstance(raw_b, dict):
                        self._bench_runs = list(raw_b.get("quick_runs") or [])[:_MAX_BENCHMARK_RUNS]
                        self._job_benchmarks = list(raw_b.get("job_runs") or [])[:_MAX_JOB_BENCHMARKS]
                except Exception:
                    pass

    def _save_settings_locked(self) -> None:
        try:
            self.settings_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.settings_file.with_name(f"{self.settings_file.name}.tmp")
            tmp.write_text(json.dumps(self.settings.to_dict(), indent=2), encoding="utf-8")
            tmp.replace(self.settings_file)
        except Exception:
            pass

    def _save_benchmarks_locked(self) -> None:
        try:
            self.benchmarks_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "quick_runs": self._bench_runs[:_MAX_BENCHMARK_RUNS],
                "job_runs": self._job_benchmarks[:_MAX_JOB_BENCHMARKS],
            }
            tmp = self.benchmarks_file.with_name(f"{self.benchmarks_file.name}.tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.benchmarks_file)
        except Exception:
            pass

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._load_persisted()
            self._thread = threading.Thread(
                target=self._poll_loop,
                name="clipforge-hw-monitor",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False

    def _poll_loop(self) -> None:
        while True:
            with self._lock:
                if not self._running:
                    return
            try:
                now = time.monotonic()
                do_temp = (now - self._last_cpu_temp_ts) >= 4.0
                self.sample_once(probe_temp=do_temp)
                self._check_auto_memory_management()
            except Exception:
                pass
            time.sleep(1.0)

    def _read_storage_drives(self) -> list[dict[str, Any]]:
        roots: list[tuple[str, Path]] = []
        try:
            from .download_center import download_center

            roots.append(("Models", download_center.get_effective_root_dir()))
        except Exception:
            pass
        roots.append(("Workspace", self.workspace_dir))

        drives: list[dict[str, Any]] = []
        seen_vols: set[str] = set()
        for label, p in roots:
            probe = p
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            vol_key = (probe.drive.upper() if IS_WINDOWS and probe.drive else str(probe.anchor or probe))
            if vol_key in seen_vols:
                # Merge label onto existing drive entry
                for d in drives:
                    if d["volume"] == vol_key and label not in d["label"]:
                        d["label"] = f"{d['label']} / {label}"
                continue
            seen_vols.add(vol_key)
            try:
                u = shutil.disk_usage(probe)
                used_gb = u.used / (1024.0**3)
                free_gb = u.free / (1024.0**3)
                total_gb = u.total / (1024.0**3)
                pct = (used_gb / total_gb) * 100.0 if total_gb > 0 else 0.0
                drives.append(
                    {
                        "label": label,
                        "volume": vol_key,
                        "path": str(p),
                        "used_gb": round(used_gb, 1),
                        "free_gb": round(free_gb, 1),
                        "total_gb": round(total_gb, 1),
                        "pct": round(pct, 1),
                    }
                )
            except OSError:
                continue
        return drives

    def sample_once(self, *, probe_temp: bool = False) -> None:
        gpu = self._nvml.sample()
        cpu_pct = self._cpu_ram.read_cpu_pct()
        ram_used, ram_total, ram_pct = self._cpu_ram.read_ram()
        drives = self._read_storage_drives()

        cpu_temp: tuple[float | None, str] | None = None
        if probe_temp:
            cpu_temp = probe_cpu_temperature()

        with self._lock:
            if gpu is not None:
                self._latest_gpu = gpu
            self._cpu_util_pct = cpu_pct
            self._ram_used_gb = ram_used
            self._ram_total_gb = ram_total
            self._ram_pct = ram_pct
            self._storage = drives
            if cpu_temp is not None:
                self._cpu_temp_c, self._cpu_temp_source = cpu_temp
                self._last_cpu_temp_ts = time.monotonic()
            self._last_sample_ts = time.time()

            def _push(key: str, val: float) -> None:
                arr = self._history[key]
                arr.append(round(float(val), 1))
                if len(arr) > _MAX_HISTORY_POINTS:
                    del arr[: len(arr) - _MAX_HISTORY_POINTS]

            _push("gpu_util", float(self._latest_gpu.get("util_pct") or 0.0))
            _push("vram_pct", float(self._latest_gpu.get("vram_pct") or 0.0))
            _push("cpu_util", cpu_pct)
            _push("ram_pct", ram_pct)
            _push("gpu_temp", float(self._latest_gpu.get("temp_c") or 0.0))
            _push("gpu_power", float(self._latest_gpu.get("power_w") or 0.0))

    # ------------------------------------------------------------------
    # Profiles & ComfyUI Integration
    # ------------------------------------------------------------------
    def update_profile(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "profile" in patch and patch["profile"] in PERFORMANCE_PROFILES:
                pid = str(patch["profile"])
                self.settings.profile = pid
                if pid != "custom":
                    preset = PERFORMANCE_PROFILES[pid]
                    self.settings.vram_mode = str(preset["vram_mode"])
                    if preset["reserve_vram_gb"] is not None:
                        self.settings.reserve_vram_gb = float(preset["reserve_vram_gb"])
                    self.settings.auto_free_after_job = bool(preset["auto_free_after_job"])
                    self.settings.auto_free_vram_pct = float(preset["auto_free_vram_pct"])
                    self.settings.auto_free_idle_sec = int(preset["auto_free_idle_sec"])
            else:
                # Any manual tweak switches profile to "custom"
                if any(
                    k in patch and patch[k] is not None
                    for k in ("vram_mode", "reserve_vram_gb", "auto_free_after_job", "auto_free_vram_pct", "auto_free_idle_sec")
                ):
                    self.settings.profile = "custom"

            if patch.get("vram_mode") in ("auto", "highvram", "normalvram", "lowvram"):
                self.settings.vram_mode = str(patch["vram_mode"])
            if patch.get("reserve_vram_gb") is not None:
                self.settings.reserve_vram_gb = max(0.5, min(12.0, float(patch["reserve_vram_gb"])))
            if patch.get("auto_free_after_job") is not None:
                self.settings.auto_free_after_job = bool(patch["auto_free_after_job"])
            if patch.get("auto_free_vram_pct") is not None:
                self.settings.auto_free_vram_pct = max(0.0, min(99.0, float(patch["auto_free_vram_pct"])))
            if patch.get("auto_free_idle_sec") is not None:
                self.settings.auto_free_idle_sec = max(0, min(3600, int(patch["auto_free_idle_sec"])))

            self._save_settings_locked()
            return self.settings.to_dict()

    def get_comfyui_launch_args(self, vram_mb: int) -> list[str]:
        """Compute ComfyUI launch VRAM args from active Performance Profile (100% identical to legacy under 'auto')."""
        with self._lock:
            prof = self.settings.profile
            vmode = self.settings.vram_mode
            reserve = self.settings.reserve_vram_gb

        if prof == "auto" or vmode == "auto":
            if vram_mb == 0 or vram_mb <= 10240:
                return ["--lowvram", "--reserve-vram", "1.5"]
            if vram_mb < 22000:
                return ["--reserve-vram", "3.0"]
            return ["--reserve-vram", "2.0"]

        args: list[str] = []
        if vmode == "lowvram":
            args.append("--lowvram")
        elif vmode == "highvram":
            args.append("--highvram")
        elif vmode == "normalvram":
            args.append("--normalvram")
        args.extend(["--reserve-vram", f"{reserve:.1f}"])
        return args

    # ------------------------------------------------------------------
    # Automatic & Manual VRAM Memory Management
    # ------------------------------------------------------------------
    def free_memory_now(self, comfy_url: str | None = None, *, reason: str = "manual") -> dict[str, Any]:
        from .generator import COMFYUI_URL

        base = (comfy_url or COMFYUI_URL).rstrip("/")
        before_mb = float(self._latest_gpu.get("vram_used_mb") or 0.0)
        comfy_ok = False
        try:
            r = httpx.post(
                f"{base}/free",
                json={"unload_models": True, "free_memory": True},
                timeout=5.0,
            )
            comfy_ok = r.status_code == 200
        except Exception:
            comfy_ok = False

        gc.collect()
        # Brief settle so NVML reports freed VRAM accurately
        if comfy_ok:
            time.sleep(0.25)
        self.sample_once(probe_temp=False)
        after_mb = float(self._latest_gpu.get("vram_used_mb") or 0.0)
        freed_mb = max(0.0, round(before_mb - after_mb, 1))

        res = {
            "ok": comfy_ok,
            "reason": reason,
            "before_vram_mb": round(before_mb, 1),
            "after_vram_mb": round(after_mb, 1),
            "freed_vram_mb": freed_mb,
            "timestamp": time.time(),
        }
        with self._lock:
            self._last_free_result = res
            self._last_auto_free_ts = time.monotonic()
            self._free_count += 1
        return res

    def _has_active_generation_jobs(self) -> bool:
        try:
            from .generator import job_manager

            return any(j.get("status") in ("running", "queued") for j in job_manager.list_jobs())
        except Exception:
            return False

    def _check_auto_memory_management(self) -> None:
        with self._lock:
            thresh = self.settings.auto_free_vram_pct
            idle_sec = self.settings.auto_free_idle_sec
            vram_pct = float(self._latest_gpu.get("vram_pct") or 0.0)
            has_gpu = bool(self._latest_gpu.get("available"))
            last_done = self._last_job_finished_ts
            last_free = self._last_auto_free_ts

        if not has_gpu or self._has_active_generation_jobs():
            return

        now = time.monotonic()
        # Cooldown 45s between automatic cleanups
        if (now - last_free) < 45.0:
            return

        if thresh > 0.0 and vram_pct >= thresh:
            self.free_memory_now(reason=f"threshold ({vram_pct:.0f}% >= {thresh:.0f}%)")
            return

        if idle_sec > 0 and last_done > 0.0 and (now - last_done) >= idle_sec and vram_pct > 25.0:
            if last_free < last_done:
                self.free_memory_now(reason=f"idle ({idle_sec}s)")

    # ------------------------------------------------------------------
    # Model Compatibility Warnings & Estimated VRAM Requirements
    # ------------------------------------------------------------------
    def build_model_compatibility(self, *, vram_mb_override: float | None = None, ram_gb_override: float | None = None) -> list[dict[str, Any]]:
        from .generator import MODEL_SPECS, get_model_availability

        with self._lock:
            has_gpu = bool(self._latest_gpu.get("available")) if vram_mb_override is None else (vram_mb_override > 0)
            total_vram_gb = (
                (vram_mb_override / 1024.0)
                if vram_mb_override is not None
                else (float(self._latest_gpu.get("vram_total_mb") or 0.0) / 1024.0)
            )
            free_vram_gb = max(
                0.0,
                (
                    total_vram_gb
                    if vram_mb_override is not None
                    else (
                        (float(self._latest_gpu.get("vram_total_mb") or 0.0) - float(self._latest_gpu.get("vram_used_mb") or 0.0))
                        / 1024.0
                    )
                ),
            )
            total_ram_gb = ram_gb_override if ram_gb_override is not None else self._ram_total_gb

        try:
            avail = get_model_availability()
        except Exception:
            avail = {}

        out: list[dict[str, Any]] = []
        for mid, spec in MODEL_SPECS.items():
            kind = str(spec.get("kind") or "image")
            disk_gb = round(sum(float(f["size_gb"]) for f in spec["files"]), 2)
            est_vram, est_ram = _MODEL_VRAM_ESTIMATES.get(mid, (max(4.0, round(disk_gb * 0.75, 1)), max(12.0, round(disk_gb * 1.4, 1))))
            ready = bool(avail.get(mid, {}).get("ready"))

            status = "optimal"
            warning: str | None = None
            recommended_alt: str | None = None

            if kind == "utility" and mid in ("kokoro_tts", "face_swap"):
                status = "optimal"
                warning = None
            elif not has_gpu or total_vram_gb <= 0.1:
                status = "warning"
                warning = f"Requires NVIDIA GPU (~{est_vram:.1f} GB VRAM). CPU fallback will be very slow."
            elif total_vram_gb >= est_vram + 1.0:
                status = "optimal"
                if free_vram_gb < est_vram * 0.75 and vram_mb_override is None:
                    warning = f"Fits in {total_vram_gb:.0f} GB GPU, but only {free_vram_gb:.1f} GB VRAM currently free — click Free VRAM."
            elif total_vram_gb >= est_vram * 0.65:
                status = "tight"
                warning = f"Needs ~{est_vram:.1f} GB VRAM (you have {total_vram_gb:.1f} GB). Enable Low-VRAM Safe profile for smooth offload."
            else:
                status = "warning"
                warning = f"Exceeds your {total_vram_gb:.1f} GB VRAM (est. {est_vram:.1f} GB required). High risk of OOM or heavy swapping."
                if kind == "video":
                    recommended_alt = "wan22_5b"
                elif kind == "image":
                    recommended_alt = "z_image_turbo"
                elif kind == "audio":
                    recommended_alt = "ace_step_music"

            if total_ram_gb > 0 and total_ram_gb < est_ram and status == "optimal":
                status = "tight"
                warning = f"System RAM ({total_ram_gb:.0f} GB) is below recommended {est_ram:.0f} GB for smooth weight loading."

            out.append(
                {
                    "id": mid,
                    "name": str(spec.get("display_name") or mid),
                    "kind": kind,
                    "ready": ready,
                    "disk_gb": disk_gb,
                    "est_vram_gb": round(est_vram, 1),
                    "est_ram_gb": round(est_ram, 1),
                    "status": status,  # optimal | tight | warning
                    "warning": warning,
                    "recommended_alt": recommended_alt,
                }
            )

        rank = {"warning": 0, "tight": 1, "optimal": 2}
        out.sort(key=lambda x: (rank.get(x["status"], 9), not x["ready"], x["name"].lower()))
        return out

    # ------------------------------------------------------------------
    # Performance Benchmarks (Quick Rig Benchmark + Real AI Job Log)
    # ------------------------------------------------------------------
    def record_job_benchmark(
        self,
        *,
        model_id: str,
        kind: str,
        duration_sec: float,
        steps: int | None = None,
    ) -> None:
        with self._lock:
            self._last_job_finished_ts = time.monotonic()
            entry = {
                "id": uuid.uuid4().hex[:10],
                "model_id": model_id,
                "kind": kind,
                "duration_sec": round(max(0.01, float(duration_sec)), 2),
                "steps": int(steps) if steps else None,
                "sec_per_step": round(float(duration_sec) / steps, 2) if (steps and steps > 0) else None,
                "vram_used_mb": round(float(self._latest_gpu.get("vram_used_mb") or 0.0), 1),
                "gpu_temp_c": self._latest_gpu.get("temp_c"),
                "gpu_power_w": self._latest_gpu.get("power_w"),
                "timestamp": time.time(),
            }
            self._job_benchmarks.insert(0, entry)
            del self._job_benchmarks[_MAX_JOB_BENCHMARKS:]
            self._save_benchmarks_locked()
            auto_free = self.settings.auto_free_after_job

        if auto_free:
            threading.Thread(target=lambda: self.free_memory_now(reason="post-job profile"), daemon=True).start()

    def start_quick_benchmark(self) -> dict[str, Any]:
        with self._lock:
            if self._bench_running:
                return {"started": False, "running": True, "stage": self._bench_stage, "pct": self._bench_pct}
            self._bench_running = True
            self._bench_stage = "Starting benchmark…"
            self._bench_pct = 5.0

        threading.Thread(target=self._run_benchmark_worker, name="clipforge-hw-bench", daemon=True).start()
        return {"started": True, "running": True, "stage": "Starting benchmark…", "pct": 5.0}

    def _run_benchmark_worker(self) -> None:
        try:
            # 1. CPU Compute Throughput (SHA-256 + float math)
            with self._lock:
                self._bench_stage = "Benchmarking CPU compute…"
                self._bench_pct = 20.0
            t0 = time.perf_counter()
            payload = os.urandom(2 * 1024 * 1024)
            for _ in range(40):
                hashlib.sha256(payload).digest()
            cpu_dt = max(0.001, time.perf_counter() - t0)
            cpu_mbps = round((40 * 2.0) / cpu_dt, 1)

            # 2. System RAM Bandwidth (copy throughput)
            with self._lock:
                self._bench_stage = "Benchmarking RAM bandwidth…"
                self._bench_pct = 45.0
            t1 = time.perf_counter()
            buf_size_mb = 64
            try:
                import numpy as np

                arr_a = np.ones((buf_size_mb * 256 * 1024,), dtype=np.float32)
                arr_b = np.empty_like(arr_a)
                for _ in range(4):
                    np.copyto(arr_b, arr_a)
                del arr_a, arr_b
                ram_gbps = round((4 * buf_size_mb * 4 / 1024.0) / max(0.001, time.perf_counter() - t1), 2)
            except Exception:
                ba = bytearray(buf_size_mb * 1024 * 1024)
                for _ in range(4):
                    _ = bytes(ba)
                del ba
                ram_gbps = round((4 * buf_size_mb / 1024.0) / max(0.001, time.perf_counter() - t1), 2)

            # 3. Storage Sequential Write / Read (64 MB temp file on workspace drive)
            with self._lock:
                self._bench_stage = "Benchmarking storage read/write…"
                self._bench_pct = 70.0
            bench_file = self.workspace_dir / f".hw_bench_{uuid.uuid4().hex[:6]}.tmp"
            bench_file.parent.mkdir(parents=True, exist_ok=True)
            chunk = b"\xA5" * (1024 * 1024)
            sz_mb = 48
            write_mbps = 0.0
            read_mbps = 0.0
            try:
                tw = time.perf_counter()
                with open(bench_file, "wb") as fh:
                    for _ in range(sz_mb):
                        fh.write(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
                write_mbps = round(sz_mb / max(0.001, time.perf_counter() - tw), 1)

                tr = time.perf_counter()
                with open(bench_file, "rb") as fh:
                    while fh.read(4 * 1024 * 1024):
                        pass
                read_mbps = round(sz_mb / max(0.001, time.perf_counter() - tr), 1)
            finally:
                try:
                    if bench_file.exists():
                        bench_file.unlink()
                except OSError:
                    pass

            # 4. FFmpeg Video Encode FPS (NVENC if available, else libx264)
            with self._lock:
                self._bench_stage = "Benchmarking video encoder…"
                self._bench_pct = 88.0
            encode_fps = 0.0
            encode_codec = "none"
            if shutil.which("ffmpeg"):
                has_nv = bool(self._latest_gpu.get("available"))
                codecs = ["h264_nvenc", "libx264"] if has_nv else ["libx264"]
                for codec in codecs:
                    te = time.perf_counter()
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "testsrc2=size=1280x720:rate=30:duration=2",
                        "-c:v",
                        codec,
                        "-f",
                        "null",
                        "-",
                    ]
                    pr = subprocess.run(cmd, capture_output=True, timeout=15, check=False, **_no_window_kwargs())
                    if pr.returncode == 0:
                        encode_fps = round(60.0 / max(0.05, time.perf_counter() - te), 1)
                        encode_codec = codec
                        break

            # Composite AI Studio Readiness Score (0..100)
            vram_gb = float(self._latest_gpu.get("vram_total_mb") or 0.0) / 1024.0
            gpu_pts = min(45.0, (vram_gb / 24.0) * 45.0)
            cpu_pts = min(20.0, (cpu_mbps / 1200.0) * 20.0)
            ram_pts = min(15.0, (min(self._ram_total_gb, 64.0) / 32.0) * 10.0 + min(5.0, (ram_gbps / 20.0) * 5.0))
            disk_pts = min(10.0, (min(read_mbps, 2000.0) / 1000.0) * 10.0)
            enc_pts = min(10.0, (min(encode_fps, 240.0) / 120.0) * 10.0) if encode_fps > 0 else 5.0
            score = int(round(max(10.0, min(100.0, gpu_pts + cpu_pts + ram_pts + disk_pts + enc_pts))))
            rating = "Workstation" if score >= 85 else ("High-End" if score >= 68 else ("Capable" if score >= 48 else "Entry / Low-VRAM"))

            result = {
                "id": uuid.uuid4().hex[:10],
                "timestamp": time.time(),
                "score": score,
                "rating": rating,
                "gpu_name": str(self._latest_gpu.get("name") or "CPU-only"),
                "vram_gb": round(vram_gb, 1),
                "cpu_hash_mbps": cpu_mbps,
                "ram_bandwidth_gbps": ram_gbps,
                "storage_write_mbps": write_mbps,
                "storage_read_mbps": read_mbps,
                "encode_fps": encode_fps,
                "encode_codec": encode_codec,
            }
            with self._lock:
                self._bench_runs.insert(0, result)
                del self._bench_runs[_MAX_BENCHMARK_RUNS:]
                self._save_benchmarks_locked()
        finally:
            with self._lock:
                self._bench_running = False
                self._bench_stage = "Done"
                self._bench_pct = 100.0

    def clear_benchmarks(self) -> int:
        with self._lock:
            n = len(self._bench_runs) + len(self._job_benchmarks)
            self._bench_runs.clear()
            self._job_benchmarks.clear()
            self._save_benchmarks_locked()
            return n

    # ------------------------------------------------------------------
    # Unified Snapshot API
    # ------------------------------------------------------------------
    def _recommended_profile_locked(self) -> tuple[str, str]:
        vram_gb = float(self._latest_gpu.get("vram_total_mb") or 0.0) / 1024.0
        if vram_gb >= 22.0:
            return "Workstation (24GB+)", "max_performance"
        if vram_gb >= 14.0:
            return "High-End (16GB)", "balanced"
        if vram_gb >= 7.5:
            return "Mid-Range (8–12GB)", "low_vram"
        return "Entry / CPU", "low_vram"

    def get_snapshot(self, *, include_compatibility: bool = True) -> dict[str, Any]:
        with self._lock:
            gpu = dict(self._latest_gpu)
            tier_label, rec_prof = self._recommended_profile_locked()
            specs = {
                "gpu_name": gpu.get("name") or "No NVIDIA GPU detected",
                "gpu_available": bool(gpu.get("available")),
                "gpu_driver": gpu.get("driver_version") or "",
                "vram_total_gb": round(float(gpu.get("vram_total_mb") or 0.0) / 1024.0, 2),
                "cpu_name": self._cpu_ram._cpu_name,
                "cpu_threads": self._cpu_ram._logical_cores,
                "ram_total_gb": self._ram_total_gb,
                "platform": sys.platform,
                "hardware_tier": tier_label,
                "recommended_profile": rec_prof,
            }
            readings = {
                "gpu_util_pct": float(gpu.get("util_pct") or 0.0),
                "vram_used_gb": round(float(gpu.get("vram_used_mb") or 0.0) / 1024.0, 2),
                "vram_total_gb": round(float(gpu.get("vram_total_mb") or 0.0) / 1024.0, 2),
                "vram_used_mb": float(gpu.get("vram_used_mb") or 0.0),
                "vram_total_mb": float(gpu.get("vram_total_mb") or 0.0),
                "vram_pct": float(gpu.get("vram_pct") or 0.0),
                "gpu_temp_c": gpu.get("temp_c"),
                "gpu_power_w": gpu.get("power_w"),
                "gpu_power_limit_w": gpu.get("power_limit_w"),
                "gpu_fan_pct": gpu.get("fan_pct"),
                "cpu_util_pct": self._cpu_util_pct,
                "cpu_temp_c": self._cpu_temp_c,
                "cpu_temp_source": self._cpu_temp_source,
                "ram_used_gb": self._ram_used_gb,
                "ram_total_gb": self._ram_total_gb,
                "ram_pct": self._ram_pct,
                "storage": list(self._storage),
                "timestamp": self._last_sample_ts,
            }
            history = {k: list(v) for k, v in self._history.items()}
            settings_d = self.settings.to_dict()
            mem_mgmt = {
                "free_count": self._free_count,
                "last_free": dict(self._last_free_result) if self._last_free_result else None,
            }
            bench = {
                "running": self._bench_running,
                "stage": self._bench_stage,
                "pct": self._bench_pct,
                "quick_runs": list(self._bench_runs),
                "job_runs": list(self._job_benchmarks),
            }

        compat = self.build_model_compatibility() if include_compatibility else []
        warn_cnt = sum(1 for c in compat if c["status"] == "warning")
        tight_cnt = sum(1 for c in compat if c["status"] == "tight")

        return {
            "specs": specs,
            "readings": readings,
            "history": history,
            "settings": settings_d,
            "profiles": list(PERFORMANCE_PROFILES.values()),
            "memory_mgmt": mem_mgmt,
            "benchmarks": bench,
            "compatibility": compat,
            "compat_warning_count": warn_cnt,
            "compat_tight_count": tight_cnt,
        }


hardware_monitor = HardwareMonitor()
