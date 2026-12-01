"""KAP çeyreklik finansal rapor ve faaliyet raporu indirme orkestratörü (kütüphane API)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Callable

from kap_indir.bundle import build_ticker_analysis_package
from kap_indir.classifier import (
    ConsolidationPref,
    LangPref,
    choose_consolidation_variants,
    classify_disclosure,
    detect_consolidation,
    filter_attachments_by_lang,
    pick_latest_by_consolidation,
)
from kap_indir.client import BILDIRIM_PDF_URL, DISCLOSURE_PAGE_URL, KapClient, extract_attachment_urls
from kap_indir.manifest import load_manifest, save_manifest
from kap_indir.models import (
    CompanyInfo,
    ConsolidationType,
    DisclosureRecord,
    DownloadedFile,
    QuarterPreview,
    QuarterReport,
    TableIntegrityReport,
    TickerManifest,
)
from kap_indir.pdf_trimmer import trim_footnotes_pdf
from kap_indir.registry import BistRegistry
from kap_indir.table_parser import parse_financial_tables

ProgressCallback = Callable[[str, dict[str, Any]], None]

_QUARTER_TOKEN_RE = re.compile(
    r"^(\d{4})[-_/]?(?:[qQ]?([1-4])|([fF][yY]|[yY][ıiİI][lL][lL][ıiİI][kK]))$"
)


def parse_quarters_spec(spec: str) -> list[tuple[int, int]]:
    """'2026-Q3', '2026Q3,2025-Q4', '2024-FY', '2024-YILLIK', '2026-3' gibi çeyrek dizelerini (yıl, dönem) listesine çevirir."""
    raw_tokens = [tok.strip() for tok in re.split(r"[\s,;]+", spec.strip()) if tok.strip()]
    if not raw_tokens:
        raise ValueError("En az bir çeyrek belirtilmelidir (ör. 2026-Q3).")

    parsed: set[tuple[int, int]] = set()
    for tok in raw_tokens:
        m = _QUARTER_TOKEN_RE.fullmatch(tok)
        if not m:
            raise ValueError(
                f"Geçersiz çeyrek biçimi: '{tok}'. Örnek: '2026-Q3', '2024-FY' veya '2025-Q4,2026-Q3'."
            )
        year = int(m.group(1))
        period = int(m.group(2)) if m.group(2) is not None else 4
        if not (1990 <= year <= 2100):
            raise ValueError(f"Geçersiz yıl: {year}. 1990-2100 arasında olmalıdır.")
        parsed.add((year, period))

    return sorted(parsed, reverse=True)


def compute_query_range(
    last_n: int | None = 8,
    from_year: int | None = None,
    to_year: int | None = None,
    quarters: list[tuple[int, int]] | None = None,
    today: date | None = None,
) -> tuple[date, date]:
    """İstenen çeyrekler, yıl aralığı veya son N çeyrek için KAP sorgu tarih penceresini hesaplar."""
    ref_today = today or date.today()
    if quarters:
        min_y = min(y for y, _ in quarters)
        max_y = max(y for y, _ in quarters)
        start_d = date(min_y, 1, 1)
        end_d = min(ref_today, date(max_y + 1, 5, 31))
        if end_d < start_d:
            end_d = ref_today
        return start_d, end_d

    if from_year is not None:
        end_y = to_year if to_year is not None else from_year
        if end_y < from_year:
            from_year, end_y = end_y, from_year
        start_d = date(from_year, 1, 1)
        # Yıllık (Q4) raporlar izleyen yılın Şubat-Mayıs aylarında yayınlanır
        end_d = min(ref_today, date(end_y + 1, 5, 31))
        if end_d < start_d:
            end_d = ref_today
        return start_d, end_d

    n = max(1, last_n or 8)
    years_back = math.ceil(n / 4) + 1
    start_d = date(ref_today.year - years_back, 1, 1)
    return start_d, ref_today


def _select_target_quarters(
    records: list[DisclosureRecord],
    last_n: int | None,
    from_year: int | None,
    to_year: int | None,
    quarters: list[tuple[int, int]] | None = None,
) -> list[tuple[int, int, list[DisclosureRecord], list[DisclosureRecord]]]:
    """Bildirimleri çeyreklere ayırıp istenen çeyreklere, yıl aralığına veya son N çeyreğe filtreler."""
    grouped: dict[tuple[int, int], dict[str, list[DisclosureRecord]]] = defaultdict(
        lambda: {"financial": [], "activity": []}
    )
    target_set = set(quarters) if quarters else None

    for rec in records:
        cat = classify_disclosure(rec)
        if cat == "ignore" or rec.year is None or rec.period is None:
            continue
        if target_set is not None:
            if (rec.year, rec.period) not in target_set:
                continue
        elif from_year is not None:
            end_y = to_year if to_year is not None else from_year
            if not (from_year <= rec.year <= end_y):
                continue
        grouped[(rec.year, rec.period)][cat].append(rec)

    sorted_keys = sorted(grouped.keys(), reverse=True)
    if target_set is None and from_year is None and last_n is not None:
        sorted_keys = sorted_keys[:last_n]

    result: list[tuple[int, int, list[DisclosureRecord], list[DisclosureRecord]]] = []
    for y, p in sorted_keys:
        bucket = grouped[(y, p)]
        result.append((y, p, bucket["financial"], bucket["activity"]))
    return result


def _write_text_atomic(dest: Path, content: str) -> tuple[int, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return len(data), hashlib.sha256(data).hexdigest()


def _is_quarter_cached(
    existing: QuarterReport | None,
    ticker_dir: Path,
    fin_idx: int | None,
    act_idx: int | None,
    export_markdown: bool,
    export_json: bool,
    consolidation_pref: ConsolidationPref,
) -> bool:
    """Mevcut manifest ve diskteki dosyalar istenen sürümle eksiksiz eşleşiyorsa True döner."""
    if existing is None or consolidation_pref == "hepsi":
        return False
    if existing.financial_disclosure_index != fin_idx:
        return False
    if existing.activity_disclosure_index != act_idx:
        return False
    if not existing.files:
        return False

    if fin_idx is not None:
        kinds = {f.kind for f in existing.files}
        if "bilanco_pdf" not in kinds:
            return False
        if export_markdown and "tablolar_md" not in kinds:
            return False
        if export_json and "tablolar_json" not in kinds:
            return False

    for f in existing.files:
        if not f.verified:
            return False
        fp = ticker_dir / f.relative_path
        if not fp.exists():
            return False
        try:
            st_size = fp.stat().st_size
        except OSError:
            return False
        if st_size <= 0 or st_size != f.size_bytes:
            return False

    return True


def _emit(cb: ProgressCallback | None, event: str, **payload: Any) -> None:
    if cb is not None:
        cb(event, payload)


def list_available_quarters(
    ticker: str,
    last_n: int | None = 8,
    from_year: int | None = None,
    to_year: int | None = None,
    quarters: list[tuple[int, int]] | None = None,
    cache_dir: Path = Path("cache"),
    refresh_registry: bool = False,
) -> tuple[CompanyInfo, list[QuarterPreview]]:
    """İndirme yapmadan hisse için KAP'ta bulunan çeyrek dönemleri listeler."""
    with KapClient() as client:
        registry = BistRegistry(cache_path=Path(cache_dir) / "bist_companies.json", client=client.raw_client)
        if refresh_registry:
            registry.load(force_refresh=True)
        company = registry.resolve(ticker)
        from_d, to_d = compute_query_range(
            last_n=last_n, from_year=from_year, to_year=to_year, quarters=quarters
        )
        records = client.fetch_fr_disclosures(
            mkk_member_oid=company.mkk_member_oid,
            from_date=from_d,
            to_date=to_d,
            member_type=company.member_type,
        )
        selected_quarters = _select_target_quarters(
            records, last_n=last_n, from_year=from_year, to_year=to_year, quarters=quarters
        )
        previews = [
            QuarterPreview(
                quarter_key=f"{y}-Q{p}",
                year=y,
                period=p,
                rule_type=(fin[0].rule_type if fin else (act[0].rule_type if act else "")),
                financial_records=fin,
                activity_records=act,
            )
            for y, p, fin, act in selected_quarters
        ]
        return company, previews


def download_ticker(
    ticker: str,
    last_n: int | None = 8,
    from_year: int | None = None,
    to_year: int | None = None,
    quarters: list[tuple[int, int]] | None = None,
    output_dir: Path = Path("raporlar"),
    include_footnotes: bool = True,
    export_markdown: bool = True,
    export_json: bool = True,
    trim_footnotes: bool = True,
    merge_package: bool = False,
    consolidation: ConsolidationPref = "auto",
    lang: LangPref = "tr",
    force: bool = False,
    cache_dir: Path = Path("cache"),
    refresh_registry: bool = False,
    on_event: ProgressCallback | None = None,
    kap_client: KapClient | None = None,
    registry: BistRegistry | None = None,
) -> TickerManifest:
    """Belirtilen hissenin çeyreklik bilanço ve faaliyet raporlarını indirip doğrular."""
    own_client = kap_client is None
    client = kap_client or KapClient()

    try:
        reg = registry or BistRegistry(
            cache_path=Path(cache_dir) / "bist_companies.json",
            client=client.raw_client,
        )
        if refresh_registry:
            reg.load(force_refresh=True)

        company = reg.resolve(ticker)
        _emit(on_event, "company_resolved", company=company)

        from_d, to_d = compute_query_range(
            last_n=last_n, from_year=from_year, to_year=to_year, quarters=quarters
        )
        records = client.fetch_fr_disclosures(
            mkk_member_oid=company.mkk_member_oid,
            from_date=from_d,
            to_date=to_d,
            member_type=company.member_type,
        )
        _emit(on_event, "disclosures_fetched", ticker=company.stock_code, count=len(records))

        selected_quarters = _select_target_quarters(
            records, last_n=last_n, from_year=from_year, to_year=to_year, quarters=quarters
        )

        ticker_dir = Path(output_dir) / company.stock_code
        manifest_path = ticker_dir / "manifest.json"
        manifest = load_manifest(
            manifest_path=manifest_path,
            ticker=company.stock_code,
            company_title=company.title,
            mkk_member_oid=company.mkk_member_oid,
        )

        downloaded_quarters: list[str] = []
        skipped_quarters: list[str] = []

        for year, period, fin_recs, act_recs in selected_quarters:
            quarter_key = f"{year}-Q{period}"
            fin_by_cons = pick_latest_by_consolidation(fin_recs)
            act_by_cons = pick_latest_by_consolidation(act_recs)

            fin_variants = choose_consolidation_variants(fin_by_cons, pref=consolidation)
            act_variants = choose_consolidation_variants(act_by_cons, pref=consolidation)

            # Eğer finansal raporların subject alanı boşsa (KAP'ta sık görülür) ve auto moddaysak
            # birden fazla finansal rapor (ör. Konsolide + Solo) "bilinmiyor" altında çarpışabilir.
            # Bu durumda en son 2 bildirimin HTML'ine bakıp gerçek konsolidasyon niteliğini ayırt et!
            if len(fin_recs) > 1 and list(fin_by_cons.keys()) == ["bilinmiyor"]:
                refined_fin: dict[ConsolidationType, DisclosureRecord] = {}
                html_cache: dict[int, str] = {}
                for r in sorted(fin_recs, key=lambda x: (x.publish_dt, x.disclosure_index), reverse=True)[:4]:
                    h = client.fetch_disclosure_html(r.disclosure_index)
                    html_cache[r.disclosure_index] = h
                    c_type = detect_consolidation(html=h, subject=r.subject, summary=r.summary)
                    if c_type not in refined_fin:
                        refined_fin[c_type] = r
                fin_by_cons = refined_fin
                fin_variants = choose_consolidation_variants(fin_by_cons, pref=consolidation)
            else:
                html_cache = {}

            primary_fin_idx = fin_variants[0][1].disclosure_index if fin_variants else None
            primary_act_idx = act_variants[0][1].disclosure_index if act_variants else None

            existing_q = manifest.quarters.get(quarter_key)
            if not force and _is_quarter_cached(
                existing=existing_q,
                ticker_dir=ticker_dir,
                fin_idx=primary_fin_idx,
                act_idx=primary_act_idx,
                export_markdown=export_markdown,
                export_json=export_json,
                consolidation_pref=consolidation,
            ):
                skipped_quarters.append(quarter_key)
                _emit(on_event, "quarter_skipped", ticker=company.stock_code, quarter=quarter_key)
                continue

            _emit(on_event, "quarter_start", ticker=company.stock_code, quarter=quarter_key)

            quarter_dir = ticker_dir / quarter_key
            rule_type = (
                fin_variants[0][1].rule_type
                if fin_variants
                else (act_variants[0][1].rule_type if act_variants else "")
            )
            downloaded_files: list[DownloadedFile] = []
            notes: list[str] = []
            integrity_report: TableIntegrityReport | None = None
            q_consolidation = fin_variants[0][0] if fin_variants else (
                act_variants[0][0] if act_variants else "bilinmiyor"
            )
            q_currency = ""

            multi_cons_fin = consolidation == "hepsi" and len(fin_variants) > 1
            for cons_type, fin_rec in fin_variants:
                suffix = f"_{cons_type.upper()}" if multi_cons_fin else ""
                idx = fin_rec.disclosure_index

                # 1) HTML sayfasını çek (hem ekler hem kesin tablo ayrıştırma için)
                html = html_cache.get(idx) or client.fetch_disclosure_html(idx)
                real_cons = detect_consolidation(html=html, subject=fin_rec.subject, summary=fin_rec.summary)
                if real_cons != "bilinmiyor":
                    cons_type = real_cons
                    if not multi_cons_fin:
                        q_consolidation = real_cons

                # 2) Resmi KAP Bilanço/Gelir/Nakit Akış PDF'i (BildirimPdf)
                pdf_url = BILDIRIM_PDF_URL.format(index=idx)
                bilanco_name = f"{company.stock_code}_{quarter_key}{suffix}_Bilanco_Tablolari.pdf"
                bilanco_path = quarter_dir / bilanco_name
                size_b, sha, verified, orig_name = client.download_file(
                    pdf_url, bilanco_path, expect_pdf=True
                )
                downloaded_files.append(
                    DownloadedFile(
                        kind="bilanco_pdf",
                        relative_path=f"{quarter_key}/{bilanco_name}",
                        original_filename=orig_name,
                        source_url=pdf_url,
                        size_bytes=size_b,
                        sha256=sha,
                        lang="tr",
                        consolidation=cons_type,
                        disclosure_index=idx,
                        verified=verified,
                    )
                )

                # 3) Finansal Rapor Ekleri (Dipnotlar ve Bağımsız Denetim Raporu)
                if include_footnotes:
                    att_urls = extract_attachment_urls(html)
                    candidates = [client.probe_attachment(u) for u in att_urls]
                    chosen = filter_attachments_by_lang(candidates, lang=lang)
                    for i, cand in enumerate(chosen, start=1):
                        ext = Path(cand.filename).suffix or ".pdf"
                        if len(chosen) == 1:
                            fn_name = f"{company.stock_code}_{quarter_key}{suffix}_Dipnotlar{ext}"
                        else:
                            fn_name = f"{company.stock_code}_{quarter_key}{suffix}_Dipnotlar_{i}{ext}"
                        fn_path = quarter_dir / fn_name
                        expect_pdf = ext.lower() == ".pdf"
                        s_b, s_sha, s_ver, s_orig = client.download_file(
                            cand.download_url, fn_path, expect_pdf=expect_pdf
                        )
                        downloaded_files.append(
                            DownloadedFile(
                                kind="dipnot_pdf",
                                relative_path=f"{quarter_key}/{fn_name}",
                                original_filename=s_orig or cand.filename,
                                source_url=cand.download_url,
                                size_bytes=s_b,
                                sha256=s_sha,
                                lang=cand.lang,
                                consolidation=cons_type,
                                disclosure_index=idx,
                                verified=s_ver,
                            )
                        )
                        if trim_footnotes and ext.lower() == ".pdf":
                            try:
                                trim_res = trim_footnotes_pdf(fn_path)
                                downloaded_files.append(
                                    DownloadedFile(
                                        kind="dipnot_ozet_pdf",
                                        relative_path=f"{quarter_key}/{trim_res.output_path.name}",
                                        original_filename=trim_res.output_path.name,
                                        source_url=cand.download_url,
                                        size_bytes=trim_res.output_path.stat().st_size,
                                        sha256=hashlib.sha256(
                                            trim_res.output_path.read_bytes()
                                        ).hexdigest(),
                                        lang=cand.lang,
                                        consolidation=cons_type,
                                        disclosure_index=idx,
                                        verified=True,
                                    )
                                )
                                _emit(
                                    on_event,
                                    "footnote_trimmed",
                                    ticker=company.stock_code,
                                    quarter=quarter_key,
                                    total_pages=trim_res.total_pages,
                                    kept_pages=len(trim_res.kept_pages),
                                    output=str(trim_res.output_path),
                                )
                            except Exception as exc:
                                notes.append(f"Dipnot PDF kırpma uyarısı ({fn_name}): {exc}")

                # 4) Sıfır Kayıplı XBRL-DOM Tablolar (Markdown + JSON)
                if export_markdown or export_json:
                    meta = {
                        "ticker": company.stock_code,
                        "company_title": company.title,
                        "mkk_member_oid": company.mkk_member_oid,
                        "quarter_key": quarter_key,
                        "year": year,
                        "period": period,
                        "rule_type": fin_rec.rule_type,
                        "disclosure_index": idx,
                        "publish_date": fin_rec.publish_date,
                        "source_url": DISCLOSURE_PAGE_URL.format(index=idx),
                    }
                    json_payload, md_text, rep = parse_financial_tables(html, meta)
                    if integrity_report is None:
                        integrity_report = rep
                    if rep.presentation_currency:
                        q_currency = rep.presentation_currency
                    if rep.warnings:
                        notes.extend(rep.warnings)

                    if export_markdown:
                        md_name = f"{company.stock_code}_{quarter_key}{suffix}_Tablolar.md"
                        md_path = quarter_dir / md_name
                        m_size, m_sha = _write_text_atomic(md_path, md_text)
                        downloaded_files.append(
                            DownloadedFile(
                                kind="tablolar_md",
                                relative_path=f"{quarter_key}/{md_name}",
                                original_filename=md_name,
                                source_url=DISCLOSURE_PAGE_URL.format(index=idx),
                                size_bytes=m_size,
                                sha256=m_sha,
                                lang="tr",
                                consolidation=cons_type,
                                disclosure_index=idx,
                                verified=True,
                            )
                        )

                    if export_json:
                        js_name = f"{company.stock_code}_{quarter_key}{suffix}_Tablolar.json"
                        js_path = quarter_dir / js_name
                        j_size, j_sha = _write_text_atomic(
                            js_path,
                            json.dumps(json_payload, ensure_ascii=False, indent=2),
                        )
                        downloaded_files.append(
                            DownloadedFile(
                                kind="tablolar_json",
                                relative_path=f"{quarter_key}/{js_name}",
                                original_filename=js_name,
                                source_url=DISCLOSURE_PAGE_URL.format(index=idx),
                                size_bytes=j_size,
                                sha256=j_sha,
                                lang="tr",
                                consolidation=cons_type,
                                disclosure_index=idx,
                                verified=True,
                            )
                        )

            # 5) Faaliyet Raporu (Asıl Yönetim Kurulu Faaliyet Raporu ek PDF'i)
            multi_cons_act = consolidation == "hepsi" and len(act_variants) > 1
            for cons_type, act_rec in act_variants:
                suffix = f"_{cons_type.upper()}" if multi_cons_act else ""
                a_idx = act_rec.disclosure_index
                a_html = client.fetch_disclosure_html(a_idx)
                att_urls = extract_attachment_urls(a_html)
                if not att_urls:
                    notes.append(f"Faaliyet Raporu ({a_idx}) içinde ek dosya bulunamadı.")
                    continue
                candidates = [client.probe_attachment(u) for u in att_urls]
                chosen = filter_attachments_by_lang(candidates, lang=lang)
                for i, cand in enumerate(chosen, start=1):
                    ext = Path(cand.filename).suffix or ".pdf"
                    if len(chosen) == 1:
                        faal_name = f"{company.stock_code}_{quarter_key}{suffix}_Faaliyet_Raporu{ext}"
                    else:
                        faal_name = f"{company.stock_code}_{quarter_key}{suffix}_Faaliyet_Raporu_{i}{ext}"
                    faal_path = quarter_dir / faal_name
                    expect_pdf = ext.lower() == ".pdf"
                    s_b, s_sha, s_ver, s_orig = client.download_file(
                        cand.download_url, faal_path, expect_pdf=expect_pdf
                    )
                    downloaded_files.append(
                        DownloadedFile(
                            kind="faaliyet_pdf",
                            relative_path=f"{quarter_key}/{faal_name}",
                            original_filename=s_orig or cand.filename,
                            source_url=cand.download_url,
                            size_bytes=s_b,
                            sha256=s_sha,
                            lang=cand.lang,
                            consolidation=cons_type,
                            disclosure_index=a_idx,
                            verified=s_ver,
                        )
                    )

            has_fin = any(f.kind == "bilanco_pdf" for f in downloaded_files)
            has_act = any(f.kind == "faaliyet_pdf" for f in downloaded_files)
            if not has_fin:
                notes.append("Bu çeyrek için KAP'ta Finansal Rapor bulunamadı.")
            if not has_act:
                notes.append("Bu çeyrek için KAP'ta Faaliyet Raporu yok.")

            if has_fin and has_act:
                q_status = "complete"
            elif has_fin or has_act:
                q_status = "partial"
            else:
                q_status = "missing"

            q_report = QuarterReport(
                quarter_key=quarter_key,
                year=year,
                period=period,
                rule_type=rule_type,
                financial_disclosure_index=primary_fin_idx,
                activity_disclosure_index=primary_act_idx,
                financial_publish_date=fin_variants[0][1].publish_date if fin_variants else "",
                activity_publish_date=act_variants[0][1].publish_date if act_variants else "",
                consolidation_type=q_consolidation,
                presentation_currency=q_currency,
                files=downloaded_files,
                integrity=integrity_report,
                status=q_status,
                notes=notes,
            )
            manifest.quarters[quarter_key] = q_report
            save_manifest(manifest_path, manifest)
            downloaded_quarters.append(quarter_key)
            _emit(on_event, "quarter_done", ticker=company.stock_code, report=q_report)

        save_manifest(manifest_path, manifest)
        if merge_package and export_markdown:
            target_quarter_keys = (
                [f"{y}-Q{p}" for y, p in quarters]
                if quarters
                else downloaded_quarters + skipped_quarters
            )
            try:
                pkg_path = build_ticker_analysis_package(
                    ticker_dir,
                    quarters=target_quarter_keys if len(target_quarter_keys) >= 2 else None,
                )
                if pkg_path is not None:
                    _emit(
                        on_event,
                        "analysis_package_created",
                        ticker=company.stock_code,
                        path=str(pkg_path),
                    )
            except Exception:
                pass
        expected_keys = (
            [f"{y}-Q{p}" for y, p in quarters]
            if quarters
            else [f"{y}-Q{p}" for y, p, _, _ in selected_quarters]
        )
        found_keys = {f"{y}-Q{p}" for y, p, _, _ in selected_quarters}
        missing_quarters = [k for k in expected_keys if k not in found_keys]
        _emit(
            on_event,
            "ticker_summary",
            ticker=company.stock_code,
            downloaded_quarters=downloaded_quarters,
            skipped_quarters=skipped_quarters,
            missing_quarters=missing_quarters,
        )
        return manifest
    finally:
        if own_client:
            client.close()


def download_many(
    tickers: list[str],
    **kwargs: Any,
) -> dict[str, TickerManifest | Exception]:
    """Birden fazla hisse senedini tek bir HTTP oturumu ve şirket önbelleği üzerinden indirir."""
    results: dict[str, TickerManifest | Exception] = {}
    cache_dir = Path(kwargs.get("cache_dir", "cache"))
    refresh_reg = bool(kwargs.pop("refresh_registry", False))

    with KapClient() as client:
        reg = BistRegistry(
            cache_path=cache_dir / "bist_companies.json",
            client=client.raw_client,
        )
        if refresh_reg:
            reg.load(force_refresh=True)

        for t in tickers:
            try:
                manifest = download_ticker(
                    ticker=t,
                    kap_client=client,
                    registry=reg,
                    **kwargs,
                )
                results[t] = manifest
            except Exception as exc:
                results[t] = exc
    return results
