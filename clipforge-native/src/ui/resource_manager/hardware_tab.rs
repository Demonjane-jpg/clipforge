use crate::api::ApiCommand;
use crate::app::ClipForgeApp;
use crate::models::{DetailedGpuItem, HardwareSnapshot};
use crate::theme::*;
use crate::ui::resource_manager::{
    bar_color, fmt_mem_gb, fmt_mem_mb_opt, fmt_temp_opt, paint_multi_graph, progress_bar_slim,
    temp_color, truncate_str, vendor_color,
};
use egui::{Align, Color32, Layout, Rect, RichText, Sense, Vec2};
use serde_json::json;

pub fn render_hardware_tab(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    hw: &HardwareSnapshot,
    compact: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let det = &hw.detailed_hardware;
    let mon = &hw.monitoring;

    // Top Hardware Actions bar
    ui.horizontal_wrapped(|ui| {
        if ui.small_button("🔄 Recheck Hardware").clicked() {
            pending.push(ApiCommand::RecheckHardware);
        }
        if ui.small_button("📋 Copy Hardware Specs").clicked() {
            let gpu_s = &hw.specs.gpu_name;
            let vram_s = hw.specs.vram_total_gb.map(|g| format!("{g:.1} GB")).unwrap_or_else(|| "N/A".into());
            let cpu_s = &det.cpu.name;
            let cores_s = det.cpu.physical_cores.map(|p| format!("{p}C/{}T", det.cpu.logical_threads)).unwrap_or_else(|| format!("{}T", det.cpu.logical_threads));
            let ram_s = det.memory.total_gb.map(|g| format!("{g:.1} GB")).unwrap_or_else(|| "N/A".into());
            let txt = format!("ClipForge Hardware Specs\nGPU: {gpu_s} ({vram_s})\nCPU: {cpu_s} ({cores_s})\nRAM: {ram_s}\nPlatform: {}", hw.specs.platform);
            ui.ctx().copy_text(txt);
            app.push_toast("Copied hardware specifications to clipboard.", crate::api::ToastKind::Info);
        }
    });
    ui.add_space(6.0);

    // 1. Graphics Cards (expandable card per detected GPU)
    if det.gpus.is_empty() {
        card_frame_soft().show(ui, |ui| {
            ui.label(RichText::new("Graphics Cards").strong().size(12.0).color(Color32::WHITE));
            ui.label(
                RichText::new("No supported dedicated or integrated GPU detected by platform providers.")
                    .size(10.5)
                    .color(TEXT_MUTED),
            );
        });
    } else {
        let multi_gpu = det.gpus.len() > 1;
        for gpu in &det.gpus {
            render_gpu_card(app, ui, gpu, hw, compact, multi_gpu, pending);
            ui.add_space(7.0);
        }
    }

    // 2. Processor
    let cpu = &det.cpu;
    collapsible_hw_card(app, ui, "cpu", "Processor", &cpu.name, &cpu.provider, |ui| {
        let cols = if compact { 2 } else { 4 };
        let col_w = ((ui.available_width() - ((cols as f32 - 1.0) * 12.0)) / cols as f32).max(115.0);
        egui::Grid::new("rm_hw_cpu_grid")
            .num_columns(cols)
            .min_col_width(col_w)
            .spacing(Vec2::new(12.0, 8.0))
            .show(ui, |ui| {
                stat_cell(
                    ui,
                    "Utilization",
                    &cpu.util_pct.map(|p| format!("{p:.0}%")).unwrap_or_else(|| "Unavailable".into()),
                    cpu.util_pct.map(bar_color).unwrap_or(TEXT_MUTED),
                );
                stat_cell(
                    ui,
                    "Package Temp",
                    &fmt_temp_opt(cpu.temp_c, &mon.temp_unit),
                    temp_color(cpu.temp_c),
                );
                if compact { ui.end_row(); }
                stat_cell(
                    ui,
                    "Clock Speed",
                    &cpu.clock_mhz
                        .map(|m| format!("{:.2} GHz ({m} MHz)", m as f64 / 1000.0))
                        .unwrap_or_else(|| "Unavailable".into()),
                    if cpu.clock_mhz.is_some() { ACCENT_CYAN } else { TEXT_MUTED },
                );
                stat_cell(
                    ui,
                    "Package Power",
                    &cpu.power_w.map(|w| format!("{w:.1} W")).unwrap_or_else(|| "Unavailable".into()),
                    if cpu.power_w.is_some() { ACCENT_PURPLE } else { TEXT_MUTED },
                );
                ui.end_row();

                stat_cell(
                    ui,
                    "Cores / Threads",
                    &match (cpu.physical_cores, cpu.p_cores, cpu.e_cores) {
                        (Some(p), Some(pc), Some(ec)) => format!("{p}C ({pc}P+{ec}E) / {}T", cpu.logical_threads),
                        (Some(p), _, _) => format!("{p} physical / {} logical", cpu.logical_threads),
                        _ => format!("{} logical threads", cpu.logical_threads),
                    },
                    TEXT_PRIMARY,
                );
                stat_cell(
                    ui,
                    "Architecture",
                    if cpu.architecture.is_empty() { "Unavailable" } else { &cpu.architecture },
                    TEXT_PRIMARY,
                );
                if compact { ui.end_row(); }
                stat_cell(
                    ui,
                    "Thermal Sensor",
                    if cpu.temp_source.is_empty() { "Unavailable" } else { &cpu.temp_source },
                    TEXT_MUTED,
                );
                stat_cell(
                    ui,
                    "Instruction Sets",
                    &if cpu.instruction_sets.is_empty() {
                        "Unavailable".into()
                    } else {
                        cpu.instruction_sets.join(", ")
                    },
                    TEXT_MUTED,
                );
                ui.end_row();
            });

        if !cpu.per_core_util.is_empty() {
            ui.add_space(6.0);
            ui.label(RichText::new("Per-Core Utilization").size(9.8).color(TEXT_MUTED));
            ui.horizontal_wrapped(|ui| {
                for (ci, &u) in cpu.per_core_util.iter().take(32).enumerate() {
                    let clk_s = cpu.per_core_clocks_mhz.get(ci).map(|m| format!("@{m}MHz")).unwrap_or_default();
                    ui.label(
                        RichText::new(format!("C{ci}:{u:.0}%{clk_s}"))
                            .monospace()
                            .size(9.2)
                            .color(bar_color(u)),
                    );
                }
            });
        }
        if hw.history.cpu_util.len() >= 2 {
            ui.add_space(5.0);
            paint_multi_graph(ui, 44.0, &[(&hw.history.cpu_util, ACCENT_AMBER, 100.0)]);
        }
    });
    ui.add_space(7.0);

    // 3. System Memory
    let mem = &det.memory;
    let mem_sub = match (mem.used_gb, mem.total_gb) {
        (Some(u), Some(t)) => format!("{} / {}", fmt_mem_gb(u, &mon.mem_unit), fmt_mem_gb(t, &mon.mem_unit)),
        _ => "Unavailable".into(),
    };
    collapsible_hw_card(app, ui, "memory", "System Memory", &mem_sub, &mem.provider, |ui| {
        let cols = if compact { 2 } else { 4 };
        let col_w = ((ui.available_width() - ((cols as f32 - 1.0) * 12.0)) / cols as f32).max(115.0);
        egui::Grid::new("rm_hw_mem_grid")
            .num_columns(cols)
            .min_col_width(col_w)
            .spacing(Vec2::new(12.0, 8.0))
            .show(ui, |ui| {
                stat_cell(
                    ui,
                    "Used / Total",
                    &mem_sub,
                    mem.pct.map(bar_color).unwrap_or(TEXT_MUTED),
                );
                stat_cell(
                    ui,
                    "Available",
                    &mem.available_gb
                        .map(|g| fmt_mem_gb(g, &mon.mem_unit))
                        .unwrap_or_else(|| "Unavailable".into()),
                    ACCENT_GREEN,
                );
                if compact { ui.end_row(); }
                stat_cell(
                    ui,
                    "Committed",
                    &mem.committed_gb
                        .map(|g| fmt_mem_gb(g, &mon.mem_unit))
                        .unwrap_or_else(|| "Unavailable".into()),
                    if mem.committed_gb.is_some() { TEXT_PRIMARY } else { TEXT_MUTED },
                );
                stat_cell(
                    ui,
                    "Cached",
                    &mem.cached_gb
                        .map(|g| fmt_mem_gb(g, &mon.mem_unit))
                        .unwrap_or_else(|| "Unavailable".into()),
                    if mem.cached_gb.is_some() { ACCENT_CYAN } else { TEXT_MUTED },
                );
                ui.end_row();

                let swap_str = match (mem.swap_used_gb, mem.swap_total_gb) {
                    (Some(u), Some(t)) if t > 0.0 => format!("{} / {}", fmt_mem_gb(u, &mon.mem_unit), fmt_mem_gb(t, &mon.mem_unit)),
                    (Some(_), Some(_)) => "None".into(),
                    _ => "Unavailable".into(),
                };
                stat_cell(ui, "Swap / Pagefile", &swap_str, TEXT_PRIMARY);
                stat_cell(
                    ui,
                    "Memory Pressure",
                    if mem.pressure.is_empty() { "Unavailable" } else { &mem.pressure },
                    match mem.pressure.as_str() {
                        "Critical" => ACCENT_RED,
                        "High" => ACCENT_AMBER,
                        "Moderate" => ACCENT_CYAN,
                        "Normal" => ACCENT_GREEN,
                        _ => TEXT_MUTED,
                    },
                );
                if compact { ui.end_row(); }
                let spd = mem.speed_mhz.map(|m| format!("{m} MHz")).unwrap_or_else(|| "Unavailable".into());
                stat_cell(ui, "Speed / Type", &if mem.mem_type.is_empty() { spd } else { format!("{} {}", mem.mem_type, spd) }, TEXT_MUTED);
                ui.end_row();
            });
        if hw.history.ram_pct.len() >= 2 {
            ui.add_space(5.0);
            paint_multi_graph(ui, 44.0, &[(&hw.history.ram_pct, ACCENT_GREEN, 100.0)]);
        }
    });
    ui.add_space(7.0);

    // 4. Storage
    let st = &det.storage;
    let st_sub = format!("{} detected drive(s)", st.drives.len());
    collapsible_hw_card(app, ui, "storage", "Storage", &st_sub, "OS Volume API", |ui| {
        ui.horizontal_wrapped(|ui| {
            let r_s = st.read_mbps.map(|v| format!("{v:.1} MB/s")).unwrap_or_else(|| "Unavailable".into());
            let w_s = st.write_mbps.map(|v| format!("{v:.1} MB/s")).unwrap_or_else(|| "Unavailable".into());
            ui.label(RichText::new(format!("Read: {r_s}  ·  Write: {w_s}")).monospace().size(10.0).color(TEXT_MUTED));
        });
        ui.add_space(4.0);
        for d in &st.drives {
            ui.horizontal(|ui| {
                ui.label(RichText::new(format!("{} ({})", d.volume, d.label)).strong().size(10.5).color(Color32::WHITE));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.label(
                        RichText::new(format!("{:.0} GB free / {:.0} GB ({:.0}%)", d.free_gb, d.total_gb, d.pct))
                            .monospace()
                            .size(10.0)
                            .color(bar_color(d.pct)),
                    );
                });
            });
            progress_bar_slim(ui, (d.pct / 100.0) as f32, bar_color(d.pct));
            ui.add_space(4.0);
        }
        if !st.physical_disks.is_empty() {
            ui.separator();
            ui.label(RichText::new("Physical Drives & Health").strong().size(10.2).color(TEXT_PRIMARY));
            for pd in &st.physical_disks {
                ui.horizontal_wrapped(|ui| {
                    ui.label(RichText::new(&pd.model).strong().size(9.8).color(Color32::WHITE));
                    badge(ui, &pd.drive_type, ACCENT_BLUE);
                    let hcol = if pd.health.eq_ignore_ascii_case("healthy") { ACCENT_GREEN } else { ACCENT_AMBER };
                    badge(ui, &pd.health, hcol);
                    if let Some(sz) = pd.size_gb {
                        ui.label(RichText::new(format!("{sz:.0} GB")).monospace().size(9.5).color(TEXT_MUTED));
                    }
                });
            }
        }
        if !st.folders.is_empty() {
            ui.separator();
            ui.label(RichText::new("ClipForge Directories").strong().size(10.2).color(TEXT_PRIMARY));
            for f in &st.folders {
                ui.horizontal(|ui| {
                    ui.label(RichText::new(&f.label).size(9.8).color(TEXT_MUTED));
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        let sz = f
                            .size_gb
                            .map(|g| fmt_mem_gb(g, &mon.mem_unit))
                            .unwrap_or_else(|| "Unavailable".into());
                        ui.label(RichText::new(sz).monospace().size(9.8).color(TEXT_PRIMARY));
                    });
                });
            }
        }
    });
    ui.add_space(7.0);

    // 5. Network
    let net = &det.network;
    let net_title = if net.adapter.is_empty() { "No active adapter" } else { &net.adapter };
    collapsible_hw_card(app, ui, "network", "Network", net_title, &net.connection_type, |ui| {
        let cols = if compact { 2 } else { 4 };
        let col_w = ((ui.available_width() - ((cols as f32 - 1.0) * 12.0)) / cols as f32).max(115.0);
        egui::Grid::new("rm_hw_net_grid")
            .num_columns(cols)
            .min_col_width(col_w)
            .spacing(Vec2::new(12.0, 8.0))
            .show(ui, |ui| {
                stat_cell(
                    ui,
                    "Download Speed",
                    &net.download_mbps.map(|v| format!("{v:.2} MB/s")).unwrap_or_else(|| "Unavailable".into()),
                    if net.download_mbps.is_some() { ACCENT_CYAN } else { TEXT_MUTED },
                );
                stat_cell(
                    ui,
                    "Upload Speed",
                    &net.upload_mbps.map(|v| format!("{v:.2} MB/s")).unwrap_or_else(|| "Unavailable".into()),
                    if net.upload_mbps.is_some() { ACCENT_GREEN } else { TEXT_MUTED },
                );
                if compact { ui.end_row(); }
                stat_cell(
                    ui,
                    "Model Downloads",
                    &format!("{:.2} MB/s", net.clipforge_download_mbps),
                    if net.clipforge_download_mbps > 0.0 { ACCENT_BLUE } else { TEXT_MUTED },
                );
                stat_cell(
                    ui,
                    "Backend Latency",
                    &net.backend_latency_ms.map(|ms| format!("{ms:.1} ms")).unwrap_or_else(|| "Offline".into()),
                    if net.backend_latency_ms.is_some() { ACCENT_GREEN } else { TEXT_MUTED },
                );
                ui.end_row();

                stat_cell(
                    ui,
                    "Session Down",
                    &net.total_download_mb.map(|mb| if mb >= 1024.0 { format!("{:.2} GB", mb / 1024.0) } else { format!("{mb:.1} MB") }).unwrap_or_else(|| "Unavailable".into()),
                    if net.total_download_mb.is_some() { TEXT_PRIMARY } else { TEXT_MUTED },
                );
                stat_cell(
                    ui,
                    "Session Up",
                    &net.total_upload_mb.map(|mb| if mb >= 1024.0 { format!("{:.2} GB", mb / 1024.0) } else { format!("{mb:.1} MB") }).unwrap_or_else(|| "Unavailable".into()),
                    if net.total_upload_mb.is_some() { TEXT_PRIMARY } else { TEXT_MUTED },
                );
                if compact { ui.end_row(); }
                stat_cell(
                    ui,
                    "Link Speed",
                    &net.link_speed_mbps.map(|m| if m >= 1000 { format!("{:.1} Gbps", m as f64 / 1000.0) } else { format!("{m} Mbps") }).unwrap_or_else(|| "Unavailable".into()),
                    if net.link_speed_mbps.is_some() { ACCENT_CYAN } else { TEXT_MUTED },
                );
                ui.end_row();
            });
        if hw.history_window.series.net_down_mbps.len() >= 2 {
            ui.add_space(5.0);
            let nmax = hw.history_window.series.net_down_mbps.iter().filter_map(|v| *v).fold(25.0_f32, f32::max);
            paint_multi_graph(ui, 44.0, &[(&hw.history_window.series.net_down_mbps, Color32::from_rgb(56, 189, 248), nmax)]);
        }
    });
}

fn render_gpu_card(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    gpu: &DetailedGpuItem,
    hw: &HardwareSnapshot,
    compact: bool,
    multi_gpu: bool,
    pending: &mut Vec<ApiCommand>,
) {
    let mon = &hw.monitoring;
    let key = format!("gpu_{}", gpu.index);
    let collapsed = app.rm_collapsed_hw.contains(&key);

    card_frame_soft().show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.horizontal_wrapped(|ui| {
            let arrow = if collapsed { "▸" } else { "▾" };
            if ui.small_button(arrow).clicked() {
                if collapsed {
                    app.rm_collapsed_hw.remove(&key);
                } else {
                    app.rm_collapsed_hw.insert(key.clone());
                }
            }
            ui.label(
                RichText::new(truncate_str(&gpu.name, 36))
                    .strong()
                    .size(12.2)
                    .color(Color32::WHITE),
            );
            if !gpu.vendor.is_empty() {
                badge(ui, &gpu.vendor, vendor_color(&gpu.vendor));
            }
            if gpu.is_primary {
                badge(ui, "Selected", ACCENT_BLUE);
            }
            let is_render = hw.settings.preferred_render_gpu_index == Some(gpu.index);
            if is_render {
                badge(ui, "Render GPU", ACCENT_PURPLE);
            }
            let is_excluded = hw.settings.excluded_gpu_indices.contains(&gpu.index);
            if is_excluded {
                badge(ui, "Excluded", ACCENT_AMBER);
            }
            ui.label(
                RichText::new(format!(
                    "GPU {} · {}",
                    gpu.index,
                    if gpu.provider.is_empty() { "None" } else { &gpu.provider }
                ))
                .size(9.5)
                .color(TEXT_MUTED),
            );
            if multi_gpu {
                if !gpu.is_primary && ui.small_button("Use for Gen").clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "preferred_gpu_index": gpu.index })));
                }
                if !is_render && ui.small_button("Use for Render").clicked() {
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "preferred_render_gpu_index": gpu.index })));
                }
                let ex_lbl = if is_excluded { "Include" } else { "Exclude" };
                if ui.small_button(ex_lbl).clicked() {
                    let mut next = hw.settings.excluded_gpu_indices.clone();
                    if is_excluded {
                        next.retain(|&x| x != gpu.index);
                    } else {
                        next.push(gpu.index);
                    }
                    pending.push(ApiCommand::UpdateHardwareProfile(json!({ "excluded_gpu_indices": next })));
                }
            }
        });

        if collapsed {
            return;
        }
        ui.add_space(5.0);

        let cols = if compact { 2 } else { 4 };
        let col_w = ((ui.available_width() - ((cols as f32 - 1.0) * 12.0)) / cols as f32).max(115.0);
        egui::Grid::new(("rm_gpu_metrics", gpu.index))
            .num_columns(cols)
            .min_col_width(col_w)
            .spacing(Vec2::new(12.0, 8.0))
            .show(ui, |ui| {
                stat_cell(
                    ui,
                    "Utilization",
                    &gpu.util_pct.map(|p| format!("{p:.0}%")).unwrap_or_else(|| "Unavailable".into()),
                    gpu.util_pct.map(bar_color).unwrap_or(TEXT_MUTED),
                );
                stat_cell(
                    ui,
                    "Temperature",
                    &fmt_temp_opt(gpu.temp_c, &mon.temp_unit),
                    temp_color(gpu.temp_c),
                );
                if compact { ui.end_row(); }
                stat_cell(
                    ui,
                    "Power",
                    &match (gpu.power_w, gpu.power_limit_w) {
                        (Some(w), Some(l)) => format!("{w:.0} / {l:.0} W"),
                        (Some(w), None) => format!("{w:.0} W"),
                        _ => "Unavailable".into(),
                    },
                    if gpu.power_w.is_some() { ACCENT_PURPLE } else { TEXT_MUTED },
                );
                stat_cell(
                    ui,
                    "Core Clock",
                    &gpu.core_clock_mhz.map(|c| format!("{c} MHz")).unwrap_or_else(|| "Unavailable".into()),
                    if gpu.core_clock_mhz.is_some() { ACCENT_CYAN } else { TEXT_MUTED },
                );
                ui.end_row();

                stat_cell(
                    ui,
                    "Fan Speed",
                    &match (gpu.fan_pct, gpu.fan_rpm) {
                        (Some(p), Some(rpm)) => format!("{p:.0}% ({rpm} RPM)"),
                        (Some(p), None) => format!("{p:.0}%"),
                        (None, Some(rpm)) => format!("{rpm} RPM"),
                        _ => "Unavailable".into(),
                    },
                    if gpu.fan_pct.is_some() || gpu.fan_rpm.is_some() { TEXT_PRIMARY } else { TEXT_MUTED },
                );
                stat_cell(
                    ui,
                    "Memory Clock",
                    &gpu.mem_clock_mhz.map(|c| format!("{c} MHz")).unwrap_or_else(|| "Unavailable".into()),
                    if gpu.mem_clock_mhz.is_some() { TEXT_PRIMARY } else { TEXT_MUTED },
                );
                if compact { ui.end_row(); }
                stat_cell(
                    ui,
                    "Hotspot Temp",
                    &fmt_temp_opt(gpu.hotspot_temp_c, &mon.temp_unit),
                    temp_color(gpu.hotspot_temp_c),
                );
                stat_cell(
                    ui,
                    "Video Enc / Dec",
                    &match (gpu.encoder_util_pct, gpu.decoder_util_pct) {
                        (Some(e), Some(d)) => format!("{e:.0}% / {d:.0}%"),
                        _ => "Unavailable".into(),
                    },
                    if gpu.encoder_util_pct.is_some() { ACCENT_CYAN } else { TEXT_MUTED },
                );
                ui.end_row();

                stat_cell(
                    ui,
                    "Shared Memory",
                    &fmt_mem_mb_opt(gpu.shared_vram_used_mb, &mon.mem_unit),
                    if gpu.shared_vram_used_mb.is_some() { TEXT_PRIMARY } else { TEXT_MUTED },
                );
                let throt_str = match gpu.thermal_throttling {
                    Some(true) => "Throttling!",
                    Some(false) => "Normal",
                    None => "Unavailable",
                };
                stat_cell(
                    ui,
                    "Thermal Throttle",
                    throt_str,
                    match gpu.thermal_throttling {
                        Some(true) => ACCENT_RED,
                        Some(false) => ACCENT_GREEN,
                        None => TEXT_MUTED,
                    },
                );
                ui.end_row();
            });

        // Segmented Dedicated VRAM Bar (Models | Other usage | Available)
        ui.add_space(6.0);
        if let Some(tot_mb) = gpu.vram_total_mb {
            let used_mb = gpu.vram_used_mb.unwrap_or(0.0);
            let models_mb = if gpu.is_primary {
                hw.models_state.attributed_model_vram_mb.min(used_mb)
            } else {
                0.0
            };
            let other_mb = (used_mb - models_mb).max(0.0);
            let avail_mb = (tot_mb - used_mb).max(0.0);
            ui.horizontal_wrapped(|ui| {
                ui.label(
                    RichText::new(if gpu.unified_memory { "Unified Memory" } else { "Dedicated VRAM" })
                        .strong()
                        .size(10.2)
                        .color(TEXT_PRIMARY),
                );
                let s = if gpu.vram_used_mb.is_some() {
                    format!(
                        "{} / {} (Models {} · Other {} · Avail {})",
                        fmt_mem_gb(used_mb / 1024.0, &mon.mem_unit),
                        fmt_mem_gb(tot_mb / 1024.0, &mon.mem_unit),
                        fmt_mem_gb(models_mb / 1024.0, &mon.mem_unit),
                        fmt_mem_gb(other_mb / 1024.0, &mon.mem_unit),
                        fmt_mem_gb(avail_mb / 1024.0, &mon.mem_unit),
                    )
                } else {
                    format!("Usage Unavailable / {} total", fmt_mem_gb(tot_mb / 1024.0, &mon.mem_unit))
                };
                ui.label(RichText::new(s).monospace().size(9.5).color(TEXT_MUTED));
            });
            let (bar_r, _) = ui.allocate_exact_size(Vec2::new(ui.available_width().max(80.0), 8.0), Sense::hover());
            let p = ui.painter_at(bar_r);
            p.rect_filled(bar_r, 4.0, BG_ROOT);
            if gpu.vram_used_mb.is_some() && tot_mb > 0.0 {
                let m_w = ((models_mb / tot_mb) as f32).clamp(0.0, 1.0) * bar_r.width();
                let o_w = ((other_mb / tot_mb) as f32).clamp(0.0, 1.0) * bar_r.width();
                if m_w > 0.5 {
                    p.rect_filled(Rect::from_min_size(bar_r.min, Vec2::new(m_w, bar_r.height())), 3.0, ACCENT_PURPLE);
                }
                if o_w > 0.5 {
                    p.rect_filled(
                        Rect::from_min_size(bar_r.min + Vec2::new(m_w, 0.0), Vec2::new(o_w.min(bar_r.width() - m_w), bar_r.height())),
                        2.0,
                        ACCENT_CYAN,
                    );
                }
            }
        }

        // Metadata line (Driver, Arch, PCIe, Backends)
        ui.add_space(4.0);
        let mut meta_parts: Vec<String> = Vec::new();
        if !gpu.driver_version.is_empty() { meta_parts.push(format!("Driver {}", gpu.driver_version)); }
        if !gpu.architecture.is_empty() { meta_parts.push(format!("Arch {}", gpu.architecture)); }
        if !gpu.pcie_info.is_empty() { meta_parts.push(gpu.pcie_info.clone()); }
        if !gpu.supported_backends.is_empty() {
            meta_parts.push(format!("Backends: {}", gpu.supported_backends.join(", ")));
        }
        if !meta_parts.is_empty() {
            ui.label(RichText::new(meta_parts.join("  ·  ")).size(9.5).color(TEXT_MUTED));
        }

        // Per-GPU utilization graph
        if gpu.history_util.len() >= 2 {
            ui.add_space(5.0);
            paint_multi_graph(ui, 52.0, &[(&gpu.history_util, ACCENT_CYAN, 100.0)]);
        }
    });
}

fn collapsible_hw_card(
    app: &mut ClipForgeApp,
    ui: &mut egui::Ui,
    id_key: &str,
    title: &str,
    subtitle: &str,
    provider: &str,
    body: impl FnOnce(&mut egui::Ui),
) {
    let collapsed = app.rm_collapsed_hw.contains(id_key);
    card_frame_soft().show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.horizontal_wrapped(|ui| {
            let arrow = if collapsed { "▸" } else { "▾" };
            if ui.small_button(arrow).clicked() {
                if collapsed {
                    app.rm_collapsed_hw.remove(id_key);
                } else {
                    app.rm_collapsed_hw.insert(id_key.to_string());
                }
            }
            ui.label(RichText::new(title).strong().size(11.8).color(Color32::WHITE));
            ui.label(RichText::new(truncate_str(subtitle, 34)).size(10.2).color(TEXT_MUTED));
            if !provider.is_empty() {
                badge(ui, provider, BG_ELEVATED);
            }
        });
        if !collapsed {
            ui.add_space(5.0);
            body(ui);
        }
    });
}

fn stat_cell(ui: &mut egui::Ui, label: &str, value: &str, col: Color32) {
    ui.vertical(|ui| {
        ui.add(
            egui::Label::new(RichText::new(label).size(9.2).color(TEXT_MUTED))
                .wrap_mode(egui::TextWrapMode::Extend),
        );
        ui.add(
            egui::Label::new(RichText::new(value).strong().monospace().size(10.8).color(col))
                .wrap_mode(egui::TextWrapMode::Extend),
        );
    });
}
