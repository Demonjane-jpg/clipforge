"""Live Hardware Monitoring, Model VRAM Compatibility, Memory Management, Performance Profiles & Benchmarks.

Supports NVIDIA, AMD, Intel, Apple, and other hardware through platform-specific
monitoring providers:
- NVIDIA: Direct NVML ctypes (nvml.dll / libnvidia-ml.so.1) with nvidia-smi fallback
- AMD: Linux DRM/sysfs (amdgpu + hwmon), ROCm (amd-smi / rocm-smi), Windows WDDM (+ LHM/OHM if present)
- Intel: Linux DRM/sysfs (xe / i915 + hwmon), Intel xpu-smi, Windows WDDM (+ LHM/OHM if present)
- Apple & Other: macOS IOKit (IOAccelerator) + system_profiler, generic Linux DRM/sysfs, Windows WDDM
- CPU & RAM: Win32 Kernel API, Linux /proc & /sys/class/hwmon, macOS sysctl/vm_stat

All unavailable measurements are returned honestly as None (JSON null) rather than
substituting simulated data or misleading zero values.
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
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


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if (f == f and abs(f) != float("inf")) else None
    s = str(val).strip()
    if not s:
        return None
    low = s.lower()
    if low in ("n/a", "[n/a]", "na", "none", "null", "unknown", "[not supported]", "not supported", "-"):
        return None
    # Strip trailing units like "%", "C", "W", "MiB", "MB", "GB"
    m = re.match(r"^(-?\d+(?:\.\d+)?)", s)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _normalize_vendor(name: str = "", pci_vendor_id: str = "") -> str:
    vid = (pci_vendor_id or "").strip().lower()
    if vid in ("0x10de", "10de", "ven_10de"):
        return "NVIDIA"
    if vid in ("0x1002", "1002", "ven_1002", "0x1022", "1022", "ven_1022"):
        return "AMD"
    if vid in ("0x8086", "8086", "ven_8086"):
        return "Intel"
    if vid in ("0x106b", "106b", "ven_106b"):
        return "Apple"

    low = (name or "").lower()
    if any(k in low for k in ("nvidia", "geforce", "quadro", "tesla", "rtx ", "gtx ")):
        return "NVIDIA"
    if any(k in low for k in ("amd", "radeon", "advanced micro devices", "instinct", "firepro")):
        return "AMD"
    if any(k in low for k in ("intel", "arc ", "iris", "uhd graphics", "hd graphics")):
        return "Intel"
    if "apple" in low:
        return "Apple"
    return "Other" if (name or pci_vendor_id) else ""


def _is_virtual_or_basic_gpu(name: str) -> bool:
    low = (name or "").lower()
    return any(
        k in low
        for k in (
            "microsoft basic",
            "microsoft remote",
            "parsec virtual",
            "virtual desktop",
            "indirect display",
            "citrix",
            "rdpdd",
            "meta virtual",
            "spacedesk",
            "luminoncore",
            "llvmpipe",
        )
    )


def _is_discrete_gpu(vendor: str, name: str, vram_total_mb: float | None) -> bool:
    low = (name or "").lower()
    if _is_virtual_or_basic_gpu(name):
        return False
    if vendor == "NVIDIA":
        return "tegra" not in low
    if vendor == "AMD":
        if any(k in low for k in ("rx ", "pro ", "instinct", "firepro", "fury", "radeon vii", "r9 ", "r7 ")):
            return True
        if any(k in low for k in ("radeon(tm) graphics", "vega 8", "vega 7", "vega 6", "680m", "780m", "890m")):
            return False
        return bool(vram_total_mb is not None and vram_total_mb >= 3072.0)
    if vendor == "Intel":
        if "arc" in low and not any(k in low for k in ("arc graphics", "arc(tm) graphics")):
            return True
        if any(k in low for k in ("uhd", "hd graphics", "iris")):
            return False
        return bool(vram_total_mb is not None and vram_total_mb >= 3072.0)
    if vendor == "Apple":
        return False  # Unified memory SoC
    return bool(vram_total_mb is not None and vram_total_mb >= 3072.0)


def _empty_gpu_sample(name: str = "No supported GPU detected", provider: str = "None") -> dict[str, Any]:
    return {
        "available": False,
        "vendor": "",
        "name": name,
        "driver_version": "",
        "provider": provider,
        "is_discrete": False,
        "unified_memory": False,
        "util_pct": None,
        "vram_used_mb": None,
        "vram_total_mb": None,
        "vram_pct": None,
        "temp_c": None,
        "power_w": None,
        "power_limit_w": None,
        "fan_pct": None,
        "unavailable_notes": {},
    }


def _finalize_gpu_sample(sample: dict[str, Any]) -> dict[str, Any]:
    """Compute derived fields without fabricating missing values and build honest unavailable notes."""
    out = _empty_gpu_sample()
    out.update(sample)
    used = _safe_float(out.get("vram_used_mb"))
    total = _safe_float(out.get("vram_total_mb"))
    out["vram_used_mb"] = round(used, 1) if (used is not None and used >= 0.0) else None
    out["vram_total_mb"] = round(total, 1) if (total is not None and total > 0.0) else None

    if out["vram_used_mb"] is not None and out["vram_total_mb"] is not None and out["vram_total_mb"] > 0:
        out["vram_pct"] = round(max(0.0, min(100.0, (out["vram_used_mb"] / out["vram_total_mb"]) * 100.0)), 1)
    else:
        out["vram_pct"] = None

    util = _safe_float(out.get("util_pct"))
    out["util_pct"] = round(max(0.0, min(100.0, util)), 1) if util is not None else None

    temp = _safe_float(out.get("temp_c"))
    out["temp_c"] = round(temp, 1) if (temp is not None and -20.0 < temp < 140.0) else None

    power = _safe_float(out.get("power_w"))
    out["power_w"] = round(power, 1) if (power is not None and power >= 0.0) else None

    plim = _safe_float(out.get("power_limit_w"))
    out["power_limit_w"] = round(plim, 1) if (plim is not None and plim > 0.0) else None

    fan = _safe_float(out.get("fan_pct"))
    out["fan_pct"] = round(max(0.0, min(100.0, fan)), 1) if fan is not None else None

    vendor = out.get("vendor") or _normalize_vendor(str(out.get("name") or ""))
    out["vendor"] = vendor
    if "is_discrete" not in sample:
        out["is_discrete"] = _is_discrete_gpu(vendor, str(out.get("name") or ""), out["vram_total_mb"])

    notes = dict(out.get("unavailable_notes") or {})
    prov = str(out.get("provider") or "None")
    if out.get("available"):
        default_reason = f"Not exposed by {prov}" if prov and prov != "None" else "Sensor unavailable"
        for field_key in ("util_pct", "vram_used_mb", "vram_total_mb", "temp_c", "power_w", "fan_pct"):
            if out.get(field_key) is None and field_key not in notes:
                notes[field_key] = default_reason
    else:
        for field_key in ("util_pct", "vram_used_mb", "vram_total_mb", "temp_c", "power_w", "fan_pct"):
            notes.setdefault(field_key, "No supported GPU detected")
    out["unavailable_notes"] = notes
    return out


def _pick_primary_gpu(gpus: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Select the primary compute GPU, prioritizing real discrete GPUs with larger known VRAM."""
    valid = [g for g in gpus if g and g.get("available")]
    if not valid:
        return None

    def _score(g: dict[str, Any]) -> tuple[int, int, int, float, int]:
        name = str(g.get("name") or "")
        is_real = 0 if _is_virtual_or_basic_gpu(name) else 1
        is_disc = 1 if g.get("is_discrete") else 0
        # Prefer richer native providers over generic fallbacks for the same card
        rich_metrics = sum(
            1 for k in ("util_pct", "vram_used_mb", "vram_total_mb", "temp_c", "power_w") if g.get(k) is not None
        )
        vram = float(g.get("vram_total_mb") or 0.0)
        v_rank = {"NVIDIA": 4, "AMD": 3, "Intel": 2, "Apple": 2, "Other": 1}.get(str(g.get("vendor") or ""), 0)
        return (is_real, is_disc, v_rank, vram, rich_metrics)

    return max(valid, key=_score)


# ---------------------------------------------------------------------------
# Provider 1: NVIDIA (Direct NVML Ctypes + nvidia-smi Fallback)
# ---------------------------------------------------------------------------
class _NvmlUtil(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvidiaProvider:
    """Zero-subprocess NVML ctypes provider with honest nvidia-smi fallback."""

    def __init__(self) -> None:
        self._lib: Any = None
        self._handles: list[tuple[Any, str]] = []
        self._driver = ""
        self._ready = False
        self._smi_path: str | None = shutil.which("nvidia-smi")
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
                get_h = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(
                    lib, "nvmlDeviceGetHandleByIndex", None
                )
                if not get_h:
                    continue
                count_val = ctypes.c_uint(1)
                get_cnt = getattr(lib, "nvmlDeviceGetCount_v2", None) or getattr(lib, "nvmlDeviceGetCount", None)
                if get_cnt and get_cnt(ctypes.byref(count_val)) == 0:
                    dev_count = max(1, min(16, int(count_val.value)))
                else:
                    dev_count = 1

                handles: list[tuple[Any, str]] = []
                for idx in range(dev_count):
                    h = ctypes.c_void_p()
                    if get_h(ctypes.c_uint(idx), ctypes.byref(h)) == 0:
                        nm = "NVIDIA GPU"
                        buf = ctypes.create_string_buffer(128)
                        if hasattr(lib, "nvmlDeviceGetName") and lib.nvmlDeviceGetName(h, buf, ctypes.c_uint(128)) == 0:
                            nm = buf.value.decode("utf-8", errors="replace").strip() or nm
                        handles.append((h, nm))
                if not handles:
                    continue

                self._lib = lib
                self._handles = handles
                self._ready = True
                dbuf = ctypes.create_string_buffer(80)
                if (
                    hasattr(lib, "nvmlSystemGetDriverVersion")
                    and lib.nvmlSystemGetDriverVersion(dbuf, ctypes.c_uint(80)) == 0
                ):
                    self._driver = dbuf.value.decode("utf-8", errors="replace").strip()
                return
            except Exception:
                continue

    @staticmethod
    def parse_nvidia_smi_csv(stdout: str) -> list[dict[str, Any]]:
        """Parse `nvidia-smi --query-gpu=... --format=csv,noheader,nounits` output honestly."""
        gpus: list[dict[str, Any]] = []
        for line in (stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 7 or not parts[0]:
                continue
            fan_pct = _safe_float(parts[7]) if len(parts) > 8 else None
            driver = parts[8] if len(parts) > 8 else (parts[7] if len(parts) > 7 else "")
            if driver.lower() in ("n/a", "[n/a]", "[not supported]"):
                driver = ""
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "available": True,
                        "vendor": "NVIDIA",
                        "name": parts[0],
                        "driver_version": driver,
                        "provider": "nvidia-smi",
                        "util_pct": _safe_float(parts[1]),
                        "vram_used_mb": _safe_float(parts[2]),
                        "vram_total_mb": _safe_float(parts[3]),
                        "temp_c": _safe_float(parts[4]),
                        "power_w": _safe_float(parts[5]),
                        "power_limit_w": _safe_float(parts[6]),
                        "fan_pct": fan_pct,
                    }
                )
            )
        return gpus

    def sample_all(self) -> list[dict[str, Any]]:
        if self._ready and self._lib is not None and self._handles:
            out: list[dict[str, Any]] = []
            lib = self._lib
            for h, name in self._handles:
                try:
                    util_pct: float | None = None
                    util = _NvmlUtil()
                    if (
                        hasattr(lib, "nvmlDeviceGetUtilizationRates")
                        and lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(util)) == 0
                    ):
                        util_pct = float(util.gpu)

                    vram_used_mb: float | None = None
                    vram_total_mb: float | None = None
                    mem = _NvmlMemory()
                    if (
                        hasattr(lib, "nvmlDeviceGetMemoryInfo")
                        and lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(mem)) == 0
                    ):
                        vram_used_mb = mem.used / (1024.0 * 1024.0)
                        vram_total_mb = mem.total / (1024.0 * 1024.0)

                    temp_c: float | None = None
                    t_val = ctypes.c_uint()
                    if (
                        hasattr(lib, "nvmlDeviceGetTemperature")
                        and lib.nvmlDeviceGetTemperature(h, ctypes.c_uint(0), ctypes.byref(t_val)) == 0
                    ):
                        temp_c = float(t_val.value)

                    power_w: float | None = None
                    p_mw = ctypes.c_uint()
                    if (
                        hasattr(lib, "nvmlDeviceGetPowerUsage")
                        and lib.nvmlDeviceGetPowerUsage(h, ctypes.byref(p_mw)) == 0
                    ):
                        power_w = p_mw.value / 1000.0

                    power_lim_w: float | None = None
                    pl_mw = ctypes.c_uint()
                    if (
                        hasattr(lib, "nvmlDeviceGetPowerManagementLimit")
                        and lib.nvmlDeviceGetPowerManagementLimit(h, ctypes.byref(pl_mw)) == 0
                    ):
                        power_lim_w = pl_mw.value / 1000.0

                    fan_pct: float | None = None
                    f_val = ctypes.c_uint()
                    if (
                        hasattr(lib, "nvmlDeviceGetFanSpeed")
                        and lib.nvmlDeviceGetFanSpeed(h, ctypes.byref(f_val)) == 0
                    ):
                        fan_pct = float(f_val.value)

                    out.append(
                        _finalize_gpu_sample(
                            {
                                "available": True,
                                "vendor": "NVIDIA",
                                "name": name,
                                "driver_version": self._driver,
                                "provider": "NVML",
                                "util_pct": util_pct,
                                "vram_used_mb": vram_used_mb,
                                "vram_total_mb": vram_total_mb,
                                "temp_c": temp_c,
                                "power_w": power_w,
                                "power_limit_w": power_lim_w,
                                "fan_pct": fan_pct,
                            }
                        )
                    )
                except Exception:
                    continue
            if out:
                return out

        if self._smi_path:
            try:
                res = subprocess.run(
                    [
                        self._smi_path,
                        "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed,driver_version",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                    **_no_window_kwargs(),
                )
                if res.returncode == 0 and res.stdout.strip():
                    return self.parse_nvidia_smi_csv(res.stdout)
            except Exception:
                pass
        return []


# ---------------------------------------------------------------------------
# Provider 2: Linux DRM / sysfs (AMD amdgpu, Intel xe/i915, Other DRM GPUs)
# ---------------------------------------------------------------------------
class _LinuxDrmSysfsProvider:
    """Zero-subprocess Linux DRM/sysfs + hwmon telemetry for AMD, Intel, and other DRM GPUs."""

    def __init__(self, drm_root: Path | None = None) -> None:
        self._drm_root = drm_root or Path("/sys/class/drm")
        self._lspci_cache: dict[str, str] = {}

    def _lookup_pci_name(self, pci_slot: str) -> str:
        if not pci_slot:
            return ""
        if pci_slot in self._lspci_cache:
            return self._lspci_cache[pci_slot]
        name = ""
        lspci = shutil.which("lspci")
        if lspci:
            try:
                res = subprocess.run(
                    [lspci, "-s", pci_slot, "-mm"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    # Format: slot "Class" "Vendor" "Device" ...
                    quoted = re.findall(r'"([^"]+)"', res.stdout.strip().splitlines()[0])
                    if len(quoted) >= 3:
                        vendor_s, dev_s = quoted[1].strip(), quoted[2].strip()
                        name = dev_s if vendor_s.lower() in dev_s.lower() else f"{vendor_s} {dev_s}"
            except Exception:
                pass
        self._lspci_cache[pci_slot] = name
        return name

    @staticmethod
    def _read_text(p: Path) -> str:
        try:
            return p.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return ""

    @staticmethod
    def _read_int(p: Path) -> int | None:
        raw = _LinuxDrmSysfsProvider._read_text(p)
        if not raw:
            return None
        try:
            return int(raw, 0)
        except ValueError:
            return None

    def sample_all(self, *, skip_vendors: set[str] | None = None) -> list[dict[str, Any]]:
        if not self._drm_root.exists():
            return []

        skip = skip_vendors or set()
        gpus: list[dict[str, Any]] = []
        for card_dir in sorted(self._drm_root.glob("card*")):
            # Only top-level card0, card1, ... (ignore card0-DP-1 connectors)
            if not re.fullmatch(r"card\d+", card_dir.name):
                continue
            dev_dir = card_dir / "device"
            if not dev_dir.exists():
                continue

            vendor_id = self._read_text(dev_dir / "vendor")
            uevent = self._read_text(dev_dir / "uevent")
            driver = ""
            pci_slot = ""
            for line in uevent.splitlines():
                if line.startswith("DRIVER="):
                    driver = line.split("=", 1)[1].strip()
                elif line.startswith("PCI_SLOT_NAME="):
                    pci_slot = line.split("=", 1)[1].strip()

            product_name = (
                self._read_text(dev_dir / "product_name")
                or self._read_text(dev_dir / "label")
                or self._lookup_pci_name(pci_slot)
            )
            vendor = _normalize_vendor(product_name or driver, vendor_id)
            if not vendor and driver:
                vendor = "Other"
            if vendor in skip:
                continue

            if not product_name:
                if vendor == "AMD":
                    product_name = f"AMD GPU ({driver or card_dir.name})"
                elif vendor == "Intel":
                    product_name = f"Intel GPU ({driver or card_dir.name})"
                elif vendor == "NVIDIA":
                    product_name = f"NVIDIA GPU ({driver or card_dir.name})"
                else:
                    product_name = f"{driver or card_dir.name} GPU"

            # GPU utilization (amdgpu exposes gpu_busy_percent)
            util_val = self._read_int(dev_dir / "gpu_busy_percent")
            util_pct: float | None = float(util_val) if util_val is not None else None

            # VRAM used / total (amdgpu & Intel xe/i915 discrete)
            vram_used_b = self._read_int(dev_dir / "mem_info_vram_used")
            vram_total_b = self._read_int(dev_dir / "mem_info_vram_total")
            if vram_total_b is None:
                vram_total_b = self._read_int(dev_dir / "lmem_total_bytes")
            vram_used_mb = (vram_used_b / (1024.0 * 1024.0)) if vram_used_b is not None else None
            vram_total_mb = (vram_total_b / (1024.0 * 1024.0)) if vram_total_b is not None else None

            # Hwmon sensors: temperature, power, fan
            temp_c: float | None = None
            power_w: float | None = None
            power_limit_w: float | None = None
            fan_pct: float | None = None

            hwmon_root = dev_dir / "hwmon"
            if hwmon_root.exists():
                for hdir in sorted(hwmon_root.glob("hwmon*")):
                    if temp_c is None:
                        for tname in ("temp1_input", "temp2_input", "temp3_input"):
                            t_raw = self._read_int(hdir / tname)
                            if t_raw is not None:
                                tc = t_raw / 1000.0
                                if -20.0 < tc < 140.0:
                                    temp_c = tc
                                    break
                    if power_w is None:
                        for pname in ("power1_average", "power1_input"):
                            p_raw = self._read_int(hdir / pname)
                            if p_raw is not None and p_raw >= 0:
                                power_w = p_raw / 1_000_000.0
                                break
                    if power_limit_w is None:
                        pc_raw = self._read_int(hdir / "power1_cap")
                        if pc_raw is not None and pc_raw > 0:
                            power_limit_w = pc_raw / 1_000_000.0
                    if fan_pct is None:
                        pwm = self._read_int(hdir / "pwm1")
                        pwm_max = self._read_int(hdir / "pwm1_max") or 255
                        if pwm is not None and pwm_max > 0:
                            fan_pct = (pwm / pwm_max) * 100.0

            prov_name = f"Linux DRM/sysfs ({driver})" if driver else "Linux DRM/sysfs"
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "available": True,
                        "vendor": vendor or "Other",
                        "name": product_name,
                        "driver_version": driver,
                        "provider": prov_name,
                        "util_pct": util_pct,
                        "vram_used_mb": vram_used_mb,
                        "vram_total_mb": vram_total_mb,
                        "temp_c": temp_c,
                        "power_w": power_w,
                        "power_limit_w": power_limit_w,
                        "fan_pct": fan_pct,
                    }
                )
            )
        return gpus


# ---------------------------------------------------------------------------
# Provider 3: AMD ROCm CLI (amd-smi / rocm-smi)
# ---------------------------------------------------------------------------
class _AmdRocmSmiProvider:
    """ROCm amd-smi / rocm-smi telemetry provider for AMD GPUs (Linux & Windows)."""

    def __init__(self) -> None:
        self._amd_smi = shutil.which("amd-smi")
        self._rocm_smi = shutil.which("rocm-smi")

    @staticmethod
    def parse_rocm_smi_json(raw_json: str) -> list[dict[str, Any]]:
        """Parse `rocm-smi --showuse --showmeminfo vram --showtemp --showpower --showfan --showproductname --json`."""
        try:
            data = json.loads(raw_json)
        except Exception:
            return []
        if not isinstance(data, dict):
            return []

        gpus: list[dict[str, Any]] = []
        for key, card in data.items():
            if not isinstance(card, dict) or not str(key).lower().startswith("card"):
                continue

            def _find(substrs: tuple[str, ...]) -> Any:
                for ck, cv in card.items():
                    low = str(ck).lower()
                    if any(s in low for s in substrs):
                        return cv
                return None

            name = str(_find(("card series", "card model", "market name", "product name")) or "AMD Radeon GPU").strip()
            util = _safe_float(_find(("gpu use (%)", "gpu_use")))
            v_used_b = _safe_float(_find(("vram total used memory (b)", "vram_used")))
            v_tot_b = _safe_float(_find(("vram total memory (b)", "vram_total")))
            v_used_mb = (v_used_b / (1024.0 * 1024.0)) if v_used_b is not None else None
            v_tot_mb = (v_tot_b / (1024.0 * 1024.0)) if v_tot_b is not None else None
            temp = _safe_float(_find(("temperature (sensor edge)", "temperature (sensor junction)", "temperature")))
            power = _safe_float(_find(("average graphics package power", "current socket graphics package power", "power (w)")))
            plim = _safe_float(_find(("max graphics package power", "power cap")))
            fan = _safe_float(_find(("fan speed (%)", "fan")))

            gpus.append(
                _finalize_gpu_sample(
                    {
                        "available": True,
                        "vendor": "AMD",
                        "name": name,
                        "driver_version": "ROCm",
                        "provider": "ROCm (rocm-smi)",
                        "util_pct": util,
                        "vram_used_mb": v_used_mb,
                        "vram_total_mb": v_tot_mb,
                        "temp_c": temp,
                        "power_w": power,
                        "power_limit_w": plim,
                        "fan_pct": fan,
                    }
                )
            )
        return gpus

    @staticmethod
    def parse_amd_smi_json(raw_json: str) -> list[dict[str, Any]]:
        """Parse `amd-smi metric --json` output."""
        try:
            data = json.loads(raw_json)
        except Exception:
            return []
        items = data if isinstance(data, list) else (data.get("gpu_data") if isinstance(data, dict) else [])
        if not isinstance(items, list):
            return []

        gpus: list[dict[str, Any]] = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            usage = entry.get("usage") if isinstance(entry.get("usage"), dict) else {}
            mem = entry.get("mem_usage") if isinstance(entry.get("mem_usage"), dict) else {}
            temp_d = entry.get("temperature") if isinstance(entry.get("temperature"), dict) else {}
            pow_d = entry.get("power") if isinstance(entry.get("power"), dict) else {}
            fan_d = entry.get("fan") if isinstance(entry.get("fan"), dict) else {}

            def _val(obj: Any) -> float | None:
                if isinstance(obj, dict):
                    return _safe_float(obj.get("value"))
                return _safe_float(obj)

            name = str(entry.get("market_name") or entry.get("name") or "AMD Radeon GPU").strip()
            util = _val(usage.get("gfx_activity"))
            v_used = _val(mem.get("used_vram"))
            v_tot = _val(mem.get("total_vram"))
            temp = _val(temp_d.get("edge")) or _val(temp_d.get("hotspot")) or _val(temp_d.get("junction"))
            power = _val(pow_d.get("socket_power")) or _val(pow_d.get("average_socket_power"))
            plim = _val(pow_d.get("power_limit"))
            fan = _val(fan_d.get("usage"))

            gpus.append(
                _finalize_gpu_sample(
                    {
                        "available": True,
                        "vendor": "AMD",
                        "name": name,
                        "driver_version": "ROCm",
                        "provider": "ROCm (amd-smi)",
                        "util_pct": util,
                        "vram_used_mb": v_used,
                        "vram_total_mb": v_tot,
                        "temp_c": temp,
                        "power_w": power,
                        "power_limit_w": plim,
                        "fan_pct": fan,
                    }
                )
            )
        return gpus

    def sample_all(self) -> list[dict[str, Any]]:
        if self._amd_smi:
            try:
                res = subprocess.run(
                    [self._amd_smi, "metric", "--json"],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                    **_no_window_kwargs(),
                )
                if res.returncode == 0 and res.stdout.strip():
                    parsed = self.parse_amd_smi_json(res.stdout)
                    if parsed:
                        return parsed
            except Exception:
                pass

        if self._rocm_smi:
            try:
                res = subprocess.run(
                    [
                        self._rocm_smi,
                        "--showuse",
                        "--showmeminfo",
                        "vram",
                        "--showtemp",
                        "--showpower",
                        "--showfan",
                        "--showproductname",
                        "--json",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                    **_no_window_kwargs(),
                )
                if res.returncode == 0 and res.stdout.strip():
                    parsed = self.parse_rocm_smi_json(res.stdout)
                    if parsed:
                        return parsed
            except Exception:
                pass
        return []


# ---------------------------------------------------------------------------
# Provider 4: Intel xpu-smi (Linux & Windows Intel Arc / Data Center GPUs)
# ---------------------------------------------------------------------------
class _IntelXpuSmiProvider:
    """Intel xpu-smi telemetry provider for Intel Arc & Data Center GPUs."""

    def __init__(self) -> None:
        self._xpu_smi = shutil.which("xpu-smi")
        self._devices_cache: list[dict[str, Any]] | None = None

    @staticmethod
    def parse_xpu_smi_discovery(raw_json: str) -> list[dict[str, Any]]:
        try:
            data = json.loads(raw_json)
        except Exception:
            return []
        devs = data.get("device_list") if isinstance(data, dict) else []
        if not isinstance(devs, list):
            return []
        out: list[dict[str, Any]] = []
        for d in devs:
            if not isinstance(d, dict):
                continue
            out.append(
                {
                    "device_id": d.get("device_id", 0),
                    "name": str(d.get("device_name") or "Intel GPU").strip(),
                    "driver_version": str(d.get("driver_version") or "").strip(),
                    "vram_total_mb": _safe_float(d.get("memory_physical_size_byte")) / (1024.0 * 1024.0)
                    if _safe_float(d.get("memory_physical_size_byte"))
                    else None,
                }
            )
        return out

    @staticmethod
    def parse_xpu_smi_stats(raw_json: str, dev_meta: dict[str, Any]) -> dict[str, Any] | None:
        try:
            data = json.loads(raw_json)
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        metrics = data.get("device_level") or []
        by_type: dict[str, float] = {}
        if isinstance(metrics, list):
            for m in metrics:
                if not isinstance(m, dict):
                    continue
                mt = str(m.get("metrics_type") or "").upper()
                val = _safe_float(m.get("value"))
                if mt and val is not None:
                    by_type[mt] = val

        return _finalize_gpu_sample(
            {
                "available": True,
                "vendor": "Intel",
                "name": dev_meta.get("name") or "Intel GPU",
                "driver_version": dev_meta.get("driver_version") or "",
                "provider": "Intel xpu-smi",
                "util_pct": by_type.get("XPUM_STATS_GPU_UTILIZATION"),
                "vram_used_mb": by_type.get("XPUM_STATS_MEMORY_USED"),
                "vram_total_mb": dev_meta.get("vram_total_mb"),
                "temp_c": by_type.get("XPUM_STATS_GPU_CORE_TEMPERATURE"),
                "power_w": by_type.get("XPUM_STATS_POWER"),
                "power_limit_w": None,
                "fan_pct": None,
            }
        )

    def sample_all(self) -> list[dict[str, Any]]:
        if not self._xpu_smi:
            return []
        if self._devices_cache is None:
            try:
                res = subprocess.run(
                    [self._xpu_smi, "discovery", "-j"],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                    **_no_window_kwargs(),
                )
                self._devices_cache = self.parse_xpu_smi_discovery(res.stdout) if res.returncode == 0 else []
            except Exception:
                self._devices_cache = []
        if not self._devices_cache:
            return []

        gpus: list[dict[str, Any]] = []
        for dm in self._devices_cache:
            try:
                res = subprocess.run(
                    [self._xpu_smi, "stats", "-d", str(dm["device_id"]), "-j"],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                    **_no_window_kwargs(),
                )
                if res.returncode == 0 and res.stdout.strip():
                    parsed = self.parse_xpu_smi_stats(res.stdout, dm)
                    if parsed:
                        gpus.append(parsed)
                        continue
            except Exception:
                pass
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "available": True,
                        "vendor": "Intel",
                        "name": dm.get("name") or "Intel GPU",
                        "driver_version": dm.get("driver_version") or "",
                        "provider": "Intel xpu-smi",
                        "vram_total_mb": dm.get("vram_total_mb"),
                    }
                )
            )
        return gpus


# ---------------------------------------------------------------------------
# Provider 5: Windows WDDM + Registry 64-bit VRAM + Optional LHM/OHM WMI
# ---------------------------------------------------------------------------
class _WindowsWddmProvider:
    """Platform-native Windows WDDM telemetry for AMD, Intel, NVIDIA fallback, and Other GPUs.

    Reads real Win32_VideoController adapters + 64-bit registry qwMemorySize (>4GB VRAM),
    live WDDM GPU Engine utilization & Dedicated VRAM usage, and enriches with
    LibreHardwareMonitor/OpenHardwareMonitor WMI sensors ONLY when actually running.
    Never fabricates unavailable temperature, power, or fan metrics.
    """

    def __init__(self) -> None:
        self._last_poll_ts: float = 0.0
        self._cached_gpus: list[dict[str, Any]] = []

    @staticmethod
    def parse_windows_wddm_payload(data: Any) -> list[dict[str, Any]]:
        """Parse JSON output produced by the Windows WDDM/CIM telemetry script."""
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                return []
        if not isinstance(data, dict):
            return []

        adapters = data.get("adapters") or []
        if isinstance(adapters, dict):
            adapters = [adapters]
        if not isinstance(adapters, list) or not adapters:
            return []

        wddm_util = _safe_float(data.get("wddm_util_pct"))
        wddm_vram_mb = _safe_float(data.get("wddm_vram_used_mb"))
        lhm_gpus = data.get("lhm_gpus") or []
        if isinstance(lhm_gpus, dict):
            lhm_gpus = [lhm_gpus]

        # Build adapter list first to know if there's only 1 physical GPU (safe to attribute aggregate WDDM counters)
        real_adapters = [
            a for a in adapters if isinstance(a, dict) and str(a.get("name") or "").strip() and not _is_virtual_or_basic_gpu(str(a.get("name") or ""))
        ]
        target_adapters = real_adapters if real_adapters else [a for a in adapters if isinstance(a, dict) and str(a.get("name") or "").strip()]
        single_gpu = len(target_adapters) == 1

        gpus: list[dict[str, Any]] = []
        for a in target_adapters:
            name = str(a.get("name") or "").strip()
            pnp = str(a.get("pnp_id") or "")
            pci_vid = ""
            m_ven = re.search(r"VEN_([0-9A-Fa-f]{4})", pnp)
            if m_ven:
                pci_vid = f"0x{m_ven.group(1).lower()}"
            vendor = _normalize_vendor(name, pci_vid)
            driver = str(a.get("driver_version") or "").strip()

            vram_bytes = _safe_float(a.get("vram_bytes"))
            vram_total_mb = (vram_bytes / (1024.0 * 1024.0)) if (vram_bytes is not None and vram_bytes > 0) else None

            # Match optional LibreHardwareMonitor / OpenHardwareMonitor entry for this GPU
            lhm_match: dict[str, Any] | None = None
            name_low = name.lower()
            for lg in lhm_gpus:
                if not isinstance(lg, dict):
                    continue
                lname = str(lg.get("name") or "").lower()
                if not lname:
                    continue
                if lname in name_low or name_low in lname or (vendor and vendor.lower() in lname):
                    lhm_match = lg
                    break

            util_pct: float | None = None
            vram_used_mb: float | None = None
            temp_c: float | None = None
            power_w: float | None = None
            fan_pct: float | None = None
            provider = "Windows WDDM"

            if lhm_match:
                util_pct = _safe_float(lhm_match.get("util_pct"))
                vram_used_mb = _safe_float(lhm_match.get("vram_used_mb"))
                lhm_tot = _safe_float(lhm_match.get("vram_total_mb"))
                if lhm_tot and (vram_total_mb is None or lhm_tot > vram_total_mb):
                    vram_total_mb = lhm_tot
                temp_c = _safe_float(lhm_match.get("temp_c"))
                power_w = _safe_float(lhm_match.get("power_w"))
                fan_pct = _safe_float(lhm_match.get("fan_pct"))
                provider = f"Windows WDDM + {lhm_match.get('source') or 'LHM'}"

            # Use WDDM performance counters when LHM didn't provide them
            is_disc = _is_discrete_gpu(vendor, name, vram_total_mb)
            if util_pct is None and wddm_util is not None and (single_gpu or is_disc):
                util_pct = wddm_util
            if vram_used_mb is None and wddm_vram_mb is not None and (single_gpu or is_disc):
                vram_used_mb = wddm_vram_mb

            gpus.append(
                _finalize_gpu_sample(
                    {
                        "available": True,
                        "vendor": vendor or "Other",
                        "name": name,
                        "driver_version": driver,
                        "provider": provider,
                        "is_discrete": is_disc,
                        "util_pct": util_pct,
                        "vram_used_mb": vram_used_mb,
                        "vram_total_mb": vram_total_mb,
                        "temp_c": temp_c,
                        "power_w": power_w,
                        "power_limit_w": None,
                        "fan_pct": fan_pct,
                    }
                )
            )
        return gpus

    def sample_all(self, *, force: bool = False, min_interval_sec: float = 2.0) -> list[dict[str, Any]]:
        if not IS_WINDOWS:
            return []
        now = time.monotonic()
        if not force and self._cached_gpus and (now - self._last_poll_ts) < min_interval_sec:
            return list(self._cached_gpus)

        ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
$regMem = @{}
Get-ItemProperty 'HKLM:\SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*' | ForEach-Object {
  $desc = $_.DriverDesc
  $qw = $_.'HardwareInformation.qwMemorySize'
  if ($desc -and $qw -and ($qw -is [int64] -or $qw -is [uint64] -or $qw -is [int32]) -and [double]$qw -gt 0) {
    $regMem[$desc.Trim().ToLower()] = [double]$qw
  }
}
$adapters = @()
Get-CimInstance Win32_VideoController | ForEach-Object {
  $n = if ($_.Name) { $_.Name.Trim() } else { '' }
  if (-not $n) { return }
  $mem = $null
  $k = $n.ToLower()
  if ($regMem.ContainsKey($k)) { $mem = $regMem[$k] }
  elseif ($_.AdapterRAM -and [double]$_.AdapterRAM -gt 0) { $mem = [double]$_.AdapterRAM }
  $adapters += @{
    name = $n
    pnp_id = if ($_.PNPDeviceID) { [string]$_.PNPDeviceID } else { '' }
    driver_version = if ($_.DriverVersion) { [string]$_.DriverVersion } else { '' }
    vram_bytes = $mem
  }
}
$wddmUtil = $null
$engs = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine
if ($engs) {
  $byEng = @{}
  foreach ($e in $engs) {
    if ($e.Name -match 'engtype_([^_]+)') {
      $t = $Matches[1]
      $byEng[$t] = ([double]$byEng[$t]) + ([double]$e.UtilizationPercentage)
    }
  }
  if ($byEng.Count -gt 0) {
    $mx = ($byEng.Values | Measure-Object -Maximum).Maximum
    if ($mx -ne $null) { $wddmUtil = [math]::Min(100.0, [math]::Round([double]$mx, 1)) }
  }
}
$wddmVram = $null
$amem = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory
if ($amem) {
  $mxDed = ($amem | Measure-Object -Property DedicatedUsage -Maximum).Maximum
  if ($mxDed -ne $null -and [double]$mxDed -ge 0) {
    $wddmVram = [math]::Round(([double]$mxDed) / 1048576.0, 1)
  }
}
$lhmGpus = @()
foreach ($ns in @('root/LibreHardwareMonitor','root/OpenHardwareMonitor')) {
  $hws = Get-CimInstance -Namespace $ns -ClassName Hardware | Where-Object { $_.HardwareType -match 'Gpu' }
  if ($hws) {
    $sens = Get-CimInstance -Namespace $ns -ClassName Sensor
    foreach ($hw in $hws) {
      $mine = $sens | Where-Object { $_.Parent -eq $hw.Identifier }
      $u = ($mine | Where-Object { $_.SensorType -eq 'Load' -and $_.Name -match 'GPU Core|D3D 3D' } | Select-Object -First 1).Value
      $vu = ($mine | Where-Object { $_.SensorType -eq 'SmallData' -and $_.Name -match 'GPU Memory Used' } | Select-Object -First 1).Value
      $vt = ($mine | Where-Object { $_.SensorType -eq 'SmallData' -and $_.Name -match 'GPU Memory Total' } | Select-Object -First 1).Value
      $tp = ($mine | Where-Object { $_.SensorType -eq 'Temperature' -and $_.Name -match 'GPU Core|Hot Spot|GPU' } | Select-Object -First 1).Value
      $pw = ($mine | Where-Object { $_.SensorType -eq 'Power' -and $_.Name -match 'GPU Package|GPU Core|GPU Power|GPU' } | Select-Object -First 1).Value
      $fn = ($mine | Where-Object { $_.SensorType -eq 'Control' -and $_.Name -match 'GPU Fan' } | Select-Object -First 1).Value
      $lhmGpus += @{
        source = if ($ns -match 'Libre') { 'LHM' } else { 'OHM' }
        name = [string]$hw.Name
        util_pct = $u
        vram_used_mb = $vu
        vram_total_mb = $vt
        temp_c = $tp
        power_w = $pw
        fan_pct = $fn
      }
    }
    break
  }
}
@{ adapters = $adapters; wddm_util_pct = $wddmUtil; wddm_vram_used_mb = $wddmVram; lhm_gpus = $lhmGpus } | ConvertTo-Json -Depth 5 -Compress
"""
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=4.5,
                check=False,
                **_no_window_kwargs(),
            )
            self._last_poll_ts = time.monotonic()
            if res.returncode == 0 and res.stdout.strip():
                parsed = self.parse_windows_wddm_payload(res.stdout.strip())
                if parsed:
                    self._cached_gpus = parsed
                    return list(parsed)
        except Exception:
            self._last_poll_ts = time.monotonic()
        return list(self._cached_gpus)


# ---------------------------------------------------------------------------
# Provider 6: macOS (system_profiler SPDisplaysDataType + IOKit IOAccelerator)
# ---------------------------------------------------------------------------
class _MacOsGpuProvider:
    """macOS GPU provider supporting Apple Silicon, AMD, and Intel GPUs via IOKit & system_profiler."""

    def __init__(self) -> None:
        self._static_gpus: list[dict[str, Any]] | None = None

    @staticmethod
    def parse_system_profiler_json(raw_json: str, unified_ram_mb: float | None = None) -> list[dict[str, Any]]:
        try:
            data = json.loads(raw_json)
        except Exception:
            return []
        displays = data.get("SPDisplaysDataType") if isinstance(data, dict) else []
        if not isinstance(displays, list):
            return []

        gpus: list[dict[str, Any]] = []
        for d in displays:
            if not isinstance(d, dict):
                continue
            name = str(d.get("sppci_model") or d.get("_name") or "").strip()
            if not name:
                continue
            vendor = _normalize_vendor(f"{name} {d.get('spdisplays_vendor') or ''}")
            vram_raw = str(d.get("spdisplays_vram") or d.get("spdisplays_vram_shared") or "").strip()
            vram_total_mb: float | None = None
            unified = False
            m = re.search(r"(\d+(?:\.\d+)?)\s*(GB|MB|GiB|MiB)", vram_raw, re.IGNORECASE)
            if m:
                num = float(m.group(1))
                unit = m.group(2).lower()
                vram_total_mb = num * 1024.0 if "g" in unit else num
            elif vendor == "Apple" and unified_ram_mb is not None and unified_ram_mb > 0:
                # Apple Silicon uses unified memory shared between CPU & GPU
                vram_total_mb = unified_ram_mb
                unified = True

            gpus.append(
                {
                    "name": name,
                    "vendor": vendor or "Other",
                    "vram_total_mb": vram_total_mb,
                    "unified_memory": unified,
                    "driver_version": str(d.get("spdisplays_mtlgpufamilysupport") or "").strip(),
                }
            )
        return gpus

    @staticmethod
    def parse_ioreg_performance_stats(text: str) -> dict[str, float | None]:
        """Extract real IOKit IOAccelerator PerformanceStatistics fields if present."""
        util: float | None = None
        vram_used_mb: float | None = None
        temp_c: float | None = None

        for pat in (r'"Device Utilization %"\s*=\s*(\d+(?:\.\d+)?)', r'"GPU Activity\(%\)"\s*=\s*(\d+(?:\.\d+)?)'):
            m = re.search(pat, text)
            if m:
                util = _safe_float(m.group(1))
                break

        for pat in (
            r'"In use system memory"\s*=\s*(\d+)',
            r'"vramUsedBytes"\s*=\s*(\d+)',
            r'"Alloc system memory"\s*=\s*(\d+)',
        ):
            m = re.search(pat, text)
            if m:
                b = _safe_float(m.group(1))
                if b is not None:
                    vram_used_mb = b / (1024.0 * 1024.0)
                    break

        m_t = re.search(r'"Temperature\(C\)"\s*=\s*(\d+(?:\.\d+)?)', text)
        if m_t:
            temp_c = _safe_float(m_t.group(1))

        return {"util_pct": util, "vram_used_mb": vram_used_mb, "temp_c": temp_c}

    def _discover_static(self) -> list[dict[str, Any]]:
        if self._static_gpus is not None:
            return self._static_gpus
        unified_mb: float | None = None
        try:
            r_mem = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=1.5, check=False)
            if r_mem.returncode == 0:
                b = _safe_float(r_mem.stdout.strip())
                if b and b > 0:
                    unified_mb = b / (1024.0 * 1024.0)
        except Exception:
            pass
        try:
            res = subprocess.run(
                ["system_profiler", "SPDisplaysDataType", "-json"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                self._static_gpus = self.parse_system_profiler_json(res.stdout, unified_ram_mb=unified_mb)
                return self._static_gpus
        except Exception:
            pass
        self._static_gpus = []
        return []

    def sample_all(self) -> list[dict[str, Any]]:
        if not IS_MACOS:
            return []
        static = self._discover_static()
        if not static:
            return []

        stats: dict[str, float | None] = {"util_pct": None, "vram_used_mb": None, "temp_c": None}
        provider = "macOS Display Profiler"
        try:
            res = subprocess.run(
                ["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                stats = self.parse_ioreg_performance_stats(res.stdout)
                if any(v is not None for v in stats.values()):
                    provider = "macOS IOKit (IOAccelerator)"
        except Exception:
            pass

        gpus: list[dict[str, Any]] = []
        for idx, sg in enumerate(static):
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "available": True,
                        "vendor": sg["vendor"],
                        "name": sg["name"],
                        "driver_version": sg.get("driver_version") or "",
                        "provider": provider,
                        "unified_memory": bool(sg.get("unified_memory")),
                        "util_pct": stats["util_pct"] if idx == 0 else None,
                        "vram_used_mb": stats["vram_used_mb"] if idx == 0 else None,
                        "vram_total_mb": sg.get("vram_total_mb"),
                        "temp_c": stats["temp_c"] if idx == 0 else None,
                        "power_w": None,
                        "power_limit_w": None,
                        "fan_pct": None,
                    }
                )
            )
        return gpus


# ---------------------------------------------------------------------------
# Multi-Vendor GPU Orchestrator
# ---------------------------------------------------------------------------
class MultiVendorGpuMonitor:
    """Orchestrates platform-specific GPU telemetry across NVIDIA, AMD, Intel, Apple, and Other hardware."""

    def __init__(self) -> None:
        self._nvidia = _NvidiaProvider()
        self._linux_drm = _LinuxDrmSysfsProvider() if IS_LINUX else None
        self._amd_rocm = _AmdRocmSmiProvider()
        self._intel_xpu = _IntelXpuSmiProvider()
        self._win_wddm = _WindowsWddmProvider() if IS_WINDOWS else None
        self._macos = _MacOsGpuProvider() if IS_MACOS else None
        self._secondary_inventory: list[dict[str, Any]] = []
        self._inventory_scanned = False

    def sample(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Return `(primary_gpu_sample, all_detected_gpus)` using real platform providers."""
        collected: list[dict[str, Any]] = []

        # 1. NVIDIA native (NVML zero-subprocess -> nvidia-smi fallback)
        nv_gpus = self._nvidia.sample_all()
        collected.extend(nv_gpus)

        # 2. Platform-specific non-NVIDIA / multi-vendor providers
        if IS_LINUX:
            # Prefer zero-subprocess Linux DRM/sysfs for AMD, Intel, and Other DRM GPUs
            skip_v = {"NVIDIA"} if nv_gpus else set()
            drm_gpus = self._linux_drm.sample_all(skip_vendors=skip_v) if self._linux_drm else []
            # If ROCm CLI exists and DRM didn't already give rich AMD metrics, merge/use ROCm
            has_rich_amd = any(
                g["vendor"] == "AMD" and g.get("util_pct") is not None and g.get("vram_total_mb") is not None
                for g in drm_gpus
            )
            if not has_rich_amd:
                rocm_gpus = self._amd_rocm.sample_all()
                if rocm_gpus:
                    drm_gpus = [g for g in drm_gpus if g["vendor"] != "AMD"] + rocm_gpus
            # If Intel xpu-smi exists and DRM didn't expose Intel utilization, enrich Intel
            has_rich_intel = any(g["vendor"] == "Intel" and g.get("util_pct") is not None for g in drm_gpus)
            if not has_rich_intel:
                xpu_gpus = self._intel_xpu.sample_all()
                if xpu_gpus:
                    drm_gpus = [g for g in drm_gpus if g["vendor"] != "Intel"] + xpu_gpus
            collected.extend(drm_gpus)

        elif IS_WINDOWS:
            if not nv_gpus:
                # Try vendor CLIs first (AMD ROCm / Intel xpu-smi) if installed, then WDDM (+ optional LHM/OHM)
                rocm_gpus = self._amd_rocm.sample_all()
                xpu_gpus = self._intel_xpu.sample_all()
                collected.extend(rocm_gpus)
                collected.extend(xpu_gpus)
                wddm_gpus = self._win_wddm.sample_all() if self._win_wddm else []
                existing_vendors = {g["vendor"] for g in collected}
                for wg in wddm_gpus:
                    if wg["vendor"] not in existing_vendors:
                        collected.append(wg)
            else:
                # NVML already covers primary NVIDIA GPU with zero subprocess overhead.
                # Keep any secondary adapters if already inventoried without polling PowerShell every second.
                for sec in self._secondary_inventory:
                    if sec["vendor"] != "NVIDIA":
                        collected.append(sec)

        elif IS_MACOS:
            if self._macos:
                collected.extend(self._macos.sample_all())

        primary = _pick_primary_gpu(collected)
        if primary is None:
            return _finalize_gpu_sample(_empty_gpu_sample()), []

        summaries: list[dict[str, Any]] = []
        for g in collected:
            summaries.append(
                {
                    "vendor": g.get("vendor") or "",
                    "name": g.get("name") or "",
                    "provider": g.get("provider") or "",
                    "driver_version": g.get("driver_version") or "",
                    "vram_total_mb": g.get("vram_total_mb"),
                    "is_discrete": bool(g.get("is_discrete")),
                    "unified_memory": bool(g.get("unified_memory")),
                    "is_primary": g is primary,
                }
            )
        return primary, summaries


# ---------------------------------------------------------------------------
# Cross-Platform CPU Utilization, RAM & Thermal Readers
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
        self._has_baseline = False
        self._cpu_name = self._detect_cpu_name()
        self._logical_cores = os.cpu_count() or 1
        self.cpu_provider = (
            "Win32 GetSystemTimes"
            if IS_WINDOWS
            else ("Linux /proc/stat" if IS_LINUX else ("macOS loadavg" if IS_MACOS else "Unavailable"))
        )
        self.ram_provider = (
            "Win32 GlobalMemoryStatusEx"
            if IS_WINDOWS
            else ("Linux /proc/meminfo" if IS_LINUX else ("macOS sysctl/vm_stat" if IS_MACOS else "Unavailable"))
        )
        # Prime baseline CPU delta with a tiny pause so first sample can compute a real delta
        self.read_cpu_pct()
        if IS_WINDOWS or IS_LINUX:
            time.sleep(0.02)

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
        elif IS_MACOS:
            try:
                r = subprocess.run(
                    ["sysctl", "-n", "machdep.cpu.brand_string"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if r.returncode == 0 and r.stdout.strip():
                    return " ".join(r.stdout.split())
            except Exception:
                pass
        return platform.processor() or platform.machine() or "CPU"

    def read_cpu_pct(self) -> float | None:
        if IS_WINDOWS:
            try:
                idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
                if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                    i_val = (idle.dwHighDateTime << 32) | idle.dwLowDateTime
                    k_val = (kernel.dwHighDateTime << 32) | kernel.dwLowDateTime
                    u_val = (user.dwHighDateTime << 32) | user.dwLowDateTime
                    total = k_val + u_val
                    prev_i, prev_t = self._prev_idle, self._prev_total
                    had = self._has_baseline
                    self._prev_idle = i_val
                    self._prev_total = total
                    self._has_baseline = True
                    if had and total > prev_t:
                        busy = max(0.0, min(100.0, (1.0 - ((i_val - prev_i) / (total - prev_t))) * 100.0))
                        return round(busy, 1)
            except Exception:
                pass
            return None

        if IS_LINUX:
            try:
                first = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
                nums = [int(x) for x in first[1:8]]
                idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                total = sum(nums)
                prev_i, prev_t = self._prev_idle, self._prev_total
                had = self._has_baseline
                self._prev_idle = idle
                self._prev_total = total
                self._has_baseline = True
                if had and total > prev_t:
                    return round(max(0.0, min(100.0, (1.0 - ((idle - prev_i) / (total - prev_t))) * 100.0)), 1)
            except Exception:
                pass
            return None

        if IS_MACOS:
            try:
                load1 = os.getloadavg()[0]
                return round(max(0.0, min(100.0, (load1 / max(1, self._logical_cores)) * 100.0)), 1)
            except Exception:
                return None

        return None

    def read_ram(self) -> tuple[float | None, float | None, float | None]:
        """Return `(used_gb, total_gb, pct)` or `(None, None, None)` if unavailable."""
        if IS_WINDOWS:
            try:
                st = _MemoryStatusEx()
                st.dwLength = ctypes.sizeof(_MemoryStatusEx)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) and st.ullTotalPhys > 0:
                    total_gb = st.ullTotalPhys / (1024.0**3)
                    used_gb = (st.ullTotalPhys - st.ullAvailPhys) / (1024.0**3)
                    pct = (used_gb / total_gb) * 100.0
                    return round(used_gb, 2), round(total_gb, 2), round(pct, 1)
            except Exception:
                pass
            return None, None, None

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
            return None, None, None

        if IS_MACOS:
            try:
                r_tot = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=1.5, check=False)
                r_vm = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=1.5, check=False)
                if r_tot.returncode == 0 and r_vm.returncode == 0:
                    total_bytes = float(r_tot.stdout.strip())
                    page_m = re.search(r"page size of (\d+) bytes", r_vm.stdout)
                    page_sz = int(page_m.group(1)) if page_m else 4096
                    pages: dict[str, int] = {}
                    for ln in r_vm.stdout.splitlines():
                        m = re.match(r"^([^:]+):\s+(\d+)\.", ln.strip())
                        if m:
                            pages[m.group(1).strip().lower()] = int(m.group(2))
                    active = pages.get("pages active", 0)
                    wired = pages.get("pages wired down", 0)
                    compressed = pages.get("pages occupied by compressor", 0)
                    used_bytes = (active + wired + compressed) * page_sz
                    if total_bytes > 0:
                        total_gb = total_bytes / (1024.0**3)
                        used_gb = min(total_gb, max(0.0, used_bytes / (1024.0**3)))
                        return round(used_gb, 2), round(total_gb, 2), round((used_gb / total_gb) * 100.0, 1)
            except Exception:
                pass
            return None, None, None

        return None, None, None


def probe_cpu_temperature() -> tuple[float | None, str]:
    """Best-effort cross-platform CPU temperature probe -> `(temp_c, source_label)`."""
    if IS_LINUX:
        # 1. hwmon coretemp (Intel) / k10temp & zenpower (AMD) / cpu / acpitz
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
                elif not any(k in nm for k in ("amdgpu", "nouveau", "nvme", "iwlwifi")):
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
        return None, "Unavailable (no OS thermal sensor)"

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

    if IS_MACOS:
        return None, "Unavailable (macOS SMC restricted)"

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

    def __init__(self, workspace_dir: Path | None = None, gpu_monitor: MultiVendorGpuMonitor | None = None) -> None:
        self._lock = threading.RLock()
        self.workspace_dir: Path = workspace_dir or (Path.cwd() / "workspace")
        self._gpu_monitor = gpu_monitor or MultiVendorGpuMonitor()
        self._cpu_ram = _CpuRamReader()

        self.settings = HardwareSettings()
        self._running = False
        self._thread: threading.Thread | None = None

        # Latest honest nullable sample & rolling 60s sparkline history
        self._latest_gpu: dict[str, Any] = _finalize_gpu_sample(_empty_gpu_sample())
        self._detected_gpus: list[dict[str, Any]] = []
        self._cpu_util_pct: float | None = None
        self._cpu_temp_c: float | None = None
        self._cpu_temp_source: str = "Probing…"
        self._last_cpu_temp_ts: float = 0.0
        self._ram_used_gb: float | None = None
        self._ram_total_gb: float | None = None
        self._ram_pct: float | None = None
        self._storage: list[dict[str, Any]] = []
        self._last_sample_ts: float = 0.0

        self._history: dict[str, list[float | None]] = {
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
            vol_key = probe.drive.upper() if IS_WINDOWS and probe.drive else str(probe.anchor or probe)
            if vol_key in seen_vols:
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
        gpu, all_gpus = self._gpu_monitor.sample()
        cpu_pct = self._cpu_ram.read_cpu_pct()
        ram_used, ram_total, ram_pct = self._cpu_ram.read_ram()
        drives = self._read_storage_drives()

        cpu_temp: tuple[float | None, str] | None = None
        if probe_temp:
            cpu_temp = probe_cpu_temperature()

        with self._lock:
            self._latest_gpu = _finalize_gpu_sample(gpu)
            self._detected_gpus = list(all_gpus)
            self._cpu_util_pct = cpu_pct
            self._ram_used_gb = ram_used
            self._ram_total_gb = ram_total
            self._ram_pct = ram_pct
            self._storage = drives
            if cpu_temp is not None:
                self._cpu_temp_c, self._cpu_temp_source = cpu_temp
                self._last_cpu_temp_ts = time.monotonic()
            self._last_sample_ts = time.time()

            def _push(key: str, val: float | None) -> None:
                arr = self._history[key]
                arr.append(round(float(val), 1) if val is not None else None)
                if len(arr) > _MAX_HISTORY_POINTS:
                    del arr[: len(arr) - _MAX_HISTORY_POINTS]

            _push("gpu_util", self._latest_gpu.get("util_pct"))
            _push("vram_pct", self._latest_gpu.get("vram_pct"))
            _push("cpu_util", cpu_pct)
            _push("ram_pct", ram_pct)
            _push("gpu_temp", self._latest_gpu.get("temp_c"))
            _push("gpu_power", self._latest_gpu.get("power_w"))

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
            if vram_mb <= 0:
                det_mb = self._latest_gpu.get("vram_total_mb")
                if det_mb is not None and det_mb > 0:
                    vram_mb = int(det_mb)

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
        before_mb = self._latest_gpu.get("vram_used_mb")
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
        if comfy_ok:
            time.sleep(0.25)
        self.sample_once(probe_temp=False)
        after_mb = self._latest_gpu.get("vram_used_mb")
        freed_mb: float | None = (
            max(0.0, round(float(before_mb) - float(after_mb), 1))
            if (before_mb is not None and after_mb is not None)
            else None
        )

        res = {
            "ok": comfy_ok,
            "reason": reason,
            "before_vram_mb": round(float(before_mb), 1) if before_mb is not None else None,
            "after_vram_mb": round(float(after_mb), 1) if after_mb is not None else None,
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
            vram_pct = self._latest_gpu.get("vram_pct")
            has_gpu = bool(self._latest_gpu.get("available"))
            last_done = self._last_job_finished_ts
            last_free = self._last_auto_free_ts

        if not has_gpu or vram_pct is None or self._has_active_generation_jobs():
            return

        now = time.monotonic()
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
    def build_model_compatibility(
        self,
        *,
        vram_mb_override: float | None = None,
        ram_gb_override: float | None = None,
        vendor_override: str | None = None,
    ) -> list[dict[str, Any]]:
        from .generator import MODEL_SPECS, get_model_availability

        with self._lock:
            if vram_mb_override is not None:
                has_gpu = vram_mb_override > 0
                total_vram_gb: float | None = (vram_mb_override / 1024.0) if vram_mb_override > 0 else 0.0
                free_vram_gb: float | None = total_vram_gb
                gpu_vendor = vendor_override if vendor_override is not None else ("NVIDIA" if has_gpu else "")
                gpu_name = str(self._latest_gpu.get("name") or "GPU")
            else:
                has_gpu = bool(self._latest_gpu.get("available"))
                tot_mb = self._latest_gpu.get("vram_total_mb")
                used_mb = self._latest_gpu.get("vram_used_mb")
                total_vram_gb = (float(tot_mb) / 1024.0) if (tot_mb is not None and tot_mb > 0) else None
                free_vram_gb = (
                    max(0.0, (float(tot_mb) - float(used_mb)) / 1024.0)
                    if (tot_mb is not None and used_mb is not None)
                    else None
                )
                gpu_vendor = vendor_override if vendor_override is not None else str(self._latest_gpu.get("vendor") or "")
                gpu_name = str(self._latest_gpu.get("name") or "GPU")

            total_ram_gb = ram_gb_override if ram_gb_override is not None else self._ram_total_gb

        try:
            avail = get_model_availability()
        except Exception:
            avail = {}

        backend_note = ""
        if gpu_vendor == "AMD":
            backend_note = " (AMD GPU: requires ROCm on Linux or DirectML/ZLUDA in ComfyUI)"
        elif gpu_vendor == "Intel":
            backend_note = " (Intel GPU: requires Intel XPU / DirectML build of ComfyUI)"
        elif gpu_vendor == "Apple":
            backend_note = " (Apple Silicon: runs via Metal MPS unified memory)"

        out: list[dict[str, Any]] = []
        for mid, spec in MODEL_SPECS.items():
            kind = str(spec.get("kind") or "image")
            disk_gb = round(sum(float(f["size_gb"]) for f in spec["files"]), 2)
            est_vram, est_ram = _MODEL_VRAM_ESTIMATES.get(
                mid, (max(4.0, round(disk_gb * 0.75, 1)), max(12.0, round(disk_gb * 1.4, 1)))
            )
            ready = bool(avail.get(mid, {}).get("ready"))

            status = "optimal"
            warning: str | None = None
            recommended_alt: str | None = None

            if kind == "utility" and mid in ("kokoro_tts", "face_swap"):
                status = "optimal"
                warning = None
            elif not has_gpu:
                status = "warning"
                warning = f"No supported GPU detected (~{est_vram:.1f} GB VRAM required). CPU fallback will be very slow."
            elif total_vram_gb is None or total_vram_gb <= 0.1:
                status = "tight" if est_vram <= 8.0 else "warning"
                warning = f"Dedicated VRAM capacity unavailable for {gpu_name}; model needs ~{est_vram:.1f} GB VRAM{backend_note}."
            elif total_vram_gb >= est_vram + 1.0:
                status = "optimal"
                if free_vram_gb is not None and free_vram_gb < est_vram * 0.75 and vram_mb_override is None:
                    warning = f"Fits in {total_vram_gb:.0f} GB GPU, but only {free_vram_gb:.1f} GB VRAM currently free — click Free VRAM."
                elif backend_note and vram_mb_override is None:
                    warning = f"Fits in {total_vram_gb:.0f} GB {gpu_vendor} VRAM{backend_note}."
            elif total_vram_gb >= est_vram * 0.65:
                status = "tight"
                warning = f"Needs ~{est_vram:.1f} GB VRAM (you have {total_vram_gb:.1f} GB). Enable Low-VRAM Safe profile for smooth offload{backend_note}."
            else:
                status = "warning"
                warning = f"Exceeds your {total_vram_gb:.1f} GB VRAM (est. {est_vram:.1f} GB required). High risk of OOM or heavy swapping{backend_note}."
                if kind == "video":
                    recommended_alt = "wan22_5b"
                elif kind == "image":
                    recommended_alt = "z_image_turbo"
                elif kind == "audio":
                    recommended_alt = "ace_step_music"

            if total_ram_gb is not None and total_ram_gb > 0 and total_ram_gb < est_ram and status == "optimal":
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
            vram_used = self._latest_gpu.get("vram_used_mb")
            entry = {
                "id": uuid.uuid4().hex[:10],
                "model_id": model_id,
                "kind": kind,
                "duration_sec": round(max(0.01, float(duration_sec)), 2),
                "steps": int(steps) if steps else None,
                "sec_per_step": round(float(duration_sec) / steps, 2) if (steps and steps > 0) else None,
                "vram_used_mb": round(float(vram_used), 1) if vram_used is not None else None,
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
            # 1. CPU Compute Throughput (SHA-256)
            with self._lock:
                self._bench_stage = "Benchmarking CPU compute…"
                self._bench_pct = 20.0
            t0 = time.perf_counter()
            payload = os.urandom(2 * 1024 * 1024)
            for _ in range(40):
                hashlib.sha256(payload).digest()
            cpu_dt = max(0.001, time.perf_counter() - t0)
            cpu_mbps = round((40 * 2.0) / cpu_dt, 1)

            # 2. System RAM Bandwidth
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

            # 3. Storage Sequential Write / Read (48 MB temp file on workspace drive)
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

            # 4. FFmpeg Video Encode FPS (vendor-appropriate hardware encoder with libx264 fallback)
            with self._lock:
                self._bench_stage = "Benchmarking video encoder…"
                self._bench_pct = 88.0
                vendor = str(self._latest_gpu.get("vendor") or "")
            encode_fps = 0.0
            encode_codec = "none"
            if shutil.which("ffmpeg"):
                if vendor == "NVIDIA":
                    codecs = ["h264_nvenc", "libx264"]
                elif vendor == "AMD":
                    codecs = ["h264_amf", "libx264"] if IS_WINDOWS else ["h264_vaapi", "libx264"]
                elif vendor == "Intel":
                    codecs = ["h264_qsv", "libx264"]
                elif vendor == "Apple":
                    codecs = ["h264_videotoolbox", "libx264"]
                else:
                    codecs = ["libx264"]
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
                    try:
                        pr = subprocess.run(cmd, capture_output=True, timeout=8, check=False, **_no_window_kwargs())
                    except (subprocess.TimeoutExpired, OSError):
                        continue
                    if pr.returncode == 0:
                        encode_fps = round(60.0 / max(0.05, time.perf_counter() - te), 1)
                        encode_codec = codec
                        break

            # Composite AI Studio Readiness Score (0..100)
            vram_mb = self._latest_gpu.get("vram_total_mb")
            vram_gb = (float(vram_mb) / 1024.0) if (vram_mb is not None and vram_mb > 0) else None
            ram_tot = float(self._ram_total_gb or 0.0)
            gpu_pts = min(45.0, ((vram_gb or 0.0) / 24.0) * 45.0)
            cpu_pts = min(20.0, (cpu_mbps / 1200.0) * 20.0)
            ram_pts = min(15.0, (min(ram_tot, 64.0) / 32.0) * 10.0 + min(5.0, (ram_gbps / 20.0) * 5.0))
            disk_pts = min(10.0, (min(read_mbps, 2000.0) / 1000.0) * 10.0)
            enc_pts = min(10.0, (min(encode_fps, 240.0) / 120.0) * 10.0) if encode_fps > 0 else 5.0
            score = int(round(max(10.0, min(100.0, gpu_pts + cpu_pts + ram_pts + disk_pts + enc_pts))))
            rating = (
                "Workstation"
                if score >= 85
                else ("High-End" if score >= 68 else ("Capable" if score >= 48 else "Entry / Low-VRAM"))
            )

            result = {
                "id": uuid.uuid4().hex[:10],
                "timestamp": time.time(),
                "score": score,
                "rating": rating,
                "gpu_name": str(self._latest_gpu.get("name") or "CPU-only"),
                "vram_gb": round(vram_gb, 1) if vram_gb is not None else None,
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
        has_gpu = bool(self._latest_gpu.get("available"))
        vram_mb = self._latest_gpu.get("vram_total_mb")
        if not has_gpu:
            return "CPU-Only", "low_vram"
        if vram_mb is None or vram_mb <= 0:
            vendor = str(self._latest_gpu.get("vendor") or "GPU")
            return f"{vendor} (VRAM unknown)", "low_vram"
        vram_gb = float(vram_mb) / 1024.0
        if vram_gb >= 22.0:
            return "Workstation (24GB+)", "max_performance"
        if vram_gb >= 14.0:
            return "High-End (16GB)", "balanced"
        if vram_gb >= 7.5:
            return "Mid-Range (8–12GB)", "low_vram"
        return "Entry / Low-VRAM", "low_vram"

    def get_snapshot(self, *, include_compatibility: bool = True) -> dict[str, Any]:
        with self._lock:
            gpu = dict(self._latest_gpu)
            tier_label, rec_prof = self._recommended_profile_locked()
            vram_used_mb = gpu.get("vram_used_mb")
            vram_total_mb = gpu.get("vram_total_mb")
            vram_used_gb = round(float(vram_used_mb) / 1024.0, 2) if vram_used_mb is not None else None
            vram_total_gb = round(float(vram_total_mb) / 1024.0, 2) if vram_total_mb is not None else None

            specs = {
                "gpu_name": gpu.get("name") or "No supported GPU detected",
                "gpu_vendor": gpu.get("vendor") or "",
                "gpu_provider": gpu.get("provider") or "None",
                "gpu_available": bool(gpu.get("available")),
                "gpu_driver": gpu.get("driver_version") or "",
                "gpu_unified_memory": bool(gpu.get("unified_memory")),
                "vram_total_gb": vram_total_gb,
                "gpus": list(self._detected_gpus),
                "cpu_name": self._cpu_ram._cpu_name,
                "cpu_threads": self._cpu_ram._logical_cores,
                "cpu_provider": self._cpu_ram.cpu_provider,
                "ram_total_gb": self._ram_total_gb,
                "ram_provider": self._cpu_ram.ram_provider,
                "platform": sys.platform,
                "hardware_tier": tier_label,
                "recommended_profile": rec_prof,
            }
            readings = {
                "gpu_util_pct": gpu.get("util_pct"),
                "vram_used_gb": vram_used_gb,
                "vram_total_gb": vram_total_gb,
                "vram_used_mb": vram_used_mb,
                "vram_total_mb": vram_total_mb,
                "vram_pct": gpu.get("vram_pct"),
                "gpu_temp_c": gpu.get("temp_c"),
                "gpu_power_w": gpu.get("power_w"),
                "gpu_power_limit_w": gpu.get("power_limit_w"),
                "gpu_fan_pct": gpu.get("fan_pct"),
                "gpu_vendor": gpu.get("vendor") or "",
                "gpu_provider": gpu.get("provider") or "None",
                "gpu_unavailable_notes": dict(gpu.get("unavailable_notes") or {}),
                "cpu_util_pct": self._cpu_util_pct,
                "cpu_provider": self._cpu_ram.cpu_provider,
                "cpu_temp_c": self._cpu_temp_c,
                "cpu_temp_source": self._cpu_temp_source,
                "ram_used_gb": self._ram_used_gb,
                "ram_total_gb": self._ram_total_gb,
                "ram_pct": self._ram_pct,
                "ram_provider": self._cpu_ram.ram_provider,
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
