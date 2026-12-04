use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::models::{HardwareSnapshot, ModelCompatItem};
use crate::theme::*;
use crate::ui::resource_manager::{fmt_mem_gb, fmt_temp_opt, paint_multi_graph_ex, truncate_str};
use egui::{Align, Color32, Layout, RichText, Vec2};
use serde_json::json;

// ---------------------------------------------------------------------------
// Tab 5: Compatibility (Acceleration Backends + Dependencies + Interactive Checker)
// ---------------------------------------------------------------------------
pub fn render_compatibility_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let mon = &hw.monitoring;

    // 1. Acceleration Backends Matrix (OS/Hardware-relevant by default, toggleable to all)
    card_frame_soft().show(ui, |ui| {
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("Acceleration Backends").strong().size(11.8).color(Color32::WHITE));
            ui.checkbox(&mut app.rm_show_all_backends, "Show all platforms");
            if ui.small_button("🔄 Recheck").clicked() {
                pending.push(ApiCommand::RecheckHardware);
            }
            if ui.small_button("📥 Export Compat").clicked() {
                pending.push(ApiCommand::ExportCompatReport { format: "txt".into() });
            }
        });
        ui.add_space(4.0);
        let visible_backends: Vec<_> = hw
            .backends
            .iter()
            .filter(|b| app.rm_show_all_backends || b.relevant)
            .collect();
        let cols = if compact { 1 } else { 2 };
        let cell_w = ((ui.available_width() - if cols > 1 { 16.0 } else { 0.0 }) / cols as f32).max(200.0);
        egui::Grid::new("rm_backends_grid")
            .num_columns(cols)
            .spacing(Vec2::new(12.0, 6.0))
            .show(ui, |ui| {
                for (i, b) in visible_backends.iter().enumerate() {
                    let col = match b.status.as_str() {
                        "Available" => ACCENT_GREEN,
                        "Not installed" | "CPU Only" | "Not detected" => ACCENT_AMBER,
                        _ => TEXT_MUTED,
                    };
                    ui.vertical(|ui| {
                        ui.set_width(cell_w);
                        ui.horizontal_wrapped(|ui| {
                            ui.label(RichText::new(&b.name).strong().size(10.2).color(TEXT_PRIMARY));
                            badge(ui, &b.status, col);
                        });
                        if !b.detail.is_empty() {
                            ui.label(RichText::new(truncate_str(&b.detail, 42)).size(9.2).color(TEXT_MUTED));
                        }
                    });
                    if (i + 1) % cols == 0 {
                        ui.end_row();
                    }
                }
            });
    });

    ui.add_space(7.0);

    // 2. Interactive Model Compatibility Checker
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("Interactive Model Compatibility Checker").strong().size(11.8).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.add(primary_button("Evaluate")).clicked() {
                    pending.push(ApiCommand::CheckModelCompat(json!({
                        "model_id": app.rm_compat_model_id,
                        "resolution": app.rm_compat_res,
                        "batch_size": app.rm_compat_batch,
                        "num_frames": app.rm_compat_frames,
                        "context_length": app.rm_compat_ctx,
                        "enable_offload": app.rm_compat_offload,
                    })));
                }
            });
        });
        ui.add_space(4.0);

        ui.horizontal_wrapped(|ui| {
            let cur_name = hw
                .compatibility
                .iter()
                .find(|c| c.id == app.rm_compat_model_id)
                .map(|c| c.name.as_str())
                .unwrap_or(&app.rm_compat_model_id);
            egui::ComboBox::from_id_salt("rm_compat_model_sel")
                .selected_text(truncate_str(cur_name, 26))
                .width(190.0)
                .show_ui(ui, |ui| {
                    for c in &hw.compatibility {
                        ui.selectable_value(&mut app.rm_compat_model_id, c.id.clone(), &c.name);
                    }
                });

            egui::ComboBox::from_id_salt("rm_compat_res_sel")
                .selected_text(&app.rm_compat_res)
                .width(96.0)
                .show_ui(ui, |ui| {
                    for res in ["512x512", "768x768", "1024x1024", "1280x720", "1920x1080"] {
                        ui.selectable_value(&mut app.rm_compat_res, res.to_string(), res);
                    }
                });

            ui.label(RichText::new("Batch:").size(9.8).color(TEXT_MUTED));
            for b in [1u32, 2, 4] {
                let btn = egui::Button::new(RichText::new(format!("{b}")).size(9.8))
                    .fill(if app.rm_compat_batch == b { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    app.rm_compat_batch = b;
                }
            }
            ui.label(RichText::new("Frames:").size(9.8).color(TEXT_MUTED));
            for fr in [25u32, 49, 81, 121] {
                let btn = egui::Button::new(RichText::new(format!("{fr}")).size(9.8))
                    .fill(if app.rm_compat_frames == fr { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    app.rm_compat_frames = fr;
                }
            }
            ui.label(RichText::new("Context:").size(9.8).color(TEXT_MUTED));
            for (ctx_v, ctx_lbl) in [(2048u32, "2k"), (4096, "4k"), (8192, "8k"), (16384, "16k"), (32768, "32k")] {
                let btn = egui::Button::new(RichText::new(ctx_lbl).size(9.8))
                    .fill(if app.rm_compat_ctx == ctx_v { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    app.rm_compat_ctx = ctx_v;
                }
            }
            ui.checkbox(&mut app.rm_compat_offload, "CPU Offload");
        });

        if let Some(ev) = &app.rm_compat_eval {
            ui.add_space(5.0);
            let v_col = match ev.verdict.as_str() {
                "likely_compatible" => ACCENT_GREEN,
                "compatible_with_adjustments" | "low_memory_alt_recommended" => ACCENT_AMBER,
                "insufficient_resources" | "missing_dependencies" | "unsupported" => ACCENT_RED,
                _ => TEXT_MUTED,
            };
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new(&ev.model_name).strong().size(11.0).color(Color32::WHITE));
                badge(ui, &ev.verdict_label, v_col);
            });
            ui.label(RichText::new(&ev.summary).size(10.2).color(v_col));
            let est_s = match (ev.est_vram_min_gb, ev.est_vram_max_gb) {
                (Some(a), Some(b)) => format!("{a:.1}–{b:.1} GB"),
                _ => "Unavailable".into(),
            };
            let gpu_s = ev.gpu_total_vram_gb.map(|g| fmt_mem_gb(g, &mon.mem_unit)).unwrap_or_else(|| "Unavailable".into());
            let free_s = ev.gpu_free_vram_gb.map(|g| fmt_mem_gb(g, &mon.mem_unit)).unwrap_or_else(|| "Unavailable".into());
            ui.label(
                RichText::new(format!("Est. VRAM: {est_s}  ·  GPU Capacity: {gpu_s}  ·  Currently Free: {free_s}"))
                    .monospace()
                    .size(9.8)
                    .color(TEXT_MUTED),
            );
            for rec in &ev.recommendations {
                ui.label(RichText::new(format!("• {rec}")).size(9.8).color(TEXT_PRIMARY));
            }
        }
    });

    ui.add_space(7.0);

    // 3. Dependency Validation
    card_frame_soft().show(ui, |ui| {
        ui.label(RichText::new("Dependency Validation").strong().size(11.5).color(Color32::WHITE));
        ui.add_space(4.0);
        for d in &hw.dependencies {
            let col = match d.status.as_str() {
                "ok" => ACCENT_GREEN,
                "warn" => ACCENT_AMBER,
                _ => ACCENT_RED,
            };
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new(&d.name).strong().size(10.2).color(TEXT_PRIMARY));
                badge(ui, &d.version, col);
                ui.label(RichText::new(truncate_str(&d.detail, 46)).size(9.4).color(TEXT_MUTED));
            });
        }
    });

    ui.add_space(7.0);

    // 4. Full Model Catalog Compatibility Overview
    let opt_cnt = hw.compatibility.iter().filter(|c| c.status == "optimal").count();
    ui.horizontal_wrapped(|ui| {
        ui.label(RichText::new("All Built-in Models").strong().size(11.2).color(Color32::WHITE));
        badge(ui, &format!("{opt_cnt} Likely Compatible"), ACCENT_GREEN);
        if hw.compat_tight_count > 0 {
            badge(ui, &format!("{} Adjustments", hw.compat_tight_count), ACCENT_AMBER);
        }
        if hw.compat_warning_count > 0 {
            badge(ui, &format!("{} Warnings", hw.compat_warning_count), ACCENT_RED);
        }
    });
    ui.add_space(4.0);
    ui.horizontal_wrapped(|ui| {
        for (k, lbl) in [("all", "All"), ("image", "Image"), ("video", "Video"), ("warn", "Warnings")] {
            let act = app.hw_compat_filter == k;
            let b = egui::Button::new(RichText::new(lbl).size(9.5))
                .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
            if ui.add(b).clicked() {
                app.hw_compat_filter = k.into();
            }
        }
    });
    ui.add_space(4.0);

    let filtered: Vec<&ModelCompatItem> = hw
        .compatibility
        .iter()
        .filter(|c| match app.hw_compat_filter.as_str() {
            "warn" => c.status != "optimal",
            "video" => c.kind == "video",
            "image" => c.kind == "image",
            _ => true,
        })
        .collect();

    for item in filtered {
        let (st_lbl, st_col) = match item.status.as_str() {
            "warning" => ("Insufficient / Risk", ACCENT_RED),
            "tight" => ("Adjustments", ACCENT_AMBER),
            _ => ("Likely Compatible", ACCENT_GREEN),
        };
        card_frame_soft().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.label(RichText::new(truncate_str(&item.name, 30)).strong().size(10.8).color(Color32::WHITE));
                if item.ready {
                    badge(ui, "Installed", ACCENT_BLUE);
                }
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    badge(ui, st_lbl, st_col);
                });
            });
            ui.label(
                RichText::new(format!(
                    "Est. VRAM: {:.1} GB  ·  Rec. RAM: {:.0} GB  ·  Disk: {:.1} GB",
                    item.est_vram_gb, item.est_ram_gb, item.disk_gb
                ))
                .size(9.6)
                .color(TEXT_MUTED),
            );
            if let Some(w) = &item.warning {
                ui.label(RichText::new(format!("⚠ {w}")).size(9.6).color(st_col));
            }
        });
        ui.add_space(4.0);
    }
}

// ---------------------------------------------------------------------------
// Tab 6: Performance (Profiles, GPU Budget, Memory Mgmt, Scheduling, Storage, Benchmarks)
// ---------------------------------------------------------------------------
pub fn render_performance_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    _compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let s = &hw.settings;

    // 1. Performance Profiles (Built-in + Saved Custom Profiles)
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("Performance Profiles").strong().size(12.0).color(Color32::WHITE));
            if !hw.specs.recommended_profile.is_empty() {
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.label(
                        RichText::new(format!("Recommended: {}", hw.specs.recommended_profile))
                            .size(9.8)
                            .color(ACCENT_GREEN),
                    );
                });
            }
        });
        ui.add_space(5.0);
        ui.horizontal_wrapped(|ui| {
            for (pid, lbl) in [
                ("auto", "Automatic"),
                ("max_performance", "Max Performance"),
                ("balanced", "Balanced"),
                ("low_vram", "Low-Memory"),
                ("background", "Background"),
                ("eco_quiet", "Eco / Quiet"),
                ("custom", "Custom"),
            ] {
                let active = s.profile == pid;
                let btn = egui::Button::new(RichText::new(lbl).size(10.2))
                    .fill(if active { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "profile": pid })));
                }
            }
            for cp in &s.custom_profiles {
                let active = s.profile == cp.id;
                let btn = egui::Button::new(RichText::new(format!("★ {}", cp.label)).size(10.2))
                    .fill(if active { ACCENT_PURPLE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "profile": cp.id })));
                }
            }
        });
        if let Some(meta) = hw.profiles.iter().find(|p| p.id == s.profile) {
            ui.add_space(4.0);
            ui.label(RichText::new(&meta.description).size(10.0).color(TEXT_MUTED));
        } else if let Some(cp) = s.custom_profiles.iter().find(|p| p.id == s.profile) {
            ui.add_space(4.0);
            ui.label(RichText::new(&cp.description).size(10.0).color(TEXT_MUTED));
        }
        ui.add_space(5.0);
        ui.horizontal_wrapped(|ui| {
            ui.add(
                egui::TextEdit::singleline(&mut app.rm_new_profile_name)
                    .desired_width(140.0)
                    .hint_text("New custom profile name…"),
            );
            if ui.small_button("💾 Save Current").clicked() {
                let lbl = app.rm_new_profile_name.trim().to_string();
                if !lbl.is_empty() {
                    pending.push(ApiCommand::ManageCustomProfile(json!({
                        "action": "create",
                        "label": lbl,
                    })));
                    app.rm_new_profile_name.clear();
                }
            }
            if let Some(cp) = s.custom_profiles.iter().find(|p| p.id == s.profile) {
                if ui.small_button("Duplicate").clicked() {
                    pending.push(ApiCommand::ManageCustomProfile(json!({
                        "action": "duplicate",
                        "profile_id": cp.id,
                    })));
                }
                if ui.small_button("🗑 Delete").clicked() {
                    pending.push(ApiCommand::ManageCustomProfile(json!({
                        "action": "delete",
                        "profile_id": cp.id,
                    })));
                }
            }
            if ui.small_button("↺ Restore Defaults").clicked() {
                pending.push(ApiCommand::ManageCustomProfile(json!({
                    "action": "restore_defaults",
                })));
            }
        });
    });

    ui.add_space(7.0);

    // 2. GPU & Memory Configuration
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("GPU & Memory Management").strong().size(11.8).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.small_button("🧹 Free VRAM Now").clicked() {
                    pending.push(ApiCommand::FreeHardwareMemory);
                }
            });
        });

        if hw.detailed_hardware.gpus.len() > 1 {
            ui.add_space(4.0);
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new("Preferred Generation GPU:").size(10.0).color(TEXT_MUTED));
                let auto_b = egui::Button::new(RichText::new("Auto").size(9.8))
                    .fill(if s.preferred_gpu_index.is_none() { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(auto_b).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "preferred_gpu_index": -1 })));
                }
                for g in &hw.detailed_hardware.gpus {
                    let act = s.preferred_gpu_index == Some(g.index);
                    let b = egui::Button::new(RichText::new(format!("GPU {}: {}", g.index, truncate_str(&g.name, 18))).size(9.8))
                        .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                    if ui.add(b).clicked() {
                        pending.push(ApiCommand::UpdateHardwareProfile(json!({ "preferred_gpu_index": g.index })));
                    }
                }
            });
        }

        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("Reserved VRAM (next ComfyUI start):").size(10.0).color(TEXT_MUTED));
            for g in [1.0_f64, 1.5, 2.0, 3.0, 4.0, 6.0] {
                let act = (s.reserve_vram_gb - g).abs() < 0.1;
                let btn = egui::Button::new(RichText::new(format!("{g:.1} GB")).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "reserve_vram_gb": g })));
                }
            }
        });
        if let Some(tot) = hw.specs.vram_total_gb {
            let budget = (tot - s.reserve_vram_gb).max(0.0);
            ui.label(
                RichText::new(format!("Target generation memory budget: {budget:.1} GB on {tot:.1} GB GPU"))
                    .size(9.5)
                    .color(ACCENT_CYAN),
            );
        }

        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("ComfyUI VRAM Mode:").size(10.0).color(TEXT_MUTED));
            for (vm, lbl) in [("auto", "Auto"), ("highvram", "High"), ("normalvram", "Normal"), ("lowvram", "Low")] {
                let act = s.vram_mode == vm;
                let btn = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "vram_mode": vm })));
                }
            }
        });

        ui.add_space(4.0);
        let mut free_after = s.auto_free_after_job;
        if ui.checkbox(&mut free_after, "Automatically unload models after every generation job").changed() {
            pending.push(ApiCommand::UpdateHardwareProfile(json!({ "auto_free_after_job": free_after })));
        }
        let mut offload = s.enable_cpu_offload;
        if ui.checkbox(&mut offload, "Prefer supported CPU offloading for tight VRAM workloads").changed() {
            pending.push(ApiCommand::UpdateHardwareProfile(json!({ "enable_cpu_offload": offload })));
        }
        let mut pause_hi = s.pause_queue_on_high_vram;
        if ui.checkbox(&mut pause_hi, "Pause new queued jobs under critical VRAM pressure").changed() {
            pending.push(ApiCommand::UpdateHardwareProfile(json!({ "pause_queue_on_high_vram": pause_hi })));
        }
        let mut seq_load = s.sequential_model_loading;
        if ui.checkbox(&mut seq_load, "Prefer sequential model loading (lower peak VRAM)").changed() {
            pending.push(ApiCommand::UpdateHardwareProfile(json!({ "sequential_model_loading": seq_load })));
        }
        let mut tiled = s.tiled_vae;
        if ui.checkbox(&mut tiled, "Prefer tiled VAE decoding for high-resolution outputs").changed() {
            pending.push(ApiCommand::UpdateHardwareProfile(json!({ "tiled_vae": tiled })));
        }
        let mut mem_attn = s.memory_efficient_attention;
        if ui.checkbox(&mut mem_attn, "Enable memory-efficient attention (SDPA/Flash)").changed() {
            pending.push(ApiCommand::UpdateHardwareProfile(json!({ "memory_efficient_attention": mem_attn })));
        }
        let mut auto_sw = s.auto_switch_profile;
        if ui.checkbox(&mut auto_sw, "Auto-switch performance profile based on workload").changed() {
            pending.push(ApiCommand::UpdateHardwareProfile(json!({ "auto_switch_profile": auto_sw })));
        }
        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("Precision:").size(10.0).color(TEXT_MUTED));
            for (pr, lbl) in [("auto", "Auto"), ("fp16", "FP16"), ("bf16", "BF16"), ("fp8", "FP8")] {
                let act = s.precision_override == pr;
                let btn = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "precision_override": pr })));
                }
            }
            ui.separator();
            ui.label(RichText::new("CPU Threads:").size(10.0).color(TEXT_MUTED));
            for (th, lbl) in [(0usize, "Auto"), (4, "4"), (8, "8"), (16, "16")] {
                let act = s.cpu_worker_threads == th;
                let btn = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "cpu_worker_threads": th })));
                }
            }
        });

        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("Auto-free VRAM threshold:").size(10.0).color(TEXT_MUTED));
            for (lbl, val) in [("Off", 0.0), ("80%", 80.0), ("88%", 88.0), ("92%", 92.0)] {
                let act = (s.auto_free_vram_pct - val).abs() < 0.5;
                let btn = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "auto_free_vram_pct": val })));
                }
            }
            ui.separator();
            ui.label(RichText::new("Idle timeout:").size(10.0).color(TEXT_MUTED));
            for (lbl, val) in [("Off", 0u64), ("60s", 60), ("3m", 180), ("5m", 300)] {
                let act = s.auto_free_idle_sec == val;
                let btn = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "auto_free_idle_sec": val })));
                }
            }
        });
    });

    ui.add_space(7.0);

    // 3. Scheduling & Storage Management
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("Scheduling & Storage Limits").strong().size(11.5).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.small_button("🗑 Clean Temp Cache").clicked() {
                    pending.push(ApiCommand::CleanTempStorage);
                }
            });
        });
        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("Concurrent generation jobs:").size(10.0).color(TEXT_MUTED));
            for c in [1usize, 2] {
                let act = s.max_concurrent_jobs == c;
                let b = egui::Button::new(RichText::new(format!("{c}")).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "max_concurrent_jobs": c })));
                }
            }
            ui.separator();
            ui.label(RichText::new("Reserved System RAM:").size(10.0).color(TEXT_MUTED));
            for g in [4.0_f64, 8.0, 12.0, 16.0] {
                let act = (s.reserved_ram_gb - g).abs() < 0.5;
                let b = egui::Button::new(RichText::new(format!("{g:.0} GB")).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "reserved_ram_gb": g })));
                }
            }
        });
    });

    ui.add_space(7.0);

    // 4. Optional Performance Benchmarks
    let b = &hw.benchmarks;
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("Performance Benchmarks").strong().size(11.5).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if (!b.quick_runs.is_empty() || !b.job_runs.is_empty()) && ui.small_button("Clear").clicked() {
                    pending.push(ApiCommand::ClearHardwareBenchmarks);
                }
                if ui
                    .add_enabled(!b.running, primary_button(if b.running { "Running…" } else { "⚡ Run Benchmark" }))
                    .clicked()
                {
                    pending.push(ApiCommand::RunHardwareBenchmark);
                }
            });
        });
        if b.running {
            ui.add_space(4.0);
            animated_progress_bar(ui, "rm_bench_bar", (b.pct as f32) / 100.0, &b.stage, ACCENT_CYAN);
        } else if let Some(last) = b.quick_runs.first() {
            ui.add_space(4.0);
            ui.horizontal(|ui| {
                ui.label(RichText::new(format!("AI Readiness Score: {}/100", last.score)).strong().size(12.5).color(ACCENT_CYAN));
                badge(ui, &last.rating, ACCENT_GREEN);
            });
            ui.label(
                RichText::new(format!(
                    "CPU {:.0} MB/s  ·  RAM {:.1} GB/s  ·  Disk W/R {:.0}/{:.0} MB/s  ·  Encode ({}) {:.0} fps",
                    last.cpu_hash_mbps, last.ram_bandwidth_gbps, last.storage_write_mbps, last.storage_read_mbps, last.encode_codec, last.encode_fps
                ))
                .monospace()
                .size(9.8)
                .color(TEXT_PRIMARY),
            );
        } else {
            ui.label(RichText::new("Run a quick non-destructive CPU/RAM/storage/encode benchmark.").size(9.8).color(TEXT_MUTED));
        }
    });
}

// ---------------------------------------------------------------------------
// Tab 7: History & Diagnostics (Multi-Range Graph, Stats, Event Log, Sanitized Export)
// ---------------------------------------------------------------------------
pub fn render_diagnostics_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let mon = &hw.monitoring;
    let st = &hw.statistics;

    // 1. Historical Resource Graph
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("Generation Resource History").strong().size(11.8).color(Color32::WHITE));
            if !compact {
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    for rk in ["session", "30d", "7d", "24h", "1h", "15m", "5m", "60s"] {
                        let act = app.rm_graph_range == rk;
                        let b = egui::Button::new(RichText::new(rk).size(9.5))
                            .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                        if ui.add(b).clicked() {
                            app.rm_graph_range = rk.into();
                            pending.push(ApiCommand::RefreshResources { range: rk.into() });
                        }
                    }
                });
            }
        });
        if compact {
            ui.add_space(3.0);
            ui.horizontal_wrapped(|ui| {
                for rk in ["60s", "5m", "15m", "1h", "24h", "7d", "30d", "session"] {
                    let act = app.rm_graph_range == rk;
                    let b = egui::Button::new(RichText::new(rk).size(9.5))
                        .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                    if ui.add(b).clicked() {
                        app.rm_graph_range = rk.into();
                        pending.push(ApiCommand::RefreshResources { range: rk.into() });
                    }
                }
            });
        }
        ui.add_space(4.0);
        let s = &hw.history_window.series;
        let gpu_s = if s.gpu_util.len() >= 2 { &s.gpu_util } else { &hw.history.gpu_util };
        let vram_s = if s.vram_pct.len() >= 2 { &s.vram_pct } else { &hw.history.vram_pct };
        let cpu_s = if s.cpu_util.len() >= 2 { &s.cpu_util } else { &hw.history.cpu_util };
        let ram_s = if s.ram_pct.len() >= 2 { &s.ram_pct } else { &hw.history.ram_pct };
        let gen_jobs: Vec<_> = hw.processes_state.items.iter().filter(|p| p.group == "generation").collect();
        if !gen_jobs.is_empty() {
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new("Inspect Job:").size(9.8).color(TEXT_MUTED));
                for j in gen_jobs.iter().take(4) {
                    let act = app.rm_hist_job_id == j.id;
                    let b = egui::Button::new(RichText::new(truncate_str(&j.name, 22)).size(9.2))
                        .fill(if act { ACCENT_PURPLE } else { BG_ELEVATED });
                    if ui.add(b).clicked() {
                        app.rm_hist_job_id = j.id.clone();
                        pending.push(ApiCommand::RefreshResourcesJob { job_id: j.id.clone() });
                    }
                }
            });
            ui.add_space(3.0);
        }
        paint_multi_graph_ex(
            ui,
            125.0,
            &[
                (gpu_s, ACCENT_CYAN, 100.0),
                (vram_s, ACCENT_PURPLE, 100.0),
                (cpu_s, ACCENT_AMBER, 100.0),
                (ram_s, ACCENT_GREEN, 100.0),
            ],
            mon.graph_smoothing,
        );
    });

    ui.add_space(7.0);

    // 2. Historical Session Statistics
    card_frame_soft().show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.label(RichText::new("Session Statistics").strong().size(11.5).color(Color32::WHITE));
        ui.add_space(4.0);
        let cols = if compact { 2 } else { 4 };
        let col_w = ((ui.available_width() - ((cols as f32 - 1.0) * 12.0)) / cols as f32).max(115.0);
        egui::Grid::new("rm_hist_stats_grid")
            .num_columns(cols)
            .min_col_width(col_w)
            .spacing(Vec2::new(12.0, 6.0))
            .show(ui, |ui| {
                let fmt_p = |v: Option<f64>| v.map(|x| format!("{x:.0}%")).unwrap_or_else(|| "N/A".into());
                mini_stat(ui, "Avg / Peak GPU", &format!("{} / {}", fmt_p(st.avg_gpu_util_pct), fmt_p(st.peak_gpu_util_pct)));
                mini_stat(ui, "Avg / Peak VRAM", &format!("{} / {}", fmt_p(st.avg_vram_pct), fmt_p(st.peak_vram_pct)));
                if compact { ui.end_row(); }
                mini_stat(ui, "Avg / Peak CPU", &format!("{} / {}", fmt_p(st.avg_cpu_util_pct), fmt_p(st.peak_cpu_util_pct)));
                mini_stat(ui, "Peak RAM", &fmt_p(st.peak_ram_pct));
                ui.end_row();

                mini_stat(ui, "Max GPU Temp", &fmt_temp_opt(st.max_gpu_temp_c, &mon.temp_unit));
                mini_stat(ui, "Max CPU Temp", &fmt_temp_opt(st.max_cpu_temp_c, &mon.temp_unit));
                if compact { ui.end_row(); }
                mini_stat(ui, "Throttle / OOM", &format!("{} / {}", st.thermal_throttle_events, st.oom_events));
                mini_stat(ui, "Disconnects / Fails", &format!("{} / {}", st.backend_disconnects, st.failed_generations));
                ui.end_row();
            });
    });

    ui.add_space(7.0);

    // 3. Diagnostic Tools & Privacy-Sanitized Exports
    card_frame_soft().show(ui, |ui| {
        ui.label(RichText::new("Diagnostic Tools & Sanitized Export").strong().size(11.5).color(Color32::WHITE));
        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            if ui.add(primary_button("🩺 Run Full Diagnostics")).clicked() {
                pending.push(ApiCommand::RunDiagnostics);
            }
            if ui.small_button("📄 Export TXT").clicked() {
                pending.push(ApiCommand::ExportDiagnostics { format: "txt".into(), range: app.rm_graph_range.clone() });
            }
            if ui.small_button("{ } Export JSON").clicked() {
                pending.push(ApiCommand::ExportDiagnostics { format: "json".into(), range: app.rm_graph_range.clone() });
            }
            if ui.small_button("📊 Export CSV").clicked() {
                pending.push(ApiCommand::ExportDiagnostics { format: "csv".into(), range: app.rm_graph_range.clone() });
            }
            if ui.small_button("📋 Copy System Specs").clicked() {
                let s = &hw.specs;
                let txt = format!(
                    "GPU: {} ({} · {}) Driver {}\nCPU: {} ({} threads)\nRAM: {}\nPlatform: {}",
                    s.gpu_name,
                    s.gpu_vendor,
                    s.gpu_provider,
                    s.gpu_driver,
                    s.cpu_name,
                    s.cpu_threads,
                    s.ram_total_gb.map(|g| fmt_mem_gb(g, &mon.mem_unit)).unwrap_or_else(|| "Unavailable".into()),
                    s.platform
                );
                ui.ctx().copy_text(txt);
            }
            if ui.small_button("Clear History").clicked() {
                pending.push(ApiCommand::ClearResourceHistory);
            }
        });
        ui.label(
            RichText::new("Exports automatically redact personal home paths, auth tokens, API keys, and prompts.")
                .size(9.2)
                .color(TEXT_MUTED),
        );

        if let Some(rep) = &hw.last_diagnostics {
            ui.add_space(5.0);
            for chk in &rep.checks {
                let col = match chk.status.as_str() {
                    "pass" => ACCENT_GREEN,
                    "warn" => ACCENT_AMBER,
                    _ => ACCENT_RED,
                };
                ui.horizontal_wrapped(|ui| {
                    badge(ui, &chk.status.to_uppercase(), col);
                    ui.label(RichText::new(&chk.name).strong().size(10.0).color(TEXT_PRIMARY));
                    ui.label(RichText::new(truncate_str(&chk.detail, 56)).size(9.5).color(TEXT_MUTED));
                });
            }
        }

        if let Some((fname, content)) = app.rm_export_preview.clone() {
            ui.add_space(6.0);
            ui.horizontal(|ui| {
                ui.label(RichText::new(format!("Sanitized Export Ready: {fname}")).strong().size(10.2).color(ACCENT_CYAN));
                if ui.small_button("📋 Copy Report").clicked() {
                    ui.ctx().copy_text(content.clone());
                }
                if ui.small_button("Dismiss").clicked() {
                    app.rm_export_preview = None;
                }
            });
            let preview: String = content.chars().take(650).collect();
            egui::Frame::new().fill(BG_ROOT).inner_margin(egui::Margin::same(6)).show(ui, |ui| {
                ui.label(RichText::new(preview).monospace().size(9.0).color(TEXT_MUTED));
            });
        }
    });

    ui.add_space(7.0);

    // 4. System Event Log
    card_frame_soft().show(ui, |ui| {
        ui.label(RichText::new(format!("System Event Log ({})", hw.events.len())).strong().size(11.5).color(Color32::WHITE));
        ui.add_space(4.0);
        if hw.events.is_empty() {
            ui.label(RichText::new("No system events logged yet.").size(10.0).color(TEXT_MUTED));
        } else {
            for ev in hw.events.iter().take(25) {
                let col = match ev.level.as_str() {
                    "error" => ACCENT_RED,
                    "warning" => ACCENT_AMBER,
                    "success" => ACCENT_GREEN,
                    _ => ACCENT_CYAN,
                };
                ui.horizontal_wrapped(|ui| {
                    ui.label(RichText::new(format!("[{}]", ev.category)).monospace().size(9.2).color(col));
                    ui.label(RichText::new(&ev.message).size(9.8).color(TEXT_PRIMARY));
                });
            }
        }
    });
}

fn mini_stat(ui: &mut egui::Ui, k: &str, v: &str) {
    ui.vertical(|ui| {
        ui.add(
            egui::Label::new(RichText::new(k).size(9.2).color(TEXT_MUTED))
                .wrap_mode(egui::TextWrapMode::Extend),
        );
        ui.add(
            egui::Label::new(RichText::new(v).strong().monospace().size(10.5).color(TEXT_PRIMARY))
                .wrap_mode(egui::TextWrapMode::Extend),
        );
    });
}
