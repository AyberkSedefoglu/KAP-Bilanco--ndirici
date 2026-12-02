"""KAP çeyreklik bilanço ve faaliyet raporu indirici komut satırı arayüzü (CLI)."""

from __future__ import annotations

import argparse
import json
import re
import signal
import sys
import threading
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from kap_indir.batch import (
    DEFAULT_POLICY_NAME,
    FAST_MODE_MAX_TICKERS,
    get_policy,
    load_batch_state,
    run_batch,
)
from kap_indir.bundle import merge_analysis_package
from kap_indir.models import QuarterReport, TickerManifest
from kap_indir.pdf_trimmer import trim_footnotes_pdf
from kap_indir.registry import BistRegistry
from kap_indir.service import _write_text_atomic, list_available_quarters, parse_quarters_spec
from kap_indir.table_parser import reprocess_json_payload

console = Console()


def _parse_year_arg(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d{4})(?:\s*-\s*(\d{4}))?\s*", value)
    if not match:
        raise argparse.ArgumentTypeError(
            "Yıl formatı 'YYYY' (ör. 2025) veya 'YYYY-YYYY' (ör. 2024-2026) olmalıdır."
        )
    y1 = int(match.group(1))
    y2 = int(match.group(2)) if match.group(2) else y1
    return (min(y1, y2), max(y1, y2))


def _read_watchlist(path: Path) -> list[str]:
    if not path.exists():
        raise FileNotFoundError(f"Liste dosyası bulunamadı: {path}")
    tickers: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        cleaned = line.split("#", 1)[0].strip()
        if cleaned:
            for token in re.split(r"[\s,;]+", cleaned):
                if token:
                    tickers.append(token)
    return tickers


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kap-indir",
        description=(
            "Resmi olmayan araç (KAP/MKK ile bağlantısı yoktur). "
            "Çeyreklik bilanço ve faaliyet raporlarını nazik hız sınırı ile indirir."
        ),
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        help="BIST hisse kodu veya kodları (ör. THYAO FROTO GARAN)",
    )
    parser.add_argument(
        "--liste",
        type=Path,
        help="Satır satır hisse kodları içeren metin dosyası (watchlist.txt)",
    )
    parser.add_argument(
        "--tumu",
        action="store_true",
        help="KAP'taki tüm tekil BIST şirketlerini blok korumalı ve molalı şekilde sırayla indir",
    )
    parser.add_argument(
        "--ceyrek",
        type=str,
        help="Belirli çeyrek veya çeyrekler (ör. 2026-Q3 veya 2025-Q4,2026-Q3)",
    )
    parser.add_argument(
        "--son",
        type=int,
        default=8,
        help="İndirilecek son çeyrek sayısı (varsayılan: 8; --ceyrek veya --yil verilirse yoksayılır)",
    )
    parser.add_argument(
        "--yil",
        type=_parse_year_arg,
        help="Belirli bir yıl veya yıl aralığı (ör. 2025 veya 2024-2026)",
    )
    parser.add_argument(
        "--koruma",
        choices=["guvenli", "ekstra_nazik", "hizli", "normal"],
        metavar="{guvenli,ekstra_nazik,hizli}",
        default=None,
        help="İstek hız sınırı profili (varsayılan: guvenli [nazik]; ekstra_nazik; hizli [uyarılı, maks. 10 hisse])",
    )
    parser.add_argument(
        "--maks-hisse",
        type=int,
        default=None,
        help="Tek oturumda işlenecek maksimum hisse sayısı",
    )
    parser.add_argument(
        "--maks-istek",
        type=int,
        default=None,
        help="Tek oturumda yapılacak maksimum HTTP istek sayısı",
    )
    parser.add_argument(
        "--devam",
        action="store_true",
        help="Çıktı klasöründeki yarım kalmış toplu indirmeyi (_batch_state.json) kaldığı yerden sürdür",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Görsel masaüstü seçim ekranını aç",
    )
    parser.add_argument(
        "--tip",
        choices=["auto", "konsolide", "solo", "hepsi"],
        default="auto",
        help="Konsolidasyon tercihi (varsayılan: auto)",
    )
    parser.add_argument(
        "--dil",
        choices=["tr", "en", "all"],
        default="tr",
        help="Ek dosya dil filtresi (varsayılan: tr)",
    )
    parser.add_argument(
        "--dipnotsuz",
        action="store_true",
        help="Finansal rapor ekindeki dipnot/denetim PDF'lerini indirme",
    )
    parser.add_argument(
        "--dipnot-ozetsiz",
        action="store_true",
        help="İndirme sırasında otomatik *_Dipnotlar_Ozet.pdf üretimini atla",
    )
    parser.add_argument(
        "--analiz-paketi",
        action="store_true",
        help="Hisse başına 2+ dönemi tek Analiz_Paketi.md dosyasında birleştir",
    )
    parser.add_argument(
        "--sadece-pdf",
        action="store_true",
        help="Markdown ve JSON tablo dönüşümlerini atla, yalnızca PDF indir",
    )
    parser.add_argument(
        "--dipnot-kirp",
        nargs="+",
        type=Path,
        metavar="PDF",
        help="Yerel Dipnotlar PDF dosyalarını *_Dipnotlar_Ozet.pdf olarak kırp",
    )
    parser.add_argument(
        "--birlestir",
        nargs="+",
        type=Path,
        metavar="MD",
        help="2+ yerel Tablolar.md dosyasını tek Analiz_Paketi.md dosyasında birleştir",
    )
    parser.add_argument(
        "--paket-out",
        type=Path,
        default=None,
        help="--birlestir çıktısı için hedef dosya yolu",
    )
    parser.add_argument(
        "--yeniden-isle",
        nargs="+",
        type=Path,
        metavar="JSON",
        help="Mevcut yerel *_Tablolar.json dosyalarını temizlik ve hızlı özetle yeniden işle",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("raporlar"),
        help="Çıktı klasörü (varsayılan: raporlar)",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path("cache"),
        help="BIST şirket rehberi önbellek klasörü (varsayılan: cache)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Manifest kaydı olsa bile dosyaları yeniden indir",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Dosya indirmeden KAP'ta mevcut çeyrekleri listele",
    )
    parser.add_argument(
        "--refresh-registry",
        action="store_true",
        help="BIST şirket listesi önbelleğini canlı KAP'tan yenile",
    )
    return parser


def _render_manifest_table(manifest: TickerManifest, skipped_quarters: set[str]) -> None:
    table = Table(
        title=f"{manifest.ticker} — {manifest.company_title}",
        show_lines=False,
    )
    table.add_column("Çeyrek", style="bold cyan", no_wrap=True)
    table.add_column("Tip", no_wrap=True)
    table.add_column("Para Birimi", no_wrap=True)
    table.add_column("Bilanço PDF", no_wrap=True)
    table.add_column("Dipnot", no_wrap=True)
    table.add_column("Faaliyet Raporu", no_wrap=True)
    table.add_column("Tablolar (MD/JSON)", no_wrap=True)
    table.add_column("Bütünlük", no_wrap=True)
    table.add_column("Durum")

    sorted_quarters = sorted(
        manifest.quarters.values(),
        key=lambda q: (q.year, q.period),
        reverse=True,
    )
    for q in sorted_quarters:
        kinds = {f.kind for f in q.files}
        bil = "OK" if "bilanco_pdf" in kinds else "-"
        if "dipnot_ozet_pdf" in kinds:
            dip = "OK (Özet)"
        elif "dipnot_pdf" in kinds:
            dip = "OK"
        else:
            dip = "-"
        faal = "OK" if "faaliyet_pdf" in kinds else "KAP'ta yok"
        md_js = "/".join(
            tag
            for tag, kind in (("MD", "tablolar_md"), ("JSON", "tablolar_json"))
            if kind in kinds
        ) or "-"

        if q.integrity is None:
            integ = "-"
        elif q.integrity.balance_sheet_matches is True:
            integ = "[green]OK[/green]"
        elif q.integrity.balance_sheet_matches is False:
            integ = "[red]UYARI[/red]"
        else:
            integ = "[yellow]KONTROL[/yellow]"

        if q.quarter_key in skipped_quarters:
            durum = "[dim]Önbellekten atlandı[/dim]"
        elif q.status == "complete":
            durum = "[green]Tamamlandı[/green]"
        elif q.status == "partial":
            durum = "[yellow]Kısmi[/yellow]"
        else:
            durum = "[red]Eksik[/red]"

        table.add_row(
            f"{q.quarter_key} ({q.rule_type})" if q.rule_type else q.quarter_key,
            q.consolidation_type,
            q.presentation_currency or "-",
            bil,
            dip,
            faal,
            md_js,
            integ,
            durum,
        )

    console.print(table)


def _run_dipnot_kirp(pdf_paths: list[Path]) -> int:
    exit_code = 0
    for pdf_path in pdf_paths:
        if not pdf_path.is_file():
            console.print(f"[red]Hata:[/red] Dosya bulunamadı: {pdf_path}")
            exit_code = 1
            continue
        try:
            res = trim_footnotes_pdf(pdf_path)
            console.print(
                f"[green]OK[/green] {pdf_path.name}: {res.total_pages} -> {len(res.kept_pages)} sayfa "
                f"-> {res.output_path}"
            )
        except Exception as exc:
            console.print(f"[red]Hata ({pdf_path}):[/red] {exc}")
            exit_code = 1
    return exit_code


def _run_birlestir(md_paths: list[Path], paket_out: Path | None) -> int:
    if len(md_paths) < 2:
        console.print("[red]Hata:[/red] --birlestir için en az 2 Markdown dosyası belirtilmelidir.")
        return 1
    for p in md_paths:
        if not p.is_file():
            console.print(f"[red]Hata:[/red] Dosya bulunamadı: {p}")
            return 1

    resolved = [p.resolve() for p in md_paths]
    if paket_out is not None:
        out_path = paket_out
    elif len({p.parent for p in resolved}) > 1 and len({p.parent.parent for p in resolved}) == 1:
        out_path = resolved[0].parent.parent / "Analiz_Paketi.md"
    else:
        out_path = resolved[0].parent / "Analiz_Paketi.md"

    ticker = ""
    for p in resolved:
        sibling_json = p.with_suffix(".json")
        if sibling_json.is_file():
            try:
                raw = json.loads(sibling_json.read_text(encoding="utf-8"))
                ticker = str((raw.get("metadata") or {}).get("ticker") or "").strip().upper()
                if ticker:
                    break
            except Exception:
                pass

    try:
        pkg_path = merge_analysis_package(md_paths=md_paths, output_path=out_path, ticker=ticker)
        console.print(f"[green]OK[/green] Analiz paketi oluşturuldu: {pkg_path}")
        return 0
    except Exception as exc:
        console.print(f"[red]Birleştirme hatası:[/red] {exc}")
        return 1


def _run_yeniden_isle(json_paths: list[Path]) -> int:
    exit_code = 0
    for json_path in json_paths:
        if not json_path.is_file():
            console.print(f"[red]Hata:[/red] Dosya bulunamadı: {json_path}")
            exit_code = 1
            continue
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            new_payload, new_md = reprocess_json_payload(payload)
            _write_text_atomic(json_path, json.dumps(new_payload, ensure_ascii=False, indent=2))
            md_path = json_path.with_suffix(".md")
            _write_text_atomic(md_path, new_md)
            tables = new_payload.get("tables") or []
            row_count = sum(len(t.get("rows") or []) for t in tables)
            col_count = sum(len(t.get("columns") or []) for t in tables)
            console.print(
                f"[green]OK[/green] {json_path.name} -> {md_path.name} "
                f"({len(tables)} tablo, {row_count} satır, {col_count} sütun)"
            )
        except Exception as exc:
            console.print(f"[red]Yeniden işleme hatası ({json_path}):[/red] {exc}")
            exit_code = 1
    return exit_code


def main(argv: list[str] | None = None) -> int:
    # Argümansız doğrudan çalıştırıldığında görsel seçim ekranını aç
    if argv is None and len(sys.argv) == 1:
        from kap_indir.gui import main as gui_main

        return gui_main()

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.gui:
        from kap_indir.gui import main as gui_main

        return gui_main()

    if args.dipnot_kirp:
        return _run_dipnot_kirp(args.dipnot_kirp)
    if args.birlestir:
        return _run_birlestir(args.birlestir, args.paket_out)
    if args.yeniden_isle:
        return _run_yeniden_isle(args.yeniden_isle)

    if args.devam:
        state = load_batch_state(args.out)
        if state is None or not state.remaining_tickers:
            console.print(f"[yellow]Devam edilecek yarım kalmış işlem bulunamadı ({args.out}).[/yellow]")
            return 1
        console.print(
            f"[bold cyan]Kaldığı yerden devam ediliyor:[/bold cyan] "
            f"{len(state.completed_tickers)}/{len(state.tickers)} tamamlanmış, "
            f"{len(state.remaining_tickers)} kaldı (Profil: {state.policy_name})"
        )
        unique_tickers = state.tickers
        resume_state = state
        quarters = None
        from_year, to_year = None, None
        last_n = None
        policy_name = args.koruma or state.policy_name or DEFAULT_POLICY_NAME
    else:
        resume_state = None
        tickers: list[str] = list(args.tickers or [])
        if args.liste:
            try:
                tickers.extend(_read_watchlist(args.liste))
            except Exception as exc:
                console.print(f"[red]Hata:[/red] {exc}")
                return 2

        if args.tumu:
            reg = BistRegistry(cache_path=args.cache_dir / "bist_companies.json")
            all_companies = reg.list_unique_companies(force_refresh=args.refresh_registry)
            tickers.extend(c.stock_code for c in all_companies)

        seen: set[str] = set()
        unique_tickers = []
        for t in tickers:
            key = t.strip().upper()
            if key and key not in seen:
                seen.add(key)
                unique_tickers.append(key)

        if not unique_tickers:
            parser.print_help()
            return 1

        try:
            quarters = parse_quarters_spec(args.ceyrek) if args.ceyrek else None
        except ValueError as exc:
            console.print(f"[red]Hata:[/red] {exc}")
            return 2

        from_year, to_year = args.yil if args.yil else (None, None)
        last_n = None if (quarters is not None or from_year is not None) else args.son
        policy_name = args.koruma or DEFAULT_POLICY_NAME

    policy = get_policy(policy_name)
    if policy.is_fast and not args.preview:
        if not args.devam and (args.tumu or len(unique_tickers) > FAST_MODE_MAX_TICKERS):
            console.print(
                "[bold red][UYARI][/bold red] Hızlı mod (--koruma hizli) en fazla 10 hisse ile "
                "sınırlıdır ve --tumu ile kullanılamaz. Nazik varsayılan mod (--koruma guvenli) "
                "veya --koruma ekstra_nazik kullanın."
            )
            return 2
        console.print(f"[bold yellow][UYARI][/bold yellow] {policy.warning}")

    if args.preview:
        exit_code = 0
        for t in unique_tickers:
            try:
                company, previews = list_available_quarters(
                    ticker=t,
                    last_n=last_n,
                    from_year=from_year,
                    to_year=to_year,
                    quarters=quarters,
                    cache_dir=args.cache_dir,
                    refresh_registry=args.refresh_registry,
                )
                tbl = Table(title=f"Önizleme: {company.stock_code} — {company.title}")
                tbl.add_column("Çeyrek", style="bold cyan")
                tbl.add_column("Finansal Rapor (ID)")
                tbl.add_column("Faaliyet Raporu (ID)")
                for p in previews:
                    fin_str = ", ".join(str(r.disclosure_index) for r in p.financial_records) or "-"
                    act_str = ", ".join(str(r.disclosure_index) for r in p.activity_records) or "Yok"
                    tbl.add_row(f"{p.quarter_key} ({p.rule_type})", fin_str, act_str)
                console.print(tbl)
            except Exception as exc:
                console.print(f"[red]{t} hatası:[/red] {exc}")
                exit_code = 1
        return exit_code

    stop_event = threading.Event()
    prev_sigint = signal.getsignal(signal.SIGINT)

    def _sigint_handler(_signum: int, _frame: Any) -> None:
        if not stop_event.is_set():
            console.print("\n[yellow]Duraklatma sinyali alındı — mevcut hisse tamamlanıp kaydediliyor...[/yellow]")
            stop_event.set()

    signal.signal(signal.SIGINT, _sigint_handler)

    skipped_by_ticker: dict[str, set[str]] = {}
    compact_mode = len(unique_tickers) > 15

    def on_event(event: str, payload: dict[str, Any]) -> None:
        if event == "company_resolved":
            c = payload["company"]
            if not compact_mode:
                console.print(f"[bold]>> {c.stock_code}[/bold] ({c.title}) sorgulanıyor...")
        elif event == "ticker_start" and compact_mode:
            console.print(f"[bold][{payload['index']}/{payload['total']}][/bold] {payload['ticker']} işleniyor...")
        elif event == "quarter_start":
            console.print(f"   [cyan]İndiriliyor:[/cyan] {payload['ticker']} {payload['quarter']}")
        elif event == "quarter_skipped":
            skipped_by_ticker.setdefault(payload["ticker"], set()).add(payload["quarter"])
        elif event == "quarter_done":
            rep: QuarterReport = payload["report"]
            if rep.integrity and rep.integrity.balance_sheet_matches is False:
                console.print(
                    f"   [red]UYARI ({rep.quarter_key}):[/red] Bilanço denkliği sağlanmadı!"
                )
        elif event == "footnote_trimmed":
            if not compact_mode:
                console.print(
                    f"   [green]Dipnot kırpıldı ({payload['quarter']}):[/green] "
                    f"{payload['total_pages']} -> {payload['kept_pages']} sayfa"
                )
        elif event == "analysis_package_created":
            if not compact_mode:
                console.print(
                    f"   [bold green]Analiz Paketi oluşturuldu ({payload['ticker']}):[/bold green] "
                    f"{payload['path']}"
                )
        elif event == "cooldown_start":
            console.print(f"[yellow][MOLA][/yellow] {payload['reason']} ({payload['total_seconds']} sn)")
        elif event == "rate_limit_warning":
            console.print(
                f"[yellow][UYARI][/yellow] {payload['ticker']} HTTP {payload['status_code']} "
                f"({payload['consecutive_blocks']}/{payload['max_consecutive_blocks']})"
            )
        elif event == "circuit_breaker_triggered":
            console.print(
                "[red][KORUMA][/red] Ardışık KAP hız sınırı nedeniyle güvenli durduruldu."
            )
        elif event == "session_limit_reached":
            limit_kind = "hisse" if payload.get("limit_type") == "tickers" else "istek"
            console.print(
                f"[yellow][SINIR][/yellow] Oturum {limit_kind} sınırı ({payload['limit']}) doldu "
                f"({payload['completed']}/{payload['total']}). Kalanlar için --devam ile sürdürebilirsiniz."
            )
        elif event == "ticker_error":
            console.print(f"[red][HATA][/red] {payload['ticker']}: {payload['error']}")

    try:
        result = run_batch(
            tickers=None if resume_state else unique_tickers,
            output_dir=args.out,
            cache_dir=args.cache_dir,
            policy_name=policy.name,
            quarters=quarters,
            last_n=last_n,
            from_year=from_year,
            to_year=to_year,
            include_footnotes=not args.dipnotsuz,
            export_markdown=not args.sadece_pdf,
            export_json=not args.sadece_pdf,
            trim_footnotes=not args.dipnot_ozetsiz,
            merge_package=args.analiz_paketi,
            consolidation=args.tip,
            lang=args.dil,
            force=args.force,
            refresh_registry=args.refresh_registry if not args.tumu else False,
            resume_state=resume_state,
            stop_event=stop_event,
            on_event=on_event,
            max_requests=args.maks_istek,
            max_tickers_per_run=args.maks_hisse,
        )
    finally:
        signal.signal(signal.SIGINT, prev_sigint)

    if not compact_mode:
        for manifest in result.manifests.values():
            _render_manifest_table(manifest, skipped_by_ticker.get(manifest.ticker, set()))

    if result.stopped_reason != "completed":
        console.print(
            f"\n[yellow]İşlem durumu: {result.stopped_reason}[/yellow] "
            f"({len(result.state.completed_tickers)}/{len(result.state.tickers)} tamamlandı). "
            f"Kaldığı yerden sürdürmek için:\n"
            f"  uv run kap-indir --devam --out {args.out}"
        )
        return 1 if result.stopped_reason == "halted_rate_limit" else 0

    if result.state.failed_tickers:
        console.print(
            f"[yellow]Tamamlandı ({len(result.state.failed_tickers)} hissede hata oluştu).[/yellow]"
        )
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
