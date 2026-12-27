#include "config.h"

#include <cstdio>
#include <cstdlib>
#include <sstream>
#include <string>

namespace lobmm {

void print_usage(const char* prog) {
  std::fprintf(stderr,
      "Usage: %s --events <file.bin> [options]\n"
      "\n"
      "Required:\n"
      "  --events <path>            flat binary event file (prep_data.py output)\n"
      "\n"
      "Exchange / latency:\n"
      "  --order-latency-ns <ns>    strategy order/cancel latency (default 100000 = 100us)\n"
      "  --queue-mode <mode>        conservative | optimistic (default conservative)\n"
      "  --latency-sweep <csv>      comma-separated latency values in ns; runs the\n"
      "                             replay once per value (e.g. 10000,100000,1000000,10000000)\n"
      "\n"
      "Strategy:\n"
      "  --strategy <name>          symmetric | av (default symmetric)\n"
      "  --half-spread-ticks <n>    quote mid +/- n ticks (default 5); for av this is\n"
      "                             the base half-spread floor\n"
      "  --order-size-lots <n>      clip size in lots (default 1000)\n"
      "  --max-inventory-lots <n>   hard inventory cap, absolute value (default 50000)\n"
      "  --fee-bps <n>              maker fee in bps; negative = rebate (default 0)\n"
      "\n"
      "Avellaneda-Stoikov (--strategy av | tox-as):\n"
      "  --as-gamma <f>             risk aversion (default 0.001)\n"
      "  --as-horizon-s <f>         terminal time from first event, seconds (default 60)\n"
      "  --as-sigma-fallback <usd>  USD/sqrt(s) volatility before warm-up (default 5)\n"
      "  --as-sigma-interval-ms <n> mid sampling interval for sigma (default 1000)\n"
      "  --as-sigma-window <n>      trailing diffs kept for variance (default 60)\n"
      "\n"
      "ToxicityAwareAS (--strategy tox-as):\n"
      "  --tox-obi-alpha <f>        fair-value shift per unit OBI (default 0.5)\n"
      "  --tox-obi-levels <n>       depth levels for OBI (default 5)\n"
      "  --tox-tfi-window-ms <n>    rolling trade-flow window, ms (default 5000)\n"
      "  --tox-spread-scale <f>     half-spread *= (1 + scale*|TFI|) (default 1.0)\n"
      "  --tox-tfi-pull <f>         |TFI| threshold for one-sided pull (default 0.5)\n"
      "\n"
      "Scale / output:\n"
      "  --tick-size <usd>          USD per price tick (default 0.01)\n"
      "  --lot-size <btc>           BTC per lot (default 1e-6)\n"
      "  --out-dir <path>           output directory (default out)\n",
      prog);
}

namespace {
bool need_value(int argc, char** argv, int& i, const char* name, std::string& value,
                std::string& error) {
  if (i + 1 >= argc) {
    error = std::string(name) + " requires a value";
    return false;
  }
  value = argv[++i];
  return true;
}
}  // namespace

bool parse_cli(int argc, char** argv, CliConfig& out, std::string& error) {
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    std::string value;
    if (arg == "--events") {
      if (!need_value(argc, argv, i, "--events", value, error)) return false;
      out.events_path = value;
    } else if (arg == "--order-latency-ns") {
      if (!need_value(argc, argv, i, "--order-latency-ns", value, error)) return false;
      out.order_latency_ns = std::atoll(value.c_str());
    } else if (arg == "--queue-mode") {
      if (!need_value(argc, argv, i, "--queue-mode", value, error)) return false;
      out.queue_mode = value;
      if (out.queue_mode != "conservative" && out.queue_mode != "optimistic") {
        error = "--queue-mode must be conservative or optimistic";
        return false;
      }
    } else if (arg == "--strategy") {
      if (!need_value(argc, argv, i, "--strategy", value, error)) return false;
      out.strategy = value;
      if (out.strategy != "symmetric" && out.strategy != "av" &&
          out.strategy != "tox-as") {
        error = "--strategy must be symmetric, av, or tox-as";
        return false;
      }
    } else if (arg == "--as-gamma") {
      if (!need_value(argc, argv, i, "--as-gamma", value, error)) return false;
      out.as_gamma = std::atof(value.c_str());
    } else if (arg == "--as-horizon-s") {
      if (!need_value(argc, argv, i, "--as-horizon-s", value, error)) return false;
      out.as_horizon_s = std::atof(value.c_str());
    } else if (arg == "--as-sigma-fallback") {
      if (!need_value(argc, argv, i, "--as-sigma-fallback", value, error)) return false;
      out.as_sigma_fallback = std::atof(value.c_str());
    } else if (arg == "--as-sigma-interval-ms") {
      if (!need_value(argc, argv, i, "--as-sigma-interval-ms", value, error)) return false;
      out.as_sigma_interval_ms = std::atoll(value.c_str());
    } else if (arg == "--as-sigma-window") {
      if (!need_value(argc, argv, i, "--as-sigma-window", value, error)) return false;
      out.as_sigma_window = std::atoll(value.c_str());
    } else if (arg == "--tox-obi-alpha") {
      if (!need_value(argc, argv, i, "--tox-obi-alpha", value, error)) return false;
      out.tox_obi_alpha = std::atof(value.c_str());
    } else if (arg == "--tox-obi-levels") {
      if (!need_value(argc, argv, i, "--tox-obi-levels", value, error)) return false;
      out.tox_obi_levels = std::atoll(value.c_str());
    } else if (arg == "--tox-tfi-window-ms") {
      if (!need_value(argc, argv, i, "--tox-tfi-window-ms", value, error)) return false;
      out.tox_tfi_window_ms = std::atoll(value.c_str());
    } else if (arg == "--tox-spread-scale") {
      if (!need_value(argc, argv, i, "--tox-spread-scale", value, error)) return false;
      out.tox_spread_scale = std::atof(value.c_str());
    } else if (arg == "--tox-tfi-pull") {
      if (!need_value(argc, argv, i, "--tox-tfi-pull", value, error)) return false;
      out.tox_tfi_pull = std::atof(value.c_str());
    } else if (arg == "--half-spread-ticks") {
      if (!need_value(argc, argv, i, "--half-spread-ticks", value, error)) return false;
      out.half_spread_ticks = std::atoll(value.c_str());
    } else if (arg == "--order-size-lots") {
      if (!need_value(argc, argv, i, "--order-size-lots", value, error)) return false;
      out.order_size_lots = std::atoll(value.c_str());
    } else if (arg == "--max-inventory-lots") {
      if (!need_value(argc, argv, i, "--max-inventory-lots", value, error)) return false;
      out.max_inventory_lots = std::atoll(value.c_str());
    } else if (arg == "--fee-bps") {
      if (!need_value(argc, argv, i, "--fee-bps", value, error)) return false;
      out.fee_bps = std::atoll(value.c_str());
    } else if (arg == "--tick-size") {
      if (!need_value(argc, argv, i, "--tick-size", value, error)) return false;
      out.tick_size = std::atof(value.c_str());
    } else if (arg == "--lot-size") {
      if (!need_value(argc, argv, i, "--lot-size", value, error)) return false;
      out.lot_size = std::atof(value.c_str());
    } else if (arg == "--out-dir") {
      if (!need_value(argc, argv, i, "--out-dir", value, error)) return false;
      out.out_dir = value;
    } else if (arg == "--latency-sweep") {
      if (!need_value(argc, argv, i, "--latency-sweep", value, error)) return false;
      std::stringstream ss(value);
      std::string token;
      while (std::getline(ss, token, ',')) {
        if (!token.empty()) {
          out.latency_sweep_ns.push_back(std::atoll(token.c_str()));
        }
      }
      if (out.latency_sweep_ns.empty()) {
        error = "--latency-sweep needs comma-separated integers";
        return false;
      }
    } else if (arg == "--help" || arg == "-h") {
      print_usage(argv[0]);
      std::exit(0);
    } else {
      error = "unknown argument: " + arg;
      return false;
    }
  }

  if (out.events_path.empty()) {
    error = "--events is required";
    return false;
  }
  return true;
}

}  // namespace lobmm
