use std::net::UdpSocket;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::mpsc::{sync_channel, RecvTimeoutError, SyncSender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use crate::json::escape_json;

const VBAN_SR_TABLE: [u32; 21] = [
    6000, 12000, 24000, 48000, 96000, 192000, 384000,
    8000, 16000, 32000, 64000, 128000, 256000, 512000,
    11025, 22050, 44100, 88200, 176400, 352800, 705600,
];

#[derive(Default)]
struct VbanInner {
    active: bool,
    target: String,
    port: u16,
    stream_name: String,
    bits: u8,
    stop_flag: Option<Arc<AtomicBool>>,
    tx: Option<SyncSender<Vec<f32>>>,
}

pub struct VbanUdpSender {
    inner: Mutex<VbanInner>,
    sample_rate: Arc<AtomicU32>,
}

impl VbanUdpSender {
    pub fn new(sample_rate: Arc<AtomicU32>) -> Self {
        Self { inner: Mutex::new(VbanInner::default()), sample_rate }
    }

    pub fn start(&self, target_ip: &str, port: u16, stream_name: &str, bits: u8) -> bool {
        let ip = target_ip.trim();
        if ip.is_empty() {
            return false;
        }
        self.stop();

        let dest = format!("{ip}:{port}");
        let sock = match UdpSocket::bind("0.0.0.0:0") {
            Ok(s) => s,
            Err(_) => return false,
        };
        if sock.connect(&dest).is_err() {
            return false;
        }

        let b: u8 = if bits == 16 { 16 } else { 24 };
        let sname: String = if stream_name.trim().is_empty() {
            "Resonix".into()
        } else {
            stream_name.trim().chars().take(16).collect()
        };
        let mut name16 = [0u8; 16];
        for (i, ch) in sname.bytes().take(16).enumerate() {
            name16[i] = ch;
        }

        let (tx, rx) = sync_channel::<Vec<f32>>(48);
        let stop_flag = Arc::new(AtomicBool::new(false));
        let stop_c = stop_flag.clone();
        let sr_arc = self.sample_rate.clone();

        {
            let mut g = self.inner.lock().unwrap();
            g.active = true;
            g.target = ip.to_string();
            g.port = port;
            g.stream_name = sname;
            g.bits = b;
            g.stop_flag = Some(stop_flag);
            g.tx = Some(tx);
        }

        thread::spawn(move || {
            let pkt_frames = 128usize;
            let pkt_floats = pkt_frames * 2;
            let fmt_byte: u8 = if b == 16 { 1 } else { 2 };
            let mut frame_cnt: u32 = 0;
            let mut rem: Vec<f32> = Vec::with_capacity(2048);
            let mut pkt = Vec::with_capacity(28 + pkt_frames * 2 * 3);

            while !stop_c.load(Ordering::Relaxed) {
                match rx.recv_timeout(Duration::from_millis(300)) {
                    Ok(chunk) => rem.extend_from_slice(&chunk),
                    Err(RecvTimeoutError::Timeout) => continue,
                    Err(RecvTimeoutError::Disconnected) => break,
                }
                let sr = sr_arc.load(Ordering::Relaxed);
                let sr_idx = VBAN_SR_TABLE.iter().position(|&v| v == sr).unwrap_or(3) as u8;
                let mut offset = 0usize;
                while rem.len() - offset >= pkt_floats && !stop_c.load(Ordering::Relaxed) {
                    pkt.clear();
                    pkt.extend_from_slice(b"VBAN");
                    pkt.push(sr_idx & 0x1F);
                    pkt.push((pkt_frames - 1) as u8);
                    pkt.push(1); // 2ch -> nbChannels - 1
                    pkt.push(fmt_byte);
                    pkt.extend_from_slice(&name16);
                    pkt.extend_from_slice(&frame_cnt.to_le_bytes());

                    let slice = &rem[offset..offset + pkt_floats];
                    if b == 16 {
                        for &v in slice {
                            let s = (v.clamp(-1.0, 1.0) * 32767.0) as i16;
                            pkt.extend_from_slice(&s.to_le_bytes());
                        }
                    } else {
                        for &v in slice {
                            let iv = (v.clamp(-1.0, 1.0) * 8388607.0) as i32;
                            let bytes = iv.to_le_bytes();
                            pkt.extend_from_slice(&bytes[..3]);
                        }
                    }
                    if sock.send(&pkt).is_err() {
                        return;
                    }
                    offset += pkt_floats;
                    frame_cnt = frame_cnt.wrapping_add(1);
                }
                if offset > 0 {
                    rem.drain(0..offset);
                }
            }
        });
        true
    }

    pub fn push_stereo(&self, stereo: &[f32]) {
        let tx = {
            let g = self.inner.lock().unwrap();
            if !g.active { return; }
            g.tx.clone()
        };
        if let Some(sender) = tx {
            let _ = sender.try_send(stereo.to_vec());
        }
    }

    pub fn stop(&self) {
        let mut g = self.inner.lock().unwrap();
        g.active = false;
        if let Some(f) = g.stop_flag.take() {
            f.store(true, Ordering::Relaxed);
        }
        g.tx = None;
    }

    pub fn status_json(&self) -> String {
        let g = self.inner.lock().unwrap();
        format!(
            "{{\"active\":{},\"target\":\"{}\",\"port\":{},\"stream\":\"{}\",\"bits\":{}}}",
            if g.active { "true" } else { "false" },
            escape_json(&g.target),
            g.port,
            escape_json(&g.stream_name),
            g.bits
        )
    }
}
