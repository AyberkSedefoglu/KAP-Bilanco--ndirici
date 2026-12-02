"""İstek hız sınırlamalı (rate-limited) sıralı toplu indirme motoru, mola yönetimi ve checkpoint."""

from __future__ import annotations

import json
import os
import random
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from kap_indir.classifier import ConsolidationPref, LangPref
from kap_indir.client import (
    BatchStoppedError,
    KapClient,
    KapRateLimitError,
    KapRequestLimitError,
    interruptible_sleep,
)
from kap_indir.models import TickerManifest
from kap_indir.registry import BistRegistry
from kap_indir.service import ProgressCallback, download_ticker

BatchStatus = Literal["running", "paused", "completed", "halted_rate_limit"]
BATCH_STATE_FILENAME = "_batch_state.json"

DEFAULT_POLICY_NAME = "guvenli"
HARD_MAX_REQUESTS = 2000
HARD_MAX_TICKERS_PER_RUN = 150
FAST_MODE_MAX_TICKERS = 10
FAST_MODE_MAX_REQUESTS = 100


@dataclass(frozen=True, slots=True)
class BatchPolicy:
    """Sunucu yükünü azaltmak için istek hız sınırı, mola ve sayı sınırı politikası."""

    name: str
    label: str
    request_delay: tuple[float, float]
    ticker_delay: tuple[float, float]
    skip_delay: tuple[float, float]
    cooldown_every: int
    cooldown_seconds: tuple[float, float]
    rate_limit_backoff: float
    max_consecutive_blocks: int
    max_consecutive_errors: int
    max_requests: int = 500
    max_tickers_per_run: int | None = 50
    is_fast: bool = False
    warning: str = ""


BATCH_POLICIES: dict[str, BatchPolicy] = {
    "guvenli": BatchPolicy(
        name="guvenli",
        label="Nazik / Varsayılan (1.0-1.8sn bekleme, maks. 50 hisse / 500 istek)",
        request_delay=(1.0, 1.8),
        ticker_delay=(2.0, 4.0),
        skip_delay=(0.3, 0.6),
        cooldown_every=25,
        cooldown_seconds=(20.0, 35.0),
        rate_limit_backoff=30.0,
        max_consecutive_blocks=3,
        max_consecutive_errors=6,
        max_requests=500,
        max_tickers_per_run=50,
        is_fast=False,
        warning="",
    ),
    "ekstra_nazik": BatchPolicy(
        name="ekstra_nazik",
        label="Ekstra Nazik (1.6-2.8sn bekleme, maks. 100 hisse / 800 istek)",
        request_delay=(1.6, 2.8),
        ticker_delay=(3.5, 6.0),
        skip_delay=(0.5, 1.0),
        cooldown_every=15,
        cooldown_seconds=(35.0, 55.0),
        rate_limit_backoff=45.0,
        max_consecutive_blocks=2,
        max_consecutive_errors=5,
        max_requests=800,
        max_tickers_per_run=100,
        is_fast=False,
        warning="",
    ),
    "hizli": BatchPolicy(
        name="hizli",
        label="Hızlı [UYARI] (0.5-0.9sn bekleme, maks. 10 hisse / 100 istek)",
        request_delay=(0.5, 0.9),
        ticker_delay=(1.0, 1.8),
        skip_delay=(0.25, 0.5),
        cooldown_every=10,
        cooldown_seconds=(15.0, 25.0),
        rate_limit_backoff=20.0,
        max_consecutive_blocks=2,
        max_consecutive_errors=4,
        max_requests=FAST_MODE_MAX_REQUESTS,
        max_tickers_per_run=FAST_MODE_MAX_TICKERS,
        is_fast=True,
        warning=(
            "UYARI: Hızlı mod KAP sunucularına daha sık istek gönderir ve HTTP 403/429/666 "
            "hız sınırı riskini artırır. Yalnızca az sayıda hisse "
            "(en fazla 10 hisse / 100 istek) için kullanın."
        ),
    ),
}

POLICY_ALIASES: dict[str, str] = {"normal": "hizli", "nazik": "guvenli"}


def get_policy(name: str) -> BatchPolicy:
    resolved = POLICY_ALIASES.get(name, name)
    if resolved not in BATCH_POLICIES:
        raise ValueError(
            f"Geçersiz koruma profili: '{name}'. Seçenekler: {', '.join(BATCH_POLICIES)}"
        )
    return BATCH_POLICIES[resolved]


@dataclass(slots=True)
class BatchState:
    """Toplu indirme işinin kaldığı yerden devam edebilmesi için diskteki durum kaydı."""

    schema_version: str
    job_id: str
    created_at: str
    updated_at: str
    status: BatchStatus
    policy_name: str
    tickers: list[str]
    completed_tickers: list[str] = field(default_factory=list)
    skipped_tickers: list[str] = field(default_factory=list)
    failed_tickers: dict[str, str] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def remaining_tickers(self) -> list[str]:
        done = set(self.completed_tickers)
        return [t for t in self.tickers if t not in done]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchState:
        return cls(
            schema_version=str(data.get("schema_version", "1.0")),
            job_id=str(data["job_id"]),
            created_at=str(data["created_at"]),
            updated_at=str(data.get("updated_at", "")),
            status=data.get("status", "paused"),
            policy_name=str(data.get("policy_name", DEFAULT_POLICY_NAME)),
            tickers=list(data.get("tickers") or []),
            completed_tickers=list(data.get("completed_tickers") or []),
            skipped_tickers=list(data.get("skipped_tickers") or []),
            failed_tickers=dict(data.get("failed_tickers") or {}),
            options=dict(data.get("options") or {}),
        )


@dataclass(slots=True)
class BatchRunResult:
    """Toplu indirme çalışmasının nihai özet çıktısı."""

    state: BatchState
    manifests: dict[str, TickerManifest] = field(default_factory=dict)
    stopped_reason: str = "completed"


def batch_state_path(output_dir: Path) -> Path:
    return Path(output_dir) / BATCH_STATE_FILENAME


def load_batch_state(output_dir: Path) -> BatchState | None:
    path = batch_state_path(output_dir)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return BatchState.from_dict(raw)
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        return None


def save_batch_state(output_dir: Path, state: BatchState) -> None:
    path = batch_state_path(output_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    state.updated_at = datetime.now(timezone.utc).isoformat()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def clear_batch_state(output_dir: Path) -> None:
    path = batch_state_path(output_dir)
    if path.exists():
        path.unlink(missing_ok=True)


def _emit(cb: ProgressCallback | None, event: str, **payload: Any) -> None:
    if cb is not None:
        cb(event, payload)


def _wait_cooldown(
    seconds: float,
    stop_event: threading.Event | None,
    on_event: ProgressCallback | None,
    reason: str,
) -> bool:
    """Mola süresini 1 saniyelik geri sayım bildirimleriyle bekler; durdurulursa False döner."""
    total = max(1, int(round(seconds)))
    _emit(on_event, "cooldown_start", total_seconds=total, reason=reason)
    for remaining in range(total, 0, -1):
        if stop_event is not None and stop_event.is_set():
            _emit(on_event, "cooldown_end", cancelled=True)
            return False
        _emit(on_event, "cooldown_tick", remaining_seconds=remaining, total_seconds=total, reason=reason)
        if not interruptible_sleep(1.0, stop_event):
            _emit(on_event, "cooldown_end", cancelled=True)
            return False
    _emit(on_event, "cooldown_end", cancelled=False)
    return True


def run_batch(
    tickers: list[str] | None = None,
    output_dir: Path = Path("raporlar"),
    cache_dir: Path = Path("cache"),
    policy_name: str = DEFAULT_POLICY_NAME,
    quarters: list[tuple[int, int]] | None = None,
    last_n: int | None = 8,
    from_year: int | None = None,
    to_year: int | None = None,
    include_footnotes: bool = True,
    export_markdown: bool = True,
    export_json: bool = True,
    trim_footnotes: bool = True,
    merge_package: bool = False,
    consolidation: ConsolidationPref = "auto",
    lang: LangPref = "tr",
    force: bool = False,
    refresh_registry: bool = False,
    resume_state: BatchState | None = None,
    stop_event: threading.Event | None = None,
    on_event: ProgressCallback | None = None,
    kap_client: KapClient | None = None,
    registry: BistRegistry | None = None,
    max_requests: int | None = None,
    max_tickers_per_run: int | None = None,
) -> BatchRunResult:
    """Hisse listesini istek hız sınırlamalı, sıralı, molalı ve checkpoint destekli şekilde indirir."""
    out_path = Path(output_dir)
    c_dir = Path(cache_dir)

    if resume_state is not None:
        state = resume_state
        opts = state.options
        policy_name = state.policy_name or policy_name
        raw_q = opts.get("quarters")
        quarters = [tuple(x) for x in raw_q] if raw_q else None  # type: ignore[misc]
        last_n = opts.get("last_n")
        from_year = opts.get("from_year")
        to_year = opts.get("to_year")
        include_footnotes = bool(opts.get("include_footnotes", True))
        export_markdown = bool(opts.get("export_markdown", True))
        export_json = bool(opts.get("export_json", True))
        trim_footnotes = bool(opts.get("trim_footnotes", True))
        merge_package = bool(opts.get("merge_package", False))
        consolidation = opts.get("consolidation", "auto")
        lang = opts.get("lang", "tr")
        force = bool(opts.get("force", False))
        state.status = "running"
    else:
        ordered_tickers = list(dict.fromkeys(t.strip().upper() for t in (tickers or []) if t.strip()))
        now_iso = datetime.now(timezone.utc).isoformat()
        state = BatchState(
            schema_version="1.0",
            job_id=uuid.uuid4().hex[:12],
            created_at=now_iso,
            updated_at=now_iso,
            status="running",
            policy_name=policy_name,
            tickers=ordered_tickers,
            options={
                "quarters": [[y, p] for y, p in quarters] if quarters else None,
                "last_n": last_n,
                "from_year": from_year,
                "to_year": to_year,
                "include_footnotes": include_footnotes,
                "export_markdown": export_markdown,
                "export_json": export_json,
                "trim_footnotes": trim_footnotes,
                "merge_package": merge_package,
                "consolidation": consolidation,
                "lang": lang,
                "force": force,
            },
        )

    policy = get_policy(policy_name)
    state.policy_name = policy.name
    save_batch_state(out_path, state)

    req_cap = (
        policy.max_requests
        if max_requests is None
        else max(1, min(max_requests, HARD_MAX_REQUESTS))
    )
    ticker_cap = (
        policy.max_tickers_per_run
        if max_tickers_per_run is None
        else max(1, min(max_tickers_per_run, HARD_MAX_TICKERS_PER_RUN))
    )
    if policy.is_fast:
        req_cap = min(req_cap, FAST_MODE_MAX_REQUESTS)
        ticker_cap = (
            min(ticker_cap, FAST_MODE_MAX_TICKERS)
            if ticker_cap is not None
            else FAST_MODE_MAX_TICKERS
        )

    total_count = len(state.tickers)
    done_set = set(state.completed_tickers)
    manifests: dict[str, TickerManifest] = {}
    active_since_cooldown = 0
    processed_this_run = 0
    consecutive_blocks = 0
    consecutive_errors = 0
    stopped_reason = "completed"

    own_client = kap_client is None
    client = kap_client or KapClient(
        min_delay=policy.request_delay[0],
        max_delay=policy.request_delay[1],
        rate_limit_backoff=policy.rate_limit_backoff,
        max_requests=req_cap,
        stop_event=stop_event,
    )
    if not own_client and stop_event is not None and client.stop_event is None:
        client.stop_event = stop_event

    try:
        reg = registry or BistRegistry(
            cache_path=c_dir / "bist_companies.json",
            client=client.raw_client,
        )
        if refresh_registry:
            reg.load(force_refresh=True)

        _emit(
            on_event,
            "batch_start",
            total=total_count,
            already_completed=len(done_set),
            policy=policy.name,
            resumed=resume_state is not None,
        )
        if policy.is_fast:
            _emit(
                on_event,
                "fast_mode_warning",
                warning=policy.warning,
                max_tickers=ticker_cap,
                max_requests=req_cap,
            )

        for idx, ticker in enumerate(state.tickers, start=1):
            if stop_event is not None and stop_event.is_set():
                state.status = "paused"
                stopped_reason = "paused"
                save_batch_state(out_path, state)
                _emit(on_event, "batch_paused", completed=len(state.completed_tickers), total=total_count)
                break

            if ticker in done_set:
                continue

            if ticker_cap is not None and processed_this_run >= ticker_cap:
                state.status = "paused"
                stopped_reason = "paused_ticker_limit"
                save_batch_state(out_path, state)
                _emit(
                    on_event,
                    "session_limit_reached",
                    limit_type="tickers",
                    limit=ticker_cap,
                    completed=len(state.completed_tickers),
                    total=total_count,
                )
                break

            _emit(
                on_event,
                "ticker_start",
                ticker=ticker,
                index=idx,
                total=total_count,
                completed=len(state.completed_tickers),
            )

            ticker_summary: dict[str, Any] = {}

            def _wrapped_event(ev: str, payload: dict[str, Any]) -> None:
                if ev == "ticker_summary":
                    ticker_summary.update(payload)
                _emit(on_event, ev, **payload)

            try:
                manifest = download_ticker(
                    ticker=ticker,
                    last_n=last_n,
                    from_year=from_year,
                    to_year=to_year,
                    quarters=quarters,
                    output_dir=out_path,
                    include_footnotes=include_footnotes,
                    export_markdown=export_markdown,
                    export_json=export_json,
                    trim_footnotes=trim_footnotes,
                    merge_package=merge_package,
                    consolidation=consolidation,
                    lang=lang,
                    force=force,
                    cache_dir=c_dir,
                    refresh_registry=False,
                    on_event=_wrapped_event,
                    kap_client=client,
                    registry=reg,
                )
                manifests[ticker] = manifest
                state.completed_tickers.append(ticker)
                done_set.add(ticker)
                state.failed_tickers.pop(ticker, None)

                did_download = bool(ticker_summary.get("downloaded_quarters"))
                if not did_download and ticker not in state.skipped_tickers:
                    state.skipped_tickers.append(ticker)

                consecutive_blocks = 0
                consecutive_errors = 0
                processed_this_run += 1
                save_batch_state(out_path, state)

                _emit(
                    on_event,
                    "ticker_done",
                    ticker=ticker,
                    index=idx,
                    total=total_count,
                    completed=len(state.completed_tickers),
                    downloaded_quarters=ticker_summary.get("downloaded_quarters", []),
                    skipped_quarters=ticker_summary.get("skipped_quarters", []),
                    missing_quarters=ticker_summary.get("missing_quarters", []),
                )

                # Sonraki hisseye geçmeden önce hız sınırlamalı bekleme / periyodik mola
                has_more = len(done_set) < total_count
                if has_more:
                    if did_download:
                        active_since_cooldown += 1
                        if policy.cooldown_every > 0 and active_since_cooldown >= policy.cooldown_every:
                            active_since_cooldown = 0
                            cd_sec = random.uniform(*policy.cooldown_seconds)
                            if not _wait_cooldown(
                                cd_sec,
                                stop_event,
                                on_event,
                                reason=f"{policy.cooldown_every} hisse tamamlandı — sunucu yükünü azaltma molası",
                            ):
                                state.status = "paused"
                                stopped_reason = "paused"
                                save_batch_state(out_path, state)
                                _emit(
                                    on_event,
                                    "batch_paused",
                                    completed=len(state.completed_tickers),
                                    total=total_count,
                                )
                                break
                        else:
                            pause = random.uniform(*policy.ticker_delay)
                            if not interruptible_sleep(pause, stop_event):
                                state.status = "paused"
                                stopped_reason = "paused"
                                save_batch_state(out_path, state)
                                _emit(
                                    on_event,
                                    "batch_paused",
                                    completed=len(state.completed_tickers),
                                    total=total_count,
                                )
                                break
                    else:
                        pause = random.uniform(*policy.skip_delay)
                        if not interruptible_sleep(pause, stop_event):
                            state.status = "paused"
                            stopped_reason = "paused"
                            save_batch_state(out_path, state)
                            _emit(
                                on_event,
                                "batch_paused",
                                completed=len(state.completed_tickers),
                                total=total_count,
                            )
                            break

            except (BatchStoppedError, KeyboardInterrupt):
                state.status = "paused"
                stopped_reason = "paused"
                save_batch_state(out_path, state)
                _emit(on_event, "batch_paused", completed=len(state.completed_tickers), total=total_count)
                break

            except KapRateLimitError as exc:
                consecutive_blocks += 1
                state.failed_tickers[ticker] = str(exc)
                save_batch_state(out_path, state)
                _emit(
                    on_event,
                    "rate_limit_warning",
                    ticker=ticker,
                    status_code=exc.status_code,
                    consecutive_blocks=consecutive_blocks,
                    max_consecutive_blocks=policy.max_consecutive_blocks,
                    error=str(exc),
                )
                if consecutive_blocks >= policy.max_consecutive_blocks:
                    state.status = "halted_rate_limit"
                    stopped_reason = "halted_rate_limit"
                    save_batch_state(out_path, state)
                    _emit(
                        on_event,
                        "circuit_breaker_triggered",
                        ticker=ticker,
                        consecutive_blocks=consecutive_blocks,
                        completed=len(state.completed_tickers),
                        total=total_count,
                    )
                    break

                backoff_sec = policy.rate_limit_backoff * consecutive_blocks
                if not _wait_cooldown(
                    backoff_sec,
                    stop_event,
                    on_event,
                    reason=f"KAP HTTP {exc.status_code} uyarısı — soğuma bekleniyor",
                ):
                    state.status = "paused"
                    stopped_reason = "paused"
                    save_batch_state(out_path, state)
                    _emit(on_event, "batch_paused", completed=len(state.completed_tickers), total=total_count)
                    break

            except KapRequestLimitError as exc:
                state.status = "paused"
                stopped_reason = "paused_request_limit"
                save_batch_state(out_path, state)
                _emit(
                    on_event,
                    "session_limit_reached",
                    limit_type="requests",
                    limit=exc.max_requests,
                    request_count=exc.request_count,
                    completed=len(state.completed_tickers),
                    total=total_count,
                )
                break

            except Exception as exc:
                consecutive_errors += 1
                processed_this_run += 1
                state.failed_tickers[ticker] = str(exc)
                save_batch_state(out_path, state)
                _emit(on_event, "ticker_error", ticker=ticker, error=str(exc))

                if consecutive_errors >= policy.max_consecutive_errors:
                    state.status = "paused"
                    stopped_reason = "paused_errors"
                    save_batch_state(out_path, state)
                    _emit(
                        on_event,
                        "batch_paused",
                        completed=len(state.completed_tickers),
                        total=total_count,
                        reason=f"Ardışık {consecutive_errors} hata nedeniyle güvenli duraklatıldı.",
                    )
                    break

                pause = random.uniform(*policy.ticker_delay)
                if not interruptible_sleep(pause, stop_event):
                    state.status = "paused"
                    stopped_reason = "paused"
                    save_batch_state(out_path, state)
                    _emit(on_event, "batch_paused", completed=len(state.completed_tickers), total=total_count)
                    break

        else:
            state.status = "completed"
            stopped_reason = "completed"
            save_batch_state(out_path, state)
            _emit(
                on_event,
                "batch_completed",
                completed=len(state.completed_tickers),
                total=total_count,
                failed=len(state.failed_tickers),
            )

        return BatchRunResult(state=state, manifests=manifests, stopped_reason=stopped_reason)
    finally:
        if own_client:
            client.close()
