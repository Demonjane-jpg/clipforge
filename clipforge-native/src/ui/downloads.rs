use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::models::{DownloadCenterItem, DownloadHistoryEntry};
use crate::theme::*;
use egui::{
    Align, Align2, Color32, CornerRadius, Frame, Layout, Margin, Order, Pos2, Rect, RichText,
    Sense, Shape, Stroke, Vec2,
};
use serde_json::json;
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
    match status {
        "completed" => return "Done".to_string(),
        "paused" => return "Paused".to_string(),
        "canceled" => return "Canceled".to_string(),
        "failed" => return "Failed".to_string(),
        "queued" => return "Queued".to_string(),
        "retrying" => return "Reconnecting…".to_string(),
        "extracting" => return "Extracting…".to_string(),
        "verifying" => return "Verifying…".to_string(),
        "installing" => return "Installing…".to_string(),
        _ => {}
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

fn format_duration_short(sec: f64) -> String {
    if sec < 1.0 {
        "< 1s".to_string()
    } else if sec < 60.0 {
        format!("{:.0}s", sec)
    } else {
        let total = sec.round() as u64;
        format!("{}m {:02}s", total / 60, total % 60)
    }
}

fn kind_badge(kind: &str) -> (&'static str, Color32) {
    match kind {
        "civitai" => ("Style", ACCENT_PURPLE),
        "ollama" => ("Director", ACCENT_CYAN),
        "dependency" => ("Deps", ACCENT_INDIGO),
        _ => ("Engine", ACCENT_BLUE),
    }
}

fn status_badge(status: &str) -> (&'static str, Color32) {
    match status {
        "downloading" => ("Downloading", ACCENT_CYAN),
        "extracting" => ("Extracting", ACCENT_PURPLE),
        "verifying" => ("Verifying", ACCENT_INDIGO),
        "installing" => ("Installing", ACCENT_BLUE),
        "queued" => ("Queued", TEXT_MUTED),
        "retrying" => ("Retrying", ACCENT_AMBER),
        "paused" => ("Paused", ACCENT_AMBER),
        "completed" => ("Installed", ACCENT_GREEN),
        "canceled" => ("Canceled", TEXT_MUTED),
        "failed" => ("Failed", ACCENT_RED),
        _ => ("Idle", TEXT_MUTED),
    }
}

/// Renders the circular Downloads progress button in the top-right header bar.
/// Returns `(hovered, clicked_this_frame)`.
pub fn render_downloads_circle(app: &mut ClipForgeApp, ui: &mut egui::Ui) -> (bool, bool) {
    let dl = &app.gen_status.downloads;
    let live_count = dl.active_count + dl.queued_count + dl.retrying_count;
    let is_active = dl.active_count > 0;
    let has_failed = dl.failed_count > 0;
    let has_paused_or_retry = dl.paused_count > 0 || dl.retrying_count > 0;
    let has_disk_warn = dl.disk.insufficient_space || dl.disk.low_space;
    let shutdown_cd = dl.shutdown.countdown_active;
    let all_done = live_count == 0 && dl.completed_count > 0 && !has_failed && dl.paused_count == 0;
    let in_post_stage = dl
        .items
        .iter()
        .any(|i| matches!(i.status.as_str(), "extracting" | "verifying" | "installing"));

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

    let target_frac = if live_count > 0 {
        ((dl.pct as f32) / 100.0).clamp(0.02, 1.0)
    } else if all_done {
        1.0
    } else {
        0.0
    };
    let anim_frac = smooth_value(ui.ctx(), ui.id().with("dl_circle_pct"), target_frac, 10.0);

    let ring_color = if shutdown_cd || has_failed || dl.disk.insufficient_space {
        ACCENT_RED
    } else if in_post_stage {
        ACCENT_PURPLE
    } else if is_active {
        ACCENT_CYAN
    } else if has_paused_or_retry || has_disk_warn {
        ACCENT_AMBER
    } else if all_done {
        ACCENT_GREEN
    } else {
        ACCENT_BLUE
    };

    let center = rect.center() + Vec2::new(0.0, press_t * 0.8);
    let radius = 14.5;
    let painter = ui.painter();

    if is_active || shutdown_cd {
        let t = ui.ctx().input(|i| i.time);
        ui.ctx().request_repaint();
        let pulse = (0.55 + 0.45 * (t * 2.8).sin() as f32).clamp(0.25, 1.0);
        let halo_alpha = (42.0 * pulse + 28.0 * hover_t).min(95.0) as u8;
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

    let bg_fill = lerp_color(BG_ELEVATED, Color32::from_rgb(38, 49, 74), hover_t);
    painter.circle_filled(center, radius, bg_fill);

    let track_col = if app.show_downloads_popover {
        Color32::from_rgba_unmultiplied(ring_color.r(), ring_color.g(), ring_color.b(), 140)
    } else {
        lerp_color(BORDER_SUBTLE, Color32::from_rgb(76, 94, 132), hover_t)
    };
    painter.circle_stroke(center, radius - 1.2, Stroke::new(2.2, track_col));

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

    if shutdown_cd {
        let sec = dl.shutdown.countdown_sec.unwrap_or(0.0).ceil() as u64;
        painter.text(
            center,
            Align2::CENTER_CENTER,
            format!("{sec}s"),
            egui::FontId::proportional(9.0),
            Color32::WHITE,
        );
    } else if live_count > 0 {
        let pct_txt = format!("{:.0}%", dl.pct.clamp(0.0, 99.9));
        painter.text(
            center,
            Align2::CENTER_CENTER,
            pct_txt,
            egui::FontId::proportional(9.2),
            Color32::WHITE,
        );
    } else if all_done {
        let p0 = center + Vec2::new(-4.5, 0.2);
        let p1 = center + Vec2::new(-1.2, 3.6);
        let p2 = center + Vec2::new(4.8, -3.4);
        painter.line_segment([p0, p1], Stroke::new(2.0, ACCENT_GREEN));
        painter.line_segment([p1, p2], Stroke::new(2.0, ACCENT_GREEN));
    } else {
        let icon_col = if has_failed {
            ACCENT_RED
        } else if has_paused_or_retry || has_disk_warn {
            ACCENT_AMBER
        } else {
            lerp_color(TEXT_MUTED, Color32::WHITE, hover_t)
        };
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

    if live_count > 1 {
        let badge_c = Pos2::new(rect.right() - 4.0, rect.bottom() - 4.0);
        painter.circle_filled(badge_c, 6.8, BG_PANEL);
        painter.circle_filled(badge_c, 5.6, ACCENT_BLUE);
        painter.text(
            badge_c,
            Align2::CENTER_CENTER,
            format!("{live_count}"),
            egui::FontId::proportional(8.5),
            Color32::WHITE,
        );
    } else if live_count == 0 && (has_failed || has_paused_or_retry || has_disk_warn) {
        let dot_c = Pos2::new(rect.right() - 4.5, rect.top() + 4.5);
        let dot_col = if has_failed || dl.disk.insufficient_space {
            ACCENT_RED
        } else {
            ACCENT_AMBER
        };
        painter.circle_filled(dot_c, 4.5, BG_PANEL);
        painter.circle_filled(dot_c, 3.2, dot_col);
    }

    (hovered, clicked)
}

/// Renders either the quick-view hover card OR the full interactive Download Manager popover.
pub fn render_downloads_overlays(
    app: &mut ClipForgeApp,
    ctx: &egui::Context,
    circle_hovered: bool,
    circle_clicked: bool,
) {
    if app.show_downloads_popover {
        if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
            app.show_downloads_popover = false;
            return;
        }
        render_detailed_popover(app, ctx, circle_clicked);
        return;
    }

    if circle_hovered {
        render_hover_quick_view(app, ctx);
    }
}

fn render_hover_quick_view(app: &ClipForgeApp, ctx: &egui::Context) {
    let dl = &app.gen_status.downloads;
    let ready_cnt = app.gen_status.models.values().filter(|m| m.ready).count();
    let total_cnt = app.gen_status.models.len();
    let live_count = dl.active_count + dl.queued_count + dl.retrying_count;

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
                    ui.set_width(305.0);

                    if dl.shutdown.countdown_active {
                        let sec = dl.shutdown.countdown_sec.unwrap_or(0.0).ceil() as u64;
                        ui.label(
                            RichText::new(format!("⏻ PC shutting down in {sec}s — click to cancel"))
                                .strong()
                                .size(12.0)
                                .color(ACCENT_RED),
                        );
                        ui.add_space(4.0);
                    }

                    if live_count > 0 {
                        ui.horizontal(|ui| {
                            let hdr = if dl.queued_count > 0 {
                                format!("⬇ {} active · {} queued", dl.active_count, dl.queued_count)
                            } else {
                                format!("⬇ Installing ({} active)", dl.active_count.max(1))
                            };
                            ui.label(RichText::new(hdr).strong().size(12.5).color(Color32::WHITE));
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
                                    "⏱ {}",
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

                        let live_items: Vec<&DownloadCenterItem> = dl
                            .items
                            .iter()
                            .filter(|i| {
                                matches!(
                                    i.status.as_str(),
                                    "downloading" | "extracting" | "verifying" | "installing" | "retrying" | "queued"
                                )
                            })
                            .collect();
                        if !live_items.is_empty() {
                            ui.add_space(6.0);
                            ui.separator();
                            ui.add_space(4.0);
                            for item in live_items.iter().take(3) {
                                ui.horizontal(|ui| {
                                    ui.label(
                                        RichText::new(truncate_str(&item.name, 24))
                                            .size(11.0)
                                            .color(TEXT_PRIMARY),
                                    );
                                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                        let right_txt = match item.status.as_str() {
                                            "downloading" => format!("{:.0}%", item.pct),
                                            other => status_badge(other).0.to_string(),
                                        };
                                        ui.label(
                                            RichText::new(right_txt)
                                                .size(10.5)
                                                .monospace()
                                                .color(status_badge(&item.status).1),
                                        );
                                    });
                                });
                            }
                            if live_items.len() > 3 {
                                ui.label(
                                    RichText::new(format!("+{} more in queue…", live_items.len() - 3))
                                        .size(10.5)
                                        .color(TEXT_MUTED),
                                );
                            }
                        }

                        if dl.settings.speed_limit_mbps > 0.0 || dl.shutdown.enabled {
                            ui.add_space(4.0);
                            let mut tags = Vec::new();
                            if dl.settings.speed_limit_mbps > 0.0 {
                                tags.push(format!("Cap: {:.0} MB/s", dl.settings.speed_limit_mbps));
                            }
                            if dl.shutdown.enabled {
                                tags.push("⏻ Auto-shutdown ON".into());
                            }
                            ui.label(RichText::new(tags.join(" · ")).size(10.0).color(ACCENT_AMBER));
                        }

                        if let Some(warn) = &dl.disk.warning_message {
                            ui.add_space(4.0);
                            ui.label(
                                RichText::new(format!("⚠ {}", truncate_str(warn, 70)))
                                    .size(10.0)
                                    .color(if dl.disk.insufficient_space { ACCENT_RED } else { ACCENT_AMBER }),
                            );
                        }

                        ui.add_space(5.0);
                        ui.label(
                            RichText::new("Click circle for full breakdown & controls")
                                .size(10.0)
                                .color(TEXT_MUTED),
                        );
                    } else {
                        ui.horizontal(|ui| {
                            let (title, col) = if dl.failed_count > 0 {
                                (format!("⚠ {} download failed", dl.failed_count), ACCENT_RED)
                            } else if dl.paused_count > 0 {
                                (format!("⏸ {} download paused", dl.paused_count), ACCENT_AMBER)
                            } else if dl.completed_count > 0 {
                                (format!("✓ {} install complete", dl.completed_count), ACCENT_GREEN)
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
                        if let Some(warn) = &dl.disk.warning_message {
                            ui.add_space(3.0);
                            ui.label(RichText::new(format!("⚠ {warn}")).size(10.2).color(ACCENT_AMBER));
                        }
                        ui.add_space(4.0);
                        ui.label(
                            RichText::new("Click circle to manage queue, history & download settings.")
                                .size(10.8)
                                .color(TEXT_MUTED),
                        );
                    }
                });
        });
}

fn render_detailed_popover(app: &mut ClipForgeApp, ctx: &egui::Context, circle_clicked: bool) {
    let dl = app.gen_status.downloads.clone();
    let ready_cnt = app.gen_status.models.values().filter(|m| m.ready).count();
    let total_cnt = app.gen_status.models.len();
    let live_count = dl.active_count + dl.queued_count + dl.retrying_count;
    let finished_cnt = dl.completed_count + dl.failed_count + dl.canceled_count;

    let mut close_now = false;
    let mut open_models = false;
    let mut open_civitai = false;
    let mut pending_cmds: Vec<ApiCommand> = Vec::new();
    let mut picked_folder: Option<String> = None;

    let area_resp = egui::Area::new(egui::Id::new("downloads_detail_popover"))
        .order(Order::Foreground)
        .anchor(Align2::RIGHT_TOP, Vec2::new(-12.0, 52.0))
        .show(ctx, |ui| {
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(15, 19, 30, 253))
                .stroke(Stroke::new(1.2, Color32::from_rgb(52, 66, 98)))
                .corner_radius(CornerRadius::same(13))
                .inner_margin(Margin::same(14))
                .show(ui, |ui| {
                    ui.set_width(432.0);

                    // 1. Header Row
                    ui.horizontal(|ui| {
                        ui.label(
                            RichText::new("⬇ Download Manager")
                                .strong()
                                .size(14.0)
                                .color(Color32::WHITE),
                        );
                        if live_count > 0 {
                            pulsing_status_pill(
                                ui,
                                &format!("{} active", dl.active_count.max(1)),
                                ACCENT_CYAN,
                                true,
                            );
                        } else if dl.failed_count > 0 {
                            badge(ui, &format!("{} failed", dl.failed_count), ACCENT_RED);
                        } else if dl.paused_count > 0 {
                            badge(ui, &format!("{} paused", dl.paused_count), ACCENT_AMBER);
                        } else if dl.completed_count > 0 {
                            badge(ui, "Up to date", ACCENT_GREEN);
                        } else {
                            badge(ui, "Idle", TEXT_MUTED);
                        }

                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            if ui.small_button("✕").on_hover_text("Close (Esc)").clicked() {
                                close_now = true;
                            }
                            if app.downloads_tab == 0
                                && finished_cnt > 0
                                && ui
                                    .small_button("Clear done")
                                    .on_hover_text("Remove completed, failed & canceled items from queue")
                                    .clicked()
                            {
                                pending_cmds.push(ApiCommand::ClearFinishedDownloads);
                            }
                        });
                    });

                    // 2. Urgent Cancelable PC Shutdown Countdown Banner
                    if dl.shutdown.countdown_active {
                        ui.add_space(7.0);
                        let sec = dl.shutdown.countdown_sec.unwrap_or(0.0).ceil() as u64;
                        Frame::new()
                            .fill(Color32::from_rgba_unmultiplied(127, 29, 29, 210))
                            .stroke(Stroke::new(1.2, ACCENT_RED))
                            .corner_radius(CornerRadius::same(9))
                            .inner_margin(Margin::symmetric(10, 8))
                            .show(ui, |ui| {
                                ui.horizontal(|ui| {
                                    ui.label(
                                        RichText::new(format!("⏻ Shutting down computer in {sec}s…"))
                                            .strong()
                                            .size(12.0)
                                            .color(Color32::WHITE),
                                    );
                                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                        if ui.add(danger_button("Cancel Shutdown")).clicked() {
                                            pending_cmds.push(ApiCommand::SetDownloadShutdown {
                                                enabled: Some(false),
                                                cancel_countdown: true,
                                            });
                                        }
                                    });
                                });
                            });
                    }

                    // 3. Available Disk Space Warning Banner
                    if let Some(warn) = &dl.disk.warning_message {
                        ui.add_space(6.0);
                        let col = if dl.disk.insufficient_space { ACCENT_RED } else { ACCENT_AMBER };
                        Frame::new()
                            .fill(Color32::from_rgba_unmultiplied(col.r(), col.g(), col.b(), 28))
                            .stroke(Stroke::new(1.0, col))
                            .corner_radius(CornerRadius::same(8))
                            .inner_margin(Margin::symmetric(9, 6))
                            .show(ui, |ui| {
                                ui.label(RichText::new(format!("⚠ {warn}")).size(10.8).color(col));
                            });
                    }

                    ui.add_space(8.0);

                    // 4. Tab Bar: Queue | History | Settings
                    let hist_lbl = if dl.history.is_empty() {
                        "History".to_string()
                    } else {
                        format!("History ({})", dl.history.len())
                    };
                    let tab_labels = ["⬇ Queue", hist_lbl.as_str(), "⚙ Settings"];
                    if let Some(picked) = animated_segmented_bar(
                        ui,
                        "dl_popover_tabs",
                        &tab_labels,
                        app.downloads_tab,
                        ACCENT_BLUE,
                    ) {
                        app.downloads_tab = picked;
                    }

                    ui.add_space(8.0);

                    // 5. Tab Content
                    match app.downloads_tab {
                        0 => render_queue_tab(app, ui, &dl, ready_cnt, total_cnt, &mut pending_cmds),
                        1 => render_history_tab(ui, &dl.history, &mut pending_cmds),
                        _ => render_settings_tab(
                            app,
                            ui,
                            &dl,
                            &mut pending_cmds,
                            &mut picked_folder,
                        ),
                    }

                    ui.add_space(8.0);
                    ui.separator();
                    ui.add_space(6.0);

                    // 6. Footer Quick Actions + Free Space Summary
                    ui.horizontal(|ui| {
                        if ui.button("📦 Setup & Packs").clicked() {
                            open_models = true;
                        }
                        if ui.button("✨ Get Styles").clicked() {
                            open_civitai = true;
                        }
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            let free_txt = if dl.disk.total_bytes > 0 {
                                format!("{} free · {ready_cnt}/{total_cnt}", format_bytes(dl.disk.free_bytes))
                            } else {
                                format!("{ready_cnt}/{total_cnt} ready")
                            };
                            ui.label(RichText::new(free_txt).size(10.2).color(TEXT_MUTED));
                        });
                    });
                });
        });

    if let Some(dir) = picked_folder {
        app.dl_custom_dir_buf = dir.clone();
        pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({
            "custom_destination": dir
        })));
    }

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
    for cmd in pending_cmds {
        app.api.send(cmd);
    }
}

fn render_queue_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    dl: &crate::models::DownloadsSummary,
    ready_cnt: usize,
    total_cnt: usize,
    pending_cmds: &mut Vec<ApiCommand>,
) {
    let live_count = dl.active_count + dl.queued_count + dl.retrying_count;

    // Overall Progress Dashboard Card
    if live_count > 0 || dl.paused_count > 0 {
        card_frame().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new("Overall Progress")
                        .size(11.5)
                        .strong()
                        .color(TEXT_PRIMARY),
                );
                if dl.settings.speed_limit_mbps > 0.0 {
                    badge(
                        ui,
                        &format!("Cap {:.0} MB/s", dl.settings.speed_limit_mbps),
                        ACCENT_AMBER,
                    );
                }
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
            ui.add_space(7.0);

            let tile_w = (ui.available_width() - 8.0) * 0.5;
            egui::Grid::new("dl_overall_metrics_grid")
                .num_columns(2)
                .spacing(Vec2::new(8.0, 6.0))
                .show(ui, |ui| {
                    metric_tile(ui, tile_w, "SPEED", &format_speed(dl.speed_mbps), ACCENT_CYAN);
                    metric_tile(
                        ui,
                        tile_w,
                        "EST. TIME",
                        &format_eta(dl.eta_sec, if live_count > 0 { "downloading" } else { "paused" }),
                        ACCENT_BLUE,
                    );
                    ui.end_row();
                    metric_tile(ui, tile_w, "DOWNLOADED", &format_bytes(dl.downloaded_bytes), ACCENT_GREEN);
                    metric_tile(ui, tile_w, "REMAINING", &format_bytes(dl.remaining_bytes), ACCENT_AMBER);
                    ui.end_row();
                });

            ui.add_space(7.0);
            ui.horizontal(|ui| {
                if live_count > 0 && ui.small_button("⏸ Pause All").clicked() {
                    pending_cmds.push(ApiCommand::PauseAllDownloads);
                }
                if (dl.paused_count > 0 || dl.retrying_count > 0)
                    && ui.small_button("▶ Resume All").clicked()
                {
                    pending_cmds.push(ApiCommand::ResumeAllDownloads);
                }
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    let mut shut = dl.shutdown.enabled;
                    if ui
                        .checkbox(&mut shut, RichText::new("⏻ Shut down PC when done").size(10.5))
                        .on_hover_text("Arms a cancelable 60-second shutdown timer once all downloads succeed.")
                        .changed()
                    {
                        pending_cmds.push(ApiCommand::SetDownloadShutdown {
                            enabled: Some(shut),
                            cancel_countdown: !shut,
                        });
                    }
                });
            });
        });
        ui.add_space(8.0);
    }

    if dl.items.is_empty() {
        card_frame_soft().show(ui, |ui| {
            ui.vertical_centered(|ui| {
                ui.add_space(12.0);
                ui.label(
                    RichText::new("No active or queued downloads")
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
                ui.add_space(12.0);
            });
        });
    } else {
        egui::ScrollArea::vertical()
            .id_salt("dl_detail_items_scroll")
            .max_height(310.0)
            .auto_shrink([false, true])
            .show(ui, |ui| {
                for item in &dl.items {
                    render_download_item_card(app, ui, item, pending_cmds);
                    ui.add_space(6.0);
                }
            });
    }
}

fn render_stage_stepper(ui: &mut egui::Ui, item: &DownloadCenterItem) {
    let stages = [
        ("downloading", "Download"),
        ("extracting", "Extract"),
        ("verifying", "Verify"),
        ("installing", "Install"),
    ];
    let cur_idx: i32 = match item.stage.as_str() {
        "queued" => -1,
        "downloading" => 0,
        "extracting" => 1,
        "verifying" => 2,
        "installing" => 3,
        "done" => 4,
        _ => -1,
    };

    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 4.0;
        for (i, (_key, lbl)) in stages.iter().enumerate() {
            let idx = i as i32;
            let (col, prefix) = if cur_idx > idx {
                (ACCENT_GREEN, "✓ ")
            } else if cur_idx == idx {
                (status_badge(&item.status).1, "● ")
            } else {
                (Color32::from_rgb(90, 102, 128), "○ ")
            };
            ui.label(RichText::new(format!("{prefix}{lbl}")).size(9.6).color(col));
            if i < stages.len() - 1 {
                ui.label(RichText::new("›").size(9.5).color(BORDER_SUBTLE));
            }
        }
    });
}

fn render_download_item_card(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    item: &DownloadCenterItem,
    pending_cmds: &mut Vec<ApiCommand>,
) {
    let (kind_lbl, kind_col) = kind_badge(&item.kind);
    let (st_lbl, st_col) = status_badge(&item.status);
    let is_live_work = matches!(
        item.status.as_str(),
        "downloading" | "extracting" | "verifying" | "installing"
    );

    card_frame_soft().show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(
                RichText::new(truncate_str(&item.name, 26))
                    .strong()
                    .size(12.0)
                    .color(Color32::WHITE),
            );
            badge(ui, kind_lbl, kind_col);
            if item.verified {
                badge(ui, "✓ Verified", ACCENT_GREEN);
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                badge(ui, st_lbl, st_col);
            });
        });

        let detail_txt = if !item.stage_detail.is_empty() {
            &item.stage_detail
        } else {
            &item.subtitle
        };
        if !detail_txt.is_empty() {
            ui.label(
                RichText::new(truncate_str(detail_txt, 62))
                    .size(10.3)
                    .color(TEXT_MUTED),
            );
        }

        // Separate Downloading -> Extracting -> Verifying -> Installing stage bar
        render_stage_stepper(ui, item);

        ui.add_space(3.0);
        if is_live_work {
            let bar_pct = if item.status == "downloading" {
                (item.pct as f32) / 100.0
            } else {
                (item.stage_pct as f32) / 100.0
            };
            let bar_lbl = if item.status == "downloading" {
                format!("{:.1}%", item.pct)
            } else {
                format!("{} {:.0}%", st_lbl, item.stage_pct)
            };
            animated_progress_bar(
                ui,
                &format!("dl_item_{}_{}", item.kind, item.id),
                bar_pct,
                &bar_lbl,
                st_col,
            );
        } else {
            let frac = if item.status == "completed" {
                1.0
            } else {
                ((item.pct as f32) / 100.0).clamp(0.0, 1.0)
            };
            let (bar_r, _) =
                ui.allocate_exact_size(Vec2::new(ui.available_width().max(100.0), 7.0), Sense::hover());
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
        let metrics_txt = if item.status == "downloading" {
            format!(
                "{} / {}  ·  {} left  ·  {}  ·  ETA {}",
                format_bytes(item.downloaded_bytes),
                format_bytes(item.total_bytes),
                format_bytes(item.remaining_bytes),
                format_speed(item.speed_mbps),
                format_eta(item.eta_sec, &item.status),
            )
        } else if item.status == "retrying" {
            let wait_s = item.next_retry_in_sec.unwrap_or(0.0).ceil() as u64;
            format!(
                "Offline — auto-retrying in {wait_s}s (attempt {}/{}) · {} saved",
                item.retry_count,
                item.max_retries,
                format_bytes(item.downloaded_bytes),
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

        // Action Controls Row: Priority ▲▼, Pause, Resume, Retry, Cancel, Expandable Logs
        ui.add_space(3.0);
        ui.horizontal(|ui| {
            ui.spacing_mut().item_spacing.x = 4.0;

            if item.status != "completed" {
                if ui
                    .small_button("▲")
                    .on_hover_text("Move higher in download priority")
                    .clicked()
                {
                    pending_cmds.push(ApiCommand::ReorderDownload {
                        task_id: item.id.clone(),
                        direction: "up".into(),
                    });
                }
                if ui
                    .small_button("▼")
                    .on_hover_text("Move lower in download priority")
                    .clicked()
                {
                    pending_cmds.push(ApiCommand::ReorderDownload {
                        task_id: item.id.clone(),
                        direction: "down".into(),
                    });
                }
            }

            if item.can_pause && ui.small_button("⏸ Pause").clicked() {
                pending_cmds.push(ApiCommand::PauseDownload(item.id.clone()));
            }
            if item.can_resume && ui.small_button("▶ Resume").clicked() {
                pending_cmds.push(ApiCommand::ResumeDownload(item.id.clone()));
            }
            if item.can_retry && ui.small_button("↻ Retry").clicked() {
                pending_cmds.push(ApiCommand::RetryDownload(item.id.clone()));
            }
            if item.can_cancel
                && ui
                    .small_button("✕ Cancel")
                    .on_hover_text("Cancel download and remove partial .part file")
                    .clicked()
            {
                pending_cmds.push(ApiCommand::CancelDownloadTask {
                    task_id: item.id.clone(),
                    delete_partial: true,
                });
            }

            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let expanded = app.expanded_download_logs.contains(&item.id);
                let log_lbl = if expanded {
                    format!("▾ Logs ({})", item.logs.len())
                } else {
                    format!("▸ Logs ({})", item.logs.len())
                };
                if ui.small_button(log_lbl).clicked() {
                    if expanded {
                        app.expanded_download_logs.remove(&item.id);
                    } else {
                        app.expanded_download_logs.insert(item.id.clone());
                    }
                }
            });
        });

        if let Some(err) = &item.error {
            if !err.is_empty() && item.status == "failed" {
                ui.add_space(2.0);
                ui.label(RichText::new(truncate_str(err, 110)).size(10.0).color(ACCENT_RED));
            }
        }

        // Expandable Per-Item Installation Log Viewer
        if app.expanded_download_logs.contains(&item.id) {
            ui.add_space(5.0);
            Frame::new()
                .fill(BG_ROOT)
                .stroke(Stroke::new(1.0, BORDER_SUBTLE))
                .corner_radius(CornerRadius::same(6))
                .inner_margin(Margin::same(7))
                .show(ui, |ui| {
                    if item.logs.is_empty() {
                        ui.label(RichText::new("No log entries yet.").size(10.0).color(TEXT_MUTED));
                    } else {
                        egui::ScrollArea::vertical()
                            .id_salt(("dl_item_logs", &item.id))
                            .max_height(110.0)
                            .stick_to_bottom(true)
                            .show(ui, |ui| {
                                for entry in &item.logs {
                                    let lcol = match entry.level.as_str() {
                                        "error" => ACCENT_RED,
                                        "warning" => ACCENT_AMBER,
                                        "success" => ACCENT_GREEN,
                                        _ => TEXT_MUTED,
                                    };
                                    ui.label(
                                        RichText::new(format!("[{}] {}", entry.stage, entry.message))
                                            .monospace()
                                            .size(9.6)
                                            .color(lcol),
                                    );
                                }
                            });
                    }
                });
        }
    });
}

fn render_history_tab(
    ui: &mut egui::Ui,
    history: &[DownloadHistoryEntry],
    pending_cmds: &mut Vec<ApiCommand>,
) {
    if history.is_empty() {
        card_frame_soft().show(ui, |ui| {
            ui.vertical_centered(|ui| {
                ui.add_space(16.0);
                ui.label(
                    RichText::new("No completed download history yet")
                        .strong()
                        .size(12.5)
                        .color(TEXT_PRIMARY),
                );
                ui.add_space(3.0);
                ui.label(
                    RichText::new("Finished engine, CivitAI, and dependency installs will appear here.")
                        .size(10.8)
                        .color(TEXT_MUTED),
                );
                ui.add_space(16.0);
            });
        });
        return;
    }

    ui.horizontal(|ui| {
        ui.label(
            RichText::new(format!("{} completed install(s)", history.len()))
                .size(11.0)
                .color(TEXT_MUTED),
        );
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            if ui.small_button("🗑 Clear History").clicked() {
                pending_cmds.push(ApiCommand::ClearDownloadHistory);
            }
        });
    });
    ui.add_space(5.0);

    egui::ScrollArea::vertical()
        .id_salt("dl_history_scroll")
        .max_height(330.0)
        .auto_shrink([false, true])
        .show(ui, |ui| {
            for h in history {
                let (k_lbl, k_col) = kind_badge(&h.kind);
                card_frame_soft().show(ui, |ui| {
                    ui.horizontal(|ui| {
                        ui.label(
                            RichText::new(truncate_str(&h.name, 26))
                                .strong()
                                .size(11.8)
                                .color(Color32::WHITE),
                        );
                        badge(ui, k_lbl, k_col);
                        if h.verified {
                            badge(ui, "✓ Verified", ACCENT_GREEN);
                        }
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            if ui.small_button("✕").on_hover_text("Remove entry").clicked() {
                                pending_cmds.push(ApiCommand::RemoveDownloadHistoryItem(h.entry_id.clone()));
                            }
                            if !h.destination_dir.is_empty()
                                && ui
                                    .small_button("📂")
                                    .on_hover_text("Open destination folder")
                                    .clicked()
                            {
                                pending_cmds.push(ApiCommand::OpenDownloadFolder(h.destination_dir.clone()));
                            }
                        });
                    });
                    ui.label(
                        RichText::new(format!(
                            "{}  ·  {}  ·  avg {}",
                            format_bytes(h.size_bytes),
                            format_duration_short(h.duration_sec),
                            format_speed(h.avg_speed_mbps),
                        ))
                        .size(10.3)
                        .color(TEXT_MUTED),
                    );
                    if !h.destination_dir.is_empty() {
                        ui.label(
                            RichText::new(truncate_str(&h.destination_dir, 58))
                                .monospace()
                                .size(9.5)
                                .color(Color32::from_rgb(105, 118, 145)),
                        );
                    }
                });
                ui.add_space(5.0);
            }
        });
}

fn render_settings_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    dl: &crate::models::DownloadsSummary,
    pending_cmds: &mut Vec<ApiCommand>,
    picked_folder: &mut Option<String>,
) {
    let s = &dl.settings;

    egui::ScrollArea::vertical()
        .id_salt("dl_settings_scroll")
        .max_height(355.0)
        .auto_shrink([false, true])
        .show(ui, |ui| {
            // 1. Speed Limit
            card_frame_soft().show(ui, |ui| {
                ui.label(RichText::new("Download Speed Limit (MB/s)").strong().size(11.5).color(Color32::WHITE));
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    for (lbl, val) in [("Unlimited", 0.0), ("5 MB/s", 5.0), ("15 MB/s", 15.0), ("50 MB/s", 50.0)] {
                        let active = (s.speed_limit_mbps - val).abs() < 0.05;
                        let btn = egui::Button::new(RichText::new(lbl).size(10.5))
                            .fill(if active { ACCENT_BLUE } else { BG_ELEVATED });
                        if ui.add(btn).clicked() {
                            app.dl_speed_limit_buf = if val > 0.0 { format!("{val:.0}") } else { "0".into() };
                            pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({
                                "speed_limit_mbps": val
                            })));
                        }
                    }
                });
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Custom MB/s (0 = unlimited):").size(10.5).color(TEXT_MUTED));
                    ui.add(egui::TextEdit::singleline(&mut app.dl_speed_limit_buf).desired_width(64.0));
                    if ui.small_button("Apply").clicked() {
                        if let Ok(v) = app.dl_speed_limit_buf.trim().parse::<f64>() {
                            pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({
                                "speed_limit_mbps": v.max(0.0)
                            })));
                        }
                    }
                });
            });

            ui.add_space(6.0);

            // 2. Max Simultaneous Downloads
            card_frame_soft().show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.label(RichText::new("Simultaneous Downloads").strong().size(11.5).color(Color32::WHITE));
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        for n in (1usize..=4).rev() {
                            let active = s.max_concurrent == n;
                            let btn = egui::Button::new(RichText::new(format!("{n}")).strong().size(11.0))
                                .fill(if active { ACCENT_BLUE } else { BG_ELEVATED });
                            if ui.add(btn).clicked() {
                                pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({
                                    "max_concurrent": n
                                })));
                            }
                        }
                    });
                });
            });

            ui.add_space(6.0);

            // 3. Download Destination Customization
            card_frame_soft().show(ui, |ui| {
                ui.label(RichText::new("Download Destination").strong().size(11.5).color(Color32::WHITE));
                let cur_dest = if s.custom_destination.is_empty() {
                    format!("Default ({})", dl.disk.path)
                } else {
                    s.custom_destination.clone()
                };
                ui.label(RichText::new(truncate_str(&cur_dest, 56)).monospace().size(10.0).color(TEXT_MUTED));
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    if ui.small_button("📂 Browse Folder…").clicked() {
                        if let Some(path) = rfd::FileDialog::new().pick_folder() {
                            *picked_folder = Some(path.to_string_lossy().to_string());
                        }
                    }
                    if !s.custom_destination.is_empty() && ui.small_button("Reset Default").clicked() {
                        app.dl_custom_dir_buf.clear();
                        pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({
                            "custom_destination": ""
                        })));
                    }
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if dl.disk.total_bytes > 0 {
                            ui.label(
                                RichText::new(format!("{} free", format_bytes(dl.disk.free_bytes)))
                                    .size(10.2)
                                    .color(if dl.disk.low_space { ACCENT_AMBER } else { ACCENT_GREEN }),
                            );
                        }
                    });
                });
            });

            ui.add_space(6.0);

            // 4. Reliability, Integrity, Dependencies, Notifications & Shutdown Toggles
            card_frame_soft().show(ui, |ui| {
                ui.label(RichText::new("Behavior & Automation").strong().size(11.5).color(Color32::WHITE));
                ui.add_space(4.0);

                let mut verify = s.verify_integrity;
                if ui.checkbox(&mut verify, "Verify file integrity (SHA-256 + format check)").changed() {
                    pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({ "verify_integrity": verify })));
                }
                let mut auto_deps = s.auto_install_dependencies;
                if ui.checkbox(&mut auto_deps, "Auto-install missing companion dependencies").changed() {
                    pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({ "auto_install_dependencies": auto_deps })));
                }
                let mut auto_retry = s.auto_retry_on_disconnect;
                if ui.checkbox(&mut auto_retry, "Auto-retry after internet disconnection").changed() {
                    pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({ "auto_retry_on_disconnect": auto_retry })));
                }
                let mut auto_resume = s.auto_resume_on_startup;
                if ui.checkbox(&mut auto_resume, "Resume unfinished queue after restart").changed() {
                    pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({ "auto_resume_on_startup": auto_resume })));
                }
                let mut notif = s.desktop_notifications;
                if ui.checkbox(&mut notif, "Desktop notifications on finish / error").changed() {
                    pending_cmds.push(ApiCommand::UpdateDownloadSettings(json!({ "desktop_notifications": notif })));
                }

                ui.add_space(4.0);
                ui.separator();
                ui.add_space(4.0);

                let mut shut = dl.shutdown.enabled;
                if ui
                    .checkbox(&mut shut, RichText::new("⏻ Shut down PC after all tasks finish (this session)").color(ACCENT_AMBER))
                    .changed()
                {
                    pending_cmds.push(ApiCommand::SetDownloadShutdown {
                        enabled: Some(shut),
                        cancel_countdown: !shut,
                    });
                }
                ui.label(
                    RichText::new("Always shows a 60s cancelable countdown; auto-disarms on any error or restart.")
                        .size(9.8)
                        .color(TEXT_MUTED),
                );
            });
        });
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
