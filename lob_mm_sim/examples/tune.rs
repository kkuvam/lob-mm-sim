use lobmm::flow::FlowConfig;
use lobmm::sim;

fn main() {
    for &(sigma, cancel_ms, offset) in &[
        (25.0f64, 3000.0f64, 25.0f64),  // current defaults
        (8.0, 1000.0, 40.0),
        (5.0, 1000.0, 50.0),
        (8.0, 500.0, 40.0),
        (3.0, 1000.0, 60.0),
        (5.0, 500.0, 80.0),
    ] {
        let cfg = FlowConfig {
            seed: 42,
            mid_sigma_ticks: sigma,
            cancel_mean_ms: cancel_ms,
            passive_offset_mean_ticks: offset,
            ..Default::default()
        };
        let r = sim::run(&cfg, 300_000, 1_000);
        println!("sigma={sigma:>4} cancel={cancel_ms:>6} offset={offset:>4} -> \
                  fills/s={:>6.1}  avg_spread={:.1}t  max_spread={}t  alive={}",
            r.flow.fills as f64 / 300.0,
            r.stats.avg_spread_ticks().unwrap_or(0.0),
            r.stats.spread_max_ticks,
            r.flow.passive_added - r.flow.cancelled);
    }
}
