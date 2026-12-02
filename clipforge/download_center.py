"""Unified ClipForge Download & Installation Manager.

Provides a persistent, priority-ordered, concurrency-limited, speed-throttled
download pipeline with separate downloading/extracting/verifying/installing
stages, file integrity verification, automatic companion dependency queuing,
disk-space monitoring, custom destination support, auto-retry on disconnect,
expandable per-task logs, completed history, desktop notifications, and a safe
cancelable post-completion PC shutdown option.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ARCHIVE_EXTS = (".zip", ".tar.gz", ".tgz")
_TRANSIENT_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}
_MAX_LOGS_PER_TASK = 120
_MAX_HISTORY_ITEMS = 200
_SHUTDOWN_GRACE_SEC = 60.0

ACTIVE_STATUSES = frozenset({"downloading", "extracting", "verifying", "installing"})
LIVE_STATUSES = frozenset({"queued", "downloading", "extracting", "verifying", "installing", "retrying"})
TERMINAL_STATUSES = frozenset({"completed", "canceled", "failed"})


def _is_network_exception(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (
            FileNotFoundError,
            PermissionError,
            IsADirectoryError,
            NotADirectoryError,
            FileExistsError,
        ),
    ):
        return False
    return isinstance(
        exc,
        (
            httpx.TransportError,
            httpx.TimeoutException,
            ConnectionError,
            TimeoutError,
        ),
    )


def _drive_anchor_exists(path_str: str) -> bool:
    if not path_str:
        return False
    try:
        p = Path(path_str).expanduser()
        anchor = p.anchor
        return Path(anchor).exists() if anchor else True
    except OSError:
        return False


def _extract_hf_sha256(source: httpx.Response | httpx.Headers) -> str | None:
    """Extract an authoritative 64-char SHA-256 hex digest from HuggingFace responses.

    HuggingFace Xet CDN (`xet-bridge` / `xethub.hf.co`) returns a 64-char Xet Merkle
    hash in the final 200 response's `ETag` (which is NOT SHA-256), while the real LFS
    SHA-256 is in `X-Linked-Etag` on the initial 302 redirect response (`resp.history`).
    """
    def _clean(val: str | None) -> str:
        raw = str(val or "").strip().strip('"').strip("'")
        if raw.startswith("W/"):
            raw = raw[2:].strip().strip('"')
        return raw

    if isinstance(source, httpx.Response):
        chain = list(source.history) + [source]
        xet_hashes: set[str] = set()
        for hop in chain:
            xh = _clean(hop.headers.get("x-xet-hash"))
            if _HEX64_RE.match(xh):
                xet_hashes.add(xh.lower())
            le = _clean(hop.headers.get("x-linked-etag"))
            if _HEX64_RE.match(le):
                return le.lower()
        for hop in chain:
            url_low = str(getattr(hop, "url", "")).lower()
            if "xet-bridge" in url_low or "xethub" in url_low or hop.headers.get("x-xet-hash"):
                continue
            et = _clean(hop.headers.get("etag"))
            if _HEX64_RE.match(et) and et.lower() not in xet_hashes:
                return et.lower()
        return None

    # Fallback when raw Headers mapping is passed directly
    xh = _clean(source.get("x-xet-hash"))
    le = _clean(source.get("x-linked-etag"))
    if _HEX64_RE.match(le):
        return le.lower()
    if xh:
        return None
    et = _clean(source.get("etag"))
    if _HEX64_RE.match(et):
        return et.lower()
    return None


def _is_archive_name(filename: str) -> bool:
    low = (filename or "").lower()
    return any(low.endswith(ext) for ext in _ARCHIVE_EXTS)


def _subprocess_no_window_kwargs() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def send_desktop_notification(title: str, message: str) -> None:
    """Fire-and-forget native OS desktop notification (Windows/Linux/macOS); never raises."""
    safe_title = (title or "ClipForge").replace("\r", " ").replace("\n", " ").strip()[:120]
    safe_msg = (message or "").replace("\r", " ").replace("\n", " ").strip()[:240]

    def _run() -> None:
        try:
            if sys.platform == "win32":
                # PowerShell WinRT Toast with clean XML escaping
                xml_t = safe_title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
                xml_m = safe_msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
                ps_script = (
                    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
                    "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null; "
                    f"$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
                    f"$xml.LoadXml('<toast><visual><binding template=\"ToastText02\"><text id=\"1\">{xml_t}</text><text id=\"2\">{xml_m}</text></binding></visual></toast>'); "
                    "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
                    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('ClipForge').Show($toast)"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
                    capture_output=True,
                    timeout=8,
                    check=False,
                    **_subprocess_no_window_kwargs(),
                )
            elif sys.platform == "darwin":
                esc_t = safe_title.replace("\\", "\\\\").replace('"', '\\"')
                esc_m = safe_msg.replace("\\", "\\\\").replace('"', '\\"')
                subprocess.run(
                    ["osascript", "-e", f'display notification "{esc_m}" with title "{esc_t}"'],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            else:
                if shutil.which("notify-send"):
                    subprocess.run(
                        ["notify-send", "-a", "ClipForge", safe_title, safe_msg],
                        capture_output=True,
                        timeout=5,
                        check=False,
                    )
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def trigger_os_shutdown() -> bool:
    """Invoke OS shutdown command safely; returns True if command was launched."""
    try:
        if sys.platform == "win32":
            subprocess.Popen(
                ["shutdown", "/s", "/t", "0"],
                **_subprocess_no_window_kwargs(),
            )
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["osascript", "-e", 'tell app "System Events" to shut down'])
            return True
        if shutil.which("systemctl"):
            subprocess.Popen(["systemctl", "poweroff"])
            return True
        if shutil.which("shutdown"):
            subprocess.Popen(["shutdown", "-h", "now"])
            return True
    except Exception:
        return False
    return False


def open_folder_in_explorer(folder_path: str | Path) -> bool:
    """Open a local directory in the OS file manager."""
    p = Path(folder_path).expanduser().resolve()
    target = p if p.is_dir() else p.parent
    if not target.exists():
        return False
    try:
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
            return True
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(target)])
            return True
    except Exception:
        return False
    return False


class TokenBucketLimiter:
    """Thread-safe global bandwidth rate limiter shared across all active downloads."""

    def __init__(self, limit_mbps: float = 0.0) -> None:
        self._lock = threading.Lock()
        self._limit_bps: float = max(0.0, float(limit_mbps)) * 1024.0 * 1024.0
        self._tokens: float = self._limit_bps
        self._last_ts: float = time.perf_counter()

    def set_limit_mbps(self, limit_mbps: float) -> None:
        with self._lock:
            self._limit_bps = max(0.0, float(limit_mbps)) * 1024.0 * 1024.0
            self._tokens = min(self._tokens, self._limit_bps) if self._limit_bps > 0 else 0.0
            self._last_ts = time.perf_counter()

    def get_limit_mbps(self) -> float:
        with self._lock:
            return self._limit_bps / (1024.0 * 1024.0)

    def consume(self, num_bytes: int, stop_check: Callable[[], bool] | None = None) -> None:
        """Sleep smoothly if global rate exceeds limit_mbps; aborts early if stop_check() returns True."""
        if num_bytes <= 0:
            return
        while True:
            if stop_check and stop_check():
                return
            with self._lock:
                rate = self._limit_bps
                if rate <= 0.0:
                    return
                now = time.perf_counter()
                elapsed = max(0.0, now - self._last_ts)
                self._last_ts = now
                burst = max(rate * 0.5, 256.0 * 1024.0)
                self._tokens = min(burst, self._tokens + elapsed * rate)
                if self._tokens >= num_bytes:
                    self._tokens -= num_bytes
                    return
                deficit = num_bytes - self._tokens
                wait_sec = min(0.12, deficit / rate)
            time.sleep(max(0.005, wait_sec))


def verify_downloaded_file(
    file_path: Path,
    *,
    expected_size: int = 0,
    expected_sha256: str | None = None,
    logical_name: str | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
    stop_check: Callable[[], bool] | None = None,
) -> tuple[bool, str, str, str | None]:
    """Validate file size, magic headers/structure, and optional SHA-256 digest.

    Returns `(ok, algo, detail_or_error, computed_sha256)`.
    """
    if not file_path.exists() or not file_path.is_file():
        return False, "none", f"File missing on disk: {file_path.name}", None

    actual_size = file_path.stat().st_size
    if actual_size <= 0:
        return False, "size", f"Downloaded file is empty (0 bytes): {file_path.name}", None

    if expected_size > 0 and actual_size != expected_size:
        return (
            False,
            "size",
            f"Size mismatch for {file_path.name}: got {actual_size} bytes, expected {expected_size} bytes.",
            None,
        )

    name_for_ext = (logical_name or file_path.name).lower()
    if name_for_ext.endswith(".part"):
        name_for_ext = name_for_ext[:-5]

    # 1. Reject HTML error pages masquerading as binary model weights
    try:
        with open(file_path, "rb") as fh:
            head = fh.read(256)
    except OSError as exc:
        return False, "io", f"Unable to read {file_path.name}: {exc}", None

    head_l = head.lstrip().lower()
    if head_l.startswith((b"<!doctype html", b"<html", b"<?xml")):
        return False, "format", f"Downloaded payload for {file_path.name} is an HTML/XML error page, not a valid model file.", None

    # 2. Format-specific structural validation
    if name_for_ext.endswith(".safetensors"):
        if len(head) < 8:
            return False, "format", f"Invalid .safetensors header (too short): {file_path.name}", None
        hdr_len = struct.unpack("<Q", head[:8])[0]
        if hdr_len == 0 or hdr_len > 100 * 1024 * 1024 or (8 + hdr_len) > actual_size:
            return False, "format", f"Corrupted .safetensors header length ({hdr_len}) in {file_path.name}", None
        try:
            with open(file_path, "rb") as fh:
                fh.seek(8)
                hdr_bytes = fh.read(min(hdr_len, 4 * 1024 * 1024))
                if hdr_len <= 4 * 1024 * 1024:
                    parsed_hdr = json.loads(hdr_bytes.decode("utf-8"))
                    if not isinstance(parsed_hdr, dict):
                        return False, "format", f"Invalid .safetensors JSON metadata in {file_path.name}", None
        except Exception as exc:
            return False, "format", f"Corrupted .safetensors metadata in {file_path.name}: {exc}", None
    elif name_for_ext.endswith(".gguf"):
        if head[:4] != b"GGUF":
            return False, "format", f"Invalid .gguf magic bytes in {file_path.name} (expected 'GGUF').", None
    elif name_for_ext.endswith(".zip"):
        try:
            with zipfile.ZipFile(file_path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    return False, "format", f"Corrupted ZIP entry '{bad}' in {file_path.name}", None
        except Exception as exc:
            return False, "format", f"Invalid ZIP archive {file_path.name}: {exc}", None
    elif name_for_ext.endswith((".tar.gz", ".tgz")):
        try:
            with tarfile.open(file_path, "r:gz") as tf:
                _ = tf.getmembers()
        except Exception as exc:
            return False, "format", f"Invalid tar.gz archive {file_path.name}: {exc}", None

    if progress_cb:
        progress_cb(35.0 if expected_sha256 else 100.0, f"Format & size verified ({file_path.name})")

    # 3. Cryptographic SHA-256 verification when an authoritative digest is provided
    clean_expected = (expected_sha256 or "").strip().lower()
    if clean_expected and _HEX64_RE.match(clean_expected):
        h = hashlib.sha256()
        hashed = 0
        chunk_sz = 4 * 1024 * 1024
        with open(file_path, "rb") as fh:
            while True:
                if stop_check and stop_check():
                    return False, "sha256", "Verification canceled.", None
                buf = fh.read(chunk_sz)
                if not buf:
                    break
                h.update(buf)
                hashed += len(buf)
                if progress_cb and actual_size > 0:
                    pct = 35.0 + 65.0 * (hashed / actual_size)
                    progress_cb(min(100.0, round(pct, 1)), f"Verifying SHA-256 ({pct:.0f}%)")
        digest = h.hexdigest().lower()
        if digest != clean_expected:
            return (
                False,
                "sha256",
                f"SHA-256 mismatch for {file_path.name}: expected {clean_expected[:12]}…, got {digest[:12]}…",
                digest,
            )
        return True, "sha256", f"SHA-256 verified ({digest[:12]}…)", digest

    return True, "format+size", f"Format & size verified ({actual_size} bytes)", None


def extract_archive_safe(
    archive_path: Path,
    dest_dir: Path,
    *,
    archive_name: str | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
    stop_check: Callable[[], bool] | None = None,
) -> list[Path]:
    """Safely extract .zip or .tar.gz archives into dest_dir with strict Zip-Slip protection."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    raw_name = (archive_name or archive_path.name).lower()
    low = raw_name[:-5] if raw_name.endswith(".part") else raw_name

    if low.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            total = max(1, len(infos))
            for idx, info in enumerate(infos, start=1):
                if stop_check and stop_check():
                    raise InterruptedError("Extraction paused/canceled.")
                rel = PurePosixPath(info.filename.replace("\\", "/"))
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"Unsafe archive entry path blocked: {info.filename}")
                out_path = (dest_root / Path(*rel.parts)).resolve()
                out_path.relative_to(dest_root)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, open(out_path, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                extracted.append(out_path)
                if progress_cb:
                    progress_cb(round((idx / total) * 100.0, 1), f"Extracting {out_path.name} ({idx}/{total})")
    elif low.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive_path, "r:gz") as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            total = max(1, len(members))
            for idx, m in enumerate(members, start=1):
                if stop_check and stop_check():
                    raise InterruptedError("Extraction paused/canceled.")
                rel = PurePosixPath(m.name.replace("\\", "/"))
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"Unsafe tar entry path blocked: {m.name}")
                out_path = (dest_root / Path(*rel.parts)).resolve()
                out_path.relative_to(dest_root)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is not None:
                    with src, open(out_path, "wb") as dst:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
                    extracted.append(out_path)
                if progress_cb:
                    progress_cb(round((idx / total) * 100.0, 1), f"Extracting {out_path.name} ({idx}/{total})")
    return extracted


@dataclass
class DownloadSettings:
    speed_limit_mbps: float = 0.0  # 0.0 = unlimited
    max_concurrent: int = 2        # 1..4
    custom_destination: str = ""   # empty = default COMFYUI_DIR
    auto_install_dependencies: bool = True
    desktop_notifications: bool = True
    auto_retry_on_disconnect: bool = True
    auto_resume_on_startup: bool = True
    verify_integrity: bool = True
    disk_warning_gb: float = 5.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "speed_limit_mbps": round(max(0.0, float(self.speed_limit_mbps)), 2),
            "max_concurrent": max(1, min(4, int(self.max_concurrent))),
            "custom_destination": str(self.custom_destination or "").strip(),
            "auto_install_dependencies": bool(self.auto_install_dependencies),
            "desktop_notifications": bool(self.desktop_notifications),
            "auto_retry_on_disconnect": bool(self.auto_retry_on_disconnect),
            "auto_resume_on_startup": bool(self.auto_resume_on_startup),
            "verify_integrity": bool(self.verify_integrity),
            "disk_warning_gb": round(max(0.5, float(self.disk_warning_gb)), 1),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DownloadSettings:
        s = cls()
        if not isinstance(raw, dict):
            return s
        if "speed_limit_mbps" in raw:
            try:
                s.speed_limit_mbps = max(0.0, float(raw["speed_limit_mbps"]))
            except (TypeError, ValueError):
                pass
        if "max_concurrent" in raw:
            try:
                s.max_concurrent = max(1, min(4, int(raw["max_concurrent"])))
            except (TypeError, ValueError):
                pass
        if "custom_destination" in raw:
            s.custom_destination = str(raw["custom_destination"] or "").strip()
        for bkey in (
            "auto_install_dependencies",
            "desktop_notifications",
            "auto_retry_on_disconnect",
            "auto_resume_on_startup",
            "verify_integrity",
        ):
            if bkey in raw:
                setattr(s, bkey, bool(raw[bkey]))
        if "disk_warning_gb" in raw:
            try:
                s.disk_warning_gb = max(0.5, min(500.0, float(raw["disk_warning_gb"])))
            except (TypeError, ValueError):
                pass
        return s


@dataclass
class DownloadTask:
    id: str
    kind: str  # "model" | "civitai" | "ollama" | "dependency"
    name: str
    subtitle: str = ""
    priority: int = 100
    status: str = "queued"  # queued | downloading | extracting | verifying | installing | paused | retrying | completed | canceled | failed
    stage: str = "queued"   # queued | downloading | extracting | verifying | installing | done
    stage_pct: float = 0.0
    stage_detail: str = ""
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_mbps: float = 0.0
    file_index: int = 0
    total_files: int = 0
    current_file: str = ""
    destination_dir: str = ""
    dest_paths: list[str] = field(default_factory=list)
    verified: bool = False
    checksum_algo: str = ""
    checksum_value: str | None = None
    retry_count: int = 0
    max_retries: int = 8
    next_retry_at: float | None = None
    dependency_for: str | None = None
    error: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    logs: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    updated_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    pause_event: threading.Event = field(default_factory=threading.Event, repr=False)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    delete_partial_on_cancel: bool = field(default=True, repr=False)
    worker_active: bool = field(default=False, repr=False)

    def add_log(self, message: str, level: str = "info", stage: str | None = None) -> None:
        self.logs.append(
            {
                "ts": round(time.time(), 2),
                "level": level,
                "stage": stage or self.stage,
                "message": str(message)[:400],
            }
        )
        if len(self.logs) > _MAX_LOGS_PER_TASK:
            del self.logs[: len(self.logs) - _MAX_LOGS_PER_TASK]
        self.updated_at = time.time()

    def to_persist_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "subtitle": self.subtitle,
            "priority": self.priority,
            "status": self.status,
            "stage": self.stage,
            "stage_pct": self.stage_pct,
            "stage_detail": self.stage_detail,
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "file_index": self.file_index,
            "total_files": self.total_files,
            "current_file": self.current_file,
            "destination_dir": self.destination_dir,
            "dest_paths": list(self.dest_paths),
            "verified": self.verified,
            "checksum_algo": self.checksum_algo,
            "checksum_value": self.checksum_value,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "dependency_for": self.dependency_for,
            "error": self.error,
            "payload": dict(self.payload),
            "logs": list(self.logs[-60:]),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
        }

    @classmethod
    def from_persist_dict(cls, raw: dict[str, Any]) -> DownloadTask:
        return cls(
            id=str(raw.get("id") or ""),
            kind=str(raw.get("kind") or "model"),
            name=str(raw.get("name") or raw.get("id") or "Download"),
            subtitle=str(raw.get("subtitle") or ""),
            priority=int(raw.get("priority") or 100),
            status=str(raw.get("status") or "paused"),
            stage=str(raw.get("stage") or "queued"),
            stage_pct=float(raw.get("stage_pct") or 0.0),
            stage_detail=str(raw.get("stage_detail") or ""),
            downloaded_bytes=max(0, int(raw.get("downloaded_bytes") or 0)),
            total_bytes=max(0, int(raw.get("total_bytes") or 0)),
            file_index=int(raw.get("file_index") or 0),
            total_files=int(raw.get("total_files") or 0),
            current_file=str(raw.get("current_file") or ""),
            destination_dir=str(raw.get("destination_dir") or ""),
            dest_paths=list(raw.get("dest_paths") or []),
            verified=bool(raw.get("verified")),
            checksum_algo=str(raw.get("checksum_algo") or ""),
            checksum_value=raw.get("checksum_value"),
            retry_count=int(raw.get("retry_count") or 0),
            max_retries=int(raw.get("max_retries") or 8),
            dependency_for=raw.get("dependency_for"),
            error=raw.get("error"),
            payload=dict(raw.get("payload") or {}),
            logs=list(raw.get("logs") or []),
            created_at=float(raw.get("created_at") or time.time()),
            started_at=raw.get("started_at"),
            updated_at=float(raw.get("updated_at") or time.time()),
            finished_at=raw.get("finished_at"),
        )


class DownloadCenter:
    """Central queue, scheduler, persistence, verification, and telemetry orchestrator."""

    def __init__(
        self,
        *,
        workspace_dir: Path | None = None,
        default_comfy_dir: Path | None = None,
        shutdown_executor: Callable[[], bool] | None = None,
        notifier: Callable[[str, str], None] | None = None,
    ) -> None:
        from .generator import COMFYUI_DIR

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._file_locks: dict[str, threading.Lock] = {}
        self.workspace_dir: Path = workspace_dir or (Path.cwd() / "workspace")
        self.default_comfy_dir: Path = default_comfy_dir or COMFYUI_DIR
        self._shutdown_executor = shutdown_executor or trigger_os_shutdown
        self._notifier = notifier or send_desktop_notification

        self.settings = DownloadSettings()
        self.limiter = TokenBucketLimiter(self.settings.speed_limit_mbps)
        self._tasks: dict[str, DownloadTask] = {}
        self._history: list[dict[str, Any]] = []
        self._priority_counter: int = 100
        self._last_persist_ts: float = 0.0

        # Session-only shutdown controller (NEVER persisted across restarts)
        self._shutdown_when_done: bool = False
        self._shutdown_armed_at: float | None = None
        self._shutdown_deadline: float | None = None
        self._shutdown_triggered: bool = False
        self._session_completed_count: int = 0

        self._stop_scheduler = False
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="clipforge-download-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    # ------------------------------------------------------------------
    # Paths & ComfyUI Integration
    # ------------------------------------------------------------------
    @property
    def state_file(self) -> Path:
        return self.workspace_dir / "downloads_state.json"

    @property
    def extra_model_paths_file(self) -> Path:
        return self.workspace_dir / "clipforge_extra_model_paths.yaml"

    def get_effective_root_dir(self) -> Path:
        with self._lock:
            custom = self.settings.custom_destination.strip()
        if custom:
            return Path(custom).expanduser()
        return self.default_comfy_dir

    def get_custom_destination(self) -> Path | None:
        with self._lock:
            custom = self.settings.custom_destination.strip()
        return Path(custom).expanduser() if custom else None

    def sync_extra_model_paths_yaml(self) -> Path | None:
        """Write ComfyUI extra_model_paths.yaml when a custom destination is active; remove if default."""
        custom = self.get_custom_destination()
        yaml_path = self.extra_model_paths_file
        if custom is None:
            try:
                if yaml_path.exists():
                    yaml_path.unlink()
            except OSError:
                pass
            return None
        models_root = (custom / "models").resolve()
        models_root.mkdir(parents=True, exist_ok=True)
        yaml_path.parent.mkdir(parents=True, exist_ok=True)
        base_str = models_root.as_posix()
        content = (
            "# Auto-generated by ClipForge Download Manager (custom destination)\n"
            "clipforge_custom:\n"
            f"  base_path: {base_str}\n"
            "  checkpoints: checkpoints\n"
            "  diffusion_models: diffusion_models\n"
            "  unet: diffusion_models\n"
            "  text_encoders: text_encoders\n"
            "  clip: text_encoders\n"
            "  vae: vae\n"
            "  loras: loras\n"
            "  upscale_models: upscale_models\n"
            "  embeddings: embeddings\n"
            "  audio_encoders: audio_encoders\n"
            "  frame_interpolation: frame_interpolation\n"
        )
        yaml_path.write_text(content, encoding="utf-8")
        return yaml_path

    def configure_workspace(self, workspace_dir: Path, default_comfy_dir: Path | None = None) -> None:
        with self._lock:
            self.workspace_dir = workspace_dir
            if default_comfy_dir is not None:
                self.default_comfy_dir = default_comfy_dir

    # ------------------------------------------------------------------
    # Persistence (Atomic JSON)
    # ------------------------------------------------------------------
    def _persist_locked(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_persist_ts) < 1.5:
            return
        self._last_persist_ts = now
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "version": 1,
                "saved_at": time.time(),
                "settings": self.settings.to_dict(),
                "priority_counter": self._priority_counter,
                "tasks": [t.to_persist_dict() for t in self._tasks.values()],
                "history": list(self._history[:_MAX_HISTORY_ITEMS]),
            }
            tmp = self.state_file.with_name(f"{self.state_file.name}.{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(self.state_file)
        except Exception:
            pass

    def persist_now(self) -> None:
        with self._lock:
            self._persist_locked(force=True)

    def restore_from_disk(self) -> int:
        """Restore settings, persistent queue, and completed history after an app restart."""
        if not self.state_file.exists():
            return 0
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return 0
        except Exception:
            return 0

        restored_tasks = 0
        with self._cond:
            self.settings = DownloadSettings.from_dict(raw.get("settings") or {})
            self.limiter.set_limit_mbps(self.settings.speed_limit_mbps)
            self._priority_counter = max(100, int(raw.get("priority_counter") or 100))
            self._history = [h for h in (raw.get("history") or []) if isinstance(h, dict)][:_MAX_HISTORY_ITEMS]

            # Never carry over PC shutdown toggle across restarts
            self._shutdown_when_done = False
            self._shutdown_deadline = None
            self._shutdown_armed_at = None

            for t_raw in raw.get("tasks") or []:
                if not isinstance(t_raw, dict) or not t_raw.get("id"):
                    continue
                task = DownloadTask.from_persist_dict(t_raw)
                # Auto-heal stale destination paths on missing Windows drives (e.g. old E:\ComfyUI default)
                if task.kind in ("model", "dependency", "civitai") and task.destination_dir and not _drive_anchor_exists(task.destination_dir):
                    eff = self.get_effective_root_dir()
                    task.destination_dir = str(eff)
                    if task.kind == "civitai" and task.payload.get("target_subdir") and task.payload.get("filename"):
                        tdir = (eff / "models" / task.payload["target_subdir"]).resolve()
                        task.destination_dir = str(tdir)
                        task.dest_paths = [str(tdir / task.payload["filename"])]
                if task.status in LIVE_STATUSES:
                    if self.settings.auto_resume_on_startup:
                        task.status = "queued"
                        task.stage = "queued"
                        task.stage_detail = "Restored after restart — queued to resume"
                        task.speed_mbps = 0.0
                        task.next_retry_at = None
                        task.add_log("Restored unfinished download after restart; queued to auto-resume.", "info", "queued")
                    else:
                        task.status = "paused"
                        task.stage = "queued"
                        task.stage_detail = "Restored paused after restart"
                        task.speed_mbps = 0.0
                        task.add_log("Restored download in paused state after restart.", "info", "queued")
                self._tasks[task.id] = task
                restored_tasks += 1

            self._persist_locked(force=True)
            self._cond.notify_all()

        self.sync_extra_model_paths_yaml()
        return restored_tasks

    def _get_file_lock(self, key: str) -> threading.Lock:
        with self._lock:
            lk = self._file_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._file_locks[key] = lk
            return lk

    # ------------------------------------------------------------------
    # Settings, Disk Info & Shutdown Controller
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return self.settings.to_dict()

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._cond:
            if "speed_limit_mbps" in patch and patch["speed_limit_mbps"] is not None:
                val = float(patch["speed_limit_mbps"])
                if val < 0:
                    raise ValueError("speed_limit_mbps must be >= 0 (0 = unlimited).")
                self.settings.speed_limit_mbps = round(val, 2)
                self.limiter.set_limit_mbps(self.settings.speed_limit_mbps)

            if "max_concurrent" in patch and patch["max_concurrent"] is not None:
                mc = int(patch["max_concurrent"])
                if mc < 1 or mc > 4:
                    raise ValueError("max_concurrent must be between 1 and 4.")
                self.settings.max_concurrent = mc

            if "custom_destination" in patch and patch["custom_destination"] is not None:
                raw_dest = str(patch["custom_destination"]).strip()
                if raw_dest:
                    p = Path(raw_dest).expanduser().resolve()
                    p.mkdir(parents=True, exist_ok=True)
                    self.settings.custom_destination = str(p)
                else:
                    self.settings.custom_destination = ""

            for bkey in (
                "auto_install_dependencies",
                "desktop_notifications",
                "auto_retry_on_disconnect",
                "auto_resume_on_startup",
                "verify_integrity",
            ):
                if bkey in patch and patch[bkey] is not None:
                    setattr(self.settings, bkey, bool(patch[bkey]))

            if "disk_warning_gb" in patch and patch["disk_warning_gb"] is not None:
                self.settings.disk_warning_gb = max(0.5, min(500.0, float(patch["disk_warning_gb"])))

            self._persist_locked(force=True)
            self._cond.notify_all()
            out = self.settings.to_dict()

        self.sync_extra_model_paths_yaml()
        return out

    def get_disk_info(self) -> dict[str, Any]:
        dest = self.get_effective_root_dir()
        probe = dest
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        free_b = 0
        total_b = 0
        try:
            usage = shutil.disk_usage(probe)
            free_b = int(usage.free)
            total_b = int(usage.total)
        except OSError:
            pass

        with self._lock:
            required_b = sum(
                max(0, t.total_bytes - t.downloaded_bytes)
                for t in self._tasks.values()
                if t.status in LIVE_STATUSES or t.status == "paused"
            )
            warn_margin = int(self.settings.disk_warning_gb * (1024**3))

        insufficient = total_b > 0 and required_b > 0 and free_b < required_b
        low_space = total_b > 0 and (free_b < (required_b + warn_margin) or free_b < warn_margin)
        warning_msg: str | None = None
        if insufficient:
            warning_msg = (
                f"Not enough disk space on {probe}: {free_b / (1024**3):.1f} GB free, "
                f"need {required_b / (1024**3):.1f} GB for queued downloads."
            )
        elif low_space:
            warning_msg = (
                f"Low disk space on {probe}: {free_b / (1024**3):.1f} GB free"
                + (f" ({required_b / (1024**3):.1f} GB queued)." if required_b > 0 else ".")
            )

        return {
            "path": str(dest),
            "free_bytes": free_b,
            "total_bytes": total_b,
            "required_bytes": required_b,
            "low_space": low_space,
            "insufficient_space": insufficient,
            "warning_message": warning_msg,
        }

    def set_shutdown(self, *, enabled: bool | None = None, cancel_countdown: bool = False) -> dict[str, Any]:
        with self._cond:
            if cancel_countdown:
                self._shutdown_when_done = False
                self._shutdown_deadline = None
                self._shutdown_armed_at = None
                self._shutdown_triggered = False
            elif enabled is not None:
                self._shutdown_when_done = bool(enabled)
                if not self._shutdown_when_done:
                    self._shutdown_deadline = None
                    self._shutdown_armed_at = None
                    self._shutdown_triggered = False
            self._cond.notify_all()
            return self._get_shutdown_status_locked()

    def _get_shutdown_status_locked(self) -> dict[str, Any]:
        remaining: float | None = None
        if self._shutdown_deadline is not None:
            remaining = max(0.0, round(self._shutdown_deadline - time.monotonic(), 1))
        return {
            "enabled": self._shutdown_when_done,
            "countdown_active": self._shutdown_deadline is not None,
            "countdown_sec": remaining,
            "triggered": self._shutdown_triggered,
        }

    def _maybe_arm_shutdown_locked(self) -> None:
        if not self._shutdown_when_done or self._shutdown_deadline is not None:
            return
        has_live = any(t.status in LIVE_STATUSES or t.worker_active for t in self._tasks.values())
        has_interrupted = any(t.status in ("failed", "paused", "canceled") for t in self._tasks.values())
        if has_live:
            return
        if has_interrupted:
            # Safety: auto-disarm on failures, pauses, or cancellations so the PC never shuts down unexpectedly
            self._shutdown_when_done = False
            return
        if self._session_completed_count > 0:
            self._shutdown_armed_at = time.monotonic()
            self._shutdown_deadline = self._shutdown_armed_at + _SHUTDOWN_GRACE_SEC
            if self.settings.desktop_notifications:
                self._notifier(
                    "ClipForge — All Downloads Finished",
                    f"PC will shut down in {int(_SHUTDOWN_GRACE_SEC)} seconds. Open ClipForge to cancel.",
                )

    # ------------------------------------------------------------------
    # Enqueue APIs (Models, Dependencies, CivitAI, Ollama)
    # ------------------------------------------------------------------
    def _next_priority_locked(self) -> int:
        self._priority_counter += 10
        return self._priority_counter

    def enqueue_model(
        self,
        model_id: str,
        *,
        dependency_for: str | None = None,
        only_local_rels: list[str] | None = None,
        custom_name: str | None = None,
        priority_front: bool = False,
    ) -> dict[str, Any]:
        from .generator import MODEL_SPECS

        if model_id not in MODEL_SPECS:
            raise ValueError(f"Unknown model '{model_id}'. Valid: {sorted(MODEL_SPECS.keys())}")
        spec = MODEL_SPECS[model_id]
        files = list(spec["files"])
        if only_local_rels is not None:
            allowed = set(only_local_rels)
            files = [f for f in files if f["local_rel"] in allowed]
            if not files:
                raise ValueError("No missing dependency files to download.")

        task_id = model_id if only_local_rels is None else f"dep_{model_id}"
        kind = "model" if only_local_rels is None else "dependency"
        dest_root = self.get_effective_root_dir()
        est_total = int(sum(float(f["size_gb"]) for f in files) * (1024**3))

        with self._cond:
            existing = self._tasks.get(task_id)
            if existing and existing.status in LIVE_STATUSES:
                return self._serialize_task_locked(existing)

            prio = (min((t.priority for t in self._tasks.values()), default=100) - 5) if priority_front else self._next_priority_locked()
            task = DownloadTask(
                id=task_id,
                kind=kind,
                name=custom_name or str(spec.get("display_name") or model_id),
                subtitle=f"Queued ({len(files)} file{'s' if len(files) != 1 else ''})",
                priority=prio,
                status="queued",
                stage="queued",
                stage_detail="Waiting for download slot…",
                total_files=len(files),
                total_bytes=est_total,
                destination_dir=str(dest_root),
                dependency_for=dependency_for,
                payload={
                    "model_id": model_id,
                    "only_local_rels": list(only_local_rels) if only_local_rels is not None else None,
                },
            )
            task.add_log(f"Queued {task.name} ({len(files)} file(s), ~{est_total / (1024**3):.2f} GB) → {dest_root}", "info", "queued")
            self._tasks[task_id] = task
            self._persist_locked(force=True)
            self._cond.notify_all()
            return self._serialize_task_locked(task)

    def enqueue_civitai(
        self,
        *,
        version_id: int | None = None,
        url_or_id: str | None = None,
        download_url: str | None = None,
        filename: str | None = None,
        name: str | None = None,
        model_type: str | None = None,
        base_model: str | None = None,
        target_subdir: str | None = None,
        trained_words: list[str] | None = None,
        size_mb: float = 0.0,
        sha256: str | None = None,
        api_key: str = "",
        triggers_file: Path | None = None,
    ) -> dict[str, Any]:
        from .civitai import (
            _sanitize_model_filename,
            _validate_civitai_download_url,
            classify_civitai_target,
            inspect_civitai_url,
        )

        resolved: dict[str, Any] | None = None
        if url_or_id and (not download_url or not filename):
            resolved = inspect_civitai_url(url_or_id, api_key=api_key)
        elif version_id and (not download_url or not filename):
            resolved = inspect_civitai_url(f"https://civitai.com/api/download/models/{int(version_id)}", api_key=api_key)

        if resolved is not None:
            version_id = resolved["version_id"]
            download_url = resolved["download_url"]
            filename = resolved["filename"]
            name = name or resolved["name"]
            model_type = model_type or resolved["model_type"]
            base_model = base_model or resolved["base_model"]
            target_subdir = target_subdir or resolved["target_subdir"]
            trained_words = trained_words if trained_words is not None else resolved["trained_words"]
            size_mb = size_mb or float(resolved.get("size_mb") or 0.0)
            sha256 = sha256 or resolved.get("sha256")

        if not download_url or not filename:
            raise ValueError("Missing download_url or filename for CivitAI install.")

        safe_url = _validate_civitai_download_url(download_url)
        safe_fn = _sanitize_model_filename(filename)
        classified_sub, _fam, suggested_model = classify_civitai_target(model_type or "Checkpoint", base_model or "", safe_fn)
        subdir = target_subdir or classified_sub
        if subdir not in ("loras", "checkpoints", "diffusion_models", "vae", "embeddings", "upscale_models"):
            raise ValueError(f"Unsupported target folder '{subdir}'.")

        dest_root = self.get_effective_root_dir()
        target_dir = (dest_root / "models" / subdir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        dest_file = (target_dir / safe_fn).resolve()
        dest_file.relative_to(target_dir)

        dl_id = f"civitai_{version_id or safe_fn}"
        total_b = int(max(0.0, float(size_mb)) * 1024 * 1024)

        with self._cond:
            existing = self._tasks.get(dl_id)
            if existing and existing.status in LIVE_STATUSES:
                return self._serialize_task_locked(existing)

            task = DownloadTask(
                id=dl_id,
                kind="civitai",
                name=name or safe_fn,
                subtitle=f"{safe_fn} → {subdir}",
                priority=self._next_priority_locked(),
                status="queued",
                stage="queued",
                stage_detail="Waiting for download slot…",
                total_files=1,
                total_bytes=total_b,
                current_file=safe_fn,
                destination_dir=str(target_dir),
                dest_paths=[str(dest_file)],
                checksum_value=sha256,
                payload={
                    "download_url": safe_url,
                    "filename": safe_fn,
                    "target_subdir": subdir,
                    "model_type": model_type or "Checkpoint",
                    "base_model": base_model or "",
                    "trained_words": list(trained_words or []),
                    "sha256": sha256,
                    "suggested_model": suggested_model,
                    "triggers_file": str(triggers_file) if triggers_file else "",
                },
            )
            task.add_log(f"Queued CivitAI {task.payload['model_type']} '{task.name}' ({safe_fn}) → {target_dir}", "info", "queued")
            self._tasks[dl_id] = task
            auto_deps = self.settings.auto_install_dependencies
            self._persist_locked(force=True)
            self._cond.notify_all()

        # Automatic Dependency Installation: check missing companion text encoders / VAEs for suggested_model
        if auto_deps and suggested_model:
            self._auto_queue_civitai_dependencies(task_id=dl_id, suggested_model=suggested_model)

        with self._lock:
            return self._serialize_task_locked(self._tasks[dl_id])

    def _auto_queue_civitai_dependencies(self, *, task_id: str, suggested_model: str) -> None:
        from .generator import MODEL_SPECS, _resolve_existing_slot_file

        spec = MODEL_SPECS.get(suggested_model)
        if not spec:
            return
        missing_support: list[str] = []
        for f in spec["files"]:
            rel = str(f.get("local_rel") or "")
            if f.get("optional"):
                continue
            # Shared runtime dependencies: text_encoders and vae needed by community checkpoints/LoRAs
            if not (rel.startswith("models/text_encoders/") or rel.startswith("models/vae/")):
                continue
            if _resolve_existing_slot_file(f, self.default_comfy_dir) is None:
                custom = self.get_custom_destination()
                if custom is None or _resolve_existing_slot_file(f, custom) is None:
                    missing_support.append(rel)

        if not missing_support:
            return
        try:
            dep_name = f"Dependencies for {spec.get('display_name', suggested_model)} (Encoders/VAE)"
            self.enqueue_model(
                suggested_model,
                dependency_for=task_id,
                only_local_rels=missing_support,
                custom_name=dep_name,
                priority_front=True,
            )
            with self._lock:
                parent = self._tasks.get(task_id)
                if parent:
                    parent.add_log(
                        f"Auto-queued {len(missing_support)} required companion dependency file(s) ({', '.join(Path(r).name for r in missing_support)}).",
                        "info",
                        "queued",
                    )
                    self._persist_locked(force=True)
        except Exception:
            pass

    def enqueue_ollama(self, model_tag: str, endpoint: str | None = None) -> dict[str, Any]:
        from .director import RECOMMENDED_UNCENSORED_OLLAMA_MODEL, discover_local_llm

        tag = (model_tag or RECOMMENDED_UNCENSORED_OLLAMA_MODEL).strip()
        if not tag or not re.fullmatch(r"[A-Za-z0-9._:/-]{2,120}", tag):
            raise ValueError("Invalid Ollama model tag.")

        disc = discover_local_llm(endpoint=endpoint)
        ollama_root = disc.get("ollama_root") or "http://127.0.0.1:11434"
        try:
            probe = httpx.get(f"{ollama_root}/api/tags", timeout=2.0)
            if probe.status_code != 200:
                raise RuntimeError("Ollama is not reachable.")
        except Exception as exc:
            raise RuntimeError(
                f"Ollama is not reachable at {ollama_root}. Start Ollama first to pull '{tag}'."
            ) from exc

        tid = f"ollama:{tag}"
        with self._cond:
            existing = self._tasks.get(tid)
            if existing and existing.status in LIVE_STATUSES:
                return self._serialize_task_locked(existing)
            task = DownloadTask(
                id=tid,
                kind="ollama",
                name=f"AI Director ({tag})",
                subtitle="Queued Ollama pull",
                priority=self._next_priority_locked(),
                status="queued",
                stage="queued",
                stage_detail="Waiting for download slot…",
                total_files=1,
                current_file=tag,
                destination_dir=ollama_root,
                payload={"model_tag": tag, "ollama_root": ollama_root},
            )
            task.add_log(f"Queued Ollama pull for '{tag}' via {ollama_root}", "info", "queued")
            self._tasks[tid] = task
            self._persist_locked(force=True)
            self._cond.notify_all()
            return self._serialize_task_locked(task)

    # ------------------------------------------------------------------
    # Queue Controls: Pause, Resume, Cancel, Retry, Reorder, Clear
    # ------------------------------------------------------------------
    def pause(self, task_id: str) -> bool:
        with self._cond:
            task = self._tasks.get(task_id)
            if not task or task.status not in LIVE_STATUSES:
                return False
            task.pause_event.set()
            task.status = "paused"
            task.speed_mbps = 0.0
            task.next_retry_at = None
            task.stage_detail = "Paused (.part saved for resume)"
            task.add_log("Paused by user (.part preserved for resume).", "warning")
            self._persist_locked(force=True)
            self._cond.notify_all()
            return True

    def resume(self, task_id: str) -> bool:
        with self._cond:
            task = self._tasks.get(task_id)
            if not task or task.status not in ("paused", "retrying"):
                return False
            task.pause_event.clear()
            task.cancel_event.clear()
            task.status = "queued"
            task.stage = "queued"
            task.error = None
            task.next_retry_at = None
            task.stage_detail = "Resumed — waiting for slot…"
            task.add_log("Resumed by user and moved into queue.", "info", "queued")
            self._persist_locked(force=True)
            self._cond.notify_all()
            return True

    def cancel(self, task_id: str, *, delete_partial: bool = True) -> bool:
        with self._cond:
            task = self._tasks.get(task_id)
            if not task or task.status in ("completed", "canceled"):
                return False
            task.delete_partial_on_cancel = bool(delete_partial)
            task.cancel_event.set()
            task.pause_event.clear()
            was_running = task.worker_active
            task.status = "canceled"
            task.speed_mbps = 0.0
            task.next_retry_at = None
            task.stage_detail = "Canceled"
            task.add_log(
                "Canceled by user" + (" (partial files removed)." if delete_partial else " (.part kept)."),
                "warning",
            )
            if delete_partial and not was_running:
                self._cleanup_task_partials_locked(task)
            self._persist_locked(force=True)
            self._cond.notify_all()
            return True

    def retry(self, task_id: str) -> bool:
        with self._cond:
            task = self._tasks.get(task_id)
            if not task or task.status not in ("failed", "canceled", "paused"):
                return False
            task.pause_event.clear()
            task.cancel_event.clear()
            task.status = "queued"
            task.stage = "queued"
            task.error = None
            task.retry_count = 0
            task.next_retry_at = None
            task.speed_mbps = 0.0
            task.stage_detail = "Retrying — queued…"
            task.add_log("Retrying download from queue.", "info", "queued")
            self._persist_locked(force=True)
            self._cond.notify_all()
            return True

    def pause_all(self) -> int:
        count = 0
        with self._cond:
            for tid, task in list(self._tasks.items()):
                if task.status in LIVE_STATUSES:
                    if self.pause(tid):
                        count += 1
        return count

    def resume_all(self) -> int:
        count = 0
        with self._cond:
            for tid, task in list(self._tasks.items()):
                if task.status in ("paused", "retrying"):
                    if self.resume(tid):
                        count += 1
        return count

    def reorder(
        self,
        *,
        task_id: str | None = None,
        direction: str | None = None,
        ordered_ids: list[str] | None = None,
    ) -> list[str]:
        with self._cond:
            if ordered_ids:
                prio = 10
                for tid in ordered_ids:
                    if tid in self._tasks:
                        self._tasks[tid].priority = prio
                        prio += 10
                self._priority_counter = max(self._priority_counter, prio + 10)
            elif task_id and direction:
                sortable = sorted(
                    [t for t in self._tasks.values() if t.status not in ("completed",)],
                    key=lambda t: (t.priority, t.created_at),
                )
                ids = [t.id for t in sortable]
                if task_id in ids:
                    idx = ids.index(task_id)
                    if direction == "up" and idx > 0:
                        ids[idx - 1], ids[idx] = ids[idx], ids[idx - 1]
                    elif direction == "down" and idx < len(ids) - 1:
                        ids[idx + 1], ids[idx] = ids[idx], ids[idx + 1]
                    elif direction == "top":
                        ids.insert(0, ids.pop(idx))
                    elif direction == "bottom":
                        ids.append(ids.pop(idx))
                    for rank_i, tid in enumerate(ids, start=1):
                        self._tasks[tid].priority = rank_i * 10
                    self._priority_counter = max(self._priority_counter, (len(ids) + 2) * 10)
                    self._tasks[task_id].add_log(f"Priority changed ({direction}).", "info")
            self._persist_locked(force=True)
            self._cond.notify_all()
            return [
                t.id
                for t in sorted(self._tasks.values(), key=lambda t: (t.priority, t.created_at))
            ]

    def clear_finished(self) -> int:
        with self._cond:
            remove_ids = [tid for tid, t in self._tasks.items() if t.status in TERMINAL_STATUSES]
            for tid in remove_ids:
                del self._tasks[tid]
            self._persist_locked(force=True)
            return len(remove_ids)

    def clear_history(self) -> int:
        with self._lock:
            n = len(self._history)
            self._history.clear()
            self._persist_locked(force=True)
            return n

    def remove_history_entry(self, entry_id: str) -> bool:
        with self._lock:
            before = len(self._history)
            self._history = [h for h in self._history if h.get("entry_id") != entry_id]
            changed = len(self._history) != before
            if changed:
                self._persist_locked(force=True)
            return changed

    def _cleanup_task_partials_locked(self, task: DownloadTask) -> None:
        candidates: list[Path] = []
        if task.kind in ("model", "dependency"):
            from .generator import MODEL_SPECS

            mid = task.payload.get("model_id")
            spec = MODEL_SPECS.get(mid or "")
            if spec:
                root = Path(task.destination_dir) if task.destination_dir else self.get_effective_root_dir()
                for f in spec["files"]:
                    dest = root / f["local_rel"]
                    candidates.append(dest.with_name(dest.name + ".part"))
        elif task.kind == "civitai":
            for dp in task.dest_paths:
                p = Path(dp)
                candidates.append(p.with_name(p.name + ".part"))
        for part in candidates:
            try:
                if part.exists():
                    part.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------
    # Scheduler Loop
    # ------------------------------------------------------------------
    def _scheduler_loop(self) -> None:
        while not self._stop_scheduler:
            to_launch: list[DownloadTask] = []
            do_shutdown_now = False

            with self._cond:
                now_mono = time.monotonic()

                # Promote ready retrying tasks back to queued
                for t in self._tasks.values():
                    if t.status == "retrying" and not t.worker_active:
                        if t.next_retry_at is None or now_mono >= t.next_retry_at:
                            t.status = "queued"
                            t.stage = "queued"
                            t.next_retry_at = None
                            t.stage_detail = f"Auto-retrying (attempt {t.retry_count}/{t.max_retries})…"
                            t.add_log(f"Re-queued after disconnect backoff (attempt {t.retry_count}/{t.max_retries}).", "info", "queued")

                # Check concurrency limit and launch highest-priority queued tasks
                running_workers = sum(1 for t in self._tasks.values() if t.worker_active)
                slots = max(0, self.settings.max_concurrent - running_workers)
                if slots > 0:
                    queued = sorted(
                        [t for t in self._tasks.values() if t.status == "queued" and not t.worker_active],
                        key=lambda t: (t.priority, t.created_at),
                    )
                    for t in queued[:slots]:
                        t.worker_active = True
                        t.pause_event.clear()
                        t.cancel_event.clear()
                        t.status = "downloading"
                        t.stage = "downloading"
                        t.stage_pct = 0.0
                        t.stage_detail = "Starting…"
                        if t.started_at is None:
                            t.started_at = time.time()
                        t.updated_at = time.time()
                        to_launch.append(t)

                # Check post-completion shutdown countdown
                if self._shutdown_deadline is not None:
                    # Disarm if user queued new tasks while countdown was running
                    if any(t.status in LIVE_STATUSES or t.worker_active for t in self._tasks.values()):
                        self._shutdown_deadline = None
                        self._shutdown_armed_at = None
                    elif now_mono >= self._shutdown_deadline and not self._shutdown_triggered:
                        self._shutdown_triggered = True
                        self._shutdown_deadline = None
                        self._shutdown_when_done = False
                        do_shutdown_now = True

                if to_launch:
                    self._persist_locked(force=True)

                if not to_launch and not do_shutdown_now:
                    self._cond.wait(timeout=0.5)

            for task in to_launch:
                threading.Thread(
                    target=self._run_task_wrapper,
                    args=(task,),
                    name=f"clipforge-dl-{task.id[:24]}",
                    daemon=True,
                ).start()

            if do_shutdown_now:
                self._shutdown_executor()

    # ------------------------------------------------------------------
    # Worker Execution & Staged Pipeline
    # ------------------------------------------------------------------
    def _run_task_wrapper(self, task: DownloadTask) -> None:
        try:
            if task.kind in ("model", "dependency"):
                self._execute_model_task(task)
            elif task.kind == "civitai":
                self._execute_civitai_task(task)
            elif task.kind == "ollama":
                self._execute_ollama_task(task)
            else:
                raise RuntimeError(f"Unsupported download kind '{task.kind}'")
        except Exception as exc:
            self._handle_task_exception(task, exc)
        finally:
            with self._cond:
                task.worker_active = False
                if task.status == "canceled" and task.delete_partial_on_cancel:
                    self._cleanup_task_partials_locked(task)
                self._maybe_arm_shutdown_locked()
                self._persist_locked(force=True)
                self._cond.notify_all()

    def _handle_task_exception(self, task: DownloadTask, exc: BaseException) -> None:
        with self._cond:
            if task.cancel_event.is_set():
                task.status = "canceled"
                task.speed_mbps = 0.0
                task.stage_detail = "Canceled"
                return
            if task.pause_event.is_set():
                task.status = "paused"
                task.speed_mbps = 0.0
                task.stage_detail = "Paused (.part saved)"
                return

            is_net = _is_network_exception(exc) or (
                isinstance(exc, RuntimeError) and any(f"HTTP {code}" in str(exc) for code in _TRANSIENT_HTTP_CODES)
            )
            if is_net and self.settings.auto_retry_on_disconnect and task.retry_count < task.max_retries:
                task.retry_count += 1
                backoff = min(60.0, 5.0 * (2 ** (task.retry_count - 1)))
                task.status = "retrying"
                task.speed_mbps = 0.0
                task.error = f"Connection lost: {exc}"
                task.next_retry_at = time.monotonic() + backoff
                task.stage_detail = f"Offline — retrying in {int(backoff)}s ({task.retry_count}/{task.max_retries})"
                task.add_log(
                    f"Network error ({exc}). Preserving .part and auto-retrying in {int(backoff)}s (attempt {task.retry_count}/{task.max_retries}).",
                    "warning",
                )
                return

            task.status = "failed"
            task.speed_mbps = 0.0
            task.error = str(exc)
            task.stage_detail = f"Failed: {str(exc)[:80]}"
            task.finished_at = time.time()
            task.add_log(f"Download failed: {exc}", "error")
            if self.settings.desktop_notifications:
                self._notifier("ClipForge — Download Failed", f"{task.name}: {str(exc)[:140]}")

    def _record_completion_locked(self, task: DownloadTask, dest_paths: list[str]) -> None:
        now_ts = time.time()
        task.status = "completed"
        task.stage = "done"
        task.stage_pct = 100.0
        task.stage_detail = "Installed"
        task.downloaded_bytes = max(task.downloaded_bytes, task.total_bytes)
        task.total_bytes = max(task.total_bytes, task.downloaded_bytes)
        task.speed_mbps = 0.0
        task.error = None
        task.dest_paths = dest_paths
        task.finished_at = now_ts
        task.updated_at = now_ts
        self._session_completed_count += 1

        dur = max(0.1, now_ts - float(task.started_at or task.created_at))
        avg_mbps = round((task.total_bytes / (1024.0 * 1024.0)) / dur, 2) if task.total_bytes > 0 else 0.0
        task.add_log(
            f"Installation complete ({task.total_bytes / (1024**2):.1f} MB in {dur:.1f}s, avg {avg_mbps:.1f} MB/s).",
            "success",
            "done",
        )

        entry = {
            "entry_id": uuid.uuid4().hex[:12],
            "task_id": task.id,
            "kind": task.kind,
            "name": task.name,
            "size_bytes": task.total_bytes,
            "duration_sec": round(dur, 1),
            "avg_speed_mbps": avg_mbps,
            "verified": task.verified,
            "checksum_algo": task.checksum_algo,
            "destination_dir": task.destination_dir,
            "dest_paths": list(dest_paths),
            "completed_at": now_ts,
        }
        self._history.insert(0, entry)
        del self._history[_MAX_HISTORY_ITEMS:]

        if self.settings.desktop_notifications:
            self._notifier(
                "ClipForge — Download Complete",
                f"{task.name} installed ({task.total_bytes / (1024**2):.1f} MB).",
            )

    def _stream_file_with_resume(
        self,
        task: DownloadTask,
        *,
        url: str,
        dest: Path,
        headers: dict[str, str],
        completed_before: int,
        expected_file_size: int,
        expected_sha256: str | None = None,
    ) -> tuple[int, str | None, str]:
        """Stream one file into `dest.part`, extract if archive, verify integrity, then install atomically."""
        part = dest.with_name(dest.name + ".part")
        resume_pos = part.stat().st_size if part.exists() else 0
        req_headers = dict(headers)
        if resume_pos > 0:
            req_headers["Range"] = f"bytes={resume_pos}-"
            with self._lock:
                task.add_log(f"Resuming {dest.name} from byte {resume_pos:,} (HTTP Range).", "info", "downloading")
        else:
            with self._lock:
                task.add_log(f"Downloading {dest.name}…", "info", "downloading")

        server_sha256 = expected_sha256
        exact_expected = expected_file_size
        has_exact_cl = False

        with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0, read=60.0)) as client:
            with client.stream("GET", url, headers=req_headers) as resp:
                if resp.status_code in (401, 403) and task.kind == "civitai":
                    raise RuntimeError(
                        "CivitAI requires a free API key to download this model. "
                        "Paste your CivitAI API key in the CivitAI Browser settings."
                    )
                if resp.status_code == 416 and part.exists() and part.stat().st_size > 0:
                    exact_expected = part.stat().st_size
                    has_exact_cl = True
                else:
                    if resp.status_code not in (200, 206):
                        raise RuntimeError(f"HTTP {resp.status_code} downloading {dest.name}")

                    server_sha256 = server_sha256 or _extract_hf_sha256(resp)
                    mode = "ab" if resp.status_code == 206 and resume_pos > 0 else "wb"
                    if mode == "wb":
                        resume_pos = 0
                    cl = int(resp.headers.get("content-length") or 0)
                    if cl > 0:
                        exact_expected = resume_pos + cl
                        has_exact_cl = True
                        with self._lock:
                            if task.total_files <= 1:
                                task.total_bytes = exact_expected

                    t_last = time.perf_counter()
                    bytes_since = 0
                    written_file = resume_pos

                    def _stop_now() -> bool:
                        return task.pause_event.is_set() or task.cancel_event.is_set()

                    with open(part, mode) as fh:
                        for chunk in resp.iter_bytes(chunk_size=128 * 1024):
                            if _stop_now():
                                with self._lock:
                                    task.downloaded_bytes = completed_before + written_file
                                    task.speed_mbps = 0.0
                                return -1, None, ""
                            self.limiter.consume(len(chunk), stop_check=_stop_now)
                            if _stop_now():
                                with self._lock:
                                    task.downloaded_bytes = completed_before + written_file
                                    task.speed_mbps = 0.0
                                return -1, None, ""
                            fh.write(chunk)
                            n = len(chunk)
                            written_file += n
                            bytes_since += n
                            now = time.perf_counter()
                            dt = now - t_last
                            if dt >= 0.35:
                                spd = (bytes_since / (1024.0 * 1024.0)) / dt
                                with self._lock:
                                    task.downloaded_bytes = completed_before + written_file
                                    task.speed_mbps = spd if task.speed_mbps <= 0.01 else (0.35 * spd + 0.65 * task.speed_mbps)
                                    task.stage_pct = (
                                        round(min(100.0, (written_file / exact_expected) * 100.0), 1)
                                        if exact_expected > 0
                                        else 0.0
                                    )
                                    task.stage_detail = f"Downloading {dest.name} ({task.stage_pct:.0f}%)"
                                    task.updated_at = time.time()
                                    self._persist_locked(force=False)
                                t_last = now
                                bytes_since = 0

        # Stage 2: Verifying integrity
        verify_algo = "skipped"
        computed_digest: str | None = None
        if self.settings.verify_integrity:
            with self._lock:
                task.status = "verifying"
                task.stage = "verifying"
                task.stage_pct = 0.0
                task.speed_mbps = 0.0
                task.stage_detail = f"Verifying {dest.name}…"
                task.add_log(
                    f"Verifying integrity of {dest.name}"
                    + (" (SHA-256 + format)" if server_sha256 else " (size + format)"),
                    "info",
                    "verifying",
                )

            def _vprog(pct: float, msg: str) -> None:
                with self._lock:
                    task.stage_pct = pct
                    task.stage_detail = msg
                    task.updated_at = time.time()

            ok, verify_algo, detail, computed_digest = verify_downloaded_file(
                part,
                expected_size=exact_expected if (has_exact_cl and exact_expected > 0) else 0,
                expected_sha256=server_sha256,
                logical_name=dest.name,
                progress_cb=_vprog,
                stop_check=lambda: task.cancel_event.is_set() or task.pause_event.is_set(),
            )
            if task.pause_event.is_set() or task.cancel_event.is_set():
                return -1, None, ""
            if not ok:
                # Corrupt download — remove bad .part so a clean retry succeeds
                try:
                    if part.exists():
                        part.unlink()
                except OSError:
                    pass
                raise RuntimeError(f"Integrity check failed: {detail}")
            with self._lock:
                task.verified = True
                task.checksum_algo = verify_algo
                if computed_digest:
                    task.checksum_value = computed_digest
                task.add_log(detail, "success", "verifying")

        # Stage 3: Extracting (only for archives)
        if _is_archive_name(dest.name):
            with self._lock:
                task.status = "extracting"
                task.stage = "extracting"
                task.stage_pct = 0.0
                task.stage_detail = f"Extracting {dest.name}…"
                task.add_log(f"Extracting archive {dest.name} → {dest.parent}", "info", "extracting")

            def _eprog(pct: float, msg: str) -> None:
                with self._lock:
                    task.stage_pct = pct
                    task.stage_detail = msg
                    task.updated_at = time.time()

            extracted = extract_archive_safe(
                part,
                dest.parent,
                archive_name=dest.name,
                progress_cb=_eprog,
                stop_check=lambda: task.cancel_event.is_set() or task.pause_event.is_set(),
            )
            with self._lock:
                task.add_log(f"Extracted {len(extracted)} file(s) from {dest.name}.", "success", "extracting")

        # Stage 4: Installing (atomic rename into final model path)
        with self._lock:
            task.status = "installing"
            task.stage = "installing"
            task.stage_pct = 50.0
            task.stage_detail = f"Installing {dest.name}…"
            task.add_log(f"Installing {dest.name} → {dest}", "info", "installing")

        dest.parent.mkdir(parents=True, exist_ok=True)
        part.replace(dest)
        final_sz = dest.stat().st_size if dest.exists() else exact_expected
        return final_sz, computed_digest, verify_algo

    def _execute_model_task(self, task: DownloadTask) -> None:
        from .generator import MODEL_SPECS, _resolve_existing_slot_file

        model_id = str(task.payload.get("model_id") or task.id)
        spec = MODEL_SPECS[model_id]
        files = list(spec["files"])
        only_rels = task.payload.get("only_local_rels")
        if only_rels:
            allowed = set(only_rels)
            files = [f for f in files if f["local_rel"] in allowed]

        root_dir = Path(task.destination_dir) if task.destination_dir else self.get_effective_root_dir()
        if not _drive_anchor_exists(str(root_dir)):
            root_dir = self.get_effective_root_dir()
            with self._lock:
                task.destination_dir = str(root_dir)
                task.add_log(f"Re-targeted download destination to available folder: {root_dir}", "warning", "downloading")
        hf_token = os.environ.get("HF_TOKEN")
        base_headers = {"User-Agent": "ClipForge/1.0"}
        if hf_token:
            base_headers["Authorization"] = f"Bearer {hf_token}"

        # Probe sizes & HF SHA256 headers upfront
        exact_sizes: list[int] = []
        expected_hashes: list[str | None] = []
        for f in files:
            existing_fp = _resolve_existing_slot_file(f, root_dir) or _resolve_existing_slot_file(f, self.default_comfy_dir)
            if existing_fp is not None:
                exact_sizes.append(existing_fp.stat().st_size)
                expected_hashes.append(None)
            else:
                url = f.get("url") or f"https://huggingface.co/{f['repo_id']}/resolve/main/{f['remote_path']}"
                try:
                    r = httpx.head(url, headers=base_headers, follow_redirects=True, timeout=15.0)
                    sz = int(r.headers.get("content-length") or 0)
                    exact_sizes.append(sz if sz > 0 else int(f["size_gb"] * (1024**3)))
                    expected_hashes.append(_extract_hf_sha256(r))
                except Exception:
                    exact_sizes.append(int(f["size_gb"] * (1024**3)))
                    expected_hashes.append(None)

        with self._lock:
            task.total_bytes = sum(exact_sizes)
            task.total_files = len(files)
            self._persist_locked(force=True)

        completed_bytes = 0
        installed_paths: list[str] = []

        for idx, f in enumerate(files):
            if task.pause_event.is_set() or task.cancel_event.is_set():
                return

            dest = root_dir / f["local_rel"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            flk = self._get_file_lock(str(dest.resolve()))

            with flk:
                existing_fp = _resolve_existing_slot_file(f, root_dir) or _resolve_existing_slot_file(f, self.default_comfy_dir)
                if existing_fp is not None:
                    sz = existing_fp.stat().st_size
                    completed_bytes += sz
                    installed_paths.append(str(existing_fp))
                    with self._lock:
                        task.file_index = idx + 1
                        task.current_file = existing_fp.name
                        task.downloaded_bytes = completed_bytes
                        task.subtitle = f"{existing_fp.name} (file {idx + 1}/{len(files)})"
                        task.add_log(f"Already installed: {existing_fp.name} ({sz / (1024**2):.1f} MB).", "info", "installing")
                    continue

                url = f.get("url") or f"https://huggingface.co/{f['repo_id']}/resolve/main/{f['remote_path']}"
                with self._lock:
                    task.status = "downloading"
                    task.stage = "downloading"
                    task.file_index = idx + 1
                    task.current_file = dest.name
                    task.subtitle = f"{dest.name} (file {idx + 1}/{len(files)})"

                final_sz, _digest, _algo = self._stream_file_with_resume(
                    task,
                    url=url,
                    dest=dest,
                    headers=base_headers,
                    completed_before=completed_bytes,
                    expected_file_size=exact_sizes[idx],
                    expected_sha256=expected_hashes[idx],
                )
                if final_sz < 0:
                    return
                completed_bytes += final_sz
                installed_paths.append(str(dest))
                with self._lock:
                    task.downloaded_bytes = completed_bytes

        self.sync_extra_model_paths_yaml()
        with self._cond:
            self._record_completion_locked(task, installed_paths)

    def _execute_civitai_task(self, task: DownloadTask) -> None:
        from .civitai import _civitai_headers, load_civitai_api_key
        from .generator import save_lora_trigger

        p = task.payload
        url = str(p["download_url"])
        dest = Path(task.dest_paths[0]) if task.dest_paths else (self.get_effective_root_dir() / "models" / p["target_subdir"] / p["filename"])
        dest.parent.mkdir(parents=True, exist_ok=True)

        if dest.exists() and dest.stat().st_size > 1024 * 1024:
            sz = dest.stat().st_size
            with self._cond:
                task.downloaded_bytes = sz
                task.total_bytes = sz
                task.verified = True
                task.checksum_algo = "existing"
                task.add_log(f"Model already exists at {dest} ({sz / (1024**2):.1f} MB).", "info", "installing")
                self._record_completion_locked(task, [str(dest)])
            return

        api_key = load_civitai_api_key(self.workspace_dir)
        headers = _civitai_headers(api_key)
        with self._lock:
            task.file_index = 1
            task.total_files = 1
            task.current_file = dest.name
            task.status = "downloading"
            task.stage = "downloading"

        final_sz, _digest, _algo = self._stream_file_with_resume(
            task,
            url=url,
            dest=dest,
            headers=headers,
            completed_before=0,
            expected_file_size=task.total_bytes,
            expected_sha256=p.get("sha256"),
        )
        if final_sz < 0:
            return

        # Register LoRA trigger words during installing stage
        triggers_path = Path(p["triggers_file"]) if p.get("triggers_file") else (self.workspace_dir / "lora_triggers.json")
        trained_words = p.get("trained_words") or []
        if p.get("target_subdir") == "loras" and trained_words:
            try:
                save_lora_trigger(triggers_path, dest.name, ", ".join(trained_words[:6]))
                with self._lock:
                    task.add_log(f"Registered LoRA trigger words: {', '.join(trained_words[:6])}", "info", "installing")
            except Exception:
                pass

        self.sync_extra_model_paths_yaml()
        with self._cond:
            task.downloaded_bytes = final_sz
            task.total_bytes = max(task.total_bytes, final_sz)
            self._record_completion_locked(task, [str(dest)])

    def _execute_ollama_task(self, task: DownloadTask) -> None:
        tag = str(task.payload["model_tag"])
        ollama_root = str(task.payload.get("ollama_root") or "http://127.0.0.1:11434")
        t_last = time.perf_counter()
        last_done = 0
        ema_spd = 0.0

        with self._lock:
            task.add_log(f"Pulling Ollama model '{tag}' from {ollama_root}…", "info", "downloading")

        with httpx.Client(timeout=httpx.Timeout(30.0, read=120.0)) as client:
            with client.stream("POST", f"{ollama_root}/api/pull", json={"name": tag, "stream": True}) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"Ollama pull failed (HTTP {resp.status_code})")
                for line in resp.iter_lines():
                    if task.pause_event.is_set() or task.cancel_event.is_set():
                        return
                    if not line:
                        continue
                    try:
                        pkt = json.loads(line)
                    except Exception:
                        continue
                    if pkt.get("error"):
                        raise RuntimeError(str(pkt["error"]))
                    st_txt = str(pkt.get("status") or "pulling")
                    total = int(pkt.get("total") or 0)
                    done = int(pkt.get("completed") or 0)
                    now = time.perf_counter()
                    dt = now - t_last
                    if total > 0 and done >= last_done and dt >= 0.35:
                        inst = ((done - last_done) / (1024.0 * 1024.0)) / dt
                        ema_spd = inst if ema_spd <= 0.01 else (0.35 * inst + 0.65 * ema_spd)
                        t_last = now
                        last_done = done
                    elif done < last_done:
                        last_done = done
                        t_last = now

                    low_st = st_txt.lower()
                    stage = "verifying" if "verif" in low_st else ("installing" if "writing" in low_st or "success" in low_st else "downloading")
                    with self._lock:
                        task.status = stage
                        task.stage = stage
                        task.subtitle = st_txt
                        task.stage_detail = st_txt
                        if total > 0:
                            task.downloaded_bytes = min(done, total)
                            task.total_bytes = total
                            task.stage_pct = round(min(100.0, (done / total) * 100.0), 1)
                        task.speed_mbps = round(ema_spd, 2) if stage == "downloading" else 0.0
                        task.updated_at = time.time()

        with self._cond:
            task.verified = True
            task.checksum_algo = "ollama-digest"
            self._record_completion_locked(task, [f"{ollama_root} ({tag})"])

    # ------------------------------------------------------------------
    # Serialization & Backward-Compatible Views
    # ------------------------------------------------------------------
    def _serialize_task_locked(self, t: DownloadTask) -> dict[str, Any]:
        total = max(0, int(t.total_bytes))
        done = max(0, int(t.downloaded_bytes))
        if total > 0:
            done = min(done, total)
        remaining = max(0, total - done)
        if t.status == "completed":
            pct = 100.0
        elif total > 0:
            pct = round(min(100.0, (done / total) * 100.0), 1)
        else:
            pct = round(min(100.0, float(t.stage_pct)), 1)

        spd = max(0.0, float(t.speed_mbps)) if t.status == "downloading" else 0.0
        eta_sec: float | None = None
        if t.status == "completed":
            eta_sec = 0.0
        elif t.status == "downloading" and spd > 0.01 and remaining > 0:
            eta_sec = round(remaining / (spd * 1024.0 * 1024.0), 1)

        next_retry_in: float | None = None
        if t.status == "retrying" and t.next_retry_at is not None:
            next_retry_in = max(0.0, round(t.next_retry_at - time.monotonic(), 1))

        return {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "subtitle": t.subtitle,
            "priority": t.priority,
            "status": t.status,
            "stage": t.stage,
            "stage_pct": round(t.stage_pct, 1),
            "stage_detail": t.stage_detail,
            "downloaded_bytes": done,
            "total_bytes": total,
            "remaining_bytes": remaining,
            "pct": pct,
            "speed_mbps": round(spd, 2),
            "eta_sec": eta_sec,
            "file_index": t.file_index,
            "total_files": t.total_files,
            "current_file": t.current_file,
            "destination_dir": t.destination_dir,
            "dest_paths": list(t.dest_paths),
            "verified": t.verified,
            "checksum_algo": t.checksum_algo,
            "checksum_value": t.checksum_value,
            "retry_count": t.retry_count,
            "max_retries": t.max_retries,
            "next_retry_in_sec": next_retry_in,
            "dependency_for": t.dependency_for,
            "can_pause": t.status in LIVE_STATUSES,
            "can_resume": t.status in ("paused", "retrying"),
            "can_cancel": t.status not in ("completed", "canceled"),
            "can_retry": t.status in ("failed", "canceled"),
            "updated_at": t.updated_at,
            "error": t.error,
            "logs": list(t.logs[-40:]),
        }

    def get_model_download_dict(self, model_id: str) -> dict[str, Any] | None:
        """Backward-compatible ModelDownloadManager.get_state_dict() representation."""
        with self._lock:
            t = self._tasks.get(model_id)
            if not t:
                return None
            s = self._serialize_task_locked(t)
            compat_status = "downloading" if t.status in LIVE_STATUSES else ("canceled" if t.status == "paused" else t.status)
            return {
                "model_id": model_id,
                "display_name": t.name,
                "status": compat_status,
                "stage": s["stage"],
                "stage_detail": s["stage_detail"],
                "current_file": s["current_file"],
                "file_index": s["file_index"],
                "total_files": s["total_files"],
                "downloaded_bytes": s["downloaded_bytes"],
                "total_bytes": s["total_bytes"],
                "remaining_bytes": s["remaining_bytes"],
                "downloaded_gb": round(s["downloaded_bytes"] / (1024**3), 2),
                "total_gb": round(s["total_bytes"] / (1024**3), 2),
                "pct": s["pct"],
                "speed_mbps": s["speed_mbps"],
                "eta_sec": s["eta_sec"],
                "started_at": t.started_at or t.created_at,
                "updated_at": t.updated_at,
                "error": s["error"],
            }

    def list_civitai_downloads(self) -> list[dict[str, Any]]:
        """Backward-compatible CivitaiDownloadManager.list_downloads() representation."""
        with self._lock:
            out: list[dict[str, Any]] = []
            for t in self._tasks.values():
                if t.kind != "civitai":
                    continue
                s = self._serialize_task_locked(t)
                p = t.payload
                compat_status = "downloading" if t.status in LIVE_STATUSES else ("canceled" if t.status == "paused" else t.status)
                out.append(
                    {
                        "download_id": t.id,
                        "name": t.name,
                        "filename": p.get("filename", t.current_file),
                        "target_subdir": p.get("target_subdir", ""),
                        "model_type": p.get("model_type", "Checkpoint"),
                        "base_model": p.get("base_model", ""),
                        "status": compat_status,
                        "stage": s["stage"],
                        "downloaded_bytes": s["downloaded_bytes"],
                        "total_bytes": s["total_bytes"],
                        "remaining_bytes": s["remaining_bytes"],
                        "downloaded_mb": round(s["downloaded_bytes"] / (1024 * 1024), 1),
                        "total_mb": round(s["total_bytes"] / (1024 * 1024), 1),
                        "pct": s["pct"],
                        "speed_mbps": s["speed_mbps"],
                        "eta_sec": s["eta_sec"],
                        "started_at": t.started_at or t.created_at,
                        "updated_at": t.updated_at,
                        "error": s["error"],
                        "dest_path": t.dest_paths[0] if t.dest_paths else "",
                        "trained_words": list(p.get("trained_words") or []),
                    }
                )
            return out

    def get_summary(self, *, extra_items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        with self._lock:
            items = [self._serialize_task_locked(t) for t in self._tasks.values()]
            if extra_items:
                known = {it["id"] for it in items}
                for ex in extra_items:
                    if ex.get("id") not in known:
                        items.append(ex)

            rank = {
                "downloading": 0,
                "extracting": 0,
                "verifying": 0,
                "installing": 0,
                "retrying": 1,
                "queued": 2,
                "paused": 3,
                "failed": 4,
                "canceled": 5,
                "completed": 6,
            }
            items.sort(
                key=lambda x: (
                    rank.get(x["status"], 9),
                    int(x.get("priority", 100)),
                    -float(x.get("updated_at") or 0.0),
                )
            )

            active = [i for i in items if i["status"] in ACTIVE_STATUSES]
            queued = [i for i in items if i["status"] == "queued"]
            paused = [i for i in items if i["status"] == "paused"]
            retrying = [i for i in items if i["status"] == "retrying"]
            completed_cnt = sum(1 for i in items if i["status"] == "completed")
            failed_cnt = sum(1 for i in items if i["status"] == "failed")
            canceled_cnt = sum(1 for i in items if i["status"] == "canceled")

            live = [*active, *queued, *retrying]
            if live:
                tot_bytes = sum(int(i["total_bytes"]) for i in live)
                done_bytes = sum(int(i["downloaded_bytes"]) for i in live)
                rem_bytes = sum(int(i["remaining_bytes"]) for i in live)
                comb_speed = round(sum(float(i["speed_mbps"]) for i in active), 2)
                if tot_bytes > 0:
                    overall_pct = round(min(100.0, (done_bytes / tot_bytes) * 100.0), 1)
                else:
                    overall_pct = round(sum(float(i["pct"]) for i in live) / len(live), 1)
                overall_eta: float | None = (
                    round(rem_bytes / (comb_speed * 1024.0 * 1024.0), 1)
                    if comb_speed > 0.01 and rem_bytes > 0
                    else None
                )
            else:
                tot_bytes = sum(int(i["total_bytes"]) for i in items)
                done_bytes = sum(int(i["downloaded_bytes"]) for i in items)
                rem_bytes = sum(int(i["remaining_bytes"]) for i in items)
                comb_speed = 0.0
                overall_pct = 100.0 if (completed_cnt > 0 and failed_cnt == 0 and canceled_cnt == 0 and not paused) else 0.0
                overall_eta = 0.0 if overall_pct >= 100.0 else None

            settings_dict = self.settings.to_dict()
            shutdown_dict = self._get_shutdown_status_locked()
            history_copy = list(self._history[:_MAX_HISTORY_ITEMS])

        disk_info = self.get_disk_info()
        return {
            "active_count": len(active),
            "queued_count": len(queued),
            "paused_count": len(paused),
            "retrying_count": len(retrying),
            "completed_count": completed_cnt,
            "failed_count": failed_cnt,
            "canceled_count": canceled_cnt,
            "total_bytes": tot_bytes,
            "downloaded_bytes": done_bytes,
            "remaining_bytes": rem_bytes,
            "pct": overall_pct,
            "speed_mbps": comb_speed,
            "eta_sec": overall_eta,
            "disk": disk_info,
            "settings": settings_dict,
            "shutdown": shutdown_dict,
            "history": history_copy,
            "items": items,
        }


download_center = DownloadCenter()
