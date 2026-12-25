"""
Data Engineering Client for the Massive API with Parquet persistence.

Reliability semantics (fixed vs. the previous version):
  - Failures are never cached. Auth/entitlement errors (401/402/403) and
    exhausted retries raise MassiveAPIError instead of silently returning an
    empty frame that would be written to the Parquet cache forever.
  - HTTP 404 is treated as "the API knows nothing about this query" and
    returns an empty result (legitimately cacheable for per-ticker endpoints).
  - Cache files carry the requested (start_date, end_date) as Parquet schema
    metadata. A cache written for a different range is refetched instead of
    being silently reused. Legacy caches without metadata are trusted for
    prices/short interest; insider caches REQUIRE range metadata (see below).
  - Insider transactions are fetched with an extended lookback window
    (INSIDER_LOOKBACK_YEARS before the backtest start) so the routine-buy
    and conviction baselines in signal_engine.py have real history. Because
    legacy insider caches were fetched with the backtest start date only,
    insider caches require range metadata: a metadata-less legacy file is
    refetched once, then trusted thereafter.
  - A shared, thread-local requests.Session provides connection pooling, and
    a minimum-interval rate limiter smooths bursty multithreaded access.

Removed from load_dataset(): fetch_fundamentals() and fetch_earnings().
The local fundamentals dataset is schema-correct but empty across all ~4.3k
tickers, and the Benzinga earnings endpoint requires an entitlement this
account does not have -- together they were ~8.5k wasted API calls per cold
run. The methods are kept (unused) in case entitlements/data change later.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import requests

from config import DATA_DIR, MASSIVE_API_KEY, MASSIVE_BASE_URL


class MassiveAPIError(RuntimeError):
    """A fetch definitively failed (auth/entitlement error, bad response, or
    retries exhausted). Callers must NOT treat this as "no data"."""


class _RateLimiter:
    """Thread-safe minimum interval between outgoing API requests."""

    def __init__(self, min_interval: float):
        self._lock = threading.Lock()
        self._min_interval = min_interval
        self._next_allowed = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            sleep_for = max(0.0, self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + self._min_interval
        if sleep_for > 0:
            time.sleep(sleep_for)


class MassiveDataClient:
    """Production REST API Client for Massive API with Parquet persistence."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        data_dir: Path = DATA_DIR,
        min_request_interval: float = 0.05,
    ):
        self.api_key = api_key or MASSIVE_API_KEY
        if not self.api_key:
            raise ValueError("MASSIVE_API_KEY is missing. Set it in your .env file or config.py.")

        self.base_url = (base_url or MASSIVE_BASE_URL).rstrip("/")
        self.data_dir = data_dir

        self.raw_prices_dir = self.data_dir / "raw_prices"
        self.raw_insider_dir = self.data_dir / "raw_insider"
        self.raw_fundamentals_dir = self.data_dir / "raw_fundamentals"
        self.raw_short_interest_dir = self.data_dir / "raw_short_interest"
        self.raw_earnings_dir = self.data_dir / "raw_earnings"

        for directory in [
            self.raw_prices_dir,
            self.raw_insider_dir,
            self.raw_fundamentals_dir,
            self.raw_short_interest_dir,
            self.raw_earnings_dir,
        ]:
            directory.mkdir(parents=True, exist_ok=True)

        # requests.Session is not guaranteed thread-safe, so each worker thread
        # gets its own pooled session.
        self._session_local = threading.local()
        self._rate_limiter = _RateLimiter(min_request_interval)
        # Circuit breaker: once the API rejects our credentials, further calls
        # are pointless; offline fallbacks engage immediately instead of
        # burning thousands of doomed requests across the ticker universe.
        self._auth_broken = False
        self._fallback_warned = False

    @property
    def _session(self) -> requests.Session:
        session = getattr(self._session_local, "session", None)
        if session is None:
            session = requests.Session()
            self._session_local.session = session
        return session

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    def _get_raw(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        max_retries: int = 5,
        backoff_factor: float = 2.0,
    ) -> Dict[str, Any]:
        """GET with rate limiting and exponential backoff.

        Returns the parsed JSON body on success ({} for a definitive 404).
        Raises MassiveAPIError on auth/entitlement failures or when retries
        are exhausted -- callers must never cache the result of a failure.
        """
        query_params = dict(params or {})

        from urllib.parse import parse_qs, urlparse

        parsed_url = urlparse(url)
        url_params = parse_qs(parsed_url.query)
        if "apiKey" not in query_params and "apiKey" not in url_params:
            query_params["apiKey"] = self.api_key

        last_error: Optional[BaseException] = None
        if self._auth_broken:
            raise MassiveAPIError("API credentials already rejected; skipping request (circuit breaker)")
        for attempt in range(max_retries):
            self._rate_limiter.wait()
            try:
                response = self._session.get(url, params=query_params, timeout=20)
            except requests.exceptions.RequestException as exc:
                last_error = exc
                time.sleep(backoff_factor**attempt)
                continue

            if response.status_code == 429:
                last_error = RuntimeError(f"HTTP 429 (rate limited) from {url}")
                time.sleep(backoff_factor**attempt)
                continue
            if response.status_code in (401, 402, 403):
                # Auth/entitlement errors won't resolve on retry.
                self._auth_broken = True
                raise MassiveAPIError(
                    f"HTTP {response.status_code} (auth/entitlement) for {url}: "
                    f"{response.text[:200]}"
                )
            if response.status_code == 404:
                # Some endpoints signal bad credentials with 404 instead of 401
                # (e.g. form-4 returns {"error":"Unknown API Key"}). Detect that
                # instead of mistaking it for a legitimately empty result.
                body_lower = response.text.lower()
                if "api key" in body_lower or "apikey" in body_lower:
                    self._auth_broken = True
                    raise MassiveAPIError(
                        f"HTTP 404 with auth-error body for {url}: {response.text[:200]}"
                    )
                # Otherwise: endpoint has no knowledge of this query; legitimately empty.
                return {}
            if response.status_code >= 500:
                last_error = RuntimeError(f"HTTP {response.status_code} from {url}")
                time.sleep(backoff_factor**attempt)
                continue
            if not response.ok:
                raise MassiveAPIError(
                    f"HTTP {response.status_code} for {url}: {response.text[:200]}"
                )
            try:
                return response.json()
            except ValueError as exc:
                last_error = exc
                time.sleep(backoff_factor**attempt)
                continue

        raise MassiveAPIError(
            f"Gave up after {max_retries} attempts on {url}: {last_error}"
        ) from last_error

    # ------------------------------------------------------------------
    # Cache helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _cache_range(cache_file: Path) -> Tuple[Optional[str], Optional[str]]:
        """Reads (start_date, end_date) from Parquet schema metadata, if present."""
        try:
            metadata = pq.read_schema(cache_file).metadata or {}
        except Exception:
            return None, None
        start = metadata.get(b"start_date")
        end = metadata.get(b"end_date")
        return (
            start.decode() if start else None,
            end.decode() if end else None,
        )

    def _load_cache(
        self, cache_file: Path, start_date: str, end_date: str, require_range_meta: bool = False
    ) -> Optional[pd.DataFrame]:
        """Returns the cached frame, or None if absent, range-mismatched, or
        (when require_range_meta) written by an older version without metadata."""
        if not cache_file.exists():
            return None
        cached_start, cached_end = self._cache_range(cache_file)
        if require_range_meta and cached_start is None:
            return None
        if cached_start is not None and (cached_start, cached_end) != (start_date, end_date):
            return None
        return pd.read_parquet(cache_file)

    @staticmethod
    def _write_cache(df: pd.DataFrame, cache_file: Path, start_date: str, end_date: str) -> None:
        table = pa.Table.from_pandas(df, preserve_index=False)
        metadata = dict(table.schema.metadata or {})
        metadata[b"start_date"] = start_date.encode()
        metadata[b"end_date"] = end_date.encode()
        pq.write_table(table.replace_schema_metadata(metadata), cache_file)

    @staticmethod
    def _paginate(client_get, endpoint_url: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Follows next_url pagination; raises on failure (never returns partial)."""
        all_results: List[Dict[str, Any]] = []
        next_url: Optional[str] = endpoint_url
        current_params: Optional[Dict[str, Any]] = params
        while next_url:
            json_data = client_get(next_url, params=current_params)
            all_results.extend(json_data.get("results", []))
            next_url = json_data.get("next_url")
            current_params = None
        return all_results

    # ------------------------------------------------------------------
    # Endpoints
    # ------------------------------------------------------------------
    def fetch_ohlcv(self, ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
        """Fetch daily split-adjusted OHLCV price history."""
        cache_file = self.raw_prices_dir / f"{ticker}_prices.parquet"
        cached = self._load_cache(cache_file, start_date, end_date)
        if cached is not None:
            return cached

        endpoint_url = (
            f"{self.base_url}/v2/aggs/ticker/{ticker}/range/1/day/{start_date}/{end_date}"
        )
        params = {"adjusted": "true", "sort": "asc", "limit": 5000}
        all_results = self._paginate(self._get_raw, endpoint_url, params)

        schema = ["date", "open", "high", "low", "close", "volume", "vwap"]
        if not all_results:
            empty_df = pd.DataFrame(columns=schema)
        else:
            df = pd.DataFrame(all_results)
            field_mapping = {
                "t": "date", "o": "open", "h": "high",
                "l": "low", "c": "close", "v": "volume", "vw": "vwap",
            }
            df = df.rename(columns={k: v for k, v in field_mapping.items() if k in df.columns})
            df["date"] = pd.to_datetime(df["date"], unit="ms", errors="coerce").dt.tz_localize(None)
            df = (
                df.dropna(subset=["date"])
                .reindex(columns=schema)
                .sort_values("date")
                .reset_index(drop=True)
            )
            empty_df = df

        # Only cache successful fetches (exceptions above prevent reaching here).
        self._write_cache(empty_df, cache_file, start_date, end_date)
        return empty_df

    def fetch_benchmark_ohlcv(self, start_date: str, end_date: str, ticker: str = "SPY") -> pd.DataFrame:
        """Fetch broad market index (SPY) for macro regime filtering."""
        return self.fetch_ohlcv(ticker, start_date, end_date)

    def fetch_insider_transactions(
        self,
        ticker: str,
        start_date: str,
        end_date: str,
        require_range_meta: bool = True,
    ) -> pd.DataFrame:
        """Fetch SEC Form 4 open-market purchases including 10b5-1 plan flags.

        start_date is expected to carry the extended lookback (see config.
        INSIDER_LOOKBACK_YEARS): classification baselines use the full history,
        while signal_engine.py restricts signal-generating buys to the actual
        backtest window.

        Legacy caches written before range metadata existed are refreshed with
        the extended window. If the refresh is impossible (e.g. the API key is
        rejected), we fall back to the stale legacy cache with a one-time
        warning rather than losing the data entirely -- classification
        baselines then use the truncated history until a successful refresh.
        """
        cache_file = self.raw_insider_dir / f"{ticker}_insider.parquet"
        if cache_file.exists():
            cached_start, cached_end = self._cache_range(cache_file)
            fresh = (
                not require_range_meta
                or (cached_start == start_date and cached_end == end_date)
            )
            if fresh:
                return pd.read_parquet(cache_file)
            if self._auth_broken:
                return self._insider_stale_fallback(ticker, cache_file)
            try:
                df = self._fetch_insider_impl(ticker, start_date, end_date)
            except MassiveAPIError as exc:
                return self._insider_stale_fallback(ticker, cache_file, exc)
            # Never clobber a populated legacy cache with an empty refresh: with
            # broken/changed credentials an empty result is far more likely than
            # a ticker genuinely having zero buys across the whole window.
            if df.empty and pq.ParquetFile(cache_file).metadata.num_rows > 0:
                return self._insider_stale_fallback(ticker, cache_file)
            self._write_cache(df, cache_file, start_date, end_date)
            return df

        df = self._fetch_insider_impl(ticker, start_date, end_date)
        self._write_cache(df, cache_file, start_date, end_date)
        return df

    def _insider_stale_fallback(
        self, ticker: str, cache_file: Path, cause: Optional[BaseException] = None
    ) -> pd.DataFrame:
        if not self._fallback_warned:
            self._fallback_warned = True
            detail = f" ({cause})" if cause else ""
            print(
                f"  [Warning] Insider cache refresh unavailable{detail}; falling back "
                f"to legacy cached insider data. Routine/conviction baselines will use "
                f"the truncated history until a refresh succeeds."
            )
        return pd.read_parquet(cache_file)

    def _fetch_insider_impl(self, ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
        endpoint_url = f"{self.base_url}/stocks/filings/vX/form-4"
        params = {
            "tickers": ticker,
            "filing_date.gte": start_date,
            "filing_date.lte": end_date,
            "transaction_code": "P",
            "limit": 1000,
            "sort": "filing_date.asc",
        }
        all_results = self._paginate(self._get_raw, endpoint_url, params)

        schema = [
            "filing_date", "transaction_date", "insider_id",
            "transaction_code", "shares", "price", "value",
            "is_officer", "is_director", "is_ten_percent_owner", "officer_title",
            "is_10b5_1",
        ]
        if not all_results:
            df = pd.DataFrame(columns=schema)
        else:
            df = pd.DataFrame(all_results)
            field_mapping = {
                "filing_date": "filing_date",
                "transaction_date": "transaction_date",
                "owner_cik": "insider_id",
                "transaction_code": "transaction_code",
                "transaction_shares": "shares",
                "transaction_price_per_share": "price",
                "transaction_value": "value",
                "is_officer": "is_officer",
                "is_director": "is_director",
                "is_ten_percent_owner": "is_ten_percent_owner",
                "officer_title": "officer_title",
                "aff_10b5_one": "is_10b5_1",  # real Massive field name for the 10b5-1 plan flag
            }
            df = df.rename(columns={k: v for k, v in field_mapping.items() if k in df.columns})

            df["filing_date"] = pd.to_datetime(df["filing_date"], errors="coerce").dt.tz_localize(None)
            if "transaction_date" in df.columns:
                df["transaction_date"] = pd.to_datetime(df["transaction_date"], errors="coerce").dt.tz_localize(None)

            df = df.dropna(subset=["filing_date"])

            if "transaction_code" in df.columns:
                df = df[df["transaction_code"] == "P"].copy()

            # Sanitize boolean metadata flags
            for col in ["is_officer", "is_director", "is_ten_percent_owner", "is_10b5_1"]:
                if col not in df.columns:
                    df[col] = False
                else:
                    df[col] = df[col].fillna(False).astype(bool)

            if "officer_title" not in df.columns:
                df["officer_title"] = ""

            df = df.reindex(columns=schema).sort_values("filing_date").reset_index(drop=True)

        # NOTE: cache writing is the caller's job (fetch_insider_transactions),
        # so failures here never touch the cache.
        return df

    def fetch_short_interest(self, ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
        """Fetch bi-weekly FINRA short interest via GET /stocks/v1/short-interest."""
        cache_file = self.raw_short_interest_dir / f"{ticker}_short_interest.parquet"
        cached = self._load_cache(cache_file, start_date, end_date)
        if cached is not None:
            return cached

        endpoint_url = f"{self.base_url}/stocks/v1/short-interest"
        params = {
            "ticker": ticker,
            "settlement_date.gte": start_date,
            "settlement_date.lte": end_date,
            "limit": 1000,
            "sort": "settlement_date.asc",
        }
        all_results = self._paginate(self._get_raw, endpoint_url, params)

        schema = ["ticker", "settlement_date", "short_interest", "avg_daily_volume", "days_to_cover"]
        if not all_results:
            df = pd.DataFrame(columns=schema)
        else:
            df = pd.DataFrame(all_results).reindex(columns=schema)
            df["settlement_date"] = pd.to_datetime(df["settlement_date"], errors="coerce").dt.tz_localize(None)
            df = df.dropna(subset=["settlement_date"]).sort_values("settlement_date").reset_index(drop=True)

        self._write_cache(df, cache_file, start_date, end_date)
        return df

    def fetch_fundamentals(self, ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
        """DEPRECATED / unused by the pipeline: every cached fundamentals file
        for this account is schema-correct but empty (0 rows). Kept only so the
        endpoint can be re-enabled if data coverage changes."""
        cache_file = self.raw_fundamentals_dir / f"{ticker}_fundamentals.parquet"
        cached = self._load_cache(cache_file, start_date, end_date)
        if cached is not None:
            return cached

        endpoint_url = f"{self.base_url}/stocks/financials/v1/ratios"
        params = {"ticker": ticker, "limit": 1000}
        all_results = self._paginate(self._get_raw, endpoint_url, params)

        schema = ["date", "market_cap", "debt_to_equity"]
        if not all_results:
            df = pd.DataFrame(columns=schema)
        else:
            df = pd.DataFrame(all_results)
            df = df.rename(columns={"date": "date", "market_cap": "market_cap", "debt_to_equity": "debt_to_equity"})
            if "date" in df.columns:
                df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.tz_localize(None)
                df = df.dropna(subset=["date"])
                df = df[
                    (df["date"] >= pd.to_datetime(start_date))
                    & (df["date"] <= pd.to_datetime(end_date))
                ]
            df = df.reindex(columns=schema).sort_values("date").reset_index(drop=True)

        self._write_cache(df, cache_file, start_date, end_date)
        return df

    def fetch_earnings(self, ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
        """DEPRECATED / unused by the pipeline: the Benzinga earnings endpoint
        requires an entitlement this account does not have. Kept only so it can
        be re-enabled if entitlements change."""
        cache_file = self.raw_earnings_dir / f"{ticker}_earnings.parquet"
        cached = self._load_cache(cache_file, start_date, end_date)
        if cached is not None:
            return cached

        endpoint_url = f"{self.base_url}/benzinga/v1/earnings"
        params = {
            "ticker": ticker,
            "date.gte": start_date,
            "date.lte": end_date,
            "limit": 1000,
            "sort": "date.asc",
        }
        all_results = self._paginate(self._get_raw, endpoint_url, params)

        schema = [
            "ticker", "date", "fiscal_period", "fiscal_year", "date_status",
            "actual_eps", "estimated_eps", "eps_surprise_percent",
            "actual_revenue", "estimated_revenue", "revenue_surprise_percent",
        ]
        if not all_results:
            df = pd.DataFrame(columns=schema)
        else:
            df = pd.DataFrame(all_results).reindex(columns=schema)
            df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.tz_localize(None)
            df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)

        self._write_cache(df, cache_file, start_date, end_date)
        return df

    def load_dataset(
        self,
        ticker: str,
        start_date: str = "2021-01-01",
        end_date: str = "2026-01-01",
        insider_lookback_start: Optional[str] = None,
    ) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Prices, insider transactions (extended lookback), and short interest.

        Returns (price_df, insider_df, fund_df, short_interest_df). fund_df is
        an empty schema-only frame: the fundamentals endpoint returns 0 rows
        for this account, so it is no longer fetched (see module docstring).
        """
        price_df = self.fetch_ohlcv(ticker, start_date, end_date)
        insider_df = self.fetch_insider_transactions(
            ticker, insider_lookback_start or start_date, end_date
        )
        short_interest_df = self.fetch_short_interest(ticker, start_date, end_date)
        fund_df = pd.DataFrame(columns=["date", "market_cap", "debt_to_equity"])
        return price_df, insider_df, fund_df, short_interest_df
