"""Offline AI Video & Image Generation Engine (ComfyUI Client + Live WS Progress + Resumable Model Downloader)."""

from __future__ import annotations

import base64
import json
import math
import os
import random
import shlex
import struct
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse

import httpx

from .platform_utils import (
    clean_pyinstaller_env,
    detached_popen_kwargs,
    detect_gpu_info,
    resolve_comfyui_python,
    resolve_default_comfyui_dir,
)

COMFYUI_DIR = resolve_default_comfyui_dir()
COMFYUI_URL = os.environ.get("CLIPFORGE_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
COMFYUI_PYTHON = resolve_comfyui_python(COMFYUI_DIR) or (
    COMFYUI_DIR / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / ("python.exe" if sys.platform == "win32" else "python")
)

VideoModelId = Literal[
    "wan22_5b",
    "wan22_i2v",
    "wan22_remix_i2v",
    "wan22_smoothmix_i2v",
    "wan22_t2v",
    "wan22_s2v",
    "ltx23",
]
ImageModelId = Literal[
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
]
AudioModelId = Literal["ace_step_music", "ace_step_music_xl"]
GeneratorModelId = Literal[
    "wan22_5b",
    "wan22_i2v",
    "wan22_remix_i2v",
    "wan22_smoothmix_i2v",
    "wan22_t2v",
    "wan22_s2v",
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
]

PROMPT_PRESETS: dict[str, dict[str, str]] = {
    "none": {"label": "Raw Prompt", "category": "all", "suffix": ""},
    # --- Candid & Hyper-Realism ---
    "raw_iphone": {
        "label": "iPhone Flash",
        "category": "candid",
        "suffix": "candid smartphone photo taken with harsh direct camera flash, slightly imperfect handheld framing, realistic natural skin texture, authentic everyday lighting, zero AI gloss",
    },
    "paparazzi": {
        "label": "3AM Paparazzi",
        "category": "candid",
        "suffix": "ambush 3AM tabloid paparazzi photo, harsh off-camera flash glare, grainy high-ISO telephoto lens, caught off guard outside a club, raw candid photojournalism",
    },
    "disposable_35mm": {
        "label": "90s Disposable",
        "category": "candid",
        "suffix": "1998 disposable 35mm film camera snapshot, warm direct flash falloff, heavy Kodak film grain, slightly soft vintage lens, nostalgic candid house party lighting",
    },
    "mugshot": {
        "label": "Booking Mugshot",
        "category": "candid",
        "suffix": "authentic county jail booking mugshot photograph, flat harsh overhead fluorescent lighting, height measurement lines on concrete wall behind subject, unsmiling deadpan expression",
    },
    "nightclub_flash": {
        "label": "Club Flash",
        "category": "candid",
        "suffix": "chaotic late-night club flash photography, harsh direct flash freezing subject against motion-blurred neon strobe lights and crowded dancefloor, raw candid energy",
    },
    "grocery_fluorescent": {
        "label": "2AM Walmart",
        "category": "candid",
        "suffix": "unhinged 2AM superstore aisle candid phone photo, buzzing green-white overhead fluorescent tubes, shiny linoleum floor reflections, hyper-real mundane chaos",
    },
    # --- Found Footage & Security ---
    "bodycam": {
        "label": "Police Bodycam",
        "category": "footage",
        "suffix": "raw chest-mounted police bodycam footage, wide-angle fisheye lens distortion, harsh flashlight and flashing red-blue cruiser lights at night, realistic low-light digital video noise",
    },
    "cctv": {
        "label": "2AM CCTV Cam",
        "category": "footage",
        "suffix": "grainy 2:14 AM overhead convenience store CCTV security camera footage, subtle fisheye distortion, green-tinted fluorescent lighting, authentic surveillance video still",
    },
    "ring_doorbell": {
        "label": "Ring Doorbell",
        "category": "footage",
        "suffix": "160-degree fisheye smart doorbell porch camera footage at night, infrared night-vision monochrome glow, bizarre close-up visitor staring directly into lens",
    },
    "dashcam": {
        "label": "Car Dashcam",
        "category": "footage",
        "suffix": "wide-angle windshield dashboard camera footage, subtle glass reflections and road glare, authentic compressed action dashcam realism",
    },
    "vhs_2003": {
        "label": "2003 Camcorder",
        "category": "footage",
        "suffix": "2003 handheld MiniDV camcorder home video footage, subtle VHS color bleed, blown-out highlights, slight interlaced motion blur, authentic early-2000s realism",
    },
    "trail_cam": {
        "label": "Night Trail Cam",
        "category": "footage",
        "suffix": "infrared wildlife trail camera photo in dark woods at midnight, stark monochrome night-vision flash, high contrast, eerie cryptid sighting aesthetic",
    },
    # --- Viral Memes & Broadcast ---
    "meme_reaction": {
        "label": "Viral Reaction",
        "category": "meme",
        "suffix": "expressive deadpan viral internet meme photo, natural candid lighting, hilarious exaggerated comedic timing, crystal clear subject focus",
    },
    "cursed_zoom": {
        "label": "0.5x Wide Selfie",
        "category": "meme",
        "suffix": "chaotic ultra-wide 0.5x smartphone lens extreme close-up distortion, comedic exaggerated perspective, harsh candid lighting, unhinged friend-group meme energy",
    },
    "breaking_news": {
        "label": "Breaking News",
        "category": "meme",
        "suffix": "live cable TV breaking news remote field broadcast camera feed, crisp broadcast camera lighting, authentic television journalism framing",
    },
    "podcast": {
        "label": "Viral Podcast",
        "category": "meme",
        "suffix": "viral YouTube podcast studio camera shot, Shure SM7B microphone in foreground, moody neon accent lighting, shallow depth of field, realistic 4K cinema camera",
    },
    "courtroom_sketch": {
        "label": "Courtroom Trial",
        "category": "meme",
        "suffix": "dramatic televised courtroom trial camera feed, telephoto press lens, wooden witness stand and microphone, dead-serious high-stakes legal drama lighting",
    },
    "national_geo": {
        "label": "Nature Doc",
        "category": "meme",
        "suffix": "prestigious wildlife documentary telephoto shot, crisp golden-hour rim light, shallow bokeh background, ultra-serious National Geographic framing",
    },
    # --- Cinema & Stylized ---
    "movie_poster": {
        "label": "Action Cinema",
        "category": "cinema",
        "suffix": "epic blockbuster cinema photography, dramatic rim lighting, atmospheric smoke, anamorphic lens flare, ultra detailed photorealistic film still",
    },
    "cyberpunk_noir": {
        "label": "Neon Noir",
        "category": "cinema",
        "suffix": "rain-soaked cyberpunk neo-noir cinematography, wet asphalt neon magenta and cyan reflections, moody volumetric fog, 35mm anamorphic lens",
    },
    "gta_loading": {
        "label": "GTA Loading Art",
        "category": "cinema",
        "suffix": "iconic Grand Theft Auto loading screen illustration style, bold ink outlines, vibrant sunset cel-shaded highlights, palm trees and dramatic comic-realism shading",
    },
    "ps2_cutscene": {
        "label": "2002 PS2 Game",
        "category": "cinema",
        "suffix": "early 2000s PlayStation 2 video game cutscene aesthetic, slightly low-poly nostalgic 3D rendering, glossy specular highlights, retro CRT video game charm",
    },
    "anime_sakuga": {
        "label": "Anime Sakuga",
        "category": "cinema",
        "suffix": "high-budget Japanese anime action keyframe, dramatic speed lines, bold cel-shaded lighting, intense impact-frame energy, crisp anime cinematography",
    },
}

CAMERA_PRESETS: dict[str, dict[str, str]] = {
    "none": {"label": "Auto Camera", "suffix": ""},
    "handheld_chaos": {
        "label": "Handheld Panic",
        "suffix": "frantic shaky handheld smartphone camera chasing the chaotic action with natural camera bounce",
    },
    "crash_zoom": {
        "label": "Crash Zoom",
        "suffix": "sudden rapid comedic crash-zoom straight onto the subject's shocked face",
    },
    "fpv_chase": {
        "label": "FPV Drone Chase",
        "suffix": "high-speed dynamic FPV drone tracking shot swooping and banking closely around the subject",
    },
    "slow_mo": {
        "label": "Epic Slow-Mo",
        "suffix": "dramatic 120fps ultra slow-motion cinematography with flying particles and smooth motion",
    },
    "whip_pan": {
        "label": "Whip Pan",
        "suffix": "snappy kinetic whip-pan camera sweep across the scene for comedic timing",
    },
    "orbit_360": {
        "label": "360° Hero Orbit",
        "suffix": "smooth dramatic 360-degree circular gimbal orbit sweeping around the subject",
    },
    "static_deadpan": {
        "label": "Static Deadpan",
        "suffix": "completely locked-off tripod static camera shot holding awkward deadpan comedic framing",
    },
}

DEFAULT_NEGATIVE_PROMPT = (
    "blurry, static, low quality, worst quality, watermark, deformed face, "
    "extra limbs, jittering, artifacts, overexposed, neon oversaturation, plastic skin"
)

# Exact verified HuggingFace model catalog (Video + Image, stored inside ComfyUI models/)
MODEL_SPECS: dict[str, dict[str, Any]] = {
    # -------------------------------------------------------------------------
    # VIDEO MODELS
    # -------------------------------------------------------------------------
    "wan22_5b": {
        "kind": "video",
        "display_name": "Wan 2.2 TI2V 5B (Fast)",
        "badge": "FAST T2V + I2V",
        "description": "Fast single-model Wan 2.2 supporting both Text-to-Video and Image-to-Video on 8GB VRAM.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 480,
        "default_height": 608,
        "default_fps": 24,
        "default_steps": 20,
        "default_cfg": 3.8,
        "default_frames": 73,
        "frame_step": 4,
        "dim_step": 32,
        "files": [
            {
                "repo_id": "QuantStack/Wan2.2-TI2V-5B-GGUF",
                "remote_path": "Wan2.2-TI2V-5B-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Wan2.2-TI2V-5B-Q4_K_M.gguf",
                "size_gb": 3.20,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "local_rel": "models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "size_gb": 6.27,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/vae/wan2.2_vae.safetensors",
                "local_rel": "models/vae/wan2.2_vae.safetensors",
                "size_gb": 1.31,
            },
        ],
    },
    "wan22_i2v": {
        "kind": "video",
        "display_name": "Wan 2.2 I2V 14B (Best Likeness)",
        "badge": "HQ PHOTO -> VIDEO",
        "description": "Dual-expert 14B Q4_K_M + 4-step Lightx2v LoRAs. Best face consistency & physics for friend memes.",
        "requires_image": True,
        "supports_image": True,
        "supports_end_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 480,
        "default_height": 832,
        "default_fps": 16,
        "default_steps": 6,
        "default_cfg": 1.0,
        "default_frames": 81,
        "frame_step": 4,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "QuantStack/Wan2.2-I2V-A14B-GGUF",
                "remote_path": "HighNoise/Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf",
                "alt_local_rels": ["models/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors"],
                "size_gb": 8.99,
            },
            {
                "repo_id": "QuantStack/Wan2.2-I2V-A14B-GGUF",
                "remote_path": "LowNoise/Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf",
                "alt_local_rels": ["models/diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors"],
                "size_gb": 8.99,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "local_rel": "models/loras/wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors"],
                "size_gb": 0.59,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "local_rel": "models/loras/wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors"],
                "size_gb": 0.69,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "local_rel": "models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "size_gb": 6.27,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/vae/wan_2.1_vae.safetensors",
                "local_rel": "models/vae/wan_2.1_vae.safetensors",
                "size_gb": 0.24,
            },
        ],
    },
    "wan22_remix_i2v": {
        "kind": "video",
        "display_name": "Wan 2.2 Remix v2.1 14B (Uncensored Photo -> Video)",
        "badge": "UNCENSORED I2V",
        "description": "Community #1 unfiltered Wan 2.2 I2V 14B fine-tune with rich motion, physics, and zero refusal — no LoRAs required. Shares existing Wan 2.2 encoders.",
        "requires_image": True,
        "supports_image": True,
        "supports_end_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 480,
        "default_height": 832,
        "default_fps": 16,
        "default_steps": 6,
        "default_cfg": 1.0,
        "default_frames": 81,
        "frame_step": 4,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "BigDannyPt/Wan-2.2-Remix-GGUF",
                "remote_path": "I2V/v2.1/High/wan22RemixT2VI2V_i2vHighV21-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/wan22RemixT2VI2V_i2vHighV21-Q4_K_M.gguf",
                "size_gb": 8.99,
            },
            {
                "repo_id": "BigDannyPt/Wan-2.2-Remix-GGUF",
                "remote_path": "I2V/v2.1/Low/wan22RemixT2VI2V_i2vLowV21-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/wan22RemixT2VI2V_i2vLowV21-Q4_K_M.gguf",
                "size_gb": 8.99,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "local_rel": "models/loras/wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors"],
                "size_gb": 0.59,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "local_rel": "models/loras/wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors"],
                "size_gb": 0.69,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "local_rel": "models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "size_gb": 6.27,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/vae/wan_2.1_vae.safetensors",
                "local_rel": "models/vae/wan_2.1_vae.safetensors",
                "size_gb": 0.24,
            },
        ],
    },
    "wan22_smoothmix_i2v": {
        "kind": "video",
        "display_name": "SmoothMix Wan 2.2 v2.0 14B (Uncensored Fluid I2V)",
        "badge": "UNCENSORED SMOOTH",
        "description": "Most-downloaded community uncensored Wan 2.2 I2V 14B model tuned for fluid skin realism and expressive motion. Shares existing Wan 2.2 encoders.",
        "requires_image": True,
        "supports_image": True,
        "supports_end_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 480,
        "default_height": 832,
        "default_fps": 16,
        "default_steps": 6,
        "default_cfg": 1.0,
        "default_frames": 81,
        "frame_step": 4,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "BigDannyPt/WAN-2.2-SmoothMix-GGUF",
                "remote_path": "I2V/v2.0/High/SmoothMix_I2V_v2_High-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/SmoothMix_I2V_v2_High-Q4_K_M.gguf",
                "size_gb": 8.99,
            },
            {
                "repo_id": "BigDannyPt/WAN-2.2-SmoothMix-GGUF",
                "remote_path": "I2V/v2.0/Low/SmoothMix_I2V_v2_Low-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/SmoothMix_I2V_v2_Low-Q4_K_M.gguf",
                "size_gb": 8.99,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "local_rel": "models/loras/wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors"],
                "size_gb": 0.59,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "local_rel": "models/loras/wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors"],
                "size_gb": 0.69,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "local_rel": "models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "size_gb": 6.27,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/vae/wan_2.1_vae.safetensors",
                "local_rel": "models/vae/wan_2.1_vae.safetensors",
                "size_gb": 0.24,
            },
        ],
    },
    "wan22_t2v": {
        "kind": "video",
        "display_name": "Wan 2.2 T2V 14B (HQ Text -> Video)",
        "badge": "HQ TEXT -> VIDEO",
        "description": "Dual-expert 14B Text-to-Video + 4-step Lightx2v LoRAs. Realistic human motion & physics (supports FP8 safetensors & GGUF).",
        "requires_image": False,
        "supports_image": False,
        "supports_end_image": False,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 480,
        "default_height": 832,
        "default_fps": 16,
        "default_steps": 6,
        "default_cfg": 1.0,
        "default_frames": 81,
        "frame_step": 4,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "QuantStack/Wan2.2-T2V-A14B-GGUF",
                "remote_path": "HighNoise/Wan2.2-T2V-A14B-HighNoise-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Wan2.2-T2V-A14B-HighNoise-Q4_K_M.gguf",
                "alt_local_rels": ["models/diffusion_models/wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors"],
                "size_gb": 8.99,
            },
            {
                "repo_id": "QuantStack/Wan2.2-T2V-A14B-GGUF",
                "remote_path": "LowNoise/Wan2.2-T2V-A14B-LowNoise-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Wan2.2-T2V-A14B-LowNoise-Q4_K_M.gguf",
                "alt_local_rels": ["models/diffusion_models/wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors"],
                "size_gb": 8.99,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_t2v_A14b_high_noise_lora_rank64_lightx2v_4step_1217.safetensors",
                "local_rel": "models/loras/wan2.2_t2v_A14b_high_noise_lora_rank64_lightx2v_4step_1217.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors"],
                "size_gb": 0.57,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_t2v_A14b_low_noise_lora_rank64_lightx2v_4step_1217.safetensors",
                "local_rel": "models/loras/wan2.2_t2v_A14b_low_noise_lora_rank64_lightx2v_4step_1217.safetensors",
                "alt_local_rels": ["models/loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors"],
                "size_gb": 0.57,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "local_rel": "models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "size_gb": 6.27,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/vae/wan_2.1_vae.safetensors",
                "local_rel": "models/vae/wan_2.1_vae.safetensors",
                "size_gb": 0.24,
            },
        ],
    },
    "ltx23": {
        "kind": "video",
        "display_name": "LTX-2.3 22B (Native Audio + Video)",
        "badge": "FAST + AUDIO/SFX",
        "description": "8-step distilled Text-to-Video & Image-to-Video with synchronized native audio/SFX/dialogue.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": True,
        "default_width": 480,
        "default_height": 832,
        "default_fps": 24,
        "default_steps": 8,
        "default_cfg": 1.0,
        "default_frames": 97,
        "frame_step": 8,
        "dim_step": 32,
        "files": [
            {
                "repo_id": "unsloth/LTX-2.3-GGUF",
                "remote_path": "distilled-1.1/ltx-2.3-22b-distilled-1.1-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/ltx-2.3-22b-distilled-1.1-Q4_K_M.gguf",
                "size_gb": 13.22,
            },
            {
                "repo_id": "Comfy-Org/ltx-2",
                "remote_path": "split_files/text_encoders/gemma_3_12B_it_fp8_scaled.safetensors",
                "local_rel": "models/text_encoders/gemma_3_12B_it_fp8_scaled.safetensors",
                "size_gb": 12.30,
            },
            {
                "repo_id": "unsloth/LTX-2.3-GGUF",
                "remote_path": "text_encoders/ltx-2.3-22b-distilled_embeddings_connectors.safetensors",
                "local_rel": "models/text_encoders/ltx-2.3-22b-distilled_embeddings_connectors.safetensors",
                "size_gb": 2.15,
            },
            {
                "repo_id": "unsloth/LTX-2.3-GGUF",
                "remote_path": "vae/ltx-2.3-22b-distilled_video_vae.safetensors",
                "local_rel": "models/vae/ltx-2.3-22b-distilled_video_vae.safetensors",
                "size_gb": 1.35,
            },
            {
                "repo_id": "unsloth/LTX-2.3-GGUF",
                "remote_path": "vae/ltx-2.3-22b-distilled_audio_vae.safetensors",
                "local_rel": "models/vae/ltx-2.3-22b-distilled_audio_vae.safetensors",
                "size_gb": 0.34,
            },
        ],
    },
    # -------------------------------------------------------------------------
    # IMAGE & FRIEND-PHOTO EDITING MODELS
    # -------------------------------------------------------------------------
    "flux2_klein": {
        "kind": "image",
        "display_name": "FLUX.2 [klein] 4B (Fast Edit + Memes)",
        "badge": "4-STEP T2I + EDIT",
        "description": "Ultra-fast ~4s photorealistic image gen & friend-photo editing. Drop a photo to place friends into any scene.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 4,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "unsloth/FLUX.2-klein-4B-GGUF",
                "remote_path": "flux-2-klein-4b-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/flux-2-klein-4b-Q4_K_M.gguf",
                "size_gb": 2.43,
            },
            {
                "repo_id": "Comfy-Org/z_image_turbo",
                "remote_path": "split_files/text_encoders/qwen_3_4b_fp8_mixed.safetensors",
                "local_rel": "models/text_encoders/qwen_3_4b_fp8_mixed.safetensors",
                "alt_local_rels": ["models/text_encoders/qwen_3_4b.safetensors"],
                "size_gb": 5.25,
            },
            {
                "repo_id": "Comfy-Org/flux2-klein",
                "remote_path": "split_files/vae/flux2-vae.safetensors",
                "local_rel": "models/vae/flux2-vae.safetensors",
                "size_gb": 0.31,
            },
        ],
    },
    "flux2_klein_9b": {
        "kind": "image",
        "display_name": "FLUX.2 [klein] 9B (HQ 4-Step Edit + T2I)",
        "badge": "HQ 4-STEP 9B",
        "description": "16GB VRAM upgrade over 4B: sharper faces, hands, lighting, and prompt adherence in 4 steps (T2I + friend photo edit).",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 4,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "unsloth/FLUX.2-klein-9B-GGUF",
                "remote_path": "flux-2-klein-9b-Q5_K_M.gguf",
                "local_rel": "models/diffusion_models/flux-2-klein-9b-Q5_K_M.gguf",
                "alt_local_rels": [
                    "models/diffusion_models/flux-2-klein-9b-fp8.safetensors",
                    "models/diffusion_models/flux-2-klein-9b-Q6_K.gguf",
                    "models/diffusion_models/flux-2-klein-9b-Q4_K_M.gguf",
                ],
                "size_gb": 6.54,
            },
            {
                "repo_id": "Comfy-Org/flux2-klein-9B",
                "remote_path": "split_files/text_encoders/qwen_3_8b_fp8mixed.safetensors",
                "local_rel": "models/text_encoders/qwen_3_8b_fp8mixed.safetensors",
                "alt_local_rels": ["models/text_encoders/qwen_3_8b.safetensors"],
                "size_gb": 8.07,
            },
            {
                "repo_id": "Comfy-Org/flux2-klein",
                "remote_path": "split_files/vae/flux2-vae.safetensors",
                "local_rel": "models/vae/flux2-vae.safetensors",
                "size_gb": 0.31,
            },
        ],
    },
    "z_image_turbo": {
        "kind": "image",
        "display_name": "Z-Image-Turbo (Realism & Meme Text)",
        "badge": "8-STEP REALISM",
        "description": "Best ultra-fast photorealistic candid photography & crisp embedded meme text. Shares encoder with FLUX.2-klein (+3.9GB).",
        "requires_image": False,
        "supports_image": False,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 8,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "unsloth/Z-Image-Turbo-GGUF",
                "remote_path": "z-image-turbo-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/z-image-turbo-Q4_K_M.gguf",
                "alt_local_rels": ["models/diffusion_models/z_image_turbo_bf16.safetensors"],
                "size_gb": 3.59,
            },
            {
                "repo_id": "Comfy-Org/z_image_turbo",
                "remote_path": "split_files/text_encoders/qwen_3_4b_fp8_mixed.safetensors",
                "local_rel": "models/text_encoders/qwen_3_4b_fp8_mixed.safetensors",
                "alt_local_rels": ["models/text_encoders/qwen_3_4b.safetensors"],
                "size_gb": 5.25,
            },
            {
                "repo_id": "Comfy-Org/z_image_turbo",
                "remote_path": "split_files/vae/ae.safetensors",
                "local_rel": "models/vae/ae.safetensors",
                "size_gb": 0.31,
            },
        ],
    },
    "krea2_turbo": {
        "kind": "image",
        "display_name": "Krea 2 Turbo (6-Step Editorial Realism)",
        "badge": "6-STEP FLAGSHIP",
        "description": "CivitAI's hottest photorealistic 6-step flagship with native reference-image editing & cinematic skin lighting. Shares Qwen VAE.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 6,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "Comfy-Org/Krea-2",
                "remote_path": "diffusion_models/krea2_turbo_fp8_scaled.safetensors",
                "local_rel": "models/diffusion_models/krea2_turbo_fp8_scaled.safetensors",
                "alt_local_rels": ["models/diffusion_models/krea2_fp8_scaled.safetensors"],
                "size_gb": 12.24,
            },
            {
                "repo_id": "Comfy-Org/Krea-2",
                "remote_path": "text_encoders/qwen3vl_4b_fp8_scaled.safetensors",
                "local_rel": "models/text_encoders/qwen3vl_4b_fp8_scaled.safetensors",
                "size_gb": 4.88,
            },
            {
                "repo_id": "Comfy-Org/Krea-2",
                "remote_path": "vae/qwen_image_vae.safetensors",
                "local_rel": "models/vae/qwen_image_vae.safetensors",
                "size_gb": 0.24,
            },
        ],
    },
    "chroma_hd": {
        "kind": "image",
        "display_name": "Chroma1-HD (Uncensored Open Realism)",
        "badge": "UNCENSORED HD",
        "description": "Completely uncensored open Apache-2.0 Flux-architecture model with true negative prompts & strong anatomy. Shares ae.safetensors.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 24,
        "default_cfg": 4.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "silveroxides/Chroma1-HD-GGUF",
                "remote_path": "Chroma1-HD-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Chroma1-HD-Q4_K_M.gguf",
                "alt_local_rels": [
                    "models/diffusion_models/Chroma1-HD-fp8.safetensors",
                    "models/diffusion_models/Chroma1-HD.safetensors",
                ],
                "size_gb": 5.18,
            },
            {
                "repo_id": "comfyanonymous/flux_text_encoders",
                "remote_path": "t5xxl_fp8_e4m3fn_scaled.safetensors",
                "local_rel": "models/text_encoders/t5xxl_fp8_e4m3fn_scaled.safetensors",
                "alt_local_rels": ["models/text_encoders/t5xxl_fp16.safetensors"],
                "size_gb": 4.80,
            },
            {
                "repo_id": "Comfy-Org/z_image_turbo",
                "remote_path": "split_files/vae/ae.safetensors",
                "local_rel": "models/vae/ae.safetensors",
                "size_gb": 0.31,
            },
        ],
    },
    "lustify_sdxl": {
        "kind": "image",
        "display_name": "LUSTIFY! SDXL v2.0 (Uncensored Photorealism)",
        "badge": "UNCENSORED PHOTO",
        "description": "Single-file 6.46 GB uncensored photorealism checkpoint trained for raw candid smartphone lighting, real skin, and zero censorship — works with Automatic Friend Face Lock.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 26,
        "default_cfg": 5.5,
        "dim_step": 8,
        "files": [
            {
                "repo_id": "shootstuff/LUSTIFY-v2.0",
                "remote_path": "lustifySDXLNSFWSFW_v20.safetensors",
                "local_rel": "models/checkpoints/lustifySDXLNSFWSFW_v20.safetensors",
                "size_gb": 6.46,
            },
        ],
    },
    "pony_realism": {
        "kind": "image",
        "display_name": "Pony Realism v2.2 (Uncensored Chaos & Poses)",
        "badge": "UNCENSORED POSES",
        "description": "Single-file 6.62 GB uncensored Pony/SDXL realism powerhouse known for complex multi-person poses, wild meme prompts, and automatic quality tagging.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 26,
        "default_cfg": 6.0,
        "dim_step": 8,
        "files": [
            {
                "repo_id": "TheImposterImposters/PonyRealism-v2.2MainVAE",
                "remote_path": "ponyRealism_v22MainVAE.safetensors",
                "local_rel": "models/checkpoints/ponyRealism_v22MainVAE.safetensors",
                "size_gb": 6.62,
            },
        ],
    },
    "illustrious_xl": {
        "kind": "image",
        "display_name": "Illustrious XL v2.0 (Anime, 2.5D & CivitAI)",
        "badge": "ANIME / 2.5D",
        "description": "Single-file SDXL/Illustrious engine unlocking 50,000+ CivitAI anime, 2.5D & semi-real checkpoints and LoRAs.",
        "requires_image": False,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 24,
        "default_cfg": 5.5,
        "dim_step": 8,
        "files": [
            {
                "repo_id": "OnomaAIResearch/Illustrious-XL-v2.0",
                "remote_path": "Illustrious-XL-v2.0.safetensors",
                "local_rel": "models/checkpoints/Illustrious-XL-v2.0.safetensors",
                "scan_dir": "models/checkpoints",
                "size_gb": 6.46,
            },
        ],
    },
    "qwen_edit": {
        "kind": "image",
        "display_name": "Qwen-Image-Edit 2509 (4-Step Multi-Photo)",
        "badge": "4-STEP MULTI-PHOTO",
        "description": "4-step Lightning instruction-based compositor supporting 1–2 friend photos simultaneously with unmatched identity lock.",
        "requires_image": True,
        "supports_image": True,
        "supports_second_image": True,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 4,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "QuantStack/Qwen-Image-Edit-2509-GGUF",
                "remote_path": "Qwen-Image-Edit-2509-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Qwen-Image-Edit-2509-Q4_K_M.gguf",
                "size_gb": 12.17,
            },
            {
                "repo_id": "lightx2v/Qwen-Image-Lightning",
                "remote_path": "Qwen-Image-Edit-2509/Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors",
                "local_rel": "models/loras/Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors",
                "optional": True,
                "size_gb": 0.79,
            },
            {
                "repo_id": "Comfy-Org/Qwen-Image_ComfyUI",
                "remote_path": "split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
                "local_rel": "models/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
                "size_gb": 8.74,
            },
            {
                "repo_id": "Comfy-Org/Qwen-Image_ComfyUI",
                "remote_path": "split_files/vae/qwen_image_vae.safetensors",
                "local_rel": "models/vae/qwen_image_vae.safetensors",
                "size_gb": 0.24,
            },
        ],
    },
    "qwen_edit_2511": {
        "kind": "image",
        "display_name": "Qwen-Image-Edit 2511 (4-Step Lightning)",
        "badge": "4-STEP COMPOSITOR",
        "description": "Upgraded 1–2 friend photo compositor with tighter multi-person face lock, less drift, and 4-step Lightning LoRA.",
        "requires_image": True,
        "supports_image": True,
        "supports_second_image": True,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 4,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "unsloth/Qwen-Image-Edit-2511-GGUF",
                "remote_path": "qwen-image-edit-2511-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/qwen-image-edit-2511-Q4_K_M.gguf",
                "alt_local_rels": [
                    "models/diffusion_models/qwen_image_edit_2511_fp8_e4m3fn_scaled.safetensors",
                    "models/diffusion_models/qwen-image-edit-2511-Q5_K_M.gguf",
                ],
                "size_gb": 11.96,
            },
            {
                "repo_id": "lightx2v/Qwen-Image-Edit-2511-Lightning",
                "remote_path": "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
                "local_rel": "models/loras/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
                "size_gb": 0.79,
            },
            {
                "repo_id": "Comfy-Org/Qwen-Image_ComfyUI",
                "remote_path": "split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
                "local_rel": "models/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
                "size_gb": 8.74,
            },
            {
                "repo_id": "Comfy-Org/Qwen-Image_ComfyUI",
                "remote_path": "split_files/vae/qwen_image_vae.safetensors",
                "local_rel": "models/vae/qwen_image_vae.safetensors",
                "size_gb": 0.24,
            },
        ],
    },
    # -------------------------------------------------------------------------
    # AUDIO-DRIVEN LIP-SYNC VIDEO (F5-TTS -> TALKING FRIEND)
    # -------------------------------------------------------------------------
    "wan22_s2v": {
        "kind": "video",
        "display_name": "Wan 2.2 S2V 14B (Audio Lip-Sync Talking)",
        "badge": "TALKING / LIP-SYNC",
        "description": "Audio-driven speech-to-video lip-sync: animate any friend photo speaking your cloned F5-TTS voice track.",
        "requires_image": True,
        "supports_image": True,
        "supports_end_image": False,
        "supports_second_image": False,
        "supports_audio": True,
        "requires_audio": True,
        "default_width": 480,
        "default_height": 768,
        "default_fps": 16,
        "default_steps": 16,
        "default_cfg": 3.5,
        "default_frames": 77,
        "frame_step": 4,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "QuantStack/Wan2.2-S2V-14B-GGUF",
                "remote_path": "Wan2.2-S2V-14B-Q4_K_M.gguf",
                "local_rel": "models/diffusion_models/Wan2.2-S2V-14B-Q4_K_M.gguf",
                "alt_local_rels": ["models/diffusion_models/wan2.2_s2v_14B_fp8_scaled.safetensors"],
                "size_gb": 12.91,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/audio_encoders/wav2vec2_large_english_fp16.safetensors",
                "local_rel": "models/audio_encoders/wav2vec2_large_english_fp16.safetensors",
                "size_gb": 0.59,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "local_rel": "models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "size_gb": 6.27,
            },
            {
                "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                "remote_path": "split_files/vae/wan_2.1_vae.safetensors",
                "local_rel": "models/vae/wan_2.1_vae.safetensors",
                "size_gb": 0.24,
            },
            {
                "repo_id": "lightx2v/Wan2.2-Distill-Loras",
                "remote_path": "wan2.2_t2v_A14b_low_noise_lora_rank64_lightx2v_4step_1217.safetensors",
                "local_rel": "models/loras/wan2.2_t2v_A14b_low_noise_lora_rank64_lightx2v_4step_1217.safetensors",
                "optional": True,
                "size_gb": 0.57,
            },
        ],
    },
    # -------------------------------------------------------------------------
    # NEURAL POST-PROCESSING UTILITIES (GPU UPSCALER + RIFE INTERPOLATION)
    # -------------------------------------------------------------------------
    "upscale_ultrasharp": {
        "kind": "utility",
        "display_name": "4x-UltraSharp Neural Upscaler (64 MB)",
        "badge": "AI 4× HD UPSCALE",
        "description": "True neural GPU super-resolution replacing basic Lanczos scaling on 2×/4× HD Polish.",
        "requires_image": True,
        "supports_image": True,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 1,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "Kim2091/UltraSharp",
                "remote_path": "4x-UltraSharp.pth",
                "local_rel": "models/upscale_models/4x-UltraSharp.pth",
                "alt_local_rels": [
                    "models/upscale_models/4x-UltraSharp.safetensors",
                    "models/upscale_models/RealESRGAN_x4plus.pth",
                ],
                "size_gb": 0.06,
            },
        ],
    },
    "rife_vfi": {
        "kind": "utility",
        "display_name": "RIFE v4.26 GPU Frame Interpolation (22 MB)",
        "badge": "GPU 32/48 FPS",
        "description": "Zero-ghosting Comfy-Org RIFE v4.26 GPU optical-flow interpolation for silky 32fps/48fps Wan & LTX videos (~1-2s per clip).",
        "requires_image": False,
        "supports_image": False,
        "supports_second_image": False,
        "supports_audio": False,
        "default_width": 480,
        "default_height": 832,
        "default_steps": 1,
        "default_cfg": 1.0,
        "dim_step": 16,
        "files": [
            {
                "repo_id": "Comfy-Org/Frame-Interpolation",
                "remote_path": "frame_interpolation/rife_v4.26.safetensors",
                "local_rel": "models/frame_interpolation/rife_v4.26.safetensors",
                "alt_local_rels": [
                    "models/frame_interpolation/rife_v4.26_heavy.safetensors",
                    "models/frame_interpolation/rife_v4.25.safetensors",
                    "models/frame_interpolation/film_net_fp16.safetensors",
                ],
                "size_gb": 0.02,
            },
        ],
    },
    "face_swap": {
        "kind": "utility",
        "display_name": "Friend Face Lock Engine (inswapper_128, 700 MB)",
        "badge": "AUTO FACE LOCK",
        "description": "Pure-ONNX automatic 1-2 friend face lock that stamps your real friends' faces onto any generated scene (including unfiltered photos) in under 1 second.",
        "requires_image": True,
        "supports_image": True,
        "supports_second_image": True,
        "supports_audio": False,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 1,
        "default_cfg": 1.0,
        "dim_step": 8,
        "files": [
            {
                "repo_id": "ezioruan/inswapper_128.onnx",
                "remote_path": "inswapper_128.onnx",
                "local_rel": "models/insightface/inswapper_128.onnx",
                "size_gb": 0.52,
            },
            {
                "repo_id": "public-data/insightface",
                "remote_path": "models/buffalo_l/det_10g.onnx",
                "local_rel": "models/insightface/det_10g.onnx",
                "size_gb": 0.02,
            },
            {
                "repo_id": "public-data/insightface",
                "remote_path": "models/buffalo_l/w600k_r50.onnx",
                "local_rel": "models/insightface/w600k_r50.onnx",
                "size_gb": 0.16,
            },
        ],
    },
    # -------------------------------------------------------------------------
    # OFFLINE SUNO-STYLE FULL SONG & MUSIC GENERATION (ACE-STEP 1.5 TURBO)
    # -------------------------------------------------------------------------
    "ace_step_music": {
        "kind": "audio",
        "display_name": "ACE-Step 1.5 Turbo (Offline Songs, 10 GB)",
        "badge": "FAST SONGS + VOCALS",
        "description": "Fast single-file offline song engine — generates full 15s-180s songs with vocals, custom lyrics, or pure instrumentals.",
        "requires_image": False,
        "supports_image": False,
        "supports_second_image": False,
        "supports_audio": True,
        "default_width": 0,
        "default_height": 0,
        "default_steps": 14,
        "default_cfg": 1.0,
        "dim_step": 1,
        "files": [
            {
                "repo_id": "Comfy-Org/ace_step_1.5_ComfyUI_files",
                "remote_path": "checkpoints/ace_step_1.5_turbo_aio.safetensors",
                "local_rel": "models/checkpoints/ace_step_1.5_turbo_aio.safetensors",
                "size_gb": 10.03,
            },
        ],
    },
    "ace_step_music_xl": {
        "kind": "audio",
        "display_name": "ACE-Step 1.5 XL Studio (4B+4B Flagship Music)",
        "badge": "PRO SUNO-GRADE 4B",
        "description": "Massive 4B acoustic DiT + 4B Qwen music planner — dramatically richer vocals, tighter lyric accuracy, and studio-grade melodies.",
        "requires_image": False,
        "supports_image": False,
        "supports_second_image": False,
        "supports_audio": True,
        "default_width": 0,
        "default_height": 0,
        "default_steps": 14,
        "default_cfg": 1.0,
        "dim_step": 1,
        "files": [
            {
                "repo_id": "Comfy-Org/ace_step_1.5_ComfyUI_files",
                "remote_path": "split_files/diffusion_models/acestep_v1.5_xl_turbo_bf16.safetensors",
                "local_rel": "models/diffusion_models/acestep_v1.5_xl_turbo_bf16.safetensors",
                "size_gb": 9.98,
            },
            {
                "repo_id": "Comfy-Org/ace_step_1.5_ComfyUI_files",
                "remote_path": "split_files/text_encoders/qwen_0.6b_ace15.safetensors",
                "local_rel": "models/text_encoders/qwen_0.6b_ace15.safetensors",
                "size_gb": 1.19,
            },
            {
                "repo_id": "Comfy-Org/ace_step_1.5_ComfyUI_files",
                "remote_path": "split_files/text_encoders/qwen_4b_ace15.safetensors",
                "local_rel": "models/text_encoders/qwen_4b_ace15.safetensors",
                "size_gb": 8.38,
            },
            {
                "repo_id": "Comfy-Org/ace_step_1.5_ComfyUI_files",
                "remote_path": "split_files/vae/ace_1.5_vae.safetensors",
                "local_rel": "models/vae/ace_1.5_vae.safetensors",
                "size_gb": 0.34,
            },
        ],
    },
    "kokoro_tts": {
        "kind": "utility",
        "display_name": "Kokoro-82M Neural Studio Voices (350 MB)",
        "badge": "REAL HUMAN VOICES",
        "description": "12 studio-grade realistic human neural voices (US & UK, male & female) replacing basic OS speech — instant offline 24kHz synthesis.",
        "requires_image": False,
        "supports_image": False,
        "supports_second_image": False,
        "supports_audio": True,
        "default_width": 0,
        "default_height": 0,
        "default_steps": 1,
        "default_cfg": 1.0,
        "dim_step": 1,
        "files": [
            {
                "repo_id": "thewh1teagle/kokoro-onnx",
                "remote_path": "kokoro-v1.0.onnx",
                "url": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
                "local_rel": "models/kokoro/kokoro-v1.0.onnx",
                "size_gb": 0.33,
            },
            {
                "repo_id": "thewh1teagle/kokoro-onnx",
                "remote_path": "voices-v1.0.bin",
                "url": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
                "local_rel": "models/kokoro/voices-v1.0.bin",
                "size_gb": 0.03,
            },
        ],
    },
}


class GenerationCanceledError(RuntimeError):
    """Raised when a user cancels an active or queued ComfyUI generation job."""


def read_image_dimensions(image_path: str | Path) -> tuple[int, int] | None:
    """Fast zero-dependency PNG/JPEG/WebP header dimension reader with ffprobe fallback."""
    p = Path(image_path)
    if not p.exists() or not p.is_file():
        return None
    try:
        with open(p, "rb") as fh:
            head = fh.read(64)
            # PNG
            if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
                w, h = struct.unpack(">II", head[16:24])
                if w > 0 and h > 0:
                    return int(w), int(h)
            # WebP
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                chunk = head[12:16]
                if chunk == b"VP8X" and len(head) >= 30:
                    w = 1 + int.from_bytes(head[24:27], "little")
                    h = 1 + int.from_bytes(head[27:30], "little")
                    return w, h
            # JPEG SOF scan
            if head[:2] == b"\xff\xd8":
                fh.seek(2)
                while True:
                    b = fh.read(1)
                    if not b:
                        break
                    if b != b"\xff":
                        continue
                    marker = fh.read(1)
                    while marker == b"\xff":
                        marker = fh.read(1)
                    if not marker:
                        break
                    m = marker[0]
                    if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        seg = fh.read(7)
                        if len(seg) == 7:
                            h, w = struct.unpack(">HH", seg[3:7])
                            if w > 0 and h > 0:
                                return int(w), int(h)
                        break
                    elif m in (0xD8, 0xD9, 0x01) or (0xD0 <= m <= 0xD7):
                        continue
                    else:
                        ln_b = fh.read(2)
                        if len(ln_b) < 2:
                            break
                        seg_len = struct.unpack(">H", ln_b)[0]
                        fh.seek(max(0, seg_len - 2), 1)
    except Exception:
        pass
    try:
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(p)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if pr.returncode == 0 and "x" in pr.stdout:
            w_s, h_s = pr.stdout.strip().splitlines()[0].split("x", 1)
            return int(w_s), int(h_s)
    except Exception:
        pass
    return None


def compute_aspect_matched_dims(
    image_path: str | Path,
    kind: str,
    dim_step: int = 16,
) -> tuple[int, int] | None:
    """Compute aspect-ratio-preserving (width, height) within a fast, VRAM-friendly pixel budget."""
    dims = read_image_dimensions(image_path)
    if not dims:
        return None
    src_w, src_h = dims
    if src_w <= 0 or src_h <= 0:
        return None
    aspect = max(0.45, min(2.2, src_w / src_h))
    if kind == "image":
        target_pixels = 1024 * 1024
        min_d, max_d = 512, 1344
    else:
        target_pixels = 480 * 768
        min_d, max_d = 384, 832
    raw_w = math.sqrt(target_pixels * aspect)
    raw_h = target_pixels / raw_w
    w = snap_dim(int(round(raw_w)), dim_step, minimum=min_d, maximum=max_d)
    h = snap_dim(int(round(raw_h)), dim_step, minimum=min_d, maximum=max_d)
    return w, h


def resolve_auto_model(
    kind: str,
    has_image1: bool = False,
    has_image2: bool = False,
    want_audio: bool = False,
    fast_draft: bool = False,
    intent: str | None = None,
    comfy_dir: Path = COMFYUI_DIR,
) -> str:
    """Pick the highest-quality ready local model automatically based on inputs, intent, and installed weights."""
    avail = get_model_availability(comfy_dir)
    intent_clean = (intent or "").strip().lower()
    if kind == "audio":
        if avail.get("ace_step_music_xl", {}).get("ready"):
            return "ace_step_music_xl"
        return "ace_step_music"
    if kind == "image":
        if intent_clean == "anime":
            priority = ["illustrious_xl", "pony_realism", "chroma_hd", "z_image_turbo", "flux2_klein_9b", "flux2_klein"]
        elif intent_clean in ("uncensored", "unfiltered", "uncensored_friend"):
            priority = ["lustify_sdxl", "pony_realism", "chroma_hd", "z_image_turbo", "krea2_turbo", "illustrious_xl", "flux2_klein_9b", "flux2_klein"]
        elif intent_clean == "photo" and not has_image1:
            priority = ["z_image_turbo", "krea2_turbo", "lustify_sdxl", "chroma_hd", "flux2_klein_9b", "flux2_klein"]
        elif has_image1 and has_image2:
            priority = ["qwen_edit_2511", "qwen_edit", "flux2_klein_9b", "flux2_klein", "krea2_turbo", "z_image_turbo"]
        elif has_image1:
            priority = ["flux2_klein_9b", "flux2_klein", "qwen_edit_2511", "qwen_edit", "krea2_turbo", "z_image_turbo"]
        else:
            priority = ["z_image_turbo", "krea2_turbo", "flux2_klein_9b", "flux2_klein", "lustify_sdxl", "chroma_hd", "illustrious_xl"]
    else:
        if intent_clean == "talk":
            priority = ["wan22_s2v", "wan22_i2v", "wan22_5b"]
        elif intent_clean in ("uncensored_video", "animate_unfiltered", "uncensored") and has_image1:
            priority = ["wan22_remix_i2v", "wan22_smoothmix_i2v", "wan22_i2v", "wan22_5b", "ltx23"]
        elif want_audio or intent_clean == "audio_video":
            priority = ["ltx23", "wan22_i2v" if has_image1 else "wan22_t2v", "wan22_5b"]
        elif has_image1 and not fast_draft:
            priority = ["wan22_i2v", "wan22_remix_i2v", "wan22_smoothmix_i2v", "wan22_5b", "ltx23"]
        elif not has_image1 and not fast_draft:
            priority = ["wan22_t2v", "wan22_5b", "ltx23"]
        else:
            priority = ["wan22_5b", "ltx23", "wan22_t2v", "wan22_i2v"]

    for mid in priority:
        if mid in avail and avail[mid]["ready"]:
            if avail[mid]["requires_image"] and not has_image1:
                continue
            return mid
    return priority[0]


def get_starter_packs(
    comfy_dir: Path = COMFYUI_DIR,
    avail: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return 1-click GPU-matched Starter Packs with deduplicated download sizes and readiness."""
    vram_mb = int(detect_gpu_info().get("vram_mb") or 0)
    avail = avail if avail is not None else get_model_availability(comfy_dir)

    pack_defs = [
        {
            "id": "fast_8gb",
            "title": "Fast Everyday Creator Pack (8–12 GB GPU)",
            "badge": "RECOMMENDED 8GB+" if vram_mb < 14000 else "FAST COMPACT",
            "description": "Z-Image-Turbo (photorealism + crisp text) + FLUX.2 Klein 4B (friend photo edits) + 4x-UltraSharp HD + RIFE 32fps.",
            "model_ids": ["z_image_turbo", "flux2_klein", "upscale_ultrasharp", "rife_vfi"],
            "recommended": vram_mb < 14000,
        },
        {
            "id": "hq_16gb",
            "title": "Pro Studio Realism + Video Pack (16 GB+ GPU)",
            "badge": "RECOMMENDED 16GB+" if vram_mb >= 14000 else "PRO QUALITY",
            "description": "Z-Image-Turbo + FLUX.2 Klein 9B (pro friend edits) + Wan 2.2 14B I2V (photo animation) + 4x-UltraSharp + RIFE 32fps.",
            "model_ids": ["z_image_turbo", "flux2_klein_9b", "wan22_i2v", "upscale_ultrasharp", "rife_vfi"],
            "recommended": vram_mb >= 14000,
        },
        {
            "id": "uncensored_meme_pack",
            "title": "Unfiltered Memes + Automatic Friend Face Lock (7.2 GB)",
            "badge": "UNFILTERED + FACE LOCK",
            "description": "LUSTIFY! SDXL v2.0 (raw uncensored photorealism) + Automatic 1-2 Friend Face Lock (inswapper_128) + 4x-UltraSharp HD + RIFE 32fps.",
            "model_ids": ["lustify_sdxl", "face_swap", "upscale_ultrasharp", "rife_vfi"],
            "recommended": False,
        },
        {
            "id": "music_pack",
            "title": "Offline Music & Real Human Voices Pack (10.4 GB)",
            "badge": "SONGS + REAL VOICES",
            "description": "ACE-Step 1.5 Turbo offline song generator + Kokoro-82M (12 realistic human neural voices for speech & talking friends).",
            "model_ids": ["ace_step_music", "kokoro_tts"],
            "recommended": False,
        },
        {
            "id": "music_xl_pack",
            "title": "Pro Studio XL Music Upgrade (4B+4B Flagship, 19.9 GB)",
            "badge": "PRO SUNO-GRADE",
            "description": "ACE-Step 1.5 XL 4B DiT + Qwen 4B Music Planner + Kokoro-82M Real Voices — dramatically richer vocals, melodies, and lyric fidelity.",
            "model_ids": ["ace_step_music_xl", "kokoro_tts"],
            "recommended": False,
        },
        {
            "id": "anime_civitai",
            "title": "Anime, 2.5D & CivitAI Pack (Illustrious XL)",
            "badge": "CIVITAI FAVORITE",
            "description": "Single-file Illustrious XL v2.0 + 4x-UltraSharp HD — unlocks thousands of CivitAI anime & 2.5D LoRAs/checkpoints.",
            "model_ids": ["illustrious_xl", "upscale_ultrasharp"],
            "recommended": False,
        },
    ]

    out: list[dict[str, Any]] = []
    for p in pack_defs:
        seen_rels: set[str] = set()
        missing_gb = 0.0
        total_gb = 0.0
        ready_count = 0
        downloading = False
        for mid in p["model_ids"]:
            spec = MODEL_SPECS.get(mid)
            if not spec:
                continue
            info = avail.get(mid, {})
            if info.get("ready"):
                ready_count += 1
            dl = info.get("download")
            if isinstance(dl, dict) and dl.get("status") == "downloading":
                downloading = True
            for f in spec["files"]:
                rel = f["local_rel"]
                if rel in seen_rels or f.get("optional"):
                    continue
                seen_rels.add(rel)
                total_gb += float(f["size_gb"])
                if _resolve_existing_slot_file(f, comfy_dir) is None:
                    missing_gb += float(f["size_gb"])
        out.append(
            {
                **p,
                "ready": ready_count == len(p["model_ids"]),
                "ready_count": ready_count,
                "total_models": len(p["model_ids"]),
                "total_gb": round(total_gb, 2),
                "missing_gb": round(missing_gb, 2),
                "downloading": downloading,
            }
        )
    return out


def write_asset_metadata(asset_path: Path, meta: dict[str, Any]) -> Path:
    meta_path = asset_path.with_suffix(asset_path.suffix + ".meta.json")
    payload = {**meta, "created_at": datetime.now(timezone.utc).isoformat()}
    meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return meta_path


def read_asset_metadata(asset_path: Path) -> dict[str, Any] | None:
    meta_path = asset_path.with_suffix(asset_path.suffix + ".meta.json")
    if not meta_path.exists():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


_BUILTIN_LORA_PREFIXES = (
    "wan2.2_i2v_a14b_",
    "wan2.2_i2v_lightx2v_",
    "wan2.2_t2v_a14b_",
    "wan2.2_t2v_lightx2v_",
    "qwen-image-edit-2509-lightning",
    "qwen-image-edit-2511-lightning",
)


def _classify_lora_family(filename: str) -> str:
    low = filename.lower()
    if "wan" in low:
        return "wan"
    if "ltx" in low:
        return "ltx"
    if "flux" in low or "klein" in low:
        return "flux"
    if "qwen" in low:
        return "qwen"
    if "krea" in low:
        return "krea2"
    if "chroma" in low:
        return "chroma"
    if any(k in low for k in ("illustrious", "pony", "noobai", "sdxl", "janku")):
        return "illustrious"
    if any(k in low for k in ("z_image", "z-image", "zimage", "zit", "lumina", "zenith")):
        return "z_image"
    return "universal"


def _classify_checkpoint_family(filename: str, folder: str) -> tuple[str, list[str]]:
    low = filename.lower()
    if any(k in low for k in ("z_image", "z-image", "zimage", "zit", "zenith", "lumina")):
        return "z_image", ["z_image_turbo"]
    if "krea" in low:
        return "krea2", ["krea2_turbo"]
    if "chroma" in low:
        return "chroma", ["chroma_hd"]
    if "klein" in low or "flux" in low:
        return "flux", ["flux2_klein_9b", "flux2_klein"]
    if "qwen" in low:
        return "qwen", ["qwen_edit_2511", "qwen_edit"]
    if "ace_step" in low or "acestep" in low:
        return "audio", ["ace_step_music"]
    if "wan" in low:
        return "wan", ["wan22_i2v", "wan22_remix_i2v", "wan22_smoothmix_i2v", "wan22_t2v"]
    if "ltx" in low:
        return "ltx", ["ltx23"]
    if folder == "checkpoints" or any(k in low for k in ("illustrious", "pony", "lustify", "biglust", "noobai", "sdxl", "janku", "wai", "biglove")):
        return "illustrious", ["lustify_sdxl", "pony_realism", "illustrious_xl"]
    return "z_image", ["z_image_turbo", "krea2_turbo", "chroma_hd"]


def _get_custom_models_root() -> Path | None:
    """Return optional user-customized download destination root without disturbing COMFYUI_DIR."""
    try:
        from .download_center import download_center

        return download_center.get_custom_destination()
    except Exception:
        return None


def list_custom_checkpoints(comfy_dir: Path = COMFYUI_DIR) -> list[dict[str, Any]]:
    """Auto-discover community CivitAI checkpoints and diffusion models across checkpoints/ & diffusion_models/."""
    builtin_names: set[str] = set()
    for spec in MODEL_SPECS.values():
        for f in spec["files"]:
            builtin_names.add(Path(f["local_rel"]).name.lower())
            for alt in f.get("alt_local_rels", ()):
                builtin_names.add(Path(alt).name.lower())

    roots = [comfy_dir]
    if comfy_dir == COMFYUI_DIR:
        custom = _get_custom_models_root()
        if custom is not None and custom != comfy_dir:
            roots.append(custom)

    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for base_dir in roots:
        for folder in ("checkpoints", "diffusion_models"):
            root = base_dir / "models" / folder
            if not root.exists():
                continue
            for p in sorted(root.rglob("*")):
                if not p.is_file() or p.suffix.lower() not in (".safetensors", ".gguf", ".ckpt"):
                    continue
                try:
                    sz = p.stat().st_size
                except OSError:
                    continue
                if sz < 50 * 1024 * 1024:
                    continue
                rel_name = p.relative_to(root).as_posix()
                dedup_key = (folder, rel_name.lower())
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)
                family, compat = _classify_checkpoint_family(rel_name, folder)
                out.append(
                    {
                        "name": rel_name,
                        "filename": p.name,
                        "folder": folder,
                        "family": family,
                        "compatible_models": compat,
                        "size_gb": round(sz / (1024**3), 2),
                        "is_builtin": p.name.lower() in builtin_names,
                    }
                )
    # Community/custom checkpoints first so CivitAI installs stand out cleanly
    out.sort(key=lambda x: (x["is_builtin"], x["name"].lower()))
    return out


def _load_lora_triggers(triggers_file: Path | None) -> dict[str, str]:
    if not triggers_file or not triggers_file.exists():
        return {}
    try:
        data = json.loads(triggers_file.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_lora_trigger(triggers_file: Path, lora_name: str, trigger_word: str) -> dict[str, str]:
    triggers_file.parent.mkdir(parents=True, exist_ok=True)
    cur = _load_lora_triggers(triggers_file)
    clean_trig = (trigger_word or "").strip()[:160]
    if clean_trig:
        cur[lora_name] = clean_trig
    else:
        cur.pop(lora_name, None)
    triggers_file.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    return cur


def list_available_loras(
    comfy_dir: Path = COMFYUI_DIR,
    triggers_file: Path | None = None,
) -> list[dict[str, Any]]:
    """Auto-discover user and built-in LoRA files in ComfyUI/models/loras/ with family tags & trigger words."""
    roots = [comfy_dir]
    if comfy_dir == COMFYUI_DIR:
        custom = _get_custom_models_root()
        if custom is not None and custom != comfy_dir:
            roots.append(custom)

    triggers = _load_lora_triggers(triggers_file)
    out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for base_dir in roots:
        loras_root = base_dir / "models" / "loras"
        if not loras_root.exists():
            continue
        for p in sorted(loras_root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in (".safetensors", ".pt", ".ckpt"):
                continue
            if p.stat().st_size < 1024:
                continue
            rel_name = p.relative_to(loras_root).as_posix()
            if rel_name.lower() in seen_names:
                continue
            seen_names.add(rel_name.lower())
            base_low = p.name.lower()
            is_builtin = any(base_low.startswith(pref) for pref in _BUILTIN_LORA_PREFIXES)
            out.append(
                {
                    "name": rel_name,
                    "filename": p.name,
                    "family": _classify_lora_family(rel_name),
                    "size_mb": round(p.stat().st_size / (1024 * 1024), 1),
                    "is_builtin": is_builtin,
                    "trigger": triggers.get(rel_name, ""),
                }
            )
    # User LoRAs first, then builtin speed LoRAs
    out.sort(key=lambda x: (x["is_builtin"], x["name"].lower()))
    return out


def _attach_user_loras(
    graph: dict[str, Any],
    model_ref: list[Any],
    loras: list[dict[str, Any]] | None,
    prefix: str = "ulora",
) -> list[Any]:
    """Chain up to 3 user-selected LoRAs via LoraLoaderModelOnly without disturbing existing node IDs."""
    cur = model_ref
    if not loras:
        return cur
    for idx, item in enumerate(loras[:3]):
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        strength = max(-2.0, min(2.0, float(item.get("strength", 0.8))))
        nid = f"{prefix}_{idx}"
        graph[nid] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": cur,
                "lora_name": name,
                "strength_model": strength,
            },
        }
        cur = [nid, 0]
    return cur


def _apply_lora_triggers(prompt: str, loras: list[dict[str, Any]] | None) -> str:
    if not loras:
        return prompt
    additions: list[str] = []
    low = (prompt or "").lower()
    for item in loras[:3]:
        trig = str(item.get("trigger") or "").strip()
        if trig and trig.lower() not in low:
            additions.append(trig)
            low += " " + trig.lower()
    if not additions:
        return prompt
    return f"{', '.join(additions)}, {prompt}" if prompt else ", ".join(additions)


def build_ultrasharp_upscale_workflow(
    image_filename: str,
    model_name: str = "4x-UltraSharp.pth",
    target_width: int | None = None,
    target_height: int | None = None,
    filename_prefix: str = "clipforge/upscale_hd",
) -> dict[str, Any]:
    """Native ComfyUI GPU super-resolution using 4x-UltraSharp / RealESRGAN with optional exact 2x downscale."""
    graph: dict[str, Any] = {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": model_name}},
        "3": {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
    }
    img_out = ["3", 0]
    if target_width and target_height:
        graph["4"] = {
            "class_type": "ImageScale",
            "inputs": {
                "image": ["3", 0],
                "upscale_method": "lanczos",
                "width": int(target_width),
                "height": int(target_height),
                "crop": "disabled",
            },
        }
        img_out = ["4", 0]
    graph["5"] = {"class_type": "SaveImage", "inputs": {"images": img_out, "filename_prefix": filename_prefix}}
    return graph


def build_rife_interpolate_workflow(
    video_filename: str,
    model_name: str = "rife_v4.26.safetensors",
    multiplier: int = 2,
    output_fps: float = 32.0,
    filename_prefix: str = "clipforge/rife_smooth",
) -> dict[str, Any]:
    """Native ComfyUI GPU RIFE v4.26 frame interpolation preserving original audio stream."""
    mult = max(2, min(4, int(multiplier)))
    return {
        "1": {"class_type": "LoadVideo", "inputs": {"file": video_filename}},
        "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
        "3": {"class_type": "FrameInterpolationModelLoader", "inputs": {"model_name": model_name}},
        "4": {
            "class_type": "FrameInterpolate",
            "inputs": {"interp_model": ["3", 0], "images": ["2", 0], "multiplier": mult},
        },
        "5": {
            "class_type": "CreateVideo",
            "inputs": {"images": ["4", 0], "fps": float(output_fps), "audio": ["2", 1]},
        },
        "6": {
            "class_type": "SaveVideo",
            "inputs": {"video": ["5", 0], "filename_prefix": filename_prefix, "format": "mp4"},
        },
    }


def polish_image_hd(
    image_path: Path,
    output_dir: Path,
    scale: int = 2,
    prefer_ai: bool = True,
    base_url: str = COMFYUI_URL,
    comfy_dir: Path = COMFYUI_DIR,
) -> dict[str, Any]:
    """1-click 2x/4x HD neural upscale (4x-UltraSharp on GPU when installed, with clean FFmpeg Lanczos fallback)."""
    src = Path(image_path).resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"Image not found: {src}")
    factor = 4 if scale >= 4 else (2 if scale >= 2 else 1)
    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex[:6]
    stem = src.stem[:48]
    dest = (output_dir / f"{stem}_hd_{run_id}.png").resolve()
    orig_dims = read_image_dimensions(src)

    engine_used = "ffmpeg_lanczos"
    upscale_fp = _resolve_existing_slot_file(MODEL_SPECS["upscale_ultrasharp"]["files"][0], comfy_dir)

    if prefer_ai and factor >= 2 and upscale_fp is not None:
        try:
            ensure_comfyui_running(comfy_dir=comfy_dir, base_url=base_url, wait_sec=45.0)
            up_name = _upload_image_to_comfyui(src, base_url=base_url)
            t_w = (orig_dims[0] * factor) if (orig_dims and factor < 4) else None
            t_h = (orig_dims[1] * factor) if (orig_dims and factor < 4) else None
            wf = build_ultrasharp_upscale_workflow(
                image_filename=up_name,
                model_name=upscale_fp.name,
                target_width=t_w,
                target_height=t_h,
                filename_prefix=f"clipforge/hd_{run_id}",
            )
            _pid, img_info, _elapsed = _execute_comfyui_workflow(
                workflow=wf,
                base_url=base_url,
                timeout_sec=180.0,
                extensions=(".png", ".jpg", ".jpeg", ".webp"),
            )
            view_resp = httpx.get(f"{base_url}/view", params=img_info, timeout=60.0)
            view_resp.raise_for_status()
            dest.write_bytes(view_resp.content)
            engine_used = upscale_fp.stem
        except Exception:
            engine_used = "ffmpeg_lanczos"

    if not dest.exists() or dest.stat().st_size < 1024:
        vf = f"scale=iw*{factor}:ih*{factor}:flags=lanczos,unsharp=5:5:0.75:3:3:0.30"
        res = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-i", str(src), "-vf", vf, "-frames:v", "1", str(dest)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0 or not dest.exists():
            raise RuntimeError(f"HD polish failed: {(res.stderr or '')[-400:]}")

    orig_meta = read_asset_metadata(src) or {}
    write_asset_metadata(
        dest,
        {**orig_meta, "polished_from": src.name, "parent_image": src.name, "hd_scale": factor, "hd_engine": engine_used},
    )
    dims = read_image_dimensions(dest) or (0, 0)
    return {
        "image_path": str(dest),
        "filename": dest.name,
        "width": dims[0],
        "height": dims[1],
        "engine": engine_used,
        "file_size_bytes": dest.stat().st_size,
    }


def apply_prompt_preset(
    prompt: str,
    preset_id: str | None,
    camera_preset: str | None = None,
) -> str:
    parts: list[str] = []
    clean = (prompt or "").strip()
    if clean:
        parts.append(clean)
    if preset_id and preset_id != "none" and preset_id in PROMPT_PRESETS:
        s = PROMPT_PRESETS[preset_id]["suffix"].strip()
        if s:
            parts.append(s)
    if camera_preset and camera_preset != "none" and camera_preset in CAMERA_PRESETS:
        c = CAMERA_PRESETS[camera_preset]["suffix"].strip()
        if c:
            parts.append(c)
    return ", ".join(parts)


def _resolve_existing_slot_file(file_spec: dict[str, Any], comfy_dir: Path) -> Path | None:
    """Return an existing file on disk satisfying a MODEL_SPECS file slot (primary, alt, or scan_dir checkpoint)."""
    roots = [comfy_dir]
    if comfy_dir == COMFYUI_DIR:
        custom = _get_custom_models_root()
        if custom is not None and custom != comfy_dir:
            roots.append(custom)

    # On 14GB+ GPUs, prefer full/FP8 safetensors when both variants exist on disk
    prefer_alt = int(detect_gpu_info().get("vram_mb") or 0) >= 14000
    for base_dir in roots:
        primary = base_dir / file_spec["local_rel"]
        alts = [base_dir / rel for rel in file_spec.get("alt_local_rels", ())]
        ordered = [*alts, primary] if prefer_alt else [primary, *alts]
        for cand in ordered:
            if cand.exists() and cand.stat().st_size > 1024 * 1024:
                return cand
        scan_dir = file_spec.get("scan_dir")
        if scan_dir:
            sroot = base_dir / scan_dir
            if sroot.exists():
                cands = [
                    p
                    for p in sorted(sroot.rglob("*"))
                    if p.is_file() and p.suffix.lower() in (".safetensors", ".ckpt") and p.stat().st_size > 100 * 1024 * 1024
                ]
                if cands:
                    return cands[0]
    return None


def _resolve_model_slot_filename(model_id: str, slot_index: int, comfy_dir: Path) -> str:
    """Resolve the basename (for ComfyUI loader inputs) of a model slot from disk or default spec."""
    file_spec = MODEL_SPECS[model_id]["files"][slot_index]
    found = _resolve_existing_slot_file(file_spec, comfy_dir)
    if found is not None:
        return found.name
    return Path(file_spec["local_rel"]).name


def _unet_loader_node(unet_name: str) -> dict[str, Any]:
    """Build either UnetLoaderGGUF (for .gguf) or native ComfyUI UNETLoader (for .safetensors)."""
    if unet_name.lower().endswith(".gguf"):
        return {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet_name}}
    return {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}}


def snap_dim(val: int, step: int, minimum: int = 256, maximum: int = 1536) -> int:
    clamped = max(minimum, min(maximum, int(val)))
    return max(minimum, (clamped // step) * step)


def snap_frames(num_frames: int, step: int, minimum: int = 17, maximum: int = 161) -> int:
    clamped = max(minimum, min(maximum, int(num_frames)))
    k = max(1, round((clamped - 1) / step))
    return k * step + 1


# ---------------------------------------------------------------------------
# Resumable In-Process Model Download Manager (Direct HTTP Range -> ComfyUI)
# ---------------------------------------------------------------------------
@dataclass
class DownloadState:
    model_id: str
    status: str = "idle"  # idle | downloading | completed | failed | canceled
    current_file: str = ""
    file_index: int = 0
    total_files: int = 0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_mbps: float = 0.0
    error: str | None = None
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)


class ModelDownloadManager:
    """Streams HuggingFace model files with HTTP Range resume & exact live progress into the local ComfyUI dir."""

    def __init__(self, comfy_dir: Path = COMFYUI_DIR) -> None:
        self.comfy_dir = comfy_dir
        self._lock = threading.Lock()
        self._states: dict[str, DownloadState] = {}
        self._file_locks: dict[str, threading.Lock] = {}

    def _get_file_lock(self, local_rel: str) -> threading.Lock:
        with self._lock:
            if local_rel not in self._file_locks:
                self._file_locks[local_rel] = threading.Lock()
            return self._file_locks[local_rel]

    @staticmethod
    def _serialize_state(st: DownloadState) -> dict[str, Any]:
        total = max(0, int(st.total_bytes))
        done = max(0, int(st.downloaded_bytes))
        if total > 0:
            done = min(done, total)
        remaining = max(0, total - done)
        pct = round((done / total) * 100.0, 1) if total > 0 else (100.0 if st.status == "completed" else 0.0)
        spd = max(0.0, float(st.speed_mbps)) if st.status == "downloading" else 0.0
        eta_sec: float | None = None
        if st.status == "completed":
            eta_sec = 0.0
        elif st.status == "downloading" and spd > 0.01 and remaining > 0:
            eta_sec = round(remaining / (spd * 1024.0 * 1024.0), 1)
        return {
            "model_id": st.model_id,
            "display_name": str(MODEL_SPECS.get(st.model_id, {}).get("display_name") or st.model_id),
            "status": st.status,
            "current_file": st.current_file,
            "file_index": st.file_index,
            "total_files": st.total_files,
            "downloaded_bytes": done,
            "total_bytes": total,
            "remaining_bytes": remaining,
            "downloaded_gb": round(done / (1024**3), 2),
            "total_gb": round(total / (1024**3), 2),
            "pct": min(100.0, pct),
            "speed_mbps": round(spd, 2),
            "eta_sec": eta_sec,
            "started_at": st.started_at,
            "updated_at": st.updated_at,
            "error": st.error,
        }

    def get_state_dict(self, model_id: str) -> dict[str, Any] | None:
        with self._lock:
            st = self._states.get(model_id)
            if not st:
                return None
            return self._serialize_state(st)

    def list_downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._serialize_state(st) for st in self._states.values() if st.status != "idle"]

    def clear_finished(self) -> int:
        with self._lock:
            remove_ids = [mid for mid, st in self._states.items() if st.status in ("completed", "failed", "canceled")]
            for mid in remove_ids:
                del self._states[mid]
            return len(remove_ids)

    def cancel_download(self, model_id: str) -> bool:
        with self._lock:
            st = self._states.get(model_id)
            if st and st.status == "downloading":
                st.cancel_event.set()
                st.status = "canceled"
                st.speed_mbps = 0.0
                st.updated_at = time.time()
                return True
            return False

    def start_download(self, model_id: str) -> dict[str, Any]:
        if model_id not in MODEL_SPECS:
            raise ValueError(f"Unknown model '{model_id}'. Valid: {sorted(MODEL_SPECS.keys())}")

        with self._lock:
            existing = self._states.get(model_id)
            if existing and existing.status == "downloading":
                return self.get_state_dict(model_id) or {}
            spec = MODEL_SPECS[model_id]
            est_total = int(sum(f["size_gb"] for f in spec["files"]) * (1024**3))
            now_ts = time.time()
            st = DownloadState(
                model_id=model_id,
                status="downloading",
                total_files=len(spec["files"]),
                total_bytes=est_total,
                started_at=now_ts,
                updated_at=now_ts,
            )
            self._states[model_id] = st

        t = threading.Thread(target=self._worker, args=(model_id, st), daemon=True)
        t.start()
        return self.get_state_dict(model_id) or {}

    def _worker(self, model_id: str, st: DownloadState) -> None:
        spec = MODEL_SPECS[model_id]
        files = spec["files"]
        hf_token = os.environ.get("HF_TOKEN")
        base_headers = {"User-Agent": "ClipForge/1.0"}
        if hf_token:
            base_headers["Authorization"] = f"Bearer {hf_token}"

        try:
            # Resolve exact sizes upfront where possible
            exact_sizes: list[int] = []
            for f in files:
                existing_fp = _resolve_existing_slot_file(f, self.comfy_dir)
                if existing_fp is not None:
                    exact_sizes.append(existing_fp.stat().st_size)
                else:
                    url = f.get("url") or f"https://huggingface.co/{f['repo_id']}/resolve/main/{f['remote_path']}"
                    try:
                        r = httpx.head(url, headers=base_headers, follow_redirects=True, timeout=15.0)
                        sz = int(r.headers.get("content-length") or 0)
                        exact_sizes.append(sz if sz > 0 else int(f["size_gb"] * (1024**3)))
                    except Exception:
                        exact_sizes.append(int(f["size_gb"] * (1024**3)))

            with self._lock:
                st.total_bytes = sum(exact_sizes)

            completed_bytes = 0
            for idx, f in enumerate(files):
                if st.cancel_event.is_set():
                    with self._lock:
                        st.status = "canceled"
                    return

                dest = self.comfy_dir / f["local_rel"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                file_lock = self._get_file_lock(f["local_rel"])

                with file_lock:
                    existing_fp = _resolve_existing_slot_file(f, self.comfy_dir)
                    if existing_fp is not None:
                        completed_bytes += existing_fp.stat().st_size
                        with self._lock:
                            st.file_index = idx + 1
                            st.current_file = existing_fp.name
                            st.downloaded_bytes = completed_bytes
                        continue

                    part = dest.with_name(dest.name + ".part")
                    resume_pos = part.stat().st_size if part.exists() else 0
                    url = f.get("url") or f"https://huggingface.co/{f['repo_id']}/resolve/main/{f['remote_path']}"
                    headers = dict(base_headers)
                    if resume_pos > 0:
                        headers["Range"] = f"bytes={resume_pos}-"

                    with self._lock:
                        st.file_index = idx + 1
                        st.current_file = dest.name
                        st.downloaded_bytes = completed_bytes + resume_pos

                    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0, read=60.0)) as client:
                        with client.stream("GET", url, headers=headers) as resp:
                            if resp.status_code == 416 and part.exists() and part.stat().st_size >= exact_sizes[idx]:
                                part.replace(dest)
                                completed_bytes += dest.stat().st_size
                                continue
                            if resp.status_code not in (200, 206):
                                raise RuntimeError(f"HTTP {resp.status_code} downloading {dest.name}")

                            mode = "ab" if resp.status_code == 206 and resume_pos > 0 else "wb"
                            if mode == "wb":
                                resume_pos = 0

                            t_last = time.perf_counter()
                            bytes_since = 0
                            written_file = resume_pos
                            with open(part, mode) as fh:
                                for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                                    if st.cancel_event.is_set():
                                        with self._lock:
                                            st.status = "canceled"
                                        return
                                    fh.write(chunk)
                                    n = len(chunk)
                                    written_file += n
                                    bytes_since += n
                                    now = time.perf_counter()
                                    dt = now - t_last
                                    if dt >= 0.4:
                                        spd = (bytes_since / (1024 * 1024)) / dt
                                        with self._lock:
                                            st.downloaded_bytes = completed_bytes + written_file
                                            st.speed_mbps = spd if st.speed_mbps <= 0.01 else (0.35 * spd + 0.65 * st.speed_mbps)
                                            st.updated_at = time.time()
                                        t_last = now
                                        bytes_since = 0

                    part.replace(dest)
                    completed_bytes += dest.stat().st_size
                    with self._lock:
                        st.downloaded_bytes = completed_bytes
                        st.updated_at = time.time()

            with self._lock:
                st.status = "completed"
                st.downloaded_bytes = st.total_bytes
                st.speed_mbps = 0.0
                st.current_file = ""
                st.updated_at = time.time()
        except Exception as exc:
            with self._lock:
                if not st.cancel_event.is_set():
                    st.status = "failed"
                    st.speed_mbps = 0.0
                    st.error = str(exc)
                    st.updated_at = time.time()


download_manager = ModelDownloadManager()


def get_model_availability(comfy_dir: Path = COMFYUI_DIR) -> dict[str, dict[str, Any]]:
    """Inspect all video & image model bundles in the local ComfyUI directory plus any active download progress."""
    report: dict[str, dict[str, Any]] = {}
    for model_id, spec in MODEL_SPECS.items():
        present: list[str] = []
        missing: list[dict[str, Any]] = []
        required_missing: list[dict[str, Any]] = []
        total_gb = 0.0
        using_safetensors_unet = False
        optional_present: set[str] = set()
        for f in spec["files"]:
            found_fp = _resolve_existing_slot_file(f, comfy_dir)
            if found_fp is not None:
                try:
                    rel_str = found_fp.relative_to(comfy_dir).as_posix()
                except ValueError:
                    rel_str = found_fp.name
                present.append(rel_str)
                if f.get("optional"):
                    optional_present.add(f["local_rel"])
                total_gb += found_fp.stat().st_size / (1024**3)
                if "diffusion_models" in f["local_rel"] and found_fp.suffix.lower() == ".safetensors":
                    using_safetensors_unet = True
            else:
                total_gb += f["size_gb"]
                fp = comfy_dir / f["local_rel"]
                part = fp.with_name(fp.name + ".part")
                partial_gb = round(part.stat().st_size / (1024**3), 2) if part.exists() else 0.0
                miss_entry = {
                    "file": f["local_rel"],
                    "size_gb": f["size_gb"],
                    "partial_gb": partial_gb,
                    "optional": bool(f.get("optional")),
                }
                missing.append(miss_entry)
                if not f.get("optional"):
                    required_missing.append(miss_entry)

        def_steps = spec["default_steps"]
        def_cfg = spec["default_cfg"]
        if model_id == "qwen_edit" and "models/loras/Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors" not in optional_present:
            def_steps = 20
            def_cfg = 2.5

        dl_state = None
        try:
            from .download_center import download_center

            dl_state = download_center.get_model_download_dict(model_id)
        except Exception:
            dl_state = None
        if dl_state is None:
            dl_state = download_manager.get_state_dict(model_id)
        report[model_id] = {
            "id": model_id,
            "kind": spec["kind"],
            "display_name": spec["display_name"],
            "badge": spec["badge"],
            "description": spec["description"],
            "ready": len(required_missing) == 0,
            "variant": "safetensors" if using_safetensors_unet else "gguf",
            "requires_image": spec["requires_image"],
            "supports_image": spec["supports_image"],
            "supports_end_image": spec.get("supports_end_image", False),
            "supports_second_image": spec["supports_second_image"],
            "supports_audio": spec["supports_audio"],
            "requires_audio": spec.get("requires_audio", False),
            "defaults": {
                "width": spec["default_width"],
                "height": spec["default_height"],
                "steps": def_steps,
                "cfg": def_cfg,
                "frames": spec.get("default_frames"),
                "fps": spec.get("default_fps"),
            },
            "present_count": len(present),
            "total_files": len(spec["files"]),
            "total_gb": round(total_gb, 2),
            "missing_files": required_missing,
            "missing_gb": round(sum(m["size_gb"] for m in required_missing), 2),
            "download": dl_state,
        }
    return report


def is_comfyui_reachable(base_url: str = COMFYUI_URL) -> bool:
    try:
        parsed = urlparse(base_url)
        is_local = (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1")
        t_out = 0.35 if is_local else 1.5
        r = httpx.get(f"{base_url}/system_stats", timeout=t_out)
        return r.status_code == 200
    except Exception:
        return False


_COMFY_PROC: subprocess.Popen[Any] | None = None
_COMFY_START_LOCK = threading.Lock()


def ensure_comfyui_running(
    comfy_dir: Path = COMFYUI_DIR,
    base_url: str = COMFYUI_URL,
    wait_sec: float = 45.0,
) -> dict[str, Any]:
    """Start headless ComfyUI on the configured loopback URL if not already listening."""
    global _COMFY_PROC
    if is_comfyui_reachable(base_url):
        return {"running": True, "url": base_url, "started_now": False}

    with _COMFY_START_LOCK:
        if is_comfyui_reachable(base_url):
            return {"running": True, "url": base_url, "started_now": False}

        py_exe = resolve_comfyui_python(comfy_dir)
        main_py = comfy_dir / "main.py"
        if py_exe is None or not main_py.exists():
            raise RuntimeError(
                f"ComfyUI installation not found at {comfy_dir}. "
                "Set CLIPFORGE_COMFYUI_DIR to your ComfyUI folder (with .venv/ or venv/)."
            )

        parsed = urlparse(base_url)
        listen_host = parsed.hostname or "127.0.0.1"
        listen_port = str(parsed.port or 8188)

        tmp_dir = comfy_dir / ".tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        log_path = comfy_dir / "comfyui_server.log"

        # Strip PyInstaller _MEIPASS paths from PATH / LD_LIBRARY_PATH so ComfyUI never loads bundled libs
        clean_env = clean_pyinstaller_env()
        env = {
            **clean_env,
            "HF_HOME": str(comfy_dir / ".hf-cache"),
            "TMP": str(tmp_dir),
            "TEMP": str(tmp_dir),
            "TMPDIR": str(tmp_dir),
            "PYTHONUTF8": "1",
        }
        extra_args_raw = os.environ.get("CLIPFORGE_COMFYUI_ARGS", "").strip()
        if extra_args_raw:
            extra_args = shlex.split(extra_args_raw)
        else:
            gpu = detect_gpu_info()
            vram_mb = int(gpu.get("vram_mb") or 0)
            try:
                from .hardware_monitor import hardware_monitor

                extra_args = hardware_monitor.get_comfyui_launch_args(vram_mb)
            except Exception:
                if vram_mb == 0 or vram_mb <= 10240:
                    extra_args = ["--lowvram", "--reserve-vram", "1.5"]
                elif vram_mb < 22000:
                    extra_args = ["--reserve-vram", "3.0"]
                else:
                    extra_args = ["--reserve-vram", "2.0"]

        if "--preview-method" not in extra_args:
            extra_args.extend(["--preview-method", "latent2rgb"])

        if "--extra-model-paths-config" not in extra_args:
            try:
                from .download_center import download_center

                extra_yaml = download_center.extra_model_paths_file
                if download_center.get_custom_destination() is not None and extra_yaml.exists():
                    extra_args.extend(["--extra-model-paths-config", str(extra_yaml)])
            except Exception:
                pass

        # Auto-enable SageAttention if installed in ComfyUI's venv (major RTX 40-series Ada speedup)
        if "--use-sage-attention" not in extra_args:
            venv_root = py_exe.parent.parent
            has_sage = (venv_root / "Lib" / "site-packages" / "sageattention").exists() or any(
                (venv_root / "lib").glob("python*/site-packages/sageattention")
            )
            if has_sage:
                extra_args.append("--use-sage-attention")

        cmd = [
            str(py_exe),
            str(main_py),
            "--listen",
            listen_host,
            "--port",
            listen_port,
            *extra_args,
            "--disable-auto-launch",
        ]
        with open(log_path, "ab") as log_fh:
            _COMFY_PROC = subprocess.Popen(
                cmd,
                cwd=str(comfy_dir),
                stdout=log_fh,
                stderr=log_fh,
                env=env,
                **detached_popen_kwargs(),
            )

        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            if is_comfyui_reachable(base_url):
                return {"running": True, "url": base_url, "started_now": True}
            time.sleep(1.0)

        raise RuntimeError(
            f"ComfyUI failed to become reachable at {base_url} within {wait_sec}s. Check {log_path}"
        )


# ---------------------------------------------------------------------------
# Verified ComfyUI Video Workflow Builders
# ---------------------------------------------------------------------------
def build_wan22_i2v_workflow(
    prompt: str,
    image_filename: str,
    end_image_filename: str | None = None,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 480,
    height: int = 832,
    num_frames: int = 81,
    fps: int = 16,
    steps: int = 6,
    cfg: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/wan22_i2v",
    high_unet: str = "Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf",
    low_unet: str = "Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf",
    high_lora: str = "wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
    low_lora: str = "wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
    loras: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    w = snap_dim(width, 16)
    h = snap_dim(height, 16)
    length = snap_frames(num_frames, 4)
    total_steps = max(4, min(30, int(steps)))
    split_step = max(2, total_steps // 2)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)

    cond_inputs: dict[str, Any] = {
        "positive": ["9", 0],
        "negative": ["10", 0],
        "vae": ["8", 0],
        "width": w,
        "height": h,
        "length": length,
        "batch_size": 1,
        "start_image": ["11", 0],
    }
    cond_class = "WanImageToVideo"
    if end_image_filename:
        cond_class = "WanFirstLastFrameToVideo"
        cond_inputs["end_image"] = ["11b", 0]

    use_speed_lora = (float(cfg) <= 1.5 and total_steps <= 10)
    graph: dict[str, Any] = {
        "1": _unet_loader_node(high_unet),
        "2": _unet_loader_node(low_unet),
        "5": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 5.0}},
        "6": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["2", 0], "shift": 5.0}},
        "7": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan", "device": "default"},
        },
        "8": {"class_type": "VAELoader", "inputs": {"vae_name": "wan_2.1_vae.safetensors"}},
        "9": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["7", 0], "text": prompt}},
        "10": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["7", 0], "text": negative_prompt}},
        "11": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "12": {"class_type": cond_class, "inputs": cond_inputs},
        "13": {
            "class_type": "KSamplerAdvanced",
            "inputs": {
                "model": ["5", 0],
                "add_noise": "enable",
                "noise_seed": actual_seed,
                "steps": total_steps,
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["12", 0],
                "negative": ["12", 1],
                "latent_image": ["12", 2],
                "start_at_step": 0,
                "end_at_step": split_step,
                "return_with_leftover_noise": "enable",
            },
        },
        "14": {
            "class_type": "KSamplerAdvanced",
            "inputs": {
                "model": ["6", 0],
                "add_noise": "disable",
                "noise_seed": 0,
                "steps": total_steps,
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["12", 0],
                "negative": ["12", 1],
                "latent_image": ["13", 0],
                "start_at_step": split_step,
                "end_at_step": total_steps,
                "return_with_leftover_noise": "disable",
            },
        },
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["8", 0]}},
        "16": {"class_type": "CreateVideo", "inputs": {"images": ["15", 0], "fps": float(fps)}},
        "17": {"class_type": "SaveVideo", "inputs": {"video": ["16", 0], "filename_prefix": filename_prefix, "format": "mp4"}},
    }
    high_base: list[Any] = ["1", 0]
    low_base: list[Any] = ["2", 0]
    if use_speed_lora:
        graph["3"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["1", 0], "lora_name": high_lora, "strength_model": 1.0},
        }
        graph["4"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["2", 0], "lora_name": low_lora, "strength_model": 1.0},
        }
        high_base = ["3", 0]
        low_base = ["4", 0]
    graph["5"]["inputs"]["model"] = _attach_user_loras(graph, high_base, loras, prefix="ulora_h") if loras else high_base
    graph["6"]["inputs"]["model"] = _attach_user_loras(graph, low_base, loras, prefix="ulora_l") if loras else low_base
    if end_image_filename:
        graph["11b"] = {"class_type": "LoadImage", "inputs": {"image": end_image_filename}}
    return graph


def build_wan22_t2v_workflow(
    prompt: str,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 480,
    height: int = 832,
    num_frames: int = 81,
    fps: int = 16,
    steps: int = 6,
    cfg: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/wan22_t2v",
    high_unet: str = "Wan2.2-T2V-A14B-HighNoise-Q4_K_M.gguf",
    low_unet: str = "Wan2.2-T2V-A14B-LowNoise-Q4_K_M.gguf",
    high_lora: str = "wan2.2_t2v_A14b_high_noise_lora_rank64_lightx2v_4step_1217.safetensors",
    low_lora: str = "wan2.2_t2v_A14b_low_noise_lora_rank64_lightx2v_4step_1217.safetensors",
    loras: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Wan 2.2 T2V 14B dual-expert + 4-step Lightx2v LoRAs (GGUF or FP8 safetensors)."""
    w = snap_dim(width, 16)
    h = snap_dim(height, 16)
    length = snap_frames(num_frames, 4)
    total_steps = max(4, min(30, int(steps)))
    split_step = max(2, total_steps // 2)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)

    graph: dict[str, Any] = {
        "1": _unet_loader_node(high_unet),
        "2": _unet_loader_node(low_unet),
        "3": {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": ["1", 0],
                "lora_name": high_lora,
                "strength_model": 1.0,
            },
        },
        "4": {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": ["2", 0],
                "lora_name": low_lora,
                "strength_model": 1.0,
            },
        },
        "5": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["3", 0], "shift": 5.0}},
        "6": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["4", 0], "shift": 5.0}},
        "7": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan", "device": "default"},
        },
        "8": {"class_type": "VAELoader", "inputs": {"vae_name": "wan_2.1_vae.safetensors"}},
        "9": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["7", 0], "text": prompt}},
        "10": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["7", 0], "text": negative_prompt}},
        "11": {
            "class_type": "EmptyHunyuanLatentVideo",
            "inputs": {"width": w, "height": h, "length": length, "batch_size": 1},
        },
        "12": {
            "class_type": "KSamplerAdvanced",
            "inputs": {
                "model": ["5", 0],
                "add_noise": "enable",
                "noise_seed": actual_seed,
                "steps": total_steps,
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["9", 0],
                "negative": ["10", 0],
                "latent_image": ["11", 0],
                "start_at_step": 0,
                "end_at_step": split_step,
                "return_with_leftover_noise": "enable",
            },
        },
        "13": {
            "class_type": "KSamplerAdvanced",
            "inputs": {
                "model": ["6", 0],
                "add_noise": "disable",
                "noise_seed": 0,
                "steps": total_steps,
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["9", 0],
                "negative": ["10", 0],
                "latent_image": ["12", 0],
                "start_at_step": split_step,
                "end_at_step": total_steps,
                "return_with_leftover_noise": "disable",
            },
        },
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["8", 0]}},
        "15": {"class_type": "CreateVideo", "inputs": {"images": ["14", 0], "fps": float(fps)}},
        "16": {"class_type": "SaveVideo", "inputs": {"video": ["15", 0], "filename_prefix": filename_prefix, "format": "mp4"}},
    }
    if loras:
        graph["5"]["inputs"]["model"] = _attach_user_loras(graph, ["3", 0], loras, prefix="ulora_h")
        graph["6"]["inputs"]["model"] = _attach_user_loras(graph, ["4", 0], loras, prefix="ulora_l")
    return graph


def build_wan22_s2v_workflow(
    prompt: str,
    image_filename: str,
    audio_filename: str,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 480,
    height: int = 768,
    num_frames: int = 77,
    fps: int = 16,
    steps: int = 16,
    cfg: float = 3.5,
    seed: int = -1,
    filename_prefix: str = "clipforge/wan22_s2v",
    unet_name: str = "Wan2.2-S2V-14B-Q4_K_M.gguf",
    audio_encoder_name: str = "wav2vec2_large_english_fp16.safetensors",
    lora_name: str | None = None,
    loras: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Wan 2.2 S2V 14B audio-driven talking-head lip-sync video workflow (pairs directly with F5-TTS WAV)."""
    w = snap_dim(width, 16)
    h = snap_dim(height, 16)
    length = snap_frames(num_frames, 4, minimum=21, maximum=121)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)

    graph: dict[str, Any] = {
        "1": _unet_loader_node(unet_name),
        "2": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "3": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan", "device": "default"},
        },
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "wan_2.1_vae.safetensors"}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": negative_prompt}},
        "7": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "8": {"class_type": "AudioEncoderLoader", "inputs": {"audio_encoder_name": audio_encoder_name}},
        "9": {"class_type": "LoadAudio", "inputs": {"audio": audio_filename}},
        "10": {"class_type": "AudioEncoderEncode", "inputs": {"audio_encoder": ["8", 0], "audio": ["9", 0]}},
        "11": {
            "class_type": "WanSoundImageToVideo",
            "inputs": {
                "positive": ["5", 0],
                "negative": ["6", 0],
                "vae": ["4", 0],
                "width": w,
                "height": h,
                "length": length,
                "batch_size": 1,
                "audio_encoder_output": ["10", 0],
                "ref_image": ["7", 0],
            },
        },
        "12": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "seed": actual_seed,
                "steps": max(4, min(35, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["11", 0],
                "negative": ["11", 1],
                "latent_image": ["11", 2],
                "denoise": 1.0,
            },
        },
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["4", 0]}},
        "14": {"class_type": "CreateVideo", "inputs": {"images": ["13", 0], "fps": float(fps), "audio": ["9", 0]}},
        "15": {"class_type": "SaveVideo", "inputs": {"video": ["14", 0], "filename_prefix": filename_prefix, "format": "mp4"}},
    }
    model_ref: list[Any] = ["1", 0]
    if lora_name:
        graph["1b"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": model_ref, "lora_name": lora_name, "strength_model": 1.0},
        }
        model_ref = ["1b", 0]
    if loras:
        model_ref = _attach_user_loras(graph, model_ref, loras, prefix="ulora")
    graph["2"]["inputs"]["model"] = model_ref
    return graph


def build_wan22_5b_workflow(
    prompt: str,
    image_filename: str | None = None,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 480,
    height: int = 608,
    num_frames: int = 73,
    fps: int = 24,
    steps: int = 20,
    cfg: float = 3.8,
    seed: int = -1,
    filename_prefix: str = "clipforge/wan22_5b",
    loras: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    w = snap_dim(width, 32)
    h = snap_dim(height, 32)
    length = snap_frames(num_frames, 4)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)

    latent_inputs: dict[str, Any] = {
        "vae": ["4", 0],
        "width": w,
        "height": h,
        "length": length,
        "batch_size": 1,
    }
    graph: dict[str, Any] = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "Wan2.2-TI2V-5B-Q4_K_M.gguf"}},
        "2": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "3": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan", "device": "default"},
        },
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "wan2.2_vae.safetensors"}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": negative_prompt}},
        "8": {"class_type": "Wan22ImageToVideoLatent", "inputs": latent_inputs},
        "9": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "seed": actual_seed,
                "steps": max(8, min(40, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "uni_pc",
                "scheduler": "simple",
                "positive": ["5", 0],
                "negative": ["6", 0],
                "latent_image": ["8", 0],
                "denoise": 1.0,
            },
        },
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["4", 0]}},
        "11": {"class_type": "CreateVideo", "inputs": {"images": ["10", 0], "fps": float(fps)}},
        "12": {"class_type": "SaveVideo", "inputs": {"video": ["11", 0], "filename_prefix": filename_prefix, "format": "mp4"}},
    }
    if loras:
        graph["2"]["inputs"]["model"] = _attach_user_loras(graph, ["1", 0], loras, prefix="ulora")
    if image_filename:
        graph["7"] = {"class_type": "LoadImage", "inputs": {"image": image_filename}}
        latent_inputs["start_image"] = ["7", 0]
    return graph


def build_ltx23_workflow(
    prompt: str,
    image_filename: str | None = None,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 480,
    height: int = 832,
    num_frames: int = 97,
    fps: int = 24,
    steps: int = 8,
    cfg: float = 1.0,
    seed: int = -1,
    image_strength: float = 0.78,
    filename_prefix: str = "clipforge/ltx23",
    loras: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    w = snap_dim(width, 32)
    h = snap_dim(height, 32)
    length = snap_frames(num_frames, 8)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    use_distilled_sigmas = int(steps) == 8

    graph: dict[str, Any] = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "ltx-2.3-22b-distilled-1.1-Q4_K_M.gguf"}},
        "2": {
            "class_type": "DualCLIPLoader",
            "inputs": {
                "clip_name1": "gemma_3_12B_it_fp8_scaled.safetensors",
                "clip_name2": "ltx-2.3-22b-distilled_embeddings_connectors.safetensors",
                "type": "ltxv",
                "device": "default",
            },
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "ltx-2.3-22b-distilled_video_vae.safetensors"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "ltx-2.3-22b-distilled_audio_vae.safetensors"}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative_prompt}},
        "7": {
            "class_type": "LTXVConditioning",
            "inputs": {"positive": ["5", 0], "negative": ["6", 0], "frame_rate": float(fps)},
        },
        "8": {"class_type": "EmptyLTXVLatentVideo", "inputs": {"width": w, "height": h, "length": length, "batch_size": 1}},
        "9": {
            "class_type": "LTXVEmptyLatentAudio",
            "inputs": {"frames_number": length, "frame_rate": float(fps), "batch_size": 1, "audio_vae": ["4", 0]},
        },
        "12": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["8", 0], "audio_latent": ["9", 0]}},
        "13": {
            "class_type": "CFGGuider",
            "inputs": {"model": ["1", 0], "positive": ["7", 0], "negative": ["7", 1], "cfg": float(cfg)},
        },
        "14": {"class_type": "RandomNoise", "inputs": {"noise_seed": actual_seed}},
        "15": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "16": (
            {
                "class_type": "ManualSigmas",
                "inputs": {"sigmas": "1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0"},
            }
            if use_distilled_sigmas
            else {
                "class_type": "LTXVScheduler",
                "inputs": {
                    "steps": max(4, min(30, int(steps))),
                    "max_shift": 2.05,
                    "base_shift": 0.95,
                    "stretch": True,
                    "terminal": 0.1,
                    "latent": ["8", 0],
                },
            }
        ),
        "17": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {"noise": ["14", 0], "guider": ["13", 0], "sampler": ["15", 0], "sigmas": ["16", 0], "latent_image": ["12", 0]},
        },
        "18": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["17", 0]}},
        "19": {"class_type": "VAEDecode", "inputs": {"samples": ["18", 0], "vae": ["3", 0]}},
        "20": {"class_type": "LTXVAudioVAEDecode", "inputs": {"samples": ["18", 1], "audio_vae": ["4", 0]}},
        "21": {"class_type": "CreateVideo", "inputs": {"images": ["19", 0], "fps": float(fps), "audio": ["20", 0]}},
        "22": {"class_type": "SaveVideo", "inputs": {"video": ["21", 0], "filename_prefix": filename_prefix, "format": "mp4"}},
    }
    if loras:
        graph["13"]["inputs"]["model"] = _attach_user_loras(graph, ["1", 0], loras, prefix="ulora")
    if image_filename:
        graph["10"] = {"class_type": "LoadImage", "inputs": {"image": image_filename}}
        graph["10b"] = {"class_type": "LTXVPreprocess", "inputs": {"image": ["10", 0], "img_compression": 35}}
        graph["11"] = {
            "class_type": "LTXVImgToVideoInplace",
            "inputs": {
                "vae": ["3", 0],
                "image": ["10b", 0],
                "latent": ["8", 0],
                "strength": max(0.1, min(1.0, float(image_strength))),
                "bypass": False,
            },
        }
        graph["12"]["inputs"]["video_latent"] = ["11", 0]
    return graph


# ---------------------------------------------------------------------------
# Verified ComfyUI Image & Friend-Photo Editing Workflow Builders
# ---------------------------------------------------------------------------
def build_flux2_klein_workflow(
    prompt: str,
    image_filename: str | None = None,
    pose_image_filename: str | None = None,
    mask_filename: str | None = None,
    negative_prompt: str = "",
    width: int = 1024,
    height: int = 1024,
    steps: int = 4,
    cfg: float = 1.0,
    denoise: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/flux2_klein",
    unet_name: str = "flux-2-klein-4b-Q4_K_M.gguf",
    clip_name: str = "qwen_3_4b_fp8_mixed.safetensors",
    loras: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """FLUX.2 [klein] 4B/9B: 4-step T2I, multi-reference photo edit, pose transfer, img2img denoise, & mask inpaint."""
    w = snap_dim(width, 16, minimum=512, maximum=1536)
    h = snap_dim(height, 16, minimum=512, maximum=1536)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    den = max(0.15, min(1.0, float(denoise)))

    graph: dict[str, Any] = {
        "1": _unet_loader_node(unet_name),
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": clip_name, "type": "flux2", "device": "default"},
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative_prompt}},
        "6": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "10": {
            "class_type": "CFGGuider",
            "inputs": {"model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "cfg": float(cfg)},
        },
        "11": {"class_type": "RandomNoise", "inputs": {"noise_seed": actual_seed}},
        "12": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "13": {"class_type": "Flux2Scheduler", "inputs": {"steps": max(4, min(20, int(steps))), "width": w, "height": h}},
        "14": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {"noise": ["11", 0], "guider": ["10", 0], "sampler": ["12", 0], "sigmas": ["13", 0], "latent_image": ["6", 0]},
        },
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["3", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": filename_prefix}},
    }

    model_ref: list[Any] = _attach_user_loras(graph, ["1", 0], loras, prefix="ulora")
    pos_ref: list[Any] = ["4", 0]
    neg_ref: list[Any] = ["5", 0]

    if image_filename:
        graph["7"] = {"class_type": "LoadImage", "inputs": {"image": image_filename}}
        graph["8"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["7", 0], "vae": ["3", 0]}}
        graph["9"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos_ref, "latent": ["8", 0]}}
        graph["9b"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg_ref, "latent": ["8", 0]}}
        pos_ref = ["9", 0]
        neg_ref = ["9b", 0]

    if pose_image_filename:
        graph["7p"] = {"class_type": "LoadImage", "inputs": {"image": pose_image_filename}}
        graph["8p"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["7p", 0], "vae": ["3", 0]}}
        graph["9p"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos_ref, "latent": ["8p", 0]}}
        graph["9pb"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg_ref, "latent": ["8p", 0]}}
        pos_ref = ["9p", 0]
        neg_ref = ["9pb", 0]

    # Img2Img Variation or Mask-Brush Pixel-Locked Inpainting
    if image_filename and (mask_filename or den < 0.99):
        graph["7s"] = {
            "class_type": "ImageScale",
            "inputs": {"image": ["7", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center"},
        }
        graph["8s"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["7s", 0], "vae": ["3", 0]}}
        latent_ref: list[Any] = ["8s", 0]

        if den < 0.99:
            graph["13b"] = {"class_type": "SplitSigmasDenoise", "inputs": {"sigmas": ["13", 0], "denoise": den}}
            graph["14"]["inputs"]["sigmas"] = ["13b", 1]

        if mask_filename:
            graph["1d"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": model_ref, "strength": 1.0}}
            model_ref = ["1d", 0]
            graph["m1"] = {"class_type": "LoadImage", "inputs": {"image": mask_filename}}
            graph["m2"] = {
                "class_type": "ImageScale",
                "inputs": {"image": ["m1", 0], "upscale_method": "bilinear", "width": w, "height": h, "crop": "center"},
            }
            graph["m3"] = {"class_type": "ImageToMask", "inputs": {"image": ["m2", 0], "channel": "red"}}
            graph["m4"] = {"class_type": "GrowMask", "inputs": {"mask": ["m3", 0], "expand": 8, "tapered_corners": True}}
            graph["m5"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["8s", 0], "mask": ["m4", 0]}}
            latent_ref = ["m5", 0]
            graph["15b"] = {
                "class_type": "ImageCompositeMasked",
                "inputs": {
                    "destination": ["7s", 0],
                    "source": ["15", 0],
                    "x": 0,
                    "y": 0,
                    "resize_source": True,
                    "mask": ["m4", 0],
                },
            }
            graph["16"]["inputs"]["images"] = ["15b", 0]

        graph["14"]["inputs"]["latent_image"] = latent_ref

    graph["10"]["inputs"]["model"] = model_ref
    graph["10"]["inputs"]["positive"] = pos_ref
    graph["10"]["inputs"]["negative"] = neg_ref
    return graph


def build_z_image_turbo_workflow(
    prompt: str,
    image_filename: str | None = None,
    mask_filename: str | None = None,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 1024,
    height: int = 1024,
    steps: int = 8,
    cfg: float = 1.0,
    denoise: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/z_image_turbo",
    unet_name: str = "z-image-turbo-Q4_K_M.gguf",
    clip_name: str = "qwen_3_4b_fp8_mixed.safetensors",
    loras: list[dict[str, Any]] | None = None,
    use_checkpoint_loader: bool = False,
) -> dict[str, Any]:
    """Z-Image-Turbo (GGUF, BF16 safetensors, or CivitAI fine-tune): 8-step hyper-real photo, crisp text, img2img & inpaint."""
    w = snap_dim(width, 16, minimum=512, maximum=1536)
    h = snap_dim(height, 16, minimum=512, maximum=1536)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    den = max(0.15, min(1.0, float(denoise)))

    loader_node = (
        {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": unet_name}}
        if use_checkpoint_loader
        else _unet_loader_node(unet_name)
    )
    graph: dict[str, Any] = {
        "1": loader_node,
        "2": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "3": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": clip_name, "type": "lumina2", "device": "default"},
        },
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": negative_prompt}},
        "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "seed": actual_seed,
                "steps": max(4, min(20, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["5", 0],
                "negative": ["6", 0],
                "latent_image": ["7", 0],
                "denoise": den,
            },
        },
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["4", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": filename_prefix}},
    }

    if loras:
        graph["2"]["inputs"]["model"] = _attach_user_loras(graph, ["1", 0], loras, prefix="ulora")

    if image_filename and (mask_filename or den < 0.99):
        graph["7a"] = {"class_type": "LoadImage", "inputs": {"image": image_filename}}
        graph["7s"] = {
            "class_type": "ImageScale",
            "inputs": {"image": ["7a", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center"},
        }
        graph["7e"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["7s", 0], "vae": ["4", 0]}}
        latent_ref: list[Any] = ["7e", 0]
        if mask_filename:
            graph["2d"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": ["2", 0], "strength": 1.0}}
            graph["8"]["inputs"]["model"] = ["2d", 0]
            graph["m1"] = {"class_type": "LoadImage", "inputs": {"image": mask_filename}}
            graph["m2"] = {
                "class_type": "ImageScale",
                "inputs": {"image": ["m1", 0], "upscale_method": "bilinear", "width": w, "height": h, "crop": "center"},
            }
            graph["m3"] = {"class_type": "ImageToMask", "inputs": {"image": ["m2", 0], "channel": "red"}}
            graph["m4"] = {"class_type": "GrowMask", "inputs": {"mask": ["m3", 0], "expand": 8, "tapered_corners": True}}
            graph["m5"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["7e", 0], "mask": ["m4", 0]}}
            latent_ref = ["m5", 0]
            graph["9b"] = {
                "class_type": "ImageCompositeMasked",
                "inputs": {
                    "destination": ["7s", 0],
                    "source": ["9", 0],
                    "x": 0,
                    "y": 0,
                    "resize_source": True,
                    "mask": ["m4", 0],
                },
            }
            graph["10"]["inputs"]["images"] = ["9b", 0]
        graph["8"]["inputs"]["latent_image"] = latent_ref
    return graph


def build_krea2_workflow(
    prompt: str,
    image_filename: str | None = None,
    mask_filename: str | None = None,
    negative_prompt: str = "",
    width: int = 1024,
    height: int = 1024,
    steps: int = 6,
    cfg: float = 1.0,
    denoise: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/krea2_turbo",
    unet_name: str = "krea2_turbo_fp8_scaled.safetensors",
    clip_name: str = "qwen3vl_4b_fp8_scaled.safetensors",
    loras: list[dict[str, Any]] | None = None,
    use_checkpoint_loader: bool = False,
) -> dict[str, Any]:
    """Krea 2 Turbo (6-step native ComfyUI): editorial realism, ReferenceLatent editing, img2img, & mask inpaint."""
    w = snap_dim(width, 16, minimum=512, maximum=1536)
    h = snap_dim(height, 16, minimum=512, maximum=1536)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    den = max(0.15, min(1.0, float(denoise)))

    loader_node = (
        {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": unet_name}}
        if use_checkpoint_loader
        else _unet_loader_node(unet_name)
    )
    graph: dict[str, Any] = {
        "1": loader_node,
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": clip_name, "type": "krea2", "device": "default"},
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative_prompt}},
        "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "seed": actual_seed,
                "steps": max(4, min(30, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["6", 0],
                "denoise": den,
            },
        },
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": filename_prefix}},
    }

    model_ref: list[Any] = _attach_user_loras(graph, ["1", 0], loras, prefix="ulora")
    pos_ref: list[Any] = ["4", 0]
    neg_ref: list[Any] = ["5", 0]

    if image_filename:
        graph["7"] = {"class_type": "LoadImage", "inputs": {"image": image_filename}}
        graph["7s"] = {
            "class_type": "ImageScale",
            "inputs": {"image": ["7", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center"},
        }
        graph["7e"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["7s", 0], "vae": ["3", 0]}}
        # Krea 2 natively supports ReferenceLatent conditioning for friend/scene editing!
        graph["7r"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos_ref, "latent": ["7e", 0]}}
        graph["7rb"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg_ref, "latent": ["7e", 0]}}
        pos_ref = ["7r", 0]
        neg_ref = ["7rb", 0]

        if mask_filename or den < 0.99:
            latent_ref: list[Any] = ["7e", 0]
            if mask_filename:
                graph["1d"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": model_ref, "strength": 1.0}}
                model_ref = ["1d", 0]
                graph["m1"] = {"class_type": "LoadImage", "inputs": {"image": mask_filename}}
                graph["m2"] = {
                    "class_type": "ImageScale",
                    "inputs": {"image": ["m1", 0], "upscale_method": "bilinear", "width": w, "height": h, "crop": "center"},
                }
                graph["m3"] = {"class_type": "ImageToMask", "inputs": {"image": ["m2", 0], "channel": "red"}}
                graph["m4"] = {"class_type": "GrowMask", "inputs": {"mask": ["m3", 0], "expand": 8, "tapered_corners": True}}
                graph["m5"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["7e", 0], "mask": ["m4", 0]}}
                latent_ref = ["m5", 0]
                graph["9b"] = {
                    "class_type": "ImageCompositeMasked",
                    "inputs": {
                        "destination": ["7s", 0],
                        "source": ["9", 0],
                        "x": 0,
                        "y": 0,
                        "resize_source": True,
                        "mask": ["m4", 0],
                    },
                }
                graph["10"]["inputs"]["images"] = ["9b", 0]
            graph["8"]["inputs"]["latent_image"] = latent_ref

    graph["8"]["inputs"]["model"] = model_ref
    graph["8"]["inputs"]["positive"] = pos_ref
    graph["8"]["inputs"]["negative"] = neg_ref
    return graph


def build_chroma_workflow(
    prompt: str,
    image_filename: str | None = None,
    mask_filename: str | None = None,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 1024,
    height: int = 1024,
    steps: int = 24,
    cfg: float = 4.0,
    denoise: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/chroma_hd",
    unet_name: str = "Chroma1-HD-Q4_K_M.gguf",
    clip_name: str = "t5xxl_fp8_e4m3fn_scaled.safetensors",
    loras: list[dict[str, Any]] | None = None,
    use_checkpoint_loader: bool = False,
) -> dict[str, Any]:
    """Chroma1-HD (uncensored open Flux-family): full negative prompts, img2img variations, & mask inpaint."""
    w = snap_dim(width, 16, minimum=512, maximum=1536)
    h = snap_dim(height, 16, minimum=512, maximum=1536)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    den = max(0.15, min(1.0, float(denoise)))

    loader_node = (
        {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": unet_name}}
        if use_checkpoint_loader
        else _unet_loader_node(unet_name)
    )
    graph: dict[str, Any] = {
        "1": loader_node,
        "2": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 1.0}},
        "3": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": clip_name, "type": "chroma", "device": "default"},
        },
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": negative_prompt}},
        "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "seed": actual_seed,
                "steps": max(8, min(40, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "beta",
                "positive": ["5", 0],
                "negative": ["6", 0],
                "latent_image": ["7", 0],
                "denoise": den,
            },
        },
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["4", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": filename_prefix}},
    }

    if loras:
        graph["2"]["inputs"]["model"] = _attach_user_loras(graph, ["1", 0], loras, prefix="ulora")

    if image_filename and (mask_filename or den < 0.99):
        graph["7a"] = {"class_type": "LoadImage", "inputs": {"image": image_filename}}
        graph["7s"] = {
            "class_type": "ImageScale",
            "inputs": {"image": ["7a", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center"},
        }
        graph["7e"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["7s", 0], "vae": ["4", 0]}}
        latent_ref: list[Any] = ["7e", 0]
        if mask_filename:
            graph["2d"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": ["2", 0], "strength": 1.0}}
            graph["8"]["inputs"]["model"] = ["2d", 0]
            graph["m1"] = {"class_type": "LoadImage", "inputs": {"image": mask_filename}}
            graph["m2"] = {
                "class_type": "ImageScale",
                "inputs": {"image": ["m1", 0], "upscale_method": "bilinear", "width": w, "height": h, "crop": "center"},
            }
            graph["m3"] = {"class_type": "ImageToMask", "inputs": {"image": ["m2", 0], "channel": "red"}}
            graph["m4"] = {"class_type": "GrowMask", "inputs": {"mask": ["m3", 0], "expand": 8, "tapered_corners": True}}
            graph["m5"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["7e", 0], "mask": ["m4", 0]}}
            latent_ref = ["m5", 0]
            graph["9b"] = {
                "class_type": "ImageCompositeMasked",
                "inputs": {
                    "destination": ["7s", 0],
                    "source": ["9", 0],
                    "x": 0,
                    "y": 0,
                    "resize_source": True,
                    "mask": ["m4", 0],
                },
            }
            graph["10"]["inputs"]["images"] = ["9b", 0]
        graph["8"]["inputs"]["latent_image"] = latent_ref
    return graph


def build_illustrious_xl_workflow(
    prompt: str,
    image_filename: str | None = None,
    mask_filename: str | None = None,
    negative_prompt: str = (
        "lowres, bad anatomy, bad hands, text, error, missing finger, extra digits, fewer digits, cropped, "
        "worst quality, low quality, low score, bad score, average score, signature, watermark, username, blurry"
    ),
    width: int = 1024,
    height: int = 1024,
    steps: int = 24,
    cfg: float = 5.5,
    denoise: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/illustrious_xl",
    ckpt_name: str = "Illustrious-XL-v2.0.safetensors",
    loras: list[dict[str, Any]] | None = None,
    clip_skip: int = -2,
    sampler_name: str = "euler_ancestral",
    scheduler: str = "normal",
) -> dict[str, Any]:
    """Illustrious XL / SDXL single-checkpoint graph with CLIP skip, full model+CLIP LoRA chaining, img2img & inpaint."""
    w = snap_dim(width, 8, minimum=512, maximum=1536)
    h = snap_dim(height, 8, minimum=512, maximum=1536)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    den = max(0.15, min(1.0, float(denoise)))

    graph: dict[str, Any] = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt_name}},
        "2": {"class_type": "CLIPSetLastLayer", "inputs": {"clip": ["1", 1], "stop_at_clip_layer": int(clip_skip)}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative_prompt}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "6": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "seed": actual_seed,
                "steps": max(8, min(50, int(steps))),
                "cfg": float(cfg),
                "sampler_name": sampler_name,
                "scheduler": scheduler,
                "positive": ["3", 0],
                "negative": ["4", 0],
                "latent_image": ["5", 0],
                "denoise": den,
            },
        },
        "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["1", 2]}},
        "8": {"class_type": "SaveImage", "inputs": {"images": ["7", 0], "filename_prefix": filename_prefix}},
    }

    # For SDXL/Illustrious, chain full LoraLoader (affects both UNET & CLIP for style/character LoRAs)
    model_ref: list[Any] = ["1", 0]
    clip_ref: list[Any] = ["2", 0]
    if loras:
        for idx, item in enumerate(loras[:3]):
            lname = str(item.get("name") or "").strip()
            if not lname:
                continue
            strength = max(-2.0, min(2.0, float(item.get("strength", 0.8))))
            nid = f"ulora_{idx}"
            graph[nid] = {
                "class_type": "LoraLoader",
                "inputs": {
                    "model": model_ref,
                    "clip": clip_ref,
                    "lora_name": lname,
                    "strength_model": strength,
                    "strength_clip": strength,
                },
            }
            model_ref = [nid, 0]
            clip_ref = [nid, 1]
    graph["3"]["inputs"]["clip"] = clip_ref
    graph["4"]["inputs"]["clip"] = clip_ref
    graph["6"]["inputs"]["model"] = model_ref

    if image_filename and (mask_filename or den < 0.99):
        graph["5a"] = {"class_type": "LoadImage", "inputs": {"image": image_filename}}
        graph["5s"] = {
            "class_type": "ImageScale",
            "inputs": {"image": ["5a", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center"},
        }
        graph["5e"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["5s", 0], "vae": ["1", 2]}}
        latent_ref: list[Any] = ["5e", 0]
        if mask_filename:
            graph["1d"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": model_ref, "strength": 1.0}}
            graph["6"]["inputs"]["model"] = ["1d", 0]
            graph["m1"] = {"class_type": "LoadImage", "inputs": {"image": mask_filename}}
            graph["m2"] = {
                "class_type": "ImageScale",
                "inputs": {"image": ["m1", 0], "upscale_method": "bilinear", "width": w, "height": h, "crop": "center"},
            }
            graph["m3"] = {"class_type": "ImageToMask", "inputs": {"image": ["m2", 0], "channel": "red"}}
            graph["m4"] = {"class_type": "GrowMask", "inputs": {"mask": ["m3", 0], "expand": 8, "tapered_corners": True}}
            graph["m5"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["5e", 0], "mask": ["m4", 0]}}
            latent_ref = ["m5", 0]
            graph["7b"] = {
                "class_type": "ImageCompositeMasked",
                "inputs": {
                    "destination": ["5s", 0],
                    "source": ["7", 0],
                    "x": 0,
                    "y": 0,
                    "resize_source": True,
                    "mask": ["m4", 0],
                },
            }
            graph["8"]["inputs"]["images"] = ["7b", 0]
        graph["6"]["inputs"]["latent_image"] = latent_ref
    return graph


def normalize_ace_lyrics(lyrics: str, instrumental: bool = False) -> str:
    """Format lyrics with clean ACE-Step 1.5 section markers without dropping or censoring any word."""
    if instrumental:
        return "[Instrumental]"
    raw = (lyrics or "").replace("\r\n", "\n").strip()
    if not raw:
        return "[Instrumental]"
    if "[" in raw and "]" in raw:
        return raw
    # Split blank-line stanzas and add [Verse]/[Chorus] headers so ACE-Step's temporal tracker sings EVERY line
    blocks = [b.strip() for b in raw.split("\n\n") if b.strip()]
    if len(blocks) == 1:
        lines = [ln.strip() for ln in blocks[0].splitlines() if ln.strip()]
        if len(lines) <= 6:
            return "[Verse 1]\n" + "\n".join(lines)
        chunks = [lines[i : i + 4] for i in range(0, len(lines), 4)]
        out_parts: list[str] = []
        for idx, ch in enumerate(chunks):
            hdr = "[Chorus]" if idx == 1 else f"[Verse {idx + 1 if idx == 0 else idx}]"
            out_parts.append(f"{hdr}\n" + "\n".join(ch))
        return "\n\n".join(out_parts)
    out_parts = []
    for idx, blk in enumerate(blocks):
        hdr = "[Chorus]" if (idx == 1 and len(blocks) >= 2) else f"[Verse {idx + 1}]"
        out_parts.append(f"{hdr}\n{blk}")
    return "\n\n".join(out_parts)


def estimate_lyrics_duration_sec(lyrics: str, bpm: int = 120, requested_sec: float = 60.0) -> float:
    """Ensure ACE-Step 1.5 gets enough duration so it sings EVERY line of custom lyrics instead of dropping verses."""
    clean = (lyrics or "").strip()
    if not clean or clean.lower() == "[instrumental]":
        return max(15.0, min(210.0, float(requested_sec)))
    lyric_lines = [ln.strip() for ln in clean.splitlines() if ln.strip() and not ln.strip().startswith("[")]
    word_count = sum(len(ln.split()) for ln in lyric_lines)
    section_count = sum(1 for ln in clean.splitlines() if ln.strip().startswith("["))
    # Tempo-adjusted singing rate (words per second) + intro/outro/section breathing room
    wps = 2.0 if bpm < 95 else (2.4 if bpm < 125 else 2.8)
    needed = (word_count / wps) + 10.0 + (section_count * 2.5)
    # Snap up to nearest 5s, never shorter than requested_sec, capped at 210s
    fitted = math.ceil(max(float(requested_sec), needed) / 5.0) * 5.0
    return max(15.0, min(210.0, float(fitted)))


def build_ace_step_music_workflow(
    tags: str,
    lyrics: str = "",
    duration_sec: float = 45.0,
    bpm: int = 120,
    keyscale: str = "C major",
    language: str = "en",
    instrumental: bool = False,
    strict_lyrics: bool = False,
    steps: int = 8,
    cfg: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/ace_song",
    ckpt_name: str = "ace_step_1.5_turbo_aio.safetensors",
) -> dict[str, Any]:
    """Official native ComfyUI ACE-Step 1.5 Turbo AIO full-song generator (vocals + lyrics OR pure instrumental)."""
    eff_bpm = max(50, min(220, int(bpm)))
    clean_lyrics = normalize_ace_lyrics(lyrics, instrumental=instrumental)
    dur = estimate_lyrics_duration_sec(clean_lyrics, bpm=eff_bpm, requested_sec=duration_sec)
    actual_seed = random.randint(1, 2**31 - 1) if seed < 0 else int(seed)
    clean_tags = (tags or "").strip() or "upbeat modern pop, catchy synth hook, crisp drums, studio mix"
    if instrumental and "instrumental" not in clean_tags.lower():
        clean_tags = f"{clean_tags}, instrumental, no vocals"

    # Tighter LM adherence (cfg_scale=2.6, temp=0.72) keeps every line on-script;
    # strict_lyrics=True disables Qwen3 LM planner so explicit/profane words are NEVER skipped or sanitized!
    use_audio_codes = not bool(strict_lyrics)

    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt_name}},
        "2": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "3": {
            "class_type": "TextEncodeAceStepAudio1.5",
            "inputs": {
                "clip": ["1", 1],
                "tags": clean_tags,
                "lyrics": clean_lyrics,
                "seed": actual_seed,
                "bpm": eff_bpm,
                "duration": dur,
                "timesignature": "4",
                "language": (language or "en").strip().lower(),
                "keyscale": keyscale or "C major",
                "generate_audio_codes": use_audio_codes,
                "cfg_scale": 2.6,
                "temperature": 0.72,
                "top_p": 0.9,
                "top_k": 0,
                "min_p": 0.0,
            },
        },
        "4": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["3", 0]}},
        "5": {"class_type": "EmptyAceStep1.5LatentAudio", "inputs": {"seconds": dur, "batch_size": 1}},
        "6": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "seed": actual_seed,
                "steps": max(4, min(30, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["3", 0],
                "negative": ["4", 0],
                "latent_image": ["5", 0],
                "denoise": 1.0,
            },
        },
        "7": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["6", 0], "vae": ["1", 2]}},
        "8": {
            "class_type": "SaveAudioMP3",
            "inputs": {"audio": ["7", 0], "filename_prefix": filename_prefix, "quality": "V0"},
        },
    }


def build_ace_step_xl_music_workflow(
    tags: str,
    lyrics: str = "",
    duration_sec: float = 60.0,
    bpm: int = 120,
    keyscale: str = "C major",
    language: str = "en",
    instrumental: bool = False,
    strict_lyrics: bool = False,
    steps: int = 14,
    cfg: float = 1.0,
    seed: int = -1,
    filename_prefix: str = "clipforge/ace_xl_song",
    unet_name: str = "acestep_v1.5_xl_turbo_bf16.safetensors",
    clip_small: str = "qwen_0.6b_ace15.safetensors",
    clip_lm: str = "qwen_4b_ace15.safetensors",
    vae_name: str = "ace_1.5_vae.safetensors",
) -> dict[str, Any]:
    """Flagship ACE-Step 1.5 XL (4B DiT + 4B Qwen Planner LM) native ComfyUI workflow for Suno-grade vocals & mixes."""
    eff_bpm = max(50, min(220, int(bpm)))
    clean_lyrics = normalize_ace_lyrics(lyrics, instrumental=instrumental)
    dur = estimate_lyrics_duration_sec(clean_lyrics, bpm=eff_bpm, requested_sec=duration_sec)
    actual_seed = random.randint(1, 2**31 - 1) if seed < 0 else int(seed)
    clean_tags = (tags or "").strip() or "upbeat modern pop, catchy synth hook, crisp drums, studio mix"
    if instrumental and "instrumental" not in clean_tags.lower():
        clean_tags = f"{clean_tags}, instrumental, no vocals"
    use_audio_codes = not bool(strict_lyrics)

    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
        "1c": {
            "class_type": "DualCLIPLoader",
            "inputs": {"clip_name1": clip_small, "clip_name2": clip_lm, "type": "ace", "device": "default"},
        },
        "1v": {"class_type": "VAELoader", "inputs": {"vae_name": vae_name}},
        "2": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "3": {
            "class_type": "TextEncodeAceStepAudio1.5",
            "inputs": {
                "clip": ["1c", 0],
                "tags": clean_tags,
                "lyrics": clean_lyrics,
                "seed": actual_seed,
                "bpm": eff_bpm,
                "duration": dur,
                "timesignature": "4",
                "language": (language or "en").strip().lower(),
                "keyscale": keyscale or "C major",
                "generate_audio_codes": use_audio_codes,
                "cfg_scale": 2.6,
                "temperature": 0.74,
                "top_p": 0.9,
                "top_k": 0,
                "min_p": 0.0,
            },
        },
        "4": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["3", 0]}},
        "5": {"class_type": "EmptyAceStep1.5LatentAudio", "inputs": {"seconds": dur, "batch_size": 1}},
        "6": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "seed": actual_seed,
                "steps": max(6, min(32, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["3", 0],
                "negative": ["4", 0],
                "latent_image": ["5", 0],
                "denoise": 1.0,
            },
        },
        "7": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["6", 0], "vae": ["1v", 0]}},
        "8": {
            "class_type": "SaveAudioMP3",
            "inputs": {"audio": ["7", 0], "filename_prefix": filename_prefix, "quality": "V0"},
        },
    }


def _master_song_audio(src: Path, dst: Path) -> bool:
    """Apply transparent studio radio mastering (sub warmth, vocal presence, air shelf, -14 LUFS loudness)."""
    af = (
        "highpass=f=28,"
        "equalizer=f=65:t=q:w=1.2:g=1.8,"
        "equalizer=f=260:t=q:w=1.5:g=-1.2,"
        "equalizer=f=3200:t=q:w=1.4:g=1.4,"
        "equalizer=f=10500:t=q:w=1.0:g=1.8,"
        "loudnorm=I=-14:TP=-1.0:LRA=9"
    )
    res = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src),
            "-af", af,
            "-c:a", "libmp3lame", "-b:a", "320k",
            str(dst),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0 and dst.exists() and dst.stat().st_size > 4096


def build_qwen_edit_workflow(
    prompt: str,
    image_filename: str,
    image_filename_2: str | None = None,
    image_filename_3: str | None = None,
    mask_filename: str | None = None,
    negative_prompt: str = "",
    width: int = 1024,
    height: int = 1024,
    steps: int = 4,
    cfg: float = 1.0,
    denoise: float = 1.0,
    seed: int = -1,
    use_lightning_lora: bool | None = None,
    filename_prefix: str = "clipforge/qwen_edit",
    unet_name: str = "Qwen-Image-Edit-2509-Q4_K_M.gguf",
    lora_name: str | None = None,
    loras: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Qwen-Image-Edit (2509/2511 + Lightning LoRA): 1-3 image compositor, pose transfer, img2img, & mask inpaint."""
    w = snap_dim(width, 16, minimum=512, maximum=1536)
    h = snap_dim(height, 16, minimum=512, maximum=1536)
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    den = max(0.15, min(1.0, float(denoise)))

    effective_lora = lora_name
    if use_lightning_lora is False:
        effective_lora = None
    elif effective_lora is None and use_lightning_lora is True:
        effective_lora = "Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors"

    pos_inputs: dict[str, Any] = {"clip": ["3", 0], "prompt": prompt, "vae": ["4", 0], "image1": ["5", 0]}
    neg_inputs: dict[str, Any] = {"clip": ["3", 0], "prompt": negative_prompt, "vae": ["4", 0], "image1": ["5", 0]}

    graph: dict[str, Any] = {
        "1": _unet_loader_node(unet_name),
        "2": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "3": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "type": "qwen_image", "device": "default"},
        },
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
        "5": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "6": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": pos_inputs},
        "7": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": neg_inputs},
        "8": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "9": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "seed": actual_seed,
                "steps": max(4, min(40, int(steps))),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["8", 0],
                "denoise": den,
            },
        },
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["4", 0]}},
        "11": {"class_type": "SaveImage", "inputs": {"images": ["10", 0], "filename_prefix": filename_prefix}},
    }
    model_ref: list[Any] = ["1", 0]
    if effective_lora:
        graph["1b"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": model_ref, "lora_name": effective_lora, "strength_model": 1.0},
        }
        model_ref = ["1b", 0]
    if loras:
        model_ref = _attach_user_loras(graph, model_ref, loras, prefix="ulora")
    graph["2"]["inputs"]["model"] = model_ref

    if image_filename_2:
        graph["5b"] = {"class_type": "LoadImage", "inputs": {"image": image_filename_2}}
        pos_inputs["image2"] = ["5b", 0]
        neg_inputs["image2"] = ["5b", 0]
    if image_filename_3:
        graph["5c"] = {"class_type": "LoadImage", "inputs": {"image": image_filename_3}}
        pos_inputs["image3"] = ["5c", 0]
        neg_inputs["image3"] = ["5c", 0]

    if mask_filename or den < 0.99:
        graph["5s"] = {
            "class_type": "ImageScale",
            "inputs": {"image": ["5", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center"},
        }
        graph["8e"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["5s", 0], "vae": ["4", 0]}}
        latent_ref: list[Any] = ["8e", 0]
        if mask_filename:
            graph["2d"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": ["2", 0], "strength": 1.0}}
            graph["9"]["inputs"]["model"] = ["2d", 0]
            graph["m1"] = {"class_type": "LoadImage", "inputs": {"image": mask_filename}}
            graph["m2"] = {
                "class_type": "ImageScale",
                "inputs": {"image": ["m1", 0], "upscale_method": "bilinear", "width": w, "height": h, "crop": "center"},
            }
            graph["m3"] = {"class_type": "ImageToMask", "inputs": {"image": ["m2", 0], "channel": "red"}}
            graph["m4"] = {"class_type": "GrowMask", "inputs": {"mask": ["m3", 0], "expand": 8, "tapered_corners": True}}
            graph["m5"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["8e", 0], "mask": ["m4", 0]}}
            latent_ref = ["m5", 0]
            graph["10b"] = {
                "class_type": "ImageCompositeMasked",
                "inputs": {
                    "destination": ["5s", 0],
                    "source": ["10", 0],
                    "x": 0,
                    "y": 0,
                    "resize_source": True,
                    "mask": ["m4", 0],
                },
            }
            graph["11"]["inputs"]["images"] = ["10b", 0]
        graph["9"]["inputs"]["latent_image"] = latent_ref
    return graph


# ---------------------------------------------------------------------------
# ComfyUI Execution Client with Live WebSocket Step Progress
# ---------------------------------------------------------------------------
def _upload_image_to_comfyui(image_path: str | Path, base_url: str = COMFYUI_URL) -> str:
    p = Path(image_path).expanduser().resolve()
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"Reference image not found: {p}")

    ext = p.suffix.lower() or ".png"
    safe_name = f"cf_ref_{uuid.uuid4().hex[:8]}{ext}"
    with open(p, "rb") as fh:
        resp = httpx.post(
            f"{base_url}/upload/image",
            files={"image": (safe_name, fh, "application/octet-stream")},
            data={"overwrite": "true"},
            timeout=60.0,
        )
    resp.raise_for_status()
    return resp.json()["name"]


def _upload_media_to_comfyui(
    file_path: str | Path,
    base_url: str = COMFYUI_URL,
    comfy_dir: Path = COMFYUI_DIR,
    prefix: str = "cf_media",
) -> str:
    """Upload audio/video/image input into ComfyUI's input directory (HTTP /upload/image with local input-dir fallback)."""
    p = Path(file_path).expanduser().resolve()
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"Input file not found: {p}")
    ext = p.suffix.lower() or ".bin"
    safe_name = f"{prefix}_{uuid.uuid4().hex[:8]}{ext}"
    try:
        with open(p, "rb") as fh:
            resp = httpx.post(
                f"{base_url}/upload/image",
                files={"image": (safe_name, fh, "application/octet-stream")},
                data={"overwrite": "true"},
                timeout=90.0,
            )
        if resp.status_code == 200:
            name = resp.json().get("name")
            if name:
                return name
    except Exception:
        pass
    # Direct fallback for local ComfyUI when /upload/image filters non-image MIME types
    in_dir = comfy_dir / "input"
    if in_dir.exists():
        dest = in_dir / safe_name
        dest.write_bytes(p.read_bytes())
        return safe_name
    raise RuntimeError(f"Could not upload '{p.name}' to ComfyUI at {base_url}.")


_MODEL_SWITCH_LOCK = threading.Lock()
_LAST_USED_MODEL: str | None = None


def _free_comfyui_memory(base_url: str = COMFYUI_URL) -> None:
    """Ask ComfyUI to unload cached models and release VRAM/RAM (prevents OOM & swap thrashing on model switches)."""
    try:
        httpx.post(
            f"{base_url}/free",
            json={"unload_models": True, "free_memory": True},
            timeout=5.0,
        )
    except Exception:
        pass


def _maybe_unload_on_model_switch(model: str, base_url: str = COMFYUI_URL) -> None:
    global _LAST_USED_MODEL
    should_free = False
    with _MODEL_SWITCH_LOCK:
        if _LAST_USED_MODEL is not None and _LAST_USED_MODEL != model:
            should_free = True
        _LAST_USED_MODEL = model
    if should_free:
        _free_comfyui_memory(base_url)


def _format_comfyui_error(messages: Any) -> str:
    """Extract a concise, human-readable error message from ComfyUI history status.messages."""
    if isinstance(messages, list):
        for item in messages:
            if isinstance(item, list) and len(item) >= 2 and item[0] == "execution_error" and isinstance(item[1], dict):
                err = item[1]
                node_type = err.get("node_type") or "UnknownNode"
                node_id = err.get("node_id") or "?"
                exc_type = err.get("exception_type") or "Error"
                exc_msg = str(err.get("exception_message") or "").strip()
                first_lines = " | ".join(ln.strip() for ln in exc_msg.splitlines()[:5] if ln.strip())
                return f"ComfyUI {node_type} (node {node_id}) failed — {exc_type}: {first_lines}"
    return f"ComfyUI execution failed: {json.dumps(messages)[:800]}"


def _extract_saved_output_info(history_entry: dict[str, Any], extensions: tuple[str, ...]) -> dict[str, str] | None:
    outputs = history_entry.get("outputs") or {}
    fallback: dict[str, str] | None = None
    for _node_id, node_out in outputs.items():
        for key in ("videos", "images", "gifs", "audio"):
            items = node_out.get(key)
            if isinstance(items, list) and items:
                for it in items:
                    fn = it.get("filename", "")
                    if not fn.lower().endswith(extensions):
                        continue
                    ftype = it.get("type", "output")
                    info = {
                        "filename": fn,
                        "subfolder": it.get("subfolder", ""),
                        "type": ftype,
                    }
                    # Prefer genuine SaveImage/SaveVideo outputs over LoadVideo/LoadImage 'input' previews
                    if ftype == "output":
                        return info
                    if ftype != "input" and fallback is None:
                        fallback = info
    return fallback


def _execute_comfyui_workflow(
    workflow: dict[str, Any],
    base_url: str,
    timeout_sec: float,
    extensions: tuple[str, ...],
    on_progress: Callable[[str, int | None], None] | None = None,
    on_preview: Callable[[str], None] | None = None,
    on_prompt_id: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[str, dict[str, str], float]:
    """Queue workflow, stream live step progress + latent previews over WebSocket, and support instant cancellation."""
    # Ensure any LM Studio LLM loaded for Prompt Enhance / Songwriting releases GPU VRAM before diffusion runs
    try:
        from .director import unload_lmstudio_models

        unload_lmstudio_models()
    except Exception:
        pass

    client_id = f"clipforge_{uuid.uuid4().hex[:8]}"
    t0 = time.perf_counter()

    ws_stop = threading.Event()
    gpu_label = detect_gpu_info().get("short_name") or "local GPU"
    step_info = {"pct": 5, "label": f"Queued on {gpu_label}..."}

    def _ws_listener() -> None:
        try:
            from websockets.sync.client import connect as ws_connect

            ws_url = base_url.replace("http://", "ws://").replace("https://", "wss://") + f"/ws?clientId={client_id}"
            with ws_connect(ws_url, open_timeout=5.0, close_timeout=2.0) as ws:
                while not ws_stop.is_set():
                    try:
                        raw = ws.recv(timeout=1.0)
                    except TimeoutError:
                        continue
                    if isinstance(raw, bytes):
                        # ComfyUI binary preview packet: >II (event_type=1, fmt=1 JPEG / 2 PNG) + raw image bytes
                        if on_preview and len(raw) > 12:
                            ev_type, img_fmt = struct.unpack(">II", raw[:8])
                            if ev_type == 1:
                                mime = "image/png" if img_fmt == 2 else "image/jpeg"
                                b64 = base64.b64encode(raw[8:]).decode("ascii")
                                on_preview(f"data:{mime};base64,{b64}")
                        continue
                    if not isinstance(raw, str):
                        continue
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    data = msg.get("data") or {}
                    if mtype == "progress":
                        val = int(data.get("value", 0))
                        mx = max(1, int(data.get("max", 1)))
                        pct = min(98, max(5, int(round((val / mx) * 100))))
                        step_info["pct"] = pct
                        step_info["label"] = f"Sampling step {val}/{mx} ({pct}%)"
                        if on_progress:
                            on_progress(step_info["label"], pct)
                    elif mtype == "executing":
                        node_id = data.get("node")
                        if node_id and node_id in workflow:
                            ct = workflow[node_id]["class_type"]
                            step_info["label"] = f"Running {ct}..."
                            if on_progress:
                                on_progress(step_info["label"], step_info["pct"])
        except Exception:
            pass

    ws_thread = threading.Thread(target=_ws_listener, daemon=True)
    ws_thread.start()

    try:
        if cancel_event and cancel_event.is_set():
            raise GenerationCanceledError("Canceled before queueing.")

        resp = httpx.post(
            f"{base_url}/prompt",
            json={"prompt": workflow, "client_id": client_id},
            timeout=30.0,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"ComfyUI rejected workflow ({resp.status_code}): {resp.text[:1200]}")

        prompt_id = resp.json()["prompt_id"]
        if on_prompt_id:
            on_prompt_id(prompt_id)
        deadline = time.monotonic() + timeout_sec

        while time.monotonic() < deadline:
            if cancel_event and cancel_event.is_set():
                raise GenerationCanceledError("Canceled by user.")

            hist_resp = httpx.get(f"{base_url}/history/{prompt_id}", timeout=15.0)
            if hist_resp.status_code == 200:
                hist = hist_resp.json()
                if prompt_id in hist:
                    entry = hist[prompt_id]
                    status = entry.get("status", {})
                    if status.get("status_str") == "error":
                        msgs = status.get("messages", [])
                        if any(
                            isinstance(m, list) and len(m) >= 1 and m[0] == "execution_interrupted"
                            for m in msgs
                        ):
                            raise GenerationCanceledError("Interrupted on GPU.")
                        err_text = _format_comfyui_error(msgs)
                        if "out of memory" in err_text.lower() or "outofmemory" in err_text.lower():
                            _free_comfyui_memory(base_url)
                        raise RuntimeError(err_text)

                    out_info = _extract_saved_output_info(entry, extensions=extensions)
                    if out_info:
                        elapsed = round(time.perf_counter() - t0, 2)
                        return prompt_id, out_info, elapsed
            if on_progress:
                elapsed_s = int(time.perf_counter() - t0)
                on_progress(f"{step_info['label']} · {elapsed_s}s", step_info["pct"])
            time.sleep(1.2)

        raise TimeoutError(f"ComfyUI generation timed out after {timeout_sec}s (prompt_id={prompt_id}).")
    finally:
        ws_stop.set()


def generate_video_via_comfyui(
    prompt: str,
    output_dir: Path,
    model: VideoModelId = "wan22_5b",
    image_path: str | None = None,
    end_image_path: str | None = None,
    audio_path: str | None = None,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    style_preset: str | None = None,
    camera_preset: str | None = None,
    width: int | None = None,
    height: int | None = None,
    match_photo_aspect: bool = False,
    num_frames: int | None = None,
    fps: int | None = None,
    steps: int | None = None,
    cfg: float | None = None,
    seed: int = -1,
    loras: list[dict[str, Any]] | None = None,
    parent_video: str | None = None,
    base_url: str = COMFYUI_URL,
    comfy_dir: Path = COMFYUI_DIR,
    auto_start: bool = True,
    timeout_sec: float = 1800.0,
    on_progress: Callable[[str, int | None], None] | None = None,
    on_preview: Callable[[str], None] | None = None,
    on_prompt_id: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Queue a Wan 2.2 (5B/I2V/T2V/S2V) or LTX-2.3 video workflow on local ComfyUI and save the rendered MP4 + remix metadata."""
    if model not in MODEL_SPECS or MODEL_SPECS[model]["kind"] != "video":
        raise ValueError(
            f"Unknown video model '{model}'. Valid: wan22_5b, wan22_i2v, wan22_remix_i2v, wan22_smoothmix_i2v, wan22_t2v, wan22_s2v, ltx23"
        )

    spec = MODEL_SPECS[model]
    if spec["requires_image"] and not image_path:
        raise ValueError(f"Model '{spec['display_name']}' requires a reference photo (`image_path`).")
    if spec.get("requires_audio") and not audio_path:
        raise ValueError(f"Model '{spec['display_name']}' requires a speech/voice audio file (`audio_path`).")

    avail = get_model_availability(comfy_dir)
    if not avail[model]["ready"]:
        ready_vids = [k for k, v in avail.items() if v["kind"] == "video" and v["ready"]]
        hint = f" Ready right now: {', '.join(ready_vids)}." if ready_vids else ""
        raise RuntimeError(
            f"'{spec['display_name']}' needs {avail[model]['missing_gb']} GB downloaded first "
            f"(open Model Manager to download).{hint}"
        )

    if auto_start:
        if on_progress:
            on_progress("Checking local ComfyUI engine...", 2)
        ensure_comfyui_running(comfy_dir=comfy_dir, base_url=base_url)
    elif not is_comfyui_reachable(base_url):
        raise RuntimeError(f"ComfyUI is not running at {base_url}")

    _maybe_unload_on_model_switch(model, base_url=base_url)

    uploaded_img_name: str | None = None
    uploaded_end_name: str | None = None
    uploaded_audio_name: str | None = None
    if image_path:
        if on_progress:
            on_progress("Uploading start frame image...", 4)
        uploaded_img_name = _upload_image_to_comfyui(image_path, base_url=base_url)
    if end_image_path and spec.get("supports_end_image"):
        if on_progress:
            on_progress("Uploading end frame image...", 6)
        uploaded_end_name = _upload_image_to_comfyui(end_image_path, base_url=base_url)
    if audio_path and spec.get("requires_audio"):
        if on_progress:
            on_progress("Uploading voice audio track...", 6)
        uploaded_audio_name = _upload_media_to_comfyui(audio_path, base_url=base_url, comfy_dir=comfy_dir, prefix="cf_aud")

    full_prompt = _apply_lora_triggers(apply_prompt_preset(prompt, style_preset, camera_preset), loras)
    if (match_photo_aspect or (not width and not height)) and image_path:
        matched = compute_aspect_matched_dims(image_path, kind="video", dim_step=spec["dim_step"])
        use_w, use_h = matched if matched else (spec["default_width"], spec["default_height"])
    else:
        use_w = width or spec["default_width"]
        use_h = height or spec["default_height"]
    use_frames = num_frames or spec["default_frames"]
    use_fps = fps or spec["default_fps"]
    use_steps = steps or spec["default_steps"]
    use_cfg = cfg if cfg is not None else spec["default_cfg"]
    actual_seed = random.randint(1, 2**50) if seed < 0 else int(seed)
    run_id = uuid.uuid4().hex[:8]

    if model in ("wan22_i2v", "wan22_remix_i2v", "wan22_smoothmix_i2v"):
        assert uploaded_img_name is not None
        workflow = build_wan22_i2v_workflow(
            prompt=full_prompt,
            image_filename=uploaded_img_name,
            end_image_filename=uploaded_end_name,
            negative_prompt=negative_prompt,
            width=use_w,
            height=use_h,
            num_frames=use_frames,
            fps=use_fps,
            steps=use_steps,
            cfg=use_cfg,
            seed=actual_seed,
            filename_prefix=f"clipforge/{model}_{run_id}",
            high_unet=_resolve_model_slot_filename(model, 0, comfy_dir),
            low_unet=_resolve_model_slot_filename(model, 1, comfy_dir),
            high_lora=_resolve_model_slot_filename(model, 2, comfy_dir),
            low_lora=_resolve_model_slot_filename(model, 3, comfy_dir),
            loras=loras,
        )
    elif model == "wan22_t2v":
        workflow = build_wan22_t2v_workflow(
            prompt=full_prompt,
            negative_prompt=negative_prompt,
            width=use_w,
            height=use_h,
            num_frames=use_frames,
            fps=use_fps,
            steps=use_steps,
            cfg=use_cfg,
            seed=actual_seed,
            filename_prefix=f"clipforge/wan22_t2v_{run_id}",
            high_unet=_resolve_model_slot_filename("wan22_t2v", 0, comfy_dir),
            low_unet=_resolve_model_slot_filename("wan22_t2v", 1, comfy_dir),
            high_lora=_resolve_model_slot_filename("wan22_t2v", 2, comfy_dir),
            low_lora=_resolve_model_slot_filename("wan22_t2v", 3, comfy_dir),
            loras=loras,
        )
    elif model == "wan22_s2v":
        assert uploaded_img_name is not None and uploaded_audio_name is not None
        opt_lora_fp = _resolve_existing_slot_file(MODEL_SPECS["wan22_s2v"]["files"][4], comfy_dir)
        s2v_lora = opt_lora_fp.name if (opt_lora_fp is not None and steps is None) else None
        s2v_steps = 6 if (s2v_lora and steps is None) else use_steps
        s2v_cfg = 1.0 if (s2v_lora and cfg is None) else use_cfg
        workflow = build_wan22_s2v_workflow(
            prompt=full_prompt,
            image_filename=uploaded_img_name,
            audio_filename=uploaded_audio_name,
            negative_prompt=negative_prompt,
            width=use_w,
            height=use_h,
            num_frames=use_frames,
            fps=use_fps,
            steps=s2v_steps,
            cfg=s2v_cfg,
            seed=actual_seed,
            filename_prefix=f"clipforge/wan22_s2v_{run_id}",
            unet_name=_resolve_model_slot_filename("wan22_s2v", 0, comfy_dir),
            audio_encoder_name=_resolve_model_slot_filename("wan22_s2v", 1, comfy_dir),
            lora_name=s2v_lora,
            loras=loras,
        )
    elif model == "wan22_5b":
        workflow = build_wan22_5b_workflow(
            prompt=full_prompt,
            image_filename=uploaded_img_name,
            negative_prompt=negative_prompt,
            width=use_w,
            height=use_h,
            num_frames=use_frames,
            fps=use_fps,
            steps=use_steps,
            cfg=use_cfg,
            seed=actual_seed,
            filename_prefix=f"clipforge/wan22_5b_{run_id}",
            loras=loras,
        )
    else:
        workflow = build_ltx23_workflow(
            prompt=full_prompt,
            image_filename=uploaded_img_name,
            negative_prompt=negative_prompt,
            width=use_w,
            height=use_h,
            num_frames=use_frames,
            fps=use_fps,
            steps=use_steps,
            cfg=use_cfg,
            seed=actual_seed,
            filename_prefix=f"clipforge/ltx23_{run_id}",
            loras=loras,
        )

    prompt_id, vid_info, elapsed = _execute_comfyui_workflow(
        workflow=workflow,
        base_url=base_url,
        timeout_sec=timeout_sec,
        extensions=(".mp4", ".webm", ".mkv", ".mov"),
        on_progress=on_progress,
        on_preview=on_preview,
        on_prompt_id=on_prompt_id,
        cancel_event=cancel_event,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    dest = output_dir / f"{model}_{run_id}.mp4"
    view_resp = httpx.get(f"{base_url}/view", params=vid_info, timeout=120.0)
    view_resp.raise_for_status()
    dest.write_bytes(view_resp.content)

    write_asset_metadata(
        dest,
        {
            "kind": "video",
            "model": model,
            "raw_prompt": prompt,
            "prompt": full_prompt,
            "negative_prompt": negative_prompt,
            "style_preset": style_preset or "none",
            "camera_preset": camera_preset or "none",
            "width": use_w,
            "height": use_h,
            "num_frames": use_frames,
            "fps": use_fps,
            "duration_sec": round(float(use_frames) / max(1.0, float(use_fps)), 2),
            "steps": use_steps,
            "cfg": use_cfg,
            "seed": actual_seed,
            "image_path": image_path,
            "end_image_path": end_image_path,
            "audio_path": audio_path,
            "parent_video": parent_video,
            "loras": loras or [],
            "generation_time_sec": elapsed,
        },
    )

    return {
        "video_path": str(dest.resolve()),
        "filename": dest.name,
        "model": model,
        "prompt": full_prompt,
        "seed": actual_seed,
        "width": use_w,
        "height": use_h,
        "prompt_id": prompt_id,
        "generation_time_sec": elapsed,
        "file_size_bytes": dest.stat().st_size,
    }


def generate_image_via_comfyui(
    prompt: str,
    output_dir: Path,
    model: ImageModelId = "flux2_klein",
    image_path: str | None = None,
    image_path_2: str | None = None,
    pose_image_path: str | None = None,
    mask_path: str | None = None,
    negative_prompt: str = "",
    style_preset: str | None = None,
    width: int | None = None,
    height: int | None = None,
    match_photo_aspect: bool = False,
    steps: int | None = None,
    cfg: float | None = None,
    denoise: float = 1.0,
    seed: int = -1,
    batch_size: int = 1,
    loras: list[dict[str, Any]] | None = None,
    checkpoint_override: str | None = None,
    parent_image: str | None = None,
    base_url: str = COMFYUI_URL,
    comfy_dir: Path = COMFYUI_DIR,
    auto_start: bool = True,
    timeout_sec: float = 600.0,
    on_progress: Callable[[str, int | None], None] | None = None,
    on_preview: Callable[[str], None] | None = None,
    on_prompt_id: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Queue 1-4 image generation, iterative edit, pose-transfer, img2img variation, or mask-inpaint runs."""
    if model not in MODEL_SPECS or MODEL_SPECS[model]["kind"] != "image":
        valid_imgs = ", ".join(k for k, v in MODEL_SPECS.items() if v["kind"] == "image")
        raise ValueError(f"Unknown image model '{model}'. Valid: {valid_imgs}")

    # Validate optional community checkpoint override against discovered local checkpoints (no traversal)
    resolved_ckpt: dict[str, Any] | None = None
    if checkpoint_override and checkpoint_override.strip():
        want_ckpt = checkpoint_override.strip()
        for ck in list_custom_checkpoints(comfy_dir):
            if ck["name"] == want_ckpt or ck["filename"] == want_ckpt:
                resolved_ckpt = ck
                break
        if resolved_ckpt is None:
            raise ValueError(f"Community checkpoint '{want_ckpt}' not found in ComfyUI/models/checkpoints or diffusion_models.")

    spec = MODEL_SPECS[model]
    if spec["requires_image"] and not image_path:
        raise ValueError(f"Model '{spec['display_name']}' requires at least one reference photo (`image_path`).")

    avail = get_model_availability(comfy_dir)
    if not avail[model]["ready"]:
        ready_imgs = [k for k, v in avail.items() if v["kind"] == "image" and v["ready"]]
        hint = f" Ready right now: {', '.join(ready_imgs)}." if ready_imgs else ""
        raise RuntimeError(
            f"'{spec['display_name']}' needs {avail[model]['missing_gb']} GB downloaded first "
            f"(click Download in Model Manager).{hint}"
        )

    if auto_start:
        if on_progress:
            on_progress("Checking local ComfyUI engine...", 2)
        ensure_comfyui_running(comfy_dir=comfy_dir, base_url=base_url)
    elif not is_comfyui_reachable(base_url):
        raise RuntimeError(f"ComfyUI is not running at {base_url}")

    switch_key = f"{model}:{resolved_ckpt['name']}" if resolved_ckpt else model
    _maybe_unload_on_model_switch(switch_key, base_url=base_url)

    den = max(0.15, min(1.0, float(denoise)))
    up_img1: str | None = None
    up_img2: str | None = None
    up_pose: str | None = None
    up_mask: str | None = None

    if image_path and (spec["supports_image"] or mask_path or den < 0.99):
        if on_progress:
            on_progress("Uploading friend photo #1...", 4)
        up_img1 = _upload_image_to_comfyui(image_path, base_url=base_url)
    if image_path_2 and spec["supports_second_image"]:
        if on_progress:
            on_progress("Uploading friend photo #2...", 5)
        up_img2 = _upload_image_to_comfyui(image_path_2, base_url=base_url)
    if pose_image_path:
        if on_progress:
            on_progress("Uploading pose/framing reference...", 6)
        up_pose = _upload_image_to_comfyui(pose_image_path, base_url=base_url)
    if mask_path:
        if on_progress:
            on_progress("Uploading inpaint mask...", 7)
        up_mask = _upload_image_to_comfyui(mask_path, base_url=base_url)

    full_prompt = _apply_lora_triggers(apply_prompt_preset(prompt, style_preset), loras)
    if up_pose and "pose" not in full_prompt.lower() and "framing" not in full_prompt.lower():
        ref_slot_label = "picture 3" if (up_img1 and up_img2) else ("picture 2" if up_img1 else "the reference image")
        full_prompt = (
            f"{full_prompt}, matching the exact pose, body posture, camera angle, and framing of {ref_slot_label}"
        )

    aspect_src = image_path or pose_image_path
    if (match_photo_aspect or (not width and not height)) and aspect_src and (spec["supports_image"] or up_mask or den < 0.99):
        matched = compute_aspect_matched_dims(aspect_src, kind="image", dim_step=spec["dim_step"])
        use_w, use_h = matched if matched else (spec["default_width"], spec["default_height"])
    else:
        use_w = width or spec["default_width"]
        use_h = height or spec["default_height"]

    model_defaults = avail[model]["defaults"]
    use_steps = steps or model_defaults["steps"]
    use_cfg = cfg if cfg is not None else model_defaults["cfg"]
    count = max(1, min(4, int(batch_size)))
    base_seed = random.randint(1, 2**48) if seed < 0 else int(seed)

    qwen2509_lora_fp = _resolve_existing_slot_file(MODEL_SPECS["qwen_edit"]["files"][1], comfy_dir)
    qwen2509_lora_name = qwen2509_lora_fp.name if (qwen2509_lora_fp is not None and use_steps <= 10) else None

    output_dir.mkdir(parents=True, exist_ok=True)
    generated_list: list[dict[str, Any]] = []
    total_elapsed = 0.0

    for i in range(count):
        if cancel_event and cancel_event.is_set():
            raise GenerationCanceledError("Canceled by user.")

        cur_seed = base_seed + i if seed >= 0 else random.randint(1, 2**50)
        run_id = uuid.uuid4().hex[:8]

        if model in ("flux2_klein", "flux2_klein_9b"):
            unet_f = resolved_ckpt["name"] if (resolved_ckpt and resolved_ckpt["folder"] == "diffusion_models") else _resolve_model_slot_filename(model, 0, comfy_dir)
            workflow = build_flux2_klein_workflow(
                prompt=full_prompt,
                image_filename=up_img1,
                pose_image_filename=up_pose,
                mask_filename=up_mask,
                negative_prompt=negative_prompt,
                width=use_w,
                height=use_h,
                steps=use_steps,
                cfg=use_cfg,
                denoise=den,
                seed=cur_seed,
                filename_prefix=f"clipforge/{model}_{run_id}",
                unet_name=unet_f,
                clip_name=_resolve_model_slot_filename(model, 1, comfy_dir),
                loras=loras,
            )
        elif model == "z_image_turbo":
            use_ckpt_ldr = bool(resolved_ckpt and resolved_ckpt["folder"] == "checkpoints")
            unet_f = resolved_ckpt["name"] if resolved_ckpt else _resolve_model_slot_filename("z_image_turbo", 0, comfy_dir)
            workflow = build_z_image_turbo_workflow(
                prompt=full_prompt,
                image_filename=up_img1,
                mask_filename=up_mask,
                negative_prompt=negative_prompt or DEFAULT_NEGATIVE_PROMPT,
                width=use_w,
                height=use_h,
                steps=use_steps,
                cfg=use_cfg,
                denoise=den,
                seed=cur_seed,
                filename_prefix=f"clipforge/z_image_{run_id}",
                unet_name=unet_f,
                clip_name=_resolve_model_slot_filename("z_image_turbo", 1, comfy_dir),
                loras=loras,
                use_checkpoint_loader=use_ckpt_ldr,
            )
        elif model == "krea2_turbo":
            use_ckpt_ldr = bool(resolved_ckpt and resolved_ckpt["folder"] == "checkpoints")
            unet_f = resolved_ckpt["name"] if resolved_ckpt else _resolve_model_slot_filename("krea2_turbo", 0, comfy_dir)
            workflow = build_krea2_workflow(
                prompt=full_prompt,
                image_filename=up_img1,
                mask_filename=up_mask,
                negative_prompt=negative_prompt,
                width=use_w,
                height=use_h,
                steps=use_steps,
                cfg=use_cfg,
                denoise=den,
                seed=cur_seed,
                filename_prefix=f"clipforge/krea2_{run_id}",
                unet_name=unet_f,
                clip_name=_resolve_model_slot_filename("krea2_turbo", 1, comfy_dir),
                loras=loras,
                use_checkpoint_loader=use_ckpt_ldr,
            )
        elif model == "chroma_hd":
            use_ckpt_ldr = bool(resolved_ckpt and resolved_ckpt["folder"] == "checkpoints")
            unet_f = resolved_ckpt["name"] if resolved_ckpt else _resolve_model_slot_filename("chroma_hd", 0, comfy_dir)
            workflow = build_chroma_workflow(
                prompt=full_prompt,
                image_filename=up_img1,
                mask_filename=up_mask,
                negative_prompt=negative_prompt or DEFAULT_NEGATIVE_PROMPT,
                width=use_w,
                height=use_h,
                steps=use_steps,
                cfg=use_cfg,
                denoise=den,
                seed=cur_seed,
                filename_prefix=f"clipforge/chroma_{run_id}",
                unet_name=unet_f,
                clip_name=_resolve_model_slot_filename("chroma_hd", 1, comfy_dir),
                loras=loras,
                use_checkpoint_loader=use_ckpt_ldr,
            )
        elif model in ("illustrious_xl", "lustify_sdxl", "pony_realism"):
            ckpt_f = (
                resolved_ckpt["name"]
                if (resolved_ckpt and resolved_ckpt["folder"] == "checkpoints")
                else _resolve_model_slot_filename(model, 0, comfy_dir)
            )
            eff_sdxl_prompt = full_prompt
            if model == "pony_realism" and "score_9" not in eff_sdxl_prompt.lower():
                eff_sdxl_prompt = f"score_9, score_8_up, score_7_up, source_photo, {eff_sdxl_prompt}"
            if model == "lustify_sdxl":
                sdxl_neg = negative_prompt or (
                    "3d render, cgi, cartoon, anime, plastic skin, airbrushed, blurry, lowres, "
                    "bad anatomy, bad hands, extra digits, deformed face, watermark, signature"
                )
                sdxl_clip_skip = -1
                sdxl_sampler = "dpmpp_2m_sde"
                sdxl_sched = "karras"
            elif model == "pony_realism":
                sdxl_neg = negative_prompt or (
                    "score_6, score_5, score_4, source_anime, source_cartoon, 3d render, cgi, "
                    "blurry, bad anatomy, bad hands, extra digits, watermark"
                )
                sdxl_clip_skip = -2
                sdxl_sampler = "euler_ancestral"
                sdxl_sched = "normal"
            else:
                sdxl_neg = negative_prompt or (
                    "lowres, bad anatomy, bad hands, text, error, missing finger, extra digits, fewer digits, cropped, "
                    "worst quality, low quality, low score, bad score, average score, signature, watermark, username, blurry"
                )
                sdxl_clip_skip = -2
                sdxl_sampler = "euler_ancestral"
                sdxl_sched = "normal"
            workflow = build_illustrious_xl_workflow(
                prompt=eff_sdxl_prompt,
                image_filename=up_img1,
                mask_filename=up_mask,
                negative_prompt=sdxl_neg,
                width=use_w,
                height=use_h,
                steps=use_steps,
                cfg=use_cfg,
                denoise=den,
                seed=cur_seed,
                filename_prefix=f"clipforge/{model}_{run_id}",
                ckpt_name=ckpt_f,
                loras=loras,
                clip_skip=sdxl_clip_skip,
                sampler_name=sdxl_sampler,
                scheduler=sdxl_sched,
            )
        elif model == "qwen_edit_2511":
            assert up_img1 is not None
            q_img2 = up_img2 if up_img2 else up_pose
            q_img3 = up_pose if up_img2 else None
            workflow = build_qwen_edit_workflow(
                prompt=full_prompt,
                image_filename=up_img1,
                image_filename_2=q_img2,
                image_filename_3=q_img3,
                mask_filename=up_mask,
                negative_prompt=negative_prompt,
                width=use_w,
                height=use_h,
                steps=use_steps,
                cfg=use_cfg,
                denoise=den,
                seed=cur_seed,
                filename_prefix=f"clipforge/qwen_edit_2511_{run_id}",
                unet_name=_resolve_model_slot_filename("qwen_edit_2511", 0, comfy_dir),
                lora_name=_resolve_model_slot_filename("qwen_edit_2511", 1, comfy_dir),
                loras=loras,
            )
        else:
            assert up_img1 is not None
            q_img2 = up_img2 if up_img2 else up_pose
            q_img3 = up_pose if up_img2 else None
            workflow = build_qwen_edit_workflow(
                prompt=full_prompt,
                image_filename=up_img1,
                image_filename_2=q_img2,
                image_filename_3=q_img3,
                mask_filename=up_mask,
                negative_prompt=negative_prompt,
                width=use_w,
                height=use_h,
                steps=use_steps,
                cfg=use_cfg,
                denoise=den,
                seed=cur_seed,
                filename_prefix=f"clipforge/qwen_edit_{run_id}",
                unet_name=_resolve_model_slot_filename("qwen_edit", 0, comfy_dir),
                lora_name=qwen2509_lora_name,
                loras=loras,
            )

        def _batch_prog(msg: str, pct: int | None) -> None:
            if not on_progress:
                return
            if count == 1:
                on_progress(msg, pct)
            else:
                local_p = pct if pct is not None else 50
                overall = min(98, max(5, int(((i + local_p / 100.0) / count) * 100)))
                on_progress(f"Seed {i + 1}/{count}: {msg}", overall)

        prompt_id, img_info, elapsed = _execute_comfyui_workflow(
            workflow=workflow,
            base_url=base_url,
            timeout_sec=timeout_sec,
            extensions=(".png", ".jpg", ".jpeg", ".webp"),
            on_progress=_batch_prog,
            on_preview=on_preview,
            on_prompt_id=on_prompt_id,
            cancel_event=cancel_event,
        )
        total_elapsed = round(total_elapsed + elapsed, 2)

        dest = output_dir / f"{model}_{run_id}.png"
        view_resp = httpx.get(f"{base_url}/view", params=img_info, timeout=60.0)
        view_resp.raise_for_status()
        dest.write_bytes(view_resp.content)

        write_asset_metadata(
            dest,
            {
                "kind": "image",
                "model": model,
                "checkpoint_override": resolved_ckpt["name"] if resolved_ckpt else None,
                "raw_prompt": prompt,
                "prompt": full_prompt,
                "negative_prompt": negative_prompt,
                "style_preset": style_preset or "none",
                "width": use_w,
                "height": use_h,
                "steps": use_steps,
                "cfg": use_cfg,
                "denoise": den,
                "seed": cur_seed,
                "image_path": image_path,
                "image_path_2": image_path_2,
                "pose_image_path": pose_image_path,
                "inpainted": bool(mask_path),
                "parent_image": parent_image,
                "loras": loras or [],
                "generation_time_sec": elapsed,
            },
        )

        generated_list.append(
            {
                "image_path": str(dest.resolve()),
                "filename": dest.name,
                "seed": cur_seed,
                "prompt_id": prompt_id,
                "generation_time_sec": elapsed,
                "file_size_bytes": dest.stat().st_size,
            }
        )

    first = generated_list[0]
    return {
        "image_path": first["image_path"],
        "filename": first["filename"],
        "images": generated_list,
        "batch_size": len(generated_list),
        "model": model,
        "prompt": full_prompt,
        "width": use_w,
        "height": use_h,
        "prompt_id": first["prompt_id"],
        "generation_time_sec": total_elapsed,
        "file_size_bytes": first["file_size_bytes"],
    }


def generate_music_via_comfyui(
    tags: str,
    output_dir: Path,
    lyrics: str = "",
    title: str = "",
    instrumental: bool = False,
    strict_lyrics: bool = False,
    quality: str = "studio",
    master_audio: bool = True,
    duration_sec: float = 45.0,
    bpm: int = 120,
    keyscale: str = "C major",
    language: str = "en",
    steps: int | None = None,
    cfg: float = 1.0,
    seed: int = -1,
    base_url: str = COMFYUI_URL,
    comfy_dir: Path = COMFYUI_DIR,
    auto_start: bool = True,
    timeout_sec: float = 600.0,
    on_progress: Callable[[str, int | None], None] | None = None,
    on_prompt_id: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Generate a full offline studio-mastered song via native ComfyUI ACE-Step 1.5 (auto-uses XL 4B if installed!)."""
    avail = get_model_availability(comfy_dir)
    use_xl = bool(avail.get("ace_step_music_xl", {}).get("ready"))
    use_aio = bool(avail.get("ace_step_music", {}).get("ready"))
    if not use_xl and not use_aio:
        miss = avail.get("ace_step_music", {}).get("missing_gb", 10.0)
        raise RuntimeError(
            f"Offline Music Engine (ACE-Step 1.5 Turbo) needs {miss} GB downloaded first "
            "(open Setup & Packs -> Offline Music & Real Human Voices Pack)."
        )

    active_model = "ace_step_music_xl" if use_xl else "ace_step_music"
    if auto_start:
        if on_progress:
            on_progress("Checking local ComfyUI engine...", 3)
        ensure_comfyui_running(comfy_dir=comfy_dir, base_url=base_url)
    elif not is_comfyui_reachable(base_url):
        raise RuntimeError(f"ComfyUI is not running at {base_url}")

    _maybe_unload_on_model_switch(active_model, base_url=base_url)

    run_id = uuid.uuid4().hex[:8]
    actual_seed = random.randint(1, 2**31 - 1) if seed < 0 else int(seed)
    clean_lyrics = normalize_ace_lyrics(lyrics, instrumental=instrumental)
    dur = estimate_lyrics_duration_sec(clean_lyrics, bpm=int(bpm), requested_sec=duration_sec)
    eff_steps = int(steps) if steps is not None else (8 if (quality or "").lower() == "fast" else 14)

    if use_xl:
        wf = build_ace_step_xl_music_workflow(
            tags=tags,
            lyrics=clean_lyrics,
            duration_sec=dur,
            bpm=bpm,
            keyscale=keyscale,
            language=language,
            instrumental=instrumental,
            strict_lyrics=strict_lyrics,
            steps=eff_steps,
            cfg=cfg,
            seed=actual_seed,
            filename_prefix=f"clipforge/song_xl_{run_id}",
            unet_name=_resolve_model_slot_filename("ace_step_music_xl", 0, comfy_dir),
            clip_small=_resolve_model_slot_filename("ace_step_music_xl", 1, comfy_dir),
            clip_lm=_resolve_model_slot_filename("ace_step_music_xl", 2, comfy_dir),
            vae_name=_resolve_model_slot_filename("ace_step_music_xl", 3, comfy_dir),
        )
    else:
        ckpt_name = _resolve_model_slot_filename("ace_step_music", 0, comfy_dir)
        wf = build_ace_step_music_workflow(
            tags=tags,
            lyrics=clean_lyrics,
            duration_sec=dur,
            bpm=bpm,
            keyscale=keyscale,
            language=language,
            instrumental=instrumental,
            strict_lyrics=strict_lyrics,
            steps=eff_steps,
            cfg=cfg,
            seed=actual_seed,
            filename_prefix=f"clipforge/song_{run_id}",
            ckpt_name=ckpt_name,
        )

    if on_progress:
        eng_lbl = "ACE-Step XL 4B" if use_xl else "ACE-Step 1.5"
        on_progress(f"Composing song & vocals ({eng_lbl})...", 12)

    prompt_id, aud_info, elapsed = _execute_comfyui_workflow(
        workflow=wf,
        base_url=base_url,
        timeout_sec=timeout_sec,
        extensions=(".mp3", ".flac", ".wav", ".opus", ".ogg"),
        on_progress=on_progress,
        on_prompt_id=on_prompt_id,
        cancel_event=cancel_event,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(aud_info["filename"]).suffix.lower() or ".mp3"
    raw_dest = (output_dir / f"_raw_song_{run_id}{ext}").resolve()
    dest = (output_dir / f"song_{run_id}.mp3").resolve()
    view_resp = httpx.get(f"{base_url}/view", params=aud_info, timeout=90.0)
    view_resp.raise_for_status()
    raw_dest.write_bytes(view_resp.content)

    mastered = False
    if master_audio:
        if on_progress:
            on_progress("Applying studio radio mastering (-14 LUFS)...", 95)
        try:
            mastered = _master_song_audio(raw_dest, dest)
        except Exception:
            mastered = False
    if not mastered:
        dest = (output_dir / f"song_{run_id}{ext}").resolve()
        raw_dest.replace(dest)
    else:
        raw_dest.unlink(missing_ok=True)

    # Probe exact actual audio duration
    actual_dur = dur
    try:
        from .media import probe_media_file

        pr = probe_media_file(dest, assets_dir=None)
        if pr.duration_sec > 0.2:
            actual_dur = round(float(pr.duration_sec), 2)
    except Exception:
        pass

    clean_title = (title or "").strip() or (tags.strip()[:42] if tags.strip() else f"Song {run_id}")
    write_asset_metadata(
        dest,
        {
            "kind": "audio",
            "subtype": "song",
            "model": active_model,
            "title": clean_title,
            "tags": tags,
            "lyrics": clean_lyrics,
            "instrumental": bool(instrumental),
            "strict_lyrics": bool(strict_lyrics),
            "mastered": mastered,
            "steps": eff_steps,
            "duration_sec": actual_dur,
            "bpm": int(bpm),
            "keyscale": keyscale,
            "language": language,
            "seed": actual_seed,
            "generation_time_sec": elapsed,
        },
    )
    return {
        "audio_path": str(dest),
        "filename": dest.name,
        "model": active_model,
        "title": clean_title,
        "tags": tags,
        "instrumental": bool(instrumental),
        "mastered": mastered,
        "duration_sec": actual_dur,
        "bpm": int(bpm),
        "seed": actual_seed,
        "prompt_id": prompt_id,
        "generation_time_sec": elapsed,
        "file_size_bytes": dest.stat().st_size,
    }


def interpolate_video_rife_via_comfyui(
    video_path: str | Path,
    output_mp4: Path,
    source_fps: float = 16.0,
    target_fps: float = 32.0,
    base_url: str = COMFYUI_URL,
    comfy_dir: Path = COMFYUI_DIR,
) -> dict[str, Any]:
    """GPU RIFE v4.26 video frame interpolation via native ComfyUI FrameInterpolate + fast-seek keyframe remux."""
    rife_fp = _resolve_existing_slot_file(MODEL_SPECS["rife_vfi"]["files"][0], comfy_dir)
    if rife_fp is None:
        raise RuntimeError("RIFE v4.26 weights (rife_v4.26.safetensors) not installed in ComfyUI/models/frame_interpolation/.")

    ensure_comfyui_running(comfy_dir=comfy_dir, base_url=base_url, wait_sec=45.0)
    up_vid = _upload_media_to_comfyui(video_path, base_url=base_url, comfy_dir=comfy_dir, prefix="cf_rife")
    src_fps = max(8.0, float(source_fps or 16.0))
    mult = 4 if (target_fps / src_fps) >= 3.0 else 2
    eff_fps = round(min(60.0, src_fps * mult), 2)
    run_id = uuid.uuid4().hex[:8]

    wf = build_rife_interpolate_workflow(
        video_filename=up_vid,
        model_name=rife_fp.name,
        multiplier=mult,
        output_fps=eff_fps,
        filename_prefix=f"clipforge/rife_{run_id}",
    )
    _pid, vid_info, elapsed = _execute_comfyui_workflow(
        workflow=wf,
        base_url=base_url,
        timeout_sec=300.0,
        extensions=(".mp4", ".webm", ".mkv", ".mov"),
    )
    raw_tmp = output_mp4.with_name(f"_rife_raw_{run_id}.mp4")
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    try:
        view_resp = httpx.get(f"{base_url}/view", params=vid_info, timeout=120.0)
        view_resp.raise_for_status()
        raw_tmp.write_bytes(view_resp.content)
        # Re-encode with -g 24 keyframes + faststart for instant zero-flash browser scrubbing
        res = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-i",
                str(raw_tmp),
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "18",
                "-g",
                "24",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(output_mp4),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0 or not output_mp4.exists():
            raw_tmp.replace(output_mp4)
    finally:
        raw_tmp.unlink(missing_ok=True)

    return {
        "output_path": str(output_mp4.resolve()),
        "target_fps": eff_fps,
        "multiplier": mult,
        "engine": "rife_v4.26_gpu",
        "elapsed_sec": elapsed,
    }


def _resolve_face_worker_script() -> Path | None:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "clipforge" / "face_worker.py")
    candidates.append(Path(__file__).resolve().parent / "face_worker.py")
    for c in candidates:
        if c.exists() and c.is_file():
            return c
    return None


def _run_face_worker(args: list[str], comfy_dir: Path = COMFYUI_DIR) -> dict[str, Any]:
    py_exe = resolve_comfyui_python(comfy_dir) or COMFYUI_PYTHON
    script = _resolve_face_worker_script()
    if not py_exe.exists() or script is None:
        raise RuntimeError("Face detailer worker requires local ComfyUI Python environment (OpenCV + Pillow).")
    clean_env = clean_pyinstaller_env()
    clean_env["PYTHONUTF8"] = "1"
    res = subprocess.run([str(py_exe), str(script), *args], capture_output=True, text=True, timeout=60, env=clean_env)
    if res.returncode != 0:
        raise RuntimeError(f"Face worker failed: {(res.stderr or res.stdout or '')[-500:]}")
    for ln in reversed((res.stdout or "").splitlines()):
        if ln.startswith("RESULT_JSON:"):
            return json.loads(ln[len("RESULT_JSON:") :])
    raise RuntimeError("Face worker produced no JSON output.")


def detail_faces_in_image(
    image_path: str | Path,
    output_dir: Path,
    prompt: str = "sharp realistic natural facial features, clear detailed eyes, authentic natural skin texture",
    ref_face_path: str | None = None,
    denoise: float = 0.38,
    model: str = "auto",
    base_url: str = COMFYUI_URL,
    comfy_dir: Path = COMFYUI_DIR,
    on_progress: Callable[[str, int | None], None] | None = None,
) -> dict[str, Any]:
    """Detect small/distant faces, refine each 512x512 crop at low denoise via ComfyUI, and feather-blend back."""
    src = Path(image_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Image not found: {src}")

    run_id = uuid.uuid4().hex[:8]
    work_dir = (output_dir / f"_facedetail_{run_id}").resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        if on_progress:
            on_progress("Detecting faces in image...", 8)
        det = _run_face_worker(
            ["--mode", "detect", "--image", str(src), "--crops-dir", str(work_dir), "--max-faces", "4", "--crop-size", "512"],
            comfy_dir=comfy_dir,
        )
        faces = det.get("faces") or []
        if not faces:
            raise RuntimeError("No faces detected in this image to detail.")

        chosen = model
        if chosen == "auto":
            avail = get_model_availability(comfy_dir)
            order = [
                "flux2_klein_9b",
                "flux2_klein",
                "qwen_edit_2511",
                "qwen_edit",
                "krea2_turbo",
                "z_image_turbo",
                "chroma_hd",
                "illustrious_xl",
            ]
            chosen = next((m for m in order if avail.get(m, {}).get("ready")), "flux2_klein")

        patches: list[dict[str, Any]] = []
        for idx, face in enumerate(faces):
            if on_progress:
                pct = 15 + int((idx / max(1, len(faces))) * 75)
                on_progress(f"Refining face {idx + 1}/{len(faces)} with {chosen}...", pct)
            crop_p = face["crop_path"]
            # If user supplied a reference face photo (e.g. Cast friend) and model supports 2 images, lock identity!
            use_img2 = ref_face_path if (ref_face_path and MODEL_SPECS[chosen]["supports_second_image"]) else None
            use_pose = ref_face_path if (ref_face_path and chosen in ("flux2_klein", "flux2_klein_9b")) else None
            ref_res = generate_image_via_comfyui(
                prompt=prompt,
                output_dir=work_dir,
                model=chosen,  # type: ignore[arg-type]
                image_path=crop_p,
                image_path_2=use_img2,
                pose_image_path=use_pose,
                width=512,
                height=512,
                match_photo_aspect=False,
                denoise=max(0.22, min(0.65, float(denoise))),
                batch_size=1,
                base_url=base_url,
                comfy_dir=comfy_dir,
            )
            patches.append({"crop_box": face["crop_box"], "refined_path": ref_res["image_path"]})

        if on_progress:
            on_progress("Seamlessly blending refined faces back...", 94)
        patches_file = work_dir / "patches.json"
        patches_file.write_text(json.dumps(patches), encoding="utf-8")
        dest = (output_dir / f"{src.stem[:42]}_faces_{run_id}.png").resolve()
        _run_face_worker(
            ["--mode", "paste", "--image", str(src), "--patches-json", str(patches_file), "--out-image", str(dest)],
            comfy_dir=comfy_dir,
        )

        orig_meta = read_asset_metadata(src) or {}
        write_asset_metadata(
            dest,
            {
                **orig_meta,
                "parent_image": src.name,
                "face_detailed": True,
                "faces_count": len(patches),
                "face_detail_model": chosen,
            },
        )
        dims = read_image_dimensions(dest) or (0, 0)
        return {
            "image_path": str(dest),
            "filename": dest.name,
            "faces_refined": len(patches),
            "model": chosen,
            "width": dims[0],
            "height": dims[1],
            "file_size_bytes": dest.stat().st_size,
        }
    finally:
        import shutil as _shutil

        _shutil.rmtree(work_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Background Job Registry with Live Preview Frames & GPU Cancel/Interrupt
# ---------------------------------------------------------------------------
@dataclass
class GenerationJob:
    id: str
    kind: str  # "video" | "image" | "voice"
    model: str
    prompt: str
    status: str = "queued"  # queued | running | completed | failed | canceled
    message: str = "Queued"
    progress_pct: int = 0
    prompt_id: str | None = None
    preview_data_url: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    result: dict[str, Any] | None = None
    error: str | None = None
    priority: str = "normal"  # high | normal | low
    step: int | None = None
    total_steps: int | None = None
    it_per_sec: float | None = None
    logs: list[str] = field(default_factory=list)


class GenerationJobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, GenerationJob] = {}
        self._queue_paused: bool = False
        self._auto_paused_reason: str | None = None

    def pause_queue(self, reason: str | None = None) -> dict[str, Any]:
        with self._lock:
            self._queue_paused = True
            self._auto_paused_reason = reason
            return {"queue_paused": True, "reason": self._auto_paused_reason}

    def resume_queue(self) -> dict[str, Any]:
        with self._lock:
            self._queue_paused = False
            self._auto_paused_reason = None
            return {"queue_paused": False, "reason": None}

    def get_queue_state(self) -> dict[str, Any]:
        with self._lock:
            return {"queue_paused": self._queue_paused, "reason": self._auto_paused_reason}

    def check_vram_queue_guard(self, vram_pct: float | None, threshold: float, enabled: bool) -> dict[str, Any]:
        """Auto-pause queue under high VRAM pressure and auto-resume once VRAM recovers by 8%."""
        with self._lock:
            if not enabled or vram_pct is None:
                if self._auto_paused_reason and "VRAM" in self._auto_paused_reason:
                    self._queue_paused = False
                    self._auto_paused_reason = None
                return {"queue_paused": self._queue_paused, "reason": self._auto_paused_reason}
            if vram_pct >= threshold and not self._queue_paused:
                self._queue_paused = True
                self._auto_paused_reason = f"Auto-paused: VRAM at {vram_pct:.0f}% (threshold {threshold:.0f}%)"
            elif self._queue_paused and self._auto_paused_reason and "VRAM" in self._auto_paused_reason:
                if vram_pct <= max(50.0, threshold - 8.0):
                    self._queue_paused = False
                    self._auto_paused_reason = None
            return {"queue_paused": self._queue_paused, "reason": self._auto_paused_reason}

    def create(self, kind: str, model: str, prompt: str) -> GenerationJob:
        job = GenerationJob(id=f"gen_{uuid.uuid4().hex[:8]}", kind=kind, model=model, prompt=prompt)
        with self._lock:
            self._jobs[job.id] = job
            if len(self._jobs) > 30:
                evict_id = next((k for k, v in self._jobs.items() if v.status not in ("running", "queued")), None)
                if evict_id is not None:
                    del self._jobs[evict_id]
        return job

    def get(self, job_id: str) -> GenerationJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def update(self, job_id: str, **kwargs: Any) -> None:
        completed_info: tuple[str, str, float] | None = None
        failed_err: str | None = None
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                prev_status = job.status
                prev_msg = job.message
                for k, v in kwargs.items():
                    setattr(job, k, v)
                job.updated_at = time.time()
                if job.message and job.message != prev_msg:
                    ts_lbl = time.strftime("%H:%M:%S", time.localtime(job.updated_at))
                    job.logs.append(f"[{ts_lbl}] {job.message}")
                    if len(job.logs) > 40:
                        del job.logs[: len(job.logs) - 40]
                    import re as _re

                    sm = _re.search(r"step\s+(\d+)\s*/\s*(\d+)", job.message, _re.I)
                    if sm:
                        st_n, st_tot = int(sm.group(1)), int(sm.group(2))
                        job.step = st_n
                        job.total_steps = st_tot
                        elapsed = max(0.2, job.updated_at - job.created_at)
                        if st_n > 0:
                            job.it_per_sec = round(st_n / elapsed, 2)
                if prev_status != "completed" and job.status == "completed":
                    dur = max(0.05, time.time() - float(getattr(job, "created_at", time.time())))
                    completed_info = (job.model, job.kind, dur)
                elif prev_status != "failed" and job.status == "failed":
                    failed_err = str(job.error or "")
        if completed_info is not None:
            try:
                from .hardware_monitor import hardware_monitor

                hardware_monitor.record_job_benchmark(
                    model_id=completed_info[0],
                    kind=completed_info[1],
                    duration_sec=completed_info[2],
                )
            except Exception:
                pass
        if failed_err is not None:
            try:
                from .hardware_monitor import hardware_monitor

                hardware_monitor.record_stat_event("failed_gen")
                if "out of memory" in failed_err.lower() or "oom" in failed_err.lower():
                    hardware_monitor.record_stat_event("oom")
            except Exception:
                pass

    def cancel(self, job_id: str, base_url: str = COMFYUI_URL) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status not in ("queued", "running"):
                return False
            was_running = job.status == "running"
            job.cancel_event.set()
            job.status = "canceled"
            job.message = "Canceled by user"
            pid = job.prompt_id

        # Remove from ComfyUI pending queue AND interrupt active GPU execution only if this job was running
        try:
            if pid:
                q = httpx.get(f"{base_url}/queue", timeout=3.0).json()
                running_ids = [item[1] for item in q.get("queue_running", [])]
                pending_ids = [item[1] for item in q.get("queue_pending", [])]
                if pid in pending_ids:
                    httpx.post(f"{base_url}/queue", json={"delete": [pid]}, timeout=3.0)
                if pid in running_ids:
                    httpx.post(f"{base_url}/interrupt", timeout=3.0)
            elif was_running:
                httpx.post(f"{base_url}/interrupt", timeout=3.0)
        except Exception:
            pass
        return True

    def set_priority(self, job_id: str, priority: str) -> bool:
        p = (priority or "normal").lower()
        if p not in ("high", "normal", "low"):
            return False
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            job.priority = p
            job.updated_at = time.time()
            return True

    def reorder_job(self, job_id: str, direction: str) -> bool:
        with self._lock:
            keys = list(self._jobs.keys())
            if job_id not in keys:
                return False
            idx = keys.index(job_id)
            swap_idx = idx + 1 if direction == "up" else idx - 1
            if swap_idx < 0 or swap_idx >= len(keys):
                return False
            keys[idx], keys[swap_idx] = keys[swap_idx], keys[idx]
            self._jobs = {k: self._jobs[k] for k in keys}
            return True

    def restart_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            old = self._jobs.get(job_id)
            if not old or old.status not in ("failed", "canceled"):
                return {"ok": False, "message": "Only failed or canceled jobs can be restarted."}
            old.status = "queued"
            old.progress_pct = 0
            old.error = None
            old.message = "Re-queued by user"
            old.cancel_event = threading.Event()
            old.updated_at = time.time()
            old.logs.append(f"[{time.strftime('%H:%M:%S')}] Re-queued by user")
            return {"ok": True, "job_id": old.id, "message": f"Re-queued job {old.id}."}

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "id": j.id,
                    "kind": j.kind,
                    "model": j.model,
                    "prompt": j.prompt,
                    "status": j.status,
                    "message": j.message,
                    "progress_pct": j.progress_pct,
                    "created_at": j.created_at,
                    "updated_at": j.updated_at,
                    "priority": j.priority,
                    "step": j.step,
                    "total_steps": j.total_steps,
                    "it_per_sec": j.it_per_sec,
                    "logs": list(j.logs[-20:]),
                    "preview_data_url": j.preview_data_url if j.status == "running" else None,
                    "result": j.result,
                    "error": j.error,
                }
                for j in reversed(list(self._jobs.values()))
            ]


job_manager = GenerationJobManager()
