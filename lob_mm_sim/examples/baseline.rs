//! Run the flow simulator for a few minutes of sim time and print summary
//! stats next to the BTCUSDT calibration targets.
//!
//! cargo run --release --example baseline

use lobmm::flow::FlowConfig;
use lobmm::sim;

fn main() {
    let cfg = FlowConfig::default();
    let duration_ms = 300_000; // 5 min sim time
    let report = sim::run(&cfg, duration_ms, 1_000);

    let usd = 0.01; // tick = $0.01
    let btc = 1e-8; // qty unit = 1e-8 BTC

    println!("=== BTCUSDT flow sim: {}s, seed {} ===", duration_ms / 1000, cfg.seed);
    println!("mid: {} -> {} ticks (${:.2} -> ${:.2})",
        cfg.mid0, report.final_mid,
        cfg.mid0 as f64 * usd, report.final_mid as f64 * usd);

    let s = &report.stats;
    println!("\n--- book ---");
    println!("samples: {}", s.samples);
    println!("avg spread: {:.1} ticks (${:.3})",
        s.avg_spread_ticks().unwrap_or(0.0),
        s.avg_spread_ticks().unwrap_or(0.0) * usd);
    println!("max spread: {} ticks", s.spread_max_ticks);
    println!("avg top bid qty: {:.4} BTC", s.bid_qty_sum as f64 / s.filled_samples.max(1) as f64 * btc);
    println!("avg top ask qty: {:.4} BTC", s.ask_qty_sum as f64 / s.filled_samples.max(1) as f64 * btc);
    println!("avg |microprice - mid|: {:.2} ticks",
        s.microprice_dev_sum_ticks as f64 / s.filled_samples.max(1) as f64);

    let f = &report.flow;
    println!("\n--- flow ---");
    println!("passive added: {}  cancelled: {}  (alive at end: {})",
        f.passive_added, f.cancelled, f.passive_added - f.cancelled);
    println!("aggressive: {}  (informed: {})", f.aggressive, f.informed_aggressive);
    println!("fills: {}  total qty: {:.3} BTC", f.fills, f.fill_qty as f64 * btc);
    println!("VWAP: ${:.2}", s.vwap().unwrap_or(0.0) * usd);

    println!("\n--- calibration targets (observed on Binance) ---");
    println!("trade rate:      sim {:.1}/s   vs observed 4-10/s",
        f.fills as f64 / (duration_ms as f64 / 1000.0));
    println!("spread:          sim {:.1} ticks vs observed 1 tick",
        s.avg_spread_ticks().unwrap_or(0.0));
}
