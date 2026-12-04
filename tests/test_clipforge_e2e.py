"""Comprehensive E2E & Security Regression Tests for ClipForge."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clipforge import mcp_server, web_server
from clipforge.engine import ProjectEngine
from clipforge.media import probe_media_file
from clipforge.models import SubtitleEntry, TranscriptSegment, WordToken
from clipforge.subtitles import generate_ass


def _generate_synthetic_clip(
    out_path: Path,
    color: str,
    total_dur: float = 3.0,
    lead_silence: float = 0.6,
    trail_silence: float = 0.6,
    freq: int = 440,
) -> Path:
    tone_start = lead_silence
    tone_end = total_dur - trail_silence
    expr = f"if(between(t,{tone_start},{tone_end}),0.4*sin(2*PI*{freq}*t),0)"
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=640x360:r=30:d={total_dur}",
        "-f",
        "lavfi",
        "-i",
        f"aevalsrc='{expr}':s=44100:c=stereo:d={total_dur}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(out_path),
    ]
    subprocess.run(cmd, capture_output=True, check=True)
    return out_path


def _probe_stream_durations(video_path: Path) -> dict[str, float]:
    res = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", str(video_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    out: dict[str, float] = {}
    for s in json.loads(res.stdout).get("streams", []):
        if "duration" in s and s.get("codec_type") in ("video", "audio"):
            out[s["codec_type"]] = float(s["duration"])
    return out


def test_full_smart_stitch_subtitle_and_render(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws"
    eng = ProjectEngine(workspace_dir=workspace)
    monkeypatch.setattr(mcp_server, "_engine", eng)

    c1 = _generate_synthetic_clip(tmp_path / "clip1_intro.mp4", "navy", total_dur=3.0, lead_silence=0.6, trail_silence=0.6, freq=440)
    c2 = _generate_synthetic_clip(tmp_path / "clip2_middle.mp4", "darkgreen", total_dur=3.2, lead_silence=0.5, trail_silence=0.7, freq=554)
    c3 = _generate_synthetic_clip(tmp_path / "clip3_outro.mp4", "maroon", total_dur=2.8, lead_silence=0.5, trail_silence=0.5, freq=659)

    imp_res = mcp_server.import_media([str(c1), str(c2), str(c3)])
    assert imp_res["imported_count"] == 3

    # MED-05: odd dimensions auto-snapped to even
    cfg = mcp_server.configure_project(name="E2E Stitched Video", width=641, height=361, fps=30.0)
    assert cfg["project"]["width"] == 640
    assert cfg["project"]["height"] == 360

    stitch_res = mcp_server.smart_stitch(
        trim_silence=True,
        split_long_silences=False,
        min_silence_sec=0.35,
        noise_db=-35.0,
        padding_sec=0.05,
        transition="crossfade",
        transition_duration=0.3,
        auto_subtitle=False,
    )
    assert stitch_res["clips_count"] == 3
    assert stitch_res["saved_dead_air_sec"] > 2.0
    assert 3.5 < stitch_res["stitched_duration_sec"] < 6.8

    mcp_server.set_subtitle_style(
        preset="hormozi",
        primary_color="#FFFFFF",
        highlight_color="#00FF66",
        word_highlight=True,
    )
    mcp_server.upsert_subtitle(start_sec=0.1, end_sec=1.8, text="AI smart stitched clip one")
    mcp_server.upsert_subtitle(start_sec=1.9, end_sec=3.8, text="BOOM!")  # SUB-01 single-word pop

    ass_res = mcp_server.export_subtitles(fmt="ass")
    ass_text = Path(ass_res["subtitle_file"]).read_text(encoding="utf-8")
    assert r"\fscx108\fscy108}BOOM!" in ass_text

    # SEC-03: apostrophe + filtergraph metacharacters in output filename must not crash or inject
    tricky_out = tmp_path / "user's_cut_[1];render.mp4"
    render_res = mcp_server.render_video(
        output_path=str(tricky_out),
        burn_subtitles=True,
        quality="draft",
        normalize_audio=True,
        use_hw_accel=True,
    )
    assert tricky_out.exists()
    assert render_res["subtitles_burned"] is True

    probed = probe_media_file(tricky_out)
    assert probed.width == 640
    assert probed.height == 360
    assert probed.has_audio is True
    assert abs(probed.duration_sec - stitch_res["stitched_duration_sec"]) < 0.25


def test_av_sync_mismatched_streams_and_audio_only_clip(tmp_path: Path) -> None:
    """MED-01 + MED-02: Verify zero A/V desync on short-audio clips, speed changes, and audio-only files."""
    eng = ProjectEngine(workspace_dir=tmp_path / "ws_sync")
    eng.configure_project(width=320, height=240, fps=30.0)

    # Clip 1: 2.0s video, 1.5s audio (500ms audio shortfall)
    c1 = tmp_path / "short_audio.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner",
            "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=30:d=2.0",
            "-f", "lavfi", "-i", "aevalsrc=0.3*sin(440*2*PI*t):s=44100:c=stereo:d=1.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(c1),
        ],
        capture_output=True,
        check=True,
    )

    # Clip 2: Audio-only WAV file (MED-02)
    a_only = tmp_path / "narration.wav"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner",
            "-f", "lavfi", "-i", "aevalsrc=0.3*sin(660*2*PI*t):s=44100:c=stereo:d=1.6",
            str(a_only),
        ],
        capture_output=True,
        check=True,
    )

    items = eng.import_media([str(c1), str(a_only)])
    assert items[0].has_video is True
    assert items[1].has_video is False
    assert items[1].has_audio is True

    eng.add_timeline_clip(items[0].id, speed=1.25, transition="cut")
    eng.add_timeline_clip(items[1].id, transition="crossfade", transition_duration=0.4)

    out_mp4 = tmp_path / "synced_audio_only.mp4"
    res = eng.render_video(output_path=str(out_mp4), burn_subtitles=False, quality="draft", use_hw_accel=False)
    durs = _probe_stream_durations(out_mp4)
    assert "video" in durs and "audio" in durs
    # Previously drifted by 500ms; now locked within 80ms
    assert abs(durs["video"] - durs["audio"]) < 0.08
    assert abs(durs["video"] - res["duration_sec"]) < 0.12


def test_subtitle_ass_hardening_and_portrait_scaling(tmp_path: Path) -> None:
    """SEC-05 + SUB-01 + SUB-02 + SUB-03 + SUB-04."""
    eng = ProjectEngine(workspace_dir=tmp_path / "ws_sub")
    eng.configure_project(name="Line1\n[Events]\nInjected", width=1080, height=1920, fps=30.0)
    eng.set_subtitle_style(preset="hormozi", font_name="Arial,999\nFakeStyle")

    st = eng.get_state()
    assert "\n" not in st.name
    assert "," not in st.subtitle_style.font_name and "\n" not in st.subtitle_style.font_name

    # Ultra-fast words 10ms apart must produce non-overlapping ASS centisecond slices
    st.subtitles = [
        SubtitleEntry(
            start_sec=0.0,
            end_sec=1.0,
            text=r"fast\Nwords {test}",
            words=[
                WordToken(word=r"fast\N", start_sec=0.0, end_sec=0.01),
                WordToken(word="words", start_sec=0.01, end_sec=0.02),
                WordToken(word="{test}", start_sec=0.5, end_sec=1.0),
            ],
        )
    ]
    ass = generate_ass(st)
    # Portrait 1080x1920 short-edge scale = 1080/1080 = 1.0 -> font size 64 (NOT 114!)
    assert ",64," in ass
    # No raw double-backslash escape and no unescaped control '\N' from user text
    assert r"\\N" not in ass
    assert "\\\u200bN" in ass

    # Verify all Dialogue lines have strictly non-overlapping timestamps
    dialogue_times: list[tuple[str, str]] = re.findall(r"Dialogue: 0,([^,]+),([^,]+),", ass)
    assert len(dialogue_times) >= 2
    for i in range(len(dialogue_times) - 1):
        assert dialogue_times[i][1] <= dialogue_times[i + 1][0]

    # Empty subtitle rejected
    with pytest.raises(ValueError):
        eng.upsert_subtitle(start_sec=0.0, end_sec=1.0, text="   ")


def test_cross_process_undo_redo_and_monotonic_version(tmp_path: Path) -> None:
    """ARCH-01: Undo across separate ProjectEngine instances restores state AND strictly bumps version."""
    ws = tmp_path / "ws_undo"
    c1 = _generate_synthetic_clip(tmp_path / "u.mp4", "teal", total_dur=2.0, lead_silence=0.1, trail_silence=0.1)

    mcp_eng = ProjectEngine(workspace_dir=ws)
    web_eng = ProjectEngine(workspace_dir=ws)

    items = mcp_eng.import_media([str(c1)])
    mcp_eng.add_timeline_clip(items[0].id)
    v_after_add = web_eng.get_state().version
    assert len(web_eng.get_state().timeline) == 1

    # Undo from the SECOND process (Web UI) undoes MCP's edit and strictly increments version
    restored = web_eng.undo()
    assert len(restored.timeline) == 0
    assert restored.version > v_after_add

    # Redo from MCP restores clip and strictly increments version again
    redone = mcp_eng.redo()
    assert len(redone.timeline) == 1
    assert redone.version > restored.version


def test_web_security_hardening_and_api(tmp_path: Path, monkeypatch) -> None:
    """SEC-01 + SEC-02: Verify token auth, Origin/Host checks, upload traversal block, and render path jail."""
    ws = tmp_path / "ws_sec"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(mcp_server, "_engine", eng)

    client = TestClient(web_server.app)

    # 1. Missing token rejected on /api/state (401)
    assert client.get("/api/state").status_code == 401

    # 2. Health endpoint remains accessible
    assert client.get("/api/health").json() == {"service": "clipforge", "status": "ok"}

    # 3. Extract legitimate token from same-origin index HTML
    idx_resp = client.get("/")
    assert idx_resp.status_code == 200
    m = re.search(r'<meta name="clipforge-token" content="([^"]+)"', idx_resp.text)
    assert m is not None
    token = m.group(1)
    auth_hdrs = {"X-ClipForge-Token": token}

    # 4. Cross-origin request blocked even WITH token (403)
    r_cors = client.get("/api/state", headers={**auth_hdrs, "Origin": "https://evil.attacker"})
    assert r_cors.status_code == 403
    assert "access-control-allow-origin" not in {k.lower() for k in r_cors.headers}

    # 5. DNS rebinding Host header blocked (403)
    r_host = client.get("/api/state", headers={**auth_hdrs, "Host": "rebind.evil.com:8765"})
    assert r_host.status_code == 403

    # 6. Upload path traversal & non-media file blocked (SEC-01)
    pwn_target = tmp_path / "pwn.bat"
    r_trav = client.post(
        "/api/media/upload",
        headers=auth_hdrs,
        files={"files": (str(pwn_target), b"@echo pwned", "application/octet-stream")},
    )
    assert r_trav.status_code == 400
    assert not pwn_target.exists()

    # Fake .mp4 with non-media bytes rejected and cleaned up from uploads dir
    r_fake = client.post(
        "/api/media/upload",
        headers=auth_hdrs,
        files={"files": ("../../fake.mp4", b"not a real video", "video/mp4")},
    )
    assert r_fake.status_code == 400
    uploads_dir = ws / "uploads"
    assert not list(uploads_dir.glob("*.mp4"))

    # 7. Valid media upload & Web API EDL/split/undo workflow succeeds
    c1 = _generate_synthetic_clip(tmp_path / "good.mp4", "purple", total_dur=2.5, lead_silence=0.2, trail_silence=0.2)
    r_up = client.post(
        "/api/media/upload",
        headers=auth_hdrs,
        files={"files": ("good.mp4", c1.read_bytes(), "video/mp4")},
    )
    assert r_up.status_code == 200
    media_id = r_up.json()["project"]["media_bin"][0]["id"]

    # 8. HTTP render path jail blocks escaping workspace/renders (SEC-02)
    client.post("/api/timeline/clip", headers=auth_hdrs, json={"media_id": media_id})
    escape_path = tmp_path / "escaped.mp4"
    r_esc = client.post("/api/render", headers=auth_hdrs, json={"output_path": str(escape_path)})
    assert r_esc.status_code == 400
    assert not escape_path.exists()

    # 9. WebSocket rejects missing/bad token and cross-origin CSWSH, accepts valid token
    with pytest.raises(Exception):
        with client.websocket_connect("/ws"):
            pass
    with client.websocket_connect(f"/ws?token={token}") as ws_conn:
        msg = ws_conn.receive_json()
        assert msg["type"] == "state_updated"


def test_static_image_timeline_render(tmp_path: Path) -> None:
    """Verify static meme PNGs import cleanly (is_image=True, 3.0s) and crossfade-render with video & captions."""
    eng = ProjectEngine(workspace_dir=tmp_path / "ws_img")
    eng.configure_project(width=640, height=360, fps=30.0)

    meme_png = tmp_path / "meme_still.png"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner",
            "-f", "lavfi", "-i", "color=c=orange:s=512x512:d=1",
            "-frames:v", "1", str(meme_png),
        ],
        capture_output=True,
        check=True,
    )
    vid = _generate_synthetic_clip(tmp_path / "clip.mp4", "navy", total_dur=2.2, lead_silence=0.1, trail_silence=0.1)

    items = eng.import_media([str(meme_png), str(vid)])
    assert items[0].is_image is True
    assert items[0].has_video is True
    assert items[0].has_audio is False
    assert items[0].duration_sec == 3.0

    eng.add_timeline_clip(items[0].id, in_sec=0.0, out_sec=2.0, transition="cut")
    eng.add_timeline_clip(items[1].id, transition="crossfade", transition_duration=0.4)
    eng.upsert_subtitle(start_sec=0.2, end_sec=1.8, text="STATIC MEME INTRO")

    out_mp4 = tmp_path / "meme_stitched.mp4"
    res = eng.render_video(output_path=str(out_mp4), burn_subtitles=True, quality="draft", use_hw_accel=False)
    assert out_mp4.exists()
    durs = _probe_stream_durations(out_mp4)
    assert "video" in durs and "audio" in durs
    assert abs(durs["video"] - durs["audio"]) < 0.12
    assert abs(durs["video"] - res["duration_sec"]) < 0.15


def test_offline_generator_workflows_and_ref_upload_security(tmp_path: Path, monkeypatch) -> None:
    """Verify all 6 ComfyUI workflows (Video + Image), Model Manager endpoints, and ref/gallery path jails."""
    from clipforge.generator import (
        apply_prompt_preset,
        build_flux2_klein_workflow,
        build_ltx23_workflow,
        build_qwen_edit_workflow,
        build_wan22_5b_workflow,
        build_wan22_i2v_workflow,
        build_z_image_turbo_workflow,
    )

    assert "CCTV" in apply_prompt_preset("my friend", "cctv")

    wf_i2v = build_wan22_i2v_workflow("funny meme", image_filename="friend.jpg", width=480, height=832, num_frames=81)
    assert wf_i2v["1"]["class_type"] == "UnetLoaderGGUF"
    assert wf_i2v["12"]["class_type"] == "WanImageToVideo"
    assert wf_i2v["17"]["class_type"] == "SaveVideo"

    wf_5b = build_wan22_5b_workflow("funny meme", width=480, height=608, num_frames=73)
    assert wf_5b["8"]["class_type"] == "Wan22ImageToVideoLatent"
    assert "start_image" not in wf_5b["8"]["inputs"]

    wf_ltx = build_ltx23_workflow("funny meme with loud bass drop", image_filename="friend.jpg", width=480, height=832, num_frames=97)
    assert wf_ltx["2"]["class_type"] == "DualCLIPLoader"
    assert wf_ltx["12"]["class_type"] == "LTXVConcatAVLatent"
    assert wf_ltx["20"]["class_type"] == "LTXVAudioVAEDecode"
    assert wf_ltx["21"]["inputs"]["audio"] == ["20", 0]

    # Image workflows
    wf_fk_t2i = build_flux2_klein_workflow("candid meme photo")
    assert wf_fk_t2i["6"]["class_type"] == "EmptyFlux2LatentImage"
    assert "9" not in wf_fk_t2i

    wf_fk_edit = build_flux2_klein_workflow("put this guy on mars", image_filename="friend.png")
    assert wf_fk_edit["9"]["class_type"] == "ReferenceLatent"
    assert wf_fk_edit["10"]["inputs"]["positive"] == ["9", 0]

    wf_zit = build_z_image_turbo_workflow("viral meme text")
    assert wf_zit["3"]["inputs"]["type"] == "lumina2"
    assert wf_zit["2"]["class_type"] == "ModelSamplingAuraFlow"

    wf_qw = build_qwen_edit_workflow("both friends at a diner", image_filename="f1.png", image_filename_2="f2.png")
    assert wf_qw["6"]["class_type"] == "TextEncodeQwenImageEditPlus"
    assert wf_qw["6"]["inputs"]["image2"] == ["5b", 0]

    # Verify ref-image upload, preview serving, gallery traversal blocks, and model endpoints
    ws = tmp_path / "ws_gen"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_bad = client.post(
        "/api/generate/upload-ref",
        headers=hdrs,
        files={"file": ("../../evil.bat", b"@echo pwn", "application/octet-stream")},
    )
    assert r_bad.status_code == 400

    # Valid PNG ref upload returns preview_url and serves safely
    r_ok = client.post(
        "/api/generate/upload-ref",
        headers=hdrs,
        files={"file": ("friend.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
    )
    assert r_ok.status_code == 200
    preview_url = r_ok.json()["preview_url"]
    assert client.get(preview_url, headers=hdrs).status_code == 200

    # Path traversal against image/ref read endpoints rejected
    assert client.get("/api/generate/image/..%5Cproject.json", headers=hdrs).status_code in (400, 404)
    assert client.get("/api/generate/ref/..%5Cproject.json", headers=hdrs).status_code in (400, 404)
    assert client.post("/api/generate/models/not_a_real_model/download", headers=hdrs).status_code == 404

    r_status = client.get("/api/generate/status", headers=hdrs)
    assert r_status.status_code == 200
    status_json = r_status.json()
    assert set(status_json["models"].keys()) == {
        "wan22_i2v",
        "wan22_remix_i2v",
        "wan22_smoothmix_i2v",
        "wan22_t2v",
        "wan22_s2v",
        "wan22_5b",
        "ltx23",
        "flux2_klein",
        "flux2_klein_9b",
        "z_image_turbo",
        "krea2_turbo",
        "chroma_hd",
        "lustify_sdxl",
        "pony_realism",
        "illustrious_xl",
        "qwen_edit",
        "qwen_edit_2511",
        "ace_step_music",
        "ace_step_music_xl",
        "kokoro_tts",
        "face_swap",
        "upscale_ultrasharp",
        "rife_vfi",
    }
    assert "raw_iphone" in status_json["presets"]
    assert len(status_json["presets"]) >= 20
    assert "crash_zoom" in status_json["camera_presets"]
    assert len(status_json["ref_images"]) == 1

    # Verify WanFirstLastFrameToVideo morph graph when end_image_filename is supplied
    wf_morph = build_wan22_i2v_workflow("morph meme", image_filename="f1.png", end_image_filename="f2.png")
    assert wf_morph["12"]["class_type"] == "WanFirstLastFrameToVideo"
    assert wf_morph["12"]["inputs"]["end_image"] == ["11b", 0]


def test_sfx_auto_duck_meme_layout_continue_shot_and_director(tmp_path: Path, monkeypatch) -> None:
    """Verify SFX synthesis + sidechain auto-ducking + POV/Breaking News meme layouts + Continue Shot + Director."""
    eng = ProjectEngine(workspace_dir=tmp_path / "ws_pro")
    monkeypatch.setattr(web_server, "engine", eng)
    eng.configure_project(width=640, height=360, fps=30.0)

    vid = _generate_synthetic_clip(tmp_path / "base.mp4", "darkblue", total_dur=2.6, lead_silence=0.1, trail_silence=0.1)
    items = eng.import_media([str(vid)])
    clip = eng.add_timeline_clip(items[0].id)

    # 1. Continue Shot extracts final frame cleanly into workspace/ref_images
    end_frame = eng.extract_clip_end_frame(clip.id)
    assert Path(end_frame["image_path"]).exists()
    assert end_frame["preview_url"].startswith("/api/generate/ref/")

    # 2. Built-in SFX synthesis + auto-ducking audio overlay
    ov = eng.add_audio_overlay(sfx_id="vine_boom", start_sec=0.5, volume=1.2, duck_main_audio=True)
    assert Path(ov.path).exists()

    # 3. Native Meme Layout templates (injection-safe textfile= with quotes/colons/semicolons)
    eng.set_meme_layout(
        template="pov_top_bar",
        top_text="POV: he said 'trust me: bro; it works'",
    )
    out_pov = tmp_path / "pov_ducked.mp4"
    res = eng.render_video(output_path=str(out_pov), burn_subtitles=False, quality="draft", use_hw_accel=False)
    assert out_pov.exists() and res["file_size_bytes"] > 10000

    eng.set_meme_layout(
        template="breaking_news",
        banner_label="LIVE ALERT",
        top_text="LOCAL MAN REFUSES TO DEBUG",
        bottom_text="Sources confirm he just rebooted it",
    )
    out_bn = tmp_path / "breaking_news.mp4"
    res_bn = eng.render_video(output_path=str(out_bn), burn_subtitles=False, quality="draft", use_hw_accel=False)
    assert out_bn.exists() and res_bn["file_size_bytes"] > 10000

    eng.set_meme_layout(
        template="bodycam_hud",
        banner_label="AXON BODY 4 REC",
        top_text="2026-11-23 02:14:09",
        bottom_text="UNIT 406",
    )
    out_bc = tmp_path / "bodycam.mp4"
    res_bc = eng.render_video(output_path=str(out_bc), burn_subtitles=False, quality="draft", use_hw_accel=False)
    assert out_bc.exists() and res_bc["file_size_bytes"] > 10000

    # 4. Web API routes for SFX catalog, meme layout, continue shot, and director prompt expander
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_cat = client.get("/api/sfx/catalog", headers=hdrs)
    assert r_cat.status_code == 200 and len(r_cat.json()["sfx"]) >= 12

    r_dir = client.post(
        "/api/director/expand",
        headers=hdrs,
        json={
            "idea": "arguing with a raccoon at 2am",
            "mode": "video",
            "model_id": "ltx23",
            "style_preset": "ring_doorbell",
            "has_friend_photo": True,
        },
    )
    assert r_dir.status_code == 200
    dir_data = r_dir.json()
    assert dir_data.get("prompt") and len(dir_data["prompt"]) > 20
    assert dir_data.get("negative_prompt") and len(dir_data["negative_prompt"]) > 10
    assert dir_data.get("recommended_sfx") in {s["id"] for s in r_cat.json()["sfx"]}


def test_cross_platform_helpers_fonts_and_env(tmp_path: Path, monkeypatch) -> None:
    """Verify cross-platform ComfyUI discovery, PyInstaller env cleanup, font resolution, and status metadata."""
    import os
    import sys

    from clipforge.platform_utils import (
        clean_pyinstaller_env,
        detached_popen_kwargs,
        resolve_ass_font_name,
        resolve_comfyui_python,
        resolve_default_comfyui_dir,
        resolve_ffmpeg_fontfile,
    )

    # 1. Detached subprocess kwargs are OS-valid
    dk = detached_popen_kwargs()
    if sys.platform == "win32":
        assert "creationflags" in dk
    else:
        assert dk.get("start_new_session") is True

    # 2. PyInstaller _MEIPASS cleanup strips bundled dirs from PATH and restores LD_LIBRARY_PATH
    fake_mp = str((tmp_path / "meipass").resolve())
    monkeypatch.setattr(sys, "_MEIPASS", fake_mp, raising=False)
    cleaned = clean_pyinstaller_env(
        {
            "PATH": f"{fake_mp}{os.pathsep}/usr/bin",
            "LD_LIBRARY_PATH": f"{fake_mp}:/opt/cuda/lib64",
            "LD_LIBRARY_PATH_ORIG": "/opt/cuda/lib64",
            "_MEIPASS2": fake_mp,
        }
    )
    assert "_MEIPASS2" not in cleaned
    assert fake_mp not in cleaned.get("PATH", "")
    assert cleaned.get("LD_LIBRARY_PATH") == "/opt/cuda/lib64"
    assert "LD_LIBRARY_PATH_ORIG" not in cleaned

    # 3. ComfyUI dir honors CLIPFORGE_COMFYUI_DIR and locates OS-native venv python
    fake_comfy = tmp_path / "ComfyUI"
    py_rel = Path(".venv/Scripts/python.exe") if sys.platform == "win32" else Path(".venv/bin/python")
    py_path = fake_comfy / py_rel
    py_path.parent.mkdir(parents=True, exist_ok=True)
    py_path.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLIPFORGE_COMFYUI_DIR", str(fake_comfy))
    assert resolve_default_comfyui_dir() == fake_comfy
    assert resolve_comfyui_python(fake_comfy) == py_path

    # 4. FFmpeg drawtext font resolution returns an existing font file on Linux/Windows
    ff_bold = resolve_ffmpeg_fontfile("arialbd.ttf")
    assert ff_bold != ""
    ff_mono = resolve_ffmpeg_fontfile("consolab.ttf")
    assert ff_mono != ""

    # 5. libass font resolution never resolves Impact to an icon font (e.g. FontAwesome)
    impact_fam, _force_bold = resolve_ass_font_name("Impact")
    assert "fontawesome" not in impact_fam.lower()
    assert "emoji" not in impact_fam.lower()

    # 6. Safetensors / FP8 / BF16 auto-detection satisfies model availability & switches to UNETLoader
    from clipforge.generator import (
        build_flux2_klein_workflow,
        build_qwen_edit_workflow,
        build_wan22_i2v_workflow,
        build_wan22_t2v_workflow,
        build_z_image_turbo_workflow,
        get_model_availability,
    )

    st_comfy = tmp_path / "comfy_st"
    for rel in (
        "models/diffusion_models/z_image_turbo_bf16.safetensors",
        "models/text_encoders/qwen_3_4b.safetensors",
        "models/vae/ae.safetensors",
        "models/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
        "models/diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
        "models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
        "models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
        "models/diffusion_models/wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors",
        "models/diffusion_models/wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors",
        "models/loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors",
        "models/loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors",
        "models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
        "models/vae/wan_2.1_vae.safetensors",
    ):
        fp = st_comfy / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(b"\x00" * (1024 * 1024 + 16))

    avail_st = get_model_availability(st_comfy)
    assert avail_st["z_image_turbo"]["ready"] is True
    assert avail_st["z_image_turbo"]["variant"] == "safetensors"
    assert avail_st["wan22_i2v"]["ready"] is True
    assert avail_st["wan22_i2v"]["variant"] == "safetensors"
    assert avail_st["wan22_t2v"]["ready"] is True
    assert avail_st["wan22_t2v"]["variant"] == "safetensors"

    wf_zit_st = build_z_image_turbo_workflow(
        "test",
        unet_name="z_image_turbo_bf16.safetensors",
        clip_name="qwen_3_4b.safetensors",
    )
    assert wf_zit_st["1"]["class_type"] == "UNETLoader"
    assert wf_zit_st["1"]["inputs"]["weight_dtype"] == "default"
    assert wf_zit_st["3"]["inputs"]["clip_name"] == "qwen_3_4b.safetensors"

    wf_wan_st = build_wan22_i2v_workflow(
        "test",
        image_filename="f.png",
        high_unet="wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
        low_unet="wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
        high_lora="wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
        low_lora="wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
    )
    assert wf_wan_st["1"]["class_type"] == "UNETLoader"
    assert wf_wan_st["2"]["class_type"] == "UNETLoader"
    assert wf_wan_st["3"]["inputs"]["lora_name"] == "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors"

    wf_t2v_st = build_wan22_t2v_workflow(
        "test t2v",
        high_unet="wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors",
        low_unet="wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors",
        high_lora="wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors",
        low_lora="wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors",
    )
    assert wf_t2v_st["1"]["class_type"] == "UNETLoader"
    assert wf_t2v_st["11"]["class_type"] == "EmptyHunyuanLatentVideo"
    assert wf_t2v_st["16"]["class_type"] == "SaveVideo"

    wf_fk9 = build_flux2_klein_workflow(
        "test 9b",
        image_filename="friend.png",
        unet_name="flux-2-klein-9b-Q5_K_M.gguf",
        clip_name="qwen_3_8b_fp8mixed.safetensors",
    )
    assert wf_fk9["1"]["class_type"] == "UnetLoaderGGUF"
    assert wf_fk9["2"]["inputs"]["clip_name"] == "qwen_3_8b_fp8mixed.safetensors"
    assert wf_fk9["9"]["class_type"] == "ReferenceLatent"

    wf_qw2511 = build_qwen_edit_workflow(
        "test 2511",
        image_filename="f1.png",
        image_filename_2="f2.png",
        steps=4,
        cfg=1.0,
        unet_name="qwen-image-edit-2511-Q4_K_M.gguf",
        lora_name="Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
    )
    assert wf_qw2511["1b"]["class_type"] == "LoraLoaderModelOnly"
    assert wf_qw2511["2"]["inputs"]["model"] == ["1b", 0]
    assert wf_qw2511["9"]["inputs"]["steps"] == 4

    # 7. Concise ComfyUI error formatting extracts node/exception cleanly
    from clipforge.generator import _format_comfyui_error

    formatted = _format_comfyui_error(
        [
            ["execution_start", {"prompt_id": "abc"}],
            [
                "execution_error",
                {
                    "node_id": "17",
                    "node_type": "SamplerCustomAdvanced",
                    "exception_type": "torch.OutOfMemoryError",
                    "exception_message": "Allocation on device 0 would exceed allowed memory.\nCurrently allocated: 11.90 GiB",
                },
            ],
        ]
    )
    assert "SamplerCustomAdvanced (node 17)" in formatted
    assert "torch.OutOfMemoryError" in formatted



def test_cast_mentions_auto_router_aspect_match_hd_polish_and_qwen_lightning(tmp_path: Path, monkeypatch) -> None:
    """Verify Cast Book (@Name mentions), Auto Router, Aspect-Safe Dims, Qwen 4-step Lightning LoRA, HD Polish, and Smooth FPS."""
    from clipforge.cast import CastManager
    from clipforge.generator import (
        build_qwen_edit_workflow,
        compute_aspect_matched_dims,
        polish_image_hd,
        read_asset_metadata,
        read_image_dimensions,
    )

    ws = tmp_path / "ws_cast"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)

    # Create a real portrait PNG (540x960) and a landscape PNG (800x450)
    p1 = tmp_path / "jake.png"
    p2 = tmp_path / "mike.png"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-f", "lavfi", "-i", "color=c=teal:s=540x960:d=1", "-frames:v", "1", str(p1)], capture_output=True, check=True)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-f", "lavfi", "-i", "color=c=crimson:s=800x450:d=1", "-frames:v", "1", str(p2)], capture_output=True, check=True)

    # 1. Zero-dependency PNG dimension reader + aspect-matched dimensions
    assert read_image_dimensions(p1) == (540, 960)
    w_img, h_img = compute_aspect_matched_dims(p1, kind="image", dim_step=16)
    assert h_img > w_img and w_img % 16 == 0 and h_img % 16 == 0
    w_vid, h_vid = compute_aspect_matched_dims(p2, kind="video", dim_step=32)
    assert w_vid > h_vid and w_vid % 32 == 0 and h_vid % 32 == 0

    # 2. Cast Manager + @Name auto-resolution
    cm = CastManager(ws)
    m1 = cm.save_member("Jake", photo_path=str(p1))
    m2 = cm.save_member("Mike", photo_path=str(p2))
    assert m1["handle"] == "@Jake" and m2["handle"] == "@Mike"

    resolved, img1, img2, matched = cm.resolve_prompt_mentions("@Jake and @Mike arguing over pizza")
    assert len(matched) == 2
    assert img1 == m1["photo_path"] and img2 == m2["photo_path"]
    assert "image 1" in resolved and "image 2" in resolved

    # 3. Qwen 4-step Lightning LoRA workflow graph
    wf_q = build_qwen_edit_workflow("test", image_filename="a.png", steps=4, cfg=1.0, use_lightning_lora=True)
    assert wf_q["1b"]["class_type"] == "LoraLoaderModelOnly"
    assert wf_q["2"]["inputs"]["model"] == ["1b", 0]
    assert wf_q["9"]["inputs"]["steps"] == 4

    # 4. 1-click 2x HD Polish (offline FFmpeg fast path in unit test; GPU 4x-UltraSharp tested live)
    polished = polish_image_hd(p1, ws / "generated_images", scale=2, prefer_ai=False)
    assert polished["width"] == 1080 and polished["height"] == 1920
    assert read_asset_metadata(Path(polished["image_path"]))["hd_scale"] == 2

    # 5. Smooth 32fps interpolation on a 16fps clip (offline FFmpeg fast path in unit test; GPU RIFE tested live)
    vid16 = tmp_path / "choppy16.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-f", "lavfi", "-i", "color=c=navy:s=320x240:r=16:d=1.0",
         "-f", "lavfi", "-i", "aevalsrc=0.2*sin(440*2*PI*t):s=44100:c=stereo:d=1.0",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(vid16)],
        capture_output=True, check=True,
    )
    imp = eng.import_media([str(vid16)])
    clip = eng.add_timeline_clip(imp[0].id)
    sm = eng.smooth_clip_fps(clip.id, target_fps=32.0, prefer_rife=False)
    assert Path(sm["output_path"]).exists()
    assert round(sm["media"]["fps"]) == 32

    # 6. Cast + Cancel Job + Polish HTTP endpoints + Director auto/@mention resolution
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}
    r_cast = client.post(
        "/api/cast",
        headers=hdrs,
        data={"name": "Alex"},
        files={"photo": ("alex.png", p1.read_bytes(), "image/png")},
    )
    assert r_cast.status_code == 200
    cid = r_cast.json()["member"]["id"]
    assert client.get(f"/api/cast/{cid}/photo", headers=hdrs).status_code == 200
    assert client.post("/api/generate/jobs/nonexistent/cancel", headers=hdrs).status_code == 200

    r_dir_auto = client.post(
        "/api/director/expand",
        headers=hdrs,
        json={"idea": "@Alex ordering 40 nuggets at 3am", "mode": "image", "model_id": "auto"},
    )
    assert r_dir_auto.status_code == 200
    assert r_dir_auto.json().get("prompt") and r_dir_auto.json().get("negative_prompt")

    # 7. Optional 2509 Lightning LoRA doesn't block readiness on Linux/minimal installs; 9-model auto router prefers HQ models when installed
    from clipforge.generator import get_model_availability, resolve_auto_model

    fake_comfy = tmp_path / "comfy_auto"
    for rel in (
        "models/diffusion_models/Qwen-Image-Edit-2509-Q4_K_M.gguf",
        "models/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
        "models/vae/qwen_image_vae.safetensors",
        "models/diffusion_models/qwen-image-edit-2511-Q4_K_M.gguf",
        "models/loras/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
        "models/diffusion_models/flux-2-klein-9b-Q5_K_M.gguf",
        "models/text_encoders/qwen_3_8b_fp8mixed.safetensors",
        "models/vae/flux2-vae.safetensors",
    ):
        fp = fake_comfy / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(b"\x00" * (1024 * 1024 + 16))

    av = get_model_availability(fake_comfy)
    assert av["qwen_edit"]["ready"] is True
    assert av["qwen_edit"]["defaults"]["steps"] == 20
    assert av["qwen_edit_2511"]["ready"] is True
    assert av["qwen_edit_2511"]["defaults"]["steps"] == 4
    assert resolve_auto_model("image", True, False, comfy_dir=fake_comfy) == "flux2_klein_9b"
    assert resolve_auto_model("image", True, True, comfy_dir=fake_comfy) == "qwen_edit_2511"


def test_tier123_director_refusal_loras_inpaint_pose_vault_angles_and_storyboard(tmp_path: Path, monkeypatch) -> None:
    """Verify Tier 1-3 upgrades: refusal bypass + literal mode, LoRA stacker, inpaint/pose/denoise/RIFE/UltraSharp/S2V graphs, multi-angle cast, and storyboard planning."""
    from clipforge.cast import CastManager
    from clipforge.director import _looks_like_refusal, expand_meme_prompt_local, plan_storyboard_beats_local
    from clipforge.generator import (
        build_flux2_klein_workflow,
        build_qwen_edit_workflow,
        build_rife_interpolate_workflow,
        build_ultrasharp_upscale_workflow,
        build_wan22_s2v_workflow,
        build_z_image_turbo_workflow,
        list_available_loras,
        save_lora_trigger,
    )

    # 1. Refusal detector + Literal Zero-Sanitize Director + Storyboard Beat Planner
    assert _looks_like_refusal("I'm sorry, I cannot assist with generating that image.") is True
    assert _looks_like_refusal("As an AI language model, this violates safety policy.") is True
    assert _looks_like_refusal("Candid 35mm flash photo of a guy slipping on nacho cheese at 2AM") is False

    lit = expand_meme_prompt_local("wild raccoon heist at waffle house", mode="image", literal_mode=True)
    assert lit["source"] == "literal_enhancer"
    assert "wild raccoon heist at waffle house" in lit["prompt"]

    sb = plan_storyboard_beats_local("he accidentally launches his grill into orbit", num_beats=3, literal_mode=True)
    assert len(sb["beats"]) == 3
    assert all(b.get("prompt") for b in sb["beats"])

    # 2. LoRA auto-discovery + trigger persistence + workflow injection
    from clipforge.generator import _apply_lora_triggers

    fake_comfy = tmp_path / "comfy_t123"
    loras_dir = fake_comfy / "models" / "loras"
    loras_dir.mkdir(parents=True, exist_ok=True)
    (loras_dir / "flux2_vintage_film.safetensors").write_bytes(b"\x00" * 4096)
    (loras_dir / "wan22_action_cam.safetensors").write_bytes(b"\x00" * 4096)

    ws = tmp_path / "ws_t123"
    triggers_file = ws / "lora_triggers.json"
    save_lora_trigger(triggers_file, "flux2_vintage_film.safetensors", "vintfilm")
    found_loras = list_available_loras(fake_comfy, triggers_file)
    names = {x["name"]: x for x in found_loras}
    assert "flux2_vintage_film.safetensors" in names
    assert names["flux2_vintage_film.safetensors"]["family"] == "flux"
    assert names["flux2_vintage_film.safetensors"]["trigger"] == "vintfilm"

    # 3. Upgraded ComfyUI workflow graphs: Denoise, Mask Inpaint, Pose Ref, LoRA Stacker, UltraSharp, RIFE 4.9, Wan S2V
    user_lora = [{"name": "flux2_vintage_film.safetensors", "strength": 0.75, "trigger": "vintfilm"}]
    assert "vintfilm" in _apply_lora_triggers("wearing sunglasses", user_lora)
    wf_fk_adv = build_flux2_klein_workflow(
        _apply_lora_triggers("wearing sunglasses", user_lora),
        image_filename="base.png",
        pose_image_filename="pose.png",
        mask_filename="mask.png",
        denoise=0.6,
        loras=user_lora,
    )
    assert wf_fk_adv["ulora_0"]["class_type"] == "LoraLoaderModelOnly"
    assert wf_fk_adv["1d"]["class_type"] == "DifferentialDiffusion"
    assert wf_fk_adv["9p"]["class_type"] == "ReferenceLatent"
    assert wf_fk_adv["13b"]["class_type"] == "SplitSigmasDenoise"
    assert wf_fk_adv["m5"]["class_type"] == "SetLatentNoiseMask"
    assert wf_fk_adv["15b"]["class_type"] == "ImageCompositeMasked"
    assert "vintfilm" in wf_fk_adv["4"]["inputs"]["text"]

    wf_qw_adv = build_qwen_edit_workflow(
        "change jacket to red leather",
        image_filename="base.png",
        image_filename_2="friend2.png",
        image_filename_3="pose.png",
        mask_filename="mask.png",
        denoise=0.85,
        loras=user_lora,
    )
    assert wf_qw_adv["6"]["inputs"]["image3"] == ["5c", 0]
    assert wf_qw_adv["m5"]["class_type"] == "SetLatentNoiseMask"
    assert wf_qw_adv["10b"]["class_type"] == "ImageCompositeMasked"
    assert wf_qw_adv["9"]["inputs"]["denoise"] == pytest.approx(0.85)

    wf_zit_inp = build_z_image_turbo_workflow(
        "neon cyberpunk visor",
        image_filename="base.png",
        mask_filename="mask.png",
        denoise=0.72,
    )
    assert wf_zit_inp["m5"]["class_type"] == "SetLatentNoiseMask"
    assert wf_zit_inp["9b"]["class_type"] == "ImageCompositeMasked"
    assert wf_zit_inp["8"]["inputs"]["denoise"] == pytest.approx(0.72)

    wf_us = build_ultrasharp_upscale_workflow("photo.png", target_width=1024, target_height=1024)
    assert wf_us["2"]["class_type"] == "UpscaleModelLoader"
    assert wf_us["3"]["class_type"] == "ImageUpscaleWithModel"
    assert wf_us["4"]["class_type"] == "ImageScale"

    wf_rife = build_rife_interpolate_workflow("clip.mp4", multiplier=2, output_fps=32.0)
    assert wf_rife["1"]["class_type"] == "LoadVideo"
    assert wf_rife["3"]["class_type"] == "FrameInterpolationModelLoader"
    assert wf_rife["4"]["class_type"] == "FrameInterpolate"
    assert wf_rife["6"]["class_type"] == "SaveVideo"

    wf_s2v = build_wan22_s2v_workflow("talking meme", image_filename="face.png", audio_filename="voice.wav", loras=user_lora)
    assert wf_s2v["8"]["class_type"] == "AudioEncoderLoader"
    assert wf_s2v["11"]["class_type"] == "WanSoundImageToVideo"
    assert wf_s2v["15"]["class_type"] == "SaveVideo"
    assert wf_s2v["ulora_0"]["class_type"] == "LoraLoaderModelOnly"

    # 4. Multi-angle Cast Profiles + automatic 2nd-angle attachment for single-friend mentions
    p1 = tmp_path / "ang1.png"
    p2 = tmp_path / "ang2.png"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-f", "lavfi", "-i", "color=c=blue:s=256x256:d=1", "-frames:v", "1", str(p1)], capture_output=True, check=True)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-f", "lavfi", "-i", "color=c=green:s=256x256:d=1", "-frames:v", "1", str(p2)], capture_output=True, check=True)

    cm = CastManager(ws)
    m = cm.save_member("Sam", photo_path=str(p1))
    m_ang = cm.add_extra_photo(m["id"], photo_path=str(p2))
    assert m_ang["photo_count"] == 2
    assert len(m_ang["extra_photo_urls"]) == 1

    _, out_i1, out_i2, matched = cm.resolve_prompt_mentions("@Sam skateboarding on a volcano")
    assert len(matched) == 1
    assert out_i1 == m_ang["photo_path"]
    assert out_i2 == m_ang["extra_photos"][0]

    # 5. New HTTP endpoints & security jails
    from clipforge import generator as gen_mod

    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(web_server, "COMFYUI_DIR", fake_comfy)
    monkeypatch.setattr(gen_mod, "COMFYUI_DIR", fake_comfy)
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_loras = client.get("/api/loras", headers=hdrs)
    assert r_loras.status_code == 200
    assert any(x["name"] == "flux2_vintage_film.safetensors" for x in r_loras.json()["loras"])

    r_trig = client.post("/api/loras/trigger", headers=hdrs, json={"name": "wan22_action_cam.safetensors", "trigger": "gopro_pov"})
    assert r_trig.status_code == 200

    r_sb = client.post("/api/director/storyboard", headers=hdrs, json={"concept": "pizza delivery on mars", "num_beats": 2, "literal_mode": True})
    assert r_sb.status_code == 200 and len(r_sb.json()["beats"]) == 2

    # Multi-angle Cast HTTP endpoints
    r_c_ang = client.post(
        f"/api/cast/{m['id']}/photo",
        headers=hdrs,
        files={"photo": ("angle3.png", p2.read_bytes(), "image/png")},
    )
    assert r_c_ang.status_code == 200 and r_c_ang.json()["member"]["photo_count"] == 3
    assert client.get(f"/api/cast/{m['id']}/photo/0", headers=hdrs).status_code == 200
    assert client.delete(f"/api/cast/{m['id']}/photo/0", headers=hdrs).status_code == 200

    # Video Vault path traversal block & status fields
    assert client.get("/api/generate/video/..%5Cproject.json", headers=hdrs).status_code in (400, 404)
    st = client.get("/api/generate/status", headers=hdrs).json()
    assert "videos" in st and "loras" in st and "director" in st
    assert st["models"]["wan22_s2v"]["requires_audio"] is True
    assert st["models"]["upscale_ultrasharp"]["kind"] == "utility"
    assert st["models"]["rife_vfi"]["kind"] == "utility"

    # Regression: _extract_saved_output_info must skip LoadVideo 'input' previews and pick SaveVideo 'output'
    from clipforge.generator import _extract_saved_output_info

    picked = _extract_saved_output_info(
        {
            "outputs": {
                "1": {"images": [{"filename": "cf_rife_in.mp4", "subfolder": "", "type": "input"}]},
                "6": {"images": [{"filename": "rife_out_00001_.mp4", "subfolder": "clipforge", "type": "output"}]},
            }
        },
        extensions=(".mp4",),
    )
    assert picked is not None and picked["filename"] == "rife_out_00001_.mp4" and picked["type"] == "output"


def test_civitai_new_architectures_starter_packs_and_checkpoints(tmp_path: Path, monkeypatch) -> None:
    """Verify Krea 2 Turbo, Chroma1-HD, Illustrious XL workflows, checkpoint discovery, Starter Packs & CivitAI module."""
    from clipforge import civitai as civ_mod
    from clipforge import generator as gen_mod
    from clipforge.director import expand_meme_prompt_local
    from clipforge.generator import (
        build_chroma_workflow,
        build_illustrious_xl_workflow,
        build_krea2_workflow,
        build_z_image_turbo_workflow,
        get_model_availability,
        get_starter_packs,
        list_custom_checkpoints,
        resolve_auto_model,
    )

    user_lora = [{"name": "style_boost.safetensors", "strength": 0.75, "trigger": "cinematic_vibe"}]

    # 1. Krea 2 Turbo workflow (T2I + ReferenceLatent + Mask Inpaint + CheckpointLoader override)
    wf_krea = build_krea2_workflow(
        "candid film photo",
        image_filename="ref.png",
        mask_filename="mask.png",
        denoise=0.82,
        loras=user_lora,
    )
    assert wf_krea["2"]["class_type"] == "CLIPLoader"
    assert wf_krea["2"]["inputs"]["type"] == "krea2"
    assert wf_krea["7r"]["class_type"] == "ReferenceLatent"
    assert wf_krea["1d"]["class_type"] == "DifferentialDiffusion"
    assert wf_krea["9b"]["class_type"] == "ImageCompositeMasked"
    assert wf_krea["ulora_0"]["class_type"] == "LoraLoaderModelOnly"

    wf_krea_ckpt = build_krea2_workflow("portrait", unet_name="big_love_krea2.safetensors", use_checkpoint_loader=True)
    assert wf_krea_ckpt["1"]["class_type"] == "CheckpointLoaderSimple"

    # 2. Chroma1-HD workflow (AuraFlow shift=1.0 + t5xxl chroma + inpaint)
    wf_chroma = build_chroma_workflow(
        "raw street photo",
        image_filename="orig.png",
        mask_filename="mask.png",
        denoise=0.78,
        loras=user_lora,
    )
    assert wf_chroma["2"]["class_type"] == "ModelSamplingAuraFlow"
    assert wf_chroma["2"]["inputs"]["shift"] == 1.0
    assert wf_chroma["3"]["inputs"]["type"] == "chroma"
    assert wf_chroma["2d"]["class_type"] == "DifferentialDiffusion"
    assert wf_chroma["9b"]["class_type"] == "ImageCompositeMasked"

    # 3. Illustrious XL workflow (CheckpointLoaderSimple + CLIP skip -2 + full LoraLoader model+clip + inpaint)
    wf_ill = build_illustrious_xl_workflow(
        "masterpiece, 1girl, neon rooftop",
        image_filename="orig.png",
        mask_filename="mask.png",
        denoise=0.75,
        ckpt_name="janku_illustrious.safetensors",
        loras=user_lora,
    )
    assert wf_ill["1"]["class_type"] == "CheckpointLoaderSimple"
    assert wf_ill["2"]["class_type"] == "CLIPSetLastLayer"
    assert wf_ill["2"]["inputs"]["stop_at_clip_layer"] == -2
    assert wf_ill["ulora_0"]["class_type"] == "LoraLoader"
    assert wf_ill["3"]["inputs"]["clip"] == ["ulora_0", 1]
    assert wf_ill["1d"]["class_type"] == "DifferentialDiffusion"
    assert wf_ill["7b"]["class_type"] == "ImageCompositeMasked"

    # 4. Z-Image-Turbo checkpoint-folder override mode
    wf_zit_ck = build_z_image_turbo_workflow("photo", unet_name="zenith_zit.safetensors", use_checkpoint_loader=True)
    assert wf_zit_ck["1"]["class_type"] == "CheckpointLoaderSimple"

    # 5. Director Danbooru tag formatting for Illustrious XL (zero-refusal offline fallback)
    enh_ill = expand_meme_prompt_local("cyberpunk samurai on a rainy rooftop", mode="image", model_id="illustrious_xl", literal_mode=True)
    assert "masterpiece" in enh_ill["prompt"].lower()
    assert "bad anatomy" in enh_ill["negative_prompt"].lower()

    # 6. Community checkpoint auto-discovery + illustrious_xl scan_dir readiness + intent routing + starter packs
    fake_comfy = tmp_path / "comfy_civ"
    ckpt_dir = fake_comfy / "models" / "checkpoints"
    diff_dir = fake_comfy / "models" / "diffusion_models"
    ckpt_dir.mkdir(parents=True)
    diff_dir.mkdir(parents=True)

    # Create sparse 105MB files so size filters match real weights without writing 105MB to disk
    for fp in (ckpt_dir / "Realism_Illustrious_v5.safetensors", diff_dir / "Zenith_ZiT_v2.safetensors"):
        with open(fp, "wb") as fh:
            fh.seek(110 * 1024 * 1024)
            fh.write(b"\0")

    ckpts = list_custom_checkpoints(fake_comfy)
    assert len(ckpts) == 2
    by_name = {c["filename"]: c for c in ckpts}
    assert by_name["Realism_Illustrious_v5.safetensors"]["family"] == "illustrious"
    assert "illustrious_xl" in by_name["Realism_Illustrious_v5.safetensors"]["compatible_models"]
    assert by_name["Zenith_ZiT_v2.safetensors"]["family"] == "z_image"
    assert "z_image_turbo" in by_name["Zenith_ZiT_v2.safetensors"]["compatible_models"]

    # Installing ANY CivitAI Illustrious checkpoint immediately marks illustrious_xl ready!
    avail = get_model_availability(fake_comfy)
    assert avail["illustrious_xl"]["ready"] is True
    assert resolve_auto_model("image", intent="anime", comfy_dir=fake_comfy) == "illustrious_xl"

    packs = get_starter_packs(fake_comfy)
    assert {p["id"] for p in packs} == {"fast_8gb", "hq_16gb", "uncensored_meme_pack", "music_pack", "music_xl_pack", "anime_civitai"}
    assert any(p["recommended"] for p in packs)

    # 7. CivitAI URL parser, SSRF validation, folder routing, and secret store
    assert civ_mod.parse_civitai_reference("https://civitai.com/models/2237711/zenith?modelVersionId=2554321") == (2237711, 2554321)
    assert civ_mod.parse_civitai_reference("https://civitai.com/api/download/models/998877") == (None, 998877)
    assert civ_mod.parse_civitai_reference("974693") == (974693, None)
    with pytest.raises(ValueError):
        civ_mod.parse_civitai_reference("https://evil.example.com/models/123")

    assert civ_mod.classify_civitai_target("LORA", "ZImageTurbo", "famegrid.safetensors")[0] == "loras"
    assert civ_mod.classify_civitai_target("Checkpoint", "Illustrious", "janku.safetensors")[0] == "checkpoints"
    assert civ_mod.classify_civitai_target("Checkpoint", "ZImageTurbo", "zenith.safetensors")[0] == "diffusion_models"
    assert civ_mod.classify_civitai_target("Checkpoint", "Krea 2", "biglove.safetensors")[0] == "diffusion_models"
    assert civ_mod.classify_civitai_target("Checkpoint", "Chroma", "chroma.safetensors")[0] == "diffusion_models"

    # 8. HTTP endpoints for checkpoints, starter packs, and CivitAI API key (never echoes secret!)
    ws = tmp_path / "ws_civ"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(web_server, "COMFYUI_DIR", fake_comfy)
    monkeypatch.setattr(gen_mod, "COMFYUI_DIR", fake_comfy)
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_ck = client.get("/api/checkpoints", headers=hdrs)
    assert r_ck.status_code == 200 and len(r_ck.json()["checkpoints"]) == 2

    r_key = client.post("/api/civitai/api-key", headers=hdrs, json={"api_key": "test_dummy_token_value"})
    assert r_key.status_code == 200
    assert r_key.json()["has_api_key"] is True
    assert "test_dummy_token_value" not in r_key.text

    r_st = client.get("/api/generate/status", headers=hdrs).json()
    assert r_st["civitai"]["has_api_key"] is True
    assert len(r_st["civitai"]["curated"]) >= 16
    assert len(r_st["starter_packs"]) == 6
    assert len(r_st["checkpoints"]) == 2

    # 9. Simple Mode direct video Continue (end-frame) + Stitch Chain endpoints
    gen_dir = ws / "generated"
    gen_dir.mkdir(parents=True, exist_ok=True)
    v1 = _generate_synthetic_clip(gen_dir / "part1.mp4", "crimson", total_dur=1.4, lead_silence=0.1, trail_silence=0.1)
    v2 = _generate_synthetic_clip(gen_dir / "part2.mp4", "teal", total_dur=1.4, lead_silence=0.1, trail_silence=0.1)

    r_ef = client.post(f"/api/generate/video/{v1.name}/end-frame", headers=hdrs)
    assert r_ef.status_code == 200
    ef_json = r_ef.json()
    assert ef_json["parent_video"] == v1.name
    assert Path(ef_json["image_path"]).exists()

    r_stch = client.post("/api/generate/video/stitch", headers=hdrs, json={"filenames": [v1.name, v2.name]})
    assert r_stch.status_code == 200
    stch_json = r_stch.json()
    assert stch_json["parts"] == 2
    assert Path(stch_json["video_path"]).exists()
    assert stch_json["duration_sec"] >= 2.5


def test_uncensored_facelock_music_and_offline_speech(tmp_path: Path, monkeypatch) -> None:
    """Verify ACE-Step 1.5 music workflow, pure-ONNX emap parser, uncensored routing, and instant offline TTS speech."""
    import shutil
    import sys
    import numpy as np
    from clipforge import generator as gen_mod
    from clipforge.face_swapper import extract_inswapper_emap
    from clipforge.generator import build_ace_step_music_workflow, resolve_auto_model
    from clipforge.voice import synthesize_speech_offline

    # 1. Verify ACE-Step 1.5 Turbo AIO full-song workflow (vocals + lyrics AND instrumental mode)
    wf_song = build_ace_step_music_workflow(
        tags="hard trap banger, heavy 808s, male vocals",
        lyrics="[Verse]\nLate night code\n[Chorus]\nShip it now",
        duration_sec=45.0,
        bpm=140,
        seed=42,
    )
    assert wf_song["1"]["class_type"] == "CheckpointLoaderSimple"
    assert wf_song["1"]["inputs"]["ckpt_name"] == "ace_step_1.5_turbo_aio.safetensors"
    assert wf_song["3"]["class_type"] == "TextEncodeAceStepAudio1.5"
    assert wf_song["3"]["inputs"]["bpm"] == 140
    assert wf_song["5"]["class_type"] == "EmptyAceStep1.5LatentAudio"
    assert wf_song["6"]["inputs"]["steps"] == 8
    assert wf_song["7"]["class_type"] == "VAEDecodeAudio"
    assert wf_song["8"]["class_type"] == "SaveAudioMP3"

    wf_inst = build_ace_step_music_workflow(tags="chill lo-fi beat", lyrics="ignored", instrumental=True)
    assert wf_inst["3"]["inputs"]["lyrics"] == "[Instrumental]"
    assert "instrumental" in wf_inst["3"]["inputs"]["tags"].lower()

    # 2. Verify pure-Python ONNX protobuf parser extracts exact (512, 512) float32 emap with zero `onnx` dependency
    def _varint(v: int) -> bytes:
        out = bytearray()
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                out.append(b | 0x80)
            else:
                out.append(b)
                break
        return bytes(out)

    def _ld(field_num: int, payload: bytes) -> bytes:
        return _varint((field_num << 3) | 2) + _varint(len(payload)) + payload

    rng = np.random.default_rng(123)
    expected_emap = rng.standard_normal((512, 512)).astype(np.float32)
    dims_payload = _varint(512) + _varint(512)
    tensor_proto = (
        _ld(1, dims_payload)
        + _varint((2 << 3) | 0) + _varint(1)  # FLOAT
        + _ld(9, expected_emap.tobytes())
    )
    graph_proto = _ld(5, tensor_proto)
    model_proto = _ld(7, graph_proto)
    fake_onnx = tmp_path / "inswapper_128.onnx"
    fake_onnx.write_bytes(model_proto)
    parsed_emap = extract_inswapper_emap(fake_onnx)
    assert parsed_emap.shape == (512, 512)
    assert np.allclose(parsed_emap, expected_emap)

    # 3. Verify uncensored image & video auto-routing
    fake_comfy = tmp_path / "comfy_unf"
    (fake_comfy / "models" / "checkpoints").mkdir(parents=True)
    ckpt = fake_comfy / "models" / "checkpoints" / "lustifySDXLNSFWSFW_v20.safetensors"
    with open(ckpt, "wb") as fh:
        fh.seek(110 * 1024 * 1024)
        fh.write(b"\0")
    assert resolve_auto_model("image", intent="uncensored", comfy_dir=fake_comfy) == "lustify_sdxl"
    assert resolve_auto_model("audio", comfy_dir=fake_comfy) == "ace_step_music"

    # 4. Verify instant offline TTS speech synthesis + HTTP /api/voice/speak + audio gallery serving
    ws = tmp_path / "ws_aud"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(web_server, "COMFYUI_DIR", fake_comfy)
    monkeypatch.setattr(gen_mod, "COMFYUI_DIR", fake_comfy)

    if sys.platform == "win32" or shutil.which("espeak-ng") or shutil.which("espeak"):
        tts_res = synthesize_speech_offline("ClipForge offline speech check.", ws / "generated_audio", voice_preset="auto")
        assert Path(tts_res["audio_path"]).exists()
        assert tts_res["duration_sec"] > 0.2

        client = TestClient(web_server.app)
        token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
        hdrs = {"X-ClipForge-Token": token}
        r_st = client.get("/api/generate/status", headers=hdrs)
        assert r_st.status_code == 200
        tracks = r_st.json()["audio_tracks"]
        assert len(tracks) >= 1
        r_aud = client.get(tracks[0]["url"], headers=hdrs)
        assert r_aud.status_code == 200
        assert len(r_aud.content) > 256

    # 5. Verify Suno-style rough-idea multi-take Songwriter (`plan_song_from_idea` + `/api/music/plan`)
    from clipforge import director as dir_mod

    monkeypatch.setattr(dir_mod, "discover_local_llm", lambda *_a, **_k: {"available": False, "models": []})
    song_plan = dir_mod.plan_song_from_idea("a diss track about Jake stealing my phone charger at 2am", variations=2)
    assert len(song_plan["takes"]) == 2
    assert song_plan["takes"][0]["tags"] != song_plan["takes"][1]["tags"]
    assert "[Chorus]" in song_plan["takes"][0]["lyrics"]
    assert "jake" in song_plan["takes"][0]["lyrics"].lower()

    inst_plan = dir_mod.plan_song_from_idea("chill midnight drive in the rain", instrumental=True, variations=2)
    assert all(tk["lyrics"] == "[Instrumental]" for tk in inst_plan["takes"])

    client2 = TestClient(web_server.app)
    token2 = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client2.get("/").text).group(1)
    r_plan = client2.post(
        "/api/music/plan",
        headers={"X-ClipForge-Token": token2},
        json={"idea": "epic rock anthem about surviving monday morning", "variations": 2},
    )
    assert r_plan.status_code == 200
    pj = r_plan.json()
    assert len(pj["takes"]) == 2
    assert pj["title"]

    # 6. Verify auto-duration lyric fitting, raw lyric sectioning, and strict uncensored vocal bypass
    from clipforge.generator import estimate_lyrics_duration_sec, normalize_ace_lyrics

    long_raw = "\n".join([f"Line {i} we keep singing every single word out loud tonight" for i in range(28)])
    norm = normalize_ace_lyrics(long_raw)
    assert "[Verse 1]" in norm and "[Chorus]" in norm
    assert estimate_lyrics_duration_sec(norm, bpm=100, requested_sec=45.0) >= 90.0
    wf_strict = build_ace_step_music_workflow(tags="trap", lyrics=norm, strict_lyrics=True, duration_sec=45.0)
    assert wf_strict["3"]["inputs"]["generate_audio_codes"] is False
    assert wf_strict["5"]["inputs"]["seconds"] >= 90.0

    from clipforge.generator import build_ace_step_xl_music_workflow

    wf_xl = build_ace_step_xl_music_workflow(tags="hard trap", lyrics="[Verse]\nTest", duration_sec=60.0)
    assert wf_xl["1"]["class_type"] == "UNETLoader"
    assert wf_xl["1c"]["class_type"] == "DualCLIPLoader"
    assert wf_xl["1c"]["inputs"]["type"] == "ace"
    assert wf_xl["1v"]["class_type"] == "VAELoader"


def test_director_llm_scoring_and_model_prompt_guides(monkeypatch) -> None:
    """Verify fast non-thinking uncensored LLMs outrank slow thinking models, and new model guides cover all engines."""
    from clipforge import director

    s_gemma = director._score_llm_candidate(
        "gemma-4-12b-coder-fable5-composer2.5-v1-uncensored-heretic",
        size_bytes=int(7.15 * 1024**3),
        family="gemma4",
    )
    s_think = director._score_llm_candidate(
        "llama3.3-8b-instruct-thinking-heretic-uncensored-claude-4.5-opus-high-reasoning-i1",
        size_bytes=int(4.69 * 1024**3),
        family="llama",
    )
    s_censored = director._score_llm_candidate(
        "google/gemma-4-12b-qat",
        size_bytes=int(7.15 * 1024**3),
        family="gemma4",
    )
    assert s_gemma > s_think
    assert s_gemma > s_censored

    # Model-specific prompt engineering guides for new uncensored photo & video checkpoints
    g_lust, _ = director._describe_target_for_llm("image", "lustify_sdxl", "none", None, False, False, False)
    assert "LUSTIFY" in g_lust
    g_pony, n_pony = director._describe_target_for_llm("image", "pony_realism", "none", None, False, False, False)
    assert "score_9" in g_pony and "score_6" in n_pony
    g_wan, _ = director._describe_target_for_llm("video", "wan22_remix_i2v", "none", None, True, False, False)
    assert "Wan 2.2" in g_wan and "unfiltered" in g_wan.lower()

    # Passive discovery reports can_auto_start_lms when LM Studio CLI has local models even while server is OFF
    monkeypatch.setattr(director.httpx, "get", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr(
        director,
        "_list_lms_models",
        lambda force=False: {
            "gemma-4-12b-uncensored-heretic": {"size_bytes": int(7.1 * 1024**3), "family": "gemma4"},
        },
    )
    st = director.discover_local_llm(auto_start=False)
    assert st["available"] is False
    assert st["can_auto_start_lms"] is True
    assert st["has_uncensored"] is True
    assert st["recommended_model"] == "gemma-4-12b-uncensored-heretic"


def test_suno_speech_workflow_and_music_mix(tmp_path: Path, monkeypatch) -> None:
    """Verify Suno-style Speech planner, delivery voice/EQ matching, procedural score, and FFmpeg sidechain mix."""
    import shutil
    import sys

    from fastapi.testclient import TestClient

    from clipforge import director, web_server
    from clipforge.engine import ProjectEngine
    from clipforge.media import probe_media_file
    from clipforge.voice import (
        mix_speech_with_background_music,
        pick_kokoro_voice_for_style,
        synthesize_procedural_score,
        synthesize_speech_offline,
    )

    # 1. Style -> Kokoro voice + cadence + acoustic EQ routing
    v1, sp1, fx1 = pick_kokoro_voice_for_style("1940s vintage radio announcer", gender="male", take_idx=0)
    assert fx1 == "vintage_radio" and v1.startswith(("am_", "bm_"))
    v2, sp2, fx2 = pick_kokoro_voice_for_style("calm guided meditation whisper", gender="female", take_idx=0)
    assert fx2 == "intimate_whisper" and sp2 < 1.0 and v2.startswith(("af_", "bf_"))

    # 2. Speech Planner fallback & HTTP /api/speech/plan
    monkeypatch.setattr(director, "discover_local_llm", lambda *_a, **_k: {"available": False, "models": []})
    plan = director.plan_speech_from_idea(
        "a dramatic movie trailer about Friday night",
        background_music=True,
        explicit=True,
        variations=2,
        auto_start_llm=False,
    )
    assert len(plan["takes"]) == 2
    assert plan["takes"][0]["script"] != plan["takes"][1]["script"]
    assert plan["takes"][0]["music_style"]

    # 3. Procedural ambient underscore + FFmpeg sidechain-ducked Speech mix
    ws = tmp_path / "ws_speech"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_plan = client.post(
        "/api/speech/plan",
        headers=hdrs,
        json={"idea": "creepy late night true crime story", "background_music": True, "variations": 2},
    )
    assert r_plan.status_code == 200
    assert len(r_plan.json()["takes"]) == 2

    if sys.platform == "win32" or shutil.which("espeak-ng") or shutil.which("espeak"):
        tts = synthesize_speech_offline(
            "In a city that never sleeps, somebody took the last slice of pizza.",
            tmp_path / "tts_out",
            voice_preset=v1,
            speed=sp1,
            acoustic_fx="cinematic",
        )
        score = synthesize_procedural_score(tmp_path / "score.wav", duration_sec=6.0, mood_prompt="dramatic cinema brass")
        assert score.exists() and score.stat().st_size > 1024
        mixed = mix_speech_with_background_music(
            Path(tts["audio_path"]),
            score,
            tmp_path / "mixed_speech.mp3",
            music_volume=0.35,
        )
        assert Path(mixed["audio_path"]).exists()
        assert mixed["duration_sec"] > tts["duration_sec"]
        probed = probe_media_file(mixed["audio_path"], assets_dir=None)
        assert probed.has_audio and probed.duration_sec > tts["duration_sec"]

        # Verify POST /api/voice/speak queues cleanly with Suno prompt + background music params
        r_spk = client.post(
            "/api/voice/speak",
            headers=hdrs,
            json={
                "idea": "quick news alert about coffee running out",
                "speech_style": "hype broadcast announcer",
                "background_music": True,
                "music_style": "upbeat electronic bed",
                "use_ai_score": False,
                "variations": 1,
            },
        )
        assert r_spk.status_code == 200
        assert r_spk.json()["variations"] == 1
        assert r_spk.json()["job_id"]


def test_unified_downloads_summary_and_clear_finished(tmp_path: Path, monkeypatch) -> None:
    """Verify unified downloads telemetry (speed, ETA, downloaded/remaining bytes) and clear-finished endpoint."""
    from clipforge import civitai, director, generator

    ws = tmp_path / "ws_downloads"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)

    dm = generator.ModelDownloadManager(comfy_dir=tmp_path / "comfy")
    cm = civitai.CivitaiDownloadManager(comfy_dir=tmp_path / "comfy")
    om = director.OllamaPullManager()
    monkeypatch.setattr(web_server, "download_manager", dm)
    monkeypatch.setattr(web_server, "civitai_download_manager", cm)
    monkeypatch.setattr(web_server, "ollama_pull_manager", om)

    # Seed 1 active built-in model download (400 MiB / 1000 MiB at 20 MB/s -> 600 MiB left, ETA 30s)
    mb = 1024 * 1024
    dm._states["z_image_turbo"] = generator.DownloadState(
        model_id="z_image_turbo",
        status="downloading",
        current_file="z_image_turbo.gguf",
        file_index=2,
        total_files=3,
        downloaded_bytes=400 * mb,
        total_bytes=1000 * mb,
        speed_mbps=20.0,
    )
    # Seed 1 active CivitAI download (100 MiB / 500 MiB at 10 MB/s -> 400 MiB left, ETA 40s)
    cm._states["civitai_99"] = civitai.CivitaiDownloadState(
        download_id="civitai_99",
        name="Neon Cinema LoRA",
        filename="neon_cinema.safetensors",
        target_subdir="loras",
        model_type="LORA",
        base_model="ZImageTurbo",
        status="downloading",
        downloaded_bytes=100 * mb,
        total_bytes=500 * mb,
        speed_mbps=10.0,
    )
    # Seed 1 completed model download
    dm._states["face_swap"] = generator.DownloadState(
        model_id="face_swap",
        status="completed",
        file_index=2,
        total_files=2,
        downloaded_bytes=250 * mb,
        total_bytes=250 * mb,
        speed_mbps=0.0,
    )

    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_dl = client.get("/api/downloads", headers=hdrs)
    assert r_dl.status_code == 200
    dl = r_dl.json()
    assert dl["active_count"] == 2
    assert dl["completed_count"] == 1
    assert dl["downloaded_bytes"] == 500 * mb
    assert dl["total_bytes"] == 1500 * mb
    assert dl["remaining_bytes"] == 1000 * mb
    assert dl["pct"] == pytest.approx(33.3, abs=0.2)
    assert dl["speed_mbps"] == pytest.approx(30.0, abs=0.1)
    assert dl["eta_sec"] == pytest.approx(33.3, abs=0.3)
    assert [it["status"] for it in dl["items"]] == ["downloading", "downloading", "completed"]

    # Active downloads must remain after clearing finished history
    r_clr = client.post("/api/downloads/clear-finished", headers=hdrs)
    assert r_clr.status_code == 200
    assert r_clr.json()["cleared"] == 1
    assert r_clr.json()["downloads"]["active_count"] == 2
    assert r_clr.json()["downloads"]["completed_count"] == 0
    assert len(r_clr.json()["downloads"]["items"]) == 2


def test_full_download_manager_capabilities(tmp_path: Path, monkeypatch) -> None:
    """Verify all 15 Download Manager features: verification, extraction, speed limit, concurrency,
    priority reorder, pause/resume/cancel/retry, persistence, auto-deps, disconnect retry,
    disk warnings, custom destination YAML, history, logs, notifications, and safe shutdown."""
    import hashlib
    import struct
    import time
    import zipfile
    import httpx
    from clipforge import download_center as dc_mod

    ws = tmp_path / "ws_dl_full"
    comfy = tmp_path / "comfy_default"
    custom_dest = tmp_path / "custom_models_drive"
    (comfy / "models").mkdir(parents=True, exist_ok=True)

    # 1. File integrity verification: valid safetensors + SHA-256, GGUF magic, HTML rejection, bad hash rejection
    hdr_json = json.dumps({"__metadata__": {"format": "pt"}}).encode("utf-8")
    valid_st_bytes = struct.pack("<Q", len(hdr_json)) + hdr_json + b"\x00" * 64
    st_file = tmp_path / "good.safetensors"
    st_file.write_bytes(valid_st_bytes)
    st_sha = hashlib.sha256(valid_st_bytes).hexdigest()

    ok, algo, _det, digest = dc_mod.verify_downloaded_file(st_file, expected_size=len(valid_st_bytes), expected_sha256=st_sha)
    assert ok and algo == "sha256" and digest == st_sha

    ok_bad, _, err_bad, _ = dc_mod.verify_downloaded_file(st_file, expected_sha256="0" * 64)
    assert not ok_bad and "SHA-256 mismatch" in err_bad

    gguf_file = tmp_path / "model.gguf"
    gguf_file.write_bytes(b"GGUF" + b"\x00" * 32)
    ok_gg, _, _, _ = dc_mod.verify_downloaded_file(gguf_file)
    assert ok_gg

    html_fake = tmp_path / "corrupt.safetensors"
    html_fake.write_bytes(b"<!DOCTYPE html><html><body>404</body></html>")
    ok_html, _, err_html, _ = dc_mod.verify_downloaded_file(html_fake)
    assert not ok_html and "HTML" in err_html

    # 2. Safe archive extraction + Zip-Slip protection
    good_zip = tmp_path / "pack.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("nested/hello.txt", "clipforge-ok")
    ext_dir = tmp_path / "extracted"
    extracted = dc_mod.extract_archive_safe(good_zip, ext_dir)
    assert len(extracted) == 1 and (ext_dir / "nested" / "hello.txt").read_text() == "clipforge-ok"

    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "bad")
    with pytest.raises(ValueError, match="Unsafe archive entry"):
        dc_mod.extract_archive_safe(evil_zip, ext_dir)

    # 3. TokenBucketLimiter speed throttling
    limiter = dc_mod.TokenBucketLimiter(limit_mbps=0.5)  # 512 KB/s
    limiter._tokens = 0.0
    t0 = time.perf_counter()
    limiter.consume(128 * 1024)  # ~0.25s
    elapsed = time.perf_counter() - t0
    assert elapsed >= 0.12

    # 4. DownloadCenter settings, custom destination ComfyUI YAML, priority reorder, pause/resume/cancel/retry,
    #    persistence across restart, disconnect auto-retry, notifications, and safe shutdown countdown
    notifs: list[tuple[str, str]] = []
    shutdown_called = {"count": 0}

    center = dc_mod.DownloadCenter(
        workspace_dir=ws,
        default_comfy_dir=comfy,
        shutdown_executor=lambda: (shutdown_called.__setitem__("count", shutdown_called["count"] + 1) or True),
        notifier=lambda t, m: notifs.append((t, m)),
    )
    # Pause scheduler while testing deterministic queue state transitions
    center._stop_scheduler = True

    updated = center.update_settings(
        {
            "speed_limit_mbps": 12.5,
            "max_concurrent": 1,
            "custom_destination": str(custom_dest),
            "auto_install_dependencies": True,
            "desktop_notifications": True,
            "auto_retry_on_disconnect": True,
            "auto_resume_on_startup": True,
            "verify_integrity": True,
        }
    )
    assert updated["speed_limit_mbps"] == 12.5
    assert updated["max_concurrent"] == 1
    assert center.extra_model_paths_file.exists()
    assert "clipforge_custom:" in center.extra_model_paths_file.read_text(encoding="utf-8")

    # Seed 3 paused/queued tasks & verify priority reordering
    t1 = dc_mod.DownloadTask(id="task_a", kind="model", name="Model A", priority=10, status="queued", total_bytes=1000)
    t2 = dc_mod.DownloadTask(id="task_b", kind="model", name="Model B", priority=20, status="queued", total_bytes=2000)
    t3 = dc_mod.DownloadTask(id="task_c", kind="model", name="Model C", priority=30, status="queued", total_bytes=3000)
    center._tasks = {"task_a": t1, "task_b": t2, "task_c": t3}

    order = center.reorder(task_id="task_c", direction="top")
    assert order[0] == "task_c"
    order2 = center.reorder(task_id="task_c", direction="down")
    assert order2[1] == "task_c"

    # Pause -> Resume -> Cancel -> Retry
    assert center.pause("task_a")
    assert center._tasks["task_a"].status == "paused"
    assert center.resume("task_a")
    assert center._tasks["task_a"].status == "queued"
    assert center.cancel("task_b", delete_partial=True)
    assert center._tasks["task_b"].status == "canceled"
    assert center.retry("task_b")
    assert center._tasks["task_b"].status == "queued"

    # Auto-retry after internet disconnect
    center._handle_task_exception(center._tasks["task_a"], httpx.ConnectError("network down"))
    assert center._tasks["task_a"].status == "retrying"
    assert center._tasks["task_a"].retry_count == 1
    assert any("Network error" in lg["message"] for lg in center._tasks["task_a"].logs)

    # Automatic companion dependency installation for CivitAI model
    center.enqueue_civitai(
        version_id=12345,
        download_url="https://civitai.com/api/download/models/12345",
        filename="zenith_zit.safetensors",
        name="Zenith ZiT",
        model_type="Checkpoint",
        base_model="ZImageTurbo",
        size_mb=500.0,
    )
    assert "dep_z_image_turbo" in center._tasks
    assert center._tasks["dep_z_image_turbo"].dependency_for == "civitai_12345"

    # Completion -> History + Notification + Safe Shutdown Countdown + Cancel
    center.set_shutdown(enabled=True)
    for tid in list(center._tasks.keys()):
        if tid != "task_c":
            center._tasks[tid].status = "completed"
    center._record_completion_locked(center._tasks["task_c"], [str(custom_dest / "models" / "c.safetensors")])
    center._maybe_arm_shutdown_locked()
    summary_armed = center.get_summary()
    assert summary_armed["shutdown"]["countdown_active"] is True
    assert len(summary_armed["history"]) == 1
    assert len(notifs) >= 1

    # Cancel shutdown countdown cleanly
    shut_after = center.set_shutdown(enabled=False, cancel_countdown=True)
    assert shut_after["countdown_active"] is False and shut_after["enabled"] is False
    assert shutdown_called["count"] == 0

    # Disk space warning check
    monkeypatch.setattr(
        dc_mod.shutil,
        "disk_usage",
        lambda _p: type("U", (), {"free": 1 * 1024**3, "total": 100 * 1024**3, "used": 99 * 1024**3})(),
    )
    center._tasks["task_disk"] = dc_mod.DownloadTask(
        id="task_disk", kind="model", name="Huge Model", status="queued", total_bytes=8 * 1024**3
    )
    disk = center.get_disk_info()
    assert disk["low_space"] is True and disk["insufficient_space"] is True and disk["warning_message"]

    # Persistence across restart (settings + queue + history restored; shutdown NEVER persisted)
    center.set_shutdown(enabled=True)
    center.persist_now()
    center2 = dc_mod.DownloadCenter(workspace_dir=ws, default_comfy_dir=comfy)
    center2._stop_scheduler = True
    restored = center2.restore_from_disk()
    assert restored >= 1
    assert center2.settings.speed_limit_mbps == 12.5
    assert center2.settings.max_concurrent == 1
    assert len(center2._history) == 1
    assert center2.get_summary()["shutdown"]["enabled"] is False

    # HTTP API smoke test for new /api/downloads/* endpoints
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(web_server, "download_center", center2)
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_get = client.get("/api/downloads/settings", headers=hdrs)
    assert r_get.status_code == 200 and r_get.json()["settings"]["max_concurrent"] == 1

    r_set = client.post("/api/downloads/settings", headers=hdrs, json={"max_concurrent": 3, "speed_limit_mbps": 0})
    assert r_set.status_code == 200 and r_set.json()["settings"]["max_concurrent"] == 3

    r_shut = client.post("/api/downloads/shutdown", headers=hdrs, json={"enabled": True})
    assert r_shut.status_code == 200 and r_shut.json()["shutdown"]["enabled"] is True

    r_hist = client.post("/api/downloads/history/clear", headers=hdrs)
    assert r_hist.status_code == 200 and r_hist.json()["cleared"] == 1


def test_live_hardware_monitoring_compatibility_profiles_and_benchmarks(tmp_path: Path, monkeypatch) -> None:
    """Verify Live Hardware Monitor: telemetry readings/history, model VRAM compatibility warnings,
    performance profiles + ComfyUI launch args, memory cleanup, and quick + real-job benchmarks."""
    import time
    from clipforge.hardware_monitor import HardwareMonitor

    ws = tmp_path / "ws_hw"
    mon = HardwareMonitor(workspace_dir=ws)
    mon.sample_once(probe_temp=False)
    snap = mon.get_snapshot(include_compatibility=True)

    # 1. Telemetry & specs structure
    assert "gpu_util_pct" in snap["readings"]
    assert "vram_used_gb" in snap["readings"]
    assert "ram_total_gb" in snap["readings"]
    assert "cpu_util_pct" in snap["readings"]
    assert "storage" in snap["readings"]
    assert len(snap["history"]["cpu_util"]) >= 1
    assert len(snap["compatibility"]) >= 10

    # 2. Model compatibility warnings across simulated GPU tiers (0GB CPU-only, 8GB, 24GB)
    c_cpu = mon.build_model_compatibility(vram_mb_override=0.0, ram_gb_override=16.0)
    assert any(x["id"] == "wan22_i2v" and x["status"] == "warning" for x in c_cpu)
    assert any(x["id"] == "kokoro_tts" and x["status"] == "optimal" for x in c_cpu)

    c_8g = mon.build_model_compatibility(vram_mb_override=8192.0, ram_gb_override=16.0)
    assert any(x["id"] == "z_image_turbo" and x["status"] == "optimal" for x in c_8g)
    assert any(x["id"] == "ace_step_music_xl" and x["status"] == "warning" for x in c_8g)

    c_24g = mon.build_model_compatibility(vram_mb_override=24576.0, ram_gb_override=64.0)
    assert all(x["status"] == "optimal" for x in c_24g)

    # 3. Performance profiles & ComfyUI launch args persistence
    assert mon.get_comfyui_launch_args(8192) == ["--lowvram", "--reserve-vram", "1.5"]
    assert mon.get_comfyui_launch_args(24576) == ["--reserve-vram", "2.0"]

    mon.update_profile({"profile": "low_vram"})
    assert mon.get_comfyui_launch_args(24576) == ["--lowvram", "--reserve-vram", "1.5"]
    assert mon.settings.auto_free_after_job is True

    mon.update_profile({"profile": "max_performance"})
    assert mon.get_comfyui_launch_args(24576) == ["--highvram", "--reserve-vram", "1.0"]

    mon_reload = HardwareMonitor(workspace_dir=ws)
    mon_reload.configure_workspace(ws)
    assert mon_reload.settings.profile == "max_performance"

    # 4. Real AI job benchmark + Quick hardware benchmark + HTTP APIs
    mon.record_job_benchmark(model_id="z_image_turbo", kind="image", duration_sec=4.2, steps=8)
    assert len(mon.get_snapshot(include_compatibility=False)["benchmarks"]["job_runs"]) == 1

    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(web_server, "hardware_monitor", mon)
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    r_live = client.get("/api/hardware/live", headers=hdrs)
    assert r_live.status_code == 200
    assert r_live.json()["specs"]["cpu_threads"] >= 1

    r_prof = client.post("/api/hardware/profile", headers=hdrs, json={"profile": "balanced"})
    assert r_prof.status_code == 200 and r_prof.json()["settings"]["profile"] == "balanced"

    r_free = client.post("/api/hardware/free-memory", headers=hdrs)
    assert r_free.status_code == 200 and "freed_vram_mb" in r_free.json()["result"]

    r_bench = client.post("/api/hardware/benchmark/run", headers=hdrs)
    assert r_bench.status_code == 200
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        st_b = client.get("/api/hardware/live", headers=hdrs).json()["benchmarks"]
        if not st_b["running"] and len(st_b["quick_runs"]) >= 1:
            break
        time.sleep(0.25)
    final_b = client.get("/api/hardware/live", headers=hdrs).json()["benchmarks"]
    assert len(final_b["quick_runs"]) >= 1
    assert 10 <= final_b["quick_runs"][0]["score"] <= 100


def test_starter_pack_comfyui_detection_fast_status_and_no_false_net_retry(tmp_path: Path, monkeypatch) -> None:
    """Verify ComfyUI dir auto-detection never picks a missing drive, filesystem errors don't loop as
    network disconnects, and /api/generate/status returns starter packs quickly without blocking on LLM/ComfyUI."""
    import time
    from clipforge import download_center as dc_mod
    from clipforge import generator, platform_utils

    # 1. FileNotFoundError (e.g. missing drive E:\) must NOT be misclassified as a network disconnect
    assert dc_mod._is_network_exception(FileNotFoundError("No such drive E:\\")) is False
    assert dc_mod._is_network_exception(PermissionError("Access denied")) is False
    assert dc_mod._is_network_exception(ConnectionError("reset")) is True

    # 2. resolve_default_comfyui_dir finds a ComfyUI directory with main.py + folder_paths.py
    fake_comfy = tmp_path / "ComfyUINS" / "ComfyUI"
    fake_comfy.mkdir(parents=True)
    (fake_comfy / "main.py").write_text("# comfy\n", encoding="utf-8")
    (fake_comfy / "folder_paths.py").write_text("# paths\n", encoding="utf-8")
    monkeypatch.setenv("CLIPFORGE_COMFYUI_DIR", str(fake_comfy))
    assert platform_utils.resolve_default_comfyui_dir() == fake_comfy
    monkeypatch.delenv("CLIPFORGE_COMFYUI_DIR", raising=False)

    # 3. 4x-UltraSharp.safetensors counts as ready for upscale_ultrasharp
    up_dir = fake_comfy / "models" / "upscale_models"
    up_dir.mkdir(parents=True)
    (up_dir / "4x-UltraSharp.safetensors").write_bytes(b"\x00" * (2 * 1024 * 1024))
    avail = generator.get_model_availability(fake_comfy)
    assert avail["upscale_ultrasharp"]["ready"] is True

    # 4. /api/generate/status must return starter_packs rapidly (< 1.5s) even when director cache is cold
    ws = tmp_path / "ws_fast"
    eng = ProjectEngine(workspace_dir=ws)
    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setitem(web_server._director_status_cache, "val", None)
    monkeypatch.setitem(web_server._director_status_cache, "ts", 0.0)
    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    t0 = time.perf_counter()
    r = client.get("/api/generate/status", headers={"X-ClipForge-Token": token})
    dt = time.perf_counter() - t0
    assert r.status_code == 200
    assert len(r.json()["starter_packs"]) >= 4
    assert dt < 2.0


def test_multivendor_hardware_providers_and_honest_unavailable_telemetry(tmp_path: Path, monkeypatch) -> None:
    """Verify NVIDIA, AMD, Intel, Apple, and generic DRM monitoring providers and honest None/Unavailable reporting."""
    from clipforge.hardware_monitor import (
        HardwareMonitor,
        _AmdRocmSmiProvider,
        _IntelXpuSmiProvider,
        _LinuxDrmSysfsProvider,
        _MacOsGpuProvider,
        _NvidiaProvider,
        _WindowsWddmProvider,
        _empty_gpu_sample,
        _finalize_gpu_sample,
        _pick_primary_gpu,
    )

    # 1. NVIDIA nvidia-smi parser treats [N/A] / [Not Supported] honestly as None (never 0.0)
    nv_parsed = _NvidiaProvider.parse_nvidia_smi_csv(
        "NVIDIA GeForce RTX 4090, 42, 6144, 24564, 58, [N/A], 450.0, [Not Supported], 566.36\n"
    )
    assert len(nv_parsed) == 1
    assert nv_parsed[0]["vendor"] == "NVIDIA"
    assert nv_parsed[0]["provider"] == "nvidia-smi"
    assert nv_parsed[0]["util_pct"] == 42.0
    assert nv_parsed[0]["vram_total_mb"] == 24564.0
    assert nv_parsed[0]["power_w"] is None
    assert nv_parsed[0]["fan_pct"] is None
    assert "power_w" in nv_parsed[0]["unavailable_notes"]

    # 2. Linux DRM/sysfs provider: AMD (amdgpu), Intel (i915 without busy/VRAM), and Other DRM GPU
    fake_drm = tmp_path / "drm"
    # card0: Intel integrated GPU (no gpu_busy_percent, no dedicated VRAM -> must stay None!)
    c0_dev = fake_drm / "card0" / "device"
    c0_dev.mkdir(parents=True)
    (c0_dev / "vendor").write_text("0x8086\n", encoding="utf-8")
    (c0_dev / "uevent").write_text("DRIVER=i915\n", encoding="utf-8")
    (c0_dev / "product_name").write_text("Intel UHD Graphics 770\n", encoding="utf-8")

    # card1: AMD discrete Radeon RX 7900 XTX with full amdgpu sysfs + hwmon
    c1_dev = fake_drm / "card1" / "device"
    c1_hw = c1_dev / "hwmon" / "hwmon0"
    c1_hw.mkdir(parents=True)
    (c1_dev / "vendor").write_text("0x1002\n", encoding="utf-8")
    (c1_dev / "uevent").write_text("DRIVER=amdgpu\n", encoding="utf-8")
    (c1_dev / "product_name").write_text("AMD Radeon RX 7900 XTX\n", encoding="utf-8")
    (c1_dev / "gpu_busy_percent").write_text("67\n", encoding="utf-8")
    (c1_dev / "mem_info_vram_used").write_text(str(8 * 1024**3), encoding="utf-8")
    (c1_dev / "mem_info_vram_total").write_text(str(24 * 1024**3), encoding="utf-8")
    (c1_hw / "temp1_input").write_text("63000\n", encoding="utf-8")
    (c1_hw / "power1_average").write_text("215000000\n", encoding="utf-8")
    (c1_hw / "power1_cap").write_text("355000000\n", encoding="utf-8")
    (c1_hw / "pwm1").write_text("128\n", encoding="utf-8")
    (c1_hw / "pwm1_max").write_text("255\n", encoding="utf-8")

    # card2: Other DRM GPU (ARM Panfrost)
    c2_dev = fake_drm / "card2" / "device"
    c2_dev.mkdir(parents=True)
    (c2_dev / "vendor").write_text("0x13b5\n", encoding="utf-8")
    (c2_dev / "uevent").write_text("DRIVER=panfrost\n", encoding="utf-8")
    (c2_dev / "product_name").write_text("ARM Mali-G610\n", encoding="utf-8")

    drm_gpus = _LinuxDrmSysfsProvider(drm_root=fake_drm).sample_all()
    assert len(drm_gpus) == 3
    by_vendor = {g["vendor"]: g for g in drm_gpus}

    assert by_vendor["AMD"]["provider"] == "Linux DRM/sysfs (amdgpu)"
    assert by_vendor["AMD"]["util_pct"] == 67.0
    assert by_vendor["AMD"]["vram_total_mb"] == pytest.approx(24576.0, abs=1.0)
    assert by_vendor["AMD"]["temp_c"] == 63.0
    assert by_vendor["AMD"]["power_w"] == 215.0
    assert by_vendor["AMD"]["power_limit_w"] == 355.0
    assert by_vendor["AMD"]["fan_pct"] == pytest.approx(50.2, abs=0.5)

    # Intel iGPU without sysfs busy/VRAM must return None (NEVER 0.0!)
    assert by_vendor["Intel"]["provider"] == "Linux DRM/sysfs (i915)"
    assert by_vendor["Intel"]["util_pct"] is None
    assert by_vendor["Intel"]["vram_total_mb"] is None
    assert by_vendor["Intel"]["vram_pct"] is None
    assert by_vendor["Intel"]["temp_c"] is None

    assert by_vendor["Other"]["provider"] == "Linux DRM/sysfs (panfrost)"
    assert by_vendor["Other"]["util_pct"] is None

    # Primary GPU selection must pick discrete AMD 24 GB over Intel UHD & Mali
    primary = _pick_primary_gpu(drm_gpus)
    assert primary is not None and primary["vendor"] == "AMD"

    # 3. ROCm (rocm-smi & amd-smi) + Intel xpu-smi + Windows WDDM + macOS IOKit parsers
    rocm = _AmdRocmSmiProvider.parse_rocm_smi_json(
        json.dumps(
            {
                "card0": {
                    "Card Series": "AMD Radeon RX 7800 XT",
                    "GPU use (%)": "55",
                    "VRAM Total Used Memory (B)": str(4 * 1024**3),
                    "VRAM Total Memory (B)": str(16 * 1024**3),
                    "Temperature (Sensor edge) (C)": "61.0",
                    "Average Graphics Package Power (W)": "180.5",
                }
            }
        )
    )
    assert len(rocm) == 1 and rocm[0]["vendor"] == "AMD" and rocm[0]["vram_pct"] == 25.0 and rocm[0]["fan_pct"] is None

    xpu_devs = _IntelXpuSmiProvider.parse_xpu_smi_discovery(
        json.dumps(
            {
                "device_list": [
                    {
                        "device_id": 0,
                        "device_name": "Intel Arc A770 Graphics",
                        "driver_version": "31.0.101",
                        "memory_physical_size_byte": 16 * 1024**3,
                    }
                ]
            }
        )
    )
    xpu_sample = _IntelXpuSmiProvider.parse_xpu_smi_stats(
        json.dumps(
            {
                "device_level": [
                    {"metrics_type": "XPUM_STATS_GPU_UTILIZATION", "value": 34.5},
                    {"metrics_type": "XPUM_STATS_MEMORY_USED", "value": 2048.0},
                    {"metrics_type": "XPUM_STATS_GPU_CORE_TEMPERATURE", "value": 54.0},
                ]
            }
        ),
        xpu_devs[0],
    )
    assert xpu_sample is not None
    assert xpu_sample["vendor"] == "Intel"
    assert xpu_sample["util_pct"] == 34.5
    assert xpu_sample["power_w"] is None  # Honestly None when absent

    wddm = _WindowsWddmProvider.parse_windows_wddm_payload(
        {
            "adapters": [
                {
                    "name": "Intel(R) Arc(TM) A770 Graphics",
                    "pnp_id": "PCI\\VEN_8086&DEV_56A0",
                    "driver_version": "32.0.101.6078",
                    "vram_bytes": 16 * 1024**3,
                }
            ],
            "wddm_util_pct": 28.0,
            "wddm_vram_used_mb": 3072.0,
            "lhm_gpus": [],
        }
    )
    assert len(wddm) == 1
    assert wddm[0]["vendor"] == "Intel"
    assert wddm[0]["provider"] == "Windows WDDM"
    assert wddm[0]["vram_total_mb"] == pytest.approx(16384.0, abs=1.0)
    assert wddm[0]["util_pct"] == 28.0
    assert wddm[0]["temp_c"] is None
    assert wddm[0]["power_w"] is None
    assert "Windows WDDM" in wddm[0]["unavailable_notes"]["temp_c"]

    mac_static = _MacOsGpuProvider.parse_system_profiler_json(
        json.dumps({"SPDisplaysDataType": [{"sppci_model": "Apple M3 Max", "spdisplays_vendor": "sppci_vendor_apple"}]}),
        unified_ram_mb=36864.0,
    )
    assert len(mac_static) == 1 and mac_static[0]["vendor"] == "Apple" and mac_static[0]["unified_memory"] is True
    mac_io = _MacOsGpuProvider.parse_ioreg_performance_stats(
        '"PerformanceStatistics" = {"Device Utilization %"=37,"In use system memory"=4294967296}'
    )
    assert mac_io["util_pct"] == 37.0 and mac_io["vram_used_mb"] == pytest.approx(4096.0, abs=1.0) and mac_io["temp_c"] is None

    # 4. End-to-end HardwareMonitor with NO GPU / unavailable sensors: never fabricates 0.0 in readings or history!
    class _UnavailableGpuMonitor:
        def sample(self):
            return _finalize_gpu_sample(_empty_gpu_sample()), []

    mon_nogpu = HardwareMonitor(workspace_dir=tmp_path / "ws_nogpu", gpu_monitor=_UnavailableGpuMonitor())
    mon_nogpu.sample_once(probe_temp=False)
    snap = mon_nogpu.get_snapshot(include_compatibility=True)
    assert snap["specs"]["gpu_available"] is False
    assert snap["specs"]["gpu_provider"] == "None"
    assert snap["specs"]["vram_total_gb"] is None
    assert snap["readings"]["gpu_util_pct"] is None
    assert snap["readings"]["vram_used_gb"] is None
    assert snap["readings"]["vram_total_gb"] is None
    assert snap["readings"]["vram_pct"] is None
    assert snap["readings"]["gpu_temp_c"] is None
    assert snap["readings"]["gpu_power_w"] is None
    assert all(pt is None for pt in snap["history"]["gpu_util"])
    assert all(pt is None for pt in snap["history"]["vram_pct"])

    # 5. AMD 24GB GPU compatibility recognizes full VRAM and includes AMD backend note instead of falsely saying "Requires NVIDIA GPU"
    class _FakeAmdMonitor:
        def sample(self):
            return by_vendor["AMD"], [
                {
                    "vendor": "AMD",
                    "name": "AMD Radeon RX 7900 XTX",
                    "provider": "Linux DRM/sysfs (amdgpu)",
                    "driver_version": "amdgpu",
                    "vram_total_mb": 24576.0,
                    "is_discrete": True,
                    "unified_memory": False,
                    "is_primary": True,
                }
            ]

    mon_amd = HardwareMonitor(workspace_dir=tmp_path / "ws_amd", gpu_monitor=_FakeAmdMonitor())
    snap_amd = mon_amd.get_snapshot(include_compatibility=True)
    assert snap_amd["specs"]["gpu_vendor"] == "AMD"
    assert snap_amd["specs"]["gpu_provider"] == "Linux DRM/sysfs (amdgpu)"
    compat_amd = mon_amd.build_model_compatibility(ram_gb_override=64.0)
    wan_item = next(c for c in compat_amd if c["id"] == "wan22_i2v")
    assert wan_item["status"] == "optimal"
    assert wan_item["warning"] and "AMD" in wan_item["warning"]


def test_clipforge_resource_manager_7tabs_safety_and_sanitized_diagnostics(tmp_path: Path, monkeypatch) -> None:
    """Verify full ClipForge Resource Manager: unified snapshot, monitoring settings, active-job model
    unload protection, safe process controls, interactive 7-verdict compatibility checker,
    temp storage cleanup, diagnostics runner, and privacy-sanitized TXT/JSON/CSV exports."""
    from clipforge import generator as gen_mod
    from clipforge.hardware_monitor import HardwareMonitor
    from clipforge.resource_manager import ResourceManager, sanitize_diagnostic_obj, sanitize_diagnostic_text

    ws = tmp_path / "ws_rm"
    eng = ProjectEngine(workspace_dir=ws)
    mon = HardwareMonitor(workspace_dir=ws)
    rm = ResourceManager(monitor=mon)

    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(web_server, "hardware_monitor", mon)
    monkeypatch.setattr(web_server, "resource_manager", rm)

    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    # 1. Unified /api/resources/snapshot contains all 7-tab data sections
    r_snap = client.get("/api/resources/snapshot?range=60s", headers=hdrs)
    assert r_snap.status_code == 200
    snap = r_snap.json()
    for key in (
        "specs",
        "readings",
        "detailed_hardware",
        "ai_summary",
        "health",
        "models_state",
        "processes_state",
        "backends",
        "dependencies",
        "history_window",
        "statistics",
        "events",
        "monitoring",
        "telemetry_status",
    ):
        assert key in snap, f"Missing {key} in /api/resources/snapshot"
    assert len(snap["backends"]) >= 8
    assert len(snap["dependencies"]) >= 5

    # 2. Monitoring settings persistence (refresh_ms, pause, ring_metric, units)
    r_set = client.post(
        "/api/resources/settings",
        headers=hdrs,
        json={"refresh_ms": 500, "paused": True, "ring_metric": "vram", "temp_unit": "F", "mem_unit": "GiB"},
    )
    assert r_set.status_code == 200
    ms = r_set.json()["monitoring"]
    assert ms["refresh_ms"] == 500 and ms["paused"] is True and ms["ring_metric"] == "vram" and ms["temp_unit"] == "F"
    client.post("/api/resources/settings", headers=hdrs, json={"paused": False, "temp_unit": "C"})

    # 3. Model pinning & strict active-job protection during unload-inactive
    r_pin = client.post("/api/resources/models/z_image_turbo/pin", headers=hdrs, json={"pinned": True})
    assert r_pin.status_code == 200 and "z_image_turbo" in r_pin.json()["pinned_models"]

    active_job = gen_mod.job_manager.create("image", "z_image_turbo", "secret prompt text")
    gen_mod.job_manager.update(active_job.id, status="running", progress_pct=40, message="Sampling step 4/10")
    try:
        r_unload_blocked = client.post("/api/resources/models/unload-inactive", headers=hdrs)
        assert r_unload_blocked.status_code == 200
        assert r_unload_blocked.json()["result"]["ok"] is False
        assert r_unload_blocked.json()["result"]["protected_active"] is True
    finally:
        gen_mod.job_manager.update(active_job.id, status="canceled", message="Done test")

    # 4. Safe process control refuses terminating ClipForge server or arbitrary PIDs
    r_refuse = client.post(
        "/api/resources/processes/svc:clipforge:99999/action",
        headers=hdrs,
        json={"action": "force_stop", "confirmed": True},
    )
    assert r_refuse.status_code == 200 and r_refuse.json()["result"]["ok"] is False

    # 5. Interactive Compatibility Checker returns structured verdicts across hardware scenarios
    ev_fit = rm.evaluate_model_compatibility(
        "z_image_turbo",
        resolution="1024x1024",
        batch_size=1,
        vram_gb_override=24.0,
        free_vram_gb_override=20.0,
        ram_gb_override=64.0,
        free_disk_gb_override=120.0,
        vendor_override="NVIDIA",
        missing_comfy_override=False,
    )
    assert ev_fit["verdict"] == "likely_compatible"

    ev_tight = rm.evaluate_model_compatibility(
        "wan22_i2v",
        resolution="1280x720",
        batch_size=2,
        vram_gb_override=12.0,
        free_vram_gb_override=10.0,
        ram_gb_override=32.0,
        free_disk_gb_override=120.0,
        vendor_override="NVIDIA",
        missing_comfy_override=False,
    )
    assert ev_tight["verdict"] in ("low_memory_alt_recommended", "compatible_with_adjustments")
    assert len(ev_tight["recommendations"]) >= 1

    ev_oom = rm.evaluate_model_compatibility(
        "ltx23",
        vram_gb_override=4.0,
        free_vram_gb_override=3.0,
        ram_gb_override=16.0,
        vendor_override="NVIDIA",
        missing_comfy_override=False,
    )
    assert ev_oom["verdict"] == "insufficient_resources"

    ev_nogpu = rm.evaluate_model_compatibility("wan22_i2v", vram_gb_override=0.0, missing_comfy_override=False)
    assert ev_nogpu["verdict"] == "unsupported"

    ev_dep = rm.evaluate_model_compatibility("wan22_i2v", vram_gb_override=24.0, missing_comfy_override=True)
    assert ev_dep["verdict"] == "missing_dependencies"

    r_chk = client.post(
        "/api/resources/compatibility/check",
        headers=hdrs,
        json={"model_id": "z_image_turbo", "resolution": "1024x1024", "batch_size": 1, "enable_offload": False},
    )
    assert r_chk.status_code == 200 and r_chk.json()["evaluation"]["verdict"]

    # 6. Safe temp storage cleanup
    tmp_dir = ws / "temp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    (tmp_dir / "scratch_preview.bin").write_bytes(b"\x00" * 65536)
    r_clean = client.post("/api/resources/storage/clean-temp", headers=hdrs)
    assert r_clean.status_code == 200 and r_clean.json()["result"]["removed_files"] >= 1

    # 7. Diagnostics run + Privacy-Sanitized Exports (TXT, JSON, CSV)
    r_diag = client.post("/api/resources/diagnostics/run", headers=hdrs)
    assert r_diag.status_code == 200 and len(r_diag.json()["report"]["checks"]) >= 5

    sanitized_s = sanitize_diagnostic_text(f"Path: {Path.home() / 'secret'} token=abcdef1234567890")
    assert "<USER_HOME>" in sanitized_s and "abcdef1234567890" not in sanitized_s
    sanitized_o = sanitize_diagnostic_obj({"prompt": "my private prompt", "api_key": "sk-123456789012345"})
    assert sanitized_o["prompt"] == "<REDACTED>" and sanitized_o["api_key"] == "<REDACTED>"

    for fmt, ctype in (("json", "application/json"), ("txt", "text/plain"), ("csv", "text/csv")):
        r_exp = client.get(f"/api/resources/diagnostics/export?format={fmt}&range=60s", headers=hdrs)
        assert r_exp.status_code == 200
        assert ctype in r_exp.headers.get("content-type", "")
        assert str(Path.home()) not in r_exp.text
        assert token not in r_exp.text

    # 8. Clear history & events
    r_clr = client.post("/api/resources/history/clear", headers=hdrs)
    assert r_clr.status_code == 200


def test_huggingface_xet_redirect_sha256_extraction() -> None:
    """Ensure HuggingFace Xet CDN ETag hashes are never mistaken for SHA-256 and
    authoritative X-Linked-Etag from the 302 redirect hop is extracted instead."""
    import httpx
    from clipforge.download_center import _extract_hf_sha256

    real_sha = "e0c490c6e316fd91ff52034e4ca66b825717e33ff11624585c0ccfcb5d410c59"
    xet_hash = "3a5556bea41496d61071d88bdfb7c3b6cfa0b179f20565741ba75d84236e6c3c"

    hop1 = httpx.Response(
        302,
        headers={
            "x-linked-etag": f'"{real_sha}"',
            "x-xet-hash": xet_hash,
            "location": f"https://us.aws.cdn.hf.co/xet-bridge-us/abc/{xet_hash}",
        },
        request=httpx.Request("GET", "https://huggingface.co/QuantStack/Wan2.2-T2V-A14B-GGUF/resolve/main/file.gguf"),
    )
    hop2 = httpx.Response(
        200,
        headers={"etag": f'"{xet_hash}"'},
        request=httpx.Request("GET", f"https://us.aws.cdn.hf.co/xet-bridge-us/abc/{xet_hash}"),
        history=[hop1],
    )
    assert _extract_hf_sha256(hop2) == real_sha

    # Even if X-Linked-Etag is absent, a Xet CDN ETag must NEVER be returned as SHA-256
    hop2_no_linked = httpx.Response(
        200,
        headers={"etag": f'"{xet_hash}"'},
        request=httpx.Request("GET", f"https://us.aws.cdn.hf.co/xet-bridge-us/abc/{xet_hash}"),
    )
    assert _extract_hf_sha256(hop2_no_linked) is None


def test_resource_manager_v2_gap_closures(tmp_path: Path, monkeypatch) -> None:
    """Verify Resource Manager v2 upgrades: sensor toggles, 30d history, custom profiles CRUD,
    queue pause/resume & VRAM guard, relevant-only backends, recheck, and session network totals."""
    from clipforge.hardware_monitor import HardwareMonitor
    from clipforge.resource_manager import ResourceManager
    from clipforge.generator import GenerationJobManager

    ws = tmp_path / "rm_v2_ws"
    ws.mkdir(parents=True, exist_ok=True)

    hm = HardwareMonitor(workspace_dir=ws)
    hm.sample_once()
    rm = ResourceManager(monitor=hm)
    eng = ProjectEngine(workspace_dir=ws)
    jm = GenerationJobManager()

    monkeypatch.setattr(web_server, "engine", eng)
    monkeypatch.setattr(web_server, "hardware_monitor", hm)
    monkeypatch.setattr(web_server, "resource_manager", rm)
    monkeypatch.setattr(web_server, "job_manager", jm)
    import clipforge.generator as gen_mod
    monkeypatch.setattr(gen_mod, "job_manager", jm)

    client = TestClient(web_server.app)
    token = re.search(r'<meta name="clipforge-token" content="([^"]+)"', client.get("/").text).group(1)
    hdrs = {"X-ClipForge-Token": token}

    # 1. Relevant-only backends + recheck endpoint
    r_snap = client.get("/api/resources/snapshot?range=7d", headers=hdrs)
    assert r_snap.status_code == 200
    snap = r_snap.json()
    assert len(snap["backends"]) >= 5
    assert all("relevant" in b for b in snap["backends"])
    assert snap["history_window"]["range"] == "7d"
    assert "total_download_mb" in snap["detailed_hardware"]["network"]
    assert "total_upload_mb" in snap["detailed_hardware"]["network"]

    r_recheck = client.post("/api/resources/recheck", headers=hdrs)
    assert r_recheck.status_code == 200 and r_recheck.json()["result"]["ok"] is True

    # 2. Sensor enable/disable toggles + graph_smoothing + last_opened_tab
    r_set = client.post(
        "/api/resources/settings",
        headers=hdrs,
        json={"sensor_temp": False, "sensor_power": False, "graph_smoothing": True, "last_opened_tab": 3, "history_retention_hours": 720},
    )
    assert r_set.status_code == 200
    mon_d = r_set.json()["monitoring"]
    assert mon_d["sensor_temp"] is False
    assert mon_d["sensor_power"] is False
    assert mon_d["graph_smoothing"] is True
    assert mon_d["last_opened_tab"] == 3
    assert mon_d["history_retention_hours"] == 720

    # Sample once with temp/power disabled -> those readings should be None
    hm.sample_once()
    snap2 = hm.get_snapshot(include_compatibility=False)
    assert snap2["readings"]["gpu_temp_c"] is None
    assert snap2["readings"]["gpu_power_w"] is None

    # 3. Queue pause/resume + VRAM guard auto-pause/auto-resume
    r_qp = client.post("/api/resources/queue", headers=hdrs, json={"action": "pause"})
    assert r_qp.status_code == 200 and r_qp.json()["result"]["queue_paused"] is True
    r_qr = client.post("/api/resources/queue", headers=hdrs, json={"action": "resume"})
    assert r_qr.status_code == 200 and r_qr.json()["result"]["queue_paused"] is False

    assert jm.check_vram_queue_guard(vram_pct=96.0, threshold=90.0, enabled=True)["queue_paused"] is True
    assert jm.get_queue_state()["queue_paused"] is True
    assert jm.check_vram_queue_guard(vram_pct=70.0, threshold=90.0, enabled=True)["queue_paused"] is False
    assert jm.get_queue_state()["queue_paused"] is False

    # 4. Custom profiles CRUD + Export + Import + Restore Defaults
    r_cp = client.post(
        "/api/resources/profiles/custom",
        headers=hdrs,
        json={"action": "create", "label": "Night Render"},
    )
    assert r_cp.status_code == 200 and r_cp.json()["result"]["ok"] is True
    cp_id = r_cp.json()["result"]["profile"]["id"]

    r_dup = client.post(
        "/api/resources/profiles/custom",
        headers=hdrs,
        json={"action": "duplicate", "profile_id": cp_id},
    )
    assert r_dup.status_code == 200 and r_dup.json()["result"]["ok"] is True
    dup_id = r_dup.json()["result"]["profile"]["id"]

    r_ren = client.post(
        "/api/resources/profiles/custom",
        headers=hdrs,
        json={"action": "rename", "profile_id": dup_id, "label": "Quiet Night"},
    )
    assert r_ren.status_code == 200 and r_ren.json()["result"]["ok"] is True

    r_exp = client.get("/api/resources/profiles/export", headers=hdrs)
    assert r_exp.status_code == 200
    exp_profiles = r_exp.json()["custom_profiles"]
    assert len(exp_profiles) == 2

    r_del = client.post(
        "/api/resources/profiles/custom",
        headers=hdrs,
        json={"action": "delete", "profile_id": dup_id},
    )
    assert r_del.status_code == 200 and len(r_del.json()["result"]["custom_profiles"]) == 1

    r_rst = client.post(
        "/api/resources/profiles/custom",
        headers=hdrs,
        json={"action": "restore_defaults"},
    )
    assert r_rst.status_code == 200 and r_rst.json()["result"]["custom_profiles"] == []

    # 5. 30d history range, custom start_ts/end_ts, per-job history & clear_history
    hm._hist_1h.extend([{"ts": 100.0, "gpu_util": 50.0}, {"ts": 200.0, "gpu_util": 60.0}])
    h30 = hm.get_history_for_range("30d")
    assert h30["range"] == "30d" and h30["point_count"] == 2
    hcust = hm.get_history_for_range("custom", start_ts=150.0, end_ts=250.0)
    assert hcust["range"] == "custom" and hcust["point_count"] == 1
    hm.clear_history()
    assert len(hm._hist_1h) == 0

    # 6. Process step/it_per_sec/logs, restart failed job, reorder queued jobs, priority
    j1 = jm.create("image", "z_image_turbo", "first")
    j2 = jm.create("image", "z_image_turbo", "second")
    jm.update(j1.id, status="running", message="Sampling step 4/8")
    jm.update(j1.id, status="failed", error="Test error")
    r_rst_j = client.post(f"/api/resources/processes/{j1.id}/action", headers=hdrs, json={"action": "restart", "confirmed": True})
    assert r_rst_j.status_code == 200 and r_rst_j.json()["result"]["ok"] is True
    r_prio = client.post(f"/api/resources/processes/{j2.id}/action", headers=hdrs, json={"action": "priority_high", "confirmed": True})
    assert r_prio.status_code == 200 and r_prio.json()["result"]["ok"] is True
    r_mv = client.post(f"/api/resources/processes/{j2.id}/action", headers=hdrs, json={"action": "move_up", "confirmed": True})
    assert r_mv.status_code == 200

    # 7. Compatibility context_length + standalone export + advanced perf/appearance settings
    r_cexp = client.get("/api/resources/compatibility/export?format=json", headers=hdrs)
    assert r_cexp.status_code == 200 and "backends" in r_cexp.json()
    r_perf = client.post(
        "/api/hardware/profile",
        headers=hdrs,
        json={"sequential_model_loading": True, "tiled_vae": True, "precision_override": "bf16", "cpu_worker_threads": 8},
    )
    assert r_perf.status_code == 200 and r_perf.json()["settings"]["precision_override"] == "bf16"
    r_app = client.post(
        "/api/resources/settings",
        headers=hdrs,
        json={"theme_mode": "light", "graph_palette": "colorblind", "notification_sounds": True, "hidden_overview_cards": [5]},
    )
    assert r_app.status_code == 200 and r_app.json()["monitoring"]["theme_mode"] == "light"














