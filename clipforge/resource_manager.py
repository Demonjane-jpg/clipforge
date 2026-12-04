"""ClipForge Resource Manager Service.

Aggregates live hardware telemetry, AI model residency & memory attribution,
ClipForge processes/jobs/services, acceleration backend & dependency validation,
interactive model compatibility checking, system health warnings, event logging,
storage cache management, and privacy-sanitized diagnostic exports.
"""

from __future__ import annotations

import csv
import io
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
from pathlib import Path
from typing import Any

import httpx

from .hardware_monitor import (
    IS_LINUX,
    IS_MACOS,
    IS_WINDOWS,
    _MODEL_VRAM_ESTIMATES,
    HardwareMonitor,
    _no_window_kwargs,
    hardware_monitor,
)

_MAX_EVENTS = 250


def _infer_quant_precision(filename: str) -> tuple[str, str]:
    low = (filename or "").lower()
    if ".gguf" in low:
        m = re.search(r"(q\d_[a-z0-9_]+|q\d_k_[msl]|q\d_0|q\d_1|q\d)", low)
        return (m.group(1).upper() if m else "GGUF"), "Quantized"
    if "fp8" in low:
        return "FP8", "FP8"
    if "bf16" in low:
        return "None", "BF16"
    if "fp16" in low:
        return "None", "FP16"
    if "fp32" in low:
        return "None", "FP32"
    if ".onnx" in low:
        return "ONNX", "FP16 / FP32"
    return "Safetensors", "FP16 / BF16"


def _category_label(kind: str, mid: str = "") -> str:
    low_id = (mid or "").lower()
    if kind == "image":
        return "Image Checkpoint"
    if kind == "video":
        return "Video Generation"
    if kind == "audio":
        return "Audio Generation"
    if kind == "llm":
        return "Large Language Model"
    if kind == "lora":
        return "LoRA Adapter"
    if kind == "checkpoint":
        return "Image Checkpoint"
    if "upscale" in low_id:
        return "Upscaling Model"
    if "kokoro" in low_id or "tts" in low_id or "voice" in low_id:
        return "Voice Synthesis"
    if "whisper" in low_id:
        return "Speech Recognition"
    if "face" in low_id:
        return "Face / Utility Model"
    if "rife" in low_id:
        return "Video Frame Interpolation"
    return "AI Utility"


def sanitize_diagnostic_text(text: str) -> str:
    """Redact personal home paths, usernames, auth tokens, and API keys from diagnostic text."""
    s = str(text or "")
    home = str(Path.home())
    if home:
        s = s.replace(home, "<USER_HOME>")
        s = s.replace(home.replace("\\", "/"), "<USER_HOME>")
    user_name = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if user_name and len(user_name) >= 3:
        s = re.sub(rf"([\\/])(?:Users|home)([\\/]){re.escape(user_name)}(?=[\\/]|$)", r"\1Users\2<USER>", s, flags=re.IGNORECASE)
    # Redact Authorization Bearer headers, HuggingFace hf_ tokens, and token/api_key/secret pairs
    s = re.sub(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9_\-\.]{8,}", r"\1<REDACTED>", s)
    s = re.sub(r"\bhf_[A-Za-z0-9]{16,}\b", "<REDACTED_HF_TOKEN>", s)
    s = re.sub(r"(?i)(token|api[_-]?key|authorization|secret)\s*[:=]\s*['\"]?[A-Za-z0-9_\-\.]{12,}['\"]?", r"\1=<REDACTED>", s)
    return s


def sanitize_diagnostic_obj(obj: Any) -> Any:
    """Recursively sanitize dicts/lists, stripping sensitive keys like prompts and tokens."""
    if isinstance(obj, str):
        return sanitize_diagnostic_text(obj)
    if isinstance(obj, list):
        return [sanitize_diagnostic_obj(x) for x in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if (
                kl in ("prompt", "raw_prompt", "neg_prompt", "negative_prompt", "api_key", "token", "session_token")
                or kl.endswith("_api_key")
                or kl.endswith("_token")
            ):
                out[k] = "<REDACTED>"
            else:
                out[k] = sanitize_diagnostic_obj(v)
        return out
    return obj


def _dir_size_bytes(path: Path, max_files: int = 2000) -> int | None:
    if not path.exists() or not path.is_dir():
        return None
    total = 0
    seen = 0
    try:
        for root, _dirs, files in os.walk(path):
            for fn in files:
                seen += 1
                if seen > max_files:
                    return total
                try:
                    total += os.path.getsize(os.path.join(root, fn))
                except OSError:
                    continue
        return total
    except OSError:
        return None


class ResourceManager:
    """Central service backing the 7-tab ClipForge Resource Manager."""

    def __init__(self, monitor: HardwareMonitor | None = None) -> None:
        self._lock = threading.RLock()
        self._hw: HardwareMonitor = monitor or hardware_monitor
        self._events: list[dict[str, Any]] = []
        self._events_loaded = False
        self._last_alert_ts: dict[str, float] = {}
        self._was_comfy_online: bool | None = None
        self._last_diag_report: dict[str, Any] | None = None

        # Short TTL caches so UI polling stays instant (<20ms)
        self._comfy_probe_cache: dict[str, Any] = {"ts": 0.0, "online": False, "latency_ms": None, "stats": None, "queue": None}
        self._ollama_ps_cache: dict[str, Any] = {"ts": 0.0, "models": [], "latency_ms": None}
        self._deps_cache: dict[str, Any] = {"ts": 0.0, "backends": [], "dependencies": []}
        self._folder_cache: dict[str, Any] = {"ts": 0.0, "folders": []}

        # Track last-used timestamp per model_id in this session
        self._model_last_used: dict[str, float] = {}
        self._model_load_time_sec: dict[str, float] = {}
        self._events_workspace: Path | None = None

    @property
    def events_file(self) -> Path:
        return self._hw.workspace_dir / "resource_events.json"

    def _ensure_events_loaded(self) -> None:
        with self._lock:
            ws = self._hw.workspace_dir
            if self._events_loaded and self._events_workspace == ws:
                return
            self._events_loaded = True
            self._events_workspace = ws
            loaded: list[dict[str, Any]] = []
            if self.events_file.exists():
                try:
                    raw = json.loads(self.events_file.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        loaded = raw
                except Exception:
                    pass
            seen_ids = {e.get("id") for e in self._events if isinstance(e, dict)}
            merged = list(self._events) + [e for e in loaded if isinstance(e, dict) and e.get("id") not in seen_ids]
            self._events = merged[:_MAX_EVENTS]

    def log_event(self, level: str, category: str, message: str, *, dedupe_key: str | None = None, cooldown_sec: float = 0.0) -> None:
        self._ensure_events_loaded()
        now = time.time()
        with self._lock:
            if dedupe_key and cooldown_sec > 0:
                last = self._last_alert_ts.get(dedupe_key, 0.0)
                if (now - last) < cooldown_sec:
                    return
                self._last_alert_ts[dedupe_key] = now
            entry = {
                "id": uuid.uuid4().hex[:8],
                "timestamp": now,
                "level": level,  # info | warning | error | success
                "category": category,  # system | model | job | memory | thermal | backend | diagnostic
                "message": str(message),
            }
            self._events.insert(0, entry)
            del self._events[_MAX_EVENTS:]
            try:
                self.events_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.events_file.with_name(f"{self.events_file.name}.tmp")
                tmp.write_text(json.dumps(self._events[:_MAX_EVENTS], indent=2), encoding="utf-8")
                tmp.replace(self.events_file)
            except Exception:
                pass

    def get_events(self, limit: int = 80) -> list[dict[str, Any]]:
        self._ensure_events_loaded()
        with self._lock:
            return list(self._events[:limit])

    def clear_history_and_events(self) -> dict[str, int]:
        cleared_pts = self._hw.clear_history()
        with self._lock:
            cleared_ev = len(self._events)
            self._events.clear()
            try:
                if self.events_file.exists():
                    self.events_file.unlink()
            except OSError:
                pass
        self.log_event("info", "system", "Historical monitoring data and event log cleared")
        return {"cleared_history_points": cleared_pts, "cleared_events": cleared_ev}

    # ------------------------------------------------------------------
    # Cached Backend Probes (ComfyUI + Ollama)
    # ------------------------------------------------------------------
    def _probe_comfyui(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and (now - self._comfy_probe_cache["ts"]) < 2.0:
            return dict(self._comfy_probe_cache)

        from .generator import COMFYUI_URL

        base = COMFYUI_URL.rstrip("/")
        online = False
        lat_ms: float | None = None
        stats: dict[str, Any] | None = None
        queue: dict[str, Any] | None = None
        t0 = time.perf_counter()
        try:
            r = httpx.get(f"{base}/system_stats", timeout=0.9)
            if r.status_code == 200:
                online = True
                lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                stats = r.json()
                try:
                    rq = httpx.get(f"{base}/queue", timeout=0.9)
                    if rq.status_code == 200:
                        queue = rq.json()
                except Exception:
                    pass
        except Exception:
            online = False

        if self._was_comfy_online is True and not online:
            self._hw.record_stat_event("disconnect")
            self.log_event("warning", "backend", "ComfyUI generation backend disconnected", dedupe_key="comfy_disc", cooldown_sec=30)
        elif self._was_comfy_online is False and online:
            self.log_event("success", "backend", "ComfyUI generation backend reconnected")
        self._was_comfy_online = online

        self._comfy_probe_cache = {
            "ts": now,
            "online": online,
            "latency_ms": lat_ms,
            "stats": stats,
            "queue": queue,
        }
        return dict(self._comfy_probe_cache)

    def _probe_ollama_ps(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and (now - self._ollama_ps_cache["ts"]) < 3.5:
            return dict(self._ollama_ps_cache)

        models: list[dict[str, Any]] = []
        lat_ms: float | None = None
        t0 = time.perf_counter()
        try:
            r = httpx.get("http://127.0.0.1:11434/api/ps", timeout=0.6)
            if r.status_code == 200:
                lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                data = r.json()
                if isinstance(data, dict) and isinstance(data.get("models"), list):
                    models = data["models"]
        except Exception:
            pass
        self._ollama_ps_cache = {"ts": now, "models": models, "latency_ms": lat_ms}
        return dict(self._ollama_ps_cache)

    # ------------------------------------------------------------------
    # Storage Folder Map & Safe Temp Cleanup
    # ------------------------------------------------------------------
    def _build_storage_folders(self, *, force: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not force and self._folder_cache["folders"] and (now - self._folder_cache["ts"]) < 15.0:
            return list(self._folder_cache["folders"])

        from .download_center import download_center
        from .generator import COMFYUI_DIR

        models_root = download_center.get_effective_root_dir() / "models"
        ws_dir = self._hw.workspace_dir
        temp_dirs = [ws_dir / "temp", ws_dir / "cache", ws_dir / "thumbnails"]
        temp_bytes = sum(_dir_size_bytes(d, max_files=500) or 0 for d in temp_dirs if d.exists())
        disk_info = download_center.get_disk_info()

        folders = [
            {
                "label": "AI Models Directory",
                "path": str(models_root if models_root.exists() else COMFYUI_DIR / "models"),
                "size_gb": round((_dir_size_bytes(models_root, max_files=600) or 0) / (1024.0**3), 2)
                if models_root.exists()
                else None,
            },
            {
                "label": "Workspace & Projects",
                "path": str(ws_dir),
                "size_gb": round((_dir_size_bytes(ws_dir, max_files=1200) or 0) / (1024.0**3), 2)
                if ws_dir.exists()
                else None,
            },
            {
                "label": "Temp & Preview Cache",
                "path": str(ws_dir / "temp"),
                "size_gb": round(temp_bytes / (1024.0**3), 3),
            },
            {
                "label": "Pending Installations Required",
                "path": str(disk_info.get("path") or ""),
                "size_gb": round(float(disk_info.get("required_bytes") or 0) / (1024.0**3), 2),
            },
        ]
        self._folder_cache = {"ts": now, "folders": folders}
        return list(folders)

    def clean_temp_storage(self) -> dict[str, Any]:
        """Safely clean temporary render/preview scratch files inside ClipForge workspace only."""
        ws = self._hw.workspace_dir.resolve()
        targets = [ws / "temp", ws / "cache"]
        freed_bytes = 0
        removed_files = 0
        for d in targets:
            if not d.exists() or not d.is_dir():
                continue
            try:
                d.resolve().relative_to(ws)
            except ValueError:
                continue
            for item in list(d.iterdir()):
                try:
                    if item.is_file():
                        sz = item.stat().st_size
                        item.unlink()
                        freed_bytes += sz
                        removed_files += 1
                    elif item.is_dir():
                        sz = _dir_size_bytes(item, max_files=500) or 0
                        shutil.rmtree(item, ignore_errors=True)
                        freed_bytes += sz
                        removed_files += 1
                except OSError:
                    continue
        # Also remove stray .hw_bench_*.tmp files
        for tmp_f in ws.glob(".hw_bench_*.tmp"):
            try:
                sz = tmp_f.stat().st_size
                tmp_f.unlink()
                freed_bytes += sz
                removed_files += 1
            except OSError:
                pass
        freed_mb = round(freed_bytes / (1024.0 * 1024.0), 2)
        self._folder_cache["ts"] = 0.0
        self.log_event("info", "memory", f"Cleaned temporary storage ({removed_files} items, {freed_mb:.1f} MB freed)")
        return {"removed_files": removed_files, "freed_mb": freed_mb}

    def recheck_hardware(self) -> dict[str, Any]:
        """Force a fresh hardware sample, ComfyUI/Ollama probe, and backend/dependency re-validation."""
        self._hw.sample_once(probe_temp=True)
        self._probe_comfyui(force=True)
        self._probe_ollama_ps(force=True)
        deps = self._probe_backends_and_dependencies(force=True)
        self._folder_cache["ts"] = 0.0
        self.log_event("info", "system", "Hardware, acceleration backends & dependencies rechecked")
        return {
            "ok": True,
            "backends_checked": len(deps.get("backends") or []),
            "dependencies_checked": len(deps.get("dependencies") or []),
            "message": "Hardware, acceleration backends & dependencies refreshed.",
        }

    def manage_queue(self, action: str) -> dict[str, Any]:
        """Pause or resume the ClipForge generation queue."""
        from .generator import job_manager

        act = str(action or "").lower().strip()
        if act == "pause":
            st = job_manager.pause_queue(reason="Paused by user")
            self.log_event("info", "job", "Generation queue paused by user")
            return {"ok": True, "message": "Generation queue paused.", **st}
        if act == "resume":
            st = job_manager.resume_queue()
            self.log_event("info", "job", "Generation queue resumed")
            return {"ok": True, "message": "Generation queue resumed.", **st}
        return {"ok": False, "message": f"Unsupported queue action: {act}"}

    # ------------------------------------------------------------------
    # AI Models Residency & Memory Attribution (Tab 3)
    # ------------------------------------------------------------------
    def build_models_state(self, *, comfy_info: dict[str, Any] | None = None, ollama_info: dict[str, Any] | None = None) -> dict[str, Any]:
        from .generator import COMFYUI_DIR, MODEL_SPECS, get_model_availability, job_manager

        comfy = comfy_info or self._probe_comfyui()
        ollama = ollama_info or self._probe_ollama_ps()
        hw_snap = self._hw.get_snapshot(include_compatibility=False)
        gpu_name = hw_snap["specs"]["gpu_name"]
        vram_used_mb = hw_snap["readings"].get("vram_used_mb")
        vram_total_mb = hw_snap["readings"].get("vram_total_mb")
        pinned_set = set(self._hw.settings.pinned_models)

        try:
            avail = get_model_availability()
        except Exception:
            avail = {}

        jobs = job_manager.list_jobs()
        active_models: dict[str, list[str]] = {}
        recent_models: dict[str, float] = {}
        failed_models: set[str] = set()
        now = time.time()
        for j in jobs:
            mid = str(j.get("model") or "")
            if not mid:
                continue
            st = j.get("status")
            if st in ("running", "queued"):
                active_models.setdefault(mid, []).append(str(j.get("id") or ""))
                self._model_last_used[mid] = now
            elif st == "completed":
                recent_models[mid] = max(recent_models.get(mid, 0.0), float(j.get("created_at") or now))
                self._model_last_used.setdefault(mid, now)
            elif st == "failed":
                failed_models.add(mid)

        # ComfyUI device memory reported directly by ComfyUI /system_stats (when online)
        comfy_vram_used_mb: float | None = None
        if comfy.get("online") and isinstance(comfy.get("stats"), dict):
            devs = comfy["stats"].get("devices") or []
            if devs and isinstance(devs[0], dict):
                vt = devs[0].get("vram_total")
                vf = devs[0].get("vram_free")
                if isinstance(vt, (int, float)) and isinstance(vf, (int, float)) and vt > 0:
                    comfy_vram_used_mb = round(max(0.0, (vt - vf) / (1024.0 * 1024.0)), 1)

        items: list[dict[str, Any]] = []
        attributed_vram_mb = 0.0

        # 1. Real measured loaded LLMs from Ollama /api/ps
        for om in ollama.get("models") or []:
            if not isinstance(om, dict):
                continue
            name = str(om.get("name") or om.get("model") or "Ollama LLM")
            v_bytes = float(om.get("size_vram") or 0)
            tot_bytes = float(om.get("size") or 0)
            v_mb = round(v_bytes / (1024.0 * 1024.0), 1) if v_bytes > 0 else None
            ram_mb = round(max(0.0, tot_bytes - v_bytes) / (1024.0 * 1024.0), 1) if tot_bytes > v_bytes else 0.0
            if v_mb:
                attributed_vram_mb += v_mb
            det = om.get("details") if isinstance(om.get("details"), dict) else {}
            mid = f"ollama:{name}"
            items.append(
                {
                    "id": mid,
                    "name": name,
                    "architecture": str(det.get("family") or "LLM"),
                    "category": "Large Language Model",
                    "kind": "llm",
                    "source": "Ollama (Local)",
                    "file_path": "",
                    "file_size_gb": round(tot_bytes / (1024.0**3), 2) if tot_bytes > 0 else None,
                    "parameter_count": str(det.get("parameter_size") or ""),
                    "quantization": str(det.get("quantization_level") or "GGUF"),
                    "precision": "Quantized",
                    "host_gpu": gpu_name if v_mb else "CPU",
                    "vram_mb": v_mb,
                    "ram_mb": ram_mb,
                    "memory_source": "measured",
                    "cpu_offloaded": bool(ram_mb and ram_mb > 128.0),
                    "load_time_sec": None,
                    "last_used_sec_ago": 0.0,
                    "associated_jobs": [],
                    "status": "Loaded",
                    "pinned": mid in pinned_set,
                    "protected_active": False,
                    "installed": True,
                    "alternatives": [],
                }
            )

        # 2. ClipForge built-in MODEL_SPECS
        custom_root: Path | None = None
        try:
            from .download_center import download_center

            custom_root = download_center.get_custom_destination()
        except Exception:
            pass
        for mid, spec in MODEL_SPECS.items():
            info = avail.get(mid, {})
            ready = bool(info.get("ready"))
            files = spec.get("files") or []
            local_rel = str(files[0].get("local_rel") or "") if files else ""
            primary_fn = Path(local_rel).name if local_rel else str(files[0].get("filename") or "") if files else ""
            file_path = str(COMFYUI_DIR / "models")
            if local_rel:
                cand_default = COMFYUI_DIR / local_rel
                cand_custom = (custom_root / local_rel) if custom_root is not None else None
                if cand_custom is not None and cand_custom.exists():
                    file_path = str(cand_custom.parent)
                elif cand_default.exists():
                    file_path = str(cand_default.parent)
                elif cand_custom is not None:
                    file_path = str(cand_custom.parent)
                else:
                    file_path = str(cand_default.parent)
            disk_gb = round(sum(float(f["size_gb"]) for f in files), 2)
            est_vram_gb, _est_ram = _MODEL_VRAM_ESTIMATES.get(mid, (max(4.0, round(disk_gb * 0.75, 1)), 16.0))
            quant, prec = _infer_quant_precision(primary_fn)

            linked_jobs = active_models.get(mid, [])
            is_active = len(linked_jobs) > 0
            last_used_ts = self._model_last_used.get(mid)
            last_ago = round(max(0.0, now - last_used_ts), 1) if last_used_ts else None

            # Determine honest residency status
            if is_active:
                status = "Generating"
            elif mid in failed_models and not ready:
                status = "Failed"
            elif comfy.get("online") and last_used_ts is not None and (comfy_vram_used_mb or vram_used_mb or 0.0) > 1200.0:
                status = "Cached" if (last_ago is not None and last_ago < 600.0) else "Inactive"
            elif ready:
                status = "Unloaded"
            else:
                status = "Unloaded"

            est_vram_mb: float | None = None
            mem_source = "unloaded"
            if status in ("Generating", "Loaded", "Cached", "Inactive"):
                # Cap estimated residency to measured GPU usage so we never over-report beyond real VRAM
                est_mb = round(est_vram_gb * 1024.0, 1)
                if vram_used_mb is not None and vram_used_mb > 0:
                    est_mb = min(est_mb, round(max(256.0, vram_used_mb - attributed_vram_mb), 1))
                est_vram_mb = est_mb
                attributed_vram_mb += est_mb
                mem_source = "estimated"

            kind = str(spec.get("kind") or "image")
            alts: list[str] = []
            if kind == "video" and mid != "wan22_5b":
                alts = ["wan22_5b"]
            elif kind == "image" and mid != "z_image_turbo":
                alts = ["z_image_turbo"]
            elif kind == "audio" and mid != "ace_step_music":
                alts = ["ace_step_music"]

            items.append(
                {
                    "id": mid,
                    "name": str(spec.get("display_name") or mid),
                    "architecture": str(spec.get("badge") or kind.title()),
                    "category": _category_label(kind, mid),
                    "kind": kind,
                    "source": "ClipForge Built-in",
                    "file_path": file_path,
                    "file_size_gb": disk_gb,
                    "parameter_count": "",
                    "quantization": quant,
                    "precision": prec,
                    "host_gpu": gpu_name if status in ("Generating", "Loaded", "Cached", "Inactive") else "",
                    "vram_mb": est_vram_mb,
                    "ram_mb": None,
                    "memory_source": mem_source,
                    "cpu_offloaded": bool(self._hw.settings.vram_mode == "lowvram" or self._hw.settings.enable_cpu_offload),
                    "load_time_sec": self._model_load_time_sec.get(mid),
                    "last_used_sec_ago": last_ago,
                    "associated_jobs": linked_jobs,
                    "status": status,
                    "pinned": mid in pinned_set,
                    "protected_active": is_active,
                    "installed": ready,
                    "alternatives": alts,
                }
            )

        status_rank = {"Generating": 0, "Loading": 1, "Loaded": 2, "Cached": 3, "Inactive": 4, "Offloaded": 5, "Failed": 6, "Unloaded": 7}
        items.sort(key=lambda x: (status_rank.get(x["status"], 9), not x["installed"], x["name"].lower()))

        loaded_items = [m for m in items if m["status"] in ("Generating", "Loading", "Loaded", "Cached", "Inactive", "Offloaded")]
        other_alloc_mb: float | None = None
        if vram_used_mb is not None:
            other_alloc_mb = round(max(0.0, float(vram_used_mb) - attributed_vram_mb), 1)

        return {
            "loaded_count": len(loaded_items),
            "installed_count": sum(1 for m in items if m["installed"]),
            "total_catalog_count": len(items),
            "attributed_model_vram_mb": round(attributed_vram_mb, 1),
            "other_allocations_mb": other_alloc_mb,
            "total_vram_used_mb": vram_used_mb,
            "total_vram_mb": vram_total_mb,
            "comfy_reported_vram_mb": comfy_vram_used_mb,
            "supports_selective_unload": False,
            "selective_unload_note": "ComfyUI clears all cached models together via /free; ClipForge blocks unloading while any generation job is active.",
            "items": items,
        }

    def unload_inactive_models(self) -> dict[str, Any]:
        """Safely unload cached/inactive models while strictly protecting active and queued generation jobs."""
        from .generator import COMFYUI_URL, job_manager

        jobs = job_manager.list_jobs()
        running = [j for j in jobs if j.get("status") == "running"]
        queued = [j for j in jobs if j.get("status") == "queued"]
        active = running + queued
        if active:
            kind_txt = (
                f"{len(running)} running" + (f" and {len(queued)} queued" if queued else "")
                if running
                else f"{len(queued)} queued"
            )
            self.log_event("warning", "model", f"Blocked model unload: {kind_txt} generation job(s) protected")
            return {
                "ok": False,
                "protected_active": True,
                "protected_queued": len(queued) > 0,
                "active_job_count": len(active),
                "message": f"Cannot unload models while {kind_txt} generation job(s) are protected. Cancel or wait for them to finish first.",
            }

        res = self._hw.free_memory_now(COMFYUI_URL, reason="unload_inactive")
        # Clear cached timestamps for non-pinned models
        pinned = set(self._hw.settings.pinned_models)
        for mid in list(self._model_last_used.keys()):
            if mid not in pinned:
                self._model_last_used.pop(mid, None)

        # Also politely release unpinned Ollama models if any are loaded
        ollama = self._probe_ollama_ps(force=True)
        for om in ollama.get("models") or []:
            nm = str(om.get("name") or "")
            if nm and f"ollama:{nm}" not in pinned:
                try:
                    httpx.post("http://127.0.0.1:11434/api/generate", json={"model": nm, "keep_alive": 0}, timeout=2.0)
                except Exception:
                    pass

        freed = res.get("freed_vram_mb")
        msg = (
            f"Unloaded inactive models (freed {freed:.0f} MB VRAM)"
            if freed is not None
            else "Requested inactive model unload (VRAM telemetry unavailable)"
        )
        self.log_event("success", "model", msg)
        return {"ok": True, "protected_active": False, "result": res, "message": msg}

    # ------------------------------------------------------------------
    # Processes, Jobs, Downloads & Managed Services (Tab 4)
    # ------------------------------------------------------------------
    def _find_managed_comfy_pid(self) -> int | None:
        try:
            from . import generator as gen_mod

            proc = getattr(gen_mod, "_COMFY_PROC", None)
            if proc is not None and proc.poll() is None:
                return int(proc.pid)
        except Exception:
            pass
        return None

    def build_processes_state(self, *, comfy_info: dict[str, Any] | None = None) -> dict[str, Any]:
        from .download_center import download_center
        from .generator import job_manager

        comfy = comfy_info or self._probe_comfyui()
        hw_snap = self._hw.get_snapshot(include_compatibility=False)
        gpu_name = hw_snap["specs"]["gpu_name"]
        gpu_util = hw_snap["readings"].get("gpu_util_pct")
        vram_used = hw_snap["readings"].get("vram_used_mb")
        proc_vram = self._hw._gpu_monitor.get_process_vram_mb()

        processes: list[dict[str, Any]] = []
        now = time.time()

        # 1. ClipForge Generation Jobs
        jobs = job_manager.list_jobs()
        active_jobs = 0
        queued_jobs = 0
        for j in jobs:
            st = str(j.get("status") or "queued")
            if st == "running":
                active_jobs += 1
            elif st == "queued":
                queued_jobs += 1
            kind = str(j.get("kind") or "generation")
            cat = {
                "image": "Image Generation",
                "video": "Video Generation",
                "audio": "Audio Generation",
                "voice": "Voice Synthesis",
            }.get(kind, kind.title())
            jid = str(j.get("id") or "")
            created = float(j.get("created_at") or now)
            elapsed = round(max(0.0, now - created), 1) if st in ("running", "queued") else None
            pct = float(j.get("progress_pct") or 0)
            eta = round(elapsed * (100.0 - pct) / max(1.0, pct), 1) if (st == "running" and elapsed and pct >= 5.0 and pct < 100.0) else None

            processes.append(
                {
                    "id": jid,
                    "pid": None,
                    "category": cat,
                    "group": "generation",
                    "name": f"{cat} ({j.get('model') or 'auto'})",
                    "model": str(j.get("model") or ""),
                    "assigned_gpu": gpu_name if hw_snap["specs"]["gpu_available"] else "CPU",
                    "status": st.title(),
                    "stage": str(j.get("message") or st),
                    "progress_pct": pct,
                    "cpu_pct": None,
                    "gpu_pct": gpu_util if st == "running" else None,
                    "ram_mb": None,
                    "vram_mb": vram_used if st == "running" else None,
                    "elapsed_sec": elapsed,
                    "eta_sec": eta,
                    "backend": "ComfyUI" if kind in ("image", "video", "audio") else "Local Engine",
                    "error": j.get("error"),
                    "priority": str(j.get("priority") or "normal"),
                    "step": j.get("step"),
                    "total_steps": j.get("total_steps"),
                    "it_per_sec": j.get("it_per_sec"),
                    "logs": list(j.get("logs") or []),
                    "can_cancel": st in ("running", "queued"),
                    "can_pause": False,
                    "can_resume": False,
                    "can_force_stop": False,
                    "can_restart": st in ("failed", "canceled"),
                    "can_reorder": st == "queued",
                }
            )

        # 2. Active & Queued Downloads / Installations
        dl_sum = download_center.get_summary()
        for it in dl_sum.get("items") or []:
            st = str(it.get("status") or "")
            if st in ("completed", "canceled"):
                continue
            processes.append(
                {
                    "id": f"dl:{it.get('id')}",
                    "pid": None,
                    "category": "Model Installation",
                    "group": "download",
                    "name": str(it.get("name") or it.get("id") or "Download"),
                    "model": str(it.get("current_file") or ""),
                    "assigned_gpu": "—",
                    "status": st.title(),
                    "stage": str(it.get("stage_detail") or it.get("stage") or st),
                    "progress_pct": float(it.get("pct") or 0.0),
                    "cpu_pct": None,
                    "gpu_pct": None,
                    "ram_mb": None,
                    "vram_mb": None,
                    "net_mbps": float(it.get("speed_mbps") or 0.0),
                    "elapsed_sec": None,
                    "eta_sec": it.get("eta_sec"),
                    "backend": "Download Manager",
                    "error": it.get("error"),
                    "can_cancel": bool(it.get("can_cancel")),
                    "can_pause": bool(it.get("can_pause")),
                    "can_resume": bool(it.get("can_resume")),
                    "can_force_stop": False,
                }
            )

        # 3. ClipForge-Managed Backend Services
        my_pid = os.getpid()
        processes.append(
            {
                "id": f"svc:clipforge:{my_pid}",
                "pid": my_pid,
                "category": "ClipForge System Service",
                "group": "service",
                "name": "ClipForge Local Server",
                "model": "",
                "assigned_gpu": "—",
                "status": "Running",
                "stage": "Serving API & Telemetry",
                "progress_pct": None,
                "cpu_pct": None,
                "gpu_pct": None,
                "ram_mb": self._read_pid_rss_mb(my_pid),
                "vram_mb": proc_vram.get(my_pid),
                "elapsed_sec": round(time.time() - self._hw._session_start_ts, 1),
                "eta_sec": None,
                "backend": "FastAPI / Uvicorn",
                "error": None,
                "can_cancel": False,
                "can_pause": False,
                "can_resume": False,
                "can_force_stop": False,
            }
        )

        comfy_pid = self._find_managed_comfy_pid()
        comfy_vram = proc_vram.get(comfy_pid) if comfy_pid else None
        if comfy_vram is None and comfy.get("online") and isinstance(comfy.get("stats"), dict):
            devs = comfy["stats"].get("devices") or []
            if devs and isinstance(devs[0], dict):
                vt, vf = devs[0].get("vram_total"), devs[0].get("vram_free")
                if isinstance(vt, (int, float)) and isinstance(vf, (int, float)) and vt > 0:
                    comfy_vram = round(max(0.0, (vt - vf) / (1024.0 * 1024.0)), 1)

        processes.append(
            {
                "id": f"svc:comfyui:{comfy_pid or 0}",
                "pid": comfy_pid,
                "category": "Backend Service",
                "group": "service",
                "name": "ComfyUI Generation Engine",
                "model": "",
                "assigned_gpu": gpu_name if hw_snap["specs"]["gpu_available"] else "CPU",
                "status": "Running" if comfy.get("online") else "Offline",
                "stage": f"Online ({comfy['latency_ms']:.0f} ms)" if comfy.get("online") and comfy.get("latency_ms") is not None else ("Online" if comfy.get("online") else "Auto-starts on generate"),
                "progress_pct": None,
                "cpu_pct": None,
                "gpu_pct": gpu_util if active_jobs > 0 else None,
                "ram_mb": self._read_pid_rss_mb(comfy_pid) if comfy_pid else None,
                "vram_mb": comfy_vram,
                "elapsed_sec": None,
                "eta_sec": None,
                "backend": "ComfyUI (127.0.0.1:8188)",
                "error": None,
                "can_cancel": False,
                "can_pause": False,
                "can_resume": False,
                "can_force_stop": bool(comfy_pid is not None),
            }
        )

        q_st = job_manager.check_vram_queue_guard(
            hw_snap["readings"].get("vram_pct"),
            float(self._hw.monitoring.warn_vram_pct),
            bool(self._hw.settings.pause_queue_on_high_vram),
        )
        return {
            "active_jobs": active_jobs,
            "queued_jobs": queued_jobs,
            "active_downloads": int(dl_sum.get("active_count") or 0),
            "total_count": len(processes),
            "queue_paused": bool(q_st.get("queue_paused")),
            "queue_pause_reason": q_st.get("reason"),
            "items": processes,
        }

    @staticmethod
    def _read_pid_rss_mb(pid: int | None) -> float | None:
        if not pid or pid <= 0:
            return None
        if IS_LINUX:
            try:
                for ln in Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ln.startswith("VmRSS:"):
                        kb = int(ln.split()[1])
                        return round(kb / 1024.0, 1)
            except Exception:
                return None
        elif IS_WINDOWS:
            try:
                import ctypes

                class _ProcMemCounters(ctypes.Structure):
                    _fields_ = [
                        ("cb", ctypes.c_uint32),
                        ("PageFaultCount", ctypes.c_uint32),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                    ]

                k32 = ctypes.windll.kernel32
                psapi = ctypes.windll.psapi
                k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
                k32.OpenProcess.restype = ctypes.c_void_p
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle.restype = ctypes.c_int
                psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
                psapi.GetProcessMemoryInfo.restype = ctypes.c_int

                h = k32.OpenProcess(0x0400 | 0x0010, 0, int(pid))
                if h:
                    try:
                        pmc = _ProcMemCounters()
                        pmc.cb = ctypes.sizeof(_ProcMemCounters)
                        if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                            return round(pmc.WorkingSetSize / (1024.0 * 1024.0), 1)
                    finally:
                        k32.CloseHandle(h)
            except Exception:
                return None
        return None

    def perform_process_action(self, proc_id: str, action: str, *, confirmed: bool = False) -> dict[str, Any]:
        """Safe process/job/download control. Force-stop ONLY allows ClipForge-managed ComfyUI PID."""
        from .download_center import download_center
        from .generator import job_manager

        act = (action or "").lower()
        if proc_id.startswith("dl:"):
            tid = proc_id[3:]
            if act == "pause":
                ok = download_center.pause(tid)
            elif act == "resume":
                ok = download_center.resume(tid)
            elif act == "cancel":
                ok = download_center.cancel(tid)
            elif act == "retry":
                ok = download_center.retry(tid)
            else:
                return {"ok": False, "message": f"Unsupported download action: {act}"}
            self.log_event("info", "job", f"Download task {tid}: {act} ({'ok' if ok else 'ignored'})")
            return {"ok": ok, "message": f"Action '{act}' applied to download."}

        if proc_id.startswith("svc:comfyui:"):
            if act != "force_stop":
                return {"ok": False, "message": "Only force_stop is supported on managed backend services."}
            if not confirmed:
                return {"ok": False, "message": "Confirmation required before force-stopping ComfyUI."}
            managed_pid = self._find_managed_comfy_pid()
            try:
                req_pid = int(proc_id.split(":")[-1])
            except ValueError:
                req_pid = 0
            if not managed_pid or req_pid != managed_pid:
                return {"ok": False, "message": "Refused: PID is not an active ClipForge-managed ComfyUI process."}
            from . import generator as gen_mod

            proc = getattr(gen_mod, "_COMFY_PROC", None)
            if proc is not None:
                proc.terminate()
                self.log_event("warning", "backend", f"Force-stopped ClipForge-managed ComfyUI process (PID {managed_pid})")
                return {"ok": True, "message": f"Stopped ClipForge-managed ComfyUI process (PID {managed_pid})."}
            return {"ok": False, "message": "Managed ComfyUI handle unavailable."}

        if proc_id.startswith("svc:"):
            return {"ok": False, "message": "Refused: cannot terminate core ClipForge server or unrelated system processes."}

        # Generation job actions
        if act == "cancel":
            ok = job_manager.cancel(proc_id)
            if ok:
                self.log_event("info", "job", f"Canceled generation job {proc_id}")
            return {"ok": ok, "message": "Generation job canceled." if ok else "Job is no longer active."}
        if act == "restart":
            res = job_manager.restart_job(proc_id)
            if res.get("ok"):
                self.log_event("info", "job", f"Re-queued generation job {proc_id}")
            return res
        if act in ("move_up", "move_down"):
            ok = job_manager.reorder_job(proc_id, "up" if act == "move_up" else "down")
            return {"ok": ok, "message": "Reordered queued job." if ok else "Could not move job."}
        if act in ("priority_high", "priority_normal", "priority_low"):
            prio = act.split("_", 1)[1]
            ok = job_manager.set_priority(proc_id, prio)
            return {"ok": ok, "message": f"Set job priority to {prio}." if ok else "Job not found."}
        return {"ok": False, "message": f"Unsupported action '{act}' for process '{proc_id}'."}

    # ------------------------------------------------------------------
    # Acceleration Backends, Dependency Validation & Interactive Checker (Tab 5)
    # ------------------------------------------------------------------
    def _probe_backends_and_dependencies(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._deps_cache["backends"] and (now - self._deps_cache["ts"]) < 60.0:
            return {"backends": list(self._deps_cache["backends"]), "dependencies": list(self._deps_cache["dependencies"])}

        from .generator import COMFYUI_DIR
        from .platform_utils import resolve_comfyui_python

        hw_snap = self._hw.get_snapshot(include_compatibility=False)
        vendor = str(hw_snap["specs"].get("gpu_vendor") or "")
        has_gpu = bool(hw_snap["specs"].get("gpu_available"))
        driver = str(hw_snap["specs"].get("gpu_driver") or "")

        # Probe ONNX Runtime execution providers in current process
        ort_providers: list[str] = []
        ort_ver = ""
        try:
            import onnxruntime as ort

            ort_ver = str(getattr(ort, "__version__", ""))
            ort_providers = list(ort.get_available_providers())
        except Exception:
            pass

        # Probe ComfyUI Python for PyTorch / CUDA / ROCm / DirectML / XPU / TensorRT
        comfy_py = resolve_comfyui_python(COMFYUI_DIR)
        torch_info: dict[str, Any] = {}
        if comfy_py and comfy_py.exists():
            try:
                code = (
                    "import json, sys; d={'py': sys.version.split()[0]}; "
                    "import torch; d['torch']=torch.__version__; "
                    "d['cuda']=bool(torch.cuda.is_available()); "
                    "d['cuda_ver']=getattr(torch.version,'cuda',None); "
                    "d['hip_ver']=getattr(torch.version,'hip',None); "
                    "d['mps']=bool(hasattr(torch.backends,'mps') and torch.backends.mps.is_available()); "
                    "d['xpu']=bool(hasattr(torch,'xpu') and torch.xpu.is_available()); "
                    "print(json.dumps(d))"
                )
                from .platform_utils import clean_pyinstaller_env

                r = subprocess.run(
                    [str(comfy_py), "-c", code],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                    env=clean_pyinstaller_env(),
                    **_no_window_kwargs(),
                )
                if r.returncode == 0 and r.stdout.strip():
                    torch_info = json.loads(r.stdout.strip().splitlines()[-1])
            except Exception:
                pass

        # Build Acceleration Backends matrix
        has_cuda = bool(torch_info.get("cuda") or (vendor == "NVIDIA" and (shutil.which("nvidia-smi") or has_gpu)))
        has_trt = "TensorrtExecutionProvider" in ort_providers or bool(shutil.which("trtexec"))
        has_rocm = bool(torch_info.get("hip_ver") or (vendor == "AMD" and (shutil.which("rocm-smi") or shutil.which("amd-smi"))))
        has_dml = "DmlExecutionProvider" in ort_providers
        has_mps = bool(torch_info.get("mps") or (IS_MACOS and vendor == "Apple"))
        has_xpu = bool(torch_info.get("xpu") or (vendor == "Intel" and shutil.which("xpu-smi")))
        has_ov = "OpenVINOExecutionProvider" in ort_providers
        has_vulkan = bool(shutil.which("vulkaninfo"))

        backends = [
            {
                "id": "cuda",
                "name": "NVIDIA CUDA",
                "status": "Available" if (vendor == "NVIDIA" and has_cuda) else ("Unsupported hardware" if vendor != "NVIDIA" else "Not installed"),
                "detail": f"CUDA {torch_info['cuda_ver']}" if torch_info.get("cuda_ver") else (f"Driver {driver}" if vendor == "NVIDIA" and driver else ""),
                "relevant": bool(vendor == "NVIDIA" or has_cuda),
            },
            {
                "id": "pytorch_gpu",
                "name": "PyTorch GPU Acceleration",
                "status": "Available" if (torch_info.get("cuda") or torch_info.get("mps") or torch_info.get("xpu") or torch_info.get("hip_ver")) else ("Not installed" if not torch_info.get("torch") else "CPU Only"),
                "detail": f"PyTorch {torch_info['torch']}" if torch_info.get("torch") else "ComfyUI venv not probed",
                "relevant": True,
            },
            {
                "id": "tensorrt",
                "name": "NVIDIA TensorRT",
                "status": "Available" if has_trt else ("Unsupported hardware" if vendor != "NVIDIA" else "Not installed"),
                "detail": "Optional acceleration",
                "relevant": bool(vendor == "NVIDIA" or has_trt),
            },
            {
                "id": "rocm",
                "name": "AMD ROCm / HIP",
                "status": "Available" if has_rocm else ("Unsupported hardware" if vendor != "AMD" else "Not installed"),
                "detail": f"HIP {torch_info['hip_ver']}" if torch_info.get("hip_ver") else "",
                "relevant": bool(vendor == "AMD" or has_rocm),
            },
            {
                "id": "directml",
                "name": "DirectML",
                "status": "Available" if has_dml else ("Unsupported platform" if not IS_WINDOWS else "Not installed"),
                "detail": "Windows GPU fallback" if IS_WINDOWS else "Windows only",
                "relevant": bool(IS_WINDOWS or has_dml),
            },
            {
                "id": "mps",
                "name": "Apple Metal / MPS",
                "status": "Available" if has_mps else "Unsupported platform",
                "detail": "macOS Apple Silicon" if IS_MACOS else "macOS only",
                "relevant": bool(IS_MACOS or has_mps),
            },
            {
                "id": "intel_xpu",
                "name": "Intel oneAPI / OpenVINO",
                "status": "Available" if (has_xpu or has_ov) else ("Unsupported hardware" if vendor != "Intel" else "Not installed"),
                "detail": "XPU / OpenVINO",
                "relevant": bool(vendor == "Intel" or has_xpu or has_ov),
            },
            {
                "id": "vulkan",
                "name": "Vulkan Compute",
                "status": "Available" if has_vulkan else "Not detected",
                "detail": "Cross-vendor compute",
                "relevant": True,
            },
            {
                "id": "onnx",
                "name": "ONNX Runtime",
                "status": "Available" if ort_providers else "Not installed",
                "detail": ", ".join(ort_providers[:3]) if ort_providers else "",
                "relevant": True,
            },
            {
                "id": "cpu",
                "name": "CPU Fallback",
                "status": "Available",
                "detail": f"{hw_snap['specs'].get('cpu_threads', 1)} logical threads",
                "relevant": True,
            },
        ]

        # Dependency Validation list
        ffmpeg_path = shutil.which("ffmpeg")
        ffmpeg_ver = ""
        if ffmpeg_path:
            try:
                rf = subprocess.run([ffmpeg_path, "-version"], capture_output=True, text=True, timeout=2.0, check=False, **_no_window_kwargs())
                if rf.returncode == 0 and rf.stdout:
                    ffmpeg_ver = rf.stdout.splitlines()[0].split("Copyright")[0].strip()[:48]
            except Exception:
                ffmpeg_ver = "Installed"

        comfy_present = (COMFYUI_DIR / "main.py").is_file()
        dependencies = [
            {
                "name": "GPU Driver",
                "status": "ok" if (has_gpu and driver) else ("warn" if has_gpu else "missing"),
                "version": driver or ("Detected" if has_gpu else "Not detected"),
                "detail": f"{hw_snap['specs']['gpu_name']} ({hw_snap['specs']['gpu_provider']})",
            },
            {
                "name": "ClipForge Python",
                "status": "ok",
                "version": platform.python_version(),
                "detail": sys.executable,
            },
            {
                "name": "ComfyUI Backend",
                "status": "ok" if comfy_present else "missing",
                "version": "Installed" if comfy_present else "Not found",
                "detail": str(COMFYUI_DIR),
            },
            {
                "name": "ComfyUI PyTorch",
                "status": "ok" if torch_info.get("torch") else ("warn" if comfy_py else "missing"),
                "version": str(torch_info.get("torch") or "Unavailable"),
                "detail": f"Python {torch_info.get('py', '')} · CUDA {torch_info.get('cuda_ver') or 'N/A'}" if torch_info else "Install ComfyUI venv",
            },
            {
                "name": "FFmpeg",
                "status": "ok" if ffmpeg_path else "missing",
                "version": ffmpeg_ver or "Missing",
                "detail": "Video/audio encoding & rendering",
            },
            {
                "name": "ONNX Runtime",
                "status": "ok" if ort_ver else "missing",
                "version": ort_ver or "Missing",
                "detail": ", ".join(ort_providers[:3]) if ort_providers else "Required for Kokoro TTS & Face Swap",
            },
        ]

        self._deps_cache = {"ts": now, "backends": backends, "dependencies": dependencies}
        return {"backends": list(backends), "dependencies": list(dependencies)}

    def evaluate_model_compatibility(
        self,
        model_id: str,
        *,
        resolution: str = "1024x1024",
        batch_size: int = 1,
        num_frames: int = 49,
        context_length: int = 4096,
        enable_offload: bool = False,
        vram_gb_override: float | None = None,
        free_vram_gb_override: float | None = None,
        ram_gb_override: float | None = None,
        free_disk_gb_override: float | None = None,
        vendor_override: str | None = None,
        missing_comfy_override: bool | None = None,
    ) -> dict[str, Any]:
        """Interactive workload-aware compatibility evaluator returning one of 7 structured verdicts."""
        from .generator import COMFYUI_DIR, MODEL_SPECS

        spec = MODEL_SPECS.get(model_id)
        if not spec:
            return {
                "model_id": model_id,
                "model_name": model_id,
                "verdict": "unknown",
                "verdict_label": "Unknown",
                "summary": "Insufficient metadata to evaluate this model.",
                "est_vram_min_gb": None,
                "est_vram_max_gb": None,
                "gpu_total_vram_gb": None,
                "gpu_free_vram_gb": None,
                "recommendations": ["Select a built-in ClipForge model to run a full compatibility check."],
            }

        hw_snap = self._hw.get_snapshot(include_compatibility=False)
        has_gpu = bool(hw_snap["specs"]["gpu_available"]) if vram_gb_override is None else (vram_gb_override > 0)
        vendor = vendor_override if vendor_override is not None else str(hw_snap["specs"].get("gpu_vendor") or "")
        total_vram_gb = vram_gb_override if vram_gb_override is not None else hw_snap["specs"].get("vram_total_gb")
        used_vram_gb = hw_snap["readings"].get("vram_used_gb")
        free_vram_gb = (
            free_vram_gb_override
            if free_vram_gb_override is not None
            else (
                max(0.0, float(total_vram_gb) - float(used_vram_gb))
                if (total_vram_gb is not None and used_vram_gb is not None)
                else total_vram_gb
            )
        )
        ram_gb = ram_gb_override if ram_gb_override is not None else hw_snap["specs"].get("ram_total_gb")
        kind = str(spec.get("kind") or "image")
        disk_gb = round(sum(float(f["size_gb"]) for f in spec["files"]), 2)
        base_vram, base_ram = _MODEL_VRAM_ESTIMATES.get(model_id, (max(4.0, round(disk_gb * 0.75, 1)), 16.0))

        # Scale estimate by workload parameters (resolution, batch size, video frames, CPU offload)
        w, h = 1024, 1024
        if "x" in (resolution or ""):
            try:
                ws, hs = resolution.lower().split("x", 1)
                w, h = max(256, int(ws)), max(256, int(hs))
            except ValueError:
                pass
        px_scale = max(0.75, min(2.4, (w * h) / (1024.0 * 1024.0)))
        batch_scale = 1.0 + max(0, min(8, int(batch_size)) - 1) * 0.22
        frame_scale = (1.0 + max(0, int(num_frames) - 49) / 96.0 * 0.35) if kind == "video" else 1.0
        ctx_extra_gb = max(0.0, (int(context_length) - 4096) / 4096.0) * 0.65 if int(context_length) > 4096 else 0.0
        offload_factor = 0.72 if enable_offload else 1.0

        est_min = round(base_vram * offload_factor, 1)
        est_max = round((base_vram * px_scale * batch_scale * frame_scale + ctx_extra_gb) * offload_factor + 1.2, 1)

        # Check storage & dependencies
        comfy_missing = missing_comfy_override if missing_comfy_override is not None else (not (COMFYUI_DIR / "main.py").is_file() and kind in ("image", "video", "audio"))
        free_disk_gb: float | None = free_disk_gb_override
        if free_disk_gb is None:
            drives = hw_snap["readings"].get("storage") or []
            if drives:
                free_disk_gb = float(drives[0].get("free_gb") or 0.0)

        recs: list[str] = []
        verdict = "likely_compatible"
        verdict_label = "Likely compatible"
        summary = f"Known hardware, memory, and backend requirements appear satisfied for {spec.get('display_name', model_id)}."

        if kind == "utility" and model_id in ("kokoro_tts", "face_swap"):
            verdict = "likely_compatible"
            verdict_label = "Likely compatible"
            summary = "Lightweight utility model runs smoothly on CPU or GPU via ONNX Runtime."
        elif comfy_missing:
            verdict = "missing_dependencies"
            verdict_label = "Missing dependencies"
            summary = "Local ComfyUI backend installation was not detected for this model."
            recs.append("Install or point ClipForge to your ComfyUI folder before running this model.")
        elif not has_gpu:
            verdict = "unsupported"
            verdict_label = "Unsupported"
            summary = f"No supported GPU detected. {spec.get('display_name', model_id)} requires ~{est_min:.1f}–{est_max:.1f} GB GPU memory."
            recs.append("Use a discrete GPU with CUDA, ROCm, XPU, or Apple Silicon MPS.")
        elif total_vram_gb is None:
            verdict = "unknown"
            verdict_label = "Unknown"
            summary = f"Dedicated VRAM capacity is unavailable for your {vendor or 'detected'} GPU; unable to guarantee fit."
            recs.extend(["Enable CPU offloading (--lowvram)", "Start at lower resolution (768×768) and batch size 1."])
        elif free_disk_gb is not None and free_disk_gb < disk_gb + 2.0:
            verdict = "insufficient_resources"
            verdict_label = "Insufficient resources"
            summary = f"Insufficient free storage ({free_disk_gb:.1f} GB free; model requires {disk_gb:.1f} GB + workspace headroom)."
            recs.append("Free disk space or change the Download Manager destination folder.")
        elif total_vram_gb < est_min * 0.65:
            verdict = "insufficient_resources"
            verdict_label = "Insufficient resources"
            summary = f"GPU capacity ({total_vram_gb:.1f} GB) is below estimated minimum requirement ({est_min:.1f}–{est_max:.1f} GB)."
            if kind == "video":
                recs.append("Try lower-memory alternative: Wan 2.2 5B (7.5 GB VRAM).")
            elif kind == "image":
                recs.append("Try lower-memory alternative: Z-Image Turbo (6.5 GB VRAM).")
            elif kind == "audio":
                recs.append("Try lower-memory alternative: ACE-Step 1.5 Turbo (10.5 GB VRAM).")
            recs.extend(["Enable Low-Memory Mode & CPU offloading", "Reduce resolution and batch size to 1."])
        elif total_vram_gb < est_max:
            verdict = "low_memory_alt_recommended" if not enable_offload else "compatible_with_adjustments"
            verdict_label = (
                "Low-memory alternative recommended"
                if verdict == "low_memory_alt_recommended"
                else "Compatible with adjustments"
            )
            summary = f"Workload peak ({est_min:.1f}–{est_max:.1f} GB) is tight for {total_vram_gb:.1f} GB GPU capacity."
            if not enable_offload:
                recs.append("Enable CPU offloading / Low-Memory Mode (--lowvram).")
            if w * h > 1024 * 1024:
                recs.append("Lower output resolution to 1024×1024 or 768×768.")
            if batch_size > 1:
                recs.append("Reduce batch size to 1.")
            if kind == "video" and num_frames > 49:
                recs.append("Reduce video frame count to 49 frames.")
            recs.append("Use quantized GGUF weights and tiled VAE decoding.")
        elif free_vram_gb is not None and free_vram_gb < est_min:
            verdict = "compatible_with_adjustments"
            verdict_label = "Compatible with adjustments"
            summary = f"Fits in {total_vram_gb:.1f} GB GPU capacity, but only {free_vram_gb:.1f} GB VRAM is currently free."
            recs.append("Click 'Unload Inactive Models' or 'Free VRAM' before generating.")
        elif ram_gb is not None and ram_gb < base_ram:
            verdict = "compatible_with_adjustments"
            verdict_label = "Compatible with adjustments"
            summary = f"GPU VRAM is sufficient, but system RAM ({ram_gb:.0f} GB) is below recommended {base_ram:.0f} GB."
            recs.append("Close other heavy applications during model weight loading.")

        if vendor in ("AMD", "Intel", "Apple") and verdict == "likely_compatible":
            recs.append(f"{vendor} GPU detected — verify ComfyUI is installed with matching {vendor} acceleration backend.")

        return {
            "model_id": model_id,
            "model_name": str(spec.get("display_name") or model_id),
            "kind": kind,
            "verdict": verdict,
            "verdict_label": verdict_label,
            "summary": summary,
            "est_vram_min_gb": est_min,
            "est_vram_max_gb": est_max,
            "est_ram_gb": base_ram,
            "disk_gb": disk_gb,
            "gpu_total_vram_gb": total_vram_gb,
            "gpu_free_vram_gb": round(free_vram_gb, 1) if free_vram_gb is not None else None,
            "ram_total_gb": ram_gb,
            "resolution": resolution,
            "batch_size": int(batch_size),
            "num_frames": int(num_frames),
            "context_length": int(context_length),
            "enable_offload": bool(enable_offload),
            "recommendations": recs,
        }

    def export_compatibility_report(self, fmt: str = "txt") -> tuple[str, str, str]:
        """Export a privacy-sanitized compatibility summary (backends, dependencies, model library)."""
        hw_snap = self._hw.get_snapshot(include_compatibility=True)
        deps_info = self._probe_backends_and_dependencies()
        safe = sanitize_diagnostic_obj(
            {
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
                "specs": hw_snap["specs"],
                "backends": deps_info["backends"],
                "dependencies": deps_info["dependencies"],
                "compatibility": hw_snap["compatibility"],
            }
        )
        if (fmt or "txt").lower() == "json":
            return json.dumps(safe, indent=2), "application/json", "clipforge_compatibility.json"
        sp = safe["specs"]
        lines = [
            "=== ClipForge Hardware & Model Compatibility Report ===",
            f"Generated: {safe['generated_at']}",
            f"GPU:       {sp.get('gpu_name')} ({sp.get('vram_total_gb') or 'N/A'} GB VRAM)",
            f"CPU:       {sp.get('cpu_name')} ({sp.get('cpu_threads')} threads)",
            f"RAM:       {sp.get('ram_total_gb') or 'N/A'} GB",
            "",
            "--- Acceleration Backends ---",
        ]
        for b in safe["backends"]:
            lines.append(f"  - {b['name']}: {b['status']} {b.get('detail', '')}".rstrip())
        lines.append("")
        lines.append("--- Model Compatibility ---")
        for c in safe["compatibility"]:
            lines.append(f"  - {c['name']} ({c['kind']}): {c['status']} (Est. VRAM {c['est_vram_gb']} GB)")
        return "\n".join(lines) + "\n", "text/plain", "clipforge_compatibility.txt"

    # ------------------------------------------------------------------
    # System Health & Warnings Engine
    # ------------------------------------------------------------------
    def evaluate_health(
        self,
        *,
        hw_snap: dict[str, Any],
        models_state: dict[str, Any],
        comfy_info: dict[str, Any],
    ) -> dict[str, Any]:
        mon = self._hw.monitoring
        r = hw_snap["readings"]
        s = hw_snap["specs"]
        warnings: list[dict[str, Any]] = []

        vram_pct = r.get("vram_pct")
        vram_used = r.get("vram_used_gb")
        vram_tot = r.get("vram_total_gb")
        ram_pct = r.get("ram_pct")
        gpu_temp = r.get("gpu_temp_c")
        cpu_temp = r.get("cpu_temp_c")
        gpu_throt = r.get("gpu_thermal_throttling")

        if vram_pct is not None and vram_pct >= mon.warn_vram_pct:
            sev = "critical" if vram_pct >= 95.0 else "warning"
            rem = max(0.0, (vram_tot or 0.0) - (vram_used or 0.0))
            warnings.append(
                {
                    "id": "high_vram",
                    "severity": sev,
                    "title": "Critical VRAM Pressure — OOM Risk" if sev == "critical" else "Elevated VRAM Usage",
                    "detail": f"{rem:.1f} GB of dedicated GPU memory remaining ({vram_pct:.0f}% used).",
                    "action_id": "unload_inactive",
                    "action_label": "Unload Inactive Models",
                }
            )
            self.log_event("warning", "memory", f"Elevated VRAM usage detected ({vram_pct:.0f}%)", dedupe_key="warn_vram", cooldown_sec=mon.warn_cooldown_sec)

        if ram_pct is not None and ram_pct >= mon.warn_ram_pct:
            warnings.append(
                {
                    "id": "high_ram",
                    "severity": "critical" if ram_pct >= 95.0 else "warning",
                    "title": "High System Memory Usage",
                    "detail": f"System RAM is at {ram_pct:.0f}% ({r.get('ram_used_gb') or 0:.1f} / {r.get('ram_total_gb') or 0:.1f} GB).",
                    "action_id": "unload_inactive",
                    "action_label": "Release Cached Models",
                }
            )

        if gpu_throt is True:
            warnings.append(
                {
                    "id": "gpu_throttle",
                    "severity": "critical",
                    "title": "GPU Thermal Throttling Active",
                    "detail": f"GPU clocks are being reduced due to thermals ({gpu_temp:.0f}°C)." if gpu_temp is not None else "GPU reported thermal clock throttling.",
                    "action_id": "switch_eco",
                    "action_label": "Switch to Eco / Quiet",
                }
            )
            self.log_event("warning", "thermal", "GPU thermal throttling detected", dedupe_key="warn_throt", cooldown_sec=mon.warn_cooldown_sec)
        elif gpu_temp is not None and gpu_temp >= mon.warn_temp_c:
            warnings.append(
                {
                    "id": "high_gpu_temp",
                    "severity": "critical" if gpu_temp >= 90.0 else "warning",
                    "title": "High GPU Temperature",
                    "detail": f"GPU core is at {gpu_temp:.0f}°C (threshold {mon.warn_temp_c:.0f}°C).",
                    "action_id": "switch_eco",
                    "action_label": "Switch to Eco / Quiet",
                }
            )

        if cpu_temp is not None and cpu_temp >= mon.warn_temp_c + 5.0:
            warnings.append(
                {
                    "id": "high_cpu_temp",
                    "severity": "warning",
                    "title": "High CPU Temperature",
                    "detail": f"CPU package temperature is {cpu_temp:.0f}°C.",
                    "action_id": "",
                    "action_label": "",
                }
            )

        drives = r.get("storage") or []
        if drives:
            d0 = drives[0]
            if float(d0.get("free_gb") or 0.0) < mon.warn_storage_gb:
                warnings.append(
                    {
                        "id": "low_storage",
                        "severity": "warning",
                        "title": f"Low Storage Space on {d0.get('volume', 'Drive')}",
                        "detail": f"Only {d0.get('free_gb', 0):.1f} GB free (threshold {mon.warn_storage_gb:.0f} GB).",
                        "action_id": "clean_temp",
                        "action_label": "Clean Temp Cache",
                    }
                )

        if not s.get("gpu_available"):
            warnings.append(
                {
                    "id": "no_gpu",
                    "severity": "info",
                    "title": "No Dedicated GPU Detected",
                    "detail": "Local image/video AI generation will be severely limited without a supported GPU.",
                    "action_id": "open_compat",
                    "action_label": "Check Compatibility",
                }
            )

        cpu_pct = r.get("cpu_util_pct")
        gpu_pct = r.get("gpu_util_pct")
        if cpu_pct is not None and gpu_pct is not None and cpu_pct >= 90.0 and gpu_pct <= 45.0:
            warnings.append(
                {
                    "id": "cpu_bottleneck",
                    "severity": "warning",
                    "title": "Potential CPU Bottleneck",
                    "detail": f"CPU is at {cpu_pct:.0f}% while GPU is at {gpu_pct:.0f}%. Data preprocessing or encoding may be saturating the CPU.",
                    "action_id": "open_processes",
                    "action_label": "Inspect Processes",
                }
            )

        try:
            from .generator import job_manager as _jm

            failed_cnt = sum(1 for j in _jm.list_jobs() if j.get("status") == "failed")
            if failed_cnt > 0:
                warnings.append(
                    {
                        "id": "failed_jobs",
                        "severity": "warning",
                        "title": f"{failed_cnt} Failed Generation Job{'s' if failed_cnt != 1 else ''}",
                        "detail": "Open the Processes tab to inspect logs or restart failed jobs.",
                        "action_id": "open_processes",
                        "action_label": "Open Processes",
                    }
                )
        except Exception:
            pass

        if mon.paused or not mon.enabled:
            overall = "Monitoring paused"
            level = "paused"
        elif any(w["severity"] == "critical" for w in warnings):
            overall = "Critical pressure"
            level = "critical"
        elif any(w["severity"] == "warning" for w in warnings):
            overall = "Elevated usage"
            level = "warning"
        else:
            overall = "System operational"
            level = "ok"

        return {"status": overall, "level": level, "warnings": warnings}

    # ------------------------------------------------------------------
    # Full Diagnostics Runner & Privacy-Sanitized Exports (Tab 7)
    # ------------------------------------------------------------------
    def run_diagnostics(self) -> dict[str, Any]:
        """Run full live hardware, backend, dependency, storage R/W, and bottleneck diagnostics."""
        self._hw.sample_once(probe_temp=True)
        comfy = self._probe_comfyui(force=True)
        ollama = self._probe_ollama_ps(force=True)
        deps_info = self._probe_backends_and_dependencies(force=True)
        hw_snap = self._hw.get_snapshot(include_compatibility=True)

        checks: list[dict[str, Any]] = []
        # 1. Hardware detection
        s = hw_snap["specs"]
        checks.append(
            {
                "name": "Hardware & GPU Detection",
                "status": "pass" if s["gpu_available"] else "warn",
                "detail": f"{s['gpu_name']} ({s['gpu_provider']}), {s['cpu_name']}, {s['ram_total_gb'] or 'Unavailable'} GB RAM",
            }
        )
        # 2. Acceleration backends
        avail_b = [b["name"] for b in deps_info["backends"] if b["status"] == "Available"]
        checks.append(
            {
                "name": "GPU Acceleration Backends",
                "status": "pass" if len(avail_b) > 1 else "warn",
                "detail": ", ".join(avail_b) if avail_b else "CPU fallback only",
            }
        )
        # 3. Backend connectivity
        checks.append(
            {
                "name": "ComfyUI Backend Connectivity",
                "status": "pass" if comfy["online"] else "warn",
                "detail": f"Connected ({comfy['latency_ms']} ms)" if comfy["online"] else "Offline (will auto-start when generating)",
            }
        )
        # 4. Storage read/write permission check
        rw_ok = False
        rw_detail = ""
        try:
            probe = self._hw.workspace_dir / f".diag_rw_{uuid.uuid4().hex[:6]}.tmp"
            probe.parent.mkdir(parents=True, exist_ok=True)
            probe.write_bytes(b"clipforge-ok")
            rw_ok = probe.read_bytes() == b"clipforge-ok"
            probe.unlink(missing_ok=True)
            rw_detail = "Workspace read/write verified"
        except OSError as exc:
            rw_detail = f"Permission/IO error: {exc}"
        checks.append({"name": "Storage Read/Write Permissions", "status": "pass" if rw_ok else "fail", "detail": rw_detail})

        # 5. Dependencies check
        missing_deps = [d["name"] for d in deps_info["dependencies"] if d["status"] == "missing"]
        checks.append(
            {
                "name": "Required Dependencies",
                "status": "pass" if not missing_deps else "warn",
                "detail": "All core dependencies found" if not missing_deps else f"Missing: {', '.join(missing_deps)}",
            }
        )
        # 6. Thermal & Memory bottlenecks
        r = hw_snap["readings"]
        throt = r.get("gpu_thermal_throttling")
        v_pct = r.get("vram_pct")
        b_notes: list[str] = []
        if throt:
            b_notes.append("GPU thermal throttling active")
        if v_pct is not None and v_pct >= 88.0:
            b_notes.append(f"High VRAM utilization ({v_pct:.0f}%)")
        checks.append(
            {
                "name": "Thermal & Memory Bottlenecks",
                "status": "warn" if b_notes else "pass",
                "detail": "; ".join(b_notes) if b_notes else "No active thermal throttling or memory bottleneck detected",
            }
        )

        report = {
            "timestamp": time.time(),
            "checks": checks,
            "passed": sum(1 for c in checks if c["status"] == "pass"),
            "warnings": sum(1 for c in checks if c["status"] == "warn"),
            "failed": sum(1 for c in checks if c["status"] == "fail"),
            "ollama_loaded_models": len(ollama.get("models") or []),
        }
        with self._lock:
            self._last_diag_report = report
        self.log_event("info", "diagnostic", f"Diagnostics completed: {report['passed']} pass, {report['warnings']} warn, {report['failed']} fail")
        return report

    def export_diagnostics(self, fmt: str = "json", *, range_key: str = "1h") -> tuple[str, str, str]:
        """Return `(content_str, media_type, filename)` strictly sanitized of personal paths, tokens, and prompts."""
        f = (fmt or "json").lower()
        snap = self.get_full_snapshot(range_key=range_key, include_compatibility=True)
        safe = sanitize_diagnostic_obj(
            {
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "privacy_notice": "Personal user paths, auth tokens, API keys, and generation prompts have been redacted.",
                "specs": snap["specs"],
                "readings": snap["readings"],
                "health": snap["health"],
                "backends": snap["backends"],
                "dependencies": snap["dependencies"],
                "statistics": snap["statistics"],
                "last_diagnostics": snap["last_diagnostics"],
                "events": snap["events"][:100],
            }
        )

        if f == "csv":
            hist = snap["history_window"]
            series = hist.get("series") or {}
            ts_list = series.get("timestamps") or []
            cols = [
                "timestamp",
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
            ]
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(cols)
            for i in range(len(ts_list)):
                row = [ts_list[i]] + [
                    (series.get(c)[i] if i < len(series.get(c) or []) else "") for c in cols[1:]
                ]
                w.writerow(["" if x is None else x for x in row])
            return buf.getvalue(), "text/csv", "clipforge_resource_history.csv"

        if f == "txt":
            sp = safe["specs"]
            rd = safe["readings"]
            lines = [
                "=== ClipForge Resource Manager Diagnostic Report (Sanitized) ===",
                f"Generated: {safe['generated_at']}",
                f"Platform:  {sp.get('platform')}",
                f"GPU:       {sp.get('gpu_name')} [{sp.get('gpu_vendor') or 'N/A'} · {sp.get('gpu_provider')}] Driver: {sp.get('gpu_driver') or 'N/A'}",
                f"CPU:       {sp.get('cpu_name')} ({sp.get('cpu_threads')} threads)",
                f"RAM:       {rd.get('ram_used_gb')} / {rd.get('ram_total_gb')} GB ({rd.get('ram_pct')}%)",
                f"Health:    {safe['health'].get('status')}",
                "",
                "--- Acceleration Backends ---",
            ]
            for b in safe.get("backends") or []:
                lines.append(f"  - {b['name']}: {b['status']} {b.get('detail', '')}".rstrip())
            lines.append("")
            lines.append("--- Dependencies ---")
            for d in safe.get("dependencies") or []:
                lines.append(f"  - {d['name']}: [{d['status']}] {d.get('version', '')} ({d.get('detail', '')})")
            lines.append("")
            lines.append("--- Recent System Events ---")
            for ev in (safe.get("events") or [])[:40]:
                t_str = time.strftime("%H:%M:%S", time.localtime(float(ev.get("timestamp") or 0)))
                lines.append(f"  [{t_str}] [{ev.get('level', 'info').upper()}] {ev.get('message', '')}")
            return "\n".join(lines) + "\n", "text/plain", "clipforge_diagnostics.txt"

        return json.dumps(safe, indent=2), "application/json", "clipforge_diagnostics.json"

    # ------------------------------------------------------------------
    # Unified Resource Manager Snapshot (Single Shared Telemetry Endpoint)
    # ------------------------------------------------------------------
    def get_full_snapshot(
        self,
        *,
        range_key: str = "60s",
        include_compatibility: bool = True,
        start_ts: float | None = None,
        end_ts: float | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._ensure_events_loaded()
        hw_snap = self._hw.get_snapshot(include_compatibility=include_compatibility)
        detailed = self._hw.get_detailed_hardware_state()
        comfy = self._probe_comfyui()
        ollama = self._probe_ollama_ps()
        models_state = self.build_models_state(comfy_info=comfy, ollama_info=ollama)
        procs_state = self.build_processes_state(comfy_info=comfy)
        deps_info = self._probe_backends_and_dependencies()
        health = self.evaluate_health(hw_snap=hw_snap, models_state=models_state, comfy_info=comfy)
        if job_id:
            try:
                from .generator import job_manager as _jm

                jobj = _jm.get(job_id)
                if jobj is not None:
                    start_ts = float(jobj.created_at) - 5.0
                    end_ts = float(getattr(jobj, "updated_at", time.time())) + 5.0
            except Exception:
                pass
        hist_win = self._hw.get_history_for_range(range_key, start_ts=start_ts, end_ts=end_ts)
        stats = self._hw.get_session_statistics()
        folders = self._build_storage_folders()

        # Enrich network section with ClipForge download speed + backend latency
        try:
            from .download_center import download_center

            dl_mbps = float(download_center.get_summary().get("speed_mbps") or 0.0)
        except Exception:
            dl_mbps = 0.0
        detailed["network"]["clipforge_download_mbps"] = round(dl_mbps, 2)
        detailed["network"]["backend_latency_ms"] = comfy.get("latency_ms")
        detailed["storage"]["folders"] = folders

        # AI Generation Summary for Overview tab
        r = hw_snap["readings"]
        s = hw_snap["specs"]
        vram_tot = r.get("vram_total_gb")
        vram_used = r.get("vram_used_gb")
        avail_gen_gb = round(max(0.0, float(vram_tot) - float(vram_used)), 2) if (vram_tot is not None and vram_used is not None) else None
        active_backend = next((b["name"] for b in deps_info["backends"] if b["status"] == "Available" and b["id"] in ("cuda", "rocm", "mps", "intel_xpu", "directml")), "CPU Fallback")
        last_job_speed = None
        if hw_snap["benchmarks"]["job_runs"]:
            j0 = hw_snap["benchmarks"]["job_runs"][0]
            last_job_speed = f"{j0.get('duration_sec')}s ({j0.get('model_id')})"

        ai_summary = {
            "loaded_models": models_state["loaded_count"],
            "active_jobs": procs_state["active_jobs"],
            "queued_jobs": procs_state["queued_jobs"],
            "active_backend": active_backend,
            "selected_gpu": s["gpu_name"],
            "total_model_vram_gb": round(models_state["attributed_model_vram_mb"] / 1024.0, 2),
            "available_gen_vram_gb": avail_gen_gb,
            "last_gen_speed": last_job_speed,
            "profile": hw_snap["settings"]["profile"],
            "comfyui_online": bool(comfy.get("online")),
            "comfyui_latency_ms": comfy.get("latency_ms"),
        }

        sample_age = round(max(0.0, time.time() - float(r.get("timestamp") or 0.0)), 1) if r.get("timestamp") else None
        stale = bool(sample_age is not None and sample_age > max(12.0, (self._hw.monitoring.refresh_ms / 1000.0) * 5.0) and not self._hw.monitoring.paused)

        return {
            **hw_snap,
            "detailed_hardware": detailed,
            "ai_summary": ai_summary,
            "health": health,
            "models_state": models_state,
            "processes_state": procs_state,
            "backends": deps_info["backends"],
            "dependencies": deps_info["dependencies"],
            "history_window": hist_win,
            "statistics": stats,
            "events": self.get_events(80),
            "last_diagnostics": self._last_diag_report,
            "telemetry_status": {
                "active": bool(self._hw.monitoring.enabled and not self._hw.monitoring.paused),
                "paused": bool(self._hw.monitoring.paused),
                "stale": stale,
                "sample_age_sec": sample_age,
                "refresh_ms": int(self._hw.monitoring.refresh_ms),
            },
        }


resource_manager = ResourceManager(hardware_monitor)
