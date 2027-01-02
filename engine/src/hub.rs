use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU32, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use crate::dsp::{
    build_keepalive_wav, classify_audio_source, compute_spectrum_32, encode_spatial_mono,
    encode_stamped_stereo, layout_for_count, le_bytes_to_f32_vec, parse_device_label,
    quad_vbap_weights, tier_rank, SurroundProcessor,
};
use crate::json::{escape_json, parse_json};
use crate::streams::{
    find_ffmpeg, find_mediamtx, serve_live_http_stream, HlsAlacProducer, WebRtcHub, CREATE_NO_WINDOW,
};
use crate::vban::VbanUdpSender;
use crate::ws::{ws_accept, ws_frame, ws_read_frame};

pub const BUILD_TAG: &str = "v7.1";
const EXIT_DEVICE_CHANGED: i32 = 42;
const PLAYER_HTML_FALLBACK: &str = include_str!("../../web/player.html");

// ---------------------------------------------------------------------------
// Bounded Lock-Free-Style Condvar Queues (Zero GC pause, Drop-Oldest)
// ---------------------------------------------------------------------------
pub struct PcmQueue {
    state: Mutex<(VecDeque<Vec<f32>>, bool)>,
    cv: Condvar,
    cap: usize,
}

impl PcmQueue {
    pub fn new(cap: usize) -> Self {
        Self { state: Mutex::new((VecDeque::with_capacity(cap), false)), cv: Condvar::new(), cap }
    }
    pub fn push(&self, samples: Vec<f32>) {
        let mut g = self.state.lock().unwrap();
        if g.1 { return; }
        while g.0.len() >= self.cap {
            g.0.pop_front();
        }
        g.0.push_back(samples);
        self.cv.notify_one();
    }
    pub fn pop_timeout(&self, timeout: Duration) -> Option<Vec<f32>> {
        let mut g = self.state.lock().unwrap();
        if g.0.is_empty() && !g.1 {
            let (ng, _) = self.cv.wait_timeout(g, timeout).unwrap();
            g = ng;
        }
        g.0.pop_front()
    }
    pub fn close(&self) {
        let mut g = self.state.lock().unwrap();
        g.1 = true;
        self.cv.notify_all();
    }
    pub fn is_closed(&self) -> bool {
        self.state.lock().unwrap().1
    }
}

pub struct WsQueue {
    state: Mutex<(VecDeque<Vec<u8>>, usize, bool)>,
    cv: Condvar,
}

impl WsQueue {
    pub fn new(max_frames: usize) -> Self {
        Self { state: Mutex::new((VecDeque::with_capacity(48), max_frames, false)), cv: Condvar::new() }
    }
    pub fn set_max_frames(&self, max_frames: usize) {
        let mut g = self.state.lock().unwrap();
        g.1 = max_frames;
        while g.0.len() > max_frames {
            g.0.pop_front();
        }
    }
    pub fn push(&self, frame: Vec<u8>) {
        let mut g = self.state.lock().unwrap();
        if g.2 { return; }
        if g.0.len() >= g.1 {
            let keep = ((g.1 as f64 * 0.65) as usize).max(10);
            while g.0.len() > keep {
                g.0.pop_front();
            }
        }
        g.0.push_back(frame);
        self.cv.notify_one();
    }
    pub fn pop_timeout(&self, timeout: Duration) -> Option<Vec<u8>> {
        let mut g = self.state.lock().unwrap();
        if g.0.is_empty() && !g.2 {
            let (ng, _) = self.cv.wait_timeout(g, timeout).unwrap();
            g = ng;
        }
        g.0.pop_front()
    }
    pub fn close(&self) {
        let mut g = self.state.lock().unwrap();
        g.2 = true;
        self.cv.notify_all();
    }
    pub fn is_closed(&self) -> bool {
        self.state.lock().unwrap().2
    }
}

// ---------------------------------------------------------------------------
// App Session & Client State
// ---------------------------------------------------------------------------
#[derive(Clone, Debug)]
pub struct AppInfo {
    pub pid: i32,
    pub proc_name: String,
    pub title: String,
    pub active: bool,
    pub peak: f64,
    pub tier: String,
    pub codec: String,
    pub short: String,
}

pub struct ClientState {
    pub id: u32,
    pub name: String,
    pub x: f64,
    pub z: f64,
    pub y: f64,
    pub quality: String,
    pub engine: String,
    pub ws_audio: bool,
    pub buffer_ms: i32,
    pub rtt_ms: f64,
    pub drift_ms: f64,
    pub remote_ip: String,
    pub q: Arc<WsQueue>,
    pub direct_tx: Option<Arc<Mutex<TcpStream>>>,
}

impl ClientState {
    fn role_label(&self) -> &'static str {
        if self.x.abs() < 0.25 && self.z > 0.25 { return "FC"; }
        if self.x.abs() < 0.25 && self.z < -0.25 { return "BC"; }
        if self.z.abs() < 0.25 && self.x < -0.25 { return "SL"; }
        if self.z.abs() < 0.25 && self.x > 0.25 { return "SR"; }
        match (self.z >= 0.0, self.x <= 0.0) {
            (true, true) => "FL",
            (true, false) => "FR",
            (false, true) => "RL",
            (false, false) => "RR",
        }
    }

    fn set_tune(&mut self, buf_ms: Option<i32>, quality: Option<&str>, engine: Option<&str>) {
        if let Some(eng) = engine {
            let el = eng.to_ascii_lowercase();
            if matches!(el.as_str(), "webrtc" | "native" | "sync") {
                self.engine = el.clone();
                self.ws_audio = el == "sync";
            }
        }
        if let Some(q) = quality {
            let mapped = match q.to_ascii_lowercase().as_str() {
                "sd" => "std",
                "hd" => "hires",
                "low" => "low",
                "std" => "std",
                "cd" => "cd",
                "hires" => "hires",
                _ => "",
            };
            if !mapped.is_empty() {
                self.quality = mapped.to_string();
            }
        }
        if let Some(bm) = buf_ms {
            let clamped = bm.clamp(20, 240);
            self.buffer_ms = clamped;
            let max_f = ((clamped / 40) + 14).clamp(16, 40) as usize;
            self.q.set_max_frames(max_f);
        }
    }
}

struct MeterSnapshot {
    rms_l: f32,
    rms_r: f32,
    peak_l: f32,
    peak_r: f32,
    wave_l: [f32; 64],
    wave_r: [f32; 64],
    updated_at: Option<Instant>,
}

impl Default for MeterSnapshot {
    fn default() -> Self {
        Self {
            rms_l: 0.0,
            rms_r: 0.0,
            peak_l: 0.0,
            peak_r: 0.0,
            wave_l: [0.0; 64],
            wave_r: [0.0; 64],
            updated_at: None,
        }
    }
}

struct RoomState {
    clients: Vec<Arc<Mutex<ClientState>>>,
    next_id: u32,
    room_mode: String,
    rear_gain: f64,
    device_name: String,
    capture_channels: usize,
    apps: Vec<AppInfo>,
    focus_pid: i32,
    focus_name: String,
    last_sources_sig: String,
}

// ---------------------------------------------------------------------------
// Central Audio Broadcaster (owns C++20 wasapi_capture.exe + DSP + Streams)
// ---------------------------------------------------------------------------
pub struct AudioBroadcaster {
    pub capture_exe: PathBuf,
    pub assets_dir: PathBuf,
    pub ffmpeg_exe: Option<PathBuf>,
    pub webrtc_ready: bool,
    pub host_ips: Vec<(String, String)>,
    pub port: AtomicU32,
    pub stop_flag: Arc<AtomicBool>,
    pub ready_flag: Arc<AtomicBool>,
    pub restart_capture: Arc<AtomicBool>,
    pub sample_rate_atomic: Arc<AtomicU32>,
    pub keepalive_wav: Vec<u8>,
    pub vban: VbanUdpSender,
    pub webrtc: Arc<WebRtcHub>,
    pub hls_alac: Arc<HlsAlacProducer>,
    room: Mutex<RoomState>,
    pcm_subs: Mutex<Vec<Arc<PcmQueue>>>,
    http_tx_hist: Mutex<HashMap<String, Vec<(Instant, usize)>>>,
    capture_pid: AtomicU32,
    focus_pid_atomic: AtomicI32,
    start_instant: Instant,
    dsp_state: Mutex<DspState>,
    meter_state: Mutex<MeterSnapshot>,
}

struct DspState {
    surround: SurroundProcessor,
    ws_coalesce: Vec<f32>,
    ws_coalesce_n: usize,
    seq: u32,
    pts_ms: f64,
    last_spec: Instant,
}

impl AudioBroadcaster {
    pub fn new(capture_exe: PathBuf, assets_dir: PathBuf, host_ips: Vec<(String, String)>) -> Arc<Self> {
        let ffmpeg_exe = find_ffmpeg();
        let mediamtx_exe = find_mediamtx();
        let webrtc_ready = ffmpeg_exe.is_some() && mediamtx_exe.is_some();
        let sr_atomic = Arc::new(AtomicU32::new(48000));
        let start = Instant::now();
        Arc::new(Self {
            capture_exe,
            assets_dir,
            webrtc_ready,
            host_ips,
            port: AtomicU32::new(8765),
            stop_flag: Arc::new(AtomicBool::new(false)),
            ready_flag: Arc::new(AtomicBool::new(false)),
            restart_capture: Arc::new(AtomicBool::new(false)),
            sample_rate_atomic: sr_atomic.clone(),
            keepalive_wav: build_keepalive_wav(),
            vban: VbanUdpSender::new(sr_atomic),
            webrtc: Arc::new(WebRtcHub::new(ffmpeg_exe.clone(), mediamtx_exe)),
            hls_alac: Arc::new(HlsAlacProducer::new(ffmpeg_exe.clone())),
            ffmpeg_exe,
            room: Mutex::new(RoomState {
                clients: Vec::new(),
                next_id: 1,
                room_mode: "stereo".into(),
                rear_gain: 1.15,
                device_name: "Menunggu audio...".into(),
                capture_channels: 2,
                apps: Vec::new(),
                focus_pid: 0,
                focus_name: String::new(),
                last_sources_sig: String::new(),
            }),
            pcm_subs: Mutex::new(Vec::new()),
            http_tx_hist: Mutex::new(HashMap::new()),
            capture_pid: AtomicU32::new(0),
            focus_pid_atomic: AtomicI32::new(0),
            start_instant: start,
            dsp_state: Mutex::new(DspState {
                surround: SurroundProcessor::new(48000),
                ws_coalesce: Vec::with_capacity(8192),
                ws_coalesce_n: 0,
                seq: 0,
                pts_ms: 0.0,
                last_spec: start,
            }),
            meter_state: Mutex::new(MeterSnapshot::default()),
        })
    }

    pub fn is_stopped(&self) -> bool {
        self.stop_flag.load(Ordering::Relaxed)
    }

    pub fn sample_rate(&self) -> u32 {
        self.sample_rate_atomic.load(Ordering::Relaxed)
    }

    pub fn host_ip_strings(&self) -> Vec<String> {
        self.host_ips.iter().map(|(ip, _)| ip.clone()).collect()
    }

    pub fn add_pcm_sub(&self) -> Arc<PcmQueue> {
        let q = Arc::new(PcmQueue::new(48));
        self.pcm_subs.lock().unwrap().push(q.clone());
        q
    }

    pub fn remove_pcm_sub(&self, target: &Arc<PcmQueue>) {
        let mut subs = self.pcm_subs.lock().unwrap();
        subs.retain(|q| !Arc::ptr_eq(q, target));
    }

    pub fn record_http_tx(&self, ip: &str, nbytes: usize) {
        if nbytes == 0 { return; }
        let now = Instant::now();
        let mut map = self.http_tx_hist.lock().unwrap();
        let hist = map.entry(ip.to_string()).or_default();
        hist.push((now, nbytes));
        if hist.len() > 120 || hist.first().map(|(t, _)| now.duration_since(*t) > Duration::from_secs(3)).unwrap_or(false) {
            hist.retain(|(t, _)| now.duration_since(*t) <= Duration::from_secs(3));
        }
    }

    pub fn get_http_bps(&self, ip: &str) -> u64 {
        let now = Instant::now();
        let win = Duration::from_millis(1600);
        let map = self.http_tx_hist.lock().unwrap();
        let mut total: usize = map.get(ip)
            .map(|h| h.iter().filter(|(t, _)| now.duration_since(*t) <= win).map(|(_, b)| *b).sum())
            .unwrap_or(0);
        if total == 0 {
            let active: Vec<usize> = map.values()
                .map(|h| h.iter().filter(|(t, _)| now.duration_since(*t) <= win).map(|(_, b)| *b).sum())
                .filter(|&s| s > 0)
                .collect();
            if active.len() == 1 {
                total = active[0];
            }
        }
        ((total as f64 * 8.0) / 1.6) as u64
    }

    pub fn meter_json(&self) -> String {
        let m = self.meter_state.lock().unwrap();
        let active = m.updated_at.map(|t| t.elapsed() <= Duration::from_millis(600)).unwrap_or(false);
        if !active {
            let z = vec!["0"; 64].join(",");
            return format!("{{\"active\":false,\"rmsL\":0,\"rmsR\":0,\"peakL\":0,\"peakR\":0,\"waveL\":[{z}],\"waveR\":[{z}]}}");
        }
        let wl: Vec<String> = m.wave_l.iter().map(|v| format!("{v:.3}")).collect();
        let wr: Vec<String> = m.wave_r.iter().map(|v| format!("{v:.3}")).collect();
        format!(
            "{{\"active\":true,\"rmsL\":{:.3},\"rmsR\":{:.3},\"peakL\":{:.3},\"peakR\":{:.3},\"waveL\":[{}],\"waveR\":[{}]}}",
            m.rms_l, m.rms_r, m.peak_l, m.peak_r, wl.join(","), wr.join(",")
        )
    }

    pub fn health_json(&self) -> String {
        let p = self.port.load(Ordering::Relaxed);
        let primary_ip = self.host_ips.first().map(|(ip, _)| ip.as_str()).unwrap_or("127.0.0.1");
        let url = format!("http://{primary_ip}:{p}");
        let ips_json: Vec<String> = self.host_ips.iter()
            .map(|(ip, lbl)| format!("[\"{}\",\"{}\"]", escape_json(ip), escape_json(lbl)))
            .collect();
        let r = self.room.lock().unwrap();
        format!(
            "{{\"ok\":true,\"version\":\"{}\",\"engine\":\"rust+cpp20\",\"ffmpeg\":{},\"webrtc\":{},\"vban\":{},\"device\":\"{}\",\"sampleRate\":{},\"channels\":{},\"mode\":\"{}\",\"listeners\":{},\"focusPid\":{},\"appsCount\":{},\"url\":\"{}\",\"port\":{},\"ips\":[{}]}}",
            BUILD_TAG,
            if self.ffmpeg_exe.is_some() { "true" } else { "false" },
            if self.webrtc_ready { "true" } else { "false" },
            self.vban.status_json(),
            escape_json(&r.device_name),
            self.sample_rate(),
            r.capture_channels,
            escape_json(&r.room_mode),
            r.clients.len(),
            r.focus_pid,
            r.apps.len(),
            escape_json(&url),
            p,
            ips_json.join(",")
        )
    }

    fn config_frame(&self) -> Vec<u8> {
        let r = self.room.lock().unwrap();
        let json = format!(
            "{{\"type\":\"config\",\"device\":\"{}\",\"sampleRate\":{},\"channels\":{},\"bitsPerSample\":32,\"format\":\"f32\",\"listeners\":{}}}",
            escape_json(&r.device_name),
            self.sample_rate(),
            r.capture_channels,
            r.clients.len()
        );
        ws_frame(0x1, json.as_bytes())
    }

    fn room_frame(&self) -> Vec<u8> {
        let r = self.room.lock().unwrap();
        let devs: Vec<String> = r.clients.iter().map(|ca| {
            let c = ca.lock().unwrap();
            format!(
                "{{\"id\":{},\"name\":\"{}\",\"x\":{:.3},\"z\":{:.3},\"y\":{:.3},\"rttMs\":{:.1},\"driftMs\":{:.1}}}",
                c.id, escape_json(&c.name), c.x, c.z, c.y, c.rtt_ms, c.drift_ms
            )
        }).collect();
        let json = format!(
            "{{\"type\":\"room\",\"mode\":\"{}\",\"rearGain\":{:.2},\"sourceChannels\":{},\"devices\":[{}]}}",
            escape_json(&r.room_mode), r.rear_gain, r.capture_channels, devs.join(",")
        );
        ws_frame(0x1, json.as_bytes())
    }

    fn sources_frame(&self) -> Vec<u8> {
        let sr = self.sample_rate();
        let r = self.room.lock().unwrap();
        let active_json = if r.focus_pid > 0 {
            if let Some(app) = r.apps.iter().find(|a| a.pid == r.focus_pid) {
                format!(
                    "{{\"name\":\"{}\",\"title\":\"{}\",\"codec\":\"{}\",\"short\":\"{}\",\"tier\":\"{}\",\"focused\":true,\"pid\":{}}}",
                    escape_json(&app.proc_name), escape_json(&app.title), escape_json(&app.codec),
                    escape_json(&app.short), escape_json(&app.tier), r.focus_pid
                )
            } else {
                format!(
                    "{{\"name\":\"{}\",\"title\":\"\",\"codec\":\"Menunggu suara aplikasi...\",\"short\":\"Fokus\",\"tier\":\"lossy\",\"focused\":true,\"pid\":{}}}",
                    escape_json(if r.focus_name.is_empty() { "App" } else { &r.focus_name }), r.focus_pid
                )
            }
        } else {
            let active: Vec<&AppInfo> = r.apps.iter().filter(|a| a.active || a.peak > 0.002).collect();
            let pool: Vec<&AppInfo> = if !active.is_empty() { active.clone() } else { r.apps.iter().collect() };
            if pool.is_empty() {
                let tier = if sr >= 88200 { "hires" } else { "lossy" };
                format!(
                    "{{\"name\":\"Semua Aplikasi\",\"title\":\"\",\"codec\":\"Mixer Windows · {:.1} kHz (Standby)\",\"short\":\"Standby\",\"tier\":\"{}\",\"focused\":false,\"pid\":0}}",
                    sr as f64 / 1000.0, tier
                )
            } else {
                let best = pool.iter().max_by(|a, b| {
                    tier_rank(&a.tier).cmp(&tier_rank(&b.tier))
                        .then_with(|| a.active.cmp(&b.active))
                        .then_with(|| a.peak.partial_cmp(&b.peak).unwrap_or(std::cmp::Ordering::Equal))
                }).unwrap();
                let extra = if active.len() > 1 { format!(" (+{} app)", active.len() - 1) } else { String::new() };
                format!(
                    "{{\"name\":\"{}\",\"title\":\"{}\",\"codec\":\"{}\",\"short\":\"{}\",\"tier\":\"{}\",\"focused\":false,\"pid\":{}}}",
                    escape_json(&format!("{}{}", best.proc_name, extra)), escape_json(&best.title),
                    escape_json(&best.codec), escape_json(&best.short), escape_json(&best.tier), best.pid
                )
            }
        };

        let apps_json: Vec<String> = r.apps.iter().map(|a| {
            format!(
                "{{\"pid\":{},\"proc\":\"{}\",\"title\":\"{}\",\"active\":{},\"peak\":{:.3},\"tier\":\"{}\",\"codec\":\"{}\",\"short\":\"{}\"}}",
                a.pid, escape_json(&a.proc_name), escape_json(&a.title),
                if a.active { "true" } else { "false" }, a.peak,
                escape_json(&a.tier), escape_json(&a.codec), escape_json(&a.short)
            )
        }).collect();

        let json = format!(
            "{{\"type\":\"sources\",\"focusPid\":{},\"sampleRate\":{},\"activeSource\":{},\"apps\":[{}]}}",
            r.focus_pid, sr, active_json, apps_json.join(",")
        );
        ws_frame(0x1, json.as_bytes())
    }

    fn broadcast_control(&self, frame: Vec<u8>) {
        let targets: Vec<Arc<Mutex<ClientState>>> = self.room.lock().unwrap().clients.clone();
        for ca in targets {
            let (tx_opt, q) = {
                let c = ca.lock().unwrap();
                (c.direct_tx.clone(), c.q.clone())
            };
            if let Some(tx) = tx_opt {
                if let Ok(mut s) = tx.lock() {
                    let _ = s.write_all(&frame);
                }
            } else {
                q.push(frame.clone());
            }
        }
    }

    fn add_client(&self, ua: &str, remote_ip: &str, direct_tx: Arc<Mutex<TcpStream>>) -> Arc<Mutex<ClientState>> {
        let cs = {
            let mut r = self.room.lock().unwrap();
            let cid = r.next_id;
            r.next_id += 1;
            let n_new = r.clients.len() + 1;
            let lay = layout_for_count(n_new);
            let slot_idx = r.clients.len();
            let pos = if slot_idx < lay.len() { lay[slot_idx] } else { (0.0, 0.0, 0.50) };
            let name = parse_device_label(ua, cid);
            let cs = Arc::new(Mutex::new(ClientState {
                id: cid,
                name,
                x: pos.0,
                z: pos.1,
                y: pos.2,
                quality: "hires".into(),
                engine: "sync".into(),
                ws_audio: true,
                buffer_ms: 140,
                rtt_ms: 0.0,
                drift_ms: 0.0,
                remote_ip: remote_ip.to_string(),
                q: Arc::new(WsQueue::new(20)),
                direct_tx: Some(direct_tx),
            }));
            r.clients.push(cs.clone());
            if matches!(n_new, 2 | 3 | 4) {
                for (i, c_arc) in r.clients.iter().enumerate() {
                    if i < lay.len() {
                        let mut c = c_arc.lock().unwrap();
                        c.x = lay[i].0;
                        c.z = lay[i].1;
                        c.y = lay[i].2;
                    }
                }
            }
            cs
        };
        self.broadcast_control(self.room_frame());
        cs
    }

    fn remove_client(&self, target: &Arc<Mutex<ClientState>>) {
        {
            let mut r = self.room.lock().unwrap();
            r.clients.retain(|c| !Arc::ptr_eq(c, target));
            if r.room_mode == "surround" && r.clients.len() < 2 {
                r.room_mode = "stereo".into();
            }
        }
        self.broadcast_control(self.room_frame());
    }

    fn set_room_mode(&self, mode: &str) -> Result<(), &'static str> {
        let ml = mode.to_ascii_lowercase();
        if !matches!(ml.as_str(), "mono" | "stereo" | "surround") {
            return Err("invalid_mode");
        }
        {
            let mut r = self.room.lock().unwrap();
            if ml == "surround" && r.clients.len() < 2 {
                return Err("need_2_devices");
            }
            r.room_mode = ml;
        }
        self.broadcast_control(self.room_frame());
        Ok(())
    }

    fn set_focus_pid(&self, pid: i32) {
        let want = pid.max(0);
        let changed = {
            let mut r = self.room.lock().unwrap();
            if want > 0 {
                if let Some(hit) = r.apps.iter().find(|a| a.pid == want).cloned() {
                    r.focus_pid = want;
                    r.focus_name = hit.proc_name;
                    true
                } else {
                    false
                }
            } else {
                r.focus_pid = 0;
                r.focus_name.clear();
                true
            }
        };
        if !changed { return; }
        self.focus_pid_atomic.store(want, Ordering::Relaxed);
        self.room.lock().unwrap().last_sources_sig.clear();
        self.restart_capture.store(true, Ordering::Relaxed);
        let cpid = self.capture_pid.load(Ordering::Relaxed);
        if cpid > 0 {
            let _ = Command::new("taskkill").args(["/PID", &cpid.to_string(), "/F"]).stdout(Stdio::null()).stderr(Stdio::null()).creation_flags(CREATE_NO_WINDOW).status();
        }
        self.broadcast_control(self.sources_frame());
    }

    fn send_chime(&self, target_id: u32) {
        let (targets, label) = {
            let r = self.room.lock().unwrap();
            let mut lbl = "FL";
            for ca in &r.clients {
                let c = ca.lock().unwrap();
                if c.id == target_id {
                    lbl = c.role_label();
                    break;
                }
            }
            (r.clients.clone(), lbl)
        };
        let frm = ws_frame(0x1, format!("{{\"type\":\"chime\",\"targetId\":{target_id},\"label\":\"{label}\"}}").as_bytes());
        for ca in targets {
            let tx_opt = ca.lock().unwrap().direct_tx.clone();
            if let Some(tx) = tx_opt {
                if let Ok(mut s) = tx.lock() { let _ = s.write_all(&frm); }
            }
        }
    }

    fn start_sweep(self: &Arc<Self>) {
        let me = self.clone();
        thread::spawn(move || {
            let ids: Vec<u32> = {
                let r = me.room.lock().unwrap();
                let mut pairs: Vec<(u8, u32)> = r.clients.iter().map(|ca| {
                    let c = ca.lock().unwrap();
                    let ord = match c.role_label() {
                        "FL" => 0, "FC" => 1, "FR" => 2, "SR" => 3, "RR" => 4, "BC" => 5, "RL" => 6, "SL" => 7, _ => 99,
                    };
                    (ord, c.id)
                }).collect();
                pairs.sort();
                pairs.into_iter().take(6).map(|(_, id)| id).collect()
            };
            for id in ids {
                if me.is_stopped() { break; }
                me.send_chime(id);
                thread::sleep(Duration::from_millis(460));
            }
        });
    }

    fn to_stereo_f32(&self, raw: &[f32], in_ch: usize, mode: &str) -> Vec<f32> {
        if in_ch >= 4 {
            let nf = raw.len() / 4;
            let mut out = Vec::with_capacity(nf * 2);
            for i in 0..nf {
                let mut l = (raw[i * 4] + 0.65 * raw[i * 4 + 2]).clamp(-1.0, 1.0);
                let mut r = (raw[i * 4 + 1] + 0.65 * raw[i * 4 + 3]).clamp(-1.0, 1.0);
                if mode == "mono" {
                    let m = 0.5 * (l + r);
                    l = m;
                    r = m;
                }
                out.push(l);
                out.push(r);
            }
            return out;
        }
        if mode == "mono" {
            let nf = raw.len() / 2;
            let mut out = Vec::with_capacity(nf * 2);
            for i in 0..nf {
                let m = 0.5 * (raw[i * 2] + raw[i * 2 + 1]);
                out.push(m);
                out.push(m);
            }
            return out;
        }
        raw.to_vec()
    }

    fn broadcast_audio(&self, raw_f32: &[f32], in_ch: usize) {
        if in_ch >= 2 && raw_f32.len() >= in_ch {
            let nf = raw_f32.len() / in_ch;
            let mut sum_l = 0.0f64;
            let mut sum_r = 0.0f64;
            let mut pk_l = 0.0f32;
            let mut pk_r = 0.0f32;
            let mut wl = [0.0f32; 64];
            let mut wr = [0.0f32; 64];
            let has_rear = in_ch >= 4;
            for i in 0..nf {
                let b = i * in_ch;
                let l = if has_rear { (raw_f32[b] + 0.5 * raw_f32[b + 2]).clamp(-1.0, 1.0) } else { raw_f32[b].clamp(-1.0, 1.0) };
                let r = if has_rear { (raw_f32[b + 1] + 0.5 * raw_f32[b + 3]).clamp(-1.0, 1.0) } else { raw_f32[b + 1].clamp(-1.0, 1.0) };
                let al = l.abs();
                let ar = r.abs();
                sum_l += (l as f64) * (l as f64);
                sum_r += (r as f64) * (r as f64);
                if al > pk_l { pk_l = al; }
                if ar > pk_r { pk_r = ar; }
                let bin = (i * 64) / nf;
                if al > wl[bin].abs() { wl[bin] = l; }
                if ar > wr[bin].abs() { wr[bin] = r; }
            }
            let inv = 1.0 / (nf as f64);
            let mut m = self.meter_state.lock().unwrap();
            m.rms_l = (sum_l * inv).sqrt() as f32;
            m.rms_r = (sum_r * inv).sqrt() as f32;
            m.peak_l = pk_l;
            m.peak_r = pk_r;
            m.wave_l = wl;
            m.wave_r = wr;
            m.updated_at = Some(Instant::now());
        }

        let (mode, rg, clients) = {
            let r = self.room.lock().unwrap();
            (r.room_mode.clone(), r.rear_gain as f32, r.clients.clone())
        };
        let subs: Vec<Arc<PcmQueue>> = self.pcm_subs.lock().unwrap().clone();
        let vban_on = self.vban.status_json().contains("\"active\":true");

        let mut ws_audio_targets: Vec<(Arc<WsQueue>, String, i32, f64, f64)> = Vec::new();
        let mut non_ws_tx: Vec<Arc<Mutex<TcpStream>>> = Vec::new();
        for ca in &clients {
            let c = ca.lock().unwrap();
            if c.ws_audio {
                ws_audio_targets.push((c.q.clone(), c.quality.clone(), c.buffer_ms, c.x, c.z));
            } else if let Some(ref tx) = c.direct_tx {
                non_ws_tx.push(tx.clone());
            }
        }

        if ws_audio_targets.is_empty() && non_ws_tx.is_empty() && subs.is_empty() && !vban_on {
            let mut d = self.dsp_state.lock().unwrap();
            d.ws_coalesce.clear();
            d.ws_coalesce_n = 0;
            return;
        }

        let mut cached_stereo: Option<Vec<f32>> = None;
        if !subs.is_empty() || vban_on {
            let st = self.to_stereo_f32(raw_f32, in_ch, &mode);
            if vban_on {
                self.vban.push_stereo(&st);
            }
            for q in &subs {
                q.push(st.clone());
            }
            cached_stereo = Some(st);
        }

        // Lightweight 33-byte 32-bin FFT telemetry (~20 fps) for WebRTC / Stream live spectrum
        if !non_ws_tx.is_empty() {
            let should_emit = {
                let mut d = self.dsp_state.lock().unwrap();
                if d.last_spec.elapsed() >= Duration::from_millis(48) {
                    d.last_spec = Instant::now();
                    true
                } else {
                    false
                }
            };
            if should_emit {
                let st_ref = match cached_stereo {
                    Some(ref v) => v.as_slice(),
                    None => {
                        cached_stereo = Some(self.to_stereo_f32(raw_f32, in_ch, &mode));
                        cached_stereo.as_ref().unwrap().as_slice()
                    }
                };
                let spec_frm = ws_frame(0x2, &compute_spectrum_32(st_ref));
                for tx in non_ws_tx {
                    if let Ok(mut s) = tx.lock() {
                        let _ = s.write_all(&spec_frm);
                    }
                }
            }
        }

        if ws_audio_targets.is_empty() {
            let mut d = self.dsp_state.lock().unwrap();
            d.ws_coalesce.clear();
            d.ws_coalesce_n = 0;
            return;
        }

        let min_buf = ws_audio_targets.iter().map(|t| t.2).min().unwrap_or(140);
        let want_blocks = if min_buf < 65 { 1 } else { 2 };

        let (ws_raw, seq, srv_ms) = {
            let mut d = self.dsp_state.lock().unwrap();
            d.ws_coalesce.extend_from_slice(raw_f32);
            d.ws_coalesce_n += 1;
            if d.ws_coalesce_n < want_blocks {
                return;
            }
            let buf = std::mem::take(&mut d.ws_coalesce);
            d.ws_coalesce_n = 0;
            d.seq = d.seq.wrapping_add(1);
            let frames_in = (buf.len() / in_ch.max(1)).max(1);
            let sr = self.sample_rate().max(8000) as f64;
            let chunk_ms = frames_in as f64 * 1000.0 / sr;
            let now_ms = self.start_instant.elapsed().as_secs_f64() * 1000.0;
            let target_pts = d.pts_ms + chunk_ms;
            if d.pts_ms <= 0.0 || (now_ms - target_pts).abs() > 80.0 {
                d.pts_ms = now_ms;
            } else {
                d.pts_ms = target_pts + 0.02 * (now_ms - target_pts);
            }
            (buf, d.seq, d.pts_ms)
        };

        if mode != "surround" || clients.len() < 2 {
            let raw_st = self.to_stereo_f32(&ws_raw, in_ch, &mode);
            let mut cache: HashMap<String, Vec<u8>> = HashMap::new();
            for (q, qkey, _, _, _) in ws_audio_targets {
                let frm = cache.entry(qkey.clone()).or_insert_with(|| {
                    ws_frame(0x2, &encode_stamped_stereo(&raw_st, &qkey, seq, srv_ms))
                });
                q.push(frm.clone());
            }
            return;
        }

        // True 3D Surround (2+ devices connected)
        let (fl, fr, rl, rr) = {
            let mut d = self.dsp_state.lock().unwrap();
            d.surround.process_to_quad(&ws_raw, in_ch, rg)
        };
        for (q, qkey, _, cx, cz) in ws_audio_targets {
            let sig: Vec<f32> = if in_ch == 2 && cz.abs() <= 0.22 {
                let wr = ((cx.clamp(-1.0, 1.0) + 1.0) * 0.5).powf(3.2);
                let wl = ((1.0 - cx.clamp(-1.0, 1.0)) * 0.5).powf(3.2);
                let nm = (wl * wl + wr * wr).sqrt().max(1e-6);
                let (wl, wr) = ((wl / nm) as f32, (wr / nm) as f32);
                let nf = ws_raw.len() / 2;
                (0..nf).map(|i| (wl * ws_raw[i * 2] + wr * ws_raw[i * 2 + 1]).clamp(-1.0, 1.0)).collect()
            } else {
                let (wfl, wfr, wrl, wrr) = quad_vbap_weights(cx, cz, 3.2);
                (0..fl.len()).map(|i| (wfl * fl[i] + wfr * fr[i] + wrl * rl[i] + wrr * rr[i]).clamp(-1.0, 1.0)).collect()
            };
            let frm = ws_frame(0x2, &encode_spatial_mono(&sig, &qkey, seq, srv_ms));
            q.push(frm);
        }
    }

    pub fn stop(&self) {
        self.stop_flag.store(true, Ordering::Relaxed);
        self.vban.stop();
        self.webrtc.stop();
        self.hls_alac.stop();
        for q in self.pcm_subs.lock().unwrap().drain(..) {
            q.close();
        }
        let cpid = self.capture_pid.swap(0, Ordering::Relaxed);
        if cpid > 0 {
            let _ = Command::new("taskkill").args(["/PID", &cpid.to_string(), "/F"]).stdout(Stdio::null()).stderr(Stdio::null()).creation_flags(CREATE_NO_WINDOW).status();
        }
        let clients = self.room.lock().unwrap().clients.clone();
        for ca in clients {
            ca.lock().unwrap().q.close();
        }
    }

    pub fn run_capture_loop(self: Arc<Self>) {
        if !self.capture_exe.is_file() {
            return;
        }
        while !self.is_stopped() {
            let fp = self.focus_pid_atomic.load(Ordering::Relaxed);
            let mut cmd = Command::new(&self.capture_exe);
            if fp > 0 {
                cmd.args(["--pid", &fp.to_string()]);
            }
            let Ok(mut child) = cmd
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .creation_flags(CREATE_NO_WINDOW)
                .spawn()
            else {
                thread::sleep(Duration::from_secs(1));
                continue;
            };
            self.capture_pid.store(child.id(), Ordering::Relaxed);

            let (Some(mut stdout), Some(stderr)) = (child.stdout.take(), child.stderr.take()) else {
                let _ = child.kill();
                let _ = child.wait();
                continue;
            };

            let mut se_reader = BufReader::new(stderr);
            let mut header_line = String::new();
            let _ = se_reader.read_line(&mut header_line);
            let mut init_err = false;
            if let Some(val) = parse_json(header_line.trim()) {
                if val.get("error").is_some() {
                    init_err = true;
                } else {
                    let dev = val.get("device").and_then(|v| v.as_str()).unwrap_or("Default Audio").to_string();
                    let sr = val.get("sampleRate").and_then(|v| v.as_i64()).unwrap_or(48000) as u32;
                    let ch = if val.get("channels").and_then(|v| v.as_i64()).unwrap_or(2) >= 4 { 4 } else { 2 };
                    self.sample_rate_atomic.store(sr, Ordering::Relaxed);
                    {
                        let mut r = self.room.lock().unwrap();
                        r.device_name = dev;
                        r.capture_channels = ch;
                    }
                    self.dsp_state.lock().unwrap().surround.set_sample_rate(sr);
                    self.ready_flag.store(true, Ordering::Relaxed);
                    self.broadcast_control(self.config_frame());
                    self.broadcast_control(self.room_frame());
                    self.broadcast_control(self.sources_frame());
                }
            }

            if init_err {
                let _ = child.wait();
                self.capture_pid.store(0, Ordering::Relaxed);
                if fp > 0 {
                    self.focus_pid_atomic.store(0, Ordering::Relaxed);
                    let mut r = self.room.lock().unwrap();
                    r.focus_pid = 0;
                    r.focus_name.clear();
                    r.last_sources_sig.clear();
                    drop(r);
                    self.broadcast_control(self.sources_frame());
                    thread::sleep(Duration::from_millis(80));
                } else {
                    thread::sleep(Duration::from_secs(1));
                }
                continue;
            }

            let hub_se = self.clone();
            let se_thread = thread::spawn(move || {
                let mut line = String::new();
                while !hub_se.is_stopped() {
                    line.clear();
                    match se_reader.read_line(&mut line) {
                        Ok(0) | Err(_) => break,
                        Ok(_) => {
                            let trimmed = line.trim();
                            if !trimmed.starts_with('{') { continue; }
                            let Some(msg) = parse_json(trimmed) else { continue };
                            if msg.get("type").and_then(|v| v.as_str()) == Some("sessions") {
                                if let Some(arr) = msg.get("apps").and_then(|v| v.as_arr()) {
                                    let sr_now = hub_se.sample_rate();
                                    let mut parsed = Vec::with_capacity(arr.len());
                                    let mut sig = String::new();
                                    for a in arr {
                                        let proc_n = a.get("proc").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                                        let title_s = a.get("title").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                                        let pid = a.get("pid").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
                                        let active = a.get("active").and_then(|v| v.as_bool()).unwrap_or(false);
                                        let peak = a.get("peak").and_then(|v| v.as_f64()).unwrap_or(0.0);
                                        let cls = classify_audio_source(&proc_n, &title_s, sr_now);
                                        sig.push_str(&format!("{pid}:{proc_n}:{title_s}:{active}:{}:{};", cls.tier, (peak * 20.0) as i32));
                                        parsed.push(AppInfo {
                                            pid,
                                            proc_name: proc_n,
                                            title: title_s,
                                            active,
                                            peak,
                                            tier: cls.tier.into(),
                                            codec: cls.codec,
                                            short: cls.short.into(),
                                        });
                                    }
                                    let changed = {
                                        let mut r = hub_se.room.lock().unwrap();
                                        let full_sig = format!("{}|{sig}", r.focus_pid);
                                        r.apps = parsed;
                                        if full_sig != r.last_sources_sig {
                                            r.last_sources_sig = full_sig;
                                            true
                                        } else {
                                            false
                                        }
                                    };
                                    if changed {
                                        hub_se.broadcast_control(hub_se.sources_frame());
                                    }
                                }
                            }
                        }
                    }
                }
            });

            let in_ch = self.room.lock().unwrap().capture_channels;
            let sr_cur = self.sample_rate();
            let chunk_frames = (((sr_cur as f64 * 0.02) as usize / 6) * 6).max(6);
            let chunk_bytes = chunk_frames * in_ch * 4;
            let mut pending: Vec<u8> = Vec::with_capacity(chunk_bytes * 2);
            let mut rbuf = vec![0u8; chunk_bytes];

            while !self.is_stopped() && !self.restart_capture.load(Ordering::Relaxed) {
                match stdout.read(&mut rbuf) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => {
                        pending.extend_from_slice(&rbuf[..n]);
                        while pending.len() >= chunk_bytes {
                            let samples = le_bytes_to_f32_vec(&pending[..chunk_bytes]);
                            pending.drain(0..chunk_bytes);
                            self.broadcast_audio(&samples, in_ch);
                        }
                    }
                }
            }

            let rc = child.wait().ok().and_then(|s| s.code()).unwrap_or(0);
            self.capture_pid.store(0, Ordering::Relaxed);
            let _ = se_thread.join();

            if self.is_stopped() {
                break;
            }
            if self.restart_capture.swap(false, Ordering::Relaxed) {
                thread::sleep(Duration::from_millis(50));
                continue;
            }
            if rc == EXIT_DEVICE_CHANGED && fp > 0 {
                let exists = self.room.lock().unwrap().apps.iter().any(|a| a.pid == fp);
                if !exists {
                    self.focus_pid_atomic.store(0, Ordering::Relaxed);
                    let mut r = self.room.lock().unwrap();
                    r.focus_pid = 0;
                    r.focus_name.clear();
                    r.last_sources_sig.clear();
                    drop(r);
                    self.broadcast_control(self.sources_frame());
                }
            }
            thread::sleep(Duration::from_millis(if rc == EXIT_DEVICE_CHANGED { 250 } else { 1000 }));
        }
    }
}

// ---------------------------------------------------------------------------
// HTTP/1.1 + Range 206 + Loopback Control API + RFC 6455 WebSocket Handler
// ---------------------------------------------------------------------------
fn send_range_bytes(stream: &mut TcpStream, method: &str, ctype: &str, cache: &str, rng: &str, data: &[u8]) -> bool {
    let total = data.len();
    if let Some(spec) = rng.strip_prefix("bytes=") {
        let mut it = spec.split('-');
        let s_str = it.next().unwrap_or("").trim();
        let e_str = it.next().unwrap_or("").trim();
        let start = if !s_str.is_empty() {
            s_str.parse::<usize>().unwrap_or(total)
        } else {
            let tail = e_str.parse::<usize>().unwrap_or(0);
            total.saturating_sub(tail)
        };
        let end = if !s_str.is_empty() && !e_str.is_empty() {
            e_str.parse::<usize>().unwrap_or(total - 1).min(total.saturating_sub(1))
        } else {
            total.saturating_sub(1)
        };
        if total == 0 || start >= total || start > end {
            let _ = stream.write_all(format!("HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{total}\r\nConnection: close\r\n\r\n").as_bytes());
            return true;
        }
        let slice = &data[start..=end];
        let hdr = format!(
            "HTTP/1.1 206 Partial Content\r\nContent-Type: {ctype}\r\nAccept-Ranges: bytes\r\nCache-Control: {cache}\r\nAccess-Control-Allow-Origin: *\r\nContent-Range: bytes {start}-{end}/{total}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            slice.len()
        );
        let _ = stream.write_all(hdr.as_bytes());
        if method != "HEAD" {
            let _ = stream.write_all(slice);
        }
        return true;
    }
    let hdr = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nAccept-Ranges: bytes\r\nCache-Control: {cache}\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: {total}\r\nConnection: close\r\n\r\n"
    );
    let _ = stream.write_all(hdr.as_bytes());
    if method != "HEAD" {
        let _ = stream.write_all(data);
    }
    false
}

pub fn handle_client(mut stream: TcpStream, hub: Arc<AudioBroadcaster>) {
    // CRITICAL on Windows: accepted sockets inherit non-blocking mode from TcpListener!
    let _ = stream.set_nonblocking(false);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    let peer_ip = stream.peer_addr().map(|a| a.ip().to_string()).unwrap_or_default();
    let is_loopback = peer_ip == "127.0.0.1" || peer_ip == "::1";

    let mut raw = Vec::with_capacity(4096);
    let mut tmp = [0u8; 4096];
    let sep_pos;
    loop {
        match stream.read(&mut tmp) {
            Ok(0) | Err(_) => return,
            Ok(n) => {
                raw.extend_from_slice(&tmp[..n]);
                if let Some(pos) = raw.windows(4).position(|w| w == b"\r\n\r\n") {
                    sep_pos = pos;
                    break;
                }
                if raw.len() > 16384 {
                    return;
                }
            }
        }
    }

    let head = String::from_utf8_lossy(&raw[..sep_pos]);
    let mut lines = head.split("\r\n");
    let Some(req_line) = lines.next() else { return };
    let mut parts = req_line.split_whitespace();
    let Some(method_s) = parts.next() else { return };
    let Some(target) = parts.next() else { return };
    let method = method_s.to_ascii_uppercase();
    let (path, qs) = match target.split_once('?') {
        Some((p, q)) => (p, q),
        None => (target, ""),
    };

    let mut headers: HashMap<String, String> = HashMap::new();
    for ln in lines {
        if let Some((k, v)) = ln.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }

    let mut body_part = raw[sep_pos + 4..].to_vec();
    let read_full_body = |st: &mut TcpStream, bp: &mut Vec<u8>, hdrs: &HashMap<String, String>| {
        let clen: usize = hdrs.get("content-length").and_then(|s| s.parse().ok()).unwrap_or(0).min(65536);
        let mut buf = [0u8; 4096];
        while bp.len() < clen {
            match st.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => bp.extend_from_slice(&buf[..n]),
            }
        }
        if clen > 0 && bp.len() > clen {
            bp.truncate(clen);
        }
    };

    match path {
        "/health" => {
            let body = hub.health_json();
            let hdr = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nCache-Control: no-store\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            let _ = stream.write_all(hdr.as_bytes());
            if method != "HEAD" { let _ = stream.write_all(body.as_bytes()); }
        }
        "/api/meter" => {
            let body = hub.meter_json();
            let hdr = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nCache-Control: no-store\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            let _ = stream.write_all(hdr.as_bytes());
            if method != "HEAD" { let _ = stream.write_all(body.as_bytes()); }
        }
        "/api/vban/start" if is_loopback && method == "POST" => {
            read_full_body(&mut stream, &mut body_part, &headers);
            let txt = String::from_utf8_lossy(&body_part);
            let mut ok = false;
            if let Some(j) = parse_json(&txt) {
                let ip = j.get("target").and_then(|v| v.as_str()).unwrap_or("");
                let port = j.get("port").and_then(|v| v.as_i64()).unwrap_or(6980) as u16;
                let sname = j.get("stream").and_then(|v| v.as_str()).unwrap_or("Resonix");
                let bits = j.get("bits").and_then(|v| v.as_i64()).unwrap_or(24) as u8;
                ok = hub.vban.start(ip, port, sname, bits);
            }
            let body = format!("{{\"ok\":{},\"vban\":{}}}", if ok { "true" } else { "false" }, hub.vban.status_json());
            let code = if ok { "200 OK" } else { "400 Bad Request" };
            let _ = stream.write_all(format!("HTTP/1.1 {code}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes());
        }
        "/api/vban/stop" if is_loopback && method == "POST" => {
            hub.vban.stop();
            let body = format!("{{\"ok\":true,\"vban\":{}}}", hub.vban.status_json());
            let _ = stream.write_all(format!("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes());
        }
        "/api/shutdown" if is_loopback && method == "POST" => {
            let body = r#"{"ok":true}"#;
            let _ = stream.write_all(format!("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes());
            let _ = stream.flush();
            let hub_s = hub.clone();
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(40));
                hub_s.stop();
            });
        }
        "/webrtc/whep" => {
            if method == "OPTIONS" {
                let _ = stream.write_all(b"HTTP/1.1 204 No Content\r\nAccess-Control-Allow-Origin: *\r\nAccess-Control-Allow-Methods: POST, DELETE, OPTIONS\r\nAccess-Control-Allow-Headers: Content-Type\r\nConnection: close\r\n\r\n");
                return;
            }
            if method == "DELETE" {
                let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                return;
            }
            if method != "POST" {
                let _ = stream.write_all(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                return;
            }
            if !hub.webrtc_ready {
                let _ = stream.write_all(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                return;
            }
            read_full_body(&mut stream, &mut body_part, &headers);
            let (st_code, ans, has_loc) = hub.webrtc.proxy_whep(&hub, &body_part, &hub.host_ip_strings());
            let reason = if st_code == 201 { "Created" } else if st_code == 200 { "OK" } else { "Error" };
            let ctype = if st_code == 200 || st_code == 201 { "application/sdp" } else { "text/plain" };
            let loc = if has_loc { "Location: /webrtc/whep\r\n" } else { "" };
            let hdr = format!(
                "HTTP/1.1 {st_code} {reason}\r\nContent-Type: {ctype}\r\nCache-Control: no-store\r\nAccess-Control-Allow-Origin: *\r\n{loc}Content-Length: {}\r\nConnection: close\r\n\r\n",
                ans.len()
            );
            let _ = stream.write_all(hdr.as_bytes());
            let _ = stream.write_all(&ans);
        }
        "/stream.flac" => serve_live_http_stream(stream, &hub, &method, "flac24", &peer_ip, qs.contains("boost=1")),
        "/stream16.flac" => serve_live_http_stream(stream, &hub, &method, "flac16", &peer_ip, qs.contains("boost=1")),
        "/stream.aac" => serve_live_http_stream(stream, &hub, &method, "aac320", &peer_ip, qs.contains("boost=1")),
        "/stream_low.aac" => serve_live_http_stream(stream, &hub, &method, "aac192", &peer_ip, qs.contains("boost=1")),
        "/stream.wav" => serve_live_http_stream(stream, &hub, &method, "wav32", &peer_ip, false),
        "/stream64.wav" => serve_live_http_stream(stream, &hub, &method, "wav64", &peer_ip, false),
        "/keepalive.wav" => {
            let rng = headers.get("range").map(|s| s.as_str()).unwrap_or("");
            send_range_bytes(&mut stream, &method, "audio/wav", "public, max-age=86400", rng, &hub.keepalive_wav);
        }
        "/icon.png" => {
            if let Ok(data) = std::fs::read(hub.assets_dir.join("resonix_256.png")) {
                let hdr = format!("HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nCache-Control: public, max-age=3600\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", data.len());
                let _ = stream.write_all(hdr.as_bytes());
                let _ = stream.write_all(&data);
            } else {
                let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
            }
        }
        "/logo.png" => {
            if let Ok(data) = std::fs::read(hub.assets_dir.join("resonix_logo_512.png")) {
                let hdr = format!("HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nCache-Control: no-store\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", data.len());
                let _ = stream.write_all(hdr.as_bytes());
                let _ = stream.write_all(&data);
            } else {
                let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
            }
        }
        "/icon.svg" => {
            let svg = r#"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><image href="/icon.png" x="0" y="0" width="200" height="200" preserveAspectRatio="xMidYMid meet"/></svg>"#;
            let hdr = format!("HTTP/1.1 200 OK\r\nContent-Type: image/svg+xml; charset=utf-8\r\nCache-Control: public, max-age=3600\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", svg.len());
            let _ = stream.write_all(hdr.as_bytes());
            let _ = stream.write_all(svg.as_bytes());
        }
        p if p.starts_with("/hls/alac/") => {
            let fname = &p["/hls/alac/".len()..];
            let valid = fname == "live.m3u8" || fname == "init.mp4"
                || (fname.starts_with("live") && fname.ends_with(".m4s") && fname[4..fname.len() - 4].chars().all(|c| c.is_ascii_digit()) && fname.len() > 8);
            if !valid || hub.ffmpeg_exe.is_none() {
                let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                return;
            }
            if !hub.hls_alac.ensure_running(&hub) {
                let _ = stream.write_all(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                return;
            }
            if fname == "live.m3u8" {
                hub.hls_alac.wait_ready(Duration::from_secs(3));
            }
            let Some(data) = hub.hls_alac.read_file(fname) else {
                let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                return;
            };
            let ctype = if fname.ends_with(".m3u8") { "application/vnd.apple.mpegurl" }
                else if fname.ends_with(".mp4") { "video/mp4" }
                else { "audio/mp4" };
            let rng = headers.get("range").map(|s| s.as_str()).unwrap_or("");
            send_range_bytes(&mut stream, &method, ctype, "no-store", rng, &data);
            if method != "HEAD" && (fname.ends_with(".m4s") || fname.ends_with(".mp4")) {
                hub.record_http_tx(&peer_ip, data.len());
            }
        }
        "/ws" if headers.get("upgrade").map(|s| s.eq_ignore_ascii_case("websocket")).unwrap_or(false) => {
            let Some(key) = headers.get("sec-websocket-key") else { return };
            let accept = ws_accept(key);
            let _ = stream.set_nodelay(true);
            let _ = stream.set_read_timeout(None);
            let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
            let resp = format!(
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
            );
            if stream.write_all(resp.as_bytes()).is_err() {
                return;
            }
            let Ok(write_sock) = stream.try_clone() else { return };
            let tx_arc = Arc::new(Mutex::new(write_sock));
            let ua = headers.get("user-agent").map(|s| s.as_str()).unwrap_or("");
            let cs = hub.add_client(ua, &peer_ip, tx_arc.clone());

            let (cid, cname, q_arc) = {
                let c = cs.lock().unwrap();
                (c.id, c.name.clone(), c.q.clone())
            };
            let safe_send = |bytes: &[u8]| -> bool {
                tx_arc.lock().map(|mut s| s.write_all(bytes).is_ok()).unwrap_or(false)
            };
            let _ = safe_send(&ws_frame(0x1, format!("{{\"type\":\"welcome\",\"id\":{cid},\"name\":\"{}\"}}", escape_json(&cname)).as_bytes()));
            let _ = safe_send(&hub.config_frame());
            let _ = safe_send(&hub.room_frame());
            let _ = safe_send(&hub.sources_frame());

            let closed = Arc::new(AtomicBool::new(false));
            let closed_w = closed.clone();
            let hub_w = hub.clone();
            let cs_w = cs.clone();
            let q_w = q_arc.clone();
            let tx_w = tx_arc.clone();
            let writer = thread::spawn(move || {
                let mut last_tx = Instant::now();
                let mut last_net = Instant::now();
                while !closed_w.load(Ordering::Relaxed) && !hub_w.is_stopped() {
                    match q_w.pop_timeout(Duration::from_millis(500)) {
                        Some(frm) => {
                            let ok = tx_w.lock().map(|mut s| s.write_all(&frm).is_ok()).unwrap_or(false);
                            if !ok { break; }
                            last_tx = Instant::now();
                        }
                        None => {
                            if q_w.is_closed() { break; }
                            let (is_nat, rip) = {
                                let c = cs_w.lock().unwrap();
                                (c.engine == "native", c.remote_ip.clone())
                            };
                            if is_nat && last_net.elapsed() >= Duration::from_secs(1) {
                                last_net = Instant::now();
                                let bps = hub_w.get_http_bps(&rip);
                                let net_frm = ws_frame(0x1, format!("{{\"type\":\"net\",\"bps\":{bps}}}").as_bytes());
                                if !tx_w.lock().map(|mut s| s.write_all(&net_frm).is_ok()).unwrap_or(false) {
                                    break;
                                }
                                last_tx = Instant::now();
                            } else if last_tx.elapsed() >= Duration::from_secs(18) {
                                let ping = ws_frame(0x9, b"rx");
                                if !tx_w.lock().map(|mut s| s.write_all(&ping).is_ok()).unwrap_or(false) {
                                    break;
                                }
                                last_tx = Instant::now();
                            }
                        }
                    }
                    let (is_nat, rip) = {
                        let c = cs_w.lock().unwrap();
                        (c.engine == "native", c.remote_ip.clone())
                    };
                    if is_nat && last_net.elapsed() >= Duration::from_secs(1) {
                        last_net = Instant::now();
                        let bps = hub_w.get_http_bps(&rip);
                        let net_frm = ws_frame(0x1, format!("{{\"type\":\"net\",\"bps\":{bps}}}").as_bytes());
                        let _ = tx_w.lock().map(|mut s| s.write_all(&net_frm).is_ok());
                    }
                }
                closed_w.store(true, Ordering::Relaxed);
            });

            while !closed.load(Ordering::Relaxed) && !hub.is_stopped() {
                let Some((opcode, payload)) = ws_read_frame(&mut stream) else { break };
                match opcode {
                    0x8 => {
                        let _ = safe_send(&ws_frame(0x8, b""));
                        break;
                    }
                    0x9 => {
                        let _ = safe_send(&ws_frame(0xA, &payload));
                    }
                    0x1 => {
                        let txt = String::from_utf8_lossy(&payload);
                        let Some(msg) = parse_json(&txt) else { continue };
                        let Some(t) = msg.get("type").and_then(|v| v.as_str()) else { continue };
                        match t {
                            "sync_req" => {
                                let t0 = msg.get("t0").and_then(|v| v.as_f64()).unwrap_or(0.0);
                                let ts = hub.start_instant.elapsed().as_secs_f64() * 1000.0;
                                let _ = safe_send(&ws_frame(0x1, format!("{{\"type\":\"sync_res\",\"t0\":{t0},\"ts\":{ts:.3}}}").as_bytes()));
                            }
                            "sync_report" => {
                                let mut c = cs.lock().unwrap();
                                c.rtt_ms = msg.get("rttMs").and_then(|v| v.as_f64()).unwrap_or(0.0);
                                c.drift_ms = msg.get("driftMs").and_then(|v| v.as_f64()).unwrap_or(0.0);
                            }
                            "tune" => {
                                let bm = msg.get("bufferMs").and_then(|v| v.as_i64()).map(|n| n as i32);
                                let ql = msg.get("quality").and_then(|v| v.as_str());
                                let eg = msg.get("engine").and_then(|v| v.as_str());
                                cs.lock().unwrap().set_tune(bm, ql, eg);
                            }
                            "set_focus" => {
                                let pid = msg.get("pid").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
                                hub.set_focus_pid(pid);
                            }
                            "set_mode" => {
                                let mode = msg.get("mode").and_then(|v| v.as_str()).unwrap_or("");
                                if let Err(code) = hub.set_room_mode(mode) {
                                    let lc = hub.room.lock().unwrap().clients.len();
                                    let _ = safe_send(&ws_frame(0x1, format!("{{\"type\":\"room_error\",\"code\":\"{code}\",\"listeners\":{lc}}}").as_bytes()));
                                }
                            }
                            "set_pos" => {
                                let id = msg.get("id").and_then(|v| v.as_i64()).unwrap_or(cid as i64) as u32;
                                let nx = msg.get("x").and_then(|v| v.as_f64());
                                let nz = msg.get("z").and_then(|v| v.as_f64());
                                let ny = msg.get("y").and_then(|v| v.as_f64());
                                {
                                    let r = hub.room.lock().unwrap();
                                    for ca in &r.clients {
                                        let mut c = ca.lock().unwrap();
                                        if c.id == id {
                                            if let Some(x) = nx { c.x = x.clamp(-0.98, 0.98); }
                                            if let Some(z) = nz { c.z = z.clamp(-0.98, 0.98); }
                                            if let Some(y) = ny { c.y = y.clamp(0.0, 1.0); }
                                            break;
                                        }
                                    }
                                }
                                hub.broadcast_control(hub.room_frame());
                            }
                            "set_rear_gain" => {
                                if let Some(rg) = msg.get("rearGain").and_then(|v| v.as_f64()) {
                                    hub.room.lock().unwrap().rear_gain = rg.clamp(0.5, 1.8);
                                    hub.broadcast_control(hub.room_frame());
                                }
                            }
                            "auto_layout" => {
                                {
                                    let r = hub.room.lock().unwrap();
                                    let lay = layout_for_count(r.clients.len());
                                    for (idx, ca) in r.clients.iter().enumerate() {
                                        let pos = if idx < lay.len() { lay[idx] } else { (0.0, 0.0, 0.50) };
                                        let mut c = ca.lock().unwrap();
                                        c.x = pos.0; c.z = pos.1; c.y = pos.2;
                                    }
                                }
                                hub.broadcast_control(hub.room_frame());
                            }
                            "chime" => {
                                let tid = msg.get("targetId").and_then(|v| v.as_i64()).unwrap_or(cid as i64) as u32;
                                hub.send_chime(tid);
                            }
                            "sweep" => hub.start_sweep(),
                            _ => {}
                        }
                    }
                    _ => {}
                }
            }

            closed.store(true, Ordering::Relaxed);
            q_arc.close();
            let _ = writer.join();
            cs.lock().unwrap().direct_tx = None;
            hub.remove_client(&cs);
        }
        "/" | "/index.html" => {
            let body = PLAYER_HTML_FALLBACK
                .replace("__HAS_FFMPEG__", if hub.ffmpeg_exe.is_some() { "true" } else { "false" })
                .replace("__HAS_WEBRTC__", if hub.webrtc_ready { "true" } else { "false" });
            let hdr = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            let _ = stream.write_all(hdr.as_bytes());
            if method != "HEAD" { let _ = stream.write_all(body.as_bytes()); }
        }
        _ => {
            let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
        }
    }
}
