//! Two or more Xara stations sharing one simulated radio channel, in real time, on real TCP ports.
//! No audio device and no radio is ever opened.
//! Build: copy to crates/xara/examples/ in a Xara source tree, then
//!   cargo run --release -p xara --example airlab -- fm-wide 0.02 18300
//! Station A: command PORT, data PORT+1, KISS PORT+2.  Station B: the same, +10, and so on.
//! An optional fourth argument is the number of stations (default 2). Everyone hears everyone.
use std::time::{Duration, Instant};
use xara::station::{HostConfig, Modem, Options, fm as sfm, hf};
use xara::tnc::Tnc;
use xara_arq::fm;
use xara_host::{kiss::KissServer, server::Host};
use xara_phy::{fm::level::FmBandwidth, hf::level::Bandwidth};

const N: usize = 480; // 10 ms at 48 kHz

struct Rng(u64);
impl Rng {
    fn next(&mut self) -> f64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 >> 11) as f64 / (1u64 << 53) as f64
    }
    fn gauss(&mut self) -> f64 {
        (-2.0 * self.next().max(1e-300).ln()).sqrt() * (2.0 * std::f64::consts::PI * self.next()).cos()
    }
}

fn name(i: usize) -> char {
    (b'A' + i as u8) as char
}

fn run<M: Modem>(st: Vec<M>, noise: f64, port: u16) {
    let (n, mut i) = (st.len(), 0);
    let mut tnc: Vec<Tnc<M>> = st.into_iter().map(|s| {
        let p = port + i * 10;
        i += 1;
        let mut t = Tnc::new(s, Host::bind("127.0.0.1", p).unwrap());
        t.set_echo(std::env::var("AIRLAB_ECHO").is_ok_and(|v| v == i.to_string()));
        t.set_kiss(KissServer::bind("127.0.0.1", p + 2).unwrap());
        t
    }).collect();
    println!("ready");
    let mut wire = vec![vec![0.0; 2400]; n]; // 50 ms each way
    let (mut rng, t0, mut blocks) = (Rng(0x9E37_79B9_7F4A_7C15), Instant::now(), 0u64);
    let (mut was, mut on, mut sum, mut clash) = (vec![false; n], vec![0.0; n], vec![0.0; n], 0.0);
    loop {
        let heard: Vec<Vec<f64>> = wire.iter_mut().map(|w| w.drain(..N).collect()).collect();
        for i in 0..n {
            let keyed = tnc[i].keyed();
            // half duplex: a keyed radio hears nothing
            let input: Vec<f64> =
                (0..N).map(|k| if keyed { 0.0 } else { (0..n).filter(|&j| j != i).map(|j| heard[j][k]).sum::<f64>() } + noise * rng.gauss()).collect();
            let mut out = vec![0.0; N];
            tnc[i].process(&input, &mut out);
            wire[i].extend(out);
        }
        blocks += 1;
        let t = blocks as f64 / 100.0;
        for i in 0..n {
            let k = tnc[i].keyed();
            if k && !was[i] {
                on[i] = t;
            }
            if !k && was[i] {
                sum[i] += t - on[i];
                let total: Vec<String> = sum.iter().enumerate().map(|(j, x)| format!("{} {x:.1}s", name(j))).collect();
                println!("{t:8.2} {} sent {:.2}s (total {}, overlap {clash:.1}s)", name(i), t - on[i], total.join(" "));
            }
            was[i] = k;
        }
        if was.iter().filter(|w| **w).count() > 1 {
            clash += 0.01;
        }
        if let Some(d) = Duration::from_millis(blocks * 10).checked_sub(t0.elapsed()) {
            std::thread::sleep(d);
        }
    }
}

fn main() {
    let a: Vec<String> = std::env::args().skip(1).collect();
    let noise: f64 = a[1].parse().unwrap();
    let port: u16 = a[2].parse().unwrap();
    let n: u64 = a.get(3).map_or(2, |x| x.parse().unwrap());
    let h = |bw, c: &str, s| {
        let mut x = xara_arq::hf::session::Config { seed: s, ..xara_arq::hf::session::Config::new(bw, c) };
        x.host_mut().registered = true;
        hf::Station::new(x, Options::default())
    };
    let f = |bw, c: &str, s| {
        let mut x = fm::Config { seed: s, ..fm::Config::new(bw, c) };
        x.host_mut().registered = true;
        sfm::Station::new(x, Options::default())
    };
    match a[0].as_str() {
        "hf-500" => run((0..n).map(|i| h(Bandwidth::Hz500, &format!("N{i}CALL"), 3 + 2 * i)).collect(), noise, port),
        "hf-2300" => run((0..n).map(|i| h(Bandwidth::Hz2300, &format!("N{i}CALL"), 3 + 2 * i)).collect(), noise, port),
        "fm-narrow" => run((0..n).map(|i| f(FmBandwidth::Narrow, &format!("N{i}CALL"), 3 + 2 * i)).collect(), noise, port),
        "fm-wide" => run((0..n).map(|i| f(FmBandwidth::Wide, &format!("N{i}CALL"), 3 + 2 * i)).collect(), noise, port),
        m => panic!("unknown mode {m}"),
    }
}
