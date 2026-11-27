use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::models::DownloadCenterItem;
use crate::theme::*;
use egui::{
    Align, Align2, Color32, CornerRadius, Frame, Layout, Margin, Order, Pos2, Rect, RichText,
    Sense, Shape, Stroke, Vec2,
};
use std::f32::consts::{FRAC_PI_2, TAU};

pub fn format_bytes(bytes: u64) -> String {
    const KB: f64 = 1024.0;
    const MB: f64 = 1024.0 * 1024.0;
    const GB: f64 = 1024.0 * 1024.0 * 1024.0;
    let b = bytes as f64;
    if b >= GB {
        format!("{:.2} GB", b / GB)
    } else if b >= MB {
        if b >= 100.0 * MB {
            format!("{:.0} MB", b / MB)
        } else {
            format!("{:.1} MB", b / MB)
        }
    } else if b >= KB {
        format!("{:.0} KB", b / KB)
    } else {
        format!("{bytes} B")
    }
}

pub fn format_speed(mbps: f64) -> String {
    if mbps <= 0.005 {
        "—".to_string()
    } else if mbps >= 100.0 {
        format!("{mbps:.0} MB/s")
    } else if mbps >= 1.0 {
        format!("{mbps:.1} MB/s")
    } else {
        format!("{:.0} KB/s", mbps * 1024.0)
    }
}

pub fn format_eta(eta_sec: Option<f64>, status: &str) -> String {
    if status == "completed" {
        return "Done".to_string();
    }
    if status == "canceled" {
        return "Paused".to_string();
    }
    if status == "failed" {
        return "Failed".to_string();
    }
    let Some(sec) = eta_sec else {
        return "Estimating...".to_string();
    };
    if !sec.is_finite() || sec < 0.0 {
        return "Estimating...".to_string();
    }
    if sec < 1.0 {
        return "< 1s".to_string();
    }
    let total = sec.round() as u64;
    let h = total / 3600;
    let m = (total % 3600) / 60;
    let s = total % 60;
    if h > 0 {
        format!("{h}h {m:02}m")
    } else if m > 0 {
        format!("{m}m {s:02}s")
    } else {
        format!("{s}s")
    }
}

fn kind_badge(kind: &str) -> (&'static str, Color32) {
    match kind {
        "civitai" => ("Style", ACCENT_PURPLE),
        "ollama" => ("Director", ACCENT_CYAN),
        _ => ("Engine", ACCENT_BLUE),
    }
}

fn status_badge(status: &str) -> (&'static str, Color32) {
    match status {
        "downloading" => ("Downloading", ACCENT_CYAN),
        "completed" => ("Installed", ACCENT_GREEN),
        "canceled" => ("Paused", ACCENT_AMBER),
        "failed" => ("Failed", ACCENT_RED),
        _ => ("Idle", TEXT_MUTED),
    }
}

/// Renders the circular Downloads progress button in the top-right header bar.
/// Returns `(hovered, clicked_this_frame)`.
pub fn render_downloads_circle(app: &mut ClipForgeApp, ui: &mut egui::Ui) -> (bool, bool) {
    let dl = &app.gen_status.downloads;
    let active_count = dl.active_count;
    let is_active = active_count > 0;
    let has_failed = dl.failed_count > 0;
    let has_paused = dl.canceled_count > 0;
    let all_done = !is_active && dl.completed_count > 0 && !has_failed && !has_paused;

    let size = Vec2::splat(32.0);
    let (rect, resp) = ui.allocate_exact_size(size, Sense::click());
    app.downloads_circle_rect = Some(rect);

    let hovered = resp.hovered();
    let clicked = resp.clicked();
    if clicked {
        app.show_downloads_popover = !app.show_downloads_popover;
        if app.show_downloads_popover {
            app.api.send(ApiCommand::RefreshGenStatus);
        }
    }

    let hover_t = smooth_bool(
        ui.ctx(),
        ui.id().with("dl_circle_hov"),
        hovered || app.show_downloads_popover,
        16.0,
    );
    let press_t = smooth_bool(
        ui.ctx(),
        ui.id().with("dl_circle_prs"),
        resp.is_pointer_button_down_on(),
        28.0,
    );

    let target_frac = if is_active {
        ((dl.pct as f32) / 100.0).clamp(0.02, 1.0)
    } else if all_done {
        1.0
    } else {
        0.0
    };
    let anim_frac = smooth_value(ui.ctx(), ui.id().with("dl_circle_pct"), target_frac, 10.0);

    let ring_color = if is_active {
        ACCENT_CYAN
    } else if has_failed {
        ACCENT_RED
    } else if has_paused {
        ACCENT_AMBER
    } else if all_done {
        ACCENT_GREEN
    } else {
        ACCENT_BLUE
    };

    let center = rect.center() + Vec2::new(0.0, press_t * 0.8);
    let radius = 14.5;
    let painter = ui.painter();

    // Soft outer halo when active or hovered
    if is_active {
        let t = ui.ctx().input(|i| i.time);
        ui.ctx().request_repaint();
        let pulse = (0.55 + 0.45 * (t * 2.8).sin() as f32).clamp(0.25, 1.0);
        let halo_alpha = (38.0 * pulse + 30.0 * hover_t).min(90.0) as u8;
        painter.circle_filled(
            center,
            radius + 3.0,
            Color32::from_rgba_unmultiplied(ring_color.r(), ring_color.g(), ring_color.b(), halo_alpha),
        );
    } else if hover_t > 0.02 {
        painter.circle_filled(
            center,
            radius + 2.2,
            Color32::from_rgba_unmultiplied(ring_color.r(), ring_color.g(), ring_color.b(), (42.0 * hover_t) as u8),
        );
    }

    // Inner circular surface
    let bg_fill = lerp_color(BG_ELEVATED, Color32::from_rgb(38, 49, 74), hover_t);
    painter.circle_filled(center, radius, bg_fill);

    // Base track ring
    let track_col = if app.show_downloads_popover {
        Color32::from_rgba_unmultiplied(ring_color.r(), ring_color.g(), ring_color.b(), 140)
    } else {
        lerp_color(BORDER_SUBTLE, Color32::from_rgb(76, 94, 132), hover_t)
    };
    painter.circle_stroke(center, radius - 1.2, Stroke::new(2.2, track_col));

    // Smooth circular progress arc starting at 12 o'clock
    if anim_frac > 0.005 {
        let arc_r = radius - 1.2;
        let stroke_w = 2.6;
        let segments = 56usize;
        let steps = ((segments as f32) * anim_frac).ceil().max(2.0) as usize;
        let mut pts = Vec::with_capacity(steps + 1);
        for i in 0..=steps {
            let f = (i as f32) / (steps as f32);
            let angle = -FRAC_PI_2 + f * anim_frac * TAU;
            pts.push(Pos2::new(
                center.x + arc_r * angle.cos(),
                center.y + arc_r * angle.sin(),
            ));
        }
        painter.add(Shape::line(pts.clone(), Stroke::new(stroke_w, ring_color)));
        if let Some(&first) = pts.first() {
            painter.circle_filled(first, stroke_w * 0.48, ring_color);
        }
        if let Some(&last) = pts.last() {
            painter.circle_filled(last, stroke_w * 0.48, ring_color);
        }
    }

    // Center glyph: live % when downloading, check when complete, vector download arrow otherwise
    if is_active {
        let pct_txt = format!("{:.0}%", dl.pct.clamp(0.0, 99.9));
        painter.text(
            center,
            Align2::CENTER_CENTER,
            pct_txt,
            egui::FontId::proportional(9.2),
            Color32::WHITE,
        );
    } else if all_done {
        let check_col = ACCENT_GREEN;
        let p0 = center + Vec2::new(-4.5, 0.2);
        let p1 = center + Vec2::new(-1.2, 3.6);
        let p2 = center + Vec2::new(4.8, -3.4);
        painter.line_segment([p0, p1], Stroke::new(2.0, check_col));
        painter.line_segment([p1, p2], Stroke::new(2.0, check_col));
    } else {
        let icon_col = if has_failed {
            ACCENT_RED
        } else if has_paused {
            ACCENT_AMBER
        } else {
            lerp_color(TEXT_MUTED, Color32::WHITE, hover_t)
        };
        // Vector download arrow + base tray
        let top = center + Vec2::new(0.0, -5.2);
        let tip = center + Vec2::new(0.0, 2.2);
        painter.line_segment([top, tip], Stroke::new(1.8, icon_col));
        painter.line_segment([tip, tip + Vec2::new(-3.4, -3.3)], Stroke::new(1.8, icon_col));
        painter.line_segment([tip, tip + Vec2::new(3.4, -3.3)], Stroke::new(1.8, icon_col));
        painter.line_segment(
            [center + Vec2::new(-4.6, 5.2), center + Vec2::new(4.6, 5.2)],
            Stroke::new(1.8, icon_col),
        );
    }

    // Corner badge: active count (if > 1) or status dot for failed/paused
    if active_count > 1 {
        let badge_c = Pos2::new(rect.right() - 4.0, rect.bottom() - 4.0);
        painter.circle_filled(badge_c, 6.8, BG_PANEL);
        painter.circle_filled(badge_c, 5.6, ACCENT_BLUE);
        painter.text(
            badge_c,
            Align2::CENTER_CENTER,
            format!("{active_count}"),
            egui::FontId::proportional(8.5),
            Color32::WHITE,
        );
    } else if !is_active && (has_failed || has_paused) {
        let dot_c = Pos2::new(rect.right() - 4.5, rect.top() + 4.5);
        let dot_col = if has_failed { ACCENT_RED } else { ACCENT_AMBER };
        painter.circle_filled(dot_c, 4.5, BG_PANEL);
        painter.circle_filled(dot_c, 3.2, dot_col);
    }

    (hovered, clicked)
}

/// Renders either the quick-view hover card OR the full interactive detailed breakdown popover.
pub fn render_downloads_overlays(
    app: &mut ClipForgeApp,
    ctx: &egui::Context,
    circle_hovered: bool,
    circle_clicked: bool,
) {
    // Detailed click-to-open breakdown panel
    if app.show_downloads_popover {
        if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
            app.show_downloads_popover = false;
            return;
        }
        render_detailed_popover(app, ctx, circle_clicked);
        return;
    }

    // Hover quick-view card (non-interactive tooltip anchored under the top-right circle)
    if circle_hovered {
        render_hover_quick_view(app, ctx);
    }
}

fn render_hover_quick_view(app: &ClipForgeApp, ctx: &egui::Context) {
    let dl = &app.gen_status.downloads;
    let ready_cnt = app.gen_status.models.values().filter(|m| m.ready).count();
    let total_cnt = app.gen_status.models.len();

    egui::Area::new(egui::Id::new("downloads_hover_quick_view"))
        .order(Order::Tooltip)
        .anchor(Align2::RIGHT_TOP, Vec2::new(-12.0, 52.0))
        .interactable(false)
        .show(ctx, |ui| {
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(15, 20, 32, 248))
                .stroke(Stroke::new(1.1, BORDER_SUBTLE))
                .corner_radius(CornerRadius::same(12))
                .inner_margin(Margin::same(12))
                .show(ui, |ui| {
                    ui.set_width(292.0);
                    if dl.active_count > 0 {
                        ui.horizontal(|ui| {
                            ui.label(
                                RichText::new(format!(
                                    "⬇ Installing ({} active)",
                                    dl.active_count
                                ))
                                .strong()
                                .size(12.5)
                                .color(Color32::WHITE),
                            );
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                ui.label(
                                    RichText::new(format!("{:.1}%", dl.pct))
                                        .strong()
                                        .monospace()
                                        .size(12.5)
                                        .color(ACCENT_CYAN),
                                );
                            });
                        });

                        ui.add_space(5.0);
                        animated_progress_bar(
                            ui,
                            "dl_hover_overall",
                            (dl.pct as f32) / 100.0,
                            &format!(
                                "{} / {}",
                                format_bytes(dl.downloaded_bytes),
                                format_bytes(dl.total_bytes)
                            ),
                            ACCENT_CYAN,
                        );

                        ui.add_space(6.0);
                        ui.horizontal(|ui| {
                            ui.label(
                                RichText::new(format!("⚡ {}", format_speed(dl.speed_mbps)))
                                    .size(11.0)
                                    .color(TEXT_PRIMARY),
                            );
                            ui.label(RichText::new("·").color(TEXT_MUTED));
                            ui.label(
                                RichText::new(format!(
                                    "⏱ {} left",
                                    format_eta(dl.eta_sec, "downloading")
                                ))
                                .size(11.0)
                                .color(TEXT_MUTED),
                            );
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                ui.label(
                                    RichText::new(format!(
                                        "{} left",
                                        format_bytes(dl.remaining_bytes)
                                    ))
                                    .size(10.5)
                                    .color(TEXT_MUTED),
                                );
                            });
                        });

                        let active_items: Vec<&DownloadCenterItem> = dl
                            .items
                            .iter()
                            .filter(|i| i.status == "downloading")
                            .collect();
                        if !active_items.is_empty() {
                            ui.add_space(6.0);
                            ui.separator();
                            ui.add_space(4.0);
                            for item in active_items.iter().take(3) {
                                ui.horizontal(|ui| {
                                    ui.label(
                                        RichText::new(truncate_str(&item.name, 26))
                                            .size(11.0)
                                            .color(TEXT_PRIMARY),
                                    );
                                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                        ui.label(
                                            RichText::new(format!("{:.0}%", item.pct))
                                                .size(10.5)
                                                .monospace()
                                                .color(ACCENT_CYAN),
                                        );
                                    });
                                });
                            }
                            if active_items.len() > 3 {
                                ui.label(
                                    RichText::new(format!(
                                        "+{} more in progress...",
                                        active_items.len() - 3
                                    ))
                                    .size(10.5)
                                    .color(TEXT_MUTED),
                                );
                            }
                        }

                        ui.add_space(6.0);
                        ui.label(
                            RichText::new("Click circle for full breakdown")
                                .size(10.0)
                                .color(TEXT_MUTED),
                        );
                    } else {
                        ui.horizontal(|ui| {
                            let (title, col) = if dl.failed_count > 0 {
                                (
                                    format!("⚠ {} download failed", dl.failed_count),
                                    ACCENT_RED,
                                )
                            } else if dl.canceled_count > 0 {
                                (
                                    format!("⏸ {} download paused", dl.canceled_count),
                                    ACCENT_AMBER,
                                )
                            } else if dl.completed_count > 0 {
                                (
                                    format!("✓ {} install complete", dl.completed_count),
                                    ACCENT_GREEN,
                                )
                            } else {
                                ("⬇ Downloads".to_string(), Color32::WHITE)
                            };
                            ui.label(RichText::new(title).strong().size(12.5).color(col));
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                ui.label(
                                    RichText::new(format!("{ready_cnt}/{total_cnt} ready"))
                                        .size(10.5)
                                        .color(TEXT_MUTED),
                                );
                            });
                        });
                        ui.add_space(4.0);
                        let sub = if dl.items.is_empty() {
                            "No active downloads. Click to view details or install packs."
                        } else {
                            "Click circle for full download history & breakdown."
                        };
                        ui.label(RichText::new(sub).size(11.0).color(TEXT_MUTED));
                    }
                });
        });
}

fn render_detailed_popover(app: &mut ClipForgeApp, ctx: &egui::Context, circle_clicked: bool) {
    let dl = app.gen_status.downloads.clone();
    let ready_cnt = app.gen_status.models.values().filter(|m| m.ready).count();
    let total_cnt = app.gen_status.models.len();
    let finished_cnt = dl.completed_count + dl.failed_count + dl.canceled_count;

    let mut close_now = false;
    let mut clear_finished = false;
    let mut open_models = false;
    let mut open_civitai = false;
    let mut cancel_model_ids: Vec<String> = Vec::new();
    let mut cancel_civitai_ids: Vec<String> = Vec::new();
    let mut retry_model_ids: Vec<String> = Vec::new();

    let area_resp = egui::Area::new(egui::Id::new("downloads_detail_popover"))
        .order(Order::Foreground)
        .anchor(Align2::RIGHT_TOP, Vec2::new(-12.0, 52.0))
        .show(ctx, |ui| {
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(15, 19, 30, 252))
                .stroke(Stroke::new(1.2, Color32::from_rgb(52, 66, 98)))
                .corner_radius(CornerRadius::same(13))
                .inner_margin(Margin::same(14))
                .show(ui, |ui| {
                    ui.set_width(388.0);

                    // Header Row
                    ui.horizontal(|ui| {
                        ui.label(
                            RichText::new("⬇ Downloads & Installs")
                                .strong()
                                .size(14.0)
                                .color(Color32::WHITE),
                        );
                        if dl.active_count > 0 {
                            pulsing_status_pill(
                                ui,
                                &format!("{} active", dl.active_count),
                                ACCENT_CYAN,
                                true,
                            );
                        } else if dl.failed_count > 0 {
                            badge(ui, &format!("{} failed", dl.failed_count), ACCENT_RED);
                        } else if dl.completed_count > 0 {
                            badge(ui, "Up to date", ACCENT_GREEN);
                        } else {
                            badge(ui, "Idle", TEXT_MUTED);
                        }

                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            if ui
                                .small_button("✕")
                                .on_hover_text("Close (Esc)")
                                .clicked()
                            {
                                close_now = true;
                            }
                            if finished_cnt > 0
                                && ui
                                    .small_button("Clear done")
                                    .on_hover_text("Clear completed, paused & failed entries")
                                    .clicked()
                            {
                                clear_finished = true;
                            }
                        });
                    });

                    ui.add_space(8.0);

                    // Overall Telemetry Dashboard (when active downloads exist)
                    if dl.active_count > 0 {
                        card_frame().show(ui, |ui| {
                            ui.horizontal(|ui| {
                                ui.label(
                                    RichText::new("Overall Progress")
                                        .size(11.5)
                                        .strong()
                                        .color(TEXT_PRIMARY),
                                );
                                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                    ui.label(
                                        RichText::new(format!("{:.1}%", dl.pct))
                                            .size(13.0)
                                            .strong()
                                            .monospace()
                                            .color(ACCENT_CYAN),
                                    );
                                });
                            });
                            ui.add_space(5.0);
                            animated_progress_bar(
                                ui,
                                "dl_pop_overall",
                                (dl.pct as f32) / 100.0,
                                &format!(
                                    "{} of {}",
                                    format_bytes(dl.downloaded_bytes),
                                    format_bytes(dl.total_bytes)
                                ),
                                ACCENT_CYAN,
                            );
                            ui.add_space(8.0);

                            // 2x2 Breakdown Metrics Grid: Speed, Est. Time, Downloaded, Remaining
                            let tile_w = (ui.available_width() - 8.0) * 0.5;
                            egui::Grid::new("dl_overall_metrics_grid")
                                .num_columns(2)
                                .spacing(Vec2::new(8.0, 8.0))
                                .show(ui, |ui| {
                                    metric_tile(
                                        ui,
                                        tile_w,
                                        "SPEED",
                                        &format_speed(dl.speed_mbps),
                                        ACCENT_CYAN,
                                    );
                                    metric_tile(
                                        ui,
                                        tile_w,
                                        "EST. TIME",
                                        &format_eta(dl.eta_sec, "downloading"),
                                        ACCENT_BLUE,
                                    );
                                    ui.end_row();
                                    metric_tile(
                                        ui,
                                        tile_w,
                                        "DOWNLOADED",
                                        &format_bytes(dl.downloaded_bytes),
                                        ACCENT_GREEN,
                                    );
                                    metric_tile(
                                        ui,
                                        tile_w,
                                        "REMAINING",
                                        &format_bytes(dl.remaining_bytes),
                                        ACCENT_AMBER,
                                    );
                                    ui.end_row();
                                });
                        });
                        ui.add_space(8.0);
                    }

                    // Per-Item Breakdown List
                    if dl.items.is_empty() {
                        card_frame_soft().show(ui, |ui| {
                            ui.vertical_centered(|ui| {
                                ui.add_space(10.0);
                                ui.label(
                                    RichText::new("No active or recent downloads")
                                        .strong()
                                        .size(12.5)
                                        .color(TEXT_PRIMARY),
                                );
                                ui.add_space(3.0);
                                ui.label(
                                    RichText::new(format!(
                                        "{ready_cnt} of {total_cnt} local AI engines are installed and ready."
                                    ))
                                    .size(11.0)
                                    .color(TEXT_MUTED),
                                );
                                ui.add_space(10.0);
                            });
                        });
                    } else {
                        egui::ScrollArea::vertical()
                            .id_salt("dl_detail_items_scroll")
                            .max_height(280.0)
                            .auto_shrink([false, true])
                            .show(ui, |ui| {
                                for item in &dl.items {
                                    render_download_item_card(
                                        ui,
                                        item,
                                        &mut cancel_model_ids,
                                        &mut cancel_civitai_ids,
                                        &mut retry_model_ids,
                                    );
                                    ui.add_space(6.0);
                                }
                            });
                    }

                    ui.add_space(8.0);
                    ui.separator();
                    ui.add_space(6.0);

                    // Footer Quick Actions
                    ui.horizontal(|ui| {
                        if ui.button("📦 Setup & Packs").clicked() {
                            open_models = true;
                        }
                        if ui.button("✨ Get Styles").clicked() {
                            open_civitai = true;
                        }
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            ui.label(
                                RichText::new(format!("{ready_cnt}/{total_cnt} ready"))
                                    .size(10.5)
                                    .color(TEXT_MUTED),
                            );
                        });
                    });
                });
        });

    // Click outside popover & circle closes it cleanly
    if !circle_clicked && ctx.input(|i| i.pointer.any_pressed()) {
        if let Some(pos) = ctx.input(|i| i.pointer.interact_pos()) {
            let inside_popover = area_resp.response.rect.contains(pos);
            let inside_circle = app
                .downloads_circle_rect
                .map(|r| r.contains(pos))
                .unwrap_or(false);
            if !inside_popover && !inside_circle {
                close_now = true;
            }
        }
    }

    if close_now {
        app.show_downloads_popover = false;
    }
    if clear_finished {
        app.api.send(ApiCommand::ClearFinishedDownloads);
    }
    if open_models {
        app.show_downloads_popover = false;
        app.show_models_modal = true;
        app.api.send(ApiCommand::RefreshGenStatus);
    }
    if open_civitai {
        app.show_downloads_popover = false;
        app.show_civitai_modal = true;
        app.api.send(ApiCommand::RefreshGenStatus);
    }
    for mid in cancel_model_ids {
        app.api.send(ApiCommand::CancelDownload(mid));
    }
    for cid in cancel_civitai_ids {
        app.api.send(ApiCommand::CancelCivitai(cid));
    }
    for mid in retry_model_ids {
        app.api.send(ApiCommand::DownloadModel(mid));
    }
}

fn metric_tile(ui: &mut egui::Ui, width: f32, label: &str, value: &str, accent: Color32) {
    Frame::new()
        .fill(BG_ROOT)
        .stroke(Stroke::new(1.0, BORDER_SUBTLE))
        .corner_radius(CornerRadius::same(8))
        .inner_margin(Margin::symmetric(9, 6))
        .show(ui, |ui| {
            ui.set_width((width - 20.0).max(80.0));
            ui.label(RichText::new(label).size(9.5).strong().color(TEXT_MUTED));
            ui.label(
                RichText::new(value)
                    .size(13.0)
                    .strong()
                    .monospace()
                    .color(accent),
            );
        });
}

fn render_download_item_card(
    ui: &mut egui::Ui,
    item: &DownloadCenterItem,
    cancel_model_ids: &mut Vec<String>,
    cancel_civitai_ids: &mut Vec<String>,
    retry_model_ids: &mut Vec<String>,
) {
    let (kind_lbl, kind_col) = kind_badge(&item.kind);
    let (st_lbl, st_col) = status_badge(&item.status);
    let is_active = item.status == "downloading";

    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(
                RichText::new(truncate_str(&item.name, 26))
                    .strong()
                    .size(12.0)
                    .color(Color32::WHITE),
            );
            badge(ui, kind_lbl, kind_col);
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                badge(ui, st_lbl, st_col);
            });
        });

        if !item.subtitle.is_empty() {
            ui.label(
                RichText::new(truncate_str(&item.subtitle, 54))
                    .size(10.5)
                    .color(TEXT_MUTED),
            );
        }

        ui.add_space(4.0);
        if is_active {
            animated_progress_bar(
                ui,
                &format!("dl_item_{}_{}", item.kind, item.id),
                (item.pct as f32) / 100.0,
                &format!("{:.1}%", item.pct),
                ACCENT_CYAN,
            );
        } else {
            let frac = if item.status == "completed" {
                1.0
            } else {
                ((item.pct as f32) / 100.0).clamp(0.0, 1.0)
            };
            let (bar_r, _) =
                ui.allocate_exact_size(Vec2::new(ui.available_width().max(100.0), 8.0), Sense::hover());
            let p = ui.painter_at(bar_r);
            p.rect_filled(bar_r, 4.0, BG_ROOT);
            if frac > 0.005 {
                p.rect_filled(
                    Rect::from_min_size(bar_r.min, Vec2::new(bar_r.width() * frac, bar_r.height())),
                    4.0,
                    st_col,
                );
            }
        }

        ui.add_space(4.0);
        ui.horizontal(|ui| {
            let metrics_txt = if is_active {
                format!(
                    "{} / {}  ·  {} left  ·  {}  ·  ETA {}",
                    format_bytes(item.downloaded_bytes),
                    format_bytes(item.total_bytes),
                    format_bytes(item.remaining_bytes),
                    format_speed(item.speed_mbps),
                    format_eta(item.eta_sec, &item.status),
                )
            } else if item.status == "completed" {
                format!("Installed · {}", format_bytes(item.total_bytes.max(item.downloaded_bytes)))
            } else {
                format!(
                    "{} / {} · {} left",
                    format_bytes(item.downloaded_bytes),
                    format_bytes(item.total_bytes),
                    format_bytes(item.remaining_bytes),
                )
            };
            ui.label(RichText::new(metrics_txt).size(10.2).color(TEXT_MUTED));

            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if item.can_cancel {
                    if ui.small_button("⏸ Pause").clicked() {
                        if item.kind == "civitai" {
                            cancel_civitai_ids.push(item.id.clone());
                        } else if item.kind == "model" {
                            cancel_model_ids.push(item.id.clone());
                        }
                    }
                } else if item.can_retry && item.kind == "model" {
                    if ui.small_button("▶ Resume").clicked() {
                        retry_model_ids.push(item.id.clone());
                    }
                }
            });
        });

        if let Some(err) = &item.error {
            if !err.is_empty() {
                ui.add_space(2.0);
                ui.label(
                    RichText::new(truncate_str(err, 90))
                        .size(10.0)
                        .color(ACCENT_RED),
                );
            }
        }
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formats_bytes_speed_and_eta() {
        assert_eq!(format_bytes(512), "512 B");
        assert_eq!(format_bytes(1024 * 50), "50 KB");
        assert_eq!(format_bytes(1024 * 1024 * 25), "25.0 MB");
        assert_eq!(format_bytes(1024 * 1024 * 1024 * 3), "3.00 GB");

        assert_eq!(format_speed(0.0), "—");
        assert_eq!(format_speed(0.5), "512 KB/s");
        assert_eq!(format_speed(24.6), "24.6 MB/s");

        assert_eq!(format_eta(Some(0.4), "downloading"), "< 1s");
        assert_eq!(format_eta(Some(45.0), "downloading"), "45s");
        assert_eq!(format_eta(Some(125.0), "downloading"), "2m 05s");
        assert_eq!(format_eta(Some(3720.0), "downloading"), "1h 02m");
        assert_eq!(format_eta(None, "downloading"), "Estimating...");
        assert_eq!(format_eta(Some(0.0), "completed"), "Done");
    }
}
