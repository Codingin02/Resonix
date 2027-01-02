use std::collections::HashMap;
use std::fs;
use std::io::{Read, Write};
use std::net::{Shutdown, SocketAddr, TcpListener, TcpStream, UdpSocket};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use crate::dsp::build_streaming_wav_header;
use crate::hub::{AudioBroadcaster, PcmQueue};

pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;
static TMP_COUNTER: AtomicU64 = AtomicU64::new(1);

fn search_dir_for_exe(dir: &Path, target_low: &str, depth: usize) -> Option<PathBuf> {
    if depth == 0 {
        return None;
    }
    let entries = fs::read_dir(dir).ok()?;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_file() {
            if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                if name.to_ascii_lowercase() == target_low {
                    return Some(path);
                }
            }
        } else if path.is_dir() {
            if let Some(hit) = search_dir_for_exe(&path, target_low, depth - 1) {
                return Some(hit);
            }
        }
    }
    None
}

fn find_on_path(exe_name: &str) -> Option<PathBuf> {
    let target_low = exe_name.to_ascii_lowercase();
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let cand = dir.join(exe_name);
        if cand.is_file() {
            return Some(cand);
        }
        if let Ok(rd) = fs::read_dir(&dir) {
            for e in rd.flatten() {
                let p = e.path();
                if p.is_file() {
                    if let Some(n) = p.file_name().and_then(|s| s.to_str()) {
                        if n.to_ascii_lowercase() == target_low {
                            return Some(p);
                        }
                    }
                }
            }
        }
    }
    None
}

fn find_tool(exe_name: &str, pkg_filter: &str) -> Option<PathBuf> {
    if let Some(p) = find_on_path(exe_name) {
        return Some(p);
    }
    let local = std::env::var_os("LOCALAPPDATA")?;
    let local_bin = Path::new(&local).join("Resonix").join("bin").join(exe_name);
    if local_bin.is_file() {
        return Some(local_bin);
    }
    let pkg_root = Path::new(&local).join("Microsoft").join("WinGet").join("Packages");
    if pkg_root.is_dir() {
        let target_low = exe_name.to_ascii_lowercase();
        let filt_low = pkg_filter.to_ascii_lowercase();
        if let Ok(entries) = fs::read_dir(&pkg_root) {
            for e in entries.flatten() {
                let name = e.file_name().to_string_lossy().to_ascii_lowercase();
                if name.contains(&filt_low) {
                    if let Some(hit) = search_dir_for_exe(&e.path(), &target_low, 4) {
                        return Some(hit);
                    }
                }
            }
        }
    }
    None
}

pub fn find_ffmpeg() -> Option<PathBuf> {
    find_tool("ffmpeg.exe", "ffmpeg")
}

pub fn find_mediamtx() -> Option<PathBuf> {
    find_tool("mediamtx.exe", "mediamtx")
}

fn pick_free_tcp_port(start: u16) -> u16 {
    for p in start..start.saturating_add(40) {
        if let Ok(l) = TcpListener::bind(("127.0.0.1", p)) {
            drop(l);
            return p;
        }
    }
    if let Ok(l) = TcpListener::bind(("127.0.0.1", 0)) {
        return l.local_addr().map(|a| a.port()).unwrap_or(start);
    }
    start
}

fn pick_free_udp_pair(ext_start: u16, mtx_start: u16) -> (u16, u16) {
    let mut off = 0u16;
    while off < 60 {
        let ep = ext_start.saturating_add(off);
        let mp = mtx_start.saturating_add(off);
        if let (Ok(s1), Ok(s2)) = (UdpSocket::bind(("0.0.0.0", ep)), UdpSocket::bind(("127.0.0.1", mp))) {
            drop(s1);
            drop(s2);
            return (ep, mp);
        }
        off += 2;
    }
    (ext_start, mtx_start)
}

fn f32_to_le_bytes(samples: &[f32], buf: &mut Vec<u8>) {
    buf.clear();
    buf.reserve(samples.len() * 4);
    for &s in samples {
        buf.extend_from_slice(&s.to_le_bytes());
    }
}

fn kill_child(mut c: Child) {
    let _ = c.kill();
    let _ = c.wait();
}

// ---------------------------------------------------------------------------
// Firewall-safe UDP relay (external interface -> MediaMTX loopback UDP port)
// ---------------------------------------------------------------------------
struct PeerEntry {
    sock: UdpSocket,
    last: Arc<Mutex<Instant>>,
}

pub struct UdpRelay {
    ext_sock: UdpSocket,
    stop_flag: Arc<AtomicBool>,
    last_activity: Arc<Mutex<Instant>>,
    peers: Arc<Mutex<HashMap<SocketAddr, PeerEntry>>>,
}

impl UdpRelay {
    pub fn start(ext_port: u16, target_port: u16) -> Option<Self> {
        let ext_sock = UdpSocket::bind(("0.0.0.0", ext_port)).ok()?;
        let _ = ext_sock.set_read_timeout(Some(Duration::from_millis(500)));
        let ext_clone = ext_sock.try_clone().ok()?;
        let stop_flag = Arc::new(AtomicBool::new(false));
        let stop_c = stop_flag.clone();
        let last_activity = Arc::new(Mutex::new(Instant::now()));
        let la_c = last_activity.clone();
        let peers: Arc<Mutex<HashMap<SocketAddr, PeerEntry>>> = Arc::new(Mutex::new(HashMap::new()));
        let peers_c = peers.clone();

        thread::spawn(move || {
            let mut buf = vec![0u8; 65535];
            let target = format!("127.0.0.1:{target_port}");
            while !stop_c.load(Ordering::Relaxed) {
                match ext_clone.recv_from(&mut buf) {
                    Ok((n, addr)) => {
                        let now = Instant::now();
                        *la_c.lock().unwrap() = now;
                        let peer_sock = {
                            let mut map = peers_c.lock().unwrap();
                            if let Some(entry) = map.get(&addr) {
                                *entry.last.lock().unwrap() = now;
                                entry.sock.try_clone().ok()
                            } else {
                                if map.len() >= 32 {
                                    if let Some(oldest) = map.iter()
                                        .min_by_key(|(_, e)| *e.last.lock().unwrap())
                                        .map(|(k, _)| *k)
                                    {
                                        map.remove(&oldest);
                                    }
                                }
                                if let Ok(ps) = UdpSocket::bind("127.0.0.1:0") {
                                    let _ = ps.set_read_timeout(Some(Duration::from_millis(500)));
                                    let _ = ps.connect(&target);
                                    if let (Ok(ps_loop), Ok(ps_send), Ok(ext_tx)) =
                                        (ps.try_clone(), ps.try_clone(), ext_clone.try_clone())
                                    {
                                        let ts = Arc::new(Mutex::new(now));
                                        let ts_c = ts.clone();
                                        let stop_p = stop_c.clone();
                                        let la_p = la_c.clone();
                                        let peers_p = peers_c.clone();
                                        map.insert(addr, PeerEntry { sock: ps, last: ts });
                                        thread::spawn(move || {
                                            let mut rbuf = vec![0u8; 65535];
                                            while !stop_p.load(Ordering::Relaxed) {
                                                match ps_loop.recv(&mut rbuf) {
                                                    Ok(rn) => {
                                                        let t = Instant::now();
                                                        *ts_c.lock().unwrap() = t;
                                                        *la_p.lock().unwrap() = t;
                                                        if ext_tx.send_to(&rbuf[..rn], addr).is_err() {
                                                            break;
                                                        }
                                                    }
                                                    Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock || e.kind() == std::io::ErrorKind::TimedOut => {
                                                        if ts_c.lock().unwrap().elapsed() > Duration::from_secs(45) {
                                                            break;
                                                        }
                                                    }
                                                    Err(_) => break,
                                                }
                                            }
                                            peers_p.lock().unwrap().remove(&addr);
                                        });
                                        Some(ps_send)
                                    } else {
                                        None
                                    }
                                } else {
                                    None
                                }
                            }
                        };
                        if let Some(ps) = peer_sock {
                            let _ = ps.send(&buf[..n]);
                        }
                    }
                    Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock || e.kind() == std::io::ErrorKind::TimedOut => {
                        let mut map = peers_c.lock().unwrap();
                        map.retain(|_, v| v.last.lock().unwrap().elapsed() <= Duration::from_secs(45));
                    }
                    Err(_) => break,
                }
            }
        });

        Some(Self { ext_sock, stop_flag, last_activity, peers })
    }

    pub fn idle_secs(&self) -> f64 {
        self.last_activity.lock().unwrap().elapsed().as_secs_f64()
    }

    pub fn stop(&self) {
        self.stop_flag.store(true, Ordering::Relaxed);
        self.peers.lock().unwrap().clear();
        let _ = &self.ext_sock;
    }
}

// ---------------------------------------------------------------------------
// On-demand WebRTC Hub (MediaMTX + FFmpeg libopus 510k CBR 20ms + WHEP proxy)
// ---------------------------------------------------------------------------
struct WebRtcInner {
    mtx_child: Option<Child>,
    ff_child: Option<Child>,
    relay: Option<UdpRelay>,
    sub: Option<Arc<PcmQueue>>,
    tmp_dir: Option<PathBuf>,
    rtsp_port: u16,
    whep_port: u16,
    ext_udp_port: u16,
    mtx_udp_port: u16,
    last_hit: Instant,
    stop_flag: Arc<AtomicBool>,
    watcher_running: bool,
}

pub struct WebRtcHub {
    ffmpeg: Option<PathBuf>,
    mediamtx: Option<PathBuf>,
    inner: Mutex<WebRtcInner>,
}

impl WebRtcHub {
    pub fn new(ffmpeg: Option<PathBuf>, mediamtx: Option<PathBuf>) -> Self {
        Self {
            ffmpeg,
            mediamtx,
            inner: Mutex::new(WebRtcInner {
                mtx_child: None,
                ff_child: None,
                relay: None,
                sub: None,
                tmp_dir: None,
                rtsp_port: 8554,
                whep_port: 8889,
                ext_udp_port: 8189,
                mtx_udp_port: 8190,
                last_hit: Instant::now(),
                stop_flag: Arc::new(AtomicBool::new(false)),
                watcher_running: false,
            }),
        }
    }

    #[allow(dead_code)]
    pub fn is_ready(&self) -> bool {
        self.ffmpeg.is_some() && self.mediamtx.is_some()
    }

    fn stop_locked(g: &mut WebRtcInner) {
        g.stop_flag.store(true, Ordering::Relaxed);
        if let Some(sub) = g.sub.take() {
            sub.close();
        }
        if let Some(ff) = g.ff_child.take() {
            kill_child(ff);
        }
        if let Some(mtx) = g.mtx_child.take() {
            kill_child(mtx);
        }
        if let Some(r) = g.relay.take() {
            r.stop();
        }
        if let Some(d) = g.tmp_dir.take() {
            let _ = fs::remove_dir_all(d);
        }
    }

    pub fn stop(&self) {
        let mut g = self.inner.lock().unwrap();
        Self::stop_locked(&mut g);
    }

    pub fn ensure_running(self: &Arc<Self>, hub: &Arc<AudioBroadcaster>, host_ips: &[String]) -> bool {
        let (Some(ff_exe), Some(mtx_exe)) = (&self.ffmpeg, &self.mediamtx) else {
            return false;
        };
        let mut g = self.inner.lock().unwrap();
        g.last_hit = Instant::now();
        let mtx_alive = g.mtx_child.as_mut().and_then(|c| c.try_wait().ok()).flatten().is_none() && g.mtx_child.is_some();
        let ff_alive = g.ff_child.as_mut().and_then(|c| c.try_wait().ok()).flatten().is_none() && g.ff_child.is_some();
        if mtx_alive && ff_alive && g.relay.is_some() {
            return true;
        }
        Self::stop_locked(&mut g);
        let sf = Arc::new(AtomicBool::new(false));
        g.stop_flag = sf.clone();

        let rtsp_port = pick_free_tcp_port(8554);
        let whep_port = pick_free_tcp_port(8889);
        let (ext_udp, mtx_udp) = pick_free_udp_pair(8189, 8190);
        g.rtsp_port = rtsp_port;
        g.whep_port = whep_port;
        g.ext_udp_port = ext_udp;
        g.mtx_udp_port = mtx_udp;

        let mut hosts: Vec<String> = Vec::new();
        for ip in host_ips {
            if !ip.is_empty() && !hosts.contains(ip) {
                hosts.push(ip.clone());
            }
        }
        if !hosts.iter().any(|h| h == "127.0.0.1") {
            hosts.push("127.0.0.1".into());
        }

        let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
        let tmp_dir = std::env::temp_dir().join(format!("resonix_mtx_{}_{}", std::process::id(), seq));
        if fs::create_dir_all(&tmp_dir).is_err() {
            return false;
        }
        let cfg_path = tmp_dir.join("mediamtx.yml");
        let hosts_yaml: String = hosts.iter().map(|h| format!("  - {h}\n")).collect();
        let cfg = format!(
            concat!(
                "logLevel: error\n",
                "rtsp: yes\n",
                "rtspAddress: 127.0.0.1:{rtsp}\n",
                "rtmp: no\n",
                "hls: no\n",
                "srt: no\n",
                "webrtc: yes\n",
                "webrtcAddress: 127.0.0.1:{whep}\n",
                "webrtcEncryption: no\n",
                "webrtcLocalUDPAddress: 127.0.0.1:{mtx_udp}\n",
                "webrtcLocalTCPAddress: \"\"\n",
                "webrtcIPsFromInterfaces: no\n",
                "webrtcAdditionalHosts:\n",
                "{hosts_yaml}",
                "paths:\n",
                "  resonix: {{}}\n"
            ),
            rtsp = rtsp_port,
            whep = whep_port,
            mtx_udp = mtx_udp,
            hosts_yaml = hosts_yaml,
        );
        if fs::write(&cfg_path, &cfg).is_err() {
            let _ = fs::remove_dir_all(&tmp_dir);
            return false;
        }
        g.tmp_dir = Some(tmp_dir.clone());

        let Some(relay) = UdpRelay::start(ext_udp, mtx_udp) else {
            Self::stop_locked(&mut g);
            return false;
        };
        g.relay = Some(relay);

        let Ok(mtx_child) = Command::new(mtx_exe)
            .arg(&cfg_path)
            .current_dir(&tmp_dir)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
        else {
            Self::stop_locked(&mut g);
            return false;
        };
        g.mtx_child = Some(mtx_child);

        // Wait up to 2.5 s for MediaMTX RTSP TCP port
        let dl = Instant::now() + Duration::from_millis(2500);
        let mut ready = false;
        let addr_rtsp: SocketAddr = format!("127.0.0.1:{rtsp_port}").parse().unwrap();
        while Instant::now() < dl {
            if g.mtx_child.as_mut().and_then(|c| c.try_wait().ok()).flatten().is_some() {
                break;
            }
            if TcpStream::connect_timeout(&addr_rtsp, Duration::from_millis(150)).is_ok() {
                ready = true;
                break;
            }
            thread::sleep(Duration::from_millis(50));
        }
        if !ready {
            Self::stop_locked(&mut g);
            return false;
        }

        let sr = hub.sample_rate();
        let Ok(mut ff_child) = Command::new(ff_exe)
            .args([
                "-hide_banner", "-loglevel", "error",
                "-fflags", "+nobuffer", "-f", "f32le", "-ar", &sr.to_string(), "-ac", "2", "-i", "pipe:0",
                "-c:a", "libopus", "-b:a", "510k", "-vbr", "off", "-frame_duration", "20",
                "-application", "audio", "-ar", "48000",
                "-f", "rtsp", "-rtsp_transport", "tcp",
                &format!("rtsp://127.0.0.1:{rtsp_port}/resonix"),
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
        else {
            Self::stop_locked(&mut g);
            return false;
        };

        let Some(mut ff_stdin) = ff_child.stdin.take() else {
            kill_child(ff_child);
            Self::stop_locked(&mut g);
            return false;
        };
        g.ff_child = Some(ff_child);

        let sub = hub.add_pcm_sub();
        g.sub = Some(sub.clone());
        let hub_f = hub.clone();
        let sf_f = sf.clone();
        thread::spawn(move || {
            let mut raw = Vec::with_capacity(8192);
            while !sf_f.load(Ordering::Relaxed) && !hub_f.is_stopped() {
                match sub.pop_timeout(Duration::from_millis(350)) {
                    Some(samples) => {
                        f32_to_le_bytes(&samples, &mut raw);
                        if ff_stdin.write_all(&raw).is_err() {
                            break;
                        }
                        let _ = ff_stdin.flush();
                    }
                    None => {
                        if sub.is_closed() {
                            break;
                        }
                    }
                }
            }
            hub_f.remove_pcm_sub(&sub);
        });

        if !g.watcher_running {
            g.watcher_running = true;
            let self_w = self.clone();
            let hub_w = hub.clone();
            thread::spawn(move || loop {
                thread::sleep(Duration::from_millis(2500));
                let mut wg = self_w.inner.lock().unwrap();
                if wg.mtx_child.is_none() && wg.ff_child.is_none() {
                    wg.watcher_running = false;
                    return;
                }
                let idle_hit = wg.last_hit.elapsed().as_secs_f64();
                let idle_udp = wg.relay.as_ref().map(|r| r.idle_secs()).unwrap_or(idle_hit);
                if hub_w.is_stopped() || (idle_hit > 25.0 && idle_udp > 25.0) {
                    Self::stop_locked(&mut wg);
                    wg.watcher_running = false;
                    return;
                }
            });
        }
        true
    }

    pub fn proxy_whep(self: &Arc<Self>, hub: &Arc<AudioBroadcaster>, offer_sdp: &[u8], host_ips: &[String]) -> (u16, Vec<u8>, bool) {
        if !self.ensure_running(hub, host_ips) {
            return (503, b"WebRTC unavailable".to_vec(), false);
        }
        let mut status = 502u16;
        let mut body = b"WHEP proxy error".to_vec();
        let mut has_loc = false;

        for _ in 0..10 {
            let (wp, mp, ep) = {
                let mut g = self.inner.lock().unwrap();
                g.last_hit = Instant::now();
                (g.whep_port, g.mtx_udp_port, g.ext_udp_port)
            };
            let addr: SocketAddr = format!("127.0.0.1:{wp}").parse().unwrap();
            let req = format!(
                "POST /resonix/whep HTTP/1.1\r\nHost: 127.0.0.1:{wp}\r\nContent-Type: application/sdp\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                offer_sdp.len()
            );
            if let Ok(mut s) = TcpStream::connect_timeout(&addr, Duration::from_secs(2)) {
                let _ = s.set_read_timeout(Some(Duration::from_secs(3)));
                if s.write_all(req.as_bytes()).is_ok() && s.write_all(offer_sdp).is_ok() {
                    let mut resp = Vec::new();
                    let _ = s.read_to_end(&mut resp);
                    if let Some((st, hdrs, b)) = parse_http_resp(&resp) {
                        status = st;
                        body = b;
                        has_loc = hdrs.iter().any(|(k, _)| k.eq_ignore_ascii_case("location"));
                    }
                }
            }
            if status == 200 || status == 201 {
                let txt = String::from_utf8_lossy(&body).into_owned();
                let rewritten = rewrite_sdp_answer(&txt, mp, ep);
                return (status, rewritten.into_bytes(), has_loc);
            }
            if status == 404 {
                thread::sleep(Duration::from_millis(250));
                continue;
            }
            break;
        }
        (status, body, has_loc)
    }
}

fn parse_http_resp(raw: &[u8]) -> Option<(u16, Vec<(String, String)>, Vec<u8>)> {
    let sep = raw.windows(4).position(|w| w == b"\r\n\r\n")?;
    let head = std::str::from_utf8(&raw[..sep]).ok()?;
    let mut lines = head.split("\r\n");
    let status_line = lines.next()?;
    let code: u16 = status_line.split_whitespace().nth(1)?.parse().ok()?;
    let mut hdrs = Vec::new();
    for ln in lines {
        if let Some((k, v)) = ln.split_once(':') {
            hdrs.push((k.trim().to_string(), v.trim().to_string()));
        }
    }
    Some((code, hdrs, raw[sep + 4..].to_vec()))
}

fn rewrite_sdp_answer(sdp: &str, mtx_port: u16, ext_port: u16) -> String {
    let mtx_s = mtx_port.to_string();
    let ext_s = ext_port.to_string();
    let has_max_br = sdp.contains("maxaveragebitrate=");
    let mut fmtp_done = false;
    let mut out_lines: Vec<String> = Vec::new();

    for raw_ln in sdp.split("\r\n") {
        let mut ln = raw_ln.to_string();
        let low = ln.to_ascii_lowercase();
        if low.starts_with("a=candidate:") && low.contains(" udp ") {
            let parts: Vec<&str> = ln.split_whitespace().collect();
            if parts.len() >= 6 && parts[5] == mtx_s {
                let mut rebuilt = Vec::with_capacity(parts.len());
                for (i, p) in parts.iter().enumerate() {
                    rebuilt.push(if i == 5 { ext_s.as_str() } else { *p });
                }
                ln = rebuilt.join(" ");
            }
        } else if !has_max_br && !fmtp_done && low.starts_with("a=fmtp:") {
            if !low.contains("stereo=") {
                ln.push_str(";stereo=1;sprop-stereo=1;maxaveragebitrate=510000;cbr=1");
            }
            fmtp_done = true;
        }
        out_lines.push(ln);
    }
    out_lines.join("\r\n")
}

// ---------------------------------------------------------------------------
// On-demand Apple Lossless (ALAC 24-bit) HLS Producer for iOS Safari
// ---------------------------------------------------------------------------
struct HlsInner {
    child: Option<Child>,
    sub: Option<Arc<PcmQueue>>,
    hls_dir: Option<PathBuf>,
    last_hit: Instant,
    stop_flag: Arc<AtomicBool>,
    watcher_running: bool,
}

pub struct HlsAlacProducer {
    ffmpeg: Option<PathBuf>,
    inner: Mutex<HlsInner>,
}

impl HlsAlacProducer {
    pub fn new(ffmpeg: Option<PathBuf>) -> Self {
        Self {
            ffmpeg,
            inner: Mutex::new(HlsInner {
                child: None,
                sub: None,
                hls_dir: None,
                last_hit: Instant::now(),
                stop_flag: Arc::new(AtomicBool::new(false)),
                watcher_running: false,
            }),
        }
    }

    fn stop_locked(g: &mut HlsInner) {
        g.stop_flag.store(true, Ordering::Relaxed);
        if let Some(sub) = g.sub.take() {
            sub.close();
        }
        if let Some(c) = g.child.take() {
            kill_child(c);
        }
        if let Some(d) = g.hls_dir.take() {
            let _ = fs::remove_dir_all(d);
        }
    }

    pub fn stop(&self) {
        let mut g = self.inner.lock().unwrap();
        Self::stop_locked(&mut g);
    }

    pub fn ensure_running(self: &Arc<Self>, hub: &Arc<AudioBroadcaster>) -> bool {
        let Some(ref ff_exe) = self.ffmpeg else {
            return false;
        };
        let mut g = self.inner.lock().unwrap();
        g.last_hit = Instant::now();
        let alive = g.child.as_mut().and_then(|c| c.try_wait().ok()).flatten().is_none() && g.child.is_some();
        if alive && g.hls_dir.as_ref().map(|d| d.is_dir()).unwrap_or(false) {
            return true;
        }
        Self::stop_locked(&mut g);
        let sf = Arc::new(AtomicBool::new(false));
        g.stop_flag = sf.clone();

        let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!("resonix_hls_{}_{}", std::process::id(), seq));
        if fs::create_dir_all(&dir).is_err() {
            return false;
        }
        g.hls_dir = Some(dir.clone());

        let sr = hub.sample_rate();
        let Ok(mut child) = Command::new(ff_exe)
            .args([
                "-hide_banner", "-loglevel", "error", "-fflags", "+nobuffer",
                "-f", "f32le", "-ar", &sr.to_string(), "-ac", "2", "-i", "pipe:0",
                "-af", "highpass=f=68,volume=1.55,alimiter=limit=0.96:attack=3:release=80",
                "-c:a", "alac", "-sample_fmt", "s32p",
                "-f", "hls", "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                "-hls_time", "0.5", "-hls_list_size", "5",
                "-hls_flags", "delete_segments+independent_segments+omit_endlist",
                "live.m3u8",
            ])
            .current_dir(&dir)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
        else {
            Self::stop_locked(&mut g);
            return false;
        };
        let Some(mut stdin) = child.stdin.take() else {
            kill_child(child);
            Self::stop_locked(&mut g);
            return false;
        };
        g.child = Some(child);

        let sub = hub.add_pcm_sub();
        g.sub = Some(sub.clone());
        let hub_f = hub.clone();
        let sf_f = sf.clone();
        thread::spawn(move || {
            let mut raw = Vec::with_capacity(8192);
            while !sf_f.load(Ordering::Relaxed) && !hub_f.is_stopped() {
                match sub.pop_timeout(Duration::from_millis(350)) {
                    Some(samples) => {
                        f32_to_le_bytes(&samples, &mut raw);
                        if stdin.write_all(&raw).is_err() {
                            break;
                        }
                        let _ = stdin.flush();
                    }
                    None => {
                        if sub.is_closed() {
                            break;
                        }
                    }
                }
            }
            hub_f.remove_pcm_sub(&sub);
        });

        if !g.watcher_running {
            g.watcher_running = true;
            let self_w = self.clone();
            let hub_w = hub.clone();
            thread::spawn(move || loop {
                thread::sleep(Duration::from_secs(2));
                let mut wg = self_w.inner.lock().unwrap();
                if wg.child.is_none() {
                    wg.watcher_running = false;
                    return;
                }
                if hub_w.is_stopped() || wg.last_hit.elapsed() > Duration::from_secs(15) {
                    Self::stop_locked(&mut wg);
                    wg.watcher_running = false;
                    return;
                }
            });
        }
        true
    }

    pub fn wait_ready(&self, timeout: Duration) -> bool {
        let dl = Instant::now() + timeout;
        while Instant::now() < dl {
            let dir = {
                let mut g = self.inner.lock().unwrap();
                let alive = g.child.as_mut().and_then(|c| c.try_wait().ok()).flatten().is_none() && g.child.is_some();
                if !alive { return false; }
                g.hls_dir.clone()
            };
            if let Some(d) = dir {
                let m3u8 = d.join("live.m3u8");
                let init = d.join("init.mp4");
                if init.is_file() && m3u8.is_file() {
                    if let Ok(txt) = fs::read_to_string(&m3u8) {
                        if txt.contains(".m4s") {
                            return true;
                        }
                    }
                }
            }
            thread::sleep(Duration::from_millis(50));
        }
        false
    }

    pub fn read_file(&self, fname: &str) -> Option<Vec<u8>> {
        let mut g = self.inner.lock().unwrap();
        g.last_hit = Instant::now();
        let dir = g.hls_dir.clone()?;
        drop(g);
        fs::read(dir.join(fname)).ok()
    }
}

// ---------------------------------------------------------------------------
// Live HTTP Lossless / AAC / Float WAV Streamer
// ---------------------------------------------------------------------------
pub fn serve_live_http_stream(
    mut stream: TcpStream,
    hub: &Arc<AudioBroadcaster>,
    method: &str,
    kind: &str,
    client_ip: &str,
    boost: bool,
) {
    let ctype = match kind {
        "flac24" | "flac16" => "audio/flac",
        "aac320" | "aac192" => "audio/aac",
        "wav32" | "wav64" => "audio/wav",
        _ => "application/octet-stream",
    };
    let need_ff = matches!(kind, "flac24" | "flac16" | "aac320" | "aac192");
    if need_ff && hub.ffmpeg_exe.is_none() {
        let _ = stream.write_all(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
        return;
    }
    let hdr = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nCache-Control: no-store\r\nAccept-Ranges: none\r\nAccess-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n"
    );
    if method == "HEAD" {
        let _ = stream.write_all(hdr.as_bytes());
        return;
    }
    let _ = stream.set_nodelay(true);
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    if stream.write_all(hdr.as_bytes()).is_err() {
        return;
    }

    let sub = hub.add_pcm_sub();
    if kind == "wav32" || kind == "wav64" {
        let bits: u16 = if kind == "wav64" { 64 } else { 32 };
        let wh = build_streaming_wav_header(hub.sample_rate(), 2, bits);
        if stream.write_all(&wh).is_err() {
            hub.remove_pcm_sub(&sub);
            return;
        }
        let mut raw = Vec::with_capacity(16384);
        while !hub.is_stopped() {
            match sub.pop_timeout(Duration::from_millis(400)) {
                Some(samples) => {
                    raw.clear();
                    if bits == 64 {
                        raw.reserve(samples.len() * 8);
                        for &s in &samples {
                            raw.extend_from_slice(&(s as f64).to_le_bytes());
                        }
                    } else {
                        f32_to_le_bytes(&samples, &mut raw);
                    }
                    if stream.write_all(&raw).is_err() {
                        break;
                    }
                    hub.record_http_tx(client_ip, raw.len());
                }
                None => {
                    if sub.is_closed() { break; }
                }
            }
        }
        hub.remove_pcm_sub(&sub);
        let _ = stream.shutdown(Shutdown::Both);
        return;
    }

    let Some(ref ff_exe) = hub.ffmpeg_exe else {
        hub.remove_pcm_sub(&sub);
        return;
    };
    let sr = hub.sample_rate().to_string();
    let mut args: Vec<String> = vec![
        "-hide_banner".into(), "-loglevel".into(), "error".into(),
        "-fflags".into(), "+nobuffer+flush_packets".into(), "-flush_packets".into(), "1".into(),
        "-f".into(), "f32le".into(), "-ar".into(), sr, "-ac".into(), "2".into(), "-i".into(), "pipe:0".into(),
    ];
    if boost && (kind == "aac320" || kind == "aac192") {
        args.push("-af".into());
        args.push("highpass=f=68,volume=1.55,alimiter=limit=0.96:attack=3:release=80".into());
    }
    match kind {
        "flac24" => args.extend(["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", "-compression_level", "0", "-frame_size", "1152", "-f", "flac", "pipe:1"].map(String::from)),
        "flac16" => args.extend(["-c:a", "flac", "-sample_fmt", "s16", "-compression_level", "0", "-frame_size", "1152", "-f", "flac", "pipe:1"].map(String::from)),
        "aac320" => args.extend(["-c:a", "aac", "-b:a", "320k", "-f", "adts", "pipe:1"].map(String::from)),
        _ => args.extend(["-c:a", "aac", "-b:a", "192k", "-f", "adts", "pipe:1"].map(String::from)),
    }

    let Ok(mut child) = Command::new(ff_exe)
        .args(&args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
    else {
        hub.remove_pcm_sub(&sub);
        return;
    };

    let (Some(mut ff_in), Some(mut ff_out)) = (child.stdin.take(), child.stdout.take()) else {
        kill_child(child);
        hub.remove_pcm_sub(&sub);
        return;
    };

    let stop_feed = Arc::new(AtomicBool::new(false));
    let sf_c = stop_feed.clone();
    let sub_c = sub.clone();
    let hub_c = hub.clone();
    let feed_handle = thread::spawn(move || {
        let mut raw = Vec::with_capacity(8192);
        while !sf_c.load(Ordering::Relaxed) && !hub_c.is_stopped() {
            match sub_c.pop_timeout(Duration::from_millis(350)) {
                Some(samples) => {
                    f32_to_le_bytes(&samples, &mut raw);
                    if ff_in.write_all(&raw).is_err() {
                        break;
                    }
                    let _ = ff_in.flush();
                }
                None => {
                    if sub_c.is_closed() { break; }
                }
            }
        }
    });

    let mut out_buf = [0u8; 4096];
    while !hub.is_stopped() {
        match ff_out.read(&mut out_buf) {
            Ok(0) => break,
            Ok(n) => {
                if stream.write_all(&out_buf[..n]).is_err() {
                    break;
                }
                hub.record_http_tx(client_ip, n);
            }
            Err(_) => break,
        }
    }

    stop_feed.store(true, Ordering::Relaxed);
    hub.remove_pcm_sub(&sub);
    sub.close();
    kill_child(child);
    let _ = feed_handle.join();
    let _ = stream.shutdown(Shutdown::Both);
}
