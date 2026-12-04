use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::models::HardwareSnapshot;
use crate::theme::*;
use crate::ui::resource_manager::{fmt_mem_gb, fmt_mem_mb_opt, progress_bar_slim, truncate_str};
use egui::{Color32, RichText, Stroke};
use serde_json::json;

// ---------------------------------------------------------------------------
// Tab 3: AI Models Residency & Memory Attribution
// ---------------------------------------------------------------------------
pub fn render_models_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    _compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let ms = &hw.models_state;
    let mon = &hw.monitoring;

    // Header Summary Card
    card_frame_soft().show(ui, |ui| {
        ui.label(RichText::new("Loaded & Attributed AI Models").strong().size(12.0).color(Color32::WHITE));
        ui.label(
            RichText::new(format!(
                "{} resident  ·  {} installed  ·  Attributed: {}  ·  Other GPU allocations: {}",
                ms.loaded_count,
                ms.installed_count,
                fmt_mem_gb(ms.attributed_model_vram_mb / 1024.0, &mon.mem_unit),
                fmt_mem_mb_opt(ms.other_allocations_mb, &mon.mem_unit),
            ))
            .size(10.0)
            .color(TEXT_MUTED),
        );
        ui.add_space(5.0);
        ui.horizontal_wrapped(|ui| {
            if ui
                .button("🧹 Unload All Inactive")
                .on_hover_text("Safely clears cached/inactive models; active Generating models are protected.")
                .clicked()
            {
                pending.push(ApiCommand::UnloadInactiveModels);
            }
            if ui.button("📚 Model Library").clicked() {
                app.show_models_modal = true;
            }
        });
        if !ms.selective_unload_note.is_empty() {
            ui.add_space(4.0);
            ui.label(RichText::new(&ms.selective_unload_note).size(9.4).color(TEXT_MUTED));
        }
    });

    ui.add_space(6.0);
    // Filter, Search & Sort Bar
    ui.horizontal_wrapped(|ui| {
        for (k, lbl) in [
            ("all", "All Models"),
            ("loaded", "Resident Only"),
            ("installed", "Installed"),
        ] {
            let act = app.rm_model_filter == k;
            let b = egui::Button::new(RichText::new(lbl).size(10.0))
                .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
            if ui.add(b).clicked() {
                app.rm_model_filter = k.into();
            }
        }
        ui.separator();
        ui.add(
            egui::TextEdit::singleline(&mut app.rm_model_search)
                .desired_width(130.0)
                .hint_text("Search models…"),
        );
        ui.label(RichText::new("Sort:").size(9.8).color(TEXT_MUTED));
        for (sk, slbl) in [("memory", "Memory ↓"), ("name", "Name"), ("status", "Status")] {
            let act = app.rm_model_sort == sk;
            let b = egui::Button::new(RichText::new(slbl).size(9.5))
                .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
            if ui.add(b).clicked() {
                app.rm_model_sort = sk.into();
            }
        }
    });
    ui.add_space(6.0);

    let q = app.rm_model_search.trim().to_lowercase();
    let mut filtered: Vec<_> = ms
        .items
        .iter()
        .filter(|m| match app.rm_model_filter.as_str() {
            "loaded" => m.status != "Unloaded",
            "installed" => m.installed,
            _ => true,
        })
        .filter(|m| {
            q.is_empty()
                || m.name.to_lowercase().contains(&q)
                || m.category.to_lowercase().contains(&q)
                || m.architecture.to_lowercase().contains(&q)
        })
        .collect();

    match app.rm_model_sort.as_str() {
        "name" => filtered.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase())),
        "status" => filtered.sort_by(|a, b| a.status.cmp(&b.status).then_with(|| a.name.cmp(&b.name))),
        _ => filtered.sort_by(|a, b| {
            let ma = a.vram_mb.or(a.ram_mb).unwrap_or(0.0);
            let mb = b.vram_mb.or(b.ram_mb).unwrap_or(0.0);
            mb.partial_cmp(&ma).unwrap_or(std::cmp::Ordering::Equal)
        }),
    }

    if filtered.is_empty() {
        card_frame_soft().show(ui, |ui| {
            ui.label(RichText::new("No models match this filter.").size(10.5).color(TEXT_MUTED));
        });
        return;
    }

    for m in filtered {
        let st_col = match m.status.as_str() {
            "Generating" => ACCENT_CYAN,
            "Loaded" => ACCENT_GREEN,
            "Cached" => ACCENT_BLUE,
            "Inactive" => ACCENT_AMBER,
            "Offloaded" => ACCENT_PURPLE,
            "Failed" => ACCENT_RED,
            _ => TEXT_MUTED,
        };
        card_frame_soft().show(ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new(truncate_str(&m.name, 38)).strong().size(11.5).color(Color32::WHITE));
                badge(ui, &m.status, st_col);
                badge(ui, &m.category, BG_ELEVATED);
                if m.protected_active {
                    badge(ui, "🔒 Active Protected", ACCENT_CYAN);
                }
                if m.pinned {
                    badge(ui, "📌 Pinned", ACCENT_PURPLE);
                }
                let v_txt = match (m.vram_mb, m.ram_mb) {
                    (Some(mb), _) => format!(
                        "VRAM {} ({})",
                        fmt_mem_gb(mb / 1024.0, &mon.mem_unit),
                        if m.memory_source == "measured" { "Measured" } else { "Est." }
                    ),
                    (None, Some(rmb)) => format!(
                        "RAM {} ({})",
                        fmt_mem_gb(rmb / 1024.0, &mon.mem_unit),
                        if m.memory_source == "measured" { "Measured" } else { "Est." }
                    ),
                    (None, None) => "Unloaded".into(),
                };
                ui.label(RichText::new(v_txt).strong().monospace().size(10.2).color(st_col));
            });

            let sz_txt = m
                .file_size_gb
                .map(|g| fmt_mem_gb(g, &mon.mem_unit))
                .unwrap_or_else(|| "N/A".into());
            let mut details = vec![
                format!("Arch: {}", if m.architecture.is_empty() { "Standard" } else { &m.architecture }),
                format!("Quant/Prec: {} / {}", m.quantization, m.precision),
                format!("Size: {sz_txt}"),
                format!("Source: {}", m.source),
            ];
            if !m.host_gpu.is_empty() {
                details.push(format!("Host: {}", truncate_str(&m.host_gpu, 22)));
            }
            if m.cpu_offloaded {
                details.push("CPU Offload: On".into());
            }
            ui.label(RichText::new(details.join("  ·  ")).size(9.6).color(TEXT_MUTED));

            ui.add_space(4.0);
            ui.horizontal_wrapped(|ui| {
                let pin_lbl = if m.pinned { "Unpin" } else { "📌 Pin" };
                if ui.small_button(pin_lbl).clicked() {
                    pending.push(ApiCommand::PinModel {
                        model_id: m.id.clone(),
                        pinned: !m.pinned,
                    });
                }
                if !m.file_path.is_empty() && m.installed {
                    if ui.small_button("📂 Location").clicked() {
                        pending.push(ApiCommand::OpenDownloadFolder(m.file_path.clone()));
                    }
                }
                if !m.alternatives.is_empty() {
                    if ui.small_button("⚖ Check Lighter Alt").clicked() {
                        let alt = m.alternatives[0].clone();
                        app.rm_compat_model_id = alt.clone();
                        app.rm_compat_eval = None;
                        app.hardware_tab = 4;
                        pending.push(ApiCommand::CheckModelCompat(json!({
                            "model_id": alt,
                            "resolution": app.rm_compat_res,
                            "batch_size": app.rm_compat_batch,
                            "num_frames": app.rm_compat_frames,
                            "enable_offload": app.rm_compat_offload,
                        })));
                    }
                }
                if ui.small_button("✓ Check Compat").clicked() {
                    app.rm_compat_model_id = m.id.clone();
                    app.rm_compat_eval = None;
                    app.hardware_tab = 4;
                    pending.push(ApiCommand::CheckModelCompat(json!({
                        "model_id": m.id,
                        "resolution": app.rm_compat_res,
                        "batch_size": app.rm_compat_batch,
                        "num_frames": app.rm_compat_frames,
                        "enable_offload": app.rm_compat_offload,
                    })));
                }
            });
        });
        ui.add_space(5.0);
    }
}

// ---------------------------------------------------------------------------
// Tab 4: Processes (Generation Jobs, Downloads & ClipForge Backend Services)
// ---------------------------------------------------------------------------
pub fn render_processes_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    _compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let ps = &hw.processes_state;
    let mon = &hw.monitoring;

    // Header summary + filter bar
    card_frame_soft().show(ui, |ui| {
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("ClipForge Processes & Tasks").strong().size(12.0).color(Color32::WHITE));
            badge(ui, &format!("{} active", ps.active_jobs), if ps.active_jobs > 0 { ACCENT_CYAN } else { TEXT_MUTED });
            badge(ui, &format!("{} queued", ps.queued_jobs), if ps.queued_jobs > 0 { ACCENT_AMBER } else { TEXT_MUTED });
            if ps.active_downloads > 0 {
                badge(ui, &format!("{} downloading", ps.active_downloads), ACCENT_BLUE);
            }
            if ps.queue_paused {
                badge(ui, "⏸ Queue Paused", ACCENT_AMBER);
            }
            let q_btn_lbl = if ps.queue_paused { "▶ Resume Queue" } else { "⏸ Pause Queue" };
            if ui.small_button(q_btn_lbl).clicked() {
                pending.push(ApiCommand::ManageQueue(
                    if ps.queue_paused { "resume".into() } else { "pause".into() },
                ));
            }
        });
        if ps.queue_paused {
            if let Some(reason) = &ps.queue_pause_reason {
                ui.add_space(3.0);
                ui.label(RichText::new(format!("⚠ {reason}")).size(9.8).color(ACCENT_AMBER));
            }
        }
        ui.add_space(5.0);
        ui.horizontal_wrapped(|ui| {
            for (k, lbl) in [
                ("all", "All"),
                ("generation", "Generations"),
                ("download", "Downloads"),
                ("service", "Services"),
            ] {
                let act = app.rm_proc_filter == k;
                let b = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    app.rm_proc_filter = k.into();
                }
            }
            ui.separator();
            ui.add(
                egui::TextEdit::singleline(&mut app.rm_proc_search)
                    .desired_width(120.0)
                    .hint_text("Search tasks…"),
            );
            ui.label(RichText::new("Sort:").size(9.5).color(TEXT_MUTED));
            for (sk, slbl) in [("status", "Status"), ("memory", "Memory ↓"), ("elapsed", "Elapsed"), ("name", "Name")] {
                let act = app.rm_proc_sort == sk;
                let b = egui::Button::new(RichText::new(slbl).size(9.2))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    app.rm_proc_sort = sk.into();
                }
            }
        });
    });

    // Confirmation banner if user clicked Force Stop on a ClipForge-managed service
    if let Some((pid_key, disp_name)) = app.rm_confirm_stop.clone() {
        ui.add_space(5.0);
        egui::Frame::new()
            .fill(Color32::from_rgba_unmultiplied(239, 68, 68, 28))
            .stroke(Stroke::new(1.0_f32, ACCENT_RED))
            .corner_radius(egui::CornerRadius::same(8))
            .inner_margin(egui::Margin::symmetric(10, 7))
            .show(ui, |ui| {
                ui.horizontal_wrapped(|ui| {
                    ui.label(
                        RichText::new(format!("⚠ Force-stop ClipForge-managed process '{disp_name}'? Active jobs will abort."))
                            .strong()
                            .size(10.5)
                            .color(ACCENT_RED),
                    );
                    if ui.add(danger_button("Confirm Force Stop")).clicked() {
                        pending.push(ApiCommand::ProcessAction {
                            proc_id: pid_key,
                            action: "force_stop".into(),
                            confirmed: true,
                        });
                        app.rm_confirm_stop = None;
                    }
                    if ui.button("Cancel").clicked() {
                        app.rm_confirm_stop = None;
                    }
                });
            });
    }

    ui.add_space(6.0);
    let pq = app.rm_proc_search.trim().to_lowercase();
    let mut filtered: Vec<_> = ps
        .items
        .iter()
        .filter(|p| app.rm_proc_filter == "all" || p.group == app.rm_proc_filter)
        .filter(|p| {
            pq.is_empty()
                || p.name.to_lowercase().contains(&pq)
                || p.category.to_lowercase().contains(&pq)
                || p.backend.to_lowercase().contains(&pq)
                || p.status.to_lowercase().contains(&pq)
        })
        .collect();

    match app.rm_proc_sort.as_str() {
        "memory" => filtered.sort_by(|a, b| {
            let ma = a.vram_mb.unwrap_or(0.0) + a.ram_mb.unwrap_or(0.0);
            let mb = b.vram_mb.unwrap_or(0.0) + b.ram_mb.unwrap_or(0.0);
            mb.partial_cmp(&ma).unwrap_or(std::cmp::Ordering::Equal)
        }),
        "elapsed" => filtered.sort_by(|a, b| {
            b.elapsed_sec.unwrap_or(0.0).partial_cmp(&a.elapsed_sec.unwrap_or(0.0)).unwrap_or(std::cmp::Ordering::Equal)
        }),
        "name" => filtered.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase())),
        _ => {}
    }

    if filtered.is_empty() {
        card_frame_soft().show(ui, |ui| {
            ui.label(RichText::new("No processes in this category.").size(10.5).color(TEXT_MUTED));
        });
        return;
    }

    for p in filtered {
        let st_col = match p.status.as_str() {
            "Running" | "Downloading" => ACCENT_CYAN,
            "Queued" | "Paused" => ACCENT_AMBER,
            "Completed" => ACCENT_GREEN,
            "Failed" | "Canceled" => ACCENT_RED,
            _ => TEXT_MUTED,
        };
        card_frame_soft().show(ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new(truncate_str(&p.name, 40)).strong().size(11.2).color(Color32::WHITE));
                badge(ui, &p.status, st_col);
                badge(ui, &p.category, BG_ELEVATED);
                if p.priority == "high" {
                    badge(ui, "High Priority", ACCENT_AMBER);
                } else if p.priority == "low" {
                    badge(ui, "Low Priority", TEXT_MUTED);
                }
                if let (Some(st_n), Some(st_tot)) = (p.step, p.total_steps) {
                    let spd = p.it_per_sec.map(|v| format!(" · {v:.2} it/s")).unwrap_or_default();
                    badge(ui, &format!("Step {st_n}/{st_tot}{spd}"), ACCENT_CYAN);
                }
                if let Some(pid) = p.pid {
                    ui.label(RichText::new(format!("PID {pid}")).monospace().size(9.5).color(TEXT_MUTED));
                }
            });
            ui.add_space(3.0);
            ui.horizontal_wrapped(|ui| {
                if p.can_cancel && ui.small_button("✕ Cancel").clicked() {
                    pending.push(ApiCommand::ProcessAction {
                        proc_id: p.id.clone(),
                        action: "cancel".into(),
                        confirmed: true,
                    });
                }
                if p.can_restart && ui.small_button("↻ Restart").clicked() {
                    pending.push(ApiCommand::ProcessAction {
                        proc_id: p.id.clone(),
                        action: "restart".into(),
                        confirmed: true,
                    });
                }
                if p.can_reorder {
                    if ui.small_button("▲").on_hover_text("Move up in queue").clicked() {
                        pending.push(ApiCommand::ProcessAction {
                            proc_id: p.id.clone(),
                            action: "move_up".into(),
                            confirmed: true,
                        });
                    }
                    if ui.small_button("▼").on_hover_text("Move down in queue").clicked() {
                        pending.push(ApiCommand::ProcessAction {
                            proc_id: p.id.clone(),
                            action: "move_down".into(),
                            confirmed: true,
                        });
                    }
                    let next_prio = if p.priority == "high" { "priority_normal" } else { "priority_high" };
                    let p_lbl = if p.priority == "high" { "Normal Prio" } else { "⬆ High Prio" };
                    if ui.small_button(p_lbl).clicked() {
                        pending.push(ApiCommand::ProcessAction {
                            proc_id: p.id.clone(),
                            action: next_prio.into(),
                            confirmed: true,
                        });
                    }
                }
                if p.can_pause && ui.small_button("⏸ Pause").clicked() {
                    pending.push(ApiCommand::ProcessAction {
                        proc_id: p.id.clone(),
                        action: "pause".into(),
                        confirmed: true,
                    });
                }
                if p.can_resume && ui.small_button("▶ Resume").clicked() {
                    pending.push(ApiCommand::ProcessAction {
                        proc_id: p.id.clone(),
                        action: "resume".into(),
                        confirmed: true,
                    });
                }
                if p.can_force_stop && ui.small_button("⛔ Force Stop").clicked() {
                    app.rm_confirm_stop = Some((p.id.clone(), p.name.clone()));
                }
                if !p.logs.is_empty() {
                    let open = app.rm_expanded_proc_logs.contains(&p.id);
                    if ui.small_button(if open { "📜 Hide Logs" } else { "📜 Logs" }).clicked() {
                        if open {
                            app.rm_expanded_proc_logs.remove(&p.id);
                        } else {
                            app.rm_expanded_proc_logs.insert(p.id.clone());
                        }
                    }
                }
                if ui.small_button("📋 Copy").clicked() {
                    let txt = format!(
                        "{} | {} | Status: {} | Backend: {} | Stage: {}",
                        p.name, p.id, p.status, p.backend, p.stage
                    );
                    ui.ctx().copy_text(txt);
                }
            });

            let gpu_s = p.gpu_pct.map(|v| format!("{v:.0}%")).unwrap_or_else(|| "—".into());
            let vram_s = fmt_mem_mb_opt(p.vram_mb, &mon.mem_unit);
            let ram_s = fmt_mem_mb_opt(p.ram_mb, &mon.mem_unit);
            let elapsed_s = p.elapsed_sec.map(|s| format!("{s:.0}s")).unwrap_or_else(|| "—".into());
            let eta_s = p.eta_sec.map(|s| format!("ETA {s:.0}s")).unwrap_or_else(|| "".into());
            ui.label(
                RichText::new(format!(
                    "Backend: {}  ·  GPU: {gpu_s}  ·  VRAM: {vram_s}  ·  RAM: {ram_s}  ·  Elapsed: {elapsed_s} {eta_s}",
                    p.backend
                ))
                .monospace()
                .size(9.5)
                .color(TEXT_MUTED),
            );
            if !p.stage.is_empty() {
                ui.label(RichText::new(truncate_str(&p.stage, 78)).size(9.8).color(TEXT_PRIMARY));
            }
            if let Some(pct) = p.progress_pct {
                if p.status == "Running" || p.status == "Downloading" || pct > 0.0 {
                    ui.add_space(3.0);
                    progress_bar_slim(ui, (pct / 100.0) as f32, st_col);
                }
            }
            if let Some(err) = &p.error {
                ui.label(RichText::new(format!("⚠ {err}")).size(9.8).color(ACCENT_RED));
            }
            if app.rm_expanded_proc_logs.contains(&p.id) && !p.logs.is_empty() {
                ui.add_space(3.0);
                egui::Frame::new()
                    .fill(BG_ROOT)
                    .corner_radius(egui::CornerRadius::same(6))
                    .inner_margin(egui::Margin::symmetric(8, 5))
                    .show(ui, |ui| {
                        for ln in p.logs.iter().rev().take(8).rev() {
                            ui.label(RichText::new(ln).monospace().size(9.0).color(TEXT_MUTED));
                        }
                    });
            }
        });
        ui.add_space(5.0);
    }
}
