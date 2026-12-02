"""Çeyrek seçimi, tekil BIST listesi, blok korumalı toplu motor ve GUI testleri."""

from __future__ import annotations

import json
import threading
import tkinter as tk
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from kap_indir import batch as batch_mod
from kap_indir import cli as cli_mod
from kap_indir import gui as gui_mod
from kap_indir.batch import (
    BATCH_POLICIES,
    DEFAULT_POLICY_NAME,
    BatchPolicy,
    BatchRunResult,
    BatchState,
    get_policy,
    load_batch_state,
    run_batch,
)
from kap_indir.client import KapRateLimitError, KapRequestLimitError
from kap_indir.gui import KapIndirApp
from kap_indir.models import CompanyInfo, DisclosureRecord, TickerManifest
from kap_indir.registry import BistRegistry, select_primary_code
from kap_indir.service import _select_target_quarters, compute_query_range, parse_quarters_spec


def test_parse_quarters_spec_valid_and_invalid() -> None:
    assert parse_quarters_spec("2026-Q3") == [(2026, 3)]
    assert parse_quarters_spec("2025q4, 2026Q3 2026/Q1 2024-2") == [
        (2026, 3),
        (2026, 1),
        (2025, 4),
        (2024, 2),
    ]
    # Tekrarlar tekilleştirilir
    assert parse_quarters_spec("2026-Q3, 2026Q3") == [(2026, 3)]

    with pytest.raises(ValueError):
        parse_quarters_spec("")
    with pytest.raises(ValueError):
        parse_quarters_spec("2026-Q5")
    with pytest.raises(ValueError):
        parse_quarters_spec("Q3-2026")


def test_compute_query_range_and_select_target_quarters_for_specific_quarters() -> None:
    start_d, end_d = compute_query_range(
        quarters=[(2026, 3)], today=date(2026, 11, 23)
    )
    assert start_d == date(2026, 1, 1)
    assert end_d == date(2026, 11, 23)

    recs = [
        DisclosureRecord.from_api(
            {
                "disclosureIndex": 1,
                "stockCodes": "THYAO",
                "kapTitle": "THY",
                "year": 2026,
                "period": 3,
                "ruleType": "9 Aylık",
                "disclosureClass": "FR",
                "disclosureType": "FR",
                "subject": "Finansal Rapor",
                "summary": "",
                "publishDate": "04.11.2026 08:00:00",
            }
        ),
        DisclosureRecord.from_api(
            {
                "disclosureIndex": 2,
                "stockCodes": "THYAO",
                "kapTitle": "THY",
                "year": 2026,
                "period": 2,
                "ruleType": "6 Aylık",
                "disclosureClass": "FR",
                "disclosureType": "FR",
                "subject": "Finansal Rapor",
                "summary": "",
                "publishDate": "05.08.2026 08:00:00",
            }
        ),
    ]
    selected = _select_target_quarters(
        recs, last_n=None, from_year=None, to_year=None, quarters=[(2026, 3)]
    )
    assert len(selected) == 1
    assert selected[0][0] == 2026 and selected[0][1] == 3


def test_select_primary_code_and_list_unique_companies(tmp_path: Path) -> None:
    assert select_primary_code(["TGB", "GARAN"]) == "GARAN"
    assert select_primary_code(["FIN", "QNBTR"]) == "QNBTR"
    assert select_primary_code(["ACP", "A1CAP"]) == "A1CAP"
    assert select_primary_code(["ISCTR", "ISATR", "ISBTR", "ISKUR"]) == "ISCTR"

    # Önbellek dosyasını >=400 kayıt ile simüle et
    companies_dict = {}
    companies_dict["GARAN"] = CompanyInfo("GARAN", "oid_garan", "TÜRKİYE GARANTİ BANKASI A.Ş.").to_dict()
    companies_dict["TGB"] = CompanyInfo("TGB", "oid_garan", "TÜRKİYE GARANTİ BANKASI A.Ş.").to_dict()
    companies_dict["QNBTR"] = CompanyInfo("QNBTR", "oid_qnb", "QNB BANK A.Ş.").to_dict()
    companies_dict["FIN"] = CompanyInfo("FIN", "oid_qnb", "QNB BANK A.Ş.").to_dict()
    for i in range(400):
        code = f"TST{i:02d}"
        companies_dict[code] = CompanyInfo(code, f"oid_{i}", f"TEST ŞİRKETİ {i}").to_dict()

    cache_file = tmp_path / "bist_companies.json"
    cache_file.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "fetched_at": "2099-01-01T00:00:00+00:00",
                "count": len(companies_dict),
                "companies": companies_dict,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    reg = BistRegistry(cache_path=cache_file)
    unique = reg.list_unique_companies()
    codes = {c.stock_code for c in unique}
    assert len(unique) == 402
    assert "GARAN" in codes and "TGB" not in codes
    assert "QNBTR" in codes and "FIN" not in codes


def test_run_batch_cooldown_pause_resume_and_circuit_breaker(tmp_path: Path) -> None:
    fast_policy = BatchPolicy(
        name="test_fast",
        label="Test",
        request_delay=(0.0, 0.0),
        ticker_delay=(0.0, 0.0),
        skip_delay=(0.0, 0.0),
        cooldown_every=2,
        cooldown_seconds=(1.0, 1.0),
        rate_limit_backoff=0.01,
        max_consecutive_blocks=2,
        max_consecutive_errors=5,
    )

    events: list[tuple[str, dict]] = []
    stop_ev = threading.Event()
    calls: list[str] = []

    def fake_download_ticker(**kwargs):
        ticker = kwargs["ticker"]
        calls.append(ticker)
        on_event = kwargs.get("on_event")
        if on_event:
            on_event(
                "ticker_summary",
                {
                    "ticker": ticker,
                    "downloaded_quarters": ["2026-Q3"],
                    "skipped_quarters": [],
                    "missing_quarters": [],
                },
            )
        # 3. hisseden sonra duraklatma sinyali gönder
        if ticker == "C":
            stop_ev.set()
        return TickerManifest("1.0", ticker, f"{ticker} A.Ş.", f"oid_{ticker}", "")

    with (
        patch.dict(BATCH_POLICIES, {"test_fast": fast_policy}),
        patch.object(batch_mod, "download_ticker", side_effect=fake_download_ticker),
        patch.object(batch_mod, "_wait_cooldown", return_value=True) as mock_cd,
        patch.object(batch_mod, "interruptible_sleep", return_value=True),
    ):
        res1 = run_batch(
            tickers=["A", "B", "C", "D"],
            output_dir=tmp_path,
            cache_dir=tmp_path,
            policy_name="test_fast",
            quarters=[(2026, 3)],
            stop_event=stop_ev,
            on_event=lambda e, p: events.append((e, p)),
        )

    assert res1.stopped_reason == "paused"
    assert res1.state.completed_tickers == ["A", "B", "C"]
    assert res1.state.remaining_tickers == ["D"]
    assert mock_cd.call_count == 1  # cooldown_every=2 -> B sonrası 1 kez mola verildi

    # Şimdi kaldığı yerden devam et -> A, B, C tekrar çağrılmamalı, sadece D inmeli
    saved = load_batch_state(tmp_path)
    assert saved is not None
    calls.clear()

    with (
        patch.dict(BATCH_POLICIES, {"test_fast": fast_policy}),
        patch.object(batch_mod, "download_ticker", side_effect=fake_download_ticker),
        patch.object(batch_mod, "_wait_cooldown", return_value=True),
        patch.object(batch_mod, "interruptible_sleep", return_value=True),
    ):
        res2 = run_batch(
            output_dir=tmp_path,
            cache_dir=tmp_path,
            resume_state=saved,
        )

    assert res2.stopped_reason == "completed"
    assert calls == ["D"]
    assert res2.state.completed_tickers == ["A", "B", "C", "D"]

    # Devre kesici (circuit breaker) testi: ardışık 2 adet KapRateLimitError durdurmalı
    def always_blocked(**kwargs):
        raise KapRateLimitError("HTTP 429", status_code=429)

    out_cb = tmp_path / "cb"
    with (
        patch.dict(BATCH_POLICIES, {"test_fast": fast_policy}),
        patch.object(batch_mod, "download_ticker", side_effect=always_blocked),
        patch.object(batch_mod, "_wait_cooldown", return_value=True),
    ):
        res_cb = run_batch(
            tickers=["X", "Y", "Z"],
            output_dir=out_cb,
            cache_dir=tmp_path,
            policy_name="test_fast",
            quarters=[(2026, 3)],
        )

    assert res_cb.stopped_reason == "halted_rate_limit"
    assert res_cb.state.status == "halted_rate_limit"
    assert list(res_cb.state.failed_tickers.keys()) == ["X", "Y"]


def test_gui_smoke_search_and_quarter_builder(tmp_path: Path) -> None:
    root = tk.Tk()
    root.withdraw()
    try:
        reg = BistRegistry(cache_path=tmp_path / "bist.json")
        app = KapIndirApp(
            root,
            output_dir=tmp_path / "out",
            cache_dir=tmp_path,
            registry=reg,
            auto_load=False,
        )
        app.all_companies = [
            CompanyInfo("THYAO", "1", "TÜRK HAVA YOLLARI A.O."),
            CompanyInfo("GARAN", "2", "TÜRKİYE GARANTİ BANKASI A.Ş."),
            CompanyInfo("FROTO", "3", "FORD OTOMOTİV SANAYİ A.Ş."),
        ]
        app._apply_search_filter()
        assert app.company_listbox.size() == 3

        app.search_var.set("garanti")
        app._apply_search_filter()
        assert app.company_listbox.size() == 1
        assert "GARAN" in app.company_listbox.get(0)

        app.quarter_mode_var.set("specific")
        app.specific_year_var.set("2026")
        for p in (1, 2, 3, 4):
            app.q_vars[p].set(p == 3)
        q_list, last_n, fy, ty = app.build_quarter_options()
        assert q_list == [(2026, 3)]
        assert last_n is None and fy is None and ty is None
    finally:
        root.destroy()


def test_gui_launch_worker_passes_year_range_without_name_error(tmp_path: Path) -> None:
    root = tk.Tk()
    root.withdraw()
    captured: dict = {}

    def fake_run_batch(**kwargs):
        captured.update(kwargs)
        st = BatchState(
            schema_version="1.0",
            job_id="test",
            created_at="",
            updated_at="",
            status="completed",
            policy_name="normal",
            tickers=list(kwargs.get("tickers") or []),
            completed_tickers=list(kwargs.get("tickers") or []),
        )
        return BatchRunResult(state=st, manifests={}, stopped_reason="completed")

    try:
        reg = BistRegistry(cache_path=tmp_path / "bist.json")
        app = KapIndirApp(
            root,
            output_dir=tmp_path / "out",
            cache_dir=tmp_path,
            registry=reg,
            auto_load=False,
        )
        with patch.object(gui_mod, "run_batch", side_effect=fake_run_batch):
            app._launch_worker(
                tickers=["THYAO"],
                output_dir=tmp_path / "out",
                policy_name="normal",
                quarters=None,
                last_n=None,
                from_year=2025,
                to_year=2026,
                resume_state=None,
            )
            assert app.worker_thread is not None
            app.worker_thread.join(timeout=5.0)
            app._process_queue()

        assert captured["from_year"] == 2025
        assert captured["to_year"] == 2026
        assert "Tamamlandı" in app.status_var.get()
    finally:
        if app._poll_job is not None:
            root.after_cancel(app._poll_job)
        root.destroy()


def test_polite_default_policy_and_fast_mode_warnings_and_caps(tmp_path: Path) -> None:
    assert DEFAULT_POLICY_NAME == "guvenli"
    default_policy = get_policy(DEFAULT_POLICY_NAME)
    assert default_policy.is_fast is False
    assert default_policy.request_delay[0] >= 1.0

    fast_policy = get_policy("hizli")
    assert fast_policy.is_fast is True
    assert fast_policy.warning
    assert fast_policy.max_tickers_per_run is not None and fast_policy.max_tickers_per_run <= 10
    assert get_policy("normal") == fast_policy

    root = tk.Tk()
    root.withdraw()
    try:
        reg = BistRegistry(cache_path=tmp_path / "bist.json")
        app = KapIndirApp(
            root,
            output_dir=tmp_path / "out",
            cache_dir=tmp_path,
            registry=reg,
            auto_load=False,
        )
        assert app.policy_label_to_key[app.policy_var.get()] == "guvenli"
    finally:
        if app._poll_job is not None:
            root.after_cancel(app._poll_job)
        root.destroy()


def test_run_batch_ticker_limit_and_request_limit_and_resume(tmp_path: Path) -> None:
    fast_test_policy = BatchPolicy(
        name="test_cap",
        label="Test Cap",
        request_delay=(0.0, 0.0),
        ticker_delay=(0.0, 0.0),
        skip_delay=(0.0, 0.0),
        cooldown_every=0,
        cooldown_seconds=(0.0, 0.0),
        rate_limit_backoff=0.01,
        max_consecutive_blocks=2,
        max_consecutive_errors=5,
        max_requests=50,
        max_tickers_per_run=5,
    )

    calls: list[str] = []

    def fake_download_ticker(**kwargs):
        ticker = kwargs["ticker"]
        calls.append(ticker)
        return TickerManifest("1.0", ticker, f"{ticker} A.Ş.", f"oid_{ticker}", "")

    out_dir = tmp_path / "ticker_cap"
    with (
        patch.dict(BATCH_POLICIES, {"test_cap": fast_test_policy}),
        patch.object(batch_mod, "download_ticker", side_effect=fake_download_ticker),
        patch.object(batch_mod, "interruptible_sleep", return_value=True),
    ):
        res1 = run_batch(
            tickers=["A", "B", "C", "D"],
            output_dir=out_dir,
            cache_dir=tmp_path,
            policy_name="test_cap",
            quarters=[(2026, 3)],
            max_tickers_per_run=2,
        )

    assert res1.stopped_reason == "paused_ticker_limit"
    assert res1.state.completed_tickers == ["A", "B"]
    assert res1.state.remaining_tickers == ["C", "D"]

    saved = load_batch_state(out_dir)
    assert saved is not None
    calls.clear()
    with (
        patch.dict(BATCH_POLICIES, {"test_cap": fast_test_policy}),
        patch.object(batch_mod, "download_ticker", side_effect=fake_download_ticker),
        patch.object(batch_mod, "interruptible_sleep", return_value=True),
    ):
        res2 = run_batch(
            output_dir=out_dir,
            cache_dir=tmp_path,
            resume_state=saved,
            max_tickers_per_run=5,
        )

    assert res2.stopped_reason == "completed"
    assert calls == ["C", "D"]

    def hit_req_limit(**kwargs):
        raise KapRequestLimitError("limit", request_count=10, max_requests=10)

    out_req = tmp_path / "req_cap"
    with (
        patch.dict(BATCH_POLICIES, {"test_cap": fast_test_policy}),
        patch.object(batch_mod, "download_ticker", side_effect=hit_req_limit),
    ):
        res_req = run_batch(
            tickers=["A", "B"],
            output_dir=out_req,
            cache_dir=tmp_path,
            policy_name="test_cap",
            quarters=[(2026, 3)],
        )

    assert res_req.stopped_reason == "paused_request_limit"
    assert res_req.state.status == "paused"


def test_cli_fast_mode_cap_and_polite_default(tmp_path: Path) -> None:
    too_many = [f"T{i:02d}" for i in range(11)]
    rc = cli_mod.main([*too_many, "--koruma", "hizli", "--out", str(tmp_path)])
    assert rc == 2

    captured: dict = {}

    def fake_run_batch(**kwargs):
        captured.update(kwargs)
        st = BatchState(
            schema_version="1.0",
            job_id="cli_test",
            created_at="",
            updated_at="",
            status="completed",
            policy_name=kwargs["policy_name"],
            tickers=list(kwargs.get("tickers") or []),
            completed_tickers=list(kwargs.get("tickers") or []),
        )
        return BatchRunResult(state=st, manifests={}, stopped_reason="completed")

    with patch.object(cli_mod, "run_batch", side_effect=fake_run_batch):
        rc_ok = cli_mod.main(["THYAO", "--ceyrek", "2026-Q3", "--out", str(tmp_path)])

    assert rc_ok == 0
    assert captured["policy_name"] == "guvenli"
