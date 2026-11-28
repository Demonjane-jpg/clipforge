use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::theme::*;
use crate::ui::resource_manager;
use egui::{
    Align, Align2, Color32, CornerRadius, Frame, Layout, Margin, Order, Pos2, Rect, RichText,
    Sense, Shape, Stroke, Vec2,
};
use std::f32::consts::{FRAC_PI_2, TAU};

fn select_ring_metric(app: &ClipForgeApp) -> Option<f64> {
    let r = &app.hardware.readings;
    let m = app.hardware.monitoring.ring_metric.as_str();
    match m {
        "vram" => r.vram_pct.or(r.gpu_util_pct).or(r.cpu_util_pct),
        "cpu" => r.cpu_util_pct,
        "ram" => r.ram_pct,
        "pressure" => {
            let vals = [r.gpu_util_pct, r.vram_pct, r.cpu_util_pct, r.ram_pct];
            vals.into_iter().flatten().reduce(f64::max)
        }
        _ => r.gpu_util_pct.or(r.vram_pct).or(r.cpu_util_pct),
    }
}

fn ring_accent_color(app: &ClipForgeApp, pct_opt: Option<f64>) -> Color32 {
    let hw = &app.hardware;
    if hw.monitoring.paused || !hw.monitoring.enabled {
        return TEXT_MUTED;
    }
    if hw.health.level == "critical" {
        return ACCENT_RED;
    }
    if hw.health.level == "warning" {
        return ACCENT_AMBER;
    }
    match pct_opt {
        Some(p) if p >= 95.0 => ACCENT_RED,
        Some(p) if p >= 80.0 => ACCENT_AMBER,
        Some(p) if p >= 35.0 => ACCENT_CYAN,
        Some(_) => ACCENT_GREEN,
        None => TEXT_MUTED,
    }
}

/// Renders the compact circular Task Manager gauge in the top-right bar next to Downloads Circle.
/// Returns `(hovered, clicked_this_frame)`.
pub fn render_hardware_circle(app: &mut ClipForgeApp, ui: &mut egui::Ui) -> (bool, bool) {
    let hw = &app.hardware;
    let ring_pct_opt = select_ring_metric(app);
    let accent = ring_accent_color(app, ring_pct_opt);
    let reduced = hw.monitoring.reduced_motion;

    let size = Vec2::splat(32.0);
    let (rect, resp) = ui.allocate_exact_size(size, Sense::click());
    app.hardware_circle_rect = Some(rect);

    let hovered = resp.hovered();
    let clicked = resp.clicked();
    if clicked {
        app.show_hardware_popover = !app.show_hardware_popover;
        if app.show_hardware_popover {
            app.show_downloads_popover = false;
            app.api.send(ApiCommand::RefreshResources {
                range: app.rm_graph_range.clone(),
            });
        }
    }

    let hover_t = if reduced {
        if hovered || app.show_hardware_popover { 1.0 } else { 0.0 }
    } else {
        smooth_bool(
            ui.ctx(),
            ui.id().with("hw_circle_hov"),
            hovered || app.show_hardware_popover,
            16.0,
        )
    };
    let press_t = if reduced {
        0.0
    } else {
        smooth_bool(
            ui.ctx(),
            ui.id().with("hw_circle_prs"),
            resp.is_pointer_button_down_on(),
            28.0,
        )
    };
    let target_frac = ring_pct_opt
        .map(|p| ((p / 100.0) as f32).clamp(0.03, 1.0))
        .unwrap_or(0.0);
    let anim_frac = if reduced {
        target_frac
    } else {
        smooth_value(ui.ctx(), ui.id().with("hw_circle_ring"), target_frac, 10.0)
    };

    let center = rect.center() + Vec2::new(0.0, press_t * 0.8);
    let radius = 14.5;
    let painter = ui.painter();

    let is_hot_or_bench = hw.benchmarks.running || hw.health.level == "critical";
    if is_hot_or_bench && !reduced {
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

    // Animated outer progress ring starting at 12 o'clock (only drawn when telemetry exists)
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

    if hw.monitoring.show_toolbar_warnings && !hw.health.warnings.is_empty() && !is_hot_or_bench {
        let dot_c = Pos2::new(rect.right() - 4.5, rect.top() + 4.5);
        painter.circle_filled(dot_c, 4.2, BG_PANEL);
        let dot_col = if hw.health.level == "critical" { ACCENT_RED } else { ACCENT_AMBER };
        painter.circle_filled(dot_c, 3.0, dot_col);
    }

    (hovered, clicked)
}

/// Renders the Docked Right Resource Manager Sidebar inside the main layout.
pub fn render_docked_sidebar(app: &mut ClipForgeApp, ctx: &egui::Context) {
    egui::SidePanel::right("resource_manager_dock")
        .resizable(true)
        .default_width(390.0)
        .min_width(300.0)
        .max_width(480.0)
        .frame(
            Frame::new()
                .fill(BG_PANEL)
                .stroke(Stroke::new(1.0, Color32::from_rgb(52, 66, 98)))
                .inner_margin(Margin::same(10)),
        )
        .show(ctx, |ui| {
            resource_manager::render_resource_manager_contents(app, ui, true);
        });
}

/// Renders hover preview, Floating resizable overlay, or Expanded Dashboard overlay.
pub fn render_hardware_overlays(
    app: &mut ClipForgeApp,
    ctx: &egui::Context,
    circle_hovered: bool,
    _circle_clicked: bool,
) {
    if app.show_hardware_popover {
        if !app.rm_pinned && ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
            app.show_hardware_popover = false;
            return;
        }
        match app.rm_display_mode.as_str() {
            "docked" => {
                // Rendered inside ui/mod.rs as an egui::SidePanel::right so it never covers the canvas
            }
            "expanded" => {
                render_expanded_dashboard(app, ctx);
            }
            _ => {
                render_floating_overlay(app, ctx);
            }
        }
        return;
    }

    if circle_hovered {
        render_hover_quick_view(app, ctx);
    }
}

fn render_floating_overlay(app: &mut ClipForgeApp, ctx: &egui::Context) {
    let screen = ctx.screen_rect();
    let def_w = (screen.width() - 48.0).clamp(660.0, 960.0);
    let def_h = (screen.height() - 80.0).clamp(500.0, 700.0);
    let def_pos = Pos2::new((screen.right() - def_w - 20.0).max(16.0), 52.0);

    egui::Window::new("ClipForge Resource Manager")
        .id(egui::Id::new("clipforge_resource_manager_floating"))
        .title_bar(false)
        .resizable(true)
        .collapsible(false)
        .movable(true)
        .default_pos(def_pos)
        .default_size(Vec2::new(def_w, def_h))
        .min_size(Vec2::new(640.0, 480.0))
        .frame(
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(13, 17, 27, 253))
                .stroke(Stroke::new(1.2_f32, Color32::from_rgb(56, 72, 108)))
                .corner_radius(CornerRadius::same(12))
                .inner_margin(Margin::same(12)),
        )
        .show(ctx, |ui| {
            ui.vertical(|ui| {
                resource_manager::render_resource_manager_contents(app, ui, false);
            });
        });
}

fn render_expanded_dashboard(app: &mut ClipForgeApp, ctx: &egui::Context) {
    let screen = ctx.screen_rect();
    let pad = 12.0;
    let rect = Rect::from_min_max(
        Pos2::new(screen.left() + pad, screen.top() + 52.0),
        Pos2::new(screen.right() - pad, screen.bottom() - pad),
    );
    // Use Order::Middle so modals (Model Library, Director, etc.) can open cleanly above Expanded mode
    egui::Area::new(egui::Id::new("clipforge_resource_manager_expanded"))
        .order(Order::Middle)
        .fixed_pos(rect.min)
        .show(ctx, |ui| {
            ui.set_min_size(rect.size());
            ui.set_max_size(rect.size());
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(12, 16, 26, 254))
                .stroke(Stroke::new(1.2_f32, Color32::from_rgb(56, 72, 108)))
                .corner_radius(CornerRadius::same(12))
                .inner_margin(Margin::same(14))
                .show(ui, |ui| {
                    ui.vertical(|ui| {
                        ui.set_min_size(rect.size() - Vec2::splat(28.0));
                        resource_manager::render_resource_manager_contents(app, ui, false);
                    });
                });
        });
}

fn render_hover_quick_view(app: &ClipForgeApp, ctx: &egui::Context) {
    let hw = &app.hardware;
    let r = &hw.readings;
    let s = &hw.specs;
    let mon = &hw.monitoring;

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
                    ui.set_width(320.0);

                    ui.horizontal(|ui| {
                        ui.label(
                            RichText::new("System Monitoring")
                                .strong()
                                .size(12.5)
                                .color(Color32::WHITE),
                        );
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            let (st_lbl, st_col) = if mon.paused {
                                ("Paused", TEXT_MUTED)
                            } else {
                                ("Live", ACCENT_GREEN)
                            };
                            badge(ui, st_lbl, st_col);
                        });
                    });
                    if !s.gpu_name.is_empty() {
                        let prov = if !s.gpu_provider.is_empty() && s.gpu_provider != "None" {
                            format!(" · {}", s.gpu_provider)
                        } else {
                            String::new()
                        };
                        ui.label(
                            RichText::new(resource_manager::truncate_str(
                                &format!("{}{}", s.gpu_name, prov),
                                46,
                            ))
                            .size(10.2)
                            .color(TEXT_MUTED),
                        );
                    }

                    ui.add_space(6.0);
                    let (gpu_val, gpu_frac, gpu_col) = match r.gpu_util_pct {
                        Some(p) => (format!("{p:.0}%"), (p / 100.0) as f32, resource_manager::bar_color(p)),
                        None => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "GPU", &gpu_val, gpu_frac, gpu_col);

                    let (vram_val, vram_frac, vram_col) = match (r.vram_used_gb, r.vram_total_gb, r.vram_pct) {
                        (Some(u), Some(t), Some(p)) => (
                            format!(
                                "{} / {} ({:.0}%)",
                                resource_manager::fmt_mem_gb(u, &mon.mem_unit),
                                resource_manager::fmt_mem_gb(t, &mon.mem_unit),
                                p
                            ),
                            (p / 100.0) as f32,
                            resource_manager::bar_color(p),
                        ),
                        (None, Some(t), _) => (
                            format!("Used N/A / {}", resource_manager::fmt_mem_gb(t, &mon.mem_unit)),
                            0.0,
                            TEXT_MUTED,
                        ),
                        _ => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "VRAM", &vram_val, vram_frac, vram_col);

                    let (cpu_val, cpu_frac, cpu_col) = match r.cpu_util_pct {
                        Some(p) => (format!("{p:.0}%"), (p / 100.0) as f32, resource_manager::bar_color(p)),
                        None => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "CPU", &cpu_val, cpu_frac, cpu_col);

                    let (ram_val, ram_frac, ram_col) = match (r.ram_used_gb, r.ram_total_gb, r.ram_pct) {
                        (Some(u), Some(t), Some(p)) => (
                            format!(
                                "{} / {} ({:.0}%)",
                                resource_manager::fmt_mem_gb(u, &mon.mem_unit),
                                resource_manager::fmt_mem_gb(t, &mon.mem_unit),
                                p
                            ),
                            (p / 100.0) as f32,
                            resource_manager::bar_color(p),
                        ),
                        _ => ("Unavailable".into(), 0.0, TEXT_MUTED),
                    };
                    hover_bar_row(ui, "RAM", &ram_val, ram_frac, ram_col);

                    ui.add_space(5.0);
                    ui.separator();
                    ui.add_space(4.0);

                    egui::Grid::new("hw_hover_kv")
                        .num_columns(2)
                        .spacing(Vec2::new(10.0, 2.0))
                        .show(ui, |ui| {
                            ui.label(RichText::new("GPU temperature").size(10.0).color(TEXT_MUTED));
                            ui.label(
                                RichText::new(resource_manager::fmt_temp_opt(r.gpu_temp_c, &mon.temp_unit))
                                    .monospace()
                                    .size(10.2)
                                    .color(resource_manager::temp_color(r.gpu_temp_c)),
                            );
                            ui.end_row();

                            ui.label(RichText::new("Loaded models").size(10.0).color(TEXT_MUTED));
                            ui.label(
                                RichText::new(format!("{}", hw.ai_summary.loaded_models))
                                    .monospace()
                                    .size(10.2)
                                    .color(TEXT_PRIMARY),
                            );
                            ui.end_row();

                            ui.label(RichText::new("Active generations").size(10.0).color(TEXT_MUTED));
                            ui.label(
                                RichText::new(format!(
                                    "{} active · {} queued",
                                    hw.ai_summary.active_jobs, hw.ai_summary.queued_jobs
                                ))
                                .monospace()
                                .size(10.2)
                                .color(if hw.ai_summary.active_jobs > 0 { ACCENT_CYAN } else { TEXT_PRIMARY }),
                            );
                            ui.end_row();

                            ui.label(RichText::new("Profile").size(10.0).color(TEXT_MUTED));
                            ui.label(
                                RichText::new(&hw.settings.profile)
                                    .monospace()
                                    .size(10.2)
                                    .color(ACCENT_BLUE),
                            );
                            ui.end_row();
                        });

                    ui.add_space(5.0);
                    ui.label(
                        RichText::new("Click to open Resource Manager")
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
