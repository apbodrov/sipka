use anyhow::{Context, Result};
use clap::Parser;
use prometheus::{Encoder, IntCounter, IntGauge, Opts, Registry, TextEncoder};
use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use serde::Serialize;
use std::net::SocketAddr;
// use std::time::Duration;
use tokio::net::UdpSocket;
// use tokio::sync::mpsc;
use tokio::time::interval;
use std::fs;
use std::path::Path;
use tracing::info;

#[derive(Parser, Debug, Clone)]
struct Args {
    /// UDP bind address, e.g. 0.0.0.0:9000
    #[arg(long, default_value = "0.0.0.0:9000")]
    bind: String,

    /// Prometheus metrics bind address
    #[arg(long, default_value = "0.0.0.0:9092")]
    metrics: String,

    /// Forward received UDP datagrams to this addr (e.g. 127.0.0.1:9124)
    #[arg(long, default_value = "127.0.0.1:9124")]
    forward: String,

    /// Optional key (hex) for XSalsa20-Poly1305
    #[arg(long, default_value = "")]
    key_hex: String,
}

#[repr(C, packed)]
#[derive(Debug, Clone, Copy)]
struct HeaderRaw {
    magic: u32,
    version: u16,
    header_len: u16,
    device_id: u32,
    stream_id: u8,
    flags: u8,
    seq: u32,
    ts_ms: u32,
    chan_mask: u8,
    reserved: u8,
}

#[derive(Debug, Serialize)]
struct Heartbeat<'a> {
    src: &'a str,
    device_id: u32,
    stream_id: u8,
    seq: u32,
    ts_ms: u32,
    flags: u8,
}

const MAGIC: u32 = 0xA11D5EED;

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter("info")
        .compact()
        .init();

    let args = Args::parse();

    let sock = UdpSocket::bind(&args.bind)
        .await
        .with_context(|| format!("bind {}", &args.bind))?;
    info!("listening on {}", sock.local_addr()?);

    // Forwarding socket and destination
    let fwd_sock = UdpSocket::bind("0.0.0.0:0").await?;
    let fwd_addr: SocketAddr = args.forward.parse().context("parse forward addr")?;

    // Channel retained if we later need async processing of heartbeats
    // let (hb_tx, hb_rx) = mpsc::channel::<Heartbeat<'static>>(64);

    // Metrics registry
    let registry = Registry::new();
    let pkt_counter = IntCounter::with_opts(Opts::new("sipka_packets", "Total packets"))?;
    let err_counter = IntCounter::with_opts(Opts::new("sipka_errors", "Errors"))?;
    let loss_gauge = IntGauge::with_opts(Opts::new("sipka_loss", "Estimated loss"))?;
    registry.register(Box::new(pkt_counter.clone()))?;
    registry.register(Box::new(err_counter.clone()))?;
    registry.register(Box::new(loss_gauge.clone()))?;

    // Metrics server
    let metrics_addr = args.metrics.clone();
    let logs: Arc<Mutex<VecDeque<String>>> = Arc::new(Mutex::new(VecDeque::with_capacity(2000)));
    let logs_http = logs.clone();
    tokio::spawn(async move {
        use hyper::{Body, Request, Response, Server};
        use hyper::service::{make_service_fn, service_fn};
        let make_svc = make_service_fn(move |_conn| {
            let registry = registry.clone();
            let logs = logs_http.clone();
            async move {
                Ok::<_, hyper::Error>(service_fn(move |req: Request<Body>| {
                    let registry = registry.clone();
                    let logs = logs.clone();
                    async move {
                        if req.uri().path() == "/logs" {
                            let mut out = String::new();
                            if let Ok(guard) = logs.lock() {
                                for line in guard.iter() { out.push_str(line); out.push('\n'); }
                            }
                            return Ok::<_, hyper::Error>(Response::new(Body::from(out)));
                        }
                        let encoder = TextEncoder::new();
                        let metric_families = registry.gather();
                        let mut buffer = Vec::new();
                        encoder.encode(&metric_families, &mut buffer).unwrap();
                        Ok::<_, hyper::Error>(Response::new(Body::from(buffer)))
                    }
                }))
            }
        });
        let addr: SocketAddr = metrics_addr.parse().unwrap();
        let _ = Server::bind(&addr).serve(make_svc).await;
    });

    // 10-second rolling WAV writer (16kHz mono 16-bit) for left/right, update once per second.
    // If device sends 32-bit slot with 16-bit data (every other sample valid), we can downpack here later if needed.
    let ring_left: Arc<Mutex<VecDeque<Vec<u8>>>> = Arc::new(Mutex::new(VecDeque::with_capacity(600)));
    let ring_right: Arc<Mutex<VecDeque<Vec<u8>>>> = Arc::new(Mutex::new(VecDeque::with_capacity(600)));
    let left_for_writer = ring_left.clone();
    let right_for_writer = ring_right.clone();
    tokio::spawn(async move {
        let mut tick = interval(std::time::Duration::from_secs(1));
        loop {
            tick.tick().await;
            let mut pcm_l = Vec::new();
            if let Ok(ring) = left_for_writer.lock() { for frame in ring.iter() { pcm_l.extend_from_slice(frame); } }
            let mut pcm_r = Vec::new();
            if let Ok(ring) = right_for_writer.lock() { for frame in ring.iter() { pcm_r.extend_from_slice(frame); } }
            // Ensure runtime dir
            let out_dir = "/root/sipka/runtime";
            let _ = fs::create_dir_all(out_dir);
            let _ = write_wav_mono16k(&format!("{}/last10s_left.wav", out_dir), &pcm_l);
            let _ = write_wav_mono16k(&format!("{}/last10s_right.wav", out_dir), &pcm_r);
        }
    });

    let mut buf = vec![0u8; 2048];
    let mut last_seq: Option<u32> = None;

    loop {
        let (len, peer) = sock.recv_from(&mut buf).await?;
        pkt_counter.inc();
        if len < std::mem::size_of::<HeaderRaw>() {
            err_counter.inc();
            continue;
        }
        let rdr = &buf[..len];
        let magic = u32::from_le_bytes(rdr[0..4].try_into().unwrap());
        if magic != MAGIC {
            err_counter.inc();
            continue;
        }
        let _version = u16::from_le_bytes(rdr[4..6].try_into().unwrap());
        let header_len = u16::from_le_bytes(rdr[6..8].try_into().unwrap()) as usize;
        let device_id = u32::from_le_bytes(rdr[8..12].try_into().unwrap());
        let stream_id = rdr[12];
        let flags = rdr[13];
        let seq = u32::from_le_bytes(rdr[14..18].try_into().unwrap());
        let ts_ms = u32::from_le_bytes(rdr[18..22].try_into().unwrap());
        let _chan_mask = rdr[22];
        let _reserved = rdr[23];

        if header_len > len { err_counter.inc(); continue; }
        let payload = &rdr[header_len..len];

        // simple loss estimation
        if let Some(prev) = last_seq { if seq > prev + 1 { loss_gauge.set((seq - prev - 1) as i64); } }
        last_seq = Some(seq);

        let is_heartbeat = (flags & 0b0000_0100) != 0 || (flags & 0b0000_1000) != 0; // HEARTBEAT or STATS
        if is_heartbeat {
            // If STATS and payload present, treat as log line
            if (flags & 0b0000_1000) != 0 && header_len < len {
                if let Ok(s) = std::str::from_utf8(&rdr[header_len..len]) {
                    let line = s.trim();
                    if let Ok(mut lg) = logs.lock() {
                        if lg.len() == lg.capacity() { lg.pop_front(); }
                        lg.push_back(format!("{} d={} s={} {}", chrono::Local::now().format("%F %T"), device_id, stream_id, line));
                    }
                    // Also print audio RMS to standard logs if provided
                    if line.starts_with("rms") {
                        info!(device_id = device_id, stream_id = stream_id, %line, "audio");
                    }
                }
            }
            let hb = Heartbeat {
                src: Box::leak(peer.to_string().into_boxed_str()),
                device_id,
                stream_id,
                seq,
                ts_ms,
                flags,
            };
            let _ = hb; // suppress unused for now
            info!(
                device_id = device_id,
                stream_id = stream_id,
                seq = seq,
                ts_ms = ts_ms,
                flags = flags,
                "heartbeat/stats"
            );
            continue;
        }

        // Forward raw datagram to whispd UDP ingest
        let _ = fwd_sock.send_to(&buf[..len], fwd_addr).await;

        // Accumulate payload frames into 10s rings (640 bytes per 20ms @16k mono)
        if header_len <= len && len - header_len == 640 {
            let chan_mask = rdr[22];
            if (chan_mask & 0x01) != 0 { if let Ok(mut rl) = ring_left.lock() { if rl.len() >= 500 { rl.pop_front(); } rl.push_back(payload.to_vec()); } }
            if (chan_mask & 0x02) != 0 { if let Ok(mut rr) = ring_right.lock() { if rr.len() >= 500 { rr.pop_front(); } rr.push_back(payload.to_vec()); } }
        }
    }
}

fn write_wav_mono16k(path: &str, pcm: &[u8]) -> std::io::Result<()> {
    // WAV header for PCM 16-bit mono 16kHz
    let channels: u16 = 1;
    let sample_rate: u32 = 16_000;
    let bits_per_sample: u16 = 16;
    let byte_rate: u32 = sample_rate * channels as u32 * (bits_per_sample as u32 / 8);
    let block_align: u16 = channels * (bits_per_sample / 8);
    let data_len: u32 = pcm.len() as u32;
    let riff_chunk_size: u32 = 36 + data_len;

    let mut header = Vec::with_capacity(44);
    header.extend_from_slice(b"RIFF");
    header.extend_from_slice(&riff_chunk_size.to_le_bytes());
    header.extend_from_slice(b"WAVE");
    header.extend_from_slice(b"fmt ");
    header.extend_from_slice(&16u32.to_le_bytes()); // Subchunk1Size for PCM
    header.extend_from_slice(&1u16.to_le_bytes()); // AudioFormat PCM
    header.extend_from_slice(&channels.to_le_bytes());
    header.extend_from_slice(&sample_rate.to_le_bytes());
    header.extend_from_slice(&byte_rate.to_le_bytes());
    header.extend_from_slice(&block_align.to_le_bytes());
    header.extend_from_slice(&bits_per_sample.to_le_bytes());
    header.extend_from_slice(b"data");
    header.extend_from_slice(&data_len.to_le_bytes());

    let tmp = format!("{}.tmp", path);
    let mut out = header;
    out.extend_from_slice(pcm);
    fs::write(&tmp, &out)?;
    fs::rename(&tmp, path)?;
    Ok(())
}
