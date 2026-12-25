"""
Pipeline Orchestrator for Full-Market Clustered Insider Buying Backtest Engine.

Dynamically discovers market-wide candidate tickers and executes multi-threaded backtests.

Features added over the previous version:
  - CLI arguments: --start / --end date window, --workers thread count, and
    --split DATE for walk-forward evaluation. The strategy hyperparameters in
    config.py were swept in-sample on this exact window; --split re-evaluates
    the trades on a train window before the split and an out-of-sample window
    after it, so in-sample tuning can be sanity-checked against OOS data
    without refitting anything.
  - Per-ticker signal checkpointing under data/signals_cache/<config+range>/:
    completed tickers are persisted as Parquet and skipped on reruns, so a
    crash near the end of a 4k-ticker run no longer discards the whole job.
    The cache key hashes the full StrategyConfig, so parameter changes
    automatically invalidate stale checkpoints.
  - Per-ticker frames are trimmed to rows from the first signal onward
    (trades can never start before a signal), cutting concat memory.
  - Insider data is fetched with config.INSIDER_LOOKBACK_YEARS of extra
    history for classification baselines (see data_client.load_dataset).
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

# NOTE: the former pd.set_option("future.no_silent_downcasting", True) was
# removed: pandas 3 made no-silent-downcasting the default behavior, and the
# option is deprecated there (emits Pandas4Warning). Verified on 2021-2026
# full-market run: trade-level results bit-identical with and without it.

from backtester import EventBacktester
from config import StrategyConfig, DATA_DIR
from data_client import MassiveDataClient
from portfolio_simulator import PortfolioSimulator
from signal_engine import VectorizedSignalEngine
from universe_scanner import DynamicUniverseScanner


def _signals_cache_dir(config: StrategyConfig, start_date: str, end_date: str) -> Path:
    """Checkpoint dir keyed by the full strategy config + date range, so
    hyperparameter changes never reuse stale per-ticker signal frames."""
    config_tag = hashlib.sha1(repr(config).encode()).hexdigest()[:12]
    cache_dir = DATA_DIR / "signals_cache" / f"{config_tag}_{start_date}_{end_date}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def process_single_ticker(
    ticker: str,
    client: MassiveDataClient,
    engine: VectorizedSignalEngine,
    start_date: str,
    end_date: str,
    config: StrategyConfig,
    insider_lookback_start: str,
    signals_cache_dir: Path,
) -> pd.DataFrame:
    """Worker function executed concurrently per candidate ticker.

    Results are checkpointed to signals_cache_dir; reruns skip completed
    tickers. Fetch failures (MassiveAPIError etc.) are NOT checkpointed --
    only successful signal frames are persisted -- so transient API problems
    are retried on the next run.
    """
    cache_file = signals_cache_dir / f"{ticker}.parquet"
    try:
        if config.EXCLUDE_DERIVATIVE_TICKERS and "." in ticker:
            return pd.DataFrame()

        if cache_file.exists():
            return pd.read_parquet(cache_file)

        price_df, insider_df, fund_df, short_interest_df = client.load_dataset(
            ticker,
            start_date=start_date,
            end_date=end_date,
            insider_lookback_start=insider_lookback_start,
        )

        if price_df.empty or len(price_df) < config.MIN_HISTORY_DAYS:
            return pd.DataFrame()

        # Per-ticker price-file sanity gate: whole-file corruption exists in the
        # raw caches (e.g. TRNR 2023 cached with ~$13M closes / sub-1-share
        # volumes). Such files poison signals and liquidity filters alike.
        if (
            price_df["close"].median() > config.MAX_MEDIAN_CLOSE
            or price_df["volume"].median() < config.MIN_MEDIAN_VOLUME
        ):
            print(
                f"  [Warning] {ticker}: skipped -- implausible price file "
                f"(median close {price_df['close'].median():.2f}, "
                f"median volume {price_df['volume'].median():.2f})"
            )
            return pd.DataFrame()

        signal_df = engine.generate_signals(price_df, insider_df, fund_df, short_interest_df)
        signal_df["ticker"] = ticker

        # Trim rows before the first signal: entries only start on signal days,
        # so earlier rows can never be consumed by the backtester. Rolling
        # features were already computed over full history before trimming.
        signal_mask = signal_df["signal_valid"]
        if signal_mask.any():
            first_signal_date = signal_df.loc[signal_mask, "date"].min()
            signal_df = signal_df[signal_df["date"] >= first_signal_date]
        else:
            signal_df = signal_df.iloc[0:0]

        signal_df.to_parquet(cache_file, index=False)
        return signal_df

    except Exception as exc:
        print(f"  [Warning] {ticker}: skipped due to {type(exc).__name__}: {exc}")
        return pd.DataFrame()


def _build_portfolio_curve(bt_window: pd.DataFrame, config: StrategyConfig) -> pd.DataFrame:
    portfolio = PortfolioSimulator(
        initial_capital=config.INITIAL_CAPITAL, position_size_pct=config.POSITION_SIZE_PCT
    )
    if config.SIZING_MODE == "house_money":
        return portfolio.simulate_dynamic(
            bt_window, mode="house_money", aggressive_pct=config.HOUSE_MONEY_AGGRESSIVE_PCT
        )
    if config.SIZING_MODE == "compound":
        return portfolio.simulate_dynamic(bt_window, mode="compound")
    return portfolio.simulate(bt_window)


def main():
    parser = argparse.ArgumentParser(
        description="Clustered insider buying: market scan -> signals -> backtest sweep"
    )
    parser.add_argument("--start", default="2021-01-01", help="Backtest window start (YYYY-MM-DD)")
    parser.add_argument("--end", default="2026-01-01", help="Backtest window end (YYYY-MM-DD)")
    parser.add_argument(
        "--split",
        default=None,
        metavar="YYYY-MM-DD",
        help="Walk-forward split: additionally report train [< split] and "
        "out-of-sample [split, end] windows separately (no refitting)",
    )
    parser.add_argument("--workers", type=int, default=20, help="Concurrent ticker workers")
    args = parser.parse_args()

    start_date, end_date = args.start, args.end

    config = StrategyConfig()
    client = MassiveDataClient()
    scanner = DynamicUniverseScanner(client=client, config=config)
    engine = VectorizedSignalEngine(config=config)

    insider_lookback_start = (
        pd.Timestamp(start_date) - pd.DateOffset(years=config.INSIDER_LOOKBACK_YEARS)
    ).strftime("%Y-%m-%d")

    # 1. Dynamically scan global market for all candidate tickers
    universe = scanner.discover_insider_candidate_tickers(
        start_date=start_date, end_date=end_date, min_purchases=config.MIN_DISTINCT_INSIDERS
    )

    if not universe:
        print("No market candidates identified.")
        return

    print(f"\n=== Executing Accelerated Engine across {len(universe)} Dynamic Tickers ===")

    all_signals = []
    signals_cache_dir = _signals_cache_dir(config, start_date, end_date)
    print(f"Signal checkpoints: {signals_cache_dir}")

    # 2. Multithreaded parallel signal generation across full market universe
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {
            executor.submit(
                process_single_ticker,
                ticker,
                client,
                engine,
                start_date,
                end_date,
                config,
                insider_lookback_start,
                signals_cache_dir,
            ): ticker
            for ticker in universe
        }

        completed_count = 0
        total_tickers = len(universe)

        for future in as_completed(futures):
            completed_count += 1
            ticker = futures[future]
            df_result = future.result()

            if not df_result.empty and df_result["signal_valid"].sum() > 0:
                valid_signals = int(df_result["signal_valid"].sum())
                print(f"  [{completed_count}/{total_tickers}] {ticker}: Triggered {valid_signals} signals")
                all_signals.append(df_result)

    if not all_signals:
        print("No valid strategy signals generated across the entire candidate universe.")
        return

    combined_signals_df = pd.concat(all_signals, ignore_index=True)

    # 3. Parameter Sweep Across Holding Periods (30, 60, 90 Days), optionally
    #    split into train / out-of-sample evaluation windows.
    windows = [("full", None, None)]
    if args.split:
        windows = [("train", start_date, args.split), ("oos", args.split, end_date)]

    results = []
    all_trade_logs = []

    print("\nExecuting Vectorized Full-Market Simulations...")

    for N in config.HOLDING_PERIODS:
        backtester = EventBacktester(
            holding_period_days=N,
            stop_loss_pct=config.STOP_LOSS_PCT,
            take_profit_pct=config.TAKE_PROFIT_PCT,
            trailing_stop=config.TRAILING_STOP,
            transaction_cost_pct=config.TRANSACTION_COST_PCT,
            trail_activation_pct=config.TRAIL_ACTIVATION_PCT,
            trail_pct=config.TRAIL_PCT,
        )
        bt_df = backtester.execute_trades(combined_signals_df)

        for label, w_start, w_end in windows:
            if w_start is None:
                window_df = bt_df
            else:
                entry_mask = bt_df["entry_trade"] & (
                    (bt_df["date"] >= pd.Timestamp(w_start)) & (bt_df["date"] < pd.Timestamp(w_end))
                )
                window_df = bt_df[entry_mask]

            metrics = backtester.compute_performance(
                window_df, max_return_threshold=config.MAX_TRADE_RETURN_CAP
            )

            equity_curve = _build_portfolio_curve(window_df, config)
            portfolio_metrics = PortfolioSimulator(
                initial_capital=config.INITIAL_CAPITAL,
                position_size_pct=config.POSITION_SIZE_PCT,
            ).compute_performance(equity_curve)
            metrics.update(portfolio_metrics)
            metrics["window"] = label
            results.append(metrics)

        executed_trades = bt_df[bt_df["entry_trade"]].copy()
        executed_trades["holding_period"] = N
        all_trade_logs.append(executed_trades)

    # Export trade execution logs to Parquet for inspection
    if all_trade_logs:
        full_trade_log = pd.concat(all_trade_logs, ignore_index=True)
        export_path = DATA_DIR / "market_trade_results.parquet"
        full_trade_log.to_parquet(export_path, index=False)
        print(f"\nExported {len(full_trade_log)} executed trade records to {export_path}")

    summary_df = pd.DataFrame(results)
    print("\n=== Full-Market Strategy Performance Summary ===")
    print(
        summary_df[
            [
                "window",
                "holding_period",
                "total_trades",
                "win_rate",
                "mean_return",
                "mean_holding_days",
                "sharpe_ratio",
                "weighted_mean_return",
                "weighted_sharpe_ratio",
                "max_loss",
                "max_gain",
                "final_equity",
                "total_return_pct",
                "portfolio_sharpe",
                "max_drawdown_pct",
            ]
        ].to_string(index=False)
    )


if __name__ == "__main__":
    main()
