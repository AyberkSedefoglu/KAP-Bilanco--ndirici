"""KAP Bildirim HTML DOM'undan sıfır veri kayıplı finansal tablo ayrıştırıcı."""

from __future__ import annotations

import copy
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from bs4 import BeautifulSoup, Tag

from kap_indir.equity_columns import (
    drop_empty_columns,
    is_equity_changes_table,
    normalize_equity_table,
)
from kap_indir.models import TableIntegrityReport, tr_upper
from kap_indir.summary import extract_quick_summary, render_quick_summary_markdown


def _parse_decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Parantez içi negatif sayılar: (1234) -> -1234
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1].strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        # Türkçe binlik nokta / ondalık virgül ihtimaline karşı yedek temizlik
        normalized = cleaned.replace(".", "").replace(",", ".")
        try:
            return Decimal(normalized)
        except InvalidOperation:
            return None


def _clean_text_with_breaks(el: Tag | None) -> str:
    if el is None:
        return ""
    for br in el.find_all("br"):
        br.replace_with(" ")
    text = el.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _extract_header_metadata(soup: BeautifulSoup) -> tuple[str, str]:
    currency = ""
    consolidation = "bilinmiyor"
    header_table = soup.find("table", class_="financial-header-table")
    if not header_table:
        return currency, consolidation

    for row in header_table.find_all("tr"):
        cells = row.find_all(["td", "th"])
        if len(cells) < 2:
            continue
        key = tr_upper(cells[0].get_text(" ", strip=True))
        val = cells[1].get_text(" ", strip=True)
        if "SUNUM PARA BİRİMİ" in key or "PARA BİRİMİ" in key:
            currency = val
        elif "FİNANSAL TABLO NİTELİĞİ" in key or "NİTELİĞİ" in key:
            val_up = tr_upper(val)
            if "KONSOLİDE OLMAYAN" in val_up or "SOLO" in val_up:
                consolidation = "solo"
            elif "KONSOLİDE" in val_up:
                consolidation = "konsolide"
    return currency, consolidation


_IGNORED_HEADER_CLASSES = frozenset(
    {
        "taxonomy-footnote-header",
        "taxonomy-field-name-cell",
        "taxonomy-field-title",
    }
)
_PERIOD_BANNER_DATE_RE = re.compile(r"\d{2}\.\d{2}\.\d{4}\s*-\s*\d{2}\.\d{2}\.\d{4}")


def _is_full_width_period_banner(text: str, colspan: int, value_col_count: int) -> bool:
    """Tam genişlikteki dönem başlık bandı hücrelerini (Önceki/Cari Dönem vb.) tanır."""
    if value_col_count <= 0 or colspan < value_col_count:
        return False
    text_up = tr_upper(text)
    return (
        "ÖNCEKİ DÖNEM" in text_up
        or "CARİ DÖNEM" in text_up
        or bool(_PERIOD_BANNER_DATE_RE.search(text))
    )


def _mark_occupied(
    occupied: set[tuple[int, int]],
    r_idx: int,
    c_idx: int,
    rowspan: int,
    colspan: int,
) -> None:
    for rr in range(r_idx, r_idx + rowspan):
        for cc in range(c_idx, c_idx + colspan):
            occupied.add((rr, cc))


def _extract_grid_headers(
    header_rows: list[Tag],
    value_col_count: int,
    *,
    context_only: bool,
) -> list[str]:
    grid: dict[tuple[int, int], str] = {}
    occupied: set[tuple[int, int]] = set()
    max_cols = 0

    for r_idx, row in enumerate(header_rows):
        c_idx = 0
        for cell in row.find_all(["td", "th"], recursive=False):
            classes = set(cell.get("class") or [])
            if context_only and "context-header" not in classes:
                continue

            while (r_idx, c_idx) in occupied:
                c_idx += 1

            colspan = int(cell.get("colspan") or cell.get("colSpan") or 1)
            rowspan = int(cell.get("rowspan") or cell.get("rowSpan") or 1)

            if not context_only and (classes & _IGNORED_HEADER_CLASSES):
                _mark_occupied(occupied, r_idx, c_idx, rowspan, colspan)
                c_idx += colspan
                continue

            tr_div = cell.find("div", class_="content-tr")
            text = _clean_text_with_breaks(tr_div if tr_div else cell)

            if not context_only and c_idx == 0 and colspan >= 3 and not text:
                _mark_occupied(occupied, r_idx, c_idx, rowspan, colspan)
                c_idx += colspan
                continue

            if not context_only and _is_full_width_period_banner(text, colspan, value_col_count):
                continue

            _mark_occupied(occupied, r_idx, c_idx, rowspan, colspan)
            if text:
                for rr in range(r_idx, r_idx + rowspan):
                    for cc in range(c_idx, c_idx + colspan):
                        grid[(rr, cc)] = text
            c_idx += colspan
            max_cols = max(max_cols, c_idx)

    if context_only:
        col_count = max(value_col_count, max_cols)
        start_col = 0
    else:
        start_col = max(0, max_cols - value_col_count)
        col_count = value_col_count

    headers: list[str] = []
    for out_idx in range(col_count):
        c_idx = start_col + out_idx
        parts: list[str] = []
        for r_idx in range(len(header_rows)):
            val = grid.get((r_idx, c_idx), "")
            if val and (not parts or parts[-1] != val):
                parts.append(val)
        headers.append(" - ".join(parts) if parts else f"Dönem {out_idx + 1}")

    return headers[:value_col_count]


def _extract_column_headers(header_rows: list[Tag], value_col_count: int) -> tuple[bool, list[str]]:
    """Çok satırlı (colspan/rowspan) finansal tablo başlıklarını düz sütun adlarına açar."""
    has_footnote_col = any(
        row.find("td", class_="taxonomy-footnote-header") is not None for row in header_rows
    )
    if not header_rows or value_col_count <= 0:
        return has_footnote_col, [f"Dönem {i + 1}" for i in range(value_col_count)]

    has_context_header = any(
        "context-header" in (cell.get("class") or [])
        for row in header_rows
        for cell in row.find_all(["td", "th"], recursive=False)
    )
    return has_footnote_col, _extract_grid_headers(
        header_rows, value_col_count, context_only=has_context_header
    )


def _has_any_raw_value(row: dict[str, Any]) -> bool:
    """Satırda en az bir boş olmayan ham değer ('0' dahil) olup olmadığını döner."""
    for val in row.get("values") or []:
        raw = val.get("raw")
        if raw is not None and str(raw).strip() != "":
            return True
    return False


def clean_empty_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tüm değerleri boş olan veri satırlarını ve boş kalan soyut başlık satırlarını temizler."""
    if not rows:
        return []

    keep = [False] * len(rows)
    for i, row in enumerate(rows):
        if not row.get("is_abstract"):
            keep[i] = _has_any_raw_value(row)

    has_nested_indents = any(int(r.get("indent", 0)) > 0 for r in rows)

    for i, row in enumerate(rows):
        if not row.get("is_abstract"):
            continue
        d = int(row.get("indent", 0))
        for j in range(i + 1, len(rows)):
            r_j = rows[j]
            d_j = int(r_j.get("indent", 0))
            if d_j < d:
                break
            if d_j == d:
                if r_j.get("is_abstract") or d > 0 or has_nested_indents:
                    break
            if not r_j.get("is_abstract") and keep[j]:
                keep[i] = True
                break

    return [row for i, row in enumerate(rows) if keep[i]]


def _parse_single_table(table: Tag, table_idx: int) -> dict[str, Any] | None:
    tbody = table.find("tbody") or table
    all_rows = tbody.find_all("tr", recursive=False)
    if not all_rows:
        return None

    header_rows: list[Tag] = []
    data_rows: list[Tag] = []
    seen_data = False
    for row in all_rows:
        if not seen_data and (
            row.find("td", class_="taxonomy-field-title") is None
            and row.find("td", class_="taxonomy-field-name-cell") is None
        ):
            header_rows.append(row)
        else:
            seen_data = True
            data_rows.append(row)

    if not data_rows:
        return None

    max_value_cols = 0
    parsed_rows: list[dict[str, Any]] = []

    for row in data_rows:
        row_classes = row.get("class") or []
        is_abstract = "abstract-row" in row_classes

        name_cell = row.find("td", class_="taxonomy-field-name-cell")
        concept_div = name_cell.find("div", class_="taxonomy-field-name") if name_cell else None
        concept_id = concept_div.get_text(strip=True).rstrip("|") if concept_div else ""

        title_cell = row.find("td", class_="taxonomy-field-title")
        if title_cell is None:
            continue

        tr_label_div = title_cell.find("div", class_="content-tr")
        label = (
            re.sub(r"\s+", " ", tr_label_div.get_text(" ", strip=True)).strip()
            if tr_label_div
            else ""
        )
        if not label:
            continue

        indent = len(title_cell.find_all("span", class_="space"))
        title_panel = title_cell.find("table", class_="taxonomy-title-panel")
        title_classes = title_panel.get("class") or [] if title_panel else []
        if "taxonomy-abstract-title" in title_classes:
            is_abstract = True

        is_total = (
            "totalLabel" in title_classes
            or "containsTotalLabel" in title_classes
            or "terseTotalLabel" in title_classes
        )

        fn_cell = row.find("td", class_="taxonomy-footnote-cell")
        fn_div = fn_cell.find("div", class_="taxonomy-footnote-value") if fn_cell else None
        footnote = fn_div.get_text(strip=True) if fn_div else ""

        value_cells = row.find_all("td", class_="taxonomy-context-value", recursive=False)
        values: list[dict[str, str | None]] = []
        for vc in value_cells:
            lbl = vc.find("div", class_="taxonomy-label-field")
            formatted = lbl.get_text(strip=True) if lbl else vc.get_text(strip=True)
            raw_title = lbl.get("title") if lbl else None
            lbl_classes = lbl.get("class") or [] if lbl else []
            if any(c in lbl_classes for c in ("totalLabel", "containsTotalLabel", "terseTotalLabel")):
                is_total = True
            values.append(
                {
                    "formatted": formatted,
                    "raw": str(raw_title).strip() if raw_title is not None else None,
                }
            )

        max_value_cols = max(max_value_cols, len(values))
        parsed_rows.append(
            {
                "concept_id": concept_id,
                "label": label,
                "indent": indent,
                "is_abstract": is_abstract,
                "is_total": is_total,
                "footnote": footnote,
                "values": values,
            }
        )

    if not parsed_rows:
        return None

    has_footnote_col, column_headers = _extract_header_metadata_and_cols(
        header_rows, max_value_cols
    )

    table_title = f"Tablo {table_idx}"
    for r in parsed_rows:
        if r["is_abstract"] and r["label"]:
            table_title = r["label"]
            break

    return {
        "index": table_idx,
        "title": table_title,
        "role_class": next(
            (c for c in (table.get("class") or []) if c.startswith("tbl_")), ""
        ),
        "has_footnote_column": has_footnote_col,
        "columns": column_headers,
        "rows": parsed_rows,
    }


def _extract_header_metadata_and_cols(
    header_rows: list[Tag], max_value_cols: int
) -> tuple[bool, list[str]]:
    return _extract_header_metadata_and_cols_impl(header_rows, max_value_cols)


def _extract_header_metadata_and_cols_impl(
    header_rows: list[Tag], max_value_cols: int
) -> tuple[bool, list[str]]:
    return _extract_column_headers(header_rows, max_value_cols)


def _find_total_row_value(
    tables: list[dict[str, Any]],
    candidate_labels: tuple[str, ...],
    prefer_total_col: bool = False,
) -> str | None:
    for table in tables:
        cols: list[str] = table.get("columns") or []
        target_col_idx = 0
        if prefer_total_col:
            for idx, col_name in enumerate(cols):
                if tr_upper(col_name).endswith("TOPLAM"):
                    target_col_idx = idx
                    break

        for row in table.get("rows") or []:
            lbl_up = tr_upper(row["label"]).strip()
            if lbl_up in candidate_labels:
                vals = row.get("values") or []
                if target_col_idx < len(vals):
                    val = vals[target_col_idx]
                    return val.get("raw") or val.get("formatted") or None
    return None


def _escape_md(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _clean_and_normalize_tables(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Boş satırları/başlıkları eler, özkaynak ve geniş tabloların sütunlarını temizler."""
    row_cleaned: list[dict[str, Any]] = []
    for table in tables:
        cleaned_rows = clean_empty_rows(table.get("rows") or [])
        if not cleaned_rows:
            continue
        row_cleaned.append({**table, "rows": cleaned_rows})

    normalized: list[dict[str, Any]] = []
    for table in row_cleaned:
        if is_equity_changes_table(table):
            norm_table = normalize_equity_table(table, row_cleaned)
        elif len(table.get("columns") or []) > 6:
            norm_table = drop_empty_columns(table)
        else:
            norm_table = table
        if norm_table.get("rows"):
            normalized.append(norm_table)
    return normalized


def _compute_integrity_report(
    tables: list[dict[str, Any]],
    currency: str,
    consolidation: str,
) -> TableIntegrityReport:
    total_rows = sum(len(t.get("rows") or []) for t in tables)
    warnings: list[str] = []
    if not currency:
        warnings.append("Sunum Para Birimi HTML başlığında bulunamadı.")
    if len(tables) == 0:
        warnings.append("HTML içinde financial-table bulunamadı.")
    elif total_rows < 15:
        warnings.append(f"Beklenenden az tablo satırı ayrıştırıldı ({total_rows}).")

    # Bilanço bütünlük kontrolü: standart şirket vs banka
    assets_raw = _find_total_row_value(
        tables, ("TOPLAM VARLIKLAR", "AKTİF TOPLAMI", "TOPLAM AKTİFLER"), prefer_total_col=False
    )
    liab_raw = _find_total_row_value(
        tables, ("TOPLAM KAYNAKLAR", "PASİF TOPLAMI", "TOPLAM PASİFLER"), prefer_total_col=False
    )

    if assets_raw is None and liab_raw is None:
        assets_raw = _find_total_row_value(
            tables, ("VARLIKLAR TOPLAMI",), prefer_total_col=True
        )
        liab_raw = _find_total_row_value(
            tables, ("YÜKÜMLÜLÜKLER TOPLAMI",), prefer_total_col=True
        )

    balance_matches: bool | None = None
    a_dec = _parse_decimal(assets_raw)
    l_dec = _parse_decimal(liab_raw)
    if a_dec is not None and l_dec is not None:
        balance_matches = a_dec == l_dec
        if not balance_matches:
            warnings.append(
                f"Bilanço denkliği sağlanmadı: Varlıklar={assets_raw}, Kaynaklar={liab_raw}"
            )

    return TableIntegrityReport(
        table_count=len(tables),
        total_rows=total_rows,
        presentation_currency=currency,
        consolidation_type=consolidation,
        total_assets_raw=assets_raw,
        total_liabilities_and_equity_raw=liab_raw,
        balance_sheet_matches=balance_matches,
        warnings=warnings,
    )


def render_markdown(
    metadata: dict[str, Any],
    integrity: TableIntegrityReport,
    tables: list[dict[str, Any]],
    quick_summary: dict[str, Any] | None = None,
) -> str:
    """Ayrıştırılmış finansal tabloları sıfır veri kayıplı Markdown belgesine dönüştürür."""
    lines: list[str] = []
    ticker = metadata.get("ticker", "")
    title = metadata.get("company_title", "")
    quarter_key = metadata.get("quarter_key", "")
    rule_type = metadata.get("rule_type", "")
    disclosure_index = metadata.get("disclosure_index", "")
    publish_date = metadata.get("publish_date", "")
    source_url = metadata.get("source_url", "")

    lines.append(f"# {ticker} — {quarter_key} ({rule_type}) Finansal Tablolar")
    lines.append("")
    lines.append(f"- **Şirket:** {title}")
    lines.append(f"- **KAP Bildirim No:** {disclosure_index}")
    lines.append(f"- **Yayın Tarihi:** {publish_date}")
    lines.append(f"- **Sunum Para Birimi:** {integrity.presentation_currency or 'Belirtilmemiş'}")
    lines.append(f"- **Finansal Tablo Niteliği:** {integrity.consolidation_type}")
    if source_url:
        lines.append(f"- **KAP Bildirim Kaynağı:** {source_url}")

    if integrity.balance_sheet_matches is True:
        lines.append(
            f"- **Bilanço Bütünlük Kontrolü:** DOĞRULANDI "
            f"(Aktif = {integrity.total_assets_raw}, Pasif = {integrity.total_liabilities_and_equity_raw})"
        )
    elif integrity.balance_sheet_matches is False:
        lines.append(
            f"- **Bilanço Bütünlük Kontrolü:** UYARI — UYUŞMAZLIK "
            f"(Aktif = {integrity.total_assets_raw}, Pasif = {integrity.total_liabilities_and_equity_raw})"
        )
    else:
        lines.append("- **Bilanço Bütünlük Kontrolü:** Otomatik karşılaştırılamadı (manuel PDF doğrulaması önerilir)")

    if integrity.warnings:
        lines.append(f"- **Uyarılar:** {'; '.join(integrity.warnings)}")

    lines.append("")

    resolved_summary = (
        quick_summary
        if quick_summary is not None
        else extract_quick_summary(
            tables, metadata, presentation_currency=integrity.presentation_currency
        )
    )
    summary_md = render_quick_summary_markdown(resolved_summary).strip()
    if summary_md:
        lines.append(summary_md)
        lines.append("")

    for table in tables:
        lines.append(f"## {table['title']}")
        lines.append("")
        cols: list[str] = table["columns"]
        has_fn = any(r.get("footnote") for r in table["rows"])

        header_cells = ["Kalem"]
        if has_fn:
            header_cells.append("Dipnot")
        header_cells.extend(_escape_md(c) for c in cols)

        align_cells = [":---"]
        if has_fn:
            align_cells.append(":---:")
        align_cells.extend(["---:" for _ in cols])

        lines.append("| " + " | ".join(header_cells) + " |")
        lines.append("| " + " | ".join(align_cells) + " |")

        for row in table["rows"]:
            indent_prefix = "— " * min(int(row.get("indent", 0)), 6)
            label_text = _escape_md(row["label"])
            if row.get("is_total") or row.get("is_abstract"):
                label_cell = f"**{indent_prefix}{label_text}**"
            else:
                label_cell = f"{indent_prefix}{label_text}"

            row_cells = [label_cell]
            if has_fn:
                row_cells.append(_escape_md(row.get("footnote", "")))

            vals = row.get("values") or []
            for idx in range(len(cols)):
                if idx < len(vals):
                    fmt = vals[idx].get("formatted") or ""
                    cell_txt = _escape_md(fmt) if fmt else ""
                    if row.get("is_total") and cell_txt:
                        cell_txt = f"**{cell_txt}**"
                    row_cells.append(cell_txt)
                else:
                    row_cells.append("")

            lines.append("| " + " | ".join(row_cells) + " |")

        lines.append("")

    return "\n".join(lines)


def parse_financial_tables(
    html: str,
    metadata: dict[str, Any],
) -> tuple[dict[str, Any], str, TableIntegrityReport]:
    """KAP Bildirim HTML DOM'undan finansal tabloları ayrıştırır, doğrular ve JSON+MD üretir."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["script", "style"]):
        tag.decompose()

    currency, consolidation = _extract_header_metadata(soup)
    raw_tables: list[dict[str, Any]] = []

    for idx, tbl in enumerate(soup.find_all("table", class_="financial-table"), start=1):
        parsed = _parse_single_table(tbl, idx)
        if parsed is not None:
            raw_tables.append(parsed)

    tables = _clean_and_normalize_tables(raw_tables)
    report = _compute_integrity_report(tables, currency, consolidation)
    quick_summary = extract_quick_summary(tables, metadata, presentation_currency=currency)

    json_payload = {
        "schema_version": "1.0",
        "metadata": {
            **metadata,
            "presentation_currency": currency,
            "consolidation_type": consolidation,
        },
        "integrity": report.to_dict(),
        "quick_summary": quick_summary,
        "tables": tables,
    }
    markdown_text = render_markdown(metadata, report, tables, quick_summary=quick_summary)
    return json_payload, markdown_text, report


def reprocess_json_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Mevcut Tablolar.json yükünü temizlik, özkaynak eşleme ve hızlı özet ile yeniden işler."""
    metadata = copy.deepcopy(dict(payload.get("metadata") or {}))
    old_integrity = payload.get("integrity") or {}
    currency = str(
        metadata.get("presentation_currency")
        or old_integrity.get("presentation_currency")
        or ""
    )
    consolidation = str(
        metadata.get("consolidation_type")
        or old_integrity.get("consolidation_type")
        or "bilinmiyor"
    )
    metadata["presentation_currency"] = currency
    metadata["consolidation_type"] = consolidation

    tables = _clean_and_normalize_tables(copy.deepcopy(list(payload.get("tables") or [])))
    report = _compute_integrity_report(tables, currency, consolidation)
    quick_summary = extract_quick_summary(tables, metadata, presentation_currency=currency)

    updated_payload = {
        "schema_version": str(payload.get("schema_version", "1.0")),
        "metadata": metadata,
        "integrity": report.to_dict(),
        "quick_summary": quick_summary,
        "tables": tables,
    }
    updated_markdown = render_markdown(
        metadata, report, tables, quick_summary=quick_summary
    )
    return updated_payload, updated_markdown
