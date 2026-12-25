"""
Vectorized Signal Engine with Cluster Dollar Volume Filtering.

Tier-1 refinements to the core clustered-insider-buying signal:
  - Opportunistic vs. routine insider classification (Cohen/Malloy/Pomorski):
    an insider is "routine" for a calendar month if they've bought in that
    same month in >= ROUTINE_MIN_YEARS distinct years; routine buys carry no
    signal and are dropped before clustering. Month/year are taken from
    transaction_date when available (the economic event), falling back to
    filing_date. This also proxies for excluding Rule 10b5-1 scheduled-plan
    trades, since no plan-type flag exists in the local dataset.
  - The insider dataset is fetched with an extended lookback
    (config.INSIDER_LOOKBACK_YEARS) so the routine-buy baseline and the
    conviction norm have real history to discriminate against. Classification
    uses the full history; only buys whose filing_date falls inside the
    backtest window may generate signals.

Tier-2 refinement applied:
  - Self-relative conviction sizing (proxy for size-relative-to-comp/net-worth,
    which needs compensation data this dataset doesn't have): a buy only
    counts toward the cluster if its dollar value is >= CONVICTION_SIZE_MULTIPLIER
    times that same insider's own historical average buy at this ticker. An
    insider buying far more than their own norm is a stronger conviction
    signal than an arbitrary flat dollar threshold. Insiders with no prior
    purchase history (nothing to compare against) pass by default.

Tier-2 refinement applied:
  - Short-interest overlap: a signal only counts if the stock's most recent
    FINRA short-interest reading (days-to-cover) at signal time is >=
    MIN_DAYS_TO_COVER. Insider buying against a crowded short is a stronger
    contrarian signal than insider buying alone.

Tier-2 refinement applied:
  - Conviction-weighted position sizing: each signal day carries a
    "position_weight" column, the average conviction_ratio (buy value /
    insider's own prior average buy, capped at 5.0) across that day's
    qualifying buys. Days with no insider buy default to a neutral weight
    of 1.0. Not consumed by the backtester's core P&L yet, only surfaced
    for weighted performance metrics.

Cluster counting (fixed):
  - rolling_insider_cluster is the true count of DISTINCT insiders with at
    least one qualifying buy inside the trailing CLUSTER_WINDOW_DAYS. The
    previous implementation summed per-day unique-buyer counts, which
    double-counted any insider who bought on more than one day in the window
    (e.g. a single buyer could fire MIN_DISTINCT_INSIDERS=3 on their own).
    Implementation: pivot buys to an insiders x trading-days 0/1 frame,
    rolling-max over the window, sum across insiders per day.

Liquidity / micro-cap filter applied:
  - No historical market-cap data is available (see below), so a price floor
    (MIN_PRICE) and a 20-day average dollar volume floor (MIN_DOLLAR_VOLUME)
    proxy the small-cap/illiquid tilt using data already in hand.

Tier-2 NOT implemented: earnings-proximity timing has no supporting data,
since the account's Massive plan lacks the Benzinga earnings entitlement.
Not implemented:
  - True market-cap-based small-cap tilt — every local raw_fundamentals/*.parquet
    file has the right schema but 0 rows (confirmed across all 4,489 files),
    so a market_cap-based filter is a permanent no-op against this dataset.
    Proxied instead via price and dollar volume (see above).
  - Role-weighted conviction (CEO/CFO vs. director) — the local insider
    dataset has no officer/director/title field to weight by.

Removed: the old SMA-50 technical trend filter and debt-to-equity filter
(neither was part of the Tier-1 set). Rolling dollar-volume mechanic is
unchanged; the distinct-insider mechanic above replaces the old rolling sum.
"""
from __future__ import annotations
import pandas as pd
from config import StrategyConfig


class VectorizedSignalEngine:
    def __init__(self, config: StrategyConfig = StrategyConfig()):
        self.config = config

    def _flag_opportunistic(self, insider: pd.DataFrame) -> pd.DataFrame:
        """Marks each purchase opportunistic (unscheduled) vs. routine.

        Vectorized via a merge against the routine (insider, month) keys --
        the previous MultiIndex.isin(set-of-tuples) was a slow path.
        """
        df = insider.copy()
        date_col = "transaction_date"
        if date_col not in df.columns or df[date_col].isna().all():
            date_col = "filing_date"
        df["_date"] = df[date_col]
        df["_year"] = df["_date"].dt.year
        df["_month"] = df["_date"].dt.month

        year_counts = df.groupby(["insider_id", "_month"])["_year"].nunique()
        routine = (
            year_counts[year_counts >= self.config.ROUTINE_MIN_YEARS]
            .reset_index()[["insider_id", "_month"]]
        )
        df = df.merge(routine.assign(_routine=True), on=["insider_id", "_month"], how="left")
        df["is_opportunistic"] = df["_routine"].isna()
        return df.drop(columns=["_year", "_month", "_date", "_routine"])

    def _flag_high_conviction(self, insider: pd.DataFrame) -> pd.DataFrame:
        """Marks each purchase high-conviction if it dwarfs the insider's own norm.

        Compares each buy's dollar value to that insider's own prior average
        buy value at this ticker (prior values only, excluding the current
        trade, so no lookahead). Vectorized with cumsum/cumcount instead of a
        per-group expanding-mean lambda. Insiders with no prior purchase pass
        by default since there's no baseline to compare against.
        """
        df = insider.sort_values(["insider_id", "filing_date"]).reset_index(drop=True)
        grouped = df.groupby("insider_id")["value"]
        prior_sum = grouped.cumsum() - df["value"]
        prior_count = grouped.cumcount()
        # prior_count == 0 -> no history -> NaN baseline
        prior_avg = prior_sum / prior_count.where(prior_count > 0)

        df["is_high_conviction"] = (
            prior_avg.isna()
            | (df["value"] >= self.config.CONVICTION_SIZE_MULTIPLIER * prior_avg)
        )
        # Conviction ratio: how many multiples of the insider's own norm this buy is.
        # No prior history means no baseline, so it gets the neutral weight of 1.0.
        # Capped at 5.0 so one outlier buy can't dominate the day's position weight.
        df["conviction_ratio"] = (df["value"] / prior_avg).clip(upper=5.0).fillna(1.0)
        return df

    def _flag_liquidity(self, df: pd.DataFrame) -> pd.DataFrame:
        """Excludes penny stocks and illiquid names using price and dollar volume.

        No historical market-cap data is available (see module docstring), so
        this proxies a small-cap/illiquid tilt using data already in hand: a
        minimum price and a 20-day average dollar volume floor.
        """
        df["avg_dollar_volume_20d"] = (
            (df["close"] * df["volume"]).rolling(window=20, min_periods=1).mean()
        )
        df["pass_liquidity"] = (
            (df["close"] >= self.config.MIN_PRICE)
            & (df["avg_dollar_volume_20d"] >= self.config.MIN_DOLLAR_VOLUME)
        )
        if self.config.MAX_DOLLAR_VOLUME is not None:
            df["pass_liquidity"] &= df["avg_dollar_volume_20d"] <= self.config.MAX_DOLLAR_VOLUME
        return df

    def _flag_short_interest_overlap(self, df: pd.DataFrame, short_interest_df: pd.DataFrame) -> pd.DataFrame:
        """Attaches each day's most recent known days-to-cover reading.

        FINRA short interest is reported bi-weekly, so this carries the last
        known settlement_date reading forward to every trading day, avoiding
        lookahead by only looking backward in time (direction="backward").
        """
        if short_interest_df.empty:
            df["days_to_cover"] = pd.NA
            df["pass_short_interest"] = True
            return df

        short_interest = short_interest_df.copy()
        short_interest["settlement_date"] = pd.to_datetime(
            short_interest["settlement_date"]
        ).dt.tz_localize(None)
        short_interest = short_interest.sort_values("settlement_date")

        df = pd.merge_asof(
            df.sort_values("date"),
            short_interest[["settlement_date", "days_to_cover"]],
            left_on="date",
            right_on="settlement_date",
            direction="backward",
        ).drop(columns=["settlement_date"])

        df["pass_short_interest"] = (
            df["days_to_cover"].isna() | (df["days_to_cover"] >= self.config.MIN_DAYS_TO_COVER)
        )
        return df

    def generate_signals(
        self,
        price_df: pd.DataFrame,
        insider_df: pd.DataFrame,
        fund_df: pd.DataFrame,
        short_interest_df: pd.DataFrame,
    ) -> pd.DataFrame:
        df = price_df.copy()
        df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None)
        df = df.sort_values("date").reset_index(drop=True)

        # 1. Insider Buying Aggregation (Opportunistic Unique CIKs + Combined $ Volume)
        insider = insider_df.copy()
        if not insider.empty:
            insider["filing_date"] = pd.to_datetime(insider["filing_date"]).dt.tz_localize(None)
            if "transaction_date" in insider.columns:
                insider["transaction_date"] = pd.to_datetime(
                    insider["transaction_date"], errors="coerce"
                ).dt.tz_localize(None)

            if "transaction_code" in insider.columns:
                insider = insider[insider["transaction_code"] == "P"].copy()

            if "value" not in insider.columns or insider["value"].isna().all():
                insider["value"] = insider["shares"] * insider["price"]
            else:
                insider["value"] = insider["value"].fillna(insider["shares"] * insider["price"])

            # Data hygiene (see config.Data Hygiene):
            # 1. Dedupe identical filings -- some feed responses repeat the same
            #    (insider, date, shares, price) row, which would double-count the
            #    buy toward both the cluster dollar volume and conviction stats.
            # 2. Drop transactions with implausible dollar value (feed errors like
            #    a $21.5M/share "price") or unusable value (NaN after fill).
            insider = insider.drop_duplicates(
                subset=["insider_id", "filing_date", "transaction_date", "shares", "price"]
            )
            insider = insider[
                insider["value"].notna() & (insider["value"] <= self.config.MAX_INSIDER_TXN_VALUE)
            ].copy()

            # Tier-1: drop routine/scheduled insiders before clustering
            insider = self._flag_opportunistic(insider)
            insider = insider[insider["is_opportunistic"]].copy()

            # Tier-2: drop buys that aren't large relative to the insider's own norm
            insider = self._flag_high_conviction(insider)
            insider = insider[insider["is_high_conviction"]].copy()

            # Classification baselines above used the full extended history;
            # only buys filed inside the backtest window may generate signals.
            window_start = df["date"].min()
            insider = insider[insider["filing_date"] >= window_start].copy()

        if insider.empty:
            df["daily_total_value"] = 0.0
            df["position_weight"] = 1.0
            df["rolling_insider_cluster"] = 0
            df["rolling_cluster_value"] = 0.0
        else:
            trading_days = df[["date"]].drop_duplicates().sort_values("date")
            insider = pd.merge_asof(
                insider.sort_values("filing_date"),
                trading_days.rename(columns={"date": "trading_date"}),
                left_on="filing_date",
                right_on="trading_date",
                direction="forward",
            )

            insider = insider.dropna(subset=["trading_date"])

            daily_insider_stats = (
                insider.groupby("trading_date")
                .agg(
                    daily_total_value=("value", "sum"),
                    daily_conviction_ratio=("conviction_ratio", "mean"),
                )
                .reset_index()
                .rename(columns={"trading_date": "date"})
            )

            df = df.merge(daily_insider_stats, on="date", how="left")
            df["daily_total_value"] = df["daily_total_value"].fillna(0.0)
            df["position_weight"] = df["daily_conviction_ratio"].fillna(1.0)

            # True rolling DISTINCT insider count over the cluster window.
            # Pivot qualifying buys to an insiders x trading-days 0/1 frame,
            # rolling-max over the window (an insider counts on every day of
            # the window following their buy), then sum across insiders.
            buy_pairs = insider[["trading_date", "insider_id"]].drop_duplicates()
            wide = (
                buy_pairs.assign(_buy=1)
                .pivot_table(index="trading_date", columns="insider_id", values="_buy", aggfunc="max")
            )
            wide = wide.reindex(pd.DatetimeIndex(trading_days["date"]), fill_value=0)
            distinct_in_window = (
                (wide.rolling(window=self.config.CLUSTER_WINDOW_DAYS, min_periods=1).max() > 0)
                .sum(axis=1)
            )
            distinct_series = pd.Series(
                distinct_in_window.to_numpy(), index=trading_days["date"].to_numpy()
            )
            df["rolling_insider_cluster"] = df["date"].map(distinct_series).astype(int)

        # Vectorized Rolling Sum of combined purchase value over the cluster window
        df["rolling_cluster_value"] = (
            df["daily_total_value"]
            .rolling(window=self.config.CLUSTER_WINDOW_DAYS, min_periods=1)
            .sum()
        )

        # Cluster Valid: Opportunistic Distinct Insiders >= Threshold AND Combined Volume >= Min
        df["pass_insider_cluster"] = (
            (df["rolling_insider_cluster"] >= self.config.MIN_DISTINCT_INSIDERS)
            & (df["rolling_cluster_value"] >= self.config.MIN_CLUSTER_VALUE)
        )

        # 2. Tier-2: Short-Interest Overlap
        df = self._flag_short_interest_overlap(df, short_interest_df)

        # 3. Liquidity / Micro-Cap Floor
        df = self._flag_liquidity(df)

        # 4. Composite Validation
        # fund_df is accepted for interface compatibility but unused: every local
        # raw_fundamentals file is schema-correct but empty (0 rows), so any
        # market-cap-based filter would be a permanent no-op against this dataset.
        df["signal_valid"] = (
            df["pass_insider_cluster"] & df["pass_short_interest"] & df["pass_liquidity"]
        )

        return df
