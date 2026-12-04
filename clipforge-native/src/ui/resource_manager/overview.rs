use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::models::HardwareSnapshot;
use crate::theme::*;
use crate::ui::resource_manager::{
    bar_color, fmt_mem_gb, fmt_temp_opt, paint_multi_graph_ex, progress_bar_slim, series_has_data,
    temp_color, truncate_str,
};
use egui::{Align, Color32, CornerRadius, Frame, Layout, Margin, RichText, Stroke, Vec2};
use serde_json::json;

pub fn render_overview_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let r = &hw.readings;
    let mon = &hw.monitoring;
    let ai = &hw.ai_summary;

    // 1. Six System Summary Cards (GPU, VRAM, CPU, RAM, Storage, Power)
    let cols = if compact { 2 } else { 3 };
    let card_w = ((ui.available_width() - ((cols as f32 - 1.0) * 8.0)) / cols as f32).max(115.0);

    egui::Grid::new("rm_overview_summary_cards")
        .num_columns(cols)
        .spacing(Vec2::new(8.0, 8.0))
        .show(ui, |ui| {
            let order: Vec<usize> = app
                .rm_card_order
                .iter()
                .copied()
                .filter(|id| !mon.hidden_overview_cards.contains(id))
                .collect();
            for (pos, &card_id) in order.iter().enumerate() {
                match card_id {
                    0 => {
                        let (val, col, frac) = match r.gpu_util_pct {
                            Some(p) => (format!("{p:.0}%"), bar_color(p), (p / 100.0) as f32),
                            None => ("Unavailable".into(), TEXT_MUTED, 0.0),
                        };
                        let t_s = fmt_temp_opt(r.gpu_temp_c, &mon.temp_unit);
                        let p_s = r
                            .gpu_power_w
                            .map(|w| format!("{w:.0} W"))
                            .unwrap_or_else(|| "Power N/A".into());
                        summary_card(ui, card_w, "GPU", &val, &format!("{t_s} · {p_s}"), frac, col);
                    }
                    1 => {
                        let (val, sub, col, frac) = match (r.vram_used_gb, r.vram_total_gb, r.vram_pct) {
                            (Some(u), Some(t), Some(p)) => (
                                format!("{} / {}", fmt_mem_gb(u, &mon.mem_unit), fmt_mem_gb(t, &mon.mem_unit)),
                                format!("{} remaining", fmt_mem_gb((t - u).max(0.0), &mon.mem_unit)),
                                bar_color(p),
                                (p / 100.0) as f32,
                            ),
                            (None, Some(t), _) => (
                                "Usage N/A".into(),
                                format!("{} total", fmt_mem_gb(t, &mon.mem_unit)),
                                TEXT_MUTED,
                                0.0,
                            ),
                            _ => ("Unavailable".into(), "No GPU VRAM".into(), TEXT_MUTED, 0.0),
                        };
                        summary_card(ui, card_w, "VRAM", &val, &sub, frac, col);
                    }
                    2 => {
                        let (val, col, frac) = match r.cpu_util_pct {
                            Some(p) => (format!("{p:.0}%"), bar_color(p), (p / 100.0) as f32),
                            None => ("Unavailable".into(), TEXT_MUTED, 0.0),
                        };
                        let clk = r
                            .cpu_clock_mhz
                            .map(|m| format!("{:.2} GHz", m as f64 / 1000.0))
                            .unwrap_or_else(|| format!("{}T", hw.specs.cpu_threads));
                        let ct = fmt_temp_opt(r.cpu_temp_c, &mon.temp_unit);
                        summary_card(ui, card_w, "CPU", &val, &format!("{ct} · {clk}"), frac, col);
                    }
                    3 => {
                        let (val, sub, col, frac) = match (r.ram_used_gb, r.ram_total_gb, r.ram_pct) {
                            (Some(u), Some(t), Some(p)) => (
                                format!("{} / {}", fmt_mem_gb(u, &mon.mem_unit), fmt_mem_gb(t, &mon.mem_unit)),
                                format!("{} available", fmt_mem_gb((t - u).max(0.0), &mon.mem_unit)),
                                bar_color(p),
                                (p / 100.0) as f32,
                            ),
                            _ => ("Unavailable".into(), "System RAM".into(), TEXT_MUTED, 0.0),
                        };
                        summary_card(ui, card_w, "RAM", &val, &sub, frac, col);
                    }
                    4 => {
                        if let Some(d) = r.storage.first() {
                            summary_card(
                                ui,
                                card_w,
                                &format!("STORAGE ({})", d.volume),
                                &format!("{:.0}%", d.pct),
                                &format!("{:.0} GB free of {:.0} GB", d.free_gb, d.total_gb),
                                (d.pct / 100.0) as f32,
                                bar_color(d.pct),
                            );
                        } else {
                            summary_card(ui, card_w, "STORAGE", "Unavailable", "No volume", 0.0, TEXT_MUTED);
                        }
                    }
                    _ => {
                        let tot_p = hw.detailed_hardware.reported_total_power_w.or(r.gpu_power_w);
                        let (val, sub, col, frac) = match tot_p {
                            Some(w) => {
                                let lim = r.gpu_power_limit_w.unwrap_or(450.0).max(100.0);
                                (
                                    format!("{w:.0} W"),
                                    if r.cpu_power_w.is_some() {
                                        "Reported CPU + GPU".to_string()
                                    } else {
                                        "Reported GPU power".to_string()
                                    },
                                    ACCENT_PURPLE,
                                    (w / lim) as f32,
                                )
                            }
                            None => ("Unavailable".to_string(), "No power sensor".to_string(), TEXT_MUTED, 0.0_f32),
                        };
                        summary_card(ui, card_w, "POWER", &val, &sub, frac, col);
                    }
                }
                if (pos + 1) % cols == 0 {
                    ui.end_row();
                }
            }
        });

    ui.add_space(8.0);

    // 2. Live Resource Graph (Selectable Time Range + Toggleable Lines)
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("Live Utilization & Telemetry").strong().size(11.5).color(Color32::WHITE));
            if !compact {
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    for rk in ["session", "1h", "15m", "5m", "60s"] {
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
                for rk in ["60s", "5m", "15m", "1h", "session"] {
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
        let temp_s = if s.gpu_temp.len() >= 2 { &s.gpu_temp } else { &hw.history.gpu_temp };
        let pow_s = if s.gpu_power.len() >= 2 { &s.gpu_power } else { &hw.history.gpu_power };
        let disk_s = &s.disk_read_mbps;
        let net_s = &s.net_down_mbps;
        let cputemp_s = &s.cpu_temp;
        let shared_s = &s.shared_gpu_mb;
        let gen_s = &s.gen_active;

        // Toggleable legend chips with live current values
        ui.horizontal_wrapped(|ui| {
            let gpu_cur = r.gpu_util_pct.map(|v| format!(" {v:.0}%")).unwrap_or_default();
            let vram_cur = r.vram_pct.map(|v| format!(" {v:.0}%")).unwrap_or_default();
            let cpu_cur = r.cpu_util_pct.map(|v| format!(" {v:.0}%")).unwrap_or_default();
            let ram_cur = r.ram_pct.map(|v| format!(" {v:.0}%")).unwrap_or_default();
            let tmp_cur = r.gpu_temp_c.map(|_| format!(" {}", fmt_temp_opt(r.gpu_temp_c, &mon.temp_unit))).unwrap_or_default();
            let pwr_cur = r.gpu_power_w.map(|v| format!(" {v:.0}W")).unwrap_or_default();
            let dsk_cur = r.disk_read_mbps.map(|v| format!(" {v:.0}MB/s")).unwrap_or_default();
            let net_cur = r.net_down_mbps.map(|v| format!(" {v:.1}MB/s")).unwrap_or_default();
            let ctmp_cur = r.cpu_temp_c.map(|_| format!(" {}", fmt_temp_opt(r.cpu_temp_c, &mon.temp_unit))).unwrap_or_default();
            let line_meta: [(usize, String, Color32, bool); 11] = [
                (0, format!("GPU{gpu_cur}"), ACCENT_CYAN, series_has_data(gpu_s)),
                (1, format!("VRAM{vram_cur}"), ACCENT_PURPLE, series_has_data(vram_s)),
                (2, format!("CPU{cpu_cur}"), ACCENT_AMBER, series_has_data(cpu_s)),
                (3, format!("RAM{ram_cur}"), ACCENT_GREEN, series_has_data(ram_s)),
                (4, format!("GPU Temp{tmp_cur}"), ACCENT_RED, series_has_data(temp_s)),
                (5, format!("Power{pwr_cur}"), ACCENT_INDIGO, series_has_data(pow_s)),
                (6, format!("Disk{dsk_cur}"), ACCENT_BLUE, series_has_data(disk_s)),
                (7, format!("Net{net_cur}"), Color32::from_rgb(56, 189, 248), series_has_data(net_s)),
                (8, format!("CPU Temp{ctmp_cur}"), Color32::from_rgb(251, 146, 60), series_has_data(cputemp_s)),
                (9, "Shared VRAM".into(), Color32::from_rgb(232, 121, 249), series_has_data(shared_s)),
                (10, "Gen Active".into(), Color32::from_rgb(250, 204, 21), series_has_data(gen_s)),
            ];
            for (idx, lbl, col, has) in line_meta {
                let on = app.rm_visible_lines[idx];
                let dot = if on && has { "●" } else { "○" };
                let text_col = if on && has { col } else { TEXT_MUTED };
                let b = egui::Button::new(RichText::new(format!("{dot} {lbl}")).size(9.8).color(text_col))
                    .fill(if on { BG_ELEVATED } else { Color32::TRANSPARENT });
                if ui.add(b).clicked() {
                    app.rm_visible_lines[idx] = !app.rm_visible_lines[idx];
                }
            }
        });

        ui.add_space(4.0);
        let mut active_series: Vec<(&[Option<f32>], Color32, f32)> = Vec::new();
        if app.rm_visible_lines[0] { active_series.push((gpu_s, ACCENT_CYAN, 100.0)); }
        if app.rm_visible_lines[1] { active_series.push((vram_s, ACCENT_PURPLE, 100.0)); }
        if app.rm_visible_lines[2] { active_series.push((cpu_s, ACCENT_AMBER, 100.0)); }
        if app.rm_visible_lines[3] { active_series.push((ram_s, ACCENT_GREEN, 100.0)); }
        if app.rm_visible_lines[4] { active_series.push((temp_s, ACCENT_RED, 100.0)); }
        if app.rm_visible_lines[5] {
            let pmax = r.gpu_power_limit_w.unwrap_or(450.0) as f32;
            active_series.push((pow_s, ACCENT_INDIGO, pmax));
        }
        if app.rm_visible_lines[6] {
            let dmax = disk_s.iter().filter_map(|v| *v).fold(100.0_f32, f32::max);
            active_series.push((disk_s, ACCENT_BLUE, dmax));
        }
        if app.rm_visible_lines[7] {
            let nmax = net_s.iter().filter_map(|v| *v).fold(25.0_f32, f32::max);
            active_series.push((net_s, Color32::from_rgb(56, 189, 248), nmax));
        }
        if app.rm_visible_lines[8] {
            active_series.push((cputemp_s, Color32::from_rgb(251, 146, 60), 100.0));
        }
        if app.rm_visible_lines[9] {
            let smax = shared_s.iter().filter_map(|v| *v).fold(4096.0_f32, f32::max);
            active_series.push((shared_s, Color32::from_rgb(232, 121, 249), smax));
        }
        if app.rm_visible_lines[10] {
            active_series.push((gen_s, Color32::from_rgb(250, 204, 21), 100.0));
        }
        paint_multi_graph_ex(ui, if compact { 100.0 } else { 145.0 }, &active_series, mon.graph_smoothing);
    });

    ui.add_space(8.0);

    // 3. AI Generation Summary + System Health Warnings
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("AI Generation Summary").strong().size(11.5).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                badge(
                    ui,
                    if ai.comfyui_online { "ComfyUI Online" } else { "ComfyUI Offline" },
                    if ai.comfyui_online { ACCENT_GREEN } else { TEXT_MUTED },
                );
            });
        });
        ui.add_space(4.0);
        let ai_cols = if compact { 2 } else { 4 };
        let ai_col_w = ((ui.available_width() - ((ai_cols as f32 - 1.0) * 12.0)) / ai_cols as f32).max(115.0);
        egui::Grid::new("rm_ai_summary_grid")
            .num_columns(ai_cols)
            .min_col_width(ai_col_w)
            .spacing(Vec2::new(12.0, 6.0))
            .show(ui, |ui| {
                kv_mini(ui, "Loaded Models", &format!("{}", ai.loaded_models), ACCENT_CYAN);
                kv_mini(
                    ui,
                    "Jobs",
                    &format!("{} active · {} queued", ai.active_jobs, ai.queued_jobs),
                    if ai.active_jobs > 0 { ACCENT_GREEN } else { TEXT_PRIMARY },
                );
                if compact { ui.end_row(); }
                kv_mini(ui, "Backend", &ai.active_backend, ACCENT_BLUE);
                kv_mini(ui, "Profile", &ai.profile, ACCENT_PURPLE);
                ui.end_row();

                kv_mini(ui, "Selected GPU", &truncate_str(&ai.selected_gpu, 24), TEXT_PRIMARY);
                kv_mini(
                    ui,
                    "Model Memory",
                    &fmt_mem_gb(ai.total_model_vram_gb, &mon.mem_unit),
                    ACCENT_PURPLE,
                );
                if compact { ui.end_row(); }
                kv_mini(
                    ui,
                    "Available VRAM",
                    &ai.available_gen_vram_gb
                        .map(|g| fmt_mem_gb(g, &mon.mem_unit))
                        .unwrap_or_else(|| "Unavailable".into()),
                    ACCENT_GREEN,
                );
                kv_mini(
                    ui,
                    "Last Speed",
                    ai.last_gen_speed.as_deref().unwrap_or("No jobs yet"),
                    TEXT_MUTED,
                );
                ui.end_row();
            });
    });

    // 4. Health & Warnings
    if !hw.health.warnings.is_empty() {
        ui.add_space(7.0);
        for w in &hw.health.warnings {
            let col = match w.severity.as_str() {
                "critical" => ACCENT_RED,
                "warning" => ACCENT_AMBER,
                _ => ACCENT_BLUE,
            };
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(col.r(), col.g(), col.b(), 24))
                .stroke(Stroke::new(1.0_f32, Color32::from_rgba_unmultiplied(col.r(), col.g(), col.b(), 120)))
                .corner_radius(CornerRadius::same(8))
                .inner_margin(Margin::symmetric(10, 7))
                .show(ui, |ui| {
                    ui.vertical(|ui| {
                        ui.horizontal_wrapped(|ui| {
                            ui.label(RichText::new(format!("⚠ {}", w.title)).strong().size(11.0).color(col));
                            if !w.action_label.is_empty() {
                                if ui.small_button(&w.action_label).clicked() {
                                    match w.action_id.as_str() {
                                        "unload_inactive" => pending.push(ApiCommand::UnloadInactiveModels),
                                        "switch_eco" => pending.push(ApiCommand::UpdateHardwareProfile(json!({ "profile": "eco_quiet" }))),
                                        "clean_temp" => pending.push(ApiCommand::CleanTempStorage),
                                        "open_compat" => app.hardware_tab = 4,
                                        "open_processes" => app.hardware_tab = 3,
                                        _ => {}
                                    }
                                }
                            }
                        });
                        ui.label(RichText::new(&w.detail).size(10.2).color(TEXT_PRIMARY));
                    });
                });
            ui.add_space(4.0);
        }
    }

    // 5. Quick Actions Bar
    ui.add_space(7.0);
    card_frame_soft().show(ui, |ui| {
        ui.label(RichText::new("Quick Actions").strong().size(11.0).color(Color32::WHITE));
        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            if ui.button("🧹 Unload Inactive Models").clicked() {
                pending.push(ApiCommand::UnloadInactiveModels);
            }
            if ui.button("♻ Release Backend Cache").clicked() {
                pending.push(ApiCommand::FreeHardwareMemory);
            }
            if ui.button("📋 Processes").clicked() {
                app.hardware_tab = 3;
            }
            if ui.button("✓ Compatibility").clicked() {
                app.hardware_tab = 4;
            }
            if ui.button("⚙ Profiles").clicked() {
                app.hardware_tab = 5;
            }
            if ui.button("🩺 Run Diagnostics").clicked() {
                app.hardware_tab = 6;
                pending.push(ApiCommand::RunDiagnostics);
            }
            let p_lbl = if mon.paused { "▶ Resume Monitoring" } else { "⏸ Pause Monitoring" };
            if ui.button(p_lbl).clicked() {
                pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "paused": !mon.paused })));
            }
        });
    });

    // Subtle GPU temp color anchor so helper stays used
    let _ = temp_color(r.gpu_temp_c);
}

fn summary_card(
    ui: &mut egui::Ui,
    width: f32,
    label: &str,
    value: &str,
    sub: &str,
    frac: f32,
    accent: Color32,
) {
    Frame::new()
        .fill(BG_CARD)
        .stroke(Stroke::new(1.0_f32, BORDER_SUBTLE))
        .corner_radius(CornerRadius::same(9))
        .inner_margin(Margin::symmetric(10, 8))
        .show(ui, |ui| {
            // Explicit vertical layout required inside egui::Grid cells (which default to left-to-right)!
            ui.vertical(|ui| {
                ui.set_width((width - 22.0).max(105.0));
                ui.label(RichText::new(label).size(9.2).strong().color(TEXT_MUTED));
                ui.add_space(1.0);
                ui.label(RichText::new(value).strong().monospace().size(14.5).color(accent));
                ui.label(RichText::new(truncate_str(sub, 28)).size(9.5).color(TEXT_MUTED));
                ui.add_space(4.0);
                progress_bar_slim(ui, frac, accent);
            });
        });
}

fn kv_mini(ui: &mut egui::Ui, k: &str, v: &str, col: Color32) {
    ui.vertical(|ui| {
        ui.add(
            egui::Label::new(RichText::new(k).size(9.2).color(TEXT_MUTED))
                .wrap_mode(egui::TextWrapMode::Extend),
        );
        ui.add(
            egui::Label::new(RichText::new(v).strong().monospace().size(10.8).color(col))
                .wrap_mode(egui::TextWrapMode::Extend),
        );
    });
}
