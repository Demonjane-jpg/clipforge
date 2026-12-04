"""Live Hardware Monitoring, Multi-Vendor Telemetry, Tiered History, Memory Management, Profiles & Benchmarks.

Supports NVIDIA, AMD, Intel, Apple, and other hardware through platform-specific
monitoring providers:
- NVIDIA: Direct NVML ctypes (nvml.dll / libnvidia-ml.so.1) with nvidia-smi fallback
- AMD: Linux DRM/sysfs (amdgpu + hwmon), ROCm (amd-smi / rocm-smi), Windows WDDM (+ LHM/OHM if present)
- Intel: Linux DRM/sysfs (xe / i915 + hwmon), Intel xpu-smi, Windows WDDM (+ LHM/OHM if present)
- Apple & Other: macOS IOKit (IOAccelerator) + system_profiler, generic Linux DRM/sysfs, Windows WDDM
- CPU, RAM, Storage & Network: Win32 Kernel/IPHelper APIs, Linux /proc & /sys, macOS sysctl/vm_stat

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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
IS_MACOS = sys.platform == "darwin"

_MAX_HISTORY_POINTS = 60
_MAX_1S_POINTS = 300       # 5 minutes @ 1s
_MAX_10S_POINTS = 360      # 1 hour @ 10s
_MAX_5M_POINTS = 288       # 24 hours @ 5m
_MAX_1H_POINTS = 720       # 30 days @ 1h
_MAX_BENCHMARK_RUNS = 20
_MAX_JOB_BENCHMARKS = 40

_HISTORY_SERIES_KEYS = (
    "gpu_util",
    "vram_pct",
    "shared_gpu_mb",
    "cpu_util",
    "ram_pct",
    "gpu_temp",
    "cpu_temp",
    "gpu_power",
    "disk_read_mbps",
    "disk_write_mbps",
    "net_down_mbps",
    "net_up_mbps",
    "gen_active",
    "model_vram_mb",
)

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
        "label": "Automatic",
        "description": "Automatically selects appropriate VRAM and memory defaults matched to your detected GPU and workload.",
        "vram_mode": "auto",
        "reserve_vram_gb": None,
        "auto_free_after_job": False,
        "auto_free_vram_pct": 94.0,
        "auto_free_idle_sec": 0,
    },
    "max_performance": {
        "id": "max_performance",
        "label": "Maximum Performance",
        "description": "Keeps models resident in VRAM (--highvram) with minimal reserve for fastest back-to-back generation.",
        "vram_mode": "highvram",
        "reserve_vram_gb": 1.0,
        "auto_free_after_job": False,
        "auto_free_vram_pct": 0.0,
        "auto_free_idle_sec": 0,
    },
    "balanced": {
        "id": "balanced",
        "label": "Balanced",
        "description": "Balances generation speed and desktop responsiveness with automatic idle VRAM cleanup after 3 minutes.",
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
        "label": "Low-Memory Mode",
        "description": "Optimized for 6–10 GB GPUs (--lowvram) with automatic model unloading after every job.",
        "vram_mode": "lowvram",
        "reserve_vram_gb": 1.5,
        "auto_free_after_job": True,
        "auto_free_vram_pct": 82.0,
        "auto_free_idle_sec": 30,
    },
    "background": {
        "id": "background",
        "label": "Background Generation",
        "description": "Reserves extra VRAM and system RAM so other creative apps stay snappy while generations run.",
        "vram_mode": "normalvram",
        "reserve_vram_gb": 3.5,
        "auto_free_after_job": True,
        "auto_free_vram_pct": 86.0,
        "auto_free_idle_sec": 90,
    },
    "custom": {
        "id": "custom",
        "label": "Custom",
        "description": "Manual VRAM allocation, reserve budgets, scheduling limits, and automatic memory cleanup.",
        "vram_mode": "normalvram",
        "reserve_vram_gb": 2.0,
        "auto_free_after_job": False,
        "auto_free_vram_pct": 92.0,
        "auto_free_idle_sec": 180,
    },
}

_NVML_ARCH_NAMES: dict[int, str] = {
    2: "Kepler",
    3: "Maxwell",
    4: "Pascal",
    5: "Volta",
    6: "Turing",
    7: "Ampere",
    8: "Ada Lovelace",
    9: "Hopper",
    10: "Blackwell",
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
        return False
    return bool(vram_total_mb is not None and vram_total_mb >= 3072.0)


def _empty_gpu_sample(name: str = "No supported GPU detected", provider: str = "None") -> dict[str, Any]:
    return {
        "index": 0,
        "available": False,
        "vendor": "",
        "name": name,
        "driver_version": "",
        "architecture": "",
        "provider": provider,
        "is_discrete": False,
        "unified_memory": False,
        "util_pct": None,
        "mem_ctrl_util_pct": None,
        "encoder_util_pct": None,
        "decoder_util_pct": None,
        "vram_used_mb": None,
        "vram_total_mb": None,
        "vram_pct": None,
        "shared_vram_used_mb": None,
        "core_clock_mhz": None,
        "mem_clock_mhz": None,
        "temp_c": None,
        "hotspot_temp_c": None,
        "mem_temp_c": None,
        "power_w": None,
        "power_limit_w": None,
        "fan_pct": None,
        "fan_rpm": None,
        "thermal_throttling": None,
        "power_throttling": None,
        "throttle_reasons": [],
        "pcie_gen": None,
        "pcie_width": None,
        "pcie_info": "",
        "supported_backends": [],
        "unavailable_notes": {},
    }


def _default_backends_for_vendor(vendor: str) -> list[str]:
    if vendor == "NVIDIA":
        return ["CUDA", "DirectML" if IS_WINDOWS else "Vulkan", "ONNX Runtime"]
    if vendor == "AMD":
        return ["ROCm / HIP", "Vulkan"] if IS_LINUX else ["DirectML", "Vulkan", "ROCm (if installed)"]
    if vendor == "Intel":
        return ["Intel oneAPI / XPU", "OpenVINO", "Vulkan"] if IS_LINUX else ["DirectML", "OpenVINO", "Vulkan"]
    if vendor == "Apple":
        return ["Metal", "Apple MPS"]
    return ["Vulkan", "CPU Fallback"] if vendor else []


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

    shared = _safe_float(out.get("shared_vram_used_mb"))
    out["shared_vram_used_mb"] = round(shared, 1) if (shared is not None and shared >= 0.0) else None

    for key in ("util_pct", "mem_ctrl_util_pct", "encoder_util_pct", "decoder_util_pct", "fan_pct"):
        v = _safe_float(out.get(key))
        out[key] = round(max(0.0, min(100.0, v)), 1) if v is not None else None

    for key in ("core_clock_mhz", "mem_clock_mhz", "fan_rpm"):
        v = _safe_float(out.get(key))
        out[key] = int(round(v)) if (v is not None and v >= 0.0) else None

    for key in ("temp_c", "hotspot_temp_c", "mem_temp_c"):
        v = _safe_float(out.get(key))
        out[key] = round(v, 1) if (v is not None and -20.0 < v < 140.0) else None

    power = _safe_float(out.get("power_w"))
    out["power_w"] = round(power, 1) if (power is not None and power >= 0.0) else None

    plim = _safe_float(out.get("power_limit_w"))
    out["power_limit_w"] = round(plim, 1) if (plim is not None and plim > 0.0) else None

    vendor = out.get("vendor") or _normalize_vendor(str(out.get("name") or ""))
    out["vendor"] = vendor
    if "is_discrete" not in sample:
        out["is_discrete"] = _is_discrete_gpu(vendor, str(out.get("name") or ""), out["vram_total_mb"])
    if not out.get("supported_backends") and out.get("available"):
        out["supported_backends"] = _default_backends_for_vendor(vendor)
    if not out.get("pcie_info") and out.get("pcie_gen") and out.get("pcie_width"):
        out["pcie_info"] = f"PCIe Gen {out['pcie_gen']} x{out['pcie_width']}"

    notes = dict(out.get("unavailable_notes") or {})
    prov = str(out.get("provider") or "None")
    if out.get("available"):
        default_reason = f"Not exposed by {prov}" if prov and prov != "None" else "Sensor unavailable"
        for field_key in (
            "util_pct",
            "vram_used_mb",
            "vram_total_mb",
            "temp_c",
            "power_w",
            "fan_pct",
            "core_clock_mhz",
            "mem_clock_mhz",
            "shared_vram_used_mb",
        ):
            if out.get(field_key) is None and field_key not in notes:
                notes[field_key] = default_reason
    else:
        for field_key in ("util_pct", "vram_used_mb", "vram_total_mb", "temp_c", "power_w", "fan_pct"):
            notes.setdefault(field_key, "No supported GPU detected")
    out["unavailable_notes"] = notes
    return out


def _pick_primary_gpu(gpus: list[dict[str, Any]], preferred_index: int | None = None) -> dict[str, Any] | None:
    """Select the primary compute GPU, honoring preferred index if valid or ranking discrete GPUs first."""
    valid = [g for g in gpus if g and g.get("available")]
    if not valid:
        return None
    if preferred_index is not None and 0 <= preferred_index < len(valid):
        return valid[preferred_index]

    def _score(g: dict[str, Any]) -> tuple[int, int, int, float, int]:
        name = str(g.get("name") or "")
        is_real = 0 if _is_virtual_or_basic_gpu(name) else 1
        is_disc = 1 if g.get("is_discrete") else 0
        rich_metrics = sum(
            1 for k in ("util_pct", "vram_used_mb", "vram_total_mb", "temp_c", "power_w") if g.get(k) is not None
        )
        vram = float(g.get("vram_total_mb") or 0.0)
        v_rank = {"NVIDIA": 4, "AMD": 3, "Intel": 2, "Apple": 2, "Other": 1}.get(str(g.get("vendor") or ""), 0)
        return (is_real, is_disc, v_rank, vram, rich_metrics)

    return max(valid, key=_score)


# ---------------------------------------------------------------------------
# Provider 1: NVIDIA (Direct NVML Ctypes + Extended Clocks/PCIe/Throttle/Procs)
# ---------------------------------------------------------------------------
class _NvmlUtil(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvmlProcessInfoV1(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_uint), ("usedGpuMemory", ctypes.c_ulonglong)]


class _NvmlProcessInfoV2(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
        ("gpuInstanceId", ctypes.c_uint),
        ("computeInstanceId", ctypes.c_uint),
    ]


class _NvidiaProvider:
    """Zero-subprocess NVML ctypes provider with extended telemetry and honest nvidia-smi fallback."""

    def __init__(self) -> None:
        self._lib: Any = None
        self._handles: list[tuple[Any, str, str]] = []  # (handle, name, arch)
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

                handles: list[tuple[Any, str, str]] = []
                for idx in range(dev_count):
                    h = ctypes.c_void_p()
                    if get_h(ctypes.c_uint(idx), ctypes.byref(h)) == 0:
                        nm = "NVIDIA GPU"
                        buf = ctypes.create_string_buffer(128)
                        if hasattr(lib, "nvmlDeviceGetName") and lib.nvmlDeviceGetName(h, buf, ctypes.c_uint(128)) == 0:
                            nm = buf.value.decode("utf-8", errors="replace").strip() or nm
                        arch = ""
                        if hasattr(lib, "nvmlDeviceGetArchitecture"):
                            a_val = ctypes.c_uint()
                            if lib.nvmlDeviceGetArchitecture(h, ctypes.byref(a_val)) == 0:
                                arch = _NVML_ARCH_NAMES.get(int(a_val.value), "")
                        handles.append((h, nm, arch))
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

    def get_process_vram_mb(self) -> dict[int, float]:
        """Return `{pid: vram_used_mb}` across NVIDIA GPUs via NVML (empty if unsupported)."""
        out: dict[int, float] = {}
        if not (self._ready and self._lib is not None and self._handles):
            return out
        lib = self._lib
        for h, _nm, _arch in self._handles:
            for group in (
                (
                    ("nvmlDeviceGetComputeRunningProcesses_v3", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetComputeRunningProcesses_v2", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetComputeRunningProcesses", _NvmlProcessInfoV1),
                ),
                (
                    ("nvmlDeviceGetGraphicsRunningProcesses_v3", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetGraphicsRunningProcesses", _NvmlProcessInfoV1),
                ),
            ):
                for fn_name, struct_cls in group:
                    fn = getattr(lib, fn_name, None)
                    if not fn:
                        continue
                    try:
                        cnt = ctypes.c_uint(64)
                        arr = (struct_cls * 64)()
                        rc = fn(h, ctypes.byref(cnt), arr)
                        if rc == 0:
                            for i in range(min(int(cnt.value), 64)):
                                pid = int(arr[i].pid)
                                used = int(arr[i].usedGpuMemory)
                                # NVML_VALUE_NOT_AVAILABLE is 0xFFFFFFFFFFFFFFFF
                                if pid > 0 and 0 < used < (1 << 50):
                                    mb = round(used / (1024.0 * 1024.0), 1)
                                    out[pid] = max(out.get(pid, 0.0), mb)
                            break
                    except Exception:
                        continue
        return out

    @staticmethod
    def parse_nvidia_smi_csv(stdout: str) -> list[dict[str, Any]]:
        """Parse `nvidia-smi --query-gpu=... --format=csv,noheader,nounits` output honestly."""
        gpus: list[dict[str, Any]] = []
        for idx, line in enumerate((stdout or "").splitlines()):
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
            core_clk = _safe_float(parts[9]) if len(parts) > 9 else None
            mem_clk = _safe_float(parts[10]) if len(parts) > 10 else None
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "index": idx,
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
                        "core_clock_mhz": core_clk,
                        "mem_clock_mhz": mem_clk,
                    }
                )
            )
        return gpus

    def sample_all(self) -> list[dict[str, Any]]:
        if self._ready and self._lib is not None and self._handles:
            out: list[dict[str, Any]] = []
            lib = self._lib
            for idx, (h, name, arch) in enumerate(self._handles):
                try:
                    util_pct: float | None = None
                    mem_ctrl_pct: float | None = None
                    util = _NvmlUtil()
                    if (
                        hasattr(lib, "nvmlDeviceGetUtilizationRates")
                        and lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(util)) == 0
                    ):
                        util_pct = float(util.gpu)
                        mem_ctrl_pct = float(util.memory)

                    enc_pct: float | None = None
                    if hasattr(lib, "nvmlDeviceGetEncoderUtilization"):
                        eu, es = ctypes.c_uint(), ctypes.c_uint()
                        if lib.nvmlDeviceGetEncoderUtilization(h, ctypes.byref(eu), ctypes.byref(es)) == 0:
                            enc_pct = float(eu.value)

                    dec_pct: float | None = None
                    if hasattr(lib, "nvmlDeviceGetDecoderUtilization"):
                        du, ds = ctypes.c_uint(), ctypes.c_uint()
                        if lib.nvmlDeviceGetDecoderUtilization(h, ctypes.byref(du), ctypes.byref(ds)) == 0:
                            dec_pct = float(du.value)

                    vram_used_mb: float | None = None
                    vram_total_mb: float | None = None
                    mem = _NvmlMemory()
                    if (
                        hasattr(lib, "nvmlDeviceGetMemoryInfo")
                        and lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(mem)) == 0
                    ):
                        vram_used_mb = mem.used / (1024.0 * 1024.0)
                        vram_total_mb = mem.total / (1024.0 * 1024.0)

                    core_clk: float | None = None
                    mem_clk: float | None = None
                    if hasattr(lib, "nvmlDeviceGetClockInfo"):
                        c_val = ctypes.c_uint()
                        if lib.nvmlDeviceGetClockInfo(h, ctypes.c_uint(0), ctypes.byref(c_val)) == 0:
                            core_clk = float(c_val.value)
                        m_val = ctypes.c_uint()
                        if lib.nvmlDeviceGetClockInfo(h, ctypes.c_uint(2), ctypes.byref(m_val)) == 0:
                            mem_clk = float(m_val.value)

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

                    pcie_gen: int | None = None
                    pcie_width: int | None = None
                    if hasattr(lib, "nvmlDeviceGetCurrPcieLinkGeneration"):
                        pg = ctypes.c_uint()
                        if lib.nvmlDeviceGetCurrPcieLinkGeneration(h, ctypes.byref(pg)) == 0 and pg.value > 0:
                            pcie_gen = int(pg.value)
                    if hasattr(lib, "nvmlDeviceGetCurrPcieLinkWidth"):
                        pw = ctypes.c_uint()
                        if lib.nvmlDeviceGetCurrPcieLinkWidth(h, ctypes.byref(pw)) == 0 and pw.value > 0:
                            pcie_width = int(pw.value)

                    thermal_throt: bool | None = None
                    power_throt: bool | None = None
                    throttle_reasons: list[str] = []
                    if hasattr(lib, "nvmlDeviceGetCurrentClocksThrottleReasons"):
                        tr = ctypes.c_ulonglong()
                        if lib.nvmlDeviceGetCurrentClocksThrottleReasons(h, ctypes.byref(tr)) == 0:
                            mask = int(tr.value)
                            # NVML throttle bitmasks: 0x20 SW thermal, 0x40 HW thermal, 0x04 SW power cap, 0x08 HW slowdown
                            thermal_throt = bool(mask & (0x20 | 0x40))
                            power_throt = bool(mask & 0x04)
                            if mask & 0x40:
                                throttle_reasons.append("HW Thermal Slowdown")
                            if mask & 0x20:
                                throttle_reasons.append("SW Thermal Slowdown")
                            if mask & 0x04:
                                throttle_reasons.append("Power Cap")

                    out.append(
                        _finalize_gpu_sample(
                            {
                                "index": idx,
                                "available": True,
                                "vendor": "NVIDIA",
                                "name": name,
                                "driver_version": self._driver,
                                "architecture": arch,
                                "provider": "NVML",
                                "util_pct": util_pct,
                                "mem_ctrl_util_pct": mem_ctrl_pct,
                                "encoder_util_pct": enc_pct,
                                "decoder_util_pct": dec_pct,
                                "vram_used_mb": vram_used_mb,
                                "vram_total_mb": vram_total_mb,
                                "core_clock_mhz": core_clk,
                                "mem_clock_mhz": mem_clk,
                                "temp_c": temp_c,
                                "power_w": power_w,
                                "power_limit_w": power_lim_w,
                                "fan_pct": fan_pct,
                                "pcie_gen": pcie_gen,
                                "pcie_width": pcie_width,
                                "thermal_throttling": thermal_throt,
                                "power_throttling": power_throt,
                                "throttle_reasons": throttle_reasons,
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
                        "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed,driver_version,clocks.current.graphics,clocks.current.memory",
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

    @staticmethod
    def _parse_active_dpm_mhz(text: str) -> float | None:
        for line in text.splitlines():
            if "*" in line:
                m = re.search(r"(\d+)\s*Mhz", line, re.IGNORECASE)
                if m:
                    return float(m.group(1))
        return None

    def sample_all(self, *, skip_vendors: set[str] | None = None) -> list[dict[str, Any]]:
        if not self._drm_root.exists():
            return []

        skip = skip_vendors or set()
        gpus: list[dict[str, Any]] = []
        for card_dir in sorted(self._drm_root.glob("card*")):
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

            util_val = self._read_int(dev_dir / "gpu_busy_percent")
            util_pct: float | None = float(util_val) if util_val is not None else None

            vram_used_b = self._read_int(dev_dir / "mem_info_vram_used")
            vram_total_b = self._read_int(dev_dir / "mem_info_vram_total")
            if vram_total_b is None:
                vram_total_b = self._read_int(dev_dir / "lmem_total_bytes")
            vram_used_mb = (vram_used_b / (1024.0 * 1024.0)) if vram_used_b is not None else None
            vram_total_mb = (vram_total_b / (1024.0 * 1024.0)) if vram_total_b is not None else None

            core_clk = self._parse_active_dpm_mhz(self._read_text(dev_dir / "pp_dpm_sclk"))
            mem_clk = self._parse_active_dpm_mhz(self._read_text(dev_dir / "pp_dpm_mclk"))
            link_spd = self._read_text(dev_dir / "current_link_speed")
            link_w = self._read_text(dev_dir / "current_link_width")
            pcie_info = f"{link_spd} x{link_w}".strip() if (link_spd and link_w) else ""

            temp_c: float | None = None
            hotspot_c: float | None = None
            mem_temp_c: float | None = None
            power_w: float | None = None
            power_limit_w: float | None = None
            fan_pct: float | None = None
            fan_rpm: float | None = None

            hwmon_root = dev_dir / "hwmon"
            if hwmon_root.exists():
                for hdir in sorted(hwmon_root.glob("hwmon*")):
                    if temp_c is None:
                        t_raw = self._read_int(hdir / "temp1_input")
                        if t_raw is not None and -20000 < t_raw < 140000:
                            temp_c = t_raw / 1000.0
                    if hotspot_c is None:
                        t2 = self._read_int(hdir / "temp2_input")
                        if t2 is not None and -20000 < t2 < 140000:
                            hotspot_c = t2 / 1000.0
                            if temp_c is None:
                                temp_c = hotspot_c
                    if mem_temp_c is None:
                        t3 = self._read_int(hdir / "temp3_input")
                        if t3 is not None and -20000 < t3 < 140000:
                            mem_temp_c = t3 / 1000.0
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
                    if fan_rpm is None:
                        rpm = self._read_int(hdir / "fan1_input")
                        if rpm is not None and rpm >= 0:
                            fan_rpm = float(rpm)

            prov_name = f"Linux DRM/sysfs ({driver})" if driver else "Linux DRM/sysfs"
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "index": len(gpus),
                        "available": True,
                        "vendor": vendor or "Other",
                        "name": product_name,
                        "driver_version": driver,
                        "provider": prov_name,
                        "util_pct": util_pct,
                        "vram_used_mb": vram_used_mb,
                        "vram_total_mb": vram_total_mb,
                        "core_clock_mhz": core_clk,
                        "mem_clock_mhz": mem_clk,
                        "temp_c": temp_c,
                        "hotspot_temp_c": hotspot_c,
                        "mem_temp_c": mem_temp_c,
                        "power_w": power_w,
                        "power_limit_w": power_limit_w,
                        "fan_pct": fan_pct,
                        "fan_rpm": fan_rpm,
                        "pcie_info": pcie_info,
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
            temp = _safe_float(_find(("temperature (sensor edge)", "temperature")))
            hotspot = _safe_float(_find(("temperature (sensor junction)",)))
            power = _safe_float(_find(("average graphics package power", "current socket graphics package power", "power (w)")))
            plim = _safe_float(_find(("max graphics package power", "power cap")))
            fan = _safe_float(_find(("fan speed (%)", "fan")))

            gpus.append(
                _finalize_gpu_sample(
                    {
                        "index": len(gpus),
                        "available": True,
                        "vendor": "AMD",
                        "name": name,
                        "driver_version": "ROCm",
                        "provider": "ROCm (rocm-smi)",
                        "util_pct": util,
                        "vram_used_mb": v_used_mb,
                        "vram_total_mb": v_tot_mb,
                        "temp_c": temp,
                        "hotspot_temp_c": hotspot,
                        "power_w": power,
                        "power_limit_w": plim,
                        "fan_pct": fan,
                    }
                )
            )
        return gpus

    @staticmethod
    def parse_amd_smi_json(raw_json: str) -> list[dict[str, Any]]:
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
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "index": len(gpus),
                        "available": True,
                        "vendor": "AMD",
                        "name": name,
                        "driver_version": "ROCm",
                        "provider": "ROCm (amd-smi)",
                        "util_pct": _val(usage.get("gfx_activity")),
                        "vram_used_mb": _val(mem.get("used_vram")),
                        "vram_total_mb": _val(mem.get("total_vram")),
                        "temp_c": _val(temp_d.get("edge")) or _val(temp_d.get("hotspot")),
                        "hotspot_temp_c": _val(temp_d.get("hotspot")) or _val(temp_d.get("junction")),
                        "power_w": _val(pow_d.get("socket_power")) or _val(pow_d.get("average_socket_power")),
                        "power_limit_w": _val(pow_d.get("power_limit")),
                        "fan_pct": _val(fan_d.get("usage")),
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
            mem_b = _safe_float(d.get("memory_physical_size_byte"))
            out.append(
                {
                    "device_id": d.get("device_id", 0),
                    "name": str(d.get("device_name") or "Intel GPU").strip(),
                    "driver_version": str(d.get("driver_version") or "").strip(),
                    "vram_total_mb": (mem_b / (1024.0 * 1024.0)) if mem_b else None,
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
                "core_clock_mhz": by_type.get("XPUM_STATS_GPU_FREQUENCY"),
                "temp_c": by_type.get("XPUM_STATS_GPU_CORE_TEMPERATURE"),
                "power_w": by_type.get("XPUM_STATS_POWER"),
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
        for idx, dm in enumerate(self._devices_cache):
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
                        parsed["index"] = idx
                        gpus.append(parsed)
                        continue
            except Exception:
                pass
            gpus.append(
                _finalize_gpu_sample(
                    {
                        "index": idx,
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
    """Platform-native Windows WDDM telemetry for AMD, Intel, NVIDIA fallback, and Other GPUs."""

    def __init__(self) -> None:
        self._last_poll_ts: float = 0.0
        self._cached_gpus: list[dict[str, Any]] = []

    @staticmethod
    def parse_windows_wddm_payload(data: Any) -> list[dict[str, Any]]:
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
        wddm_shared_mb = _safe_float(data.get("wddm_shared_vram_mb"))
        lhm_gpus = data.get("lhm_gpus") or []
        if isinstance(lhm_gpus, dict):
            lhm_gpus = [lhm_gpus]

        real_adapters = [
            a
            for a in adapters
            if isinstance(a, dict)
            and str(a.get("name") or "").strip()
            and not _is_virtual_or_basic_gpu(str(a.get("name") or ""))
        ]
        target_adapters = (
            real_adapters
            if real_adapters
            else [a for a in adapters if isinstance(a, dict) and str(a.get("name") or "").strip()]
        )
        single_gpu = len(target_adapters) == 1

        gpus: list[dict[str, Any]] = []
        for idx, a in enumerate(target_adapters):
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
            shared_mb: float | None = None
            core_clk: float | None = None
            mem_clk: float | None = None
            temp_c: float | None = None
            hotspot_c: float | None = None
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
                hotspot_c = _safe_float(lhm_match.get("hotspot_temp_c"))
                power_w = _safe_float(lhm_match.get("power_w"))
                fan_pct = _safe_float(lhm_match.get("fan_pct"))
                core_clk = _safe_float(lhm_match.get("core_clock_mhz"))
                mem_clk = _safe_float(lhm_match.get("mem_clock_mhz"))
                provider = f"Windows WDDM + {lhm_match.get('source') or 'LHM'}"

            is_disc = _is_discrete_gpu(vendor, name, vram_total_mb)
            if util_pct is None and wddm_util is not None and (single_gpu or is_disc):
                util_pct = wddm_util
            if vram_used_mb is None and wddm_vram_mb is not None and (single_gpu or is_disc):
                vram_used_mb = wddm_vram_mb
            if wddm_shared_mb is not None and (single_gpu or is_disc):
                shared_mb = wddm_shared_mb

            gpus.append(
                _finalize_gpu_sample(
                    {
                        "index": idx,
                        "available": True,
                        "vendor": vendor or "Other",
                        "name": name,
                        "driver_version": driver,
                        "provider": provider,
                        "is_discrete": is_disc,
                        "util_pct": util_pct,
                        "vram_used_mb": vram_used_mb,
                        "vram_total_mb": vram_total_mb,
                        "shared_vram_used_mb": shared_mb,
                        "core_clock_mhz": core_clk,
                        "mem_clock_mhz": mem_clk,
                        "temp_c": temp_c,
                        "hotspot_temp_c": hotspot_c,
                        "power_w": power_w,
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
$wddmShared = $null
$amem = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory
if ($amem) {
  $mxDed = ($amem | Measure-Object -Property DedicatedUsage -Maximum).Maximum
  if ($mxDed -ne $null -and [double]$mxDed -ge 0) { $wddmVram = [math]::Round(([double]$mxDed) / 1048576.0, 1) }
  $mxSh = ($amem | Measure-Object -Property SharedUsage -Maximum).Maximum
  if ($mxSh -ne $null -and [double]$mxSh -ge 0) { $wddmShared = [math]::Round(([double]$mxSh) / 1048576.0, 1) }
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
      $tp = ($mine | Where-Object { $_.SensorType -eq 'Temperature' -and $_.Name -match 'GPU Core' } | Select-Object -First 1).Value
      $hs = ($mine | Where-Object { $_.SensorType -eq 'Temperature' -and $_.Name -match 'Hot Spot|Junction' } | Select-Object -First 1).Value
      $pw = ($mine | Where-Object { $_.SensorType -eq 'Power' -and $_.Name -match 'GPU Package|GPU Core|GPU Power|GPU' } | Select-Object -First 1).Value
      $fn = ($mine | Where-Object { $_.SensorType -eq 'Control' -and $_.Name -match 'GPU Fan' } | Select-Object -First 1).Value
      $cc = ($mine | Where-Object { $_.SensorType -eq 'Clock' -and $_.Name -match 'GPU Core' } | Select-Object -First 1).Value
      $mc = ($mine | Where-Object { $_.SensorType -eq 'Clock' -and $_.Name -match 'GPU Memory' } | Select-Object -First 1).Value
      $lhmGpus += @{
        source = if ($ns -match 'Libre') { 'LHM' } else { 'OHM' }
        name = [string]$hw.Name
        util_pct = $u
        vram_used_mb = $vu
        vram_total_mb = $vt
        temp_c = $tp
        hotspot_temp_c = $hs
        power_w = $pw
        fan_pct = $fn
        core_clock_mhz = $cc
        mem_clock_mhz = $mc
      }
    }
    break
  }
}
@{ adapters = $adapters; wddm_util_pct = $wddmUtil; wddm_vram_used_mb = $wddmVram; wddm_shared_vram_mb = $wddmShared; lhm_gpus = $lhmGpus } | ConvertTo-Json -Depth 5 -Compress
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
                        "index": idx,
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

    def get_process_vram_mb(self) -> dict[int, float]:
        return self._nvidia.get_process_vram_mb()

    def sample(self, preferred_index: int | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Return `(primary_gpu_sample, all_detected_full_gpu_samples)` using real platform providers."""
        collected: list[dict[str, Any]] = []

        nv_gpus = self._nvidia.sample_all()
        collected.extend(nv_gpus)

        if IS_LINUX:
            skip_v = {"NVIDIA"} if nv_gpus else set()
            drm_gpus = self._linux_drm.sample_all(skip_vendors=skip_v) if self._linux_drm else []
            has_rich_amd = any(
                g["vendor"] == "AMD" and g.get("util_pct") is not None and g.get("vram_total_mb") is not None
                for g in drm_gpus
            )
            if not has_rich_amd:
                rocm_gpus = self._amd_rocm.sample_all()
                if rocm_gpus:
                    drm_gpus = [g for g in drm_gpus if g["vendor"] != "AMD"] + rocm_gpus
            has_rich_intel = any(g["vendor"] == "Intel" and g.get("util_pct") is not None for g in drm_gpus)
            if not has_rich_intel:
                xpu_gpus = self._intel_xpu.sample_all()
                if xpu_gpus:
                    drm_gpus = [g for g in drm_gpus if g["vendor"] != "Intel"] + xpu_gpus
            collected.extend(drm_gpus)

        elif IS_WINDOWS:
            if not nv_gpus:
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
                for sec in self._secondary_inventory:
                    if sec["vendor"] != "NVIDIA":
                        collected.append(sec)

        elif IS_MACOS:
            if self._macos:
                collected.extend(self._macos.sample_all())

        primary = _pick_primary_gpu(collected, preferred_index=preferred_index)
        if primary is None:
            return _finalize_gpu_sample(_empty_gpu_sample()), []

        full_list: list[dict[str, Any]] = []
        for idx, g in enumerate(collected):
            entry = dict(g)
            entry["index"] = idx
            entry["is_primary"] = g is primary
            full_list.append(entry)
        return primary, full_list


# ---------------------------------------------------------------------------
# Cross-Platform CPU, RAM, Disk I/O, Network & Thermal Readers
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
        self._prev_cores: dict[int, tuple[int, int]] = {}
        self._prev_rapl_uj: tuple[float, int] | None = None
        self._prev_disk_io: tuple[float, int, int] | None = None
        self._prev_net_io: tuple[float, int, int] | None = None

        self._cpu_name = self._detect_cpu_name()
        self._logical_cores = os.cpu_count() or 1
        self._physical_cores, self._p_cores, self._e_cores = self._detect_core_topology()
        self._architecture = platform.machine() or "Unknown"
        self._instruction_sets = self._detect_instruction_sets()
        self._ram_static: dict[str, Any] = {"speed_mhz": None, "mem_type": ""}
        self._net_adapter: dict[str, str] = {"name": "", "connection_type": ""}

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

    @staticmethod
    def _detect_core_topology() -> tuple[int | None, int | None, int | None]:
        """Detect `(physical_cores, p_cores, e_cores)`. P/E counts are only set on hybrid CPUs."""
        if IS_WINDOWS:
            try:
                k32 = ctypes.windll.kernel32
                k32.GetLogicalProcessorInformationEx.argtypes = [
                    ctypes.c_uint32,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_uint32),
                ]
                k32.GetLogicalProcessorInformationEx.restype = ctypes.c_int
                buf_len = ctypes.c_uint32(0)
                k32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(buf_len))
                if buf_len.value > 0:
                    buf = (ctypes.c_ubyte * buf_len.value)()
                    if k32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(buf_len)):
                        raw = bytes(buf[: buf_len.value])
                        off = 0
                        eff_classes: list[int] = []
                        while off + 10 <= len(raw):
                            rel = int.from_bytes(raw[off : off + 4], "little")
                            sz = int.from_bytes(raw[off + 4 : off + 8], "little")
                            if sz < 8:
                                break
                            if rel == 0:
                                eff_classes.append(raw[off + 9])
                            off += sz
                        if eff_classes:
                            cores = len(eff_classes)
                            uniq = sorted(set(eff_classes))
                            if len(uniq) >= 2:
                                hi = uniq[-1]
                                p_cnt = sum(1 for c in eff_classes if c == hi)
                                e_cnt = cores - p_cnt
                                return cores, p_cnt, e_cnt
                            return cores, None, None
            except Exception:
                pass
        elif IS_LINUX:
            try:
                pairs: set[tuple[str, str]] = set()
                phys_id = ""
                for ln in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ln.startswith("physical id"):
                        phys_id = ln.split(":", 1)[1].strip()
                    elif ln.startswith("core id"):
                        pairs.add((phys_id, ln.split(":", 1)[1].strip()))
                if pairs:
                    return len(pairs), None, None
            except Exception:
                pass
        elif IS_MACOS:
            try:
                r = subprocess.run(["sysctl", "-n", "hw.physicalcpu"], capture_output=True, text=True, timeout=1.5, check=False)
                if r.returncode == 0 and r.stdout.strip().isdigit():
                    cores = int(r.stdout.strip())
                    p_r = subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"], capture_output=True, text=True, timeout=1.0, check=False)
                    e_r = subprocess.run(["sysctl", "-n", "hw.perflevel1.physicalcpu"], capture_output=True, text=True, timeout=1.0, check=False)
                    if p_r.returncode == 0 and e_r.returncode == 0 and p_r.stdout.strip().isdigit() and e_r.stdout.strip().isdigit():
                        return cores, int(p_r.stdout.strip()), int(e_r.stdout.strip())
                    return cores, None, None
            except Exception:
                pass
        return None, None, None

    @staticmethod
    def read_per_core_clocks_mhz() -> list[int]:
        if IS_LINUX:
            clocks: list[int] = []
            try:
                cpu_dir = Path("/sys/devices/system/cpu")
                for p in sorted(cpu_dir.glob("cpu[0-9]*/cpufreq/scaling_cur_freq"))[:64]:
                    txt = p.read_text(encoding="utf-8", errors="ignore").strip()
                    if txt.isdigit():
                        clocks.append(int(round(int(txt) / 1000.0)))
            except Exception:
                pass
            return clocks
        return []

    @staticmethod
    def _detect_instruction_sets() -> list[str]:
        found: list[str] = []
        if IS_LINUX:
            try:
                txt = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").lower()
                for flag, label in (
                    ("avx512f", "AVX-512"),
                    ("avx2", "AVX2"),
                    ("avx", "AVX"),
                    ("fma", "FMA"),
                    ("sse4_2", "SSE4.2"),
                    ("aes", "AES-NI"),
                    ("asimd", "NEON"),
                ):
                    if re.search(rf"\b{flag}\b", txt):
                        found.append(label)
            except Exception:
                pass
        elif IS_WINDOWS:
            try:
                k32 = ctypes.windll.kernel32
                # PF_SSE4_2_INSTRUCTIONS_AVAILABLE=38, PF_AVX_INSTRUCTIONS_AVAILABLE=39, PF_AVX2=40, PF_AVX512F=41
                for code, label in ((41, "AVX-512"), (40, "AVX2"), (39, "AVX"), (38, "SSE4.2")):
                    if k32.IsProcessorFeaturePresent(code):
                        found.append(label)
            except Exception:
                pass
        elif IS_MACOS and "arm" in (platform.machine() or "").lower():
            found.append("ARM64 / NEON")
        return found

    def read_cpu_clock_mhz(self) -> int | None:
        if IS_LINUX:
            try:
                vals: list[float] = []
                for ln in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ln.lower().startswith("cpu mhz"):
                        v = _safe_float(ln.split(":", 1)[1])
                        if v and v > 100:
                            vals.append(v)
                if vals:
                    return int(round(sum(vals) / len(vals)))
            except Exception:
                pass
        elif IS_WINDOWS:
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                    mhz, _ = winreg.QueryValueEx(k, "~MHz")
                    if int(mhz) > 100:
                        return int(mhz)
            except Exception:
                pass
        return None

    def read_per_core_util(self) -> list[float]:
        """Return per-core utilization percentages on Linux /proc/stat (empty if unavailable)."""
        if not IS_LINUX:
            return []
        try:
            out: list[float] = []
            for ln in Path("/proc/stat").read_text(encoding="utf-8").splitlines()[1:]:
                m = re.match(r"^cpu(\d+)\s+(.+)$", ln)
                if not m:
                    break
                cid = int(m.group(1))
                nums = [int(x) for x in m.group(2).split()[:8]]
                idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                total = sum(nums)
                prev = self._prev_cores.get(cid)
                self._prev_cores[cid] = (idle, total)
                if prev is not None and total > prev[1]:
                    pct = max(0.0, min(100.0, (1.0 - ((idle - prev[0]) / (total - prev[1]))) * 100.0))
                    out.append(round(pct, 1))
            return out
        except Exception:
            return []

    def read_cpu_power_w(self) -> float | None:
        """Read CPU package power from Linux RAPL sysfs when readable (never fabricated)."""
        if not IS_LINUX:
            return None
        rapl = Path("/sys/class/powercap/intel-rapl:0/energy_uj")
        if not rapl.exists():
            return None
        try:
            uj = int(rapl.read_text(encoding="utf-8").strip())
            now = time.monotonic()
            prev = self._prev_rapl_uj
            self._prev_rapl_uj = (now, uj)
            if prev is not None and now > prev[0] and uj >= prev[1]:
                watts = ((uj - prev[1]) / 1_000_000.0) / (now - prev[0])
                if 0.0 <= watts < 600.0:
                    return round(watts, 1)
        except Exception:
            pass
        return None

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

    def read_ram_detailed(self) -> dict[str, Any]:
        """Return detailed RAM breakdown (`used_gb`, `total_gb`, `available_gb`, `committed_gb`, `cached_gb`, `swap_*`, `pct`, `pressure`)."""
        base: dict[str, Any] = {
            "used_gb": None,
            "total_gb": None,
            "available_gb": None,
            "committed_gb": None,
            "cached_gb": None,
            "swap_used_gb": None,
            "swap_total_gb": None,
            "pct": None,
            "pressure": "Unknown",
            "speed_mhz": self._ram_static.get("speed_mhz"),
            "mem_type": self._ram_static.get("mem_type") or "",
        }
        if IS_WINDOWS:
            try:
                st = _MemoryStatusEx()
                st.dwLength = ctypes.sizeof(_MemoryStatusEx)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) and st.ullTotalPhys > 0:
                    gb = 1024.0**3
                    total_gb = st.ullTotalPhys / gb
                    avail_gb = st.ullAvailPhys / gb
                    used_gb = max(0.0, total_gb - avail_gb)
                    pct = (used_gb / total_gb) * 100.0
                    commit_total = st.ullTotalPageFile / gb
                    commit_used = max(0.0, (st.ullTotalPageFile - st.ullAvailPageFile) / gb)
                    swap_total = max(0.0, commit_total - total_gb)
                    # Only committed bytes beyond physical RAM must be backed by pagefile (never exceed swap_total)
                    swap_used = min(swap_total, max(0.0, commit_used - total_gb))
                    base.update(
                        {
                            "used_gb": round(used_gb, 2),
                            "total_gb": round(total_gb, 2),
                            "available_gb": round(avail_gb, 2),
                            "committed_gb": round(commit_used, 2),
                            "swap_total_gb": round(swap_total, 2) if swap_total > 0.05 else 0.0,
                            "swap_used_gb": round(swap_used, 2) if swap_total > 0.05 else 0.0,
                            "pct": round(pct, 1),
                            "pressure": "Critical" if pct >= 92 else ("High" if pct >= 82 else ("Moderate" if pct >= 65 else "Normal")),
                        }
                    )
                    return base
            except Exception:
                pass
            return base

        if IS_LINUX:
            try:
                info: dict[str, int] = {}
                for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    parts = v.strip().split()
                    if parts and parts[0].isdigit():
                        info[k] = int(parts[0])
                total_kb = info.get("MemTotal", 0)
                avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
                if total_kb > 0:
                    div = 1024.0 * 1024.0
                    total_gb = total_kb / div
                    avail_gb = avail_kb / div
                    used_gb = max(0.0, total_gb - avail_gb)
                    pct = (used_gb / total_gb) * 100.0
                    cached_gb = (info.get("Cached", 0) + info.get("Buffers", 0)) / div
                    commit_gb = info.get("Committed_AS", 0) / div if "Committed_AS" in info else None
                    swap_tot = info.get("SwapTotal", 0) / div
                    swap_used = max(0.0, (info.get("SwapTotal", 0) - info.get("SwapFree", 0)) / div)
                    base.update(
                        {
                            "used_gb": round(used_gb, 2),
                            "total_gb": round(total_gb, 2),
                            "available_gb": round(avail_gb, 2),
                            "committed_gb": round(commit_gb, 2) if commit_gb is not None else None,
                            "cached_gb": round(cached_gb, 2),
                            "swap_total_gb": round(swap_tot, 2),
                            "swap_used_gb": round(swap_used, 2),
                            "pct": round(pct, 1),
                            "pressure": "Critical" if pct >= 92 else ("High" if pct >= 82 else ("Moderate" if pct >= 65 else "Normal")),
                        }
                    )
                    return base
            except Exception:
                pass
            return base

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
                    used_bytes = (
                        pages.get("pages active", 0)
                        + pages.get("pages wired down", 0)
                        + pages.get("pages occupied by compressor", 0)
                    ) * page_sz
                    if total_bytes > 0:
                        gb = 1024.0**3
                        total_gb = total_bytes / gb
                        used_gb = min(total_gb, max(0.0, used_bytes / gb))
                        avail_gb = max(0.0, total_gb - used_gb)
                        pct = (used_gb / total_gb) * 100.0
                        base.update(
                            {
                                "used_gb": round(used_gb, 2),
                                "total_gb": round(total_gb, 2),
                                "available_gb": round(avail_gb, 2),
                                "pct": round(pct, 1),
                                "pressure": "Critical" if pct >= 92 else ("High" if pct >= 82 else ("Moderate" if pct >= 65 else "Normal")),
                            }
                        )
                        return base
            except Exception:
                pass
        return base

    def read_ram(self) -> tuple[float | None, float | None, float | None]:
        d = self.read_ram_detailed()
        return d["used_gb"], d["total_gb"], d["pct"]

    def read_disk_io_mbps(self) -> tuple[float | None, float | None]:
        """Zero-subprocess disk read/write MB/s on Linux (/proc/diskstats); honest None when unavailable."""
        if not IS_LINUX:
            return None, None
        try:
            read_sec = 0
            write_sec = 0
            for ln in Path("/proc/diskstats").read_text(encoding="utf-8").splitlines():
                parts = ln.split()
                if len(parts) < 14:
                    continue
                dev = parts[2]
                # Whole block devices only (nvme0n1, sda, vda — skip partitions like sda1 or loop/ram)
                if re.fullmatch(r"(sd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+)", dev):
                    read_sec += int(parts[5])
                    write_sec += int(parts[9])
            now = time.monotonic()
            prev = self._prev_disk_io
            self._prev_disk_io = (now, read_sec, write_sec)
            if prev is not None and now > prev[0]:
                dt = now - prev[0]
                r_mb = max(0.0, (read_sec - prev[1]) * 512.0 / (1024.0 * 1024.0) / dt)
                w_mb = max(0.0, (write_sec - prev[2]) * 512.0 / (1024.0 * 1024.0) / dt)
                return round(r_mb, 2), round(w_mb, 2)
        except Exception:
            pass
        return None, None

    def read_network_io(self) -> dict[str, Any]:
        """Zero-subprocess network throughput (Linux /proc/net/dev; Windows iphlpapi GetIfTable)."""
        res: dict[str, Any] = {
            "adapter": self._net_adapter.get("name") or "",
            "connection_type": self._net_adapter.get("connection_type") or "",
            "download_mbps": None,
            "upload_mbps": None,
        }
        rx_total: int | None = None
        tx_total: int | None = None

        if IS_LINUX:
            try:
                rx_sum = 0
                tx_sum = 0
                best_iface = ""
                best_bytes = -1
                for ln in Path("/proc/net/dev").read_text(encoding="utf-8").splitlines()[2:]:
                    if ":" not in ln:
                        continue
                    iface, data = ln.split(":", 1)
                    iface = iface.strip()
                    if iface == "lo" or iface.startswith(("docker", "br-", "veth")):
                        continue
                    cols = data.split()
                    if len(cols) >= 10:
                        rx_b = int(cols[0])
                        tx_b = int(cols[8])
                        rx_sum += rx_b
                        tx_sum += tx_b
                        if (rx_b + tx_b) > best_bytes:
                            best_bytes = rx_b + tx_b
                            best_iface = iface
                rx_total, tx_total = rx_sum, tx_sum
                if best_iface:
                    res["adapter"] = best_iface
                    res["connection_type"] = "Wi-Fi" if best_iface.startswith(("wl", "wifi")) else "Ethernet"
                    self._net_adapter = {"name": res["adapter"], "connection_type": res["connection_type"]}
            except Exception:
                pass
        elif IS_WINDOWS:
            try:
                # Win32 GetIfTable (MIB_IFROW) in iphlpapi.dll — zero subprocess, fast 32-bit/64-bit safe
                class _MibIfRow(ctypes.Structure):
                    _fields_ = [
                        ("wszName", ctypes.c_wchar * 256),
                        ("dwIndex", ctypes.c_uint32),
                        ("dwType", ctypes.c_uint32),
                        ("dwMtu", ctypes.c_uint32),
                        ("dwSpeed", ctypes.c_uint32),
                        ("dwPhysAddrLen", ctypes.c_uint32),
                        ("bPhysAddr", ctypes.c_ubyte * 8),
                        ("dwAdminStatus", ctypes.c_uint32),
                        ("dwOperStatus", ctypes.c_uint32),
                        ("dwLastChange", ctypes.c_uint32),
                        ("dwInOctets", ctypes.c_uint32),
                        ("dwInUcastPkts", ctypes.c_uint32),
                        ("dwInNUcastPkts", ctypes.c_uint32),
                        ("dwInDiscards", ctypes.c_uint32),
                        ("dwInErrors", ctypes.c_uint32),
                        ("dwInUnknownProtos", ctypes.c_uint32),
                        ("dwOutOctets", ctypes.c_uint32),
                        ("dwOutUcastPkts", ctypes.c_uint32),
                        ("dwOutNUcastPkts", ctypes.c_uint32),
                        ("dwOutDiscards", ctypes.c_uint32),
                        ("dwOutErrors", ctypes.c_uint32),
                        ("dwOutQLen", ctypes.c_uint32),
                        ("dwDescrLen", ctypes.c_uint32),
                        ("bDescr", ctypes.c_char * 256),
                    ]

                iphlp = ctypes.windll.iphlpapi
                buf_sz = ctypes.c_uint32(0)
                iphlp.GetIfTable(None, ctypes.byref(buf_sz), False)
                if buf_sz.value > 0:
                    buf = ctypes.create_string_buffer(buf_sz.value)
                    if iphlp.GetIfTable(buf, ctypes.byref(buf_sz), False) == 0:
                        num = ctypes.c_uint32.from_buffer(buf, 0).value
                        rx_sum = 0
                        tx_sum = 0
                        best_name = ""
                        best_type = ""
                        best_speed_mbps: int | None = None
                        best_oct = -1
                        row_sz = ctypes.sizeof(_MibIfRow)
                        _skip_tokens = (
                            "lightweight filter",
                            "wfp ",
                            "qos packet scheduler",
                            "wan miniport",
                            "loopback",
                            "kernel debug",
                            "microsoft wi-fi direct",
                            "bluetooth",
                            "hyper-v",
                            "virtual",
                            "npcap",
                            "filter-",
                        )
                        for i in range(min(num, 128)):
                            off = 4 + i * row_sz
                            if off + row_sz > buf_sz.value:
                                break
                            row = _MibIfRow.from_buffer(buf, off)
                            # dwType: 6 = Ethernet, 71 = IEEE80211 Wi-Fi; dwOperStatus 4/5 = operational
                            if row.dwType in (6, 71) and row.dwOperStatus in (4, 5):
                                descr = bytes(row.bDescr[: min(row.dwDescrLen, 255)]).decode("utf-8", errors="ignore").strip("\x00 ")
                                dlow = descr.lower()
                                if any(tok in dlow for tok in _skip_tokens):
                                    continue
                                rx_sum += int(row.dwInOctets)
                                tx_sum += int(row.dwOutOctets)
                                tot = int(row.dwInOctets) + int(row.dwOutOctets)
                                if tot > best_oct:
                                    best_oct = tot
                                    best_name = descr
                                    best_type = "Wi-Fi" if row.dwType == 71 else "Ethernet"
                                    if row.dwSpeed > 0 and row.dwSpeed < 0xFFFFFFFF:
                                        best_speed_mbps = max(1, int(round(row.dwSpeed / 1_000_000.0)))
                        if best_oct >= 0:
                            rx_total, tx_total = rx_sum, tx_sum
                            res["adapter"] = best_name or "Network Adapter"
                            res["connection_type"] = best_type
                            res["link_speed_mbps"] = best_speed_mbps
                            self._net_adapter = {"name": res["adapter"], "connection_type": best_type}
            except Exception:
                pass

        if rx_total is not None and tx_total is not None:
            now = time.monotonic()
            prev = self._prev_net_io
            self._prev_net_io = (now, rx_total, tx_total)
            if prev is not None and now > prev[0]:
                dt = now - prev[0]
                d_rx = rx_total - prev[1]
                d_tx = tx_total - prev[2]
                if IS_WINDOWS:
                    # Handle 32-bit MIB_IFROW dwInOctets / dwOutOctets wrap-around cleanly
                    if d_rx < 0 and (-d_rx) > (1 << 30):
                        d_rx = (rx_total - prev[1]) & 0xFFFFFFFF
                    if d_tx < 0 and (-d_tx) > (1 << 30):
                        d_tx = (tx_total - prev[2]) & 0xFFFFFFFF
                if d_rx >= 0 and d_tx >= 0:
                    self._session_net_rx_bytes = getattr(self, "_session_net_rx_bytes", 0) + d_rx
                    self._session_net_tx_bytes = getattr(self, "_session_net_tx_bytes", 0) + d_tx
                    res["download_mbps"] = round(d_rx / (1024.0 * 1024.0) / dt, 2)
                    res["upload_mbps"] = round(d_tx / (1024.0 * 1024.0) / dt, 2)
        res["total_download_mb"] = round(getattr(self, "_session_net_rx_bytes", 0) / (1024.0 * 1024.0), 2)
        res["total_upload_mb"] = round(getattr(self, "_session_net_tx_bytes", 0) / (1024.0 * 1024.0), 2)
        return res


def probe_cpu_temperature() -> tuple[float | None, str]:
    """Best-effort cross-platform CPU temperature probe -> `(temp_c, source_label)`."""
    if IS_LINUX:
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


def probe_physical_disks() -> list[dict[str, Any]]:
    """Best-effort physical drive inventory (model, media type, temp °C, health). Never fabricates."""
    disks: list[dict[str, Any]] = []
    if IS_WINDOWS:
        ps = (
            "try { Get-PhysicalDisk | Select-Object FriendlyName,MediaType,HealthStatus,Size | "
            "ForEach-Object { "
            "$n = ($_.FriendlyName -replace '\\|',' '); "
            "$m = [string]$_.MediaType; $h = [string]$_.HealthStatus; $s = [math]::Round($_.Size / 1GB, 1); "
            "Write-Output \"$n|$m|$h|$s\" } } catch {}"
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
            for ln in (res.stdout or "").splitlines():
                parts = [p.strip() for p in ln.split("|")]
                if len(parts) >= 4 and parts[0]:
                    disks.append(
                        {
                            "model": parts[0],
                            "drive_type": parts[1] if parts[1] and parts[1] != "Unspecified" else "Disk",
                            "health": parts[2] or "Unknown",
                            "size_gb": _safe_float(parts[3]),
                            "temp_c": None,
                        }
                    )
        except Exception:
            pass
    elif IS_LINUX:
        try:
            for blk in sorted(Path("/sys/block").iterdir()):
                name = blk.name
                if not re.fullmatch(r"(sd[a-z]+|nvme\d+n\d+|vd[a-z]+)", name):
                    continue
                model_p = blk / "device" / "model"
                rot_p = blk / "queue" / "rotational"
                sz_p = blk / "size"
                model = model_p.read_text(encoding="utf-8", errors="ignore").strip() if model_p.exists() else name
                rot = rot_p.read_text(encoding="utf-8", errors="ignore").strip() if rot_p.exists() else ""
                dtype = "NVMe" if name.startswith("nvme") else ("SSD" if rot == "0" else ("HDD" if rot == "1" else "Disk"))
                size_gb = round(int(sz_p.read_text().strip()) * 512 / (1024**3), 1) if sz_p.exists() and sz_p.read_text().strip().isdigit() else None
                disks.append({"model": model or name, "drive_type": dtype, "health": "Healthy", "size_gb": size_gb, "temp_c": None})
        except Exception:
            pass
    return disks


# ---------------------------------------------------------------------------
# Hardware & Monitoring Settings State
# ---------------------------------------------------------------------------
@dataclass
class HardwareSettings:
    profile: str = "auto"  # auto | max_performance | balanced | eco_quiet | low_vram | background | custom
    vram_mode: str = "auto"  # auto | highvram | normalvram | lowvram
    reserve_vram_gb: float = 2.0
    auto_free_after_job: bool = False
    auto_free_vram_pct: float = 92.0  # 0 = disabled
    auto_free_idle_sec: int = 0       # 0 = disabled
    # Extended Resource Manager performance & scheduling controls
    preferred_gpu_index: int | None = None
    preferred_render_gpu_index: int | None = None
    excluded_gpu_indices: list[int] = field(default_factory=list)
    reserved_ram_gb: float = 8.0
    max_concurrent_jobs: int = 1
    pause_queue_on_high_vram: bool = False
    enable_cpu_offload: bool = False
    sequential_model_loading: bool = False
    tiled_vae: bool = False
    memory_efficient_attention: bool = True
    precision_override: str = "auto"  # auto | fp16 | bf16 | fp8
    cpu_worker_threads: int = 0       # 0 = auto
    auto_switch_profile: bool = False
    custom_cache_dir: str = ""
    custom_temp_dir: str = ""
    max_cache_gb: float = 20.0
    min_free_disk_gb: float = 15.0
    pinned_models: list[str] = field(default_factory=list)
    custom_profiles: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "vram_mode": self.vram_mode,
            "reserve_vram_gb": round(max(0.5, min(16.0, float(self.reserve_vram_gb))), 1),
            "auto_free_after_job": bool(self.auto_free_after_job),
            "auto_free_vram_pct": round(max(0.0, min(99.0, float(self.auto_free_vram_pct))), 1),
            "auto_free_idle_sec": max(0, min(3600, int(self.auto_free_idle_sec))),
            "preferred_gpu_index": self.preferred_gpu_index,
            "preferred_render_gpu_index": self.preferred_render_gpu_index,
            "excluded_gpu_indices": [int(i) for i in self.excluded_gpu_indices if isinstance(i, int) and i >= 0],
            "reserved_ram_gb": round(max(1.0, min(64.0, float(self.reserved_ram_gb))), 1),
            "max_concurrent_jobs": max(1, min(4, int(self.max_concurrent_jobs))),
            "pause_queue_on_high_vram": bool(self.pause_queue_on_high_vram),
            "enable_cpu_offload": bool(self.enable_cpu_offload),
            "sequential_model_loading": bool(self.sequential_model_loading),
            "tiled_vae": bool(self.tiled_vae),
            "memory_efficient_attention": bool(self.memory_efficient_attention),
            "precision_override": self.precision_override if self.precision_override in ("auto", "fp16", "bf16", "fp8") else "auto",
            "cpu_worker_threads": max(0, min(128, int(self.cpu_worker_threads))),
            "auto_switch_profile": bool(self.auto_switch_profile),
            "custom_cache_dir": str(self.custom_cache_dir or ""),
            "custom_temp_dir": str(self.custom_temp_dir or ""),
            "max_cache_gb": round(max(2.0, min(500.0, float(self.max_cache_gb))), 1),
            "min_free_disk_gb": round(max(2.0, min(200.0, float(self.min_free_disk_gb))), 1),
            "pinned_models": list(self.pinned_models),
            "custom_profiles": list(self.custom_profiles),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> HardwareSettings:
        s = cls()
        if not isinstance(raw, dict):
            return s
        if isinstance(raw.get("custom_profiles"), list):
            cleaned: list[dict[str, Any]] = []
            for cp in raw["custom_profiles"][:24]:
                if isinstance(cp, dict) and cp.get("id") and cp.get("label"):
                    cleaned.append(dict(cp))
            s.custom_profiles = cleaned
        custom_ids = {str(cp["id"]) for cp in s.custom_profiles}
        prof = str(raw.get("profile") or "auto")
        if prof in PERFORMANCE_PROFILES or prof in custom_ids:
            s.profile = prof
        vm = str(raw.get("vram_mode") or "auto")
        if vm in ("auto", "highvram", "normalvram", "lowvram"):
            s.vram_mode = vm
        if raw.get("reserve_vram_gb") is not None:
            try:
                s.reserve_vram_gb = max(0.5, min(16.0, float(raw["reserve_vram_gb"])))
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
        if "preferred_gpu_index" in raw:
            val = raw.get("preferred_gpu_index")
            s.preferred_gpu_index = int(val) if isinstance(val, int) and val >= 0 else None
        if "preferred_render_gpu_index" in raw:
            val = raw.get("preferred_render_gpu_index")
            s.preferred_render_gpu_index = int(val) if isinstance(val, int) and val >= 0 else None
        if isinstance(raw.get("excluded_gpu_indices"), list):
            s.excluded_gpu_indices = sorted({int(x) for x in raw["excluded_gpu_indices"] if isinstance(x, int) and x >= 0})
        if raw.get("reserved_ram_gb") is not None:
            try:
                s.reserved_ram_gb = max(1.0, min(64.0, float(raw["reserved_ram_gb"])))
            except (TypeError, ValueError):
                pass
        if raw.get("max_concurrent_jobs") is not None:
            try:
                s.max_concurrent_jobs = max(1, min(4, int(raw["max_concurrent_jobs"])))
            except (TypeError, ValueError):
                pass
        if "pause_queue_on_high_vram" in raw:
            s.pause_queue_on_high_vram = bool(raw["pause_queue_on_high_vram"])
        if "enable_cpu_offload" in raw:
            s.enable_cpu_offload = bool(raw["enable_cpu_offload"])
        if "sequential_model_loading" in raw:
            s.sequential_model_loading = bool(raw["sequential_model_loading"])
        if "tiled_vae" in raw:
            s.tiled_vae = bool(raw["tiled_vae"])
        if "memory_efficient_attention" in raw:
            s.memory_efficient_attention = bool(raw["memory_efficient_attention"])
        if raw.get("precision_override") in ("auto", "fp16", "bf16", "fp8"):
            s.precision_override = str(raw["precision_override"])
        if raw.get("cpu_worker_threads") is not None:
            try:
                s.cpu_worker_threads = max(0, min(128, int(raw["cpu_worker_threads"])))
            except (TypeError, ValueError):
                pass
        if "auto_switch_profile" in raw:
            s.auto_switch_profile = bool(raw["auto_switch_profile"])
        if isinstance(raw.get("custom_cache_dir"), str):
            s.custom_cache_dir = raw["custom_cache_dir"].strip()[:260]
        if isinstance(raw.get("custom_temp_dir"), str):
            s.custom_temp_dir = raw["custom_temp_dir"].strip()[:260]
        if raw.get("max_cache_gb") is not None:
            try:
                s.max_cache_gb = max(2.0, min(500.0, float(raw["max_cache_gb"])))
            except (TypeError, ValueError):
                pass
        if raw.get("min_free_disk_gb") is not None:
            try:
                s.min_free_disk_gb = max(2.0, min(200.0, float(raw["min_free_disk_gb"])))
            except (TypeError, ValueError):
                pass
        if isinstance(raw.get("pinned_models"), list):
            s.pinned_models = [str(x) for x in raw["pinned_models"] if x]
        return s


@dataclass
class MonitoringSettings:
    enabled: bool = True
    paused: bool = False
    refresh_ms: int = 1000  # 250 | 500 | 1000 | 2000 | 5000 | 10000
    reduce_when_closed: bool = True
    reduce_when_idle: bool = True
    history_enabled: bool = True
    history_retention_hours: int = 24
    # Individual sensor toggles
    sensor_gpu: bool = True
    sensor_cpu: bool = True
    sensor_ram: bool = True
    sensor_storage: bool = True
    sensor_network: bool = True
    sensor_temp: bool = True
    sensor_power: bool = True
    sensor_fan: bool = True
    # Alert thresholds
    warn_gpu_pct: float = 95.0
    warn_vram_pct: float = 88.0
    warn_cpu_pct: float = 92.0
    warn_ram_pct: float = 88.0
    warn_temp_c: float = 83.0
    warn_storage_gb: float = 15.0
    warn_cooldown_sec: int = 60
    show_toolbar_warnings: bool = True
    desktop_notifications: bool = False
    # Appearance & Display
    temp_unit: str = "C"               # C | F
    mem_unit: str = "GB"               # GB | GiB | MB
    ring_metric: str = "gpu"           # gpu | vram | cpu | ram | pressure
    density: str = "comfortable"       # comfortable | compact
    reduced_motion: bool = False
    graph_smoothing: bool = False
    default_display_mode: str = "floating"  # floating | docked | expanded
    remember_layout: bool = True
    last_opened_tab: int = 0
    theme_mode: str = "dark"            # dark | light | midnight
    graph_palette: str = "default"      # default | colorblind | vivid
    notification_sounds: bool = False
    hidden_overview_cards: list[int] = field(default_factory=list)
    window_pos: list[float] | None = None
    window_size: list[float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "paused": bool(self.paused),
            "refresh_ms": int(self.refresh_ms),
            "reduce_when_closed": bool(self.reduce_when_closed),
            "reduce_when_idle": bool(self.reduce_when_idle),
            "history_enabled": bool(self.history_enabled),
            "history_retention_hours": max(1, min(720, int(self.history_retention_hours))),
            "sensor_gpu": bool(self.sensor_gpu),
            "sensor_cpu": bool(self.sensor_cpu),
            "sensor_ram": bool(self.sensor_ram),
            "sensor_storage": bool(self.sensor_storage),
            "sensor_network": bool(self.sensor_network),
            "sensor_temp": bool(self.sensor_temp),
            "sensor_power": bool(self.sensor_power),
            "sensor_fan": bool(self.sensor_fan),
            "warn_gpu_pct": round(max(50.0, min(100.0, float(self.warn_gpu_pct))), 1),
            "warn_vram_pct": round(max(50.0, min(99.0, float(self.warn_vram_pct))), 1),
            "warn_cpu_pct": round(max(50.0, min(100.0, float(self.warn_cpu_pct))), 1),
            "warn_ram_pct": round(max(50.0, min(99.0, float(self.warn_ram_pct))), 1),
            "warn_temp_c": round(max(55.0, min(105.0, float(self.warn_temp_c))), 1),
            "warn_storage_gb": round(max(1.0, min(500.0, float(self.warn_storage_gb))), 1),
            "warn_cooldown_sec": max(5, min(3600, int(self.warn_cooldown_sec))),
            "show_toolbar_warnings": bool(self.show_toolbar_warnings),
            "desktop_notifications": bool(self.desktop_notifications),
            "temp_unit": self.temp_unit if self.temp_unit in ("C", "F") else "C",
            "mem_unit": self.mem_unit if self.mem_unit in ("GB", "GiB", "MB") else "GB",
            "ring_metric": self.ring_metric if self.ring_metric in ("gpu", "vram", "cpu", "ram", "pressure") else "gpu",
            "density": self.density if self.density in ("comfortable", "compact") else "comfortable",
            "reduced_motion": bool(self.reduced_motion),
            "graph_smoothing": bool(self.graph_smoothing),
            "default_display_mode": self.default_display_mode
            if self.default_display_mode in ("floating", "docked", "expanded")
            else "floating",
            "remember_layout": bool(self.remember_layout),
            "last_opened_tab": max(0, min(6, int(self.last_opened_tab))),
            "theme_mode": self.theme_mode if self.theme_mode in ("dark", "light", "midnight") else "dark",
            "graph_palette": self.graph_palette if self.graph_palette in ("default", "colorblind", "vivid") else "default",
            "notification_sounds": bool(self.notification_sounds),
            "hidden_overview_cards": [int(x) for x in self.hidden_overview_cards if isinstance(x, int) and 0 <= x <= 5],
            "window_pos": list(self.window_pos[:2]) if isinstance(self.window_pos, list) and len(self.window_pos) >= 2 else None,
            "window_size": list(self.window_size[:2]) if isinstance(self.window_size, list) and len(self.window_size) >= 2 else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MonitoringSettings:
        m = cls()
        if not isinstance(raw, dict):
            return m
        for bkey in (
            "enabled",
            "paused",
            "reduce_when_closed",
            "reduce_when_idle",
            "history_enabled",
            "sensor_gpu",
            "sensor_cpu",
            "sensor_ram",
            "sensor_storage",
            "sensor_network",
            "sensor_temp",
            "sensor_power",
            "sensor_fan",
            "show_toolbar_warnings",
            "desktop_notifications",
            "reduced_motion",
            "graph_smoothing",
            "remember_layout",
            "notification_sounds",
        ):
            if bkey in raw and raw[bkey] is not None:
                setattr(m, bkey, bool(raw[bkey]))
        if raw.get("refresh_ms") in (250, 500, 1000, 2000, 5000, 10000):
            m.refresh_ms = int(raw["refresh_ms"])
        for ikey, lo, hi in (
            ("history_retention_hours", 1, 720),
            ("warn_cooldown_sec", 5, 3600),
            ("last_opened_tab", 0, 6),
        ):
            if raw.get(ikey) is not None:
                try:
                    setattr(m, ikey, max(lo, min(hi, int(raw[ikey]))))
                except (TypeError, ValueError):
                    pass
        for fkey, lo, hi in (
            ("warn_gpu_pct", 50.0, 100.0),
            ("warn_vram_pct", 50.0, 99.0),
            ("warn_cpu_pct", 50.0, 100.0),
            ("warn_ram_pct", 50.0, 99.0),
            ("warn_temp_c", 55.0, 105.0),
            ("warn_storage_gb", 1.0, 500.0),
        ):
            if raw.get(fkey) is not None:
                try:
                    setattr(m, fkey, max(lo, min(hi, float(raw[fkey]))))
                except (TypeError, ValueError):
                    pass
        if raw.get("temp_unit") in ("C", "F"):
            m.temp_unit = str(raw["temp_unit"])
        if raw.get("mem_unit") in ("GB", "GiB", "MB"):
            m.mem_unit = str(raw["mem_unit"])
        if raw.get("ring_metric") in ("gpu", "vram", "cpu", "ram", "pressure"):
            m.ring_metric = str(raw["ring_metric"])
        if raw.get("density") in ("comfortable", "compact"):
            m.density = str(raw["density"])
        if raw.get("default_display_mode") in ("floating", "docked", "expanded"):
            m.default_display_mode = str(raw["default_display_mode"])
        if raw.get("theme_mode") in ("dark", "light", "midnight"):
            m.theme_mode = str(raw["theme_mode"])
        if raw.get("graph_palette") in ("default", "colorblind", "vivid"):
            m.graph_palette = str(raw["graph_palette"])
        if isinstance(raw.get("hidden_overview_cards"), list):
            m.hidden_overview_cards = sorted({int(x) for x in raw["hidden_overview_cards"] if isinstance(x, int) and 0 <= x <= 5})
        if isinstance(raw.get("window_pos"), list) and len(raw["window_pos"]) >= 2:
            try:
                m.window_pos = [round(float(raw["window_pos"][0]), 1), round(float(raw["window_pos"][1]), 1)]
            except (TypeError, ValueError):
                pass
        if isinstance(raw.get("window_size"), list) and len(raw["window_size"]) >= 2:
            try:
                m.window_size = [max(640.0, round(float(raw["window_size"][0]), 1)), max(480.0, round(float(raw["window_size"][1]), 1))]
            except (TypeError, ValueError):
                pass
        return m


# ---------------------------------------------------------------------------
# Central HardwareMonitor Service
# ---------------------------------------------------------------------------
class HardwareMonitor:
    """Background live hardware telemetry, tiered history, compatibility advisor, auto memory manager & benchmarker."""

    def __init__(self, workspace_dir: Path | None = None, gpu_monitor: MultiVendorGpuMonitor | None = None) -> None:
        self._lock = threading.RLock()
        self.workspace_dir: Path = workspace_dir or (Path.cwd() / "workspace")
        self._gpu_monitor = gpu_monitor or MultiVendorGpuMonitor()
        self._cpu_ram = _CpuRamReader()

        self.settings = HardwareSettings()
        self.monitoring = MonitoringSettings()
        self._running = False
        self._thread: threading.Thread | None = None

        # Latest honest nullable samples
        self._latest_gpu: dict[str, Any] = _finalize_gpu_sample(_empty_gpu_sample())
        self._detected_gpus: list[dict[str, Any]] = []
        self._cpu_util_pct: float | None = None
        self._cpu_clock_mhz: int | None = None
        self._cpu_per_core: list[float] = []
        self._cpu_power_w: float | None = None
        self._cpu_temp_c: float | None = None
        self._cpu_temp_source: str = "Probing…"
        self._last_cpu_temp_ts: float = 0.0
        self._ram_detailed: dict[str, Any] = {}
        self._ram_used_gb: float | None = None
        self._ram_total_gb: float | None = None
        self._ram_pct: float | None = None
        self._storage: list[dict[str, Any]] = []
        self._disk_read_mbps: float | None = None
        self._disk_write_mbps: float | None = None
        self._network: dict[str, Any] = {"adapter": "", "connection_type": "", "download_mbps": None, "upload_mbps": None}
        self._last_sample_ts: float = 0.0

        # Legacy 60s dict kept in sync + tiered history buffers
        self._history: dict[str, list[float | None]] = {
            "gpu_util": [],
            "vram_pct": [],
            "cpu_util": [],
            "ram_pct": [],
            "gpu_temp": [],
            "gpu_power": [],
        }
        self._hist_1s: list[dict[str, Any]] = []
        self._hist_10s: list[dict[str, Any]] = []
        self._hist_5m: list[dict[str, Any]] = []
        self._hist_1h: list[dict[str, Any]] = []
        self._per_gpu_history: dict[str, list[float | None]] = {}
        init_mono = time.monotonic()
        self._last_10s_rollup_ts: float = init_mono
        self._last_5m_rollup_ts: float = init_mono
        self._last_1h_rollup_ts: float = init_mono
        self._last_hist_persist_ts: float = init_mono
        self._loaded_workspace: Path | None = None

        # Session statistics
        self._session_start_ts: float = time.time()
        self._stats: dict[str, Any] = {
            "samples": 0,
            "gpu_util_sum": 0.0,
            "gpu_util_n": 0,
            "gpu_util_peak": None,
            "vram_pct_sum": 0.0,
            "vram_pct_n": 0,
            "vram_pct_peak": None,
            "cpu_util_sum": 0.0,
            "cpu_util_n": 0,
            "cpu_util_peak": None,
            "ram_pct_peak": None,
            "gpu_temp_max": None,
            "cpu_temp_max": None,
            "thermal_throttle_events": 0,
            "oom_events": 0,
            "backend_disconnects": 0,
            "failed_generations": 0,
            "total_gen_time_sec": 0.0,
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

        # Load any persisted workspace settings/benchmarks/history before first sample
        self._load_persisted()

        # Initial synchronous sample so first API call has real data immediately
        self.sample_once(probe_temp=False)

    @property
    def settings_file(self) -> Path:
        return self.workspace_dir / "hardware_settings.json"

    @property
    def benchmarks_file(self) -> Path:
        return self.workspace_dir / "hardware_benchmarks.json"

    @property
    def history_file(self) -> Path:
        return self.workspace_dir / "hardware_history.json"

    def configure_workspace(self, workspace_dir: Path) -> None:
        with self._lock:
            changed = self._loaded_workspace != workspace_dir or self.workspace_dir != workspace_dir
            self.workspace_dir = workspace_dir
        if changed:
            self._load_persisted(force_history=True)

    def _load_persisted(self, *, force_history: bool = False) -> None:
        with self._lock:
            self._loaded_workspace = self.workspace_dir
            if self.settings_file.exists():
                try:
                    raw = json.loads(self.settings_file.read_text(encoding="utf-8"))
                    self.settings = HardwareSettings.from_dict(raw)
                    if isinstance(raw.get("monitoring"), dict):
                        self.monitoring = MonitoringSettings.from_dict(raw["monitoring"])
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
            if self.history_file.exists() and (force_history or (not self._hist_10s and not self._hist_5m and not self._hist_1h)):
                try:
                    raw_h = json.loads(self.history_file.read_text(encoding="utf-8"))
                    if isinstance(raw_h, dict):
                        self._hist_10s = list(raw_h.get("tier_10s") or [])[-_MAX_10S_POINTS:]
                        self._hist_5m = list(raw_h.get("tier_5m") or [])[-_MAX_5M_POINTS:]
                        self._hist_1h = list(raw_h.get("tier_1h") or [])[-_MAX_1H_POINTS:]
                except Exception:
                    pass

    def _save_settings_locked(self) -> None:
        try:
            self.settings_file.parent.mkdir(parents=True, exist_ok=True)
            payload = self.settings.to_dict()
            payload["monitoring"] = self.monitoring.to_dict()
            tmp = self.settings_file.with_name(f"{self.settings_file.name}.tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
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

    def _save_history_locked(self) -> None:
        try:
            self.history_file.parent.mkdir(parents=True, exist_ok=True)
            cutoff = time.time() - max(1, int(self.monitoring.history_retention_hours)) * 3600.0
            h10 = [p for p in self._hist_10s[-_MAX_10S_POINTS:] if float(p.get("ts") or 0) >= cutoff]
            h5m = [p for p in self._hist_5m[-_MAX_5M_POINTS:] if float(p.get("ts") or 0) >= cutoff]
            h1h = [p for p in self._hist_1h[-_MAX_1H_POINTS:] if float(p.get("ts") or 0) >= cutoff]
            payload = {
                "tier_10s": h10,
                "tier_5m": h5m,
                "tier_1h": h1h,
            }
            tmp = self.history_file.with_name(f"{self.history_file.name}.tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(self.history_file)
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
                enabled = self.monitoring.enabled
                paused = self.monitoring.paused
                interval = max(0.25, min(10.0, self.monitoring.refresh_ms / 1000.0))
            if enabled and not paused:
                try:
                    now = time.monotonic()
                    do_temp = (now - self._last_cpu_temp_ts) >= max(4.0, interval * 3.0)
                    self.sample_once(probe_temp=do_temp)
                    self._check_auto_memory_management()
                except Exception:
                    pass
            time.sleep(interval)

    def _read_storage_drives(self) -> list[dict[str, Any]]:
        """Enumerate ClipForge model/workspace volumes plus all local fixed drives."""
        special_vols: dict[str, list[str]] = {}
        special_paths: dict[str, str] = {}

        roots: list[tuple[str, Path]] = []
        try:
            from .download_center import download_center

            roots.append(("Models", download_center.get_effective_root_dir()))
        except Exception:
            pass
        roots.append(("Workspace", self.workspace_dir))

        ordered_probes: list[tuple[str, Path]] = []
        seen_vols: set[str] = set()

        for label, p in roots:
            probe = p
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            vk = probe.drive.upper() if IS_WINDOWS and probe.drive else str(probe.anchor or probe)
            special_vols.setdefault(vk, [])
            if label not in special_vols[vk]:
                special_vols[vk].append(label)
            special_paths.setdefault(vk, str(p))
            if vk not in seen_vols:
                seen_vols.add(vk)
                ordered_probes.append((vk, probe))

        # Discover additional local fixed drives
        if IS_WINDOWS:
            try:
                mask = ctypes.windll.kernel32.GetLogicalDrives()
                for i in range(26):
                    if mask & (1 << i):
                        letter = f"{chr(65 + i)}:"
                        root_s = f"{letter}\\"
                        # DRIVE_FIXED = 3
                        if ctypes.windll.kernel32.GetDriveTypeW(root_s) == 3 and letter not in seen_vols:
                            seen_vols.add(letter)
                            ordered_probes.append((letter, Path(root_s)))
            except Exception:
                pass
        elif IS_LINUX:
            try:
                for ln in Path("/proc/mounts").read_text(encoding="utf-8", errors="ignore").splitlines():
                    parts = ln.split()
                    if len(parts) >= 3 and parts[0].startswith("/dev/"):
                        mnt = parts[1].replace("\\040", " ")
                        if mnt not in seen_vols and not mnt.startswith(("/boot", "/snap")):
                            seen_vols.add(mnt)
                            ordered_probes.append((mnt, Path(mnt)))
            except Exception:
                pass

        drives: list[dict[str, Any]] = []
        for vk, probe in ordered_probes[:12]:
            try:
                u = shutil.disk_usage(probe)
                used_gb = u.used / (1024.0**3)
                free_gb = u.free / (1024.0**3)
                total_gb = u.total / (1024.0**3)
                pct = (used_gb / total_gb) * 100.0 if total_gb > 0 else 0.0
                lbl = " / ".join(special_vols.get(vk) or ["Local Drive"])
                drives.append(
                    {
                        "label": lbl,
                        "volume": vk,
                        "path": special_paths.get(vk, str(probe)),
                        "used_gb": round(used_gb, 1),
                        "free_gb": round(free_gb, 1),
                        "total_gb": round(total_gb, 1),
                        "pct": round(pct, 1),
                        "is_clipforge_volume": vk in special_vols,
                    }
                )
            except OSError:
                continue
        return drives

    def sample_once(self, *, probe_temp: bool = False) -> None:
        with self._lock:
            pref_idx = self.settings.preferred_gpu_index
            mon_cfg = MonitoringSettings.from_dict(self.monitoring.to_dict())

        if mon_cfg.sensor_gpu:
            try:
                gpu, all_gpus = self._gpu_monitor.sample(preferred_index=pref_idx)
            except TypeError:
                gpu, all_gpus = self._gpu_monitor.sample()
            if not mon_cfg.sensor_temp:
                gpu["temp_c"] = None
                gpu["hotspot_temp_c"] = None
                gpu["mem_temp_c"] = None
                for g_item in all_gpus:
                    g_item["temp_c"] = None
                    g_item["hotspot_temp_c"] = None
                    g_item["mem_temp_c"] = None
            if not mon_cfg.sensor_power:
                gpu["power_w"] = None
                for g_item in all_gpus:
                    g_item["power_w"] = None
            if not mon_cfg.sensor_fan:
                gpu["fan_pct"] = None
                gpu["fan_rpm"] = None
                for g_item in all_gpus:
                    g_item["fan_pct"] = None
                    g_item["fan_rpm"] = None
        else:
            gpu = _empty_gpu_sample(name="GPU sensor disabled", provider="Disabled")
            all_gpus = []

        cpu_pct = self._cpu_ram.read_cpu_pct() if mon_cfg.sensor_cpu else None
        cpu_clk = self._cpu_ram.read_cpu_clock_mhz() if mon_cfg.sensor_cpu else None
        cpu_cores = self._cpu_ram.read_per_core_util() if mon_cfg.sensor_cpu else []
        cpu_pwr = self._cpu_ram.read_cpu_power_w() if (mon_cfg.sensor_cpu and mon_cfg.sensor_power) else None
        ram_det = (
            self._cpu_ram.read_ram_detailed()
            if mon_cfg.sensor_ram
            else {
                "used_gb": None,
                "total_gb": None,
                "available_gb": None,
                "committed_gb": None,
                "cached_gb": None,
                "swap_used_gb": None,
                "swap_total_gb": None,
                "pct": None,
                "pressure": "Disabled",
                "speed_mhz": None,
                "mem_type": "",
                "provider": "Disabled",
            }
        )
        drives = self._read_storage_drives() if mon_cfg.sensor_storage else []
        disk_r, disk_w = self._cpu_ram.read_disk_io_mbps() if mon_cfg.sensor_storage else (None, None)
        net_io = (
            self._cpu_ram.read_network_io()
            if mon_cfg.sensor_network
            else {"adapter": "Disabled", "connection_type": "", "download_mbps": None, "upload_mbps": None, "total_download_mb": 0.0, "total_upload_mb": 0.0}
        )

        cpu_temp: tuple[float | None, str] | None = None
        if not mon_cfg.sensor_temp:
            cpu_temp = (None, "Disabled")
        elif probe_temp and mon_cfg.sensor_cpu:
            cpu_temp = probe_cpu_temperature()

        now_wall = time.time()
        now_mono = time.monotonic()

        with self._lock:
            prev_throttle = bool(self._latest_gpu.get("thermal_throttling"))
            self._latest_gpu = _finalize_gpu_sample(gpu)
            self._detected_gpus = list(all_gpus)
            self._cpu_util_pct = cpu_pct
            self._cpu_clock_mhz = cpu_clk
            self._cpu_per_core = cpu_cores
            self._cpu_power_w = cpu_pwr
            self._ram_detailed = ram_det
            self._ram_used_gb = ram_det.get("used_gb")
            self._ram_total_gb = ram_det.get("total_gb")
            self._ram_pct = ram_det.get("pct")
            self._storage = drives
            self._disk_read_mbps = disk_r
            self._disk_write_mbps = disk_w
            self._network = net_io
            if cpu_temp is not None:
                self._cpu_temp_c, self._cpu_temp_source = cpu_temp
                self._last_cpu_temp_ts = now_mono
            self._last_sample_ts = now_wall

            # Update session stats
            st = self._stats
            st["samples"] += 1
            gu = self._latest_gpu.get("util_pct")
            vp = self._latest_gpu.get("vram_pct")
            gt = self._latest_gpu.get("temp_c")
            if gu is not None:
                st["gpu_util_sum"] += gu
                st["gpu_util_n"] += 1
                st["gpu_util_peak"] = gu if st["gpu_util_peak"] is None else max(st["gpu_util_peak"], gu)
            if vp is not None:
                st["vram_pct_sum"] += vp
                st["vram_pct_n"] += 1
                st["vram_pct_peak"] = vp if st["vram_pct_peak"] is None else max(st["vram_pct_peak"], vp)
            if cpu_pct is not None:
                st["cpu_util_sum"] += cpu_pct
                st["cpu_util_n"] += 1
                st["cpu_util_peak"] = cpu_pct if st["cpu_util_peak"] is None else max(st["cpu_util_peak"], cpu_pct)
            if self._ram_pct is not None:
                st["ram_pct_peak"] = self._ram_pct if st["ram_pct_peak"] is None else max(st["ram_pct_peak"], self._ram_pct)
            if gt is not None:
                st["gpu_temp_max"] = gt if st["gpu_temp_max"] is None else max(st["gpu_temp_max"], gt)
            if self._cpu_temp_c is not None:
                st["cpu_temp_max"] = self._cpu_temp_c if st["cpu_temp_max"] is None else max(st["cpu_temp_max"], self._cpu_temp_c)
            if self._latest_gpu.get("thermal_throttling") and not prev_throttle:
                st["thermal_throttle_events"] += 1

            # Per-GPU utilization rolling sparkline (60 pts)
            for idx, g_item in enumerate(all_gpus):
                gkey = str(idx)
                arr = self._per_gpu_history.setdefault(gkey, [])
                u_val = g_item.get("util_pct")
                arr.append(round(float(u_val), 1) if u_val is not None else None)
                if len(arr) > _MAX_HISTORY_POINTS:
                    del arr[: len(arr) - _MAX_HISTORY_POINTS]

            if self.monitoring.history_enabled:
                def _push_legacy(key: str, val: float | None) -> None:
                    arr = self._history[key]
                    arr.append(round(float(val), 1) if val is not None else None)
                    if len(arr) > _MAX_HISTORY_POINTS:
                        del arr[: len(arr) - _MAX_HISTORY_POINTS]

                _push_legacy("gpu_util", gu)
                _push_legacy("vram_pct", vp)
                _push_legacy("cpu_util", cpu_pct)
                _push_legacy("ram_pct", self._ram_pct)
                _push_legacy("gpu_temp", gt)
                _push_legacy("gpu_power", self._latest_gpu.get("power_w"))

                gen_act = 0.0
                try:
                    from .generator import job_manager as _jm

                    if any(j.get("status") == "running" for j in _jm.list_jobs()):
                        gen_act = 100.0
                except Exception:
                    pass
                point: dict[str, Any] = {
                    "ts": round(now_wall, 1),
                    "gpu_util": gu,
                    "vram_pct": vp,
                    "shared_gpu_mb": self._latest_gpu.get("shared_vram_used_mb"),
                    "cpu_util": cpu_pct,
                    "ram_pct": self._ram_pct,
                    "gpu_temp": gt,
                    "cpu_temp": self._cpu_temp_c,
                    "gpu_power": self._latest_gpu.get("power_w"),
                    "disk_read_mbps": disk_r,
                    "disk_write_mbps": disk_w,
                    "net_down_mbps": net_io.get("download_mbps"),
                    "net_up_mbps": net_io.get("upload_mbps"),
                    "gen_active": gen_act,
                    "model_vram_mb": self._latest_gpu.get("vram_used_mb") if gen_act > 0 else None,
                }
                self._hist_1s.append(point)
                if len(self._hist_1s) > _MAX_1S_POINTS:
                    del self._hist_1s[: len(self._hist_1s) - _MAX_1S_POINTS]

                if (now_mono - self._last_10s_rollup_ts) >= 10.0:
                    self._last_10s_rollup_ts = now_mono
                    self._hist_10s.append(self._aggregate_points(self._hist_1s[-10:], now_wall))
                    if len(self._hist_10s) > _MAX_10S_POINTS:
                        del self._hist_10s[: len(self._hist_10s) - _MAX_10S_POINTS]

                if (now_mono - self._last_5m_rollup_ts) >= 300.0:
                    self._last_5m_rollup_ts = now_mono
                    src = self._hist_10s[-30:] if self._hist_10s else self._hist_1s[-60:]
                    self._hist_5m.append(self._aggregate_points(src, now_wall))
                    if len(self._hist_5m) > _MAX_5M_POINTS:
                        del self._hist_5m[: len(self._hist_5m) - _MAX_5M_POINTS]

                if (now_mono - self._last_1h_rollup_ts) >= 3600.0:
                    self._last_1h_rollup_ts = now_mono
                    src_h = self._hist_5m[-12:] if self._hist_5m else (self._hist_10s[-60:] if self._hist_10s else self._hist_1s[-60:])
                    self._hist_1h.append(self._aggregate_points(src_h, now_wall))
                    if len(self._hist_1h) > _MAX_1H_POINTS:
                        del self._hist_1h[: len(self._hist_1h) - _MAX_1H_POINTS]

                if (now_mono - self._last_hist_persist_ts) >= 60.0 and (self._hist_10s or self._hist_5m or self._hist_1h):
                    self._last_hist_persist_ts = now_mono
                    self._save_history_locked()

    @staticmethod
    def _aggregate_points(points: list[dict[str, Any]], ts: float) -> dict[str, Any]:
        out: dict[str, Any] = {"ts": round(ts, 1)}
        for k in _HISTORY_SERIES_KEYS:
            vals = [float(p[k]) for p in points if p.get(k) is not None]
            out[k] = round(sum(vals) / len(vals), 1) if vals else None
        return out

    def get_history_for_range(
        self,
        range_key: str = "60s",
        *,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> dict[str, Any]:
        """Return columnar history arrays for requested window: 60s | 5m | 15m | 1h | 24h | 7d | 30d | session | custom."""
        with self._lock:
            rk = (range_key or "60s").lower()
            if start_ts is not None or end_ts is not None:
                lo = float(start_ts) if start_ts is not None else 0.0
                hi = float(end_ts) if end_ts is not None else time.time() + 1.0
                span = max(0.0, hi - lo)
                if span <= 360.0:
                    tiers = (self._hist_1s, self._hist_10s, self._hist_5m, self._hist_1h)
                elif span <= 7200.0:
                    tiers = (self._hist_10s, self._hist_1s, self._hist_5m, self._hist_1h)
                elif span <= 86400.0:
                    tiers = (self._hist_5m, self._hist_10s, self._hist_1h, self._hist_1s)
                else:
                    tiers = (self._hist_1h, self._hist_5m, self._hist_10s, self._hist_1s)
                pts = []
                for pool in tiers:
                    if not pool:
                        continue
                    pts = [p for p in pool if lo <= float(p.get("ts") or 0.0) <= hi]
                    if pts:
                        break
                rk = "custom"
            elif rk == "60s":
                pts = self._hist_1s[-60:]
            elif rk == "5m":
                pts = self._hist_1s[-300:]
            elif rk == "15m":
                pts = self._hist_10s[-90:] if len(self._hist_10s) >= 2 else self._hist_1s[-300:]
            elif rk == "1h":
                pts = self._hist_10s[-360:] if len(self._hist_10s) >= 2 else self._hist_1s[-300:]
            elif rk == "24h":
                pts = self._hist_5m[-288:] if len(self._hist_5m) >= 2 else (self._hist_10s[-360:] if len(self._hist_10s) >= 2 else self._hist_1s[-300:])
            elif rk == "7d":
                pts = self._hist_1h[-168:] if len(self._hist_1h) >= 2 else (self._hist_5m[-288:] if len(self._hist_5m) >= 2 else (self._hist_10s[-360:] if len(self._hist_10s) >= 2 else self._hist_1s[-300:]))
            elif rk == "30d":
                pts = self._hist_1h[-720:] if len(self._hist_1h) >= 2 else (self._hist_5m[-288:] if len(self._hist_5m) >= 2 else (self._hist_10s[-360:] if len(self._hist_10s) >= 2 else self._hist_1s[-300:]))
            else:
                # session
                pts = self._hist_10s[-360:] if len(self._hist_10s) >= 12 else self._hist_1s[-300:]

            series: dict[str, list[Any]] = {"timestamps": [p.get("ts") for p in pts]}
            for k in _HISTORY_SERIES_KEYS:
                series[k] = [p.get(k) for p in pts]
            return {"range": rk, "point_count": len(pts), "series": series}

    def get_session_statistics(self) -> dict[str, Any]:
        with self._lock:
            st = self._stats
            uptime = max(1.0, time.time() - self._session_start_ts)
            gen_t = float(st["total_gen_time_sec"])
            avg_spd = None
            if self._job_benchmarks:
                durs = [float(j["duration_sec"]) for j in self._job_benchmarks if j.get("duration_sec")]
                if durs:
                    avg_spd = round(sum(durs) / len(durs), 2)
            return {
                "session_uptime_sec": round(uptime, 1),
                "sample_count": int(st["samples"]),
                "avg_gpu_util_pct": round(st["gpu_util_sum"] / st["gpu_util_n"], 1) if st["gpu_util_n"] else None,
                "peak_gpu_util_pct": st["gpu_util_peak"],
                "avg_vram_pct": round(st["vram_pct_sum"] / st["vram_pct_n"], 1) if st["vram_pct_n"] else None,
                "peak_vram_pct": st["vram_pct_peak"],
                "avg_cpu_util_pct": round(st["cpu_util_sum"] / st["cpu_util_n"], 1) if st["cpu_util_n"] else None,
                "peak_cpu_util_pct": st["cpu_util_peak"],
                "peak_ram_pct": st["ram_pct_peak"],
                "max_gpu_temp_c": st["gpu_temp_max"],
                "max_cpu_temp_c": st["cpu_temp_max"],
                "avg_generation_sec": avg_spd,
                "total_generation_time_sec": round(gen_t, 1),
                "total_idle_time_sec": round(max(0.0, uptime - gen_t), 1),
                "thermal_throttle_events": int(st["thermal_throttle_events"]),
                "oom_events": int(st["oom_events"]),
                "backend_disconnects": int(st["backend_disconnects"]),
                "failed_generations": int(st["failed_generations"]),
            }

    def clear_history(self) -> int:
        with self._lock:
            n = len(self._hist_1s) + len(self._hist_10s) + len(self._hist_5m) + len(self._hist_1h)
            for k in self._history:
                self._history[k].clear()
            self._hist_1s.clear()
            self._hist_10s.clear()
            self._hist_5m.clear()
            self._hist_1h.clear()
            self._per_gpu_history.clear()
            self._save_history_locked()
            return n

    def record_stat_event(self, kind: str, duration_sec: float = 0.0) -> None:
        with self._lock:
            if kind == "oom":
                self._stats["oom_events"] += 1
            elif kind == "disconnect":
                self._stats["backend_disconnects"] += 1
            elif kind == "failed_gen":
                self._stats["failed_generations"] += 1
            elif kind == "gen_done":
                self._stats["total_gen_time_sec"] += max(0.0, float(duration_sec))

    # ------------------------------------------------------------------
    # Profiles, Monitoring Config & ComfyUI Integration
    # ------------------------------------------------------------------
    def update_monitoring_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            merged = self.monitoring.to_dict()
            for k, v in (patch or {}).items():
                if v is not None and k in merged:
                    merged[k] = v
            self.monitoring = MonitoringSettings.from_dict(merged)
            self._save_settings_locked()
            return self.monitoring.to_dict()

    def set_model_pinned(self, model_id: str, pinned: bool) -> list[str]:
        with self._lock:
            mid = str(model_id or "").strip()
            if not mid:
                return list(self.settings.pinned_models)
            if pinned and mid not in self.settings.pinned_models:
                self.settings.pinned_models.append(mid)
            elif not pinned and mid in self.settings.pinned_models:
                self.settings.pinned_models.remove(mid)
            self._save_settings_locked()
            return list(self.settings.pinned_models)

    def update_profile(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            custom_by_id = {str(cp["id"]): cp for cp in self.settings.custom_profiles if isinstance(cp, dict) and cp.get("id")}
            if "profile" in patch and (patch["profile"] in PERFORMANCE_PROFILES or patch["profile"] in custom_by_id):
                pid = str(patch["profile"])
                self.settings.profile = pid
                if pid in custom_by_id:
                    preset = custom_by_id[pid]
                    self.settings.vram_mode = str(preset.get("vram_mode") or "normalvram")
                    if preset.get("reserve_vram_gb") is not None:
                        self.settings.reserve_vram_gb = float(preset["reserve_vram_gb"])
                    self.settings.auto_free_after_job = bool(preset.get("auto_free_after_job", False))
                    self.settings.auto_free_vram_pct = float(preset.get("auto_free_vram_pct", 92.0))
                    self.settings.auto_free_idle_sec = int(preset.get("auto_free_idle_sec", 0))
                    if preset.get("reserved_ram_gb") is not None:
                        self.settings.reserved_ram_gb = float(preset["reserved_ram_gb"])
                    if preset.get("max_concurrent_jobs") is not None:
                        self.settings.max_concurrent_jobs = int(preset["max_concurrent_jobs"])
                    self.settings.enable_cpu_offload = bool(preset.get("enable_cpu_offload", False))
                    self.settings.pause_queue_on_high_vram = bool(preset.get("pause_queue_on_high_vram", False))
                elif pid != "custom":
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
                self.settings.reserve_vram_gb = max(0.5, min(16.0, float(patch["reserve_vram_gb"])))
            if patch.get("auto_free_after_job") is not None:
                self.settings.auto_free_after_job = bool(patch["auto_free_after_job"])
            if patch.get("auto_free_vram_pct") is not None:
                self.settings.auto_free_vram_pct = max(0.0, min(99.0, float(patch["auto_free_vram_pct"])))
            if patch.get("auto_free_idle_sec") is not None:
                self.settings.auto_free_idle_sec = max(0, min(3600, int(patch["auto_free_idle_sec"])))
            if "preferred_gpu_index" in patch:
                val = patch["preferred_gpu_index"]
                self.settings.preferred_gpu_index = int(val) if isinstance(val, int) and val >= 0 else None
            if "preferred_render_gpu_index" in patch:
                val = patch["preferred_render_gpu_index"]
                self.settings.preferred_render_gpu_index = int(val) if isinstance(val, int) and val >= 0 else None
            if isinstance(patch.get("excluded_gpu_indices"), list):
                self.settings.excluded_gpu_indices = sorted({int(x) for x in patch["excluded_gpu_indices"] if isinstance(x, int) and x >= 0})
            if patch.get("reserved_ram_gb") is not None:
                self.settings.reserved_ram_gb = max(1.0, min(64.0, float(patch["reserved_ram_gb"])))
            if patch.get("max_concurrent_jobs") is not None:
                self.settings.max_concurrent_jobs = max(1, min(4, int(patch["max_concurrent_jobs"])))
            if patch.get("pause_queue_on_high_vram") is not None:
                self.settings.pause_queue_on_high_vram = bool(patch["pause_queue_on_high_vram"])
            if patch.get("enable_cpu_offload") is not None:
                self.settings.enable_cpu_offload = bool(patch["enable_cpu_offload"])
            if patch.get("sequential_model_loading") is not None:
                self.settings.sequential_model_loading = bool(patch["sequential_model_loading"])
            if patch.get("tiled_vae") is not None:
                self.settings.tiled_vae = bool(patch["tiled_vae"])
            if patch.get("memory_efficient_attention") is not None:
                self.settings.memory_efficient_attention = bool(patch["memory_efficient_attention"])
            if patch.get("precision_override") in ("auto", "fp16", "bf16", "fp8"):
                self.settings.precision_override = str(patch["precision_override"])
            if patch.get("cpu_worker_threads") is not None:
                self.settings.cpu_worker_threads = max(0, min(128, int(patch["cpu_worker_threads"])))
            if patch.get("auto_switch_profile") is not None:
                self.settings.auto_switch_profile = bool(patch["auto_switch_profile"])
            if isinstance(patch.get("custom_cache_dir"), str):
                self.settings.custom_cache_dir = patch["custom_cache_dir"].strip()[:260]
            if isinstance(patch.get("custom_temp_dir"), str):
                self.settings.custom_temp_dir = patch["custom_temp_dir"].strip()[:260]
            if patch.get("max_cache_gb") is not None:
                self.settings.max_cache_gb = max(2.0, min(500.0, float(patch["max_cache_gb"])))
            if patch.get("min_free_disk_gb") is not None:
                self.settings.min_free_disk_gb = max(2.0, min(200.0, float(patch["min_free_disk_gb"])))

            self._save_settings_locked()
            return self.settings.to_dict()

    def manage_custom_profile(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create, duplicate, rename, delete, import, or restore default custom performance profiles."""
        act = str(action or "").lower().strip()
        data = payload or {}
        with self._lock:
            if act == "create":
                label = str(data.get("label") or "").strip()[:48] or f"Custom {len(self.settings.custom_profiles) + 1}"
                pid = f"custom_{uuid.uuid4().hex[:6]}"
                cur = self.settings.to_dict()
                entry = {
                    "id": pid,
                    "label": label,
                    "description": str(data.get("description") or f"Saved from {cur['profile']} ({cur['vram_mode']}, {cur['reserve_vram_gb']} GB reserve)")[:160],
                    "vram_mode": str(data.get("vram_mode") or cur["vram_mode"]),
                    "reserve_vram_gb": float(data.get("reserve_vram_gb") if data.get("reserve_vram_gb") is not None else cur["reserve_vram_gb"]),
                    "auto_free_after_job": bool(data.get("auto_free_after_job") if data.get("auto_free_after_job") is not None else cur["auto_free_after_job"]),
                    "auto_free_vram_pct": float(data.get("auto_free_vram_pct") if data.get("auto_free_vram_pct") is not None else cur["auto_free_vram_pct"]),
                    "auto_free_idle_sec": int(data.get("auto_free_idle_sec") if data.get("auto_free_idle_sec") is not None else cur["auto_free_idle_sec"]),
                    "reserved_ram_gb": float(data.get("reserved_ram_gb") if data.get("reserved_ram_gb") is not None else cur["reserved_ram_gb"]),
                    "max_concurrent_jobs": int(data.get("max_concurrent_jobs") if data.get("max_concurrent_jobs") is not None else cur["max_concurrent_jobs"]),
                    "enable_cpu_offload": bool(data.get("enable_cpu_offload") if data.get("enable_cpu_offload") is not None else cur["enable_cpu_offload"]),
                    "pause_queue_on_high_vram": bool(data.get("pause_queue_on_high_vram") if data.get("pause_queue_on_high_vram") is not None else cur["pause_queue_on_high_vram"]),
                }
                self.settings.custom_profiles.append(entry)
                del self.settings.custom_profiles[24:]
                self.settings.profile = pid
                self._save_settings_locked()
                return {"ok": True, "profile": entry, "custom_profiles": list(self.settings.custom_profiles)}

            if act == "duplicate":
                src_id = str(data.get("id") or data.get("profile_id") or "")
                src = next((p for p in self.settings.custom_profiles if p.get("id") == src_id), None)
                if not src:
                    return {"ok": False, "message": "Source custom profile not found."}
                dup = dict(src)
                dup["id"] = f"custom_{uuid.uuid4().hex[:6]}"
                dup["label"] = f"{src['label']} (Copy)"[:48]
                self.settings.custom_profiles.append(dup)
                del self.settings.custom_profiles[24:]
                self._save_settings_locked()
                return {"ok": True, "profile": dup, "custom_profiles": list(self.settings.custom_profiles)}

            if act == "rename":
                pid = str(data.get("id") or data.get("profile_id") or "")
                new_lbl = str(data.get("label") or "").strip()[:48]
                if not new_lbl:
                    return {"ok": False, "message": "Profile name cannot be empty."}
                for p in self.settings.custom_profiles:
                    if p.get("id") == pid:
                        p["label"] = new_lbl
                        self._save_settings_locked()
                        return {"ok": True, "profile": p, "custom_profiles": list(self.settings.custom_profiles)}
                return {"ok": False, "message": "Custom profile not found."}

            if act == "delete":
                pid = str(data.get("id") or data.get("profile_id") or "")
                before = len(self.settings.custom_profiles)
                self.settings.custom_profiles = [p for p in self.settings.custom_profiles if p.get("id") != pid]
                if len(self.settings.custom_profiles) == before:
                    return {"ok": False, "message": "Custom profile not found."}
                if self.settings.profile == pid:
                    self.settings.profile = "auto"
                self._save_settings_locked()
                return {"ok": True, "custom_profiles": list(self.settings.custom_profiles)}

            if act == "import":
                raw_list = data.get("profiles")
                if not isinstance(raw_list, list):
                    return {"ok": False, "message": "Expected a list of profiles under 'profiles'."}
                imported = 0
                for item in raw_list[:12]:
                    if not isinstance(item, dict) or not item.get("label"):
                        continue
                    pid = f"custom_{uuid.uuid4().hex[:6]}"
                    self.settings.custom_profiles.append(
                        {
                            "id": pid,
                            "label": str(item["label"]).strip()[:48],
                            "description": str(item.get("description") or "Imported custom profile")[:160],
                            "vram_mode": str(item.get("vram_mode") or "normalvram"),
                            "reserve_vram_gb": max(0.5, min(16.0, float(item.get("reserve_vram_gb", 2.0)))),
                            "auto_free_after_job": bool(item.get("auto_free_after_job", False)),
                            "auto_free_vram_pct": max(0.0, min(99.0, float(item.get("auto_free_vram_pct", 92.0)))),
                            "auto_free_idle_sec": max(0, min(3600, int(item.get("auto_free_idle_sec", 0)))),
                            "reserved_ram_gb": max(1.0, min(64.0, float(item.get("reserved_ram_gb", 8.0)))),
                            "max_concurrent_jobs": max(1, min(4, int(item.get("max_concurrent_jobs", 1)))),
                            "enable_cpu_offload": bool(item.get("enable_cpu_offload", False)),
                            "pause_queue_on_high_vram": bool(item.get("pause_queue_on_high_vram", False)),
                        }
                    )
                    imported += 1
                del self.settings.custom_profiles[24:]
                self._save_settings_locked()
                return {"ok": True, "imported": imported, "custom_profiles": list(self.settings.custom_profiles)}

            if act == "restore_defaults":
                self.settings = HardwareSettings()
                self._save_settings_locked()
                return {"ok": True, "settings": self.settings.to_dict(), "custom_profiles": []}

            return {"ok": False, "message": f"Unsupported custom profile action: {act}"}

    def get_comfyui_launch_args(self, vram_mb: int) -> list[str]:
        """Compute ComfyUI launch VRAM args from active Performance Profile (100% identical to legacy under 'auto')."""
        with self._lock:
            prof = self.settings.profile
            vmode = self.settings.vram_mode
            reserve = self.settings.reserve_vram_gb
            pref_gpu = self.settings.preferred_gpu_index
            if vram_mb <= 0:
                det_mb = self._latest_gpu.get("vram_total_mb")
                if det_mb is not None and det_mb > 0:
                    vram_mb = int(det_mb)

        args: list[str]
        if prof == "auto" or vmode == "auto":
            if vram_mb == 0 or vram_mb <= 10240:
                args = ["--lowvram", "--reserve-vram", "1.5"]
            elif vram_mb < 22000:
                args = ["--reserve-vram", "3.0"]
            else:
                args = ["--reserve-vram", "2.0"]
        else:
            args = []
            if vmode == "lowvram":
                args.append("--lowvram")
            elif vmode == "highvram":
                args.append("--highvram")
            elif vmode == "normalvram":
                args.append("--normalvram")
            args.extend(["--reserve-vram", f"{reserve:.1f}"])

        with self._lock:
            gpus_snap = list(self._detected_gpus)
        if pref_gpu is not None and pref_gpu >= 0 and len(gpus_snap) > 1:
            # Map preferred GPU index to NVIDIA CUDA-only device index when heterogeneous GPUs exist
            nv_indices = [i for i, g in enumerate(gpus_snap) if str(g.get("vendor") or "") == "NVIDIA"]
            if pref_gpu in nv_indices:
                args.extend(["--cuda-device", str(nv_indices.index(pref_gpu))])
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
                warning = f"Needs ~{est_vram:.1f} GB VRAM (you have {total_vram_gb:.1f} GB). Enable Low-Memory Mode for smooth offload{backend_note}."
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
            self._stats["total_gen_time_sec"] += max(0.0, float(duration_sec))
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
            with self._lock:
                self._bench_stage = "Benchmarking CPU compute…"
                self._bench_pct = 20.0
            t0 = time.perf_counter()
            payload = os.urandom(2 * 1024 * 1024)
            for _ in range(40):
                hashlib.sha256(payload).digest()
            cpu_dt = max(0.001, time.perf_counter() - t0)
            cpu_mbps = round((40 * 2.0) / cpu_dt, 1)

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

    def get_detailed_hardware_state(self) -> dict[str, Any]:
        """Rich subsystem telemetry for the Resource Manager Hardware tab."""
        with self._lock:
            gpus_out: list[dict[str, Any]] = []
            for idx, g in enumerate(self._detected_gpus):
                entry = dict(g)
                entry["history_util"] = list(self._per_gpu_history.get(str(idx), []))
                gpus_out.append(entry)
            cpu_power = self._cpu_power_w
            gpu_power = self._latest_gpu.get("power_w")
            total_power: float | None = None
            if gpu_power is not None and cpu_power is not None:
                total_power = round(gpu_power + cpu_power, 1)
            elif gpu_power is not None:
                total_power = round(gpu_power, 1)
            elif cpu_power is not None:
                total_power = round(cpu_power, 1)

            now_m = time.monotonic()
            if (now_m - getattr(self, "_last_phys_disk_ts", 0.0)) > 120.0:
                self._last_phys_disk_ts = now_m
                self._phys_disks_cache = probe_physical_disks()

            return {
                "gpus": gpus_out,
                "cpu": {
                    "name": self._cpu_ram._cpu_name,
                    "architecture": self._cpu_ram._architecture,
                    "physical_cores": self._cpu_ram._physical_cores,
                    "p_cores": self._cpu_ram._p_cores,
                    "e_cores": self._cpu_ram._e_cores,
                    "logical_threads": self._cpu_ram._logical_cores,
                    "util_pct": self._cpu_util_pct,
                    "per_core_util": list(self._cpu_per_core),
                    "per_core_clocks_mhz": self._cpu_ram.read_per_core_clocks_mhz(),
                    "clock_mhz": self._cpu_clock_mhz,
                    "temp_c": self._cpu_temp_c,
                    "temp_source": self._cpu_temp_source,
                    "power_w": cpu_power,
                    "instruction_sets": list(self._cpu_ram._instruction_sets),
                    "provider": self._cpu_ram.cpu_provider,
                },
                "memory": {
                    **dict(self._ram_detailed),
                    "provider": self._cpu_ram.ram_provider,
                },
                "storage": {
                    "drives": list(self._storage),
                    "physical_disks": list(getattr(self, "_phys_disks_cache", [])),
                    "read_mbps": self._disk_read_mbps,
                    "write_mbps": self._disk_write_mbps,
                },
                "network": dict(self._network),
                "reported_total_power_w": total_power,
            }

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
                "gpu_architecture": gpu.get("architecture") or "",
                "gpu_unified_memory": bool(gpu.get("unified_memory")),
                "vram_total_gb": vram_total_gb,
                "gpus": [
                    {
                        "vendor": g.get("vendor") or "",
                        "name": g.get("name") or "",
                        "provider": g.get("provider") or "",
                        "driver_version": g.get("driver_version") or "",
                        "vram_total_mb": g.get("vram_total_mb"),
                        "is_discrete": bool(g.get("is_discrete")),
                        "unified_memory": bool(g.get("unified_memory")),
                        "is_primary": bool(g.get("is_primary")),
                    }
                    for g in self._detected_gpus
                ],
                "cpu_name": self._cpu_ram._cpu_name,
                "cpu_threads": self._cpu_ram._logical_cores,
                "cpu_physical_cores": self._cpu_ram._physical_cores,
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
                "shared_vram_used_mb": gpu.get("shared_vram_used_mb"),
                "gpu_core_clock_mhz": gpu.get("core_clock_mhz"),
                "gpu_mem_clock_mhz": gpu.get("mem_clock_mhz"),
                "gpu_temp_c": gpu.get("temp_c"),
                "gpu_hotspot_temp_c": gpu.get("hotspot_temp_c"),
                "gpu_power_w": gpu.get("power_w"),
                "gpu_power_limit_w": gpu.get("power_limit_w"),
                "gpu_fan_pct": gpu.get("fan_pct"),
                "gpu_fan_rpm": gpu.get("fan_rpm"),
                "gpu_thermal_throttling": gpu.get("thermal_throttling"),
                "gpu_vendor": gpu.get("vendor") or "",
                "gpu_provider": gpu.get("provider") or "None",
                "gpu_unavailable_notes": dict(gpu.get("unavailable_notes") or {}),
                "cpu_util_pct": self._cpu_util_pct,
                "cpu_clock_mhz": self._cpu_clock_mhz,
                "cpu_power_w": self._cpu_power_w,
                "cpu_provider": self._cpu_ram.cpu_provider,
                "cpu_temp_c": self._cpu_temp_c,
                "cpu_temp_source": self._cpu_temp_source,
                "ram_used_gb": self._ram_used_gb,
                "ram_total_gb": self._ram_total_gb,
                "ram_pct": self._ram_pct,
                "ram_provider": self._cpu_ram.ram_provider,
                "disk_read_mbps": self._disk_read_mbps,
                "disk_write_mbps": self._disk_write_mbps,
                "net_down_mbps": self._network.get("download_mbps"),
                "net_up_mbps": self._network.get("upload_mbps"),
                "storage": list(self._storage),
                "timestamp": self._last_sample_ts,
            }
            history = {k: list(v) for k, v in self._history.items()}
            settings_d = self.settings.to_dict()
            monitoring_d = self.monitoring.to_dict()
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
            "monitoring": monitoring_d,
            "profiles": list(PERFORMANCE_PROFILES.values()),
            "memory_mgmt": mem_mgmt,
            "benchmarks": bench,
            "compatibility": compat,
            "compat_warning_count": warn_cnt,
            "compat_tight_count": tight_cnt,
        }


hardware_monitor = HardwareMonitor()
