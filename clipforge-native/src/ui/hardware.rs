use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::models::{HardwareSnapshot, ModelCompatItem};
use crate::theme::*;
use egui::{
    Align, Align2, Color32, CornerRadius, Frame, Layout, Margin, Order, Pos2, Rect, RichText,
    Sense, Shape, Stroke, Vec2,
};
use serde_json::json;
use std::f32::consts::{FRAC_PI_2, TAU};

fn pressure_color(
    vram_pct: Option<f64>,
    gpu_temp_c: Option<f64>,
    gpu_util_pct: Option<f64>,
) -> Color32 {
    if vram_pct.is_none() && gpu_temp_c.is_none() && gpu_util_pct.is_none() {
        return TEXT_MUTED;
    }
    let vram = vram_pct.unwrap_or(0.0);
    let temp = gpu_temp_c.unwrap_or(0.0);
    let util = gpu_util_pct.unwrap_or(0.0);
    if vram >= 92.0 || temp >= 86.0 {
        ACCENT_RED
    } else if vram >= 78.0 || temp >= 76.0 {
        ACCENT_AMBER
    } else if util >= 45.0 {
        ACCENT_CYAN
    } else {
        ACCENT_GREEN
    }
}

fn bar_color_for_pct(pct: f64) -> Color32 {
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

fn bar_color_for_opt_pct(pct: Option<f64>) -> Color32 {
    match pct {
        Some(p) => bar_color_for_pct(p),
        None => TEXT_MUTED,
    }
}

fn temp_color(temp_c: Option<f64>) -> Color32 {
    match temp_c {
        Some(t) if t >= 85.0 => ACCENT_RED,
        Some(t) if t >= 74.0 => ACCENT_AMBER,
        Some(_) => ACCENT_GREEN,
        None => TEXT_MUTED,
    }
}

fn vendor_badge_color(vendor: &str) -> Color32 {
    match vendor {
        "NVIDIA" => ACCENT_GREEN,
        "AMD" => ACCENT_RED,
        "Intel" => ACCENT_BLUE,
        "Apple" => ACCENT_PURPLE,
        _ => ACCENT_CYAN,
    }
}

fn unavail_note(hw: &HardwareSnapshot, key: &str, fallback: &str) -> String {
    hw.readings
        .gpu_unavailable_notes
        .get(key)
        .filter(|s| !s.is_empty())
        .cloned()
        .unwrap_or_else(|| fallback.to_string())
}

fn series_has_data(vals: &[Option<f32>]) -> bool {
    vals.iter().any(|v| v.is_some())
}

/// Renders the compact circular Live Hardware Monitor gauge in the top-right bar next to Downloads Circle.
/// Returns `(hovered, clicked_this_frame)`.
pub fn render_hardware_circle(app: &mut ClipForgeApp, ui: &mut egui::Ui) -> (bool, bool) {
    let hw = &app.hardware;
    let r = &hw.readings;
    let has_gpu = hw.specs.gpu_available;
    let ring_pct_opt: Option<f64> = if has_gpu {
        r.vram_pct.or(r.gpu_util_pct).or(r.cpu_util_pct)
    } else {
        r.cpu_util_pct
    };
    let accent = if has_gpu && (r.vram_pct.is_some() || r.gpu_temp_c.is_some() || r.gpu_util_pct.is_some()) {
        pressure_color(r.vram_pct, r.gpu_temp_c, r.gpu_util_pct)
    } else {
        bar_color_for_opt_pct(r.cpu_util_pct)
    };

    let size = Vec2::splat(32.0);
    let (rect, resp) = ui.allocate_exact_size(size, Sense::click());
    app.hardware_circle_rect = Some(rect);

    let hovered = resp.hovered();
    let clicked = resp.clicked();
    if clicked {
        app.show_hardware_popover = !app.show_hardware_popover;
        if app.show_hardware_popover {
            app.show_downloads_popover = false;
            app.api.send(ApiCommand::RefreshHardware);
        }
    }

    let hover_t = smooth_bool(
        ui.ctx(),
        ui.id().with("hw_circle_hov"),
        hovered || app.show_hardware_popover,
        16.0,
    );
    let press_t = smooth_bool(
        ui.ctx(),
        ui.id().with("hw_circle_prs"),
        resp.is_pointer_button_down_on(),
        28.0,
    );
    let target_frac = ring_pct_opt.map(|p| (p / 100.0) as f32).unwrap_or(0.0);
    let anim_frac = smooth_value(
        ui.ctx(),
        ui.id().with("hw_circle_ring"),
        if ring_pct_opt.is_some() {
            target_frac.clamp(0.03, 1.0)
        } else {
            0.0
        },
        10.0,
    );

    let center = rect.center() + Vec2::new(0.0, press_t * 0.8);
    let radius = 14.5;
    let painter = ui.painter();

    let is_hot_or_bench = hw.benchmarks.running
        || r.vram_pct.unwrap_or(0.0) >= 90.0
        || r.gpu_temp_c.unwrap_or(0.0) >= 85.0;
    if is_hot_or_bench {
        let t = ui.ctx().input(|i| i.time);
        ui.ctx().request_repaint();
        let pulse = (0.55 + 0.45 * (t * 2.8).sin() as f32).clamp(0.25, 1.0);
        let halo_a = (42.0 * pulse + 25.0 * hover_t).min(95.0) as u8;
        painter.circle_filled(
            center,
            radius + 3.0,
            Color32::from_rgba_unmultiplied(accent.r(), accent.g(), accent.b(), halo_a),
        );
    } else if hover_t > 0.02 {
        painter.circle_filled(
            center,
            radius + 2.2,
            Color32::from_rgba_unmultiplied(accent.r(), accent.g(), accent.b(), (42.0 * hover_t) as u8),
        );
    }

    let bg_fill = lerp_color(BG_ELEVATED, Color32::from_rgb(38, 49, 74), hover_t);
    painter.circle_filled(center, radius, bg_fill);

    let track_col = if app.show_hardware_popover {
        Color32::from_rgba_unmultiplied(accent.r(), accent.g(), accent.b(), 140)
    } else {
        lerp_color(BORDER_SUBTLE, Color32::from_rgb(76, 94, 132), hover_t)
    };
    painter.circle_stroke(center, radius - 1.2, Stroke::new(2.2, track_col));

    // Animated VRAM/load ring starting at 12 o'clock (only drawn when a live reading exists)
    if anim_frac > 0.005 {
        let arc_r = radius - 1.2;
        let stroke_w = 2.6;
        let steps = ((56.0 * anim_frac).ceil().max(2.0)) as usize;
        let mut pts = Vec::with_capacity(steps + 1);
        for i in 0..=steps {
            let f = (i as f32) / (steps as f32);
            let angle = -FRAC_PI_2 + f * anim_frac * TAU;
            pts.push(Pos2::new(
                center.x + arc_r * angle.cos(),
                center.y + arc_r * angle.sin(),
            ));
        }
        painter.add(Shape::line(pts.clone(), Stroke::new(stroke_w, accent)));
        if let Some(&first) = pts.first() {
            painter.circle_filled(first, stroke_w * 0.48, accent);
        }
        if let Some(&last) = pts.last() {
            painter.circle_filled(last, stroke_w * 0.48, accent);
        }
    }

    // Windows Task Manager style symbol: compact rounded performance screen with live pulse waveform
    let frame_rect = Rect::from_center_size(center, Vec2::new(15.2, 11.4));
    let frame_stroke_col = lerp_color(TEXT_MUTED, Color32::WHITE, 0.35 + hover_t * 0.65);
    painter.rect_filled(frame_rect, 2.2, Color32::from_rgba_unmultiplied(8, 12, 20, 170));
    painter.rect_stroke(
        frame_rect,
        2.2,
        Stroke::new(1.15, frame_stroke_col),
        egui::StrokeKind::Inside,
    );

    let wave_col = lerp_color(accent, Color32::WHITE, hover_t * 0.35);
    let wave_pts = vec![
        center + Vec2::new(-5.8, 0.7),
        center + Vec2::new(-3.0, 0.7),
        center + Vec2::new(-1.3, -3.5),
        center + Vec2::new(0.9, 3.4),
        center + Vec2::new(2.7, -1.2),
        center + Vec2::new(4.0, 0.7),
        center + Vec2::new(5.8, 0.7),
    ];
    painter.add(Shape::line(wave_pts, Stroke::new(1.6, wave_col)));

    if hw.compat_warning_count > 0 && !is_hot_or_bench {
        let dot_c = Pos2::new(rect.right() - 4.5, rect.top() + 4.5);
        painter.circle_filled(dot_c, 4.2, BG_PANEL);
        painter.circle_filled(dot_c, 3.0, ACCENT_AMBER);
    }

    (hovered, clicked)
}

/// Renders either the quick-view hover card OR the full 4-tab Hardware Monitor popover.
pub fn render_hardware_overlays(
    app: &mut ClipForgeApp,
    ctx: &egui::Context,
    circle_hovered: bool,
    circle_clicked: bool,
) {
    if app.show_hardware_popover {
        if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
            app.show_hardware_popover = false;
            return;
        }
        render_detailed_hardware_popover(app, ctx, circle_clicked);
        return;
    }

    if circle_hovered {
        render_hover_quick_view(app, ctx);
    }
}

fn render_hover_quick_view(app: &ClipForgeApp, ctx: &egui::Context) {
    let hw = &app.hardware;
    let r = &hw.readings;
    let s = &hw.specs;

    egui::Area::new(egui::Id::new("hardware_hover_quick_view"))
        .order(Order::Tooltip)
        .anchor(Align2::RIGHT_TOP, Vec2::new(-50.0, 52.0))
        .interactable(false)
        .show(ctx, |ui| {
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(15, 20, 32, 248))
                .stroke(Stroke::new(1.1, BORDER_SUBTLE))
                .corner_radius(CornerRadius::same(12))
                .inner_margin(Margin::same(12))
                .show(ui, |ui| {
                    ui.set_width(315.0);

                    ui.horizontal(|ui| {
                        ui.label(
                            RichText::new("Live Hardware")
                                .strong()
                                .size(12.5)
                                .color(Color32::WHITE),
                        );
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            badge(ui, &hw.settings.profile, ACCENT_BLUE);
                        });
                    });
                    if !s.gpu_name.is_empty() {
                        let prov_suffix = if !s.gpu_provider.is_empty() && s.gpu_provider != "None" {
                            format!(" · {}", s.gpu_provider)
                        } else {
                            String::new()
                        };
                        ui.label(
                            RichText::new(truncate_str(&format!("{}{}", s.gpu_name, prov_suffix), 46))
                                .size(10.2)
                                .color(TEXT_MUTED),
                        );
                    }

                    ui.add_space(6.0);
                    let (gpu_val, gpu_frac, gpu_col) = match r.gpu_util_pct {
                        Some(p) => (format!("{p:.0}%"), (p / 100.0) as f32, bar_color_for_pct(p)),
                        None => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "GPU", &gpu_val, gpu_frac, gpu_col);

                    let (vram_val, vram_frac, vram_col) = match (r.vram_used_gb, r.vram_total_gb, r.vram_pct) {
                        (Some(u), Some(t), Some(p)) => (
                            format!("{u:.1} / {t:.1} GB ({p:.0}%)"),
                            (p / 100.0) as f32,
                            bar_color_for_pct(p),
                        ),
                        (None, Some(t), _) => (format!("Used N/A / {t:.1} GB"), 0.0, TEXT_MUTED),
                        _ => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "VRAM", &vram_val, vram_frac, vram_col);

                    let (cpu_val, cpu_frac, cpu_col) = match r.cpu_util_pct {
                        Some(p) => (format!("{p:.0}%"), (p / 100.0) as f32, bar_color_for_pct(p)),
                        None => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "CPU", &cpu_val, cpu_frac, cpu_col);

                    let (ram_val, ram_frac, ram_col) = match (r.ram_used_gb, r.ram_total_gb, r.ram_pct) {
                        (Some(u), Some(t), Some(p)) => (
                            format!("{u:.1} / {t:.1} GB ({p:.0}%)"),
                            (p / 100.0) as f32,
                            bar_color_for_pct(p),
                        ),
                        _ => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "RAM", &ram_val, ram_frac, ram_col);

                    ui.add_space(5.0);
                    ui.separator();
                    ui.add_space(4.0);

                    ui.horizontal(|ui| {
                        let gtemp = r.gpu_temp_c.map(|t| format!("{t:.0}°C")).unwrap_or_else(|| "N/A".into());
                        let gpow = match (r.gpu_power_w, r.gpu_power_limit_w) {
                            (Some(w), Some(lim)) if lim > 0.0 => format!("{w:.0}/{lim:.0}W"),
                            (Some(w), _) => format!("{w:.0}W"),
                            _ => "N/A".into(),
                        };
                        let gpow_col = if r.gpu_power_w.is_some() { ACCENT_CYAN } else { TEXT_MUTED };
                        let ctemp = r.cpu_temp_c.map(|t| format!("{t:.0}°C")).unwrap_or_else(|| "N/A".into());
                        ui.label(RichText::new(format!("🌡 GPU {gtemp}")).size(10.5).color(temp_color(r.gpu_temp_c)));
                        ui.label(RichText::new("·").color(TEXT_MUTED));
                        ui.label(RichText::new(format!("⚡ {gpow}")).size(10.5).color(gpow_col));
                        ui.label(RichText::new("·").color(TEXT_MUTED));
                        ui.label(RichText::new(format!("CPU {ctemp}")).size(10.5).color(temp_color(r.cpu_temp_c)));
                    });

                    ui.add_space(4.0);
                    ui.label(
                        RichText::new("Click for sparklines, VRAM compatibility, benchmarks & profiles")
                            .size(9.8)
                            .color(TEXT_MUTED),
                    );
                });
        });
}

fn hover_bar_row(ui: &mut egui::Ui, lbl: &str, val: &str, frac: f32, col: Color32) {
    ui.horizontal(|ui| {
        ui.label(RichText::new(lbl).strong().size(10.5).color(TEXT_PRIMARY));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            ui.label(RichText::new(val).monospace().size(10.2).color(col));
        });
    });
    let (r, _) = ui.allocate_exact_size(Vec2::new(ui.available_width().max(80.0), 5.0), Sense::hover());
    let p = ui.painter_at(r);
    p.rect_filled(r, 3.0, BG_ROOT);
    let f = frac.clamp(0.0, 1.0);
    if f > 0.005 {
        p.rect_filled(Rect::from_min_size(r.min, Vec2::new(r.width() * f, r.height())), 3.0, col);
    }
    ui.add_space(3.0);
}

fn render_detailed_hardware_popover(app: &mut ClipForgeApp, ctx: &egui::Context, circle_clicked: bool) {
    let hw = app.hardware.clone();
    let mut close_now = false;
    let mut pending_cmds: Vec<ApiCommand> = Vec::new();

    let area_resp = egui::Area::new(egui::Id::new("hardware_detail_popover"))
        .order(Order::Foreground)
        .anchor(Align2::RIGHT_TOP, Vec2::new(-50.0, 52.0))
        .show(ctx, |ui| {
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(15, 19, 30, 253))
                .stroke(Stroke::new(1.2, Color32::from_rgb(52, 66, 98)))
                .corner_radius(CornerRadius::same(13))
                .inner_margin(Margin::same(14))
                .show(ui, |ui| {
                    ui.set_width(470.0);

                    // 1. Header Row
                    ui.horizontal(|ui| {
                        ui.label(
                            RichText::new("Live Hardware Monitor")
                                .strong()
                                .size(14.0)
                                .color(Color32::WHITE),
                        );
                        if !hw.specs.hardware_tier.is_empty() {
                            badge(ui, &hw.specs.hardware_tier, ACCENT_CYAN);
                        }
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            if ui.small_button("✕").on_hover_text("Close (Esc)").clicked() {
                                close_now = true;
                            }
                            if ui
                                .small_button("🧹 Free VRAM")
                                .on_hover_text("Unload cached ComfyUI models and free GPU VRAM immediately")
                                .clicked()
                            {
                                pending_cmds.push(ApiCommand::FreeHardwareMemory);
                            }
                        });
                    });

                    ui.add_space(8.0);

                    // 2. 4-Tab Bar: Live | Compatibility | Benchmarks | Profiles
                    let compat_lbl = if hw.compat_warning_count > 0 {
                        format!("Models ({}⚠)", hw.compat_warning_count)
                    } else {
                        "Models".to_string()
                    };
                    let tabs = ["📊 Live", compat_lbl.as_str(), "⚡ Bench", "⚙ Profiles"];
                    if let Some(picked) = animated_segmented_bar(
                        ui,
                        "hw_popover_tabs",
                        &tabs,
                        app.hardware_tab,
                        ACCENT_BLUE,
                    ) {
                        app.hardware_tab = picked;
                        app.api.send(ApiCommand::RefreshHardware);
                    }

                    ui.add_space(8.0);

                    match app.hardware_tab {
                        0 => render_live_tab(ui, &hw),
                        1 => render_compat_tab(app, ui, &hw),
                        2 => render_benchmarks_tab(ui, &hw, &mut pending_cmds),
                        _ => render_profiles_tab(ui, &hw, &mut pending_cmds),
                    }
                });
        });

    if !circle_clicked && ctx.input(|i| i.pointer.any_pressed()) {
        if let Some(pos) = ctx.input(|i| i.pointer.interact_pos()) {
            let inside_popover = area_resp.response.rect.contains(pos);
            let inside_circle = app
                .hardware_circle_rect
                .map(|r| r.contains(pos))
                .unwrap_or(false);
            if !inside_popover && !inside_circle {
                close_now = true;
            }
        }
    }

    if close_now {
        app.show_hardware_popover = false;
    }
    for cmd in pending_cmds {
        app.api.send(cmd);
    }
}

fn render_live_tab(ui: &mut egui::Ui, hw: &HardwareSnapshot) {
    let r = &hw.readings;
    let s = &hw.specs;

    // Detected Hardware Banner with Vendor & Active Monitoring Provider
    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(
                RichText::new(truncate_str(&s.gpu_name, 34))
                    .strong()
                    .size(11.5)
                    .color(Color32::WHITE),
            );
            if !s.gpu_vendor.is_empty() {
                badge(ui, &s.gpu_vendor, vendor_badge_color(&s.gpu_vendor));
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if !s.gpu_driver.is_empty() {
                    ui.label(
                        RichText::new(format!("Driver {}", truncate_str(&s.gpu_driver, 14)))
                            .monospace()
                            .size(9.8)
                            .color(TEXT_MUTED),
                    );
                }
            });
        });
        let ram_desc = s
            .ram_total_gb
            .map(|g| format!("{g:.0} GB RAM"))
            .unwrap_or_else(|| "RAM Unavailable".into());
        ui.label(
            RichText::new(format!(
                "{}  ·  {} threads  ·  {}",
                truncate_str(&s.cpu_name, 36),
                s.cpu_threads,
                ram_desc
            ))
            .size(10.0)
            .color(TEXT_MUTED),
        );
        let prov_line = format!(
            "Providers: GPU {} · CPU {} · RAM {}",
            if s.gpu_provider.is_empty() { "None" } else { s.gpu_provider.as_str() },
            if s.cpu_provider.is_empty() { "OS" } else { s.cpu_provider.as_str() },
            if s.ram_provider.is_empty() { "OS" } else { s.ram_provider.as_str() },
        );
        ui.label(RichText::new(truncate_str(&prov_line, 66)).size(9.4).color(TEXT_MUTED));
        if s.gpus.len() > 1 {
            let others: Vec<String> = s
                .gpus
                .iter()
                .filter(|g| !g.is_primary)
                .map(|g| g.name.clone())
                .collect();
            if !others.is_empty() {
                ui.label(
                    RichText::new(truncate_str(&format!("Also detected: {}", others.join(", ")), 64))
                        .size(9.2)
                        .color(TEXT_MUTED),
                );
            }
        }
    });

    ui.add_space(7.0);

    // 2x4 Live Telemetry Grid (Honest Unavailable display for any None sensor)
    let tile_w = (ui.available_width() - 8.0) * 0.5;
    egui::Grid::new("hw_live_metrics_grid")
        .num_columns(2)
        .spacing(Vec2::new(8.0, 6.0))
        .show(ui, |ui| {
            let (gu_val, gu_sub, gu_frac, gu_col) = match r.gpu_util_pct {
                Some(p) => (
                    format!("{p:.0}%"),
                    truncate_str(if r.gpu_provider.is_empty() { "Compute load" } else { &r.gpu_provider }, 20),
                    (p / 100.0) as f32,
                    bar_color_for_pct(p),
                ),
                None => (
                    "Unavailable".into(),
                    truncate_str(&unavail_note(hw, "util_pct", "Sensor unavailable"), 22),
                    0.0,
                    TEXT_MUTED,
                ),
            };
            live_metric_card(ui, tile_w, "GPU UTILIZATION", &gu_val, &gu_sub, gu_frac, gu_col);

            let (vr_val, vr_sub, vr_frac, vr_col) = match (r.vram_used_gb, r.vram_total_gb, r.vram_pct) {
                (Some(u), Some(t), Some(p)) => (
                    format!("{u:.1} / {t:.1} GB"),
                    if s.gpu_unified_memory {
                        format!("{p:.0}% unified")
                    } else {
                        format!("{p:.0}% used")
                    },
                    (p / 100.0) as f32,
                    bar_color_for_pct(p),
                ),
                (None, Some(t), _) => (
                    "Usage Unavailable".into(),
                    format!("{t:.1} GB total"),
                    0.0,
                    TEXT_MUTED,
                ),
                _ => (
                    "Unavailable".into(),
                    truncate_str(&unavail_note(hw, "vram_total_mb", "Not reported"), 22),
                    0.0,
                    TEXT_MUTED,
                ),
            };
            live_metric_card(ui, tile_w, "VRAM", &vr_val, &vr_sub, vr_frac, vr_col);
            ui.end_row();

            let (gt_val, gt_sub, gt_frac) = match r.gpu_temp_c {
                Some(t) => (
                    format!("{t:.0}°C"),
                    r.gpu_fan_pct.map(|f| format!("Fan {f:.0}%")).unwrap_or_else(|| "GPU core".into()),
                    (t / 95.0) as f32,
                ),
                None => (
                    "Unavailable".into(),
                    truncate_str(&unavail_note(hw, "temp_c", "No GPU thermal sensor"), 22),
                    0.0,
                ),
            };
            live_metric_card(ui, tile_w, "GPU TEMPERATURE", &gt_val, &gt_sub, gt_frac, temp_color(r.gpu_temp_c));

            let (gp_val, gp_sub, gp_frac, gp_col) = match (r.gpu_power_w, r.gpu_power_limit_w) {
                (Some(w), Some(lim)) if lim > 0.0 => (
                    format!("{w:.0} W"),
                    format!("Limit {lim:.0} W ({:.0}%)", (w / lim) * 100.0),
                    (w / lim) as f32,
                    ACCENT_PURPLE,
                ),
                (Some(w), _) => (format!("{w:.0} W"), "Board power".into(), (w / 450.0) as f32, ACCENT_PURPLE),
                _ => (
                    "Unavailable".into(),
                    truncate_str(&unavail_note(hw, "power_w", "No GPU power sensor"), 22),
                    0.0,
                    TEXT_MUTED,
                ),
            };
            live_metric_card(ui, tile_w, "GPU POWER", &gp_val, &gp_sub, gp_frac, gp_col);
            ui.end_row();

            let (cu_val, cu_sub, cu_frac, cu_col) = match r.cpu_util_pct {
                Some(p) => (
                    format!("{p:.0}%"),
                    format!("{} logical threads", s.cpu_threads),
                    (p / 100.0) as f32,
                    bar_color_for_pct(p),
                ),
                None => (
                    "Unavailable".into(),
                    truncate_str(if r.cpu_provider.is_empty() { "No CPU counter" } else { &r.cpu_provider }, 22),
                    0.0,
                    TEXT_MUTED,
                ),
            };
            live_metric_card(ui, tile_w, "CPU UTILIZATION", &cu_val, &cu_sub, cu_frac, cu_col);

            let (ct_val, ct_frac) = match r.cpu_temp_c {
                Some(t) => (format!("{t:.0}°C"), (t / 100.0) as f32),
                None => ("Unavailable".into(), 0.0),
            };
            live_metric_card(
                ui,
                tile_w,
                "CPU TEMPERATURE",
                &ct_val,
                truncate_str(&r.cpu_temp_source, 22).as_str(),
                ct_frac,
                temp_color(r.cpu_temp_c),
            );
            ui.end_row();

            let (rm_val, rm_sub, rm_frac, rm_col) = match (r.ram_used_gb, r.ram_total_gb, r.ram_pct) {
                (Some(u), Some(t), Some(p)) => (
                    format!("{u:.1} / {t:.1} GB"),
                    format!("{p:.0}% used"),
                    (p / 100.0) as f32,
                    bar_color_for_pct(p),
                ),
                _ => (
                    "Unavailable".into(),
                    truncate_str(if r.ram_provider.is_empty() { "Unavailable" } else { &r.ram_provider }, 22),
                    0.0,
                    TEXT_MUTED,
                ),
            };
            live_metric_card(ui, tile_w, "SYSTEM MEMORY", &rm_val, &rm_sub, rm_frac, rm_col);

            if let Some(drv) = r.storage.first() {
                live_metric_card(
                    ui,
                    tile_w,
                    &format!("STORAGE ({})", drv.volume),
                    &format!("{:.0} GB free", drv.free_gb),
                    &format!("{:.0} / {:.0} GB ({:.0}%)", drv.used_gb, drv.total_gb, drv.pct),
                    (drv.pct / 100.0) as f32,
                    bar_color_for_pct(drv.pct),
                );
            } else {
                live_metric_card(ui, tile_w, "STORAGE", "Unavailable", "No volume detected", 0.0, TEXT_MUTED);
            }
            ui.end_row();
        });

    ui.add_space(7.0);

    // 60-Second Live Sparkline Graph Card (skips None gaps — never plots fake 0% lines)
    card_frame_soft().show(ui, |ui| {
        let gpu_has = series_has_data(&hw.history.gpu_util);
        let vram_has = series_has_data(&hw.history.vram_pct);
        let cpu_has = series_has_data(&hw.history.cpu_util);
        let ram_has = series_has_data(&hw.history.ram_pct);

        ui.horizontal(|ui| {
            ui.label(RichText::new("Live 60s History").strong().size(11.0).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                ui.label(RichText::new(if ram_has { "● RAM" } else { "○ RAM" }).size(9.5).color(if ram_has { ACCENT_GREEN } else { TEXT_MUTED }));
                ui.label(RichText::new(if cpu_has { "● CPU" } else { "○ CPU" }).size(9.5).color(if cpu_has { ACCENT_AMBER } else { TEXT_MUTED }));
                ui.label(RichText::new(if vram_has { "● VRAM" } else { "○ VRAM" }).size(9.5).color(if vram_has { ACCENT_PURPLE } else { TEXT_MUTED }));
                ui.label(RichText::new(if gpu_has { "● GPU" } else { "○ GPU" }).size(9.5).color(if gpu_has { ACCENT_CYAN } else { TEXT_MUTED }));
            });
        });
        ui.add_space(4.0);
        paint_sparklines(
            ui,
            66.0,
            &[
                (&hw.history.gpu_util, ACCENT_CYAN),
                (&hw.history.vram_pct, ACCENT_PURPLE),
                (&hw.history.cpu_util, ACCENT_AMBER),
                (&hw.history.ram_pct, ACCENT_GREEN),
            ],
        );
    });
}

fn live_metric_card(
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
        .stroke(Stroke::new(1.0, BORDER_SUBTLE))
        .corner_radius(CornerRadius::same(9))
        .inner_margin(Margin::symmetric(9, 7))
        .show(ui, |ui| {
            ui.set_width((width - 20.0).max(90.0));
            ui.horizontal(|ui| {
                ui.label(RichText::new(label).size(8.8).strong().color(TEXT_MUTED));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.label(RichText::new(sub).size(8.8).color(TEXT_MUTED));
                });
            });
            ui.label(RichText::new(value).strong().monospace().size(12.5).color(accent));
            ui.add_space(2.0);
            let (bar_r, _) = ui.allocate_exact_size(Vec2::new(ui.available_width().max(60.0), 4.5), Sense::hover());
            let p = ui.painter_at(bar_r);
            p.rect_filled(bar_r, 2.5, BG_ROOT);
            let f = frac.clamp(0.0, 1.0);
            if f > 0.005 {
                p.rect_filled(Rect::from_min_size(bar_r.min, Vec2::new(bar_r.width() * f, bar_r.height())), 2.5, accent);
            }
        });
}

fn paint_sparklines(ui: &mut egui::Ui, height: f32, series: &[(&[Option<f32>], Color32)]) {
    let w = ui.available_width().max(180.0);
    let (rect, _) = ui.allocate_exact_size(Vec2::new(w, height), Sense::hover());
    let p = ui.painter_at(rect);
    p.rect_filled(rect, 6.0, BG_ROOT);
    p.rect_stroke(rect, 6.0, Stroke::new(1.0, BORDER_SUBTLE), egui::StrokeKind::Inside);

    // Subtle 25/50/75% gridlines
    for frac in [0.25_f32, 0.5, 0.75] {
        let y = rect.bottom() - rect.height() * frac;
        p.line_segment(
            [Pos2::new(rect.left() + 2.0, y), Pos2::new(rect.right() - 2.0, y)],
            Stroke::new(0.6, Color32::from_rgba_unmultiplied(70, 84, 112, 70)),
        );
    }

    let inner = rect.shrink2(Vec2::new(4.0, 4.0));
    for (vals, col) in series {
        if vals.len() < 2 {
            continue;
        }
        let n = vals.len();
        let mut seg: Vec<Pos2> = Vec::new();
        for (i, opt_v) in vals.iter().enumerate() {
            if let Some(v) = opt_v {
                let x = inner.left() + (i as f32 / (n - 1).max(1) as f32) * inner.width();
                let y = inner.bottom() - (v.clamp(0.0, 100.0) / 100.0) * inner.height();
                seg.push(Pos2::new(x, y));
            } else {
                if seg.len() >= 2 {
                    p.add(Shape::line(std::mem::take(&mut seg), Stroke::new(1.7, *col)));
                } else {
                    seg.clear();
                }
            }
        }
        if seg.len() >= 2 {
            p.add(Shape::line(seg, Stroke::new(1.7, *col)));
        }
    }
}

fn render_compat_tab(app: &mut ClipForgeApp, ui: &mut egui::Ui, hw: &HardwareSnapshot) {
    let opt_cnt = hw.compatibility.iter().filter(|c| c.status == "optimal").count();
    ui.horizontal(|ui| {
        badge(ui, &format!("{opt_cnt} Optimal"), ACCENT_GREEN);
        if hw.compat_tight_count > 0 {
            badge(ui, &format!("{} Tight", hw.compat_tight_count), ACCENT_AMBER);
        }
        if hw.compat_warning_count > 0 {
            badge(ui, &format!("{} Warning", hw.compat_warning_count), ACCENT_RED);
        }
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            for (k, lbl) in [("warn", "Warnings"), ("video", "Video"), ("image", "Image"), ("all", "All")] {
                let active = app.hw_compat_filter == k;
                let btn = egui::Button::new(RichText::new(lbl).size(10.0))
                    .fill(if active { ACCENT_BLUE } else { BG_ELEVATED });
                if ui.add(btn).clicked() {
                    app.hw_compat_filter = k.into();
                }
            }
        });
    });

    ui.add_space(6.0);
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

    egui::ScrollArea::vertical()
        .id_salt("hw_compat_scroll")
        .max_height(340.0)
        .auto_shrink([false, true])
        .show(ui, |ui| {
            if filtered.is_empty() {
                card_frame_soft().show(ui, |ui| {
                    ui.label(
                        RichText::new("All models in this filter are optimal for your hardware!")
                            .size(11.5)
                            .color(ACCENT_GREEN),
                    );
                });
                return;
            }
            for item in filtered {
                let (st_lbl, st_col) = match item.status.as_str() {
                    "warning" => ("Exceeds VRAM", ACCENT_RED),
                    "tight" => ("Tight · Offload", ACCENT_AMBER),
                    _ => ("Optimal", ACCENT_GREEN),
                };
                card_frame_soft().show(ui, |ui| {
                    ui.horizontal(|ui| {
                        ui.label(
                            RichText::new(truncate_str(&item.name, 28))
                                .strong()
                                .size(11.5)
                                .color(Color32::WHITE),
                        );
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
                        .size(10.0)
                        .color(TEXT_MUTED),
                    );
                    if let Some(w) = &item.warning {
                        ui.label(RichText::new(format!("⚠ {w}")).size(10.0).color(st_col));
                    }
                });
                ui.add_space(5.0);
            }
        });
}

fn render_benchmarks_tab(
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    pending_cmds: &mut Vec<ApiCommand>,
) {
    let b = &hw.benchmarks;

    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new("System Performance Benchmark").strong().size(12.0).color(Color32::WHITE));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if (!b.quick_runs.is_empty() || !b.job_runs.is_empty())
                    && ui.small_button("Clear").clicked()
                {
                    pending_cmds.push(ApiCommand::ClearHardwareBenchmarks);
                }
                if ui
                    .add_enabled(!b.running, primary_button(if b.running { "Running…" } else { "⚡ Run Benchmark" }))
                    .clicked()
                {
                    pending_cmds.push(ApiCommand::RunHardwareBenchmark);
                }
            });
        });

        if b.running {
            ui.add_space(6.0);
            animated_progress_bar(
                ui,
                "hw_bench_bar",
                (b.pct as f32) / 100.0,
                &b.stage,
                ACCENT_CYAN,
            );
        } else if let Some(last) = b.quick_runs.first() {
            ui.add_space(6.0);
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new(format!("AI Readiness Score: {}/100", last.score))
                        .strong()
                        .size(13.5)
                        .color(ACCENT_CYAN),
                );
                badge(ui, &last.rating, ACCENT_GREEN);
            });
            ui.add_space(4.0);
            ui.label(
                RichText::new(format!(
                    "CPU: {:.0} MB/s  ·  RAM: {:.1} GB/s\nDisk Write/Read: {:.0} / {:.0} MB/s  ·  Encode ({}): {:.0} fps",
                    last.cpu_hash_mbps,
                    last.ram_bandwidth_gbps,
                    last.storage_write_mbps,
                    last.storage_read_mbps,
                    last.encode_codec,
                    last.encode_fps,
                ))
                .monospace()
                .size(10.2)
                .color(TEXT_PRIMARY),
            );
        } else {
            ui.add_space(4.0);
            ui.label(
                RichText::new("Run a 4-second non-destructive test to benchmark CPU, RAM, storage, and video encoding.")
                    .size(10.5)
                    .color(TEXT_MUTED),
            );
        }
    });

    ui.add_space(8.0);
    ui.label(
        RichText::new(format!("Recent Real AI Generation Benchmarks ({})", b.job_runs.len()))
            .strong()
            .size(11.5)
            .color(TEXT_PRIMARY),
    );
    ui.add_space(4.0);

    egui::ScrollArea::vertical()
        .id_salt("hw_job_bench_scroll")
        .max_height(195.0)
        .auto_shrink([false, true])
        .show(ui, |ui| {
            if b.job_runs.is_empty() {
                card_frame_soft().show(ui, |ui| {
                    ui.label(
                        RichText::new("Generate an image, video, or song in ClipForge and real timing/VRAM/thermal stats will be logged here automatically.")
                            .size(10.5)
                            .color(TEXT_MUTED),
                    );
                });
                return;
            }
            for j in &b.job_runs {
                card_frame_soft().show(ui, |ui| {
                    ui.horizontal(|ui| {
                        ui.label(RichText::new(&j.model_id).strong().size(11.2).color(Color32::WHITE));
                        badge(ui, &j.kind, ACCENT_BLUE);
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            ui.label(
                                RichText::new(format!("{:.1}s", j.duration_sec))
                                    .strong()
                                    .monospace()
                                    .size(11.5)
                                    .color(ACCENT_GREEN),
                            );
                        });
                    });
                    let v_s = j
                        .vram_used_mb
                        .map(|mb| format!("{:.1} GB", mb / 1024.0))
                        .unwrap_or_else(|| "Unavailable".into());
                    let t_s = j.gpu_temp_c.map(|t| format!("{t:.0}°C")).unwrap_or_else(|| "N/A".into());
                    let w_s = j.gpu_power_w.map(|w| format!("{w:.0}W")).unwrap_or_else(|| "N/A".into());
                    ui.label(
                        RichText::new(format!("VRAM: {v_s}  ·  GPU Temp: {t_s}  ·  Power: {w_s}"))
                            .size(10.0)
                            .color(TEXT_MUTED),
                    );
                });
                ui.add_space(4.0);
            }
        });
}

fn render_profiles_tab(
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    pending_cmds: &mut Vec<ApiCommand>,
) {
    let s = &hw.settings;

    egui::ScrollArea::vertical()
        .id_salt("hw_profiles_scroll")
        .max_height(375.0)
        .auto_shrink([false, true])
        .show(ui, |ui| {
            // 1. Performance Profiles
            card_frame_soft().show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Performance Profile").strong().size(11.8).color(Color32::WHITE));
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
                        ("auto", "Auto"),
                        ("max_performance", "Max Perf"),
                        ("balanced", "Balanced"),
                        ("eco_quiet", "Eco / Quiet"),
                        ("low_vram", "Low-VRAM Safe"),
                    ] {
                        let active = s.profile == pid;
                        let btn = egui::Button::new(RichText::new(lbl).size(10.5))
                            .fill(if active { ACCENT_BLUE } else { BG_ELEVATED });
                        if ui.add(btn).clicked() {
                            pending_cmds.push(ApiCommand::UpdateHardwareProfile(json!({ "profile": pid })));
                        }
                    }
                });
                if let Some(meta) = hw.profiles.iter().find(|p| p.id == s.profile) {
                    ui.add_space(4.0);
                    ui.label(RichText::new(&meta.description).size(10.2).color(TEXT_MUTED));
                }
            });

            ui.add_space(6.0);

            // 2. Automatic Memory Management
            card_frame_soft().show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Automatic Memory Management").strong().size(11.8).color(Color32::WHITE));
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if ui.small_button("🧹 Free VRAM Now").clicked() {
                            pending_cmds.push(ApiCommand::FreeHardwareMemory);
                        }
                    });
                });
                if let Some(last) = &hw.memory_mgmt.last_free {
                    let msg = match (last.freed_vram_mb, last.after_vram_mb) {
                        (Some(f), Some(a)) => format!(
                            "Last cleanup ({}): freed {f:.0} MB (now {:.1} GB used)",
                            last.reason,
                            a / 1024.0
                        ),
                        _ => format!("Last cleanup ({}): completed (VRAM telemetry unavailable)", last.reason),
                    };
                    ui.label(RichText::new(msg).size(10.0).color(ACCENT_GREEN));
                }

                ui.add_space(5.0);
                let mut free_after = s.auto_free_after_job;
                if ui
                    .checkbox(&mut free_after, "Automatically unload models after every generation job")
                    .changed()
                {
                    pending_cmds.push(ApiCommand::UpdateHardwareProfile(json!({
                        "auto_free_after_job": free_after
                    })));
                }

                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Auto-free VRAM threshold:").size(10.5).color(TEXT_MUTED));
                    for (lbl, val) in [("Off", 0.0), ("80%", 80.0), ("88%", 88.0), ("92%", 92.0)] {
                        let act = (s.auto_free_vram_pct - val).abs() < 0.5;
                        let btn = egui::Button::new(RichText::new(lbl).size(10.0))
                            .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                        if ui.add(btn).clicked() {
                            pending_cmds.push(ApiCommand::UpdateHardwareProfile(json!({
                                "auto_free_vram_pct": val
                            })));
                        }
                    }
                });

                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Auto-free idle timeout:").size(10.5).color(TEXT_MUTED));
                    for (lbl, val) in [("Off", 0u64), ("60s", 60), ("3m", 180), ("5m", 300)] {
                        let act = s.auto_free_idle_sec == val;
                        let btn = egui::Button::new(RichText::new(lbl).size(10.0))
                            .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                        if ui.add(btn).clicked() {
                            pending_cmds.push(ApiCommand::UpdateHardwareProfile(json!({
                                "auto_free_idle_sec": val
                            })));
                        }
                    }
                });
            });

            ui.add_space(6.0);

            // 3. ComfyUI Engine VRAM Mode & Reserve
            card_frame_soft().show(ui, |ui| {
                ui.label(RichText::new("ComfyUI VRAM Engine Tuning (next start)").strong().size(11.5).color(Color32::WHITE));
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Mode:").size(10.5).color(TEXT_MUTED));
                    for (vm, lbl) in [("auto", "Auto"), ("highvram", "High"), ("normalvram", "Normal"), ("lowvram", "Low")] {
                        let act = s.vram_mode == vm;
                        let btn = egui::Button::new(RichText::new(lbl).size(10.0))
                            .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                        if ui.add(btn).clicked() {
                            pending_cmds.push(ApiCommand::UpdateHardwareProfile(json!({ "vram_mode": vm })));
                        }
                    }
                });
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Reserve VRAM:").size(10.5).color(TEXT_MUTED));
                    for g in [1.0_f64, 1.5, 2.0, 3.0, 4.0] {
                        let act = (s.reserve_vram_gb - g).abs() < 0.1;
                        let btn = egui::Button::new(RichText::new(format!("{g:.1} GB")).size(10.0))
                            .fill(if act { ACCENT_BLUE } else { BG_ELEVATED });
                        if ui.add(btn).clicked() {
                            pending_cmds.push(ApiCommand::UpdateHardwareProfile(json!({ "reserve_vram_gb": g })));
                        }
                    }
                });
            });
        });
}

fn truncate_str(s: &str, max_chars: usize) -> String {
    let mut chars = s.chars();
    let collected: String = chars.by_ref().take(max_chars).collect();
    if chars.next().is_some() {
        format!("{collected}…")
    } else {
        collected
    }
}
