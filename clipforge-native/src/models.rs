#![allow(dead_code)]

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ProjectSummary {
    #[serde(default)]
    pub project: ProjectState,
    #[serde(default)]
    pub schedule: Vec<ScheduleItem>,
    #[serde(default)]
    pub total_duration_sec: f64,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ProjectState {
    #[serde(default)]
    pub name: String,
    #[serde(default = "default_width")]
    pub width: u32,
    #[serde(default = "default_height")]
    pub height: u32,
    #[serde(default = "default_fps")]
    pub fps: f64,
    #[serde(default = "default_bg")]
    pub bg_color: String,
    #[serde(default)]
    pub version: i64,
    #[serde(default)]
    pub media_bin: Vec<MediaItem>,
    #[serde(default)]
    pub timeline: Vec<TimelineClip>,
    #[serde(default)]
    pub subtitles: Vec<SubtitleEntry>,
    #[serde(default)]
    pub subtitle_style: SubtitleStyle,
    #[serde(default)]
    pub audio_overlays: Vec<AudioOverlay>,
    #[serde(default)]
    pub meme_layout: MemeLayout,
    #[serde(default)]
    pub last_render_path: Option<String>,
}

fn default_width() -> u32 { 1080 }
fn default_height() -> u32 { 1920 }
fn default_fps() -> f64 { 30.0 }
fn default_bg() -> String { "#000000".to_string() }

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct MediaItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub duration_sec: f64,
    #[serde(default)]
    pub width: u32,
    #[serde(default)]
    pub height: u32,
    #[serde(default)]
    pub fps: f64,
    #[serde(default)]
    pub has_video: bool,
    #[serde(default)]
    pub has_audio: bool,
    #[serde(default)]
    pub is_image: bool,
    #[serde(default)]
    pub analyzed: bool,
    #[serde(default)]
    pub transcribed: bool,
    #[serde(default)]
    pub thumbnail_path: Option<String>,
    #[serde(default)]
    pub waveform_peaks: Vec<f32>,
    #[serde(default)]
    pub transcript: Vec<TranscriptSegment>,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct TranscriptSegment {
    #[serde(default)]
    pub start_sec: f64,
    #[serde(default)]
    pub end_sec: f64,
    #[serde(default)]
    pub text: String,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct TimelineClip {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub media_id: String,
    #[serde(default)]
    pub in_sec: f64,
    #[serde(default)]
    pub out_sec: f64,
    #[serde(default)]
    pub transition: String,
    #[serde(default)]
    pub transition_duration: f64,
    #[serde(default = "default_one")]
    pub speed: f64,
    #[serde(default = "default_one")]
    pub volume: f64,
    #[serde(default)]
    pub muted: bool,
    #[serde(default)]
    pub label: String,
}

fn default_one() -> f64 { 1.0 }

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ScheduleItem {
    #[serde(default)]
    pub index: usize,
    #[serde(default)]
    pub clip_id: String,
    #[serde(default)]
    pub media_id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub in_sec: f64,
    #[serde(default)]
    pub out_sec: f64,
    #[serde(default = "default_one")]
    pub speed: f64,
    #[serde(default = "default_one")]
    pub volume: f64,
    #[serde(default)]
    pub muted: bool,
    #[serde(default)]
    pub transition: String,
    #[serde(default)]
    pub transition_duration: f64,
    #[serde(default)]
    pub applied_transition: Option<String>,
    #[serde(default)]
    pub applied_transition_duration: f64,
    #[serde(default)]
    pub timeline_start_sec: f64,
    #[serde(default)]
    pub timeline_end_sec: f64,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct WordToken {
    #[serde(default)]
    pub word: String,
    #[serde(default)]
    pub start_sec: f64,
    #[serde(default)]
    pub end_sec: f64,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct SubtitleEntry {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub start_sec: f64,
    #[serde(default)]
    pub end_sec: f64,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub words: Vec<WordToken>,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct SubtitleStyle {
    #[serde(default = "default_preset")]
    pub preset: String,
    #[serde(default = "default_font")]
    pub font_name: String,
    #[serde(default = "default_font_size")]
    pub font_size: u32,
    #[serde(default = "default_white")]
    pub primary_color: String,
    #[serde(default = "default_green")]
    pub highlight_color: String,
    #[serde(default = "default_black")]
    pub outline_color: String,
    #[serde(default = "default_black")]
    pub back_color: String,
    #[serde(default)]
    pub back_opacity: f32,
    #[serde(default = "default_true")]
    pub bold: bool,
    #[serde(default = "default_true")]
    pub uppercase: bool,
    #[serde(default = "default_true")]
    pub word_highlight: bool,
    #[serde(default = "default_outline")]
    pub outline_width: f32,
    #[serde(default = "default_align")]
    pub alignment: u32,
    #[serde(default = "default_margin_v")]
    pub margin_v: u32,
    #[serde(default = "default_max_words")]
    pub max_words_per_caption: u32,
}

fn default_preset() -> String { "hormozi".into() }
fn default_font() -> String { "Arial Black".into() }
fn default_font_size() -> u32 { 64 }
fn default_white() -> String { "#FFFFFF".into() }
fn default_green() -> String { "#00FF66".into() }
fn default_black() -> String { "#000000".into() }
fn default_true() -> bool { true }
fn default_outline() -> f32 { 4.0 }
fn default_align() -> u32 { 2 }
fn default_margin_v() -> u32 { 130 }
fn default_max_words() -> u32 { 4 }

impl Default for SubtitleStyle {
    fn default() -> Self {
        Self {
            preset: default_preset(),
            font_name: default_font(),
            font_size: default_font_size(),
            primary_color: default_white(),
            highlight_color: default_green(),
            outline_color: default_black(),
            back_color: default_black(),
            back_opacity: 0.0,
            bold: true,
            uppercase: true,
            word_highlight: true,
            outline_width: 4.0,
            alignment: 2,
            margin_v: 130,
            max_words_per_caption: 4,
        }
    }
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct AudioOverlay {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub start_sec: f64,
    #[serde(default)]
    pub duration_sec: f64,
    #[serde(default = "default_one")]
    pub volume: f64,
    #[serde(default)]
    pub duck_main_audio: bool,
    #[serde(default)]
    pub label: String,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct MemeLayout {
    #[serde(default = "default_none_str")]
    pub template: String,
    #[serde(default)]
    pub top_text: String,
    #[serde(default)]
    pub bottom_text: String,
    #[serde(default = "default_banner")]
    pub banner_label: String,
}

fn default_none_str() -> String { "none".into() }
fn default_banner() -> String { "BREAKING NEWS".into() }

// --- AI Studio & Generator Status ---

#[derive(Debug, Clone, Default, Deserialize)]
pub struct GeneratorStatus {
    #[serde(default)]
    pub comfyui_url: String,
    #[serde(default)]
    pub comfyui_dir: String,
    #[serde(default)]
    pub comfyui_running: bool,
    #[serde(default)]
    pub gpu_name: String,
    #[serde(default)]
    pub gpu_vram_mb: u64,
    #[serde(default)]
    pub has_nvidia: bool,
    #[serde(default)]
    pub platform: String,
    #[serde(default)]
    pub models: BTreeMap<String, ModelInfo>,
    #[serde(default)]
    pub jobs: Vec<GenJob>,
    #[serde(default)]
    pub presets: BTreeMap<String, PresetMeta>,
    #[serde(default)]
    pub camera_presets: BTreeMap<String, CameraMeta>,
    #[serde(default)]
    pub gallery: Vec<GalleryImage>,
    #[serde(default)]
    pub videos: Vec<VaultVideo>,
    #[serde(default)]
    pub audio_tracks: Vec<AudioTrack>,
    #[serde(default)]
    pub ref_images: Vec<RefImageItem>,
    #[serde(default)]
    pub cast: Vec<CastMember>,
    #[serde(default)]
    pub voice: VoiceStatus,
    #[serde(default)]
    pub director: DirectorStatus,
    #[serde(default)]
    pub loras: Vec<LoraInfo>,
    #[serde(default)]
    pub checkpoints: Vec<CheckpointInfo>,
    #[serde(default)]
    pub starter_packs: Vec<StarterPack>,
    #[serde(default)]
    pub downloads: DownloadsSummary,
    #[serde(default)]
    pub hardware: HardwareSnapshot,
    #[serde(default)]
    pub civitai: CivitaiStatus,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HardwareSnapshot {
    #[serde(default)]
    pub specs: HardwareSpecs,
    #[serde(default)]
    pub readings: HardwareReadings,
    #[serde(default)]
    pub history: HardwareHistorySeries,
    #[serde(default)]
    pub settings: HardwareProfileSettings,
    #[serde(default)]
    pub monitoring: MonitoringSettingsInfo,
    #[serde(default)]
    pub profiles: Vec<HardwareProfileMeta>,
    #[serde(default)]
    pub memory_mgmt: MemoryMgmtStatus,
    #[serde(default)]
    pub benchmarks: HardwareBenchmarks,
    #[serde(default)]
    pub compatibility: Vec<ModelCompatItem>,
    #[serde(default)]
    pub compat_warning_count: usize,
    #[serde(default)]
    pub compat_tight_count: usize,
    #[serde(default)]
    pub detailed_hardware: DetailedHardwareState,
    #[serde(default)]
    pub ai_summary: AiGenerationSummary,
    #[serde(default)]
    pub health: SystemHealthState,
    #[serde(default)]
    pub models_state: ResourceModelsState,
    #[serde(default)]
    pub processes_state: ResourceProcessesState,
    #[serde(default)]
    pub backends: Vec<AccelBackendItem>,
    #[serde(default)]
    pub dependencies: Vec<DependencyCheckItem>,
    #[serde(default)]
    pub history_window: HistoryWindow,
    #[serde(default)]
    pub statistics: SessionStatistics,
    #[serde(default)]
    pub events: Vec<SystemEventEntry>,
    #[serde(default)]
    pub last_diagnostics: Option<DiagnosticReport>,
    #[serde(default)]
    pub telemetry_status: TelemetryStatusInfo,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DetectedGpuInfo {
    #[serde(default)]
    pub vendor: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub driver_version: String,
    #[serde(default)]
    pub vram_total_mb: Option<f64>,
    #[serde(default)]
    pub is_discrete: bool,
    #[serde(default)]
    pub unified_memory: bool,
    #[serde(default)]
    pub is_primary: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HardwareSpecs {
    #[serde(default)]
    pub gpu_name: String,
    #[serde(default)]
    pub gpu_vendor: String,
    #[serde(default)]
    pub gpu_provider: String,
    #[serde(default)]
    pub gpu_available: bool,
    #[serde(default)]
    pub gpu_driver: String,
    #[serde(default)]
    pub gpu_unified_memory: bool,
    #[serde(default)]
    pub vram_total_gb: Option<f64>,
    #[serde(default)]
    pub gpus: Vec<DetectedGpuInfo>,
    #[serde(default)]
    pub cpu_name: String,
    #[serde(default)]
    pub cpu_threads: usize,
    #[serde(default)]
    pub cpu_provider: String,
    #[serde(default)]
    pub ram_total_gb: Option<f64>,
    #[serde(default)]
    pub ram_provider: String,
    #[serde(default)]
    pub platform: String,
    #[serde(default)]
    pub hardware_tier: String,
    #[serde(default)]
    pub recommended_profile: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct StorageDriveInfo {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub volume: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub used_gb: f64,
    #[serde(default)]
    pub free_gb: f64,
    #[serde(default)]
    pub total_gb: f64,
    #[serde(default)]
    pub pct: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HardwareReadings {
    #[serde(default)]
    pub gpu_util_pct: Option<f64>,
    #[serde(default)]
    pub vram_used_gb: Option<f64>,
    #[serde(default)]
    pub vram_total_gb: Option<f64>,
    #[serde(default)]
    pub vram_used_mb: Option<f64>,
    #[serde(default)]
    pub vram_total_mb: Option<f64>,
    #[serde(default)]
    pub vram_pct: Option<f64>,
    #[serde(default)]
    pub gpu_temp_c: Option<f64>,
    #[serde(default)]
    pub gpu_power_w: Option<f64>,
    #[serde(default)]
    pub gpu_power_limit_w: Option<f64>,
    #[serde(default)]
    pub gpu_fan_pct: Option<f64>,
    #[serde(default)]
    pub gpu_fan_rpm: Option<u32>,
    #[serde(default)]
    pub shared_vram_used_mb: Option<f64>,
    #[serde(default)]
    pub gpu_core_clock_mhz: Option<u32>,
    #[serde(default)]
    pub gpu_mem_clock_mhz: Option<u32>,
    #[serde(default)]
    pub gpu_hotspot_temp_c: Option<f64>,
    #[serde(default)]
    pub gpu_thermal_throttling: Option<bool>,
    #[serde(default)]
    pub gpu_vendor: String,
    #[serde(default)]
    pub gpu_provider: String,
    #[serde(default)]
    pub gpu_unavailable_notes: std::collections::HashMap<String, String>,
    #[serde(default)]
    pub cpu_util_pct: Option<f64>,
    #[serde(default)]
    pub cpu_clock_mhz: Option<u32>,
    #[serde(default)]
    pub cpu_power_w: Option<f64>,
    #[serde(default)]
    pub cpu_provider: String,
    #[serde(default)]
    pub cpu_temp_c: Option<f64>,
    #[serde(default)]
    pub cpu_temp_source: String,
    #[serde(default)]
    pub ram_used_gb: Option<f64>,
    #[serde(default)]
    pub ram_total_gb: Option<f64>,
    #[serde(default)]
    pub ram_pct: Option<f64>,
    #[serde(default)]
    pub ram_provider: String,
    #[serde(default)]
    pub disk_read_mbps: Option<f64>,
    #[serde(default)]
    pub disk_write_mbps: Option<f64>,
    #[serde(default)]
    pub net_down_mbps: Option<f64>,
    #[serde(default)]
    pub net_up_mbps: Option<f64>,
    #[serde(default)]
    pub storage: Vec<StorageDriveInfo>,
    #[serde(default)]
    pub timestamp: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HardwareHistorySeries {
    #[serde(default)]
    pub gpu_util: Vec<Option<f32>>,
    #[serde(default)]
    pub vram_pct: Vec<Option<f32>>,
    #[serde(default)]
    pub cpu_util: Vec<Option<f32>>,
    #[serde(default)]
    pub ram_pct: Vec<Option<f32>>,
    #[serde(default)]
    pub gpu_temp: Vec<Option<f32>>,
    #[serde(default)]
    pub gpu_power: Vec<Option<f32>>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CustomProfileItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub vram_mode: String,
    #[serde(default)]
    pub reserve_vram_gb: f64,
    #[serde(default)]
    pub auto_free_after_job: bool,
    #[serde(default)]
    pub auto_free_vram_pct: f64,
    #[serde(default)]
    pub auto_free_idle_sec: u64,
    #[serde(default)]
    pub reserved_ram_gb: f64,
    #[serde(default)]
    pub max_concurrent_jobs: usize,
    #[serde(default)]
    pub enable_cpu_offload: bool,
    #[serde(default)]
    pub pause_queue_on_high_vram: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct HardwareProfileSettings {
    #[serde(default = "default_auto_str")]
    pub profile: String,
    #[serde(default = "default_auto_str")]
    pub vram_mode: String,
    #[serde(default = "default_reserve_gb")]
    pub reserve_vram_gb: f64,
    #[serde(default)]
    pub auto_free_after_job: bool,
    #[serde(default = "default_free_pct")]
    pub auto_free_vram_pct: f64,
    #[serde(default)]
    pub auto_free_idle_sec: u64,
    #[serde(default)]
    pub preferred_gpu_index: Option<usize>,
    #[serde(default)]
    pub preferred_render_gpu_index: Option<usize>,
    #[serde(default)]
    pub excluded_gpu_indices: Vec<usize>,
    #[serde(default = "default_reserved_ram_gb")]
    pub reserved_ram_gb: f64,
    #[serde(default = "default_one_usize")]
    pub max_concurrent_jobs: usize,
    #[serde(default)]
    pub pause_queue_on_high_vram: bool,
    #[serde(default)]
    pub enable_cpu_offload: bool,
    #[serde(default)]
    pub sequential_model_loading: bool,
    #[serde(default)]
    pub tiled_vae: bool,
    #[serde(default = "default_true")]
    pub memory_efficient_attention: bool,
    #[serde(default = "default_auto_str")]
    pub precision_override: String,
    #[serde(default)]
    pub cpu_worker_threads: usize,
    #[serde(default)]
    pub auto_switch_profile: bool,
    #[serde(default)]
    pub custom_cache_dir: String,
    #[serde(default)]
    pub custom_temp_dir: String,
    #[serde(default = "default_cache_gb")]
    pub max_cache_gb: f64,
    #[serde(default = "default_min_disk_gb")]
    pub min_free_disk_gb: f64,
    #[serde(default)]
    pub pinned_models: Vec<String>,
    #[serde(default)]
    pub custom_profiles: Vec<CustomProfileItem>,
}

fn default_auto_str() -> String { "auto".into() }
fn default_reserve_gb() -> f64 { 2.0 }
fn default_free_pct() -> f64 { 92.0 }
fn default_reserved_ram_gb() -> f64 { 8.0 }
fn default_one_usize() -> usize { 1 }
fn default_cache_gb() -> f64 { 20.0 }
fn default_min_disk_gb() -> f64 { 15.0 }
fn default_refresh_ms() -> u64 { 1000 }
fn default_temp_unit() -> String { "C".into() }
fn default_mem_unit() -> String { "GB".into() }
fn default_ring_metric() -> String { "gpu".into() }
fn default_density() -> String { "comfortable".into() }
fn default_disp_mode() -> String { "floating".into() }

impl Default for HardwareProfileSettings {
    fn default() -> Self {
        Self {
            profile: "auto".into(),
            vram_mode: "auto".into(),
            reserve_vram_gb: 2.0,
            auto_free_after_job: false,
            auto_free_vram_pct: 92.0,
            auto_free_idle_sec: 0,
            preferred_gpu_index: None,
            preferred_render_gpu_index: None,
            excluded_gpu_indices: Vec::new(),
            reserved_ram_gb: 8.0,
            max_concurrent_jobs: 1,
            pause_queue_on_high_vram: false,
            enable_cpu_offload: false,
            sequential_model_loading: false,
            tiled_vae: false,
            memory_efficient_attention: true,
            precision_override: "auto".into(),
            cpu_worker_threads: 0,
            auto_switch_profile: false,
            custom_cache_dir: String::new(),
            custom_temp_dir: String::new(),
            max_cache_gb: 20.0,
            min_free_disk_gb: 15.0,
            pinned_models: Vec::new(),
            custom_profiles: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct MonitoringSettingsInfo {
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default)]
    pub paused: bool,
    #[serde(default = "default_refresh_ms")]
    pub refresh_ms: u64,
    #[serde(default = "default_true")]
    pub reduce_when_closed: bool,
    #[serde(default = "default_true")]
    pub reduce_when_idle: bool,
    #[serde(default = "default_true")]
    pub history_enabled: bool,
    #[serde(default)]
    pub history_retention_hours: u32,
    #[serde(default)]
    pub warn_gpu_pct: f64,
    #[serde(default)]
    pub warn_vram_pct: f64,
    #[serde(default)]
    pub warn_cpu_pct: f64,
    #[serde(default)]
    pub warn_ram_pct: f64,
    #[serde(default)]
    pub warn_temp_c: f64,
    #[serde(default)]
    pub warn_storage_gb: f64,
    #[serde(default)]
    pub warn_cooldown_sec: u32,
    #[serde(default = "default_true")]
    pub show_toolbar_warnings: bool,
    #[serde(default)]
    pub desktop_notifications: bool,
    #[serde(default = "default_temp_unit")]
    pub temp_unit: String,
    #[serde(default = "default_mem_unit")]
    pub mem_unit: String,
    #[serde(default = "default_ring_metric")]
    pub ring_metric: String,
    #[serde(default = "default_density")]
    pub density: String,
    #[serde(default)]
    pub reduced_motion: bool,
    #[serde(default = "default_disp_mode")]
    pub default_display_mode: String,
    #[serde(default = "default_true")]
    pub remember_layout: bool,
    #[serde(default = "default_true")]
    pub sensor_gpu: bool,
    #[serde(default = "default_true")]
    pub sensor_cpu: bool,
    #[serde(default = "default_true")]
    pub sensor_ram: bool,
    #[serde(default = "default_true")]
    pub sensor_storage: bool,
    #[serde(default = "default_true")]
    pub sensor_network: bool,
    #[serde(default = "default_true")]
    pub sensor_temp: bool,
    #[serde(default = "default_true")]
    pub sensor_power: bool,
    #[serde(default = "default_true")]
    pub sensor_fan: bool,
    #[serde(default)]
    pub graph_smoothing: bool,
    #[serde(default)]
    pub last_opened_tab: usize,
    #[serde(default = "default_theme_mode")]
    pub theme_mode: String,
    #[serde(default = "default_graph_palette")]
    pub graph_palette: String,
    #[serde(default)]
    pub notification_sounds: bool,
    #[serde(default)]
    pub hidden_overview_cards: Vec<usize>,
}

fn default_theme_mode() -> String { "dark".into() }
fn default_graph_palette() -> String { "default".into() }

impl Default for MonitoringSettingsInfo {
    fn default() -> Self {
        Self {
            enabled: true,
            paused: false,
            refresh_ms: 1000,
            reduce_when_closed: true,
            reduce_when_idle: true,
            history_enabled: true,
            history_retention_hours: 24,
            warn_gpu_pct: 95.0,
            warn_vram_pct: 88.0,
            warn_cpu_pct: 92.0,
            warn_ram_pct: 88.0,
            warn_temp_c: 83.0,
            warn_storage_gb: 15.0,
            warn_cooldown_sec: 60,
            show_toolbar_warnings: true,
            desktop_notifications: false,
            temp_unit: "C".into(),
            mem_unit: "GB".into(),
            ring_metric: "gpu".into(),
            density: "comfortable".into(),
            reduced_motion: false,
            default_display_mode: "floating".into(),
            remember_layout: true,
            sensor_gpu: true,
            sensor_cpu: true,
            sensor_ram: true,
            sensor_storage: true,
            sensor_network: true,
            sensor_temp: true,
            sensor_power: true,
            sensor_fan: true,
            graph_smoothing: false,
            last_opened_tab: 0,
            theme_mode: "dark".into(),
            graph_palette: "default".into(),
            notification_sounds: false,
            hidden_overview_cards: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DetailedGpuItem {
    #[serde(default)]
    pub index: usize,
    #[serde(default)]
    pub available: bool,
    #[serde(default)]
    pub is_primary: bool,
    #[serde(default)]
    pub is_discrete: bool,
    #[serde(default)]
    pub unified_memory: bool,
    #[serde(default)]
    pub vendor: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub driver_version: String,
    #[serde(default)]
    pub architecture: String,
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub util_pct: Option<f64>,
    #[serde(default)]
    pub mem_ctrl_util_pct: Option<f64>,
    #[serde(default)]
    pub encoder_util_pct: Option<f64>,
    #[serde(default)]
    pub decoder_util_pct: Option<f64>,
    #[serde(default)]
    pub vram_used_mb: Option<f64>,
    #[serde(default)]
    pub vram_total_mb: Option<f64>,
    #[serde(default)]
    pub vram_pct: Option<f64>,
    #[serde(default)]
    pub shared_vram_used_mb: Option<f64>,
    #[serde(default)]
    pub core_clock_mhz: Option<u32>,
    #[serde(default)]
    pub mem_clock_mhz: Option<u32>,
    #[serde(default)]
    pub temp_c: Option<f64>,
    #[serde(default)]
    pub hotspot_temp_c: Option<f64>,
    #[serde(default)]
    pub mem_temp_c: Option<f64>,
    #[serde(default)]
    pub power_w: Option<f64>,
    #[serde(default)]
    pub power_limit_w: Option<f64>,
    #[serde(default)]
    pub fan_pct: Option<f64>,
    #[serde(default)]
    pub fan_rpm: Option<u32>,
    #[serde(default)]
    pub thermal_throttling: Option<bool>,
    #[serde(default)]
    pub power_throttling: Option<bool>,
    #[serde(default)]
    pub throttle_reasons: Vec<String>,
    #[serde(default)]
    pub pcie_info: String,
    #[serde(default)]
    pub supported_backends: Vec<String>,
    #[serde(default)]
    pub history_util: Vec<Option<f32>>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DetailedCpuInfo {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub architecture: String,
    #[serde(default)]
    pub physical_cores: Option<usize>,
    #[serde(default)]
    pub p_cores: Option<usize>,
    #[serde(default)]
    pub e_cores: Option<usize>,
    #[serde(default)]
    pub logical_threads: usize,
    #[serde(default)]
    pub util_pct: Option<f64>,
    #[serde(default)]
    pub per_core_util: Vec<f64>,
    #[serde(default)]
    pub per_core_clocks_mhz: Vec<u32>,
    #[serde(default)]
    pub clock_mhz: Option<u32>,
    #[serde(default)]
    pub temp_c: Option<f64>,
    #[serde(default)]
    pub temp_source: String,
    #[serde(default)]
    pub power_w: Option<f64>,
    #[serde(default)]
    pub instruction_sets: Vec<String>,
    #[serde(default)]
    pub provider: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DetailedMemoryInfo {
    #[serde(default)]
    pub used_gb: Option<f64>,
    #[serde(default)]
    pub total_gb: Option<f64>,
    #[serde(default)]
    pub available_gb: Option<f64>,
    #[serde(default)]
    pub committed_gb: Option<f64>,
    #[serde(default)]
    pub cached_gb: Option<f64>,
    #[serde(default)]
    pub swap_used_gb: Option<f64>,
    #[serde(default)]
    pub swap_total_gb: Option<f64>,
    #[serde(default)]
    pub pct: Option<f64>,
    #[serde(default)]
    pub pressure: String,
    #[serde(default)]
    pub speed_mhz: Option<u32>,
    #[serde(default)]
    pub mem_type: String,
    #[serde(default)]
    pub provider: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct StorageFolderInfo {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub size_gb: Option<f64>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PhysicalDiskInfo {
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub drive_type: String,
    #[serde(default)]
    pub health: String,
    #[serde(default)]
    pub size_gb: Option<f64>,
    #[serde(default)]
    pub temp_c: Option<f64>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DetailedStorageInfo {
    #[serde(default)]
    pub drives: Vec<StorageDriveInfo>,
    #[serde(default)]
    pub physical_disks: Vec<PhysicalDiskInfo>,
    #[serde(default)]
    pub read_mbps: Option<f64>,
    #[serde(default)]
    pub write_mbps: Option<f64>,
    #[serde(default)]
    pub folders: Vec<StorageFolderInfo>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DetailedNetworkInfo {
    #[serde(default)]
    pub adapter: String,
    #[serde(default)]
    pub connection_type: String,
    #[serde(default)]
    pub link_speed_mbps: Option<u32>,
    #[serde(default)]
    pub download_mbps: Option<f64>,
    #[serde(default)]
    pub upload_mbps: Option<f64>,
    #[serde(default)]
    pub total_download_mb: Option<f64>,
    #[serde(default)]
    pub total_upload_mb: Option<f64>,
    #[serde(default)]
    pub clipforge_download_mbps: f64,
    #[serde(default)]
    pub backend_latency_ms: Option<f64>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DetailedHardwareState {
    #[serde(default)]
    pub gpus: Vec<DetailedGpuItem>,
    #[serde(default)]
    pub cpu: DetailedCpuInfo,
    #[serde(default)]
    pub memory: DetailedMemoryInfo,
    #[serde(default)]
    pub storage: DetailedStorageInfo,
    #[serde(default)]
    pub network: DetailedNetworkInfo,
    #[serde(default)]
    pub reported_total_power_w: Option<f64>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct AiGenerationSummary {
    #[serde(default)]
    pub loaded_models: usize,
    #[serde(default)]
    pub active_jobs: usize,
    #[serde(default)]
    pub queued_jobs: usize,
    #[serde(default)]
    pub active_backend: String,
    #[serde(default)]
    pub selected_gpu: String,
    #[serde(default)]
    pub total_model_vram_gb: f64,
    #[serde(default)]
    pub available_gen_vram_gb: Option<f64>,
    #[serde(default)]
    pub last_gen_speed: Option<String>,
    #[serde(default)]
    pub profile: String,
    #[serde(default)]
    pub comfyui_online: bool,
    #[serde(default)]
    pub comfyui_latency_ms: Option<f64>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HealthWarningItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub severity: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub action_id: String,
    #[serde(default)]
    pub action_label: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SystemHealthState {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub level: String,
    #[serde(default)]
    pub warnings: Vec<HealthWarningItem>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ResourceModelItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub architecture: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub file_path: String,
    #[serde(default)]
    pub file_size_gb: Option<f64>,
    #[serde(default)]
    pub parameter_count: String,
    #[serde(default)]
    pub quantization: String,
    #[serde(default)]
    pub precision: String,
    #[serde(default)]
    pub host_gpu: String,
    #[serde(default)]
    pub vram_mb: Option<f64>,
    #[serde(default)]
    pub ram_mb: Option<f64>,
    #[serde(default)]
    pub memory_source: String,
    #[serde(default)]
    pub cpu_offloaded: bool,
    #[serde(default)]
    pub last_used_sec_ago: Option<f64>,
    #[serde(default)]
    pub associated_jobs: Vec<String>,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub protected_active: bool,
    #[serde(default)]
    pub installed: bool,
    #[serde(default)]
    pub alternatives: Vec<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ResourceModelsState {
    #[serde(default)]
    pub loaded_count: usize,
    #[serde(default)]
    pub installed_count: usize,
    #[serde(default)]
    pub total_catalog_count: usize,
    #[serde(default)]
    pub attributed_model_vram_mb: f64,
    #[serde(default)]
    pub other_allocations_mb: Option<f64>,
    #[serde(default)]
    pub total_vram_used_mb: Option<f64>,
    #[serde(default)]
    pub total_vram_mb: Option<f64>,
    #[serde(default)]
    pub selective_unload_note: String,
    #[serde(default)]
    pub items: Vec<ResourceModelItem>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ResourceProcessItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub pid: Option<u32>,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub group: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub assigned_gpu: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub stage: String,
    #[serde(default)]
    pub progress_pct: Option<f64>,
    #[serde(default)]
    pub cpu_pct: Option<f64>,
    #[serde(default)]
    pub gpu_pct: Option<f64>,
    #[serde(default)]
    pub ram_mb: Option<f64>,
    #[serde(default)]
    pub vram_mb: Option<f64>,
    #[serde(default)]
    pub elapsed_sec: Option<f64>,
    #[serde(default)]
    pub eta_sec: Option<f64>,
    #[serde(default)]
    pub backend: String,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub priority: String,
    #[serde(default)]
    pub step: Option<u32>,
    #[serde(default)]
    pub total_steps: Option<u32>,
    #[serde(default)]
    pub it_per_sec: Option<f64>,
    #[serde(default)]
    pub logs: Vec<String>,
    #[serde(default)]
    pub can_cancel: bool,
    #[serde(default)]
    pub can_pause: bool,
    #[serde(default)]
    pub can_resume: bool,
    #[serde(default)]
    pub can_force_stop: bool,
    #[serde(default)]
    pub can_restart: bool,
    #[serde(default)]
    pub can_reorder: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ResourceProcessesState {
    #[serde(default)]
    pub active_jobs: usize,
    #[serde(default)]
    pub queued_jobs: usize,
    #[serde(default)]
    pub active_downloads: usize,
    #[serde(default)]
    pub total_count: usize,
    #[serde(default)]
    pub queue_paused: bool,
    #[serde(default)]
    pub queue_pause_reason: Option<String>,
    #[serde(default)]
    pub items: Vec<ResourceProcessItem>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct AccelBackendItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub detail: String,
    #[serde(default = "default_true")]
    pub relevant: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DependencyCheckItem {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub detail: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct InteractiveCompatResult {
    #[serde(default)]
    pub model_id: String,
    #[serde(default)]
    pub model_name: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub verdict: String,
    #[serde(default)]
    pub verdict_label: String,
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub est_vram_min_gb: Option<f64>,
    #[serde(default)]
    pub est_vram_max_gb: Option<f64>,
    #[serde(default)]
    pub est_ram_gb: Option<f64>,
    #[serde(default)]
    pub disk_gb: Option<f64>,
    #[serde(default)]
    pub gpu_total_vram_gb: Option<f64>,
    #[serde(default)]
    pub gpu_free_vram_gb: Option<f64>,
    #[serde(default)]
    pub recommendations: Vec<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HistorySeriesMap {
    #[serde(default)]
    pub gpu_util: Vec<Option<f32>>,
    #[serde(default)]
    pub vram_pct: Vec<Option<f32>>,
    #[serde(default)]
    pub shared_gpu_mb: Vec<Option<f32>>,
    #[serde(default)]
    pub cpu_util: Vec<Option<f32>>,
    #[serde(default)]
    pub ram_pct: Vec<Option<f32>>,
    #[serde(default)]
    pub gpu_temp: Vec<Option<f32>>,
    #[serde(default)]
    pub cpu_temp: Vec<Option<f32>>,
    #[serde(default)]
    pub gpu_power: Vec<Option<f32>>,
    #[serde(default)]
    pub disk_read_mbps: Vec<Option<f32>>,
    #[serde(default)]
    pub disk_write_mbps: Vec<Option<f32>>,
    #[serde(default)]
    pub net_down_mbps: Vec<Option<f32>>,
    #[serde(default)]
    pub net_up_mbps: Vec<Option<f32>>,
    #[serde(default)]
    pub gen_active: Vec<Option<f32>>,
    #[serde(default)]
    pub model_vram_mb: Vec<Option<f32>>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HistoryWindow {
    #[serde(default)]
    pub range: String,
    #[serde(default)]
    pub point_count: usize,
    #[serde(default)]
    pub series: HistorySeriesMap,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SessionStatistics {
    #[serde(default)]
    pub session_uptime_sec: f64,
    #[serde(default)]
    pub sample_count: usize,
    #[serde(default)]
    pub avg_gpu_util_pct: Option<f64>,
    #[serde(default)]
    pub peak_gpu_util_pct: Option<f64>,
    #[serde(default)]
    pub avg_vram_pct: Option<f64>,
    #[serde(default)]
    pub peak_vram_pct: Option<f64>,
    #[serde(default)]
    pub avg_cpu_util_pct: Option<f64>,
    #[serde(default)]
    pub peak_cpu_util_pct: Option<f64>,
    #[serde(default)]
    pub peak_ram_pct: Option<f64>,
    #[serde(default)]
    pub max_gpu_temp_c: Option<f64>,
    #[serde(default)]
    pub max_cpu_temp_c: Option<f64>,
    #[serde(default)]
    pub avg_generation_sec: Option<f64>,
    #[serde(default)]
    pub total_generation_time_sec: f64,
    #[serde(default)]
    pub total_idle_time_sec: f64,
    #[serde(default)]
    pub thermal_throttle_events: usize,
    #[serde(default)]
    pub oom_events: usize,
    #[serde(default)]
    pub backend_disconnects: usize,
    #[serde(default)]
    pub failed_generations: usize,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SystemEventEntry {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub timestamp: f64,
    #[serde(default)]
    pub level: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub message: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DiagnosticCheckItem {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub detail: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DiagnosticReport {
    #[serde(default)]
    pub timestamp: f64,
    #[serde(default)]
    pub checks: Vec<DiagnosticCheckItem>,
    #[serde(default)]
    pub passed: usize,
    #[serde(default)]
    pub warnings: usize,
    #[serde(default)]
    pub failed: usize,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct TelemetryStatusInfo {
    #[serde(default)]
    pub active: bool,
    #[serde(default)]
    pub paused: bool,
    #[serde(default)]
    pub stale: bool,
    #[serde(default)]
    pub sample_age_sec: Option<f64>,
    #[serde(default)]
    pub refresh_ms: u64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HardwareProfileMeta {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub description: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct MemoryFreeResult {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub before_vram_mb: Option<f64>,
    #[serde(default)]
    pub after_vram_mb: Option<f64>,
    #[serde(default)]
    pub freed_vram_mb: Option<f64>,
    #[serde(default)]
    pub timestamp: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct MemoryMgmtStatus {
    #[serde(default)]
    pub free_count: usize,
    #[serde(default)]
    pub last_free: Option<MemoryFreeResult>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct QuickBenchmarkRun {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub timestamp: f64,
    #[serde(default)]
    pub score: u32,
    #[serde(default)]
    pub rating: String,
    #[serde(default)]
    pub gpu_name: String,
    #[serde(default)]
    pub vram_gb: Option<f64>,
    #[serde(default)]
    pub cpu_hash_mbps: f64,
    #[serde(default)]
    pub ram_bandwidth_gbps: f64,
    #[serde(default)]
    pub storage_write_mbps: f64,
    #[serde(default)]
    pub storage_read_mbps: f64,
    #[serde(default)]
    pub encode_fps: f64,
    #[serde(default)]
    pub encode_codec: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct JobBenchmarkEntry {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub model_id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub duration_sec: f64,
    #[serde(default)]
    pub vram_used_mb: Option<f64>,
    #[serde(default)]
    pub gpu_temp_c: Option<f64>,
    #[serde(default)]
    pub gpu_power_w: Option<f64>,
    #[serde(default)]
    pub timestamp: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HardwareBenchmarks {
    #[serde(default)]
    pub running: bool,
    #[serde(default)]
    pub stage: String,
    #[serde(default)]
    pub pct: f64,
    #[serde(default)]
    pub quick_runs: Vec<QuickBenchmarkRun>,
    #[serde(default)]
    pub job_runs: Vec<JobBenchmarkEntry>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ModelCompatItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub disk_gb: f64,
    #[serde(default)]
    pub est_vram_gb: f64,
    #[serde(default)]
    pub est_ram_gb: f64,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub warning: Option<String>,
    #[serde(default)]
    pub recommended_alt: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DownloadsSummary {
    #[serde(default)]
    pub active_count: usize,
    #[serde(default)]
    pub queued_count: usize,
    #[serde(default)]
    pub paused_count: usize,
    #[serde(default)]
    pub retrying_count: usize,
    #[serde(default)]
    pub completed_count: usize,
    #[serde(default)]
    pub failed_count: usize,
    #[serde(default)]
    pub canceled_count: usize,
    #[serde(default)]
    pub total_bytes: u64,
    #[serde(default)]
    pub downloaded_bytes: u64,
    #[serde(default)]
    pub remaining_bytes: u64,
    #[serde(default)]
    pub pct: f64,
    #[serde(default)]
    pub speed_mbps: f64,
    #[serde(default)]
    pub eta_sec: Option<f64>,
    #[serde(default)]
    pub disk: DiskSpaceInfo,
    #[serde(default)]
    pub settings: DownloadSettingsInfo,
    #[serde(default)]
    pub shutdown: ShutdownStatusInfo,
    #[serde(default)]
    pub history: Vec<DownloadHistoryEntry>,
    #[serde(default)]
    pub items: Vec<DownloadCenterItem>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DiskSpaceInfo {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub free_bytes: u64,
    #[serde(default)]
    pub total_bytes: u64,
    #[serde(default)]
    pub required_bytes: u64,
    #[serde(default)]
    pub low_space: bool,
    #[serde(default)]
    pub insufficient_space: bool,
    #[serde(default)]
    pub warning_message: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DownloadSettingsInfo {
    #[serde(default)]
    pub speed_limit_mbps: f64,
    #[serde(default = "default_max_concurrent")]
    pub max_concurrent: usize,
    #[serde(default)]
    pub custom_destination: String,
    #[serde(default = "default_true")]
    pub auto_install_dependencies: bool,
    #[serde(default = "default_true")]
    pub desktop_notifications: bool,
    #[serde(default = "default_true")]
    pub auto_retry_on_disconnect: bool,
    #[serde(default = "default_true")]
    pub auto_resume_on_startup: bool,
    #[serde(default = "default_true")]
    pub verify_integrity: bool,
    #[serde(default = "default_disk_warn")]
    pub disk_warning_gb: f64,
}

fn default_max_concurrent() -> usize { 2 }
fn default_disk_warn() -> f64 { 5.0 }

impl Default for DownloadSettingsInfo {
    fn default() -> Self {
        Self {
            speed_limit_mbps: 0.0,
            max_concurrent: 2,
            custom_destination: String::new(),
            auto_install_dependencies: true,
            desktop_notifications: true,
            auto_retry_on_disconnect: true,
            auto_resume_on_startup: true,
            verify_integrity: true,
            disk_warning_gb: 5.0,
        }
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ShutdownStatusInfo {
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub countdown_active: bool,
    #[serde(default)]
    pub countdown_sec: Option<f64>,
    #[serde(default)]
    pub triggered: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DownloadHistoryEntry {
    #[serde(default)]
    pub entry_id: String,
    #[serde(default)]
    pub task_id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub duration_sec: f64,
    #[serde(default)]
    pub avg_speed_mbps: f64,
    #[serde(default)]
    pub verified: bool,
    #[serde(default)]
    pub checksum_algo: String,
    #[serde(default)]
    pub destination_dir: String,
    #[serde(default)]
    pub dest_paths: Vec<String>,
    #[serde(default)]
    pub completed_at: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DownloadLogEntry {
    #[serde(default)]
    pub ts: f64,
    #[serde(default)]
    pub level: String,
    #[serde(default)]
    pub stage: String,
    #[serde(default)]
    pub message: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DownloadCenterItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub subtitle: String,
    #[serde(default)]
    pub priority: i64,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub stage: String,
    #[serde(default)]
    pub stage_pct: f64,
    #[serde(default)]
    pub stage_detail: String,
    #[serde(default)]
    pub downloaded_bytes: u64,
    #[serde(default)]
    pub total_bytes: u64,
    #[serde(default)]
    pub remaining_bytes: u64,
    #[serde(default)]
    pub pct: f64,
    #[serde(default)]
    pub speed_mbps: f64,
    #[serde(default)]
    pub eta_sec: Option<f64>,
    #[serde(default)]
    pub file_index: usize,
    #[serde(default)]
    pub total_files: usize,
    #[serde(default)]
    pub current_file: String,
    #[serde(default)]
    pub destination_dir: String,
    #[serde(default)]
    pub dest_paths: Vec<String>,
    #[serde(default)]
    pub verified: bool,
    #[serde(default)]
    pub checksum_algo: String,
    #[serde(default)]
    pub checksum_value: Option<String>,
    #[serde(default)]
    pub retry_count: usize,
    #[serde(default)]
    pub max_retries: usize,
    #[serde(default)]
    pub next_retry_in_sec: Option<f64>,
    #[serde(default)]
    pub dependency_for: Option<String>,
    #[serde(default)]
    pub can_pause: bool,
    #[serde(default)]
    pub can_resume: bool,
    #[serde(default)]
    pub can_cancel: bool,
    #[serde(default)]
    pub can_retry: bool,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub logs: Vec<DownloadLogEntry>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CheckpointInfo {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub folder: String,
    #[serde(default)]
    pub family: String,
    #[serde(default)]
    pub compatible_models: Vec<String>,
    #[serde(default)]
    pub size_gb: f64,
    #[serde(default)]
    pub is_builtin: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct StarterPack {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub badge: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub model_ids: Vec<String>,
    #[serde(default)]
    pub recommended: bool,
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub ready_count: usize,
    #[serde(default)]
    pub total_models: usize,
    #[serde(default)]
    pub total_gb: f64,
    #[serde(default)]
    pub missing_gb: f64,
    #[serde(default)]
    pub downloading: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CivitaiStatus {
    #[serde(default)]
    pub has_api_key: bool,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub downloads: Vec<CivitaiDownload>,
    #[serde(default)]
    pub curated: Vec<CivitaiCuratedPick>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CivitaiCuratedPick {
    #[serde(default)]
    pub model_id: u64,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub model_type: String,
    #[serde(default)]
    pub base_model: String,
    #[serde(default)]
    pub target_subdir: String,
    #[serde(default)]
    pub family: String,
    #[serde(default)]
    pub suggested_model: String,
    #[serde(default)]
    pub badge: String,
    #[serde(default)]
    pub tagline: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CivitaiVersionChoice {
    #[serde(default)]
    pub version_id: u64,
    #[serde(default)]
    pub version_name: String,
    #[serde(default)]
    pub base_model: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub size_mb: f64,
    #[serde(default)]
    pub target_subdir: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CivitaiModelItem {
    #[serde(default)]
    pub model_id: u64,
    #[serde(default)]
    pub version_id: u64,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub version_name: String,
    #[serde(default)]
    pub creator: String,
    #[serde(default)]
    pub model_type: String,
    #[serde(default)]
    pub base_model: String,
    #[serde(default)]
    pub downloads: u64,
    #[serde(default)]
    pub thumbs_up: u64,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub size_mb: f64,
    #[serde(default)]
    pub download_url: String,
    #[serde(default)]
    pub trained_words: Vec<String>,
    #[serde(default)]
    pub target_subdir: String,
    #[serde(default)]
    pub family: String,
    #[serde(default)]
    pub suggested_model: String,
    #[serde(default)]
    pub web_url: String,
    #[serde(default)]
    pub versions: Vec<CivitaiVersionChoice>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CivitaiDownload {
    #[serde(default)]
    pub download_id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub target_subdir: String,
    #[serde(default)]
    pub model_type: String,
    #[serde(default)]
    pub base_model: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub downloaded_mb: f64,
    #[serde(default)]
    pub total_mb: f64,
    #[serde(default)]
    pub pct: f64,
    #[serde(default)]
    pub speed_mbps: f64,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ModelInfo {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub display_name: String,
    #[serde(default)]
    pub badge: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub variant: String,
    #[serde(default)]
    pub requires_image: bool,
    #[serde(default)]
    pub supports_image: bool,
    #[serde(default)]
    pub supports_end_image: bool,
    #[serde(default)]
    pub supports_second_image: bool,
    #[serde(default)]
    pub supports_audio: bool,
    #[serde(default)]
    pub requires_audio: bool,
    #[serde(default)]
    pub present_count: usize,
    #[serde(default)]
    pub total_files: usize,
    #[serde(default)]
    pub total_gb: f64,
    #[serde(default)]
    pub missing_gb: f64,
    #[serde(default)]
    pub defaults: ModelDefaults,
    #[serde(default)]
    pub download: Option<DownloadProgress>,
    #[serde(default)]
    pub missing_files: Vec<MissingFile>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct MissingFile {
    #[serde(default)]
    pub file: String,
    #[serde(default)]
    pub size_gb: f64,
    #[serde(default)]
    pub partial_gb: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ModelDefaults {
    #[serde(default)]
    pub width: u32,
    #[serde(default)]
    pub height: u32,
    #[serde(default)]
    pub steps: u32,
    #[serde(default)]
    pub cfg: f64,
    #[serde(default)]
    pub frames: Option<u32>,
    #[serde(default)]
    pub fps: Option<u32>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DownloadProgress {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub current_file: String,
    #[serde(default)]
    pub file_index: usize,
    #[serde(default)]
    pub total_files: usize,
    #[serde(default)]
    pub downloaded_gb: f64,
    #[serde(default)]
    pub total_gb: f64,
    #[serde(default)]
    pub pct: f64,
    #[serde(default)]
    pub speed_mbps: f64,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct GenJob {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub prompt: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub progress_pct: u32,
    #[serde(default)]
    pub preview_data_url: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PresetMeta {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub suffix: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CameraMeta {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub suffix: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct AssetMeta {
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub checkpoint_override: Option<String>,
    #[serde(default)]
    pub raw_prompt: Option<String>,
    #[serde(default)]
    pub prompt: Option<String>,
    #[serde(default)]
    pub negative_prompt: Option<String>,
    #[serde(default)]
    pub style_preset: Option<String>,
    #[serde(default)]
    pub camera_preset: Option<String>,
    #[serde(default)]
    pub seed: Option<i64>,
    #[serde(default)]
    pub steps: Option<u32>,
    #[serde(default)]
    pub cfg: Option<f64>,
    #[serde(default)]
    pub denoise: Option<f64>,
    #[serde(default)]
    pub width: Option<u32>,
    #[serde(default)]
    pub height: Option<u32>,
    #[serde(default)]
    pub image_path: Option<String>,
    #[serde(default)]
    pub image_path_2: Option<String>,
    #[serde(default)]
    pub parent_image: Option<String>,
    #[serde(default)]
    pub parent_video: Option<String>,
    #[serde(default)]
    pub duration_sec: Option<f64>,
    #[serde(default)]
    pub num_frames: Option<u32>,
    #[serde(default)]
    pub fps: Option<f64>,
    #[serde(default)]
    pub stitched_from: Option<Vec<String>>,
    #[serde(default)]
    pub inpainted: Option<bool>,
    #[serde(default)]
    pub face_detailed: Option<bool>,
    #[serde(default)]
    pub hd_scale: Option<u32>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct GalleryImage {
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub image_path: String,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub mtime: f64,
    #[serde(default)]
    pub meta: Option<AssetMeta>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct VaultVideo {
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub video_path: String,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub mtime: f64,
    #[serde(default)]
    pub meta: Option<AssetMeta>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct AudioMeta {
    #[serde(default)]
    pub subtype: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub tags: Option<String>,
    #[serde(default)]
    pub lyrics: Option<String>,
    #[serde(default)]
    pub text: Option<String>,
    #[serde(default)]
    pub speaker: Option<String>,
    #[serde(default)]
    pub speech_style: Option<String>,
    #[serde(default)]
    pub music_style: Option<String>,
    #[serde(default)]
    pub background_music: Option<bool>,
    #[serde(default)]
    pub instrumental: Option<bool>,
    #[serde(default)]
    pub duration_sec: Option<f64>,
    #[serde(default)]
    pub bpm: Option<u32>,
    #[serde(default)]
    pub keyscale: Option<String>,
    #[serde(default)]
    pub seed: Option<i64>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct AudioTrack {
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub audio_path: String,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub mtime: f64,
    #[serde(default)]
    pub meta: Option<AudioMeta>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct BuiltinVoice {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub hint: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct RefImageItem {
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub image_path: String,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub mtime: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CastMember {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub handle: String,
    #[serde(default)]
    pub photo_path: String,
    #[serde(default)]
    pub extra_photos: Vec<String>,
    #[serde(default)]
    pub photo_count: usize,
    #[serde(default)]
    pub has_voice: bool,
    #[serde(default)]
    pub voice_path: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct VoiceStatus {
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub kokoro_ready: bool,
    #[serde(default)]
    pub builtin_tts_ready: bool,
    #[serde(default)]
    pub builtin_voices: Vec<BuiltinVoice>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DirectorStatus {
    #[serde(default)]
    pub available: bool,
    #[serde(default)]
    pub is_ollama: bool,
    #[serde(default)]
    pub is_lmstudio: bool,
    #[serde(default)]
    pub can_auto_start_lms: bool,
    #[serde(default)]
    pub has_uncensored: bool,
    #[serde(default)]
    pub recommended_model: Option<String>,
    #[serde(default)]
    pub recommended_uncensored_pull: String,
    #[serde(default)]
    pub model_details: Vec<DirectorModelDetail>,
    #[serde(default)]
    pub pull: Option<DirectorPullState>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DirectorModelDetail {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub uncensored: bool,
    #[serde(default)]
    pub size_gb: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DirectorPullState {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub pct: f64,
    #[serde(default)]
    pub message: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct LoraInfo {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub family: String,
    #[serde(default)]
    pub size_mb: f64,
    #[serde(default)]
    pub is_builtin: bool,
    #[serde(default)]
    pub trigger: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SfxItem {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub emoji: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub duration_sec: f64,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct StoryboardBeat {
    #[serde(default)]
    pub prompt: String,
    #[serde(default = "default_none_str")]
    pub camera_preset: String,
    #[serde(default)]
    pub caption: String,
    #[serde(default)]
    pub sfx_id: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DirectorExpandResponse {
    #[serde(default)]
    pub prompt: String,
    #[serde(default)]
    pub negative_prompt: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub refusal_bypassed: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct RenderReport {
    #[serde(default)]
    pub output_path: String,
    #[serde(default)]
    pub duration_sec: f64,
    #[serde(default)]
    pub file_size_bytes: u64,
    #[serde(default)]
    pub render_time_sec: f64,
    #[serde(default)]
    pub encoder: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct StitchReport {
    #[serde(default)]
    pub clips_count: usize,
    #[serde(default)]
    pub stitched_duration_sec: f64,
    #[serde(default)]
    pub saved_dead_air_sec: f64,
    #[serde(default)]
    pub subtitles_count: usize,
}
