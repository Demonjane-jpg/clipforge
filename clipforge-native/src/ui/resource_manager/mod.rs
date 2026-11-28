pub mod compat_perf_diag;
pub mod hardware_tab;
pub mod models_procs;
pub mod overview;

use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::theme::*;
use egui::{Align, Color32, CornerRadius, Frame, Layout, Margin, Pos2, RichText, Sense, Shape, Stroke, Vec2};
use serde_json::json;

pub fn bar_color(pct: f64) -> Color32 {
    if pct >= 90.0 {
        ACCENT_RED
    } else if pct >= 75.0 {
        ACCENT_AMBER
    } else if pct >= 45.0 {
        ACCENT_CYAN
    } else {
        ACCENT_GREEN
    }
}

pub fn temp_color(temp_c: Option<f64>) -> Color32 {
    match temp_c {
        Some(t) if t >= 85.0 => ACCENT_RED,
        Some(t) if t >= 74.0 => ACCENT_AMBER,
        Some(_) => ACCENT_GREEN,
        None => TEXT_MUTED,
    }
}

pub fn vendor_color(vendor: &str) -> Color32 {
    match vendor {
        "NVIDIA" => ACCENT_GREEN,
        "AMD" => ACCENT_RED,
        "Intel" => ACCENT_BLUE,
        "Apple" => ACCENT_PURPLE,
        _ => ACCENT_CYAN,
    }
}

pub fn fmt_temp_opt(temp_c: Option<f64>, unit: &str) -> String {
    match temp_c {
        Some(c) if unit == "F" => format!("{:.0}°F", c * 9.0 / 5.0 + 32.0),
        Some(c) => format!("{c:.0}°C"),
        None => "Unavailable".into(),
    }
}

pub fn fmt_mem_gb(gb: f64, unit: &str) -> String {
    match unit {
        "MB" => format!("{:.0} MB", gb * 1024.0),
        "GiB" => format!("{:.1} GiB", gb),
        _ => format!("{:.1} GB", gb),
    }
}

pub fn fmt_mem_mb_opt(mb: Option<f64>, unit: &str) -> String {
    match mb {
        Some(m) => fmt_mem_gb(m / 1024.0, unit),
        None => "Unavailable".into(),
    }
}

pub fn truncate_str(s: &str, max_chars: usize) -> String {
    let mut chars = s.chars();
    let collected: String = chars.by_ref().take(max_chars).collect();
    if chars.next().is_some() {
        format!("{collected}…")
    } else {
        collected
    }
}

pub fn series_has_data(vals: &[Option<f32>]) -> bool {
    vals.iter().any(|v| v.is_some())
}

/// Multi-series sparkline chart that cleanly skips None gaps (never fabricates 0% lines).
pub fn paint_multi_graph(
    ui: &mut egui::Ui,
    height: f32,
    series: &[(&[Option<f32>], Color32, f32)], // (values, color, max_scale)
) {
    let w = ui.available_width().max(180.0);
    let (rect, _) = ui.allocate_exact_size(Vec2::new(w, height), Sense::hover());
    let p = ui.painter_at(rect);
    p.rect_filled(rect, 7.0, BG_ROOT);
    p.rect_stroke(rect, 7.0, Stroke::new(1.0_f32, BORDER_SUBTLE), egui::StrokeKind::Inside);

    for frac in [0.25_f32, 0.5, 0.75] {
        let y = rect.bottom() - rect.height() * frac;
        p.line_segment(
            [Pos2::new(rect.left() + 2.0, y), Pos2::new(rect.right() - 2.0, y)],
            Stroke::new(0.6_f32, Color32::from_rgba_unmultiplied(70, 84, 112, 70)),
        );
    }

    let inner = rect.shrink2(Vec2::new(6.0, 6.0));
    let mut any_line = false;
    for (vals, col, max_val) in series {
        if vals.is_empty() {
            continue;
        }
        let denom = max_val.max(1.0);
        if vals.len() == 1 {
            if let Some(v) = vals[0] {
                let y = inner.bottom() - (v.clamp(0.0, denom) / denom) * inner.height();
                p.circle_filled(Pos2::new(inner.right() - 2.0, y), 2.5, *col);
                any_line = true;
            }
            continue;
        }
        let n = vals.len();
        let mut seg: Vec<Pos2> = Vec::new();
        for (i, opt_v) in vals.iter().enumerate() {
            if let Some(v) = opt_v {
                let x = inner.left() + (i as f32 / (n - 1).max(1) as f32) * inner.width();
                let y = inner.bottom() - (v.clamp(0.0, denom) / denom) * inner.height();
                seg.push(Pos2::new(x, y));
            } else {
                if seg.len() >= 2 {
                    p.add(Shape::line(std::mem::take(&mut seg), Stroke::new(1.8_f32, *col)));
                    any_line = true;
                } else {
                    seg.clear();
                }
            }
        }
        if seg.len() >= 2 {
            p.add(Shape::line(seg, Stroke::new(1.8_f32, *col)));
            any_line = true;
        } else if seg.len() == 1 {
            p.circle_filled(seg[0], 2.5, *col);
            any_line = true;
        }
    }

    if !any_line {
        p.text(
            rect.center(),
            egui::Align2::CENTER_CENTER,
            "Collecting telemetry samples…",
            egui::FontId::proportional(11.0),
            TEXT_MUTED,
        );
    }
}

pub fn progress_bar_slim(ui: &mut egui::Ui, frac: f32, col: Color32) {
    let (r, _) = ui.allocate_exact_size(Vec2::new(ui.available_width().max(40.0), 5.0), Sense::hover());
    let p = ui.painter_at(r);
    p.rect_filled(r, 2.5, BG_ROOT);
    let f = frac.clamp(0.0, 1.0);
    if f > 0.005 {
        p.rect_filled(
            egui::Rect::from_min_size(r.min, Vec2::new(r.width() * f, r.height())),
            2.5,
            col,
        );
    }
}

const TAB_LABELS: [&str; 7] = [
    "Overview",
    "Hardware",
    "AI Models",
    "Processes",
    "Compatibility",
    "Performance",
    "History & Diagnostics",
];

/// Renders the full 7-tab Resource Manager shell (Header + Settings Drawer + Nav + Active Tab + Footer).
pub fn render_resource_manager_contents(app: &mut ClipForgeApp, ui: &mut egui::Ui, is_docked: bool) {
    let hw = app.hardware.clone();
    let mon = &hw.monitoring;
    let mut pending: Vec<ApiCommand> = Vec::new();

    // 1. Header Bar
    ui.horizontal(|ui| {
        ui.vertical(|ui| {
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new("Resource Manager")
                        .strong()
                        .size(14.5)
                        .color(Color32::WHITE),
                );
                let (h_lbl, h_col) = match hw.health.level.as_str() {
                    "critical" => (
                        if hw.health.status.is_empty() { "Critical pressure" } else { &hw.health.status },
                        ACCENT_RED,
                    ),
                    "warning" => (
                        if hw.health.status.is_empty() { "Elevated usage" } else { &hw.health.status },
                        ACCENT_AMBER,
                    ),
                    "paused" => ("Monitoring paused", TEXT_MUTED),
                    _ => (
                        if hw.health.status.is_empty() { "System operational" } else { &hw.health.status },
                        ACCENT_GREEN,
                    ),
                };
                badge(ui, h_lbl, h_col);
                if !is_docked {
                    let ref_lbl = if mon.paused {
                        "Paused".to_string()
                    } else if mon.refresh_ms < 1000 {
                        format!("Refresh: {}ms", mon.refresh_ms)
                    } else {
                        format!("Refresh: {}s", mon.refresh_ms / 1000)
                    };
                    ui.label(RichText::new(ref_lbl).monospace().size(10.0).color(TEXT_MUTED));
                }
            });
            if !is_docked {
                ui.label(
                    RichText::new("System & AI monitoring")
                        .size(10.0)
                        .color(TEXT_MUTED),
                );
            }
        });

        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            if ui.small_button("✕").on_hover_text("Close Resource Manager").clicked() {
                app.show_hardware_popover = false;
            }
            let gear_btn = egui::Button::new(RichText::new("⚙").size(12.0))
                .fill(if app.rm_show_settings { ACCENT_BLUE } else { BG_ELEVATED });
            if ui
                .add(gear_btn)
                .on_hover_text("Monitoring settings (refresh rate, alerts, units, appearance)")
                .clicked()
            {
                app.rm_show_settings = !app.rm_show_settings;
            }
            let pause_lbl = if mon.paused { "▶" } else { "⏸" };
            if ui
                .small_button(pause_lbl)
                .on_hover_text(if mon.paused { "Resume monitoring" } else { "Pause monitoring" })
                .clicked()
            {
                pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "paused": !mon.paused })));
            }
            if !is_docked || app.rm_pinned {
                let pin_btn = egui::Button::new(RichText::new(if app.rm_pinned { "📌" } else { "📍" }).size(11.0))
                    .fill(if app.rm_pinned { ACCENT_BLUE } else { BG_ELEVATED });
                if ui
                    .add(pin_btn)
                    .on_hover_text("Pin overlay open (ignores Esc)")
                    .clicked()
                {
                    app.rm_pinned = !app.rm_pinned;
                }
            }
            // Display Mode Switcher: Floating | Docked | Expanded
            for (mode, lbl, tip) in [
                ("expanded", "⛶", "Expanded dashboard"),
                ("docked", "◧", "Docked right sidebar"),
                ("floating", "❐", "Floating resizable overlay"),
            ] {
                let active = app.rm_display_mode == mode;
                let b = egui::Button::new(RichText::new(lbl).size(11.0))
                    .fill(if active { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).on_hover_text(tip).clicked() {
                    app.rm_display_mode = mode.into();
                }
            }
        });
    });

    ui.add_space(4.0);
    ui.separator();

    // 2. Collapsible Monitoring Settings Panel (opened by Header Gear ⚙ — NOT an 8th tab!)
    if app.rm_show_settings {
        render_monitoring_settings_panel(app, ui, &hw, &mut pending);
        ui.separator();
    }

    // 3. Main Body: Left Nav Rail (Floating/Expanded) OR Compact Top Tab Strip (Docked)
    let footer_h = 26.0;
    let body_h = (ui.available_height() - footer_h - 8.0).max(200.0);

    if is_docked {
        ui.horizontal_wrapped(|ui| {
            for (idx, lbl) in TAB_LABELS.iter().enumerate() {
                let active = app.hardware_tab == idx;
                let short = match idx {
                    4 => "Compat",
                    5 => "Perf",
                    6 => "History",
                    _ => *lbl,
                };
                let b = egui::Button::new(
                    RichText::new(short)
                        .size(10.0)
                        .color(if active { Color32::WHITE } else { TEXT_MUTED }),
                )
                .fill(if active { ACCENT_BLUE } else { BG_CARD });
                if ui.add(b).clicked() {
                    app.hardware_tab = idx;
                    pending.push(ApiCommand::RefreshResources {
                        range: app.rm_graph_range.clone(),
                    });
                }
            }
        });
        ui.add_space(5.0);
        let docked_w = (ui.available_width() - 12.0).max(240.0);
        egui::ScrollArea::vertical()
            .id_salt("rm_docked_body_scroll")
            .max_height((body_h - 48.0).max(150.0))
            .auto_shrink([false, false])
            .show(ui, |ui| {
                ui.vertical(|ui| {
                    ui.set_width(docked_w);
                    render_active_tab(app, ui, &hw, true, &mut pending);
                });
            });
    } else {
        let total_w = ui.available_width().max(560.0);
        let rail_w = 166.0_f32;
        let gap = 10.0_f32;
        let content_w = (total_w - rail_w - gap).max(360.0);

        ui.allocate_ui_with_layout(
            Vec2::new(total_w, body_h),
            Layout::left_to_right(Align::TOP),
            |ui| {
                ui.spacing_mut().item_spacing.x = gap;

                // Left Vertical Navigation Rail (explicit top-down layout so tabs stack vertically!)
                ui.allocate_ui_with_layout(
                    Vec2::new(rail_w, body_h),
                    Layout::top_down(Align::LEFT),
                    |ui| {
                        Frame::new()
                            .fill(BG_ROOT)
                            .stroke(Stroke::new(1.0_f32, BORDER_SUBTLE))
                            .corner_radius(CornerRadius::same(8))
                            .inner_margin(Margin::same(6))
                            .show(ui, |ui| {
                                ui.vertical(|ui| {
                                    ui.set_width(rail_w - 14.0);
                                    ui.set_min_height((body_h - 14.0).max(160.0));
                                    for (idx, lbl) in TAB_LABELS.iter().enumerate() {
                                        let active = app.hardware_tab == idx;
                                        let suffix = match idx {
                                            2 if hw.ai_summary.loaded_models > 0 => {
                                                format!(" ({})", hw.ai_summary.loaded_models)
                                            }
                                            3 if hw.ai_summary.active_jobs + hw.ai_summary.queued_jobs > 0 => {
                                                format!(
                                                    " ({})",
                                                    hw.ai_summary.active_jobs + hw.ai_summary.queued_jobs
                                                )
                                            }
                                            4 if hw.compat_warning_count > 0 => {
                                                format!(" ({}⚠)", hw.compat_warning_count)
                                            }
                                            _ => String::new(),
                                        };
                                        let text = format!("{lbl}{suffix}");
                                        let btn = egui::Button::new(
                                            RichText::new(text)
                                                .size(11.0)
                                                .strong()
                                                .color(if active { Color32::WHITE } else { TEXT_PRIMARY }),
                                        )
                                        .min_size(Vec2::new(rail_w - 16.0, 29.0))
                                        .fill(if active { ACCENT_BLUE } else { Color32::TRANSPARENT })
                                        .corner_radius(CornerRadius::same(6));
                                        if ui.add(btn).clicked() {
                                            app.hardware_tab = idx;
                                            pending.push(ApiCommand::RefreshResources {
                                                range: app.rm_graph_range.clone(),
                                            });
                                        }
                                        ui.add_space(3.0);
                                    }
                                });
                            });
                    },
                );

                // Right Scrollable Tab Content Area (explicit top-down layout so all cards stack vertically!)
                ui.allocate_ui_with_layout(
                    Vec2::new(content_w, body_h),
                    Layout::top_down(Align::LEFT),
                    |ui| {
                        egui::ScrollArea::vertical()
                            .id_salt(("rm_main_tab_scroll", app.hardware_tab))
                            .max_height(body_h)
                            .auto_shrink([false, false])
                            .show(ui, |ui| {
                                ui.vertical(|ui| {
                                    ui.set_width((content_w - 14.0).max(340.0));
                                    render_active_tab(app, ui, &hw, false, &mut pending);
                                });
                            });
                    },
                );
            },
        );
    }

    // 4. Footer Status Bar
    ui.separator();
    ui.horizontal(|ui| {
        ui.label(RichText::new("Local system").size(9.8).color(TEXT_MUTED));
        ui.label(RichText::new("·").color(TEXT_MUTED));
        let mon_txt = if hw.telemetry_status.stale {
            "Telemetry stale"
        } else if mon.paused {
            "Monitoring paused"
        } else {
            "Monitoring active"
        };
        let mon_col = if hw.telemetry_status.stale {
            ACCENT_AMBER
        } else if mon.paused {
            TEXT_MUTED
        } else {
            ACCENT_GREEN
        };
        ui.label(RichText::new(mon_txt).size(9.8).color(mon_col));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            let backend_txt = if hw.ai_summary.comfyui_online {
                match hw.ai_summary.comfyui_latency_ms {
                    Some(ms) => format!("ComfyUI Online ({ms:.0} ms)"),
                    None => "ComfyUI Online".into(),
                }
            } else {
                "ComfyUI Offline".into()
            };
            ui.label(
                RichText::new(backend_txt)
                    .size(9.8)
                    .color(if hw.ai_summary.comfyui_online { ACCENT_CYAN } else { TEXT_MUTED }),
            );
        });
    });

    for cmd in pending {
        app.api.send(cmd);
    }
}

fn render_active_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &crate::models::HardwareSnapshot,
    compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    match app.hardware_tab {
        0 => overview::render_overview_tab(app, ui, hw, compact, pending),
        1 => hardware_tab::render_hardware_tab(app, ui, hw, compact),
        2 => models_procs::render_models_tab(app, ui, hw, compact, pending),
        3 => models_procs::render_processes_tab(app, ui, hw, compact, pending),
        4 => compat_perf_diag::render_compatibility_tab(app, ui, hw, compact, pending),
        5 => compat_perf_diag::render_performance_tab(app, ui, hw, compact, pending),
        _ => compat_perf_diag::render_diagnostics_tab(app, ui, hw, compact, pending),
    }
}

fn render_monitoring_settings_panel(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &crate::models::HardwareSnapshot,
    pending: &mut Vec<ApiCommand>,
) {
    let m = &hw.monitoring;
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("⚙ Monitoring Settings").strong().size(11.5).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.small_button("Done").clicked() {
                    app.rm_show_settings = false;
                }
            });
        });
        ui.add_space(4.0);

        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("Refresh:").size(10.0).color(TEXT_MUTED));
            for (ms, lbl) in [
                (250u64, "250ms"),
                (500, "500ms"),
                (1000, "1s"),
                (2000, "2s"),
                (5000, "5s"),
                (10000, "10s"),
            ] {
                let act = m.refresh_ms == ms;
                let b = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "refresh_ms": ms })));
                }
            }
            ui.separator();
            ui.label(RichText::new("Ring:").size(10.0).color(TEXT_MUTED));
            for (k, lbl) in [
                ("gpu", "GPU"),
                ("vram", "VRAM"),
                ("cpu", "CPU"),
                ("ram", "RAM"),
                ("pressure", "Pressure"),
            ] {
                let act = m.ring_metric == k;
                let b = egui::Button::new(RichText::new(lbl).size(9.8))
                    .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "ring_metric": k })));
                }
            }
        });

        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new("Temp:").size(10.0).color(TEXT_MUTED));
            for u in ["C", "F"] {
                let b = egui::Button::new(RichText::new(format!("°{u}")).size(9.8))
                    .fill(if m.temp_unit == u { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "temp_unit": u })));
                }
            }
            ui.label(RichText::new("Memory:").size(10.0).color(TEXT_MUTED));
            for u in ["GB", "GiB", "MB"] {
                let b = egui::Button::new(RichText::new(u).size(9.8))
                    .fill(if m.mem_unit == u { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "mem_unit": u })));
                }
            }
            ui.separator();
            ui.label(RichText::new("VRAM Warn:").size(10.0).color(TEXT_MUTED));
            for v in [80.0_f64, 88.0, 92.0, 95.0] {
                let b = egui::Button::new(RichText::new(format!("{v:.0}%")).size(9.8))
                    .fill(if (m.warn_vram_pct - v).abs() < 0.5 { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(b).clicked() {
                    pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "warn_vram_pct": v })));
                }
            }
        });

        ui.add_space(3.0);
        ui.horizontal_wrapped(|ui| {
            let mut red_closed = m.reduce_when_closed;
            if ui.checkbox(&mut red_closed, "Reduce polling when closed").changed() {
                pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "reduce_when_closed": red_closed })));
            }
            let mut hist = m.history_enabled;
            if ui.checkbox(&mut hist, "Record history").changed() {
                pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "history_enabled": hist })));
            }
            let mut warn_icon = m.show_toolbar_warnings;
            if ui.checkbox(&mut warn_icon, "Toolbar warning dot").changed() {
                pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "show_toolbar_warnings": warn_icon })));
            }
            let mut red_mot = m.reduced_motion;
            if ui.checkbox(&mut red_mot, "Reduced motion").changed() {
                pending.push(ApiCommand::UpdateMonitoringSettings(json!({ "reduced_motion": red_mot })));
            }
        });
    });
}
