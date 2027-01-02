use std::f64::consts::PI;

pub const TAPS_LOW: [f32; 5] = [0.10, 0.25, 0.30, 0.25, 0.10];
pub const TAPS_STD: [f32; 5] = [0.125, 0.25, 0.25, 0.25, 0.125];
pub const SPEC_EDGES: [usize; 33] = [
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 18, 21, 24,
    27, 31, 35, 40, 45, 51, 57, 64, 72, 81, 90, 100, 110, 118, 124, 128, 129,
];

#[derive(Clone, Debug)]
pub struct SourceClass {
    pub tier: &'static str,
    pub codec: String,
    pub short: &'static str,
}

pub fn tier_rank(tier: &str) -> u8 {
    match tier {
        "hires" => 2,
        "cd_lossless" => 1,
        _ => 0,
    }
}

pub fn contains_any(hay: &str, needles: &[&str]) -> bool {
    needles.iter().any(|n| hay.contains(n))
}

fn contains_word_ext<'a>(tl: &str, exts: &[&'a str]) -> Option<&'a str> {
    let bytes = tl.as_bytes();
    for &ext in exts {
        let mut start = 0usize;
        while let Some(pos) = tl[start..].find(ext) {
            let abs = start + pos;
            let after = abs + ext.len();
            let left_ok = ext.starts_with('.') || abs == 0 || !bytes[abs - 1].is_ascii_alphanumeric();
            let right_ok = after >= bytes.len() || !bytes[after].is_ascii_alphanumeric();
            if left_ok && right_ok {
                return Some(ext);
            }
            start = abs + 1;
        }
    }
    None
}

fn has_hires_keyword(tl: &str) -> bool {
    if contains_any(tl, &[
        "tidal", "qobuz", "apple music", "deezer", "bandcamp", "amazon music",
        "audio.com", "audiocheck", "hdtracks", "hiresaudio", "soniqtools",
        "archive.org", "freesound", "lindberg", "2l.no", "presto",
        "high-res", "high res", "hi-res", "hires", "24-bit", "24bit",
        "lossless",
    ]) {
        return true;
    }
    contains_word_ext(tl, &["flac", "alac", "dsd", "wav"]).is_some()
}

pub fn classify_audio_source(proc_name: &str, title: &str, sample_rate: u32) -> SourceClass {
    let p = proc_name.trim();
    let pl = p.to_ascii_lowercase();
    let t = title.trim();
    let tl = t.to_ascii_lowercase();
    let sr = if sample_rate == 0 { 48000 } else { sample_rate };
    let khz = format!("{:.1}", sr as f64 / 1000.0);
    let is_browser = matches!(
        pl.as_str(),
        "chrome" | "msedge" | "brave" | "firefox" | "opera" | "vivaldi" | "arc" | "waterfox"
    );

    // 1. Strictly lossy streaming apps/sites FIRST
    if pl == "spotify" {
        return SourceClass {
            tier: "lossy",
            codec: "Spotify · Ogg/AAC ≤320 kbps (Lossy)".into(),
            short: "Lossy ≤320k",
        };
    }

    if is_browser {
        if tl.contains("youtube music") {
            return SourceClass {
                tier: "lossy",
                codec: "YouTube Music · Opus/AAC ≤256k (Lossy)".into(),
                short: "Opus ≤256k",
            };
        }
        if tl.contains("youtube") {
            return SourceClass {
                tier: "lossy",
                codec: "YouTube · Opus/AAC ≤160k (Lossy)".into(),
                short: "Opus ≤160k",
            };
        }
        if contains_any(&tl, &["tiktok", "instagram", "reels", "facebook", "shorts", "twitter", "x.com"]) {
            return SourceClass {
                tier: "lossy",
                codec: "Sosmed · AAC ≤128–192k (Lossy)".into(),
                short: "AAC ≤192k",
            };
        }
        if tl.contains("spotify") {
            return SourceClass {
                tier: "lossy",
                codec: "Spotify Web · AAC ≤256k (Lossy)".into(),
                short: "AAC ≤256k",
            };
        }
        if contains_any(&tl, &["soundcloud", "twitch", "netflix", "disney", "prime video", "bilibili"]) {
            return SourceClass {
                tier: "lossy",
                codec: "Streaming Web · Audio Lossy".into(),
                short: "Web Lossy",
            };
        }
    }

    // 2. Explicit local file extensions in window title
    if let Some(ext) = contains_word_ext(&tl, &[".flac", ".alac", ".wav", ".aiff", ".aif", ".wv", ".ape", ".dsf", ".dff"]) {
        let up = ext[1..].to_ascii_uppercase();
        let short_lbl = match up.as_str() {
            "FLAC" => "FLAC Asli",
            "WAV" => "WAV Asli",
            "ALAC" => "ALAC Asli",
            _ => "Lossless",
        };
        return SourceClass {
            tier: "hires",
            codec: format!("File {up} Asli (Lossless)"),
            short: short_lbl,
        };
    }

    if let Some(ext) = contains_word_ext(&tl, &[".mp3", ".aac", ".m4a", ".ogg", ".opus", ".wma", ".mp4", ".mkv", ".webm"]) {
        let up = ext[1..].to_ascii_uppercase();
        let short_lbl = match up.as_str() {
            "MP3" => "MP3 Lossy",
            "AAC" => "AAC Lossy",
            _ => "Lossy",
        };
        return SourceClass {
            tier: "lossy",
            codec: format!("File {up} (Lossy)"),
            short: short_lbl,
        };
    }

    // 3. Genuine lossless / Hi-Res web sites or keywords
    if is_browser {
        if has_hires_keyword(&tl) {
            return SourceClass {
                tier: "hires",
                codec: "Web Audio · Lossless / Hi-Res".into(),
                short: "Web Hi-Res",
            };
        }
        return SourceClass {
            tier: "lossy",
            codec: "Browser · Audio Web (Lossy)".into(),
            short: "Web Lossy",
        };
    }

    if matches!(
        pl.as_str(),
        "audacity" | "fl64" | "fl" | "ableton" | "reaper" | "cubase"
            | "studio one" | "audition" | "protools" | "bitwig" | "obs64" | "voicemeeter"
    ) || pl.starts_with("audacity") {
        return SourceClass {
            tier: "hires",
            codec: format!("Studio PCM Asli ({khz} kHz)"),
            short: "Studio PCM",
        };
    }

    if matches!(pl.as_str(), "tidal" | "qobuz" | "applemusic" | "deezer" | "amazon music" | "roon" | "audirvana") {
        return SourceClass {
            tier: "hires",
            codec: "Streaming Lossless / Hi-Res".into(),
            short: "Lossless",
        };
    }

    if matches!(pl.as_str(), "foobar2000" | "musicbee" | "aimp" | "winamp") {
        return SourceClass {
            tier: if sr >= 88200 { "hires" } else { "cd_lossless" },
            codec: format!("Pemutar Lokal · PCM {khz} kHz"),
            short: "PCM Lokal",
        };
    }

    if matches!(
        pl.as_str(),
        "vlc" | "mpv" | "potplayer" | "potplayermini64" | "mpc-hc" | "mpc-hc64"
            | "mediaplayer" | "wmplayer" | "microsoft.media.player"
    ) {
        return SourceClass {
            tier: if sr >= 88200 { "hires" } else { "cd_lossless" },
            codec: format!("Media Player · {khz} kHz"),
            short: "Media Lokal",
        };
    }

    SourceClass {
        tier: "lossy",
        codec: format!("{} · Audio Sistem / Lossy", if p.is_empty() { "App" } else { p }),
        short: "Lossy",
    }
}

pub fn parse_device_label(user_agent: &str, idx: u32) -> String {
    let ua = user_agent.to_ascii_lowercase();
    let base = if ua.contains("iphone") { "iPhone" }
        else if ua.contains("ipad") { "iPad" }
        else if ua.contains("sm-") || ua.contains("samsung") { "Samsung" }
        else if ua.contains("huawei") || ua.contains("harmony") || ua.contains("honor") || ua.contains("els-") || ua.contains("noh-") { "Huawei" }
        else if ua.contains("xiaomi") || ua.contains("redmi") || ua.contains("poco") || ua.contains("mi ") { "Xiaomi" }
        else if ua.contains("pixel") { "Pixel" }
        else if ua.contains("oppo") || ua.contains("cph") { "OPPO" }
        else if ua.contains("vivo") { "Vivo" }
        else if ua.contains("android") { "HP" }
        else { "Device" };
    format!("{base} {idx}")
}

pub fn quad_vbap_weights(x: f64, z: f64, power: f64) -> (f32, f32, f32, f32) {
    let cx = x.clamp(-1.0, 1.0);
    let cz = z.clamp(-1.0, 1.0);
    let wf = ((cz + 1.0) * 0.5).powf(power);
    let wr = ((1.0 - cz) * 0.5).powf(power);
    let wl = ((1.0 - cx) * 0.5).powf(power);
    let wrx = ((cx + 1.0) * 0.5).powf(power);
    let (fl, fr, rl, rr) = (wf * wl, wf * wrx, wr * wl, wr * wrx);
    let norm = (fl * fl + fr * fr + rl * rl + rr * rr).sqrt();
    if norm < 1e-6 {
        return (0.5, 0.5, 0.5, 0.5);
    }
    ((fl / norm) as f32, (fr / norm) as f32, (rl / norm) as f32, (rr / norm) as f32)
}

#[allow(dead_code)]
pub fn distance_gain_factor(x: f64, z: f64) -> f64 {
    let d = (x * x + z * z).sqrt();
    if d <= 0.82 {
        (1.00 - 0.39 * d).clamp(0.68, 1.00)
    } else {
        let t = ((d - 0.82) / 0.68).min(1.0);
        (0.68 * (1.0 - t).powf(1.45)).clamp(0.15, 0.68)
    }
}

pub fn layout_for_count(n: usize) -> &'static [(f64, f64, f64)] {
    const L2: &[(f64, f64, f64)] = &[(-0.82, 0.00, 0.50), (0.82, 0.00, 0.50)];
    const L3: &[(f64, f64, f64)] = &[(-0.78, 0.72, 0.50), (0.78, 0.72, 0.50), (0.00, -0.82, 0.50)];
    const L4: &[(f64, f64, f64)] = &[
        (-0.82, 0.78, 0.50), (0.82, 0.78, 0.50),
        (-0.82, -0.78, 0.50), (0.82, -0.78, 0.50),
        (-0.88, 0.00, 0.50), (0.88, 0.00, 0.50),
    ];
    if n <= 2 { L2 } else if n == 3 { L3 } else { L4 }
}

pub struct SurroundProcessor {
    sample_rate: u32,
    delay_len: usize,
    ring_l: Vec<f32>,
    ring_r: Vec<f32>,
    fir_l: [f32; 4],
    fir_r: [f32; 4],
}

impl SurroundProcessor {
    pub fn new(sample_rate: u32) -> Self {
        let sr = sample_rate.max(8000);
        let delay_len = ((sr as f64) * 0.018) as usize;
        let dl = delay_len.max(16);
        Self {
            sample_rate: sr,
            delay_len: dl,
            ring_l: vec![0.0; dl],
            ring_r: vec![0.0; dl],
            fir_l: [0.0; 4],
            fir_r: [0.0; 4],
        }
    }

    pub fn set_sample_rate(&mut self, sr: u32) {
        if sr != self.sample_rate && sr >= 8000 {
            *self = Self::new(sr);
        }
    }

    pub fn process_to_quad(
        &mut self,
        raw_f32: &[f32],
        in_channels: usize,
        rear_gain: f32,
    ) -> (Vec<f32>, Vec<f32>, Vec<f32>, Vec<f32>) {
        let rg = rear_gain.clamp(0.5, 1.8);
        if in_channels >= 4 {
            let nf = raw_f32.len() / 4;
            let mut fl = Vec::with_capacity(nf);
            let mut fr = Vec::with_capacity(nf);
            let mut rl = Vec::with_capacity(nf);
            let mut rr = Vec::with_capacity(nf);
            for i in 0..nf {
                fl.push(raw_f32[i * 4]);
                fr.push(raw_f32[i * 4 + 1]);
                rl.push((raw_f32[i * 4 + 2] * rg).clamp(-1.0, 1.0));
                rr.push((raw_f32[i * 4 + 3] * rg).clamp(-1.0, 1.0));
            }
            return (fl, fr, rl, rr);
        }

        let nf = raw_f32.len() / 2;
        if nf == 0 {
            return (Vec::new(), Vec::new(), Vec::new(), Vec::new());
        }
        let mut sum_l2 = 0.0f64;
        let mut sum_r2 = 0.0f64;
        let mut sum_lr = 0.0f64;
        for i in 0..nf {
            let l = raw_f32[i * 2] as f64;
            let r = raw_f32[i * 2 + 1] as f64;
            sum_l2 += l * l;
            sum_r2 += r * r;
            sum_lr += l * r;
        }
        let e_l = (sum_l2 / nf as f64 + 1e-10).sqrt();
        let e_r = (sum_r2 / nf as f64 + 1e-10).sqrt();
        let bal = ((e_l - e_r) / (e_l + e_r + 1e-6)) as f32;
        let corr = (sum_lr / ((sum_l2 * sum_r2).sqrt() + 1e-9)) as f32;
        let gate_l = if bal < -0.15 { (1.0 + bal * 1.4).clamp(0.0, 1.0) } else { 1.0 };
        let gate_r = if bal > 0.15 { (1.0 - bal * 1.4).clamp(0.0, 1.0) } else { 1.0 };
        let amb_amt = (0.55 - 0.45 * corr).clamp(0.18, 0.95);
        let side_k = 1.0 - corr.max(0.0);

        let mut fl = Vec::with_capacity(nf);
        let mut fr = Vec::with_capacity(nf);
        let mut src_rl = Vec::with_capacity(nf);
        let mut src_rr = Vec::with_capacity(nf);
        for i in 0..nf {
            let l = raw_f32[i * 2];
            let r = raw_f32[i * 2 + 1];
            fl.push((l * gate_l).clamp(-1.0, 1.0));
            fr.push((r * gate_r).clamp(-1.0, 1.0));
            let side = 0.5 * (l - r);
            src_rl.push(((0.80 * l * gate_l * (0.28 + amb_amt)) + (0.65 * side * (gate_l - 0.35).max(0.0) * side_k)).clamp(-1.0, 1.0));
            src_rr.push(((0.80 * r * gate_r * (0.28 + amb_amt)) - (0.65 * side * (gate_r - 0.35).max(0.0) * side_k)).clamp(-1.0, 1.0));
        }

        // 18 ms Haas delay ring
        let mut cat_l = Vec::with_capacity(self.delay_len + nf);
        let mut cat_r = Vec::with_capacity(self.delay_len + nf);
        cat_l.extend_from_slice(&self.ring_l);
        cat_l.extend_from_slice(&src_rl);
        cat_r.extend_from_slice(&self.ring_r);
        cat_r.extend_from_slice(&src_rr);
        let del_l = &cat_l[..nf];
        let del_r = &cat_r[..nf];
        self.ring_l.copy_from_slice(&cat_l[cat_l.len() - self.delay_len..]);
        self.ring_r.copy_from_slice(&cat_r[cat_r.len() - self.delay_len..]);

        // 5-tap smooth acoustic pinna FIR on rear
        let mut pl = Vec::with_capacity(4 + nf);
        let mut pr = Vec::with_capacity(4 + nf);
        pl.extend_from_slice(&self.fir_l);
        pl.extend_from_slice(del_l);
        pr.extend_from_slice(&self.fir_r);
        pr.extend_from_slice(del_r);
        self.fir_l.copy_from_slice(&pl[pl.len() - 4..]);
        self.fir_r.copy_from_slice(&pr[pr.len() - 4..]);

        let mut rl = Vec::with_capacity(nf);
        let mut rr = Vec::with_capacity(nf);
        for i in 0..nf {
            let yl = 0.12 * pl[i] + 0.22 * pl[i + 1] + 0.32 * pl[i + 2] + 0.22 * pl[i + 3] + 0.12 * pl[i + 4];
            let yr = 0.12 * pr[i] + 0.22 * pr[i + 1] + 0.32 * pr[i + 2] + 0.22 * pr[i + 3] + 0.12 * pr[i + 4];
            rl.push((yl * rg).clamp(-1.0, 1.0));
            rr.push((yr * rg).clamp(-1.0, 1.0));
        }
        (fl, fr, rl, rr)
    }
}

fn quality_tag_and_flags(quality: &str, mono: bool) -> (&'static str, u8, u8) {
    match quality {
        "low" => ("low", if mono { 0x24 } else { 0x14 }, 0),
        "std" | "sd" => ("std", if mono { 0x22 } else { 0x12 }, 0),
        "hires" | "hd" => ("hires", if mono { 0x23 } else { 0x13 }, if mono { 0 } else { 1 }),
        _ => ("cd", if mono { 0x21 } else { 0x11 }, 0),
    }
}

fn write_hdr(out: &mut Vec<u8>, tag: u8, flags: u8, seq: u32, srv_ms: f64) {
    out.push(tag);
    out.push(flags);
    out.push(0);
    out.push(0);
    out.extend_from_slice(&seq.to_le_bytes());
    out.extend_from_slice(&srv_ms.to_le_bytes());
}

fn fir_decim_sample(samples: &[f32], stride: usize, ch_off: usize, idx: usize, n_frames: usize, taps: &[f32; 5]) -> f32 {
    let mut acc = 0.0f32;
    for (k, &w) in taps.iter().enumerate() {
        let off = idx as isize + (k as isize - 2);
        let ci = off.clamp(0, n_frames as isize - 1) as usize;
        acc += w * samples[ci * stride + ch_off];
    }
    acc.clamp(-1.0, 1.0)
}

pub fn encode_stamped_stereo(raw_stereo: &[f32], quality: &str, seq: u32, srv_ms: f64) -> Vec<u8> {
    let (q, tag, flags) = quality_tag_and_flags(quality, false);
    let nf = raw_stereo.len() / 2;
    let mut out = Vec::with_capacity(16 + nf * 8);
    write_hdr(&mut out, tag, flags, seq, srv_ms);
    if nf == 0 {
        return out;
    }
    match q {
        "hires" => {
            // Planar L... then R... float32 (zero de-interleave overhead in mobile browser)
            for i in 0..nf {
                out.extend_from_slice(&raw_stereo[i * 2].to_le_bytes());
            }
            for i in 0..nf {
                out.extend_from_slice(&raw_stereo[i * 2 + 1].to_le_bytes());
            }
        }
        "low" => {
            let usable = (nf / 3) * 3;
            let mut i = 0;
            while i < usable {
                let l = (fir_decim_sample(raw_stereo, 2, 0, i, nf, &TAPS_LOW) * 32767.0) as i16;
                let r = (fir_decim_sample(raw_stereo, 2, 1, i, nf, &TAPS_LOW) * 32767.0) as i16;
                out.extend_from_slice(&l.to_le_bytes());
                out.extend_from_slice(&r.to_le_bytes());
                i += 3;
            }
        }
        "std" => {
            let usable = (nf / 2) * 2;
            let mut i = 0;
            while i < usable {
                let l = (fir_decim_sample(raw_stereo, 2, 0, i, nf, &TAPS_STD) * 32767.0) as i16;
                let r = (fir_decim_sample(raw_stereo, 2, 1, i, nf, &TAPS_STD) * 32767.0) as i16;
                out.extend_from_slice(&l.to_le_bytes());
                out.extend_from_slice(&r.to_le_bytes());
                i += 2;
            }
        }
        _ => {
            for i in 0..nf {
                let l = (raw_stereo[i * 2].clamp(-1.0, 1.0) * 32767.0) as i16;
                let r = (raw_stereo[i * 2 + 1].clamp(-1.0, 1.0) * 32767.0) as i16;
                out.extend_from_slice(&l.to_le_bytes());
                out.extend_from_slice(&r.to_le_bytes());
            }
        }
    }
    out
}

pub fn encode_spatial_mono(mono: &[f32], quality: &str, seq: u32, srv_ms: f64) -> Vec<u8> {
    let (q, tag, flags) = quality_tag_and_flags(quality, true);
    let nf = mono.len();
    let mut out = Vec::with_capacity(16 + nf * 4);
    write_hdr(&mut out, tag, flags, seq, srv_ms);
    if nf == 0 {
        return out;
    }
    match q {
        "hires" => {
            for &v in mono {
                out.extend_from_slice(&v.to_le_bytes());
            }
        }
        "low" => {
            let usable = (nf / 3) * 3;
            let mut i = 0;
            while i < usable {
                let s = (fir_decim_sample(mono, 1, 0, i, nf, &TAPS_LOW) * 32767.0) as i16;
                out.extend_from_slice(&s.to_le_bytes());
                i += 3;
            }
        }
        "std" => {
            let usable = (nf / 2) * 2;
            let mut i = 0;
            while i < usable {
                let s = (fir_decim_sample(mono, 1, 0, i, nf, &TAPS_STD) * 32767.0) as i16;
                out.extend_from_slice(&s.to_le_bytes());
                i += 2;
            }
        }
        _ => {
            for &v in mono {
                let s = (v.clamp(-1.0, 1.0) * 32767.0) as i16;
                out.extend_from_slice(&s.to_le_bytes());
            }
        }
    }
    out
}

// 256-point Radix-2 Cooley-Tukey FFT (zero allocations!)
fn fft256(re: &mut [f32; 256], im: &mut [f32; 256]) {
    let mut j = 0usize;
    for i in 1..256usize {
        let mut bit = 128usize;
        while j & bit != 0 {
            j ^= bit;
            bit >>= 1;
        }
        j ^= bit;
        if i < j {
            re.swap(i, j);
            im.swap(i, j);
        }
    }
    let mut len = 2usize;
    while len <= 256 {
        let half = len / 2;
        let ang = -2.0 * PI / len as f64;
        let (w_re_step, w_im_step) = (ang.cos() as f32, ang.sin() as f32);
        let mut i = 0;
        while i < 256 {
            let (mut wr, mut wi) = (1.0f32, 0.0f32);
            for k in 0..half {
                let u_re = re[i + k];
                let u_im = im[i + k];
                let v_re = re[i + k + half] * wr - im[i + k + half] * wi;
                let v_im = re[i + k + half] * wi + im[i + k + half] * wr;
                re[i + k] = u_re + v_re;
                im[i + k] = u_im + v_im;
                re[i + k + half] = u_re - v_re;
                im[i + k + half] = u_im - v_im;
                let nwr = wr * w_re_step - wi * w_im_step;
                wi = wr * w_im_step + wi * w_re_step;
                wr = nwr;
            }
            i += len;
        }
        len <<= 1;
    }
}

pub fn compute_spectrum_32(raw_stereo_f32: &[f32]) -> [u8; 33] {
    let mut out = [0u8; 33];
    out[0] = 0x31;
    let nf = raw_stereo_f32.len() / 2;
    if nf == 0 {
        return out;
    }
    let mut re = [0.0f32; 256];
    let mut im = [0.0f32; 256];
    let copy_n = nf.min(256);
    let src_off = nf - copy_n;
    let dst_off = 256 - copy_n;
    for i in 0..copy_n {
        let l = raw_stereo_f32[(src_off + i) * 2];
        let r = raw_stereo_f32[(src_off + i) * 2 + 1];
        let idx = dst_off + i;
        let hann = (0.5 * (1.0 - (2.0 * PI * idx as f64 / 255.0).cos()) / 128.0) as f32;
        re[idx] = 0.5 * (l + r) * hann;
    }
    fft256(&mut re, &mut im);
    let mut mag = [0.0f32; 129];
    for i in 0..129 {
        mag[i] = (re[i] * re[i] + im[i] * im[i]).sqrt();
    }
    for i in 0..32 {
        let a = SPEC_EDGES[i];
        let b = SPEC_EDGES[i + 1].max(a + 1);
        let mut pk = 0.0f32;
        for m in &mag[a..b.min(129)] {
            if *m > pk { pk = *m; }
        }
        let db = 20.0 * (pk + 1e-6).log10();
        let val = (((db + 64.0) / 60.0) * 255.0) as i32;
        out[i + 1] = val.clamp(0, 255) as u8;
    }
    out
}

pub fn build_streaming_wav_header(sample_rate: u32, channels: u16, bits: u16) -> Vec<u8> {
    let block_align = channels * (bits / 8);
    let byte_rate = sample_rate * block_align as u32;
    let mut h = Vec::with_capacity(44);
    h.extend_from_slice(b"RIFF");
    h.extend_from_slice(&0xFFFF_FFFFu32.to_le_bytes());
    h.extend_from_slice(b"WAVE");
    h.extend_from_slice(b"fmt ");
    h.extend_from_slice(&16u32.to_le_bytes());
    h.extend_from_slice(&3u16.to_le_bytes()); // IEEE float
    h.extend_from_slice(&channels.to_le_bytes());
    h.extend_from_slice(&sample_rate.to_le_bytes());
    h.extend_from_slice(&byte_rate.to_le_bytes());
    h.extend_from_slice(&block_align.to_le_bytes());
    h.extend_from_slice(&bits.to_le_bytes());
    h.extend_from_slice(b"data");
    h.extend_from_slice(&0xFFFF_FFFFu32.to_le_bytes());
    h
}

pub fn build_keepalive_wav() -> Vec<u8> {
    // 8s 48kHz stereo 20Hz subsonic carrier (~-42.7 dBFS, 160 exact cycles -> zero loop click)
    let sr: u32 = 48000;
    let ch: u16 = 2;
    let frames: usize = sr as usize * 8;
    let data_len: u32 = (frames * ch as usize * 2) as u32;
    let mut out = Vec::with_capacity(44 + data_len as usize);
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + data_len).to_le_bytes());
    out.extend_from_slice(b"WAVE");
    out.extend_from_slice(b"fmt ");
    out.extend_from_slice(&16u32.to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes()); // PCM
    out.extend_from_slice(&ch.to_le_bytes());
    out.extend_from_slice(&sr.to_le_bytes());
    out.extend_from_slice(&(sr * ch as u32 * 2).to_le_bytes());
    out.extend_from_slice(&(ch * 2).to_le_bytes());
    out.extend_from_slice(&16u16.to_le_bytes());
    out.extend_from_slice(b"data");
    out.extend_from_slice(&data_len.to_le_bytes());

    let step = 2.0 * PI * 20.0 / sr as f64;
    for i in 0..frames {
        let s = ((step * i as f64).sin() * 240.0).round() as i16;
        let sb = s.to_le_bytes();
        out.extend_from_slice(&sb);
        out.extend_from_slice(&sb);
    }
    out
}

#[allow(dead_code)]
pub fn f32_slice_to_le_bytes(samples: &[f32]) -> Vec<u8> {
    let mut out = Vec::with_capacity(samples.len() * 4);
    for &s in samples {
        out.extend_from_slice(&s.to_le_bytes());
    }
    out
}

pub fn le_bytes_to_f32_vec(raw: &[u8]) -> Vec<f32> {
    let n = raw.len() / 4;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(f32::from_le_bytes([raw[i * 4], raw[i * 4 + 1], raw[i * 4 + 2], raw[i * 4 + 3]]));
    }
    out
}
