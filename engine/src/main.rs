mod dsp;
mod hub;
mod json;
mod streams;
mod vban;
mod ws;

use std::io::Write;
use std::net::{TcpListener, UdpSocket};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, OnceLock};
use std::thread;
use std::time::Duration;

use dsp::{
    build_keepalive_wav, classify_audio_source, compute_spectrum_32, distance_gain_factor,
    quad_vbap_weights,
};
use hub::{handle_client, AudioBroadcaster};
use json::parse_json;
use streams::CREATE_NO_WINDOW;
use vban::VbanUdpSender;

static CTRL_STOP: OnceLock<Arc<AtomicBool>> = OnceLock::new();

extern "system" {
    fn SetConsoleCtrlHandler(handler: Option<extern "system" fn(u32) -> i32>, add: i32) -> i32;
}

extern "system" fn ctrl_handler(_ctrl_type: u32) -> i32 {
    if let Some(f) = CTRL_STOP.get() {
        f.store(true, Ordering::Relaxed);
    }
    1
}

fn detect_local_ips() -> Vec<(String, String)> {
    let mut results: Vec<(u8, String, String)> = Vec::new();
    // Fast native ipconfig (~30 ms vs PowerShell ~2-10 s cold start)
    if let Ok(out) = Command::new("ipconfig")
        .creation_flags(CREATE_NO_WINDOW)
        .output()
    {
        if out.status.success() {
            let txt = String::from_utf8_lossy(&out.stdout);
            let mut cur_name = String::new();
            let mut skip_adapter = false;
            for raw in txt.lines() {
                let ln = raw.trim_end();
                if !ln.is_empty() && !ln.starts_with(' ') && !ln.starts_with('\t') && ln.ends_with(':') {
                    let clean = ln.trim_end_matches(':');
                    let low = clean.to_ascii_lowercase();
                    skip_adapter = ["virtualbox", "hyper-v", "wsl", "vethernet", "docker", "vmware", "tailscale", "zerotier", "loopback", "bluetooth"]
                        .iter()
                        .any(|k| low.contains(k));
                    cur_name = clean
                        .strip_prefix("Ethernet adapter ")
                        .or_else(|| clean.strip_prefix("Wireless LAN adapter "))
                        .unwrap_or(clean)
                        .to_string();
                } else if !skip_adapter {
                    let t = ln.trim();
                    if t.starts_with("IPv4 Address") || t.starts_with("IPv4") {
                        if let Some((_, val)) = t.split_once(':') {
                            let ip = val.trim().trim_end_matches("(Preferred)").trim().to_string();
                            if ip.is_empty() || ip.starts_with("127.") || ip.starts_with("169.254.") || ip.starts_with("192.168.56.") {
                                continue;
                            }
                            if !ip.chars().all(|c| c.is_ascii_digit() || c == '.') {
                                continue;
                            }
                            let low_n = cur_name.to_ascii_lowercase();
                            let (prio, lbl) = if ip == "192.168.137.1" {
                                (0u8, "Hotspot Laptop".to_string())
                            } else if low_n.contains("wi-fi") || low_n.contains("wifi") || low_n.contains("wlan") || low_n.contains("wireless") {
                                (1u8, cur_name.clone())
                            } else {
                                (2u8, cur_name.clone())
                            };
                            results.push((prio, ip, lbl));
                        }
                    }
                }
            }
        }
    }
    if results.is_empty() {
        if let Ok(s) = UdpSocket::bind("0.0.0.0:0") {
            if s.connect("8.8.8.8:80").is_ok() {
                if let Ok(addr) = s.local_addr() {
                    let ip = addr.ip().to_string();
                    if !ip.starts_with("127.") && !ip.starts_with("192.168.56.") {
                        results.push((2, ip, "LAN".into()));
                    }
                }
            }
        }
    }
    results.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    let mut out = Vec::new();
    for (_, ip, lbl) in results {
        if !out.iter().any(|(x, _)| x == &ip) {
            out.push((ip, lbl));
        }
    }
    if out.is_empty() {
        out.push(("127.0.0.1".into(), "Local".into()));
    }
    out
}

fn bind_server(preferred: u16) -> Option<(TcpListener, u16)> {
    for p in preferred..preferred.saturating_add(11) {
        if let Ok(l) = TcpListener::bind(("0.0.0.0", p)) {
            let _ = l.set_nonblocking(true);
            return Some((l, p));
        }
    }
    None
}

fn run_self_test() -> i32 {
    // 1. VBAP + distance attenuation
    let w = quad_vbap_weights(-0.82, 0.78, 3.2);
    assert!(w.0 > 0.999 && w.1.max(w.2).max(w.3) < 0.003, "VBAP failed: {w:?}");
    let gn = distance_gain_factor(0.0, 0.0);
    let gf = distance_gain_factor(0.98, 0.98);
    let db = 20.0 * (gn / gf).log10();
    assert!(db >= 15.8, "Distance curve failed: {db}");

    // 2. Source classification
    assert_eq!(classify_audio_source("Spotify", "Song", 48000).tier, "lossy");
    assert_eq!(classify_audio_source("chrome", "24-bit FLAC Hi-Res - YouTube", 48000).tier, "lossy");
    assert_eq!(classify_audio_source("chrome", "Mikhail Janovich flac - audio.com", 48000).tier, "hires");
    assert_eq!(classify_audio_source("vlc", "album.flac - VLC", 48000).tier, "hires");
    assert_eq!(classify_audio_source("vlc", "track.mp3 - VLC", 48000).tier, "lossy");
    assert_eq!(classify_audio_source("Audacity", "Master", 48000).tier, "hires");
    assert_eq!(classify_audio_source("msedge", "TIDAL Web Player", 48000).tier, "hires");

    // 3. Keepalive WAV (8s 48kHz stereo 20Hz carrier, zero loop click)
    let wav = build_keepalive_wav();
    let expected = 44 + 8 * 48000 * 2 * 2;
    assert_eq!(wav.len(), expected);
    assert_eq!(&wav[0..4], b"RIFF");
    let first = i16::from_le_bytes([wav[44], wav[45]]);
    let last = i16::from_le_bytes([wav[expected - 4], wav[expected - 3]]);
    assert!((last as i32 - first as i32).abs() < 15, "Loop pop: {first} -> {last}");

    // 4. FFT 0x31 1 kHz tone peak
    let mut tone = vec![0.0f32; 512];
    for i in 0..256 {
        let s = (2.0 * std::f64::consts::PI * 1000.0 * i as f64 / 48000.0).sin() as f32 * 0.5;
        tone[i * 2] = s;
        tone[i * 2 + 1] = s;
    }
    let spec = compute_spectrum_32(&tone);
    assert_eq!(spec[0], 0x31);
    let max_bin = *spec[1..].iter().max().unwrap();
    assert!(max_bin > 180, "FFT peak too low: {max_bin}");

    // 5. VBAN 24-bit UDP loopback packet test
    let rx = UdpSocket::bind("127.0.0.1:0").expect("bind udp");
    let rx_port = rx.local_addr().unwrap().port();
    rx.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
    let sr = Arc::new(std::sync::atomic::AtomicU32::new(48000));
    let vb = VbanUdpSender::new(sr);
    assert!(vb.start("127.0.0.1", rx_port, "Resonix", 24));
    let pcm: Vec<f32> = (0..1024 * 2).map(|i| (i as f32 * 0.05).sin() * 0.5).collect();
    vb.push_stereo(&pcm);
    let mut got = 0usize;
    let mut buf = [0u8; 2048];
    for _ in 0..6 {
        match rx.recv_from(&mut buf) {
            Ok((n, _)) => {
                assert_eq!(n, 28 + 128 * 2 * 3);
                assert_eq!(&buf[0..4], b"VBAN");
                assert_eq!(buf[4], 3); // 48 kHz
                assert_eq!(buf[5], 127); // 128f - 1
                assert_eq!(buf[6], 1); // 2ch - 1
                assert_eq!(buf[7], 2); // INT24
                got += 1;
            }
            Err(_) => break,
        }
    }
    vb.stop();
    assert!(got >= 5, "Expected >=5 VBAN packets, got {got}");

    println!("RUST_SELF_TEST_OK vbap=OK dist_db={db:.1} classify=OK keepalive={}B fft_peak={max_bin} vban_pkts={got}", wav.len());
    0
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let mut capture_path: Option<PathBuf> = None;
    let mut assets_path: Option<PathBuf> = None;
    let mut preferred_port: u16 = 8765;

    let mut i = 1usize;
    while i < args.len() {
        match args[i].as_str() {
            "--self-test" => std::process::exit(run_self_test()),
            "--capture" if i + 1 < args.len() => {
                capture_path = Some(PathBuf::from(&args[i + 1]));
                i += 1;
            }
            "--assets" if i + 1 < args.len() => {
                assets_path = Some(PathBuf::from(&args[i + 1]));
                i += 1;
            }
            "--port" if i + 1 < args.len() => {
                preferred_port = args[i + 1].parse().unwrap_or(8765);
                i += 1;
            }
            _ => {}
        }
        i += 1;
    }

    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    let cap = capture_path.unwrap_or_else(|| exe_dir.join("wasapi_capture.exe"));
    let assets = assets_path.unwrap_or_else(|| {
        let p = exe_dir.join("..").join("assets");
        if p.is_dir() { p } else { exe_dir.join("assets") }
    });

    let ips = detect_local_ips();
    let Some((listener, port)) = bind_server(preferred_port) else {
        eprintln!("ERR_NO_PORT");
        std::process::exit(1);
    };

    let hub = AudioBroadcaster::new(cap, assets, ips.clone());
    hub.port.store(port as u32, Ordering::Relaxed);
    let _ = CTRL_STOP.set(hub.stop_flag.clone());
    unsafe {
        let _ = SetConsoleCtrlHandler(Some(ctrl_handler), 1);
    }

    let cap_hub = hub.clone();
    thread::spawn(move || cap_hub.run_capture_loop());

    for _ in 0..40 {
        if hub.ready_flag.load(Ordering::Relaxed) {
            break;
        }
        thread::sleep(Duration::from_millis(50));
    }

    let primary_ip = ips.first().map(|(ip, _)| ip.as_str()).unwrap_or("127.0.0.1");
    let dev = hub.health_json();
    let dev_name = parse_json(&dev)
        .and_then(|v| v.get("device").and_then(|d| d.as_str()).map(|s| s.to_string()))
        .unwrap_or_else(|| "Default Audio".into());
    println!(
        "LISTENING http://{primary_ip}:{port} device={dev_name} rate={} engine=rust+cpp20",
        hub.sample_rate()
    );
    let _ = std::io::stdout().flush();

    while !hub.is_stopped() {
        match listener.accept() {
            Ok((stream, _)) => {
                let h = hub.clone();
                thread::spawn(move || handle_client(stream, h));
            }
            Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(12));
            }
            Err(_) => {
                thread::sleep(Duration::from_millis(20));
            }
        }
    }

    hub.stop();
}
