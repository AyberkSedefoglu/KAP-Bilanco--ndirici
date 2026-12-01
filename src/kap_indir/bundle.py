"""Çok dönemli finansal rapor birleştirme ve otomatik LTM (Son 12 Ay) hesaplama modülü."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from kap_indir.models import tr_upper

_PERIOD_RE = re.compile(
    r"(?:^|[^0-9A-Za-z])((?:19|20)\d{2})[-_]Q([1-4])(?:$|[^0-9A-Za-z])",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^(#{1,6})(\s+.*)$")
_DATE_RANGE_RE = re.compile(r"(\d{2}\.\d{2}\.\d{4})\s*-\s*(\d{2}\.\d{2}\.\d{4})")
_CURRENCY_NUM_RE = re.compile(r"([0-9][0-9\.]*)")

_CAPEX_COMBINED_CONCEPT = (
    "kap-fr_PurchaseOfPropertyPlantEquipmentAndIntangibleAssetsClassifiedAsInvestingActivities"
)
_CAPEX_PPE_CONCEPT = (
    "ifrs-full_PurchaseOfPropertyPlantEquipmentClassifiedAsInvestingActivities"
)
_CAPEX_INTANGIBLE_CONCEPT = (
    "ifrs-full_PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"
)


@dataclass(slots=True)
class _PeriodEntry:
    """Birleştirme sırasında tek bir döneme ait çözümlenmiş dosya ve meta veriler."""

    md_path: Path
    json_path: Path | None
    json_payload: dict[str, Any] | None
    period_key: str
    year: int | None
    period: int | None
    sort_order: int
    content: str


@dataclass(frozen=True, slots=True)
class _MetricSpec:
    """LTM akış kalemi arama tanımı."""

    name: str
    table_kind: str  # "income" | "cashflow"
    concept_ids: tuple[str, ...]
    label_fallbacks: tuple[str, ...]
    excluded_concept_prefixes: tuple[str, ...] = ()


_LTM_METRIC_SPECS: tuple[_MetricSpec, ...] = (
    _MetricSpec(
        name="Hasılat",
        table_kind="income",
        concept_ids=("ifrs-full_Revenue", "kap-fr_Revenue"),
        label_fallbacks=("HASILAT", "SATIŞ GELİRLERİ"),
    ),
    _MetricSpec(
        name="Brüt Kâr",
        table_kind="income",
        concept_ids=(
            "ifrs-full_GrossProfit",
            "kap-fr_GrossProfitLossFromCommercialOperations",
            "kap-fr_GrossProfitLossFromOperatingActivitiesForBankingSector",
        ),
        label_fallbacks=(
            "BRÜT KAR (ZARAR)",
            "BRÜT KÂR (ZARAR)",
            "TİCARİ FAALİYETLERDEN BRÜT KAR (ZARAR)",
            "FAALİYET BRÜT KÂRI",
        ),
    ),
    _MetricSpec(
        name="Esas Faaliyet Kârı",
        table_kind="income",
        concept_ids=("ifrs-full_ProfitLossFromOperatingActivities",),
        label_fallbacks=(
            "ESAS FAALİYET KARI (ZARARI)",
            "ESAS FAALİYET KÂRI (ZARARI)",
        ),
    ),
    _MetricSpec(
        name="Dönem Net Kârı (Ana Ortaklık)",
        table_kind="income",
        concept_ids=(
            "ifrs-full_ProfitLossAttributableToOwnersOfParent",
            "ifrs-full_ProfitLoss",
        ),
        label_fallbacks=(
            "ANA ORTAKLIK PAYLARI",
            "DÖNEM NET KARI (ZARARI)",
            "DÖNEM NET KARI VEYA ZARARI",
            "DÖNEM KARI (ZARARI)",
        ),
        excluded_concept_prefixes=("ifrs-full_ComprehensiveIncome",),
    ),
    _MetricSpec(
        name="Parasal Pozisyon Kazanç/Kaybı",
        table_kind="income",
        concept_ids=("ifrs-full_GainsLossesOnNetMonetaryPosition",),
        label_fallbacks=(
            "NET PARASAL POZİSYON KAZANÇLARI (KAYIPLARI)",
            "PARASAL POZİSYON KAZANÇ/KAYBI",
            "PARASAL POZİSYON KAZANÇLARI (KAYIPLARI)",
        ),
    ),
    _MetricSpec(
        name="Amortisman ve İtfa Gideri",
        table_kind="cashflow",
        concept_ids=("ifrs-full_AdjustmentsForDepreciationAndAmortisationExpense",),
        label_fallbacks=(
            "AMORTİSMAN VE İTFA GİDERİ İLE İLGİLİ DÜZELTMELER",
            "AMORTİSMAN VE İTFA GİDERİ",
        ),
    ),
    _MetricSpec(
        name="Yatırım Harcamaları (CAPEX)",
        table_kind="cashflow",
        concept_ids=(_CAPEX_COMBINED_CONCEPT,),
        label_fallbacks=(
            "MADDİ VE MADDİ OLMAYAN DURAN VARLIKLARIN ALIMINDAN KAYNAKLANAN NAKİT ÇIKIŞLARI",
            "YATIRIM HARCAMALARI (CAPEX)",
            "YATIRIM HARCAMALARI",
        ),
    ),
    _MetricSpec(
        name="İşletme Faaliyetlerinden Nakit Akışı",
        table_kind="cashflow",
        concept_ids=(
            "ifrs-full_CashFlowsFromUsedInOperatingActivities",
            "kap-fr_CashFlowsFromUsedInBankingOperations",
        ),
        label_fallbacks=(
            "İŞLETME FAALİYETLERİNDEN NAKİT AKIŞLARI",
            "İŞLETME FAALİYETLERİNDEN KAYNAKLANAN NAKİT AKIŞLARI",
            "BANKACILIK FAALİYETLERİNDEN KAYNAKLANAN NET NAKİT AKIŞI",
        ),
    ),
)


def _parse_period_from_text(text: str) -> tuple[int, int, str] | None:
    match = _PERIOD_RE.search(text)
    if not match:
        return None
    year = int(match.group(1))
    period = int(match.group(2))
    return year, period, f"{year}-Q{period}"


def _parse_period_from_json(payload: dict[str, Any] | None) -> tuple[int, int, str] | None:
    if not isinstance(payload, dict):
        return None
    meta = payload.get("metadata")
    if not isinstance(meta, dict):
        return None
    year = meta.get("year")
    period = meta.get("period")
    if isinstance(year, int) and isinstance(period, int) and 1 <= period <= 4:
        return year, period, f"{year}-Q{period}"
    qkey = str(meta.get("quarter_key") or "")
    return _parse_period_from_text(qkey)


def _infer_period_info(
    md_path: Path,
    md_content: str,
    json_payload: dict[str, Any] | None = None,
) -> tuple[int | None, int | None, str]:
    """Dosya adı, üst klasör, Markdown başlığı ve JSON üst verisinden dönem anahtarı çıkarır."""
    for candidate in (md_path.name, md_path.parent.name):
        parsed = _parse_period_from_text(candidate)
        if parsed is not None:
            return parsed[0], parsed[1], parsed[2]

    header_slice = "\n".join(md_content.splitlines()[:15])
    parsed = _parse_period_from_text(header_slice)
    if parsed is not None:
        return parsed[0], parsed[1], parsed[2]

    parsed = _parse_period_from_json(json_payload)
    if parsed is not None:
        return parsed[0], parsed[1], parsed[2]

    return None, None, "Bilinmeyen Dönem"


def _load_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _resolve_sibling_json(md_path: Path) -> Path | None:
    if md_path.name.endswith("_Tablolar.md"):
        candidate = md_path.with_name(
            md_path.name[: -len("_Tablolar.md")] + "_Tablolar.json"
        )
        if candidate.is_file():
            return candidate
    fallback = md_path.with_suffix(".json")
    if fallback.is_file():
        return fallback
    return None


def _parse_decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    cleaned = str(raw).strip()
    if not cleaned or cleaned in ("-", "—", "–"):
        return None
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1].strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        normalized = cleaned.replace(".", "").replace(",", ".")
        try:
            return Decimal(normalized)
        except InvalidOperation:
            return None


def _parse_currency_spec(currency: str) -> tuple[Decimal, str]:
    """Sunum para biriminden (çarpan, temel para birimi) ikilisini döndürür."""
    cleaned = tr_upper(currency or "").strip()
    if not cleaned:
        return Decimal("1"), ""

    multiplier = Decimal("1")
    num_match = _CURRENCY_NUM_RE.search(cleaned)
    if num_match:
        digits = num_match.group(1).replace(".", "")
        if digits.isdigit():
            multiplier = Decimal(digits)
    elif "MİLYON" in cleaned or "MILLION" in cleaned:
        multiplier = Decimal("1000000")
    elif "BİN" in cleaned or "THOUSAND" in cleaned:
        multiplier = Decimal("1000")

    base = _CURRENCY_NUM_RE.sub("", cleaned)
    for token in ("MİLYON", "MILLION", "BİN", "THOUSAND"):
        base = base.replace(token, "")
    base = re.sub(r"\s+", " ", base).strip()
    if base in ("TRY", "TÜRK LİRASI"):
        base = "TL"
    return multiplier, base


def _get_presentation_currency(payload: dict[str, Any]) -> str:
    meta = payload.get("metadata") or {}
    integrity = payload.get("integrity") or {}
    curr = meta.get("presentation_currency") or integrity.get("presentation_currency") or ""
    return str(curr).strip()


def _find_table(payload: dict[str, Any], kind: str) -> dict[str, Any] | None:
    tables = payload.get("tables")
    if not isinstance(tables, list):
        return None

    if kind == "income":
        for tbl in tables:
            if "3100" in str(tbl.get("role_class") or ""):
                return tbl
        for tbl in tables:
            title_up = tr_upper(str(tbl.get("title") or ""))
            if "KAR VEYA ZARAR" in title_up and "KAPSAMLI" not in title_up:
                return tbl
        for tbl in tables:
            title_up = tr_upper(str(tbl.get("title") or ""))
            if "KAR VEYA ZARAR" in title_up or "GELİR TABLOSU" in title_up:
                return tbl
        return None

    if kind == "cashflow":
        for tbl in tables:
            rc = str(tbl.get("role_class") or "")
            if "5200" in rc or "5100" in rc:
                return tbl
        for tbl in tables:
            title_up = tr_upper(str(tbl.get("title") or ""))
            if "NAKİT AKIŞ" in title_up:
                return tbl
        return None

    return None


def _column_span_days(header: str) -> int | None:
    match = _DATE_RANGE_RE.search(header)
    if not match:
        return None
    try:
        start = date(
            int(match.group(1)[6:10]),
            int(match.group(1)[3:5]),
            int(match.group(1)[0:2]),
        )
        end = date(
            int(match.group(2)[6:10]),
            int(match.group(2)[3:5]),
            int(match.group(2)[0:2]),
        )
        return (end - start).days
    except ValueError:
        return None


def _is_standalone_quarter_col(header: str, max_span: int | None) -> bool:
    up = tr_upper(header)
    if "3 AYLIK" in up or "3 AY" in up or re.search(r"\b3A\b", up):
        return True
    span = _column_span_days(header)
    if span is not None and max_span is not None and max_span > 120 and span <= 105:
        return True
    return False


def _select_interim_columns(columns: list[str]) -> tuple[int, int | None]:
    """Ara dönem tablosunda kümülatif cari yıl ve kümülatif önceki yıl sütun indekslerini seçer."""
    if not columns:
        return 0, None
    if len(columns) == 1:
        return 0, None

    spans = [s for s in (_column_span_days(c) for c in columns) if s is not None]
    max_span = max(spans) if spans else None
    cumulative_indices = [
        idx for idx, col in enumerate(columns) if not _is_standalone_quarter_col(col, max_span)
    ]
    if not cumulative_indices:
        cumulative_indices = list(range(len(columns)))

    curr_idx = cumulative_indices[0]
    for idx in cumulative_indices:
        if "CARİ" in tr_upper(columns[idx]):
            curr_idx = idx
            break

    prev_idx: int | None = None
    for idx in cumulative_indices:
        if idx == curr_idx:
            continue
        if "ÖNCEKİ" in tr_upper(columns[idx]):
            prev_idx = idx
            break

    if prev_idx is None:
        for idx in cumulative_indices:
            if idx != curr_idx:
                prev_idx = idx
                break

    if prev_idx is None and len(columns) >= 2:
        prev_idx = 1 if curr_idx != 1 else (2 if len(columns) > 2 else None)

    return curr_idx, prev_idx


def _select_fy_column(columns: list[str]) -> int:
    """Yıllık (FY) tablosunda cari yıl sütun indeksini seçer."""
    for idx, col in enumerate(columns):
        up = tr_upper(col)
        if "CARİ" in up and "3 AYLIK" not in up:
            return idx
    return 0


def _extract_cell_decimal(row: dict[str, Any], col_idx: int) -> Decimal | None:
    vals = row.get("values") or []
    if col_idx < 0 or col_idx >= len(vals):
        return None
    cell = vals[col_idx]
    if not isinstance(cell, dict):
        return _parse_decimal(str(cell))
    raw = cell.get("raw")
    parsed = _parse_decimal(raw)
    if parsed is not None:
        return parsed
    return _parse_decimal(cell.get("formatted"))


def _extract_metric_value(
    table: dict[str, Any] | None,
    spec: _MetricSpec,
    col_idx: int | None,
) -> Decimal | None:
    if table is None or col_idx is None:
        return None
    rows = table.get("rows") or []

    # 1. XBRL concept_id öncelik sırasıyla eşleştir
    for target_cid in spec.concept_ids:
        for row in rows:
            raw_cid = str(row.get("concept_id") or "")
            base_cid = raw_cid.split("|", 1)[0].strip()
            if base_cid == target_cid:
                val = _extract_cell_decimal(row, col_idx)
                if val is not None:
                    return val

    # 2. CAPEX için kombine satır boşsa maddi + maddi olmayan duran varlık alımlarını topla
    if spec.name == "Yatırım Harcamaları (CAPEX)":
        ppe_val = _find_by_concept(rows, _CAPEX_PPE_CONCEPT, col_idx)
        int_val = _find_by_concept(rows, _CAPEX_INTANGIBLE_CONCEPT, col_idx)
        if ppe_val is not None or int_val is not None:
            return (ppe_val or Decimal("0")) + (int_val or Decimal("0"))

    # 3. Etiket yedeği (sentetik veya concept_id içermeyen JSON'lar için)
    for target_label in spec.label_fallbacks:
        for row in rows:
            raw_cid = str(row.get("concept_id") or "").split("|", 1)[0].strip()
            if spec.excluded_concept_prefixes and any(
                raw_cid.startswith(pfx) for pfx in spec.excluded_concept_prefixes
            ):
                continue
            label_up = tr_upper(str(row.get("label") or "")).strip()
            if label_up == target_label:
                val = _extract_cell_decimal(row, col_idx)
                if val is not None:
                    return val

    return None


def _find_by_concept(
    rows: list[dict[str, Any]], concept_id: str, col_idx: int
) -> Decimal | None:
    for row in rows:
        base_cid = str(row.get("concept_id") or "").split("|", 1)[0].strip()
        if base_cid == concept_id:
            val = _extract_cell_decimal(row, col_idx)
            if val is not None:
                return val
    return None


def _format_decimal(value: Decimal | None) -> str:
    if value is None:
        return "—"
    if value == 0:
        value = Decimal("0")
    if value == value.to_integral_value():
        sign = "-" if value < 0 else ""
        int_part = f"{abs(int(value)):,}".replace(",", ".")
        return f"{sign}{int_part}"

    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sign = "-" if rounded < 0 else ""
    abs_str = f"{abs(rounded):.2f}"
    whole_str, frac_str = abs_str.split(".")
    whole_fmt = f"{int(whole_str):,}".replace(",", ".")
    return f"{sign}{whole_fmt},{frac_str}"


def _format_pct(value: Decimal | None) -> str:
    if value is None:
        return "—"
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rounded == 0:
        rounded = Decimal("0.00")
    return f"{rounded:.2f}%".replace(".", ",")


def _find_ltm_pair(
    json_by_yp: dict[tuple[int, int], dict[str, Any]],
) -> tuple[tuple[int, int], dict[str, Any], tuple[int, int], dict[str, Any]] | None:
    """En güncel (Y, P in {1,2,3}) ara dönem ile (Y-1, 4) yıllık çiftini bulur."""
    candidates = sorted(
        ((y, p) for (y, p) in json_by_yp if p in (1, 2, 3) and (y - 1, 4) in json_by_yp),
        reverse=True,
    )
    if not candidates:
        return None
    interim_yp = candidates[0]
    fy_yp = (interim_yp[0] - 1, 4)
    return interim_yp, json_by_yp[interim_yp], fy_yp, json_by_yp[fy_yp]


def _render_ltm_section(
    json_by_yp: dict[tuple[int, int], dict[str, Any]],
) -> list[str]:
    """Uygun ara dönem + önceki yıllık çifti varsa LTM (Son 12 Ay) özet bölümünü üretir."""
    pair = _find_ltm_pair(json_by_yp)
    if pair is None:
        return []

    (y_curr, p_curr), interim_json, (y_fy, _), fy_json = pair
    q_curr_key = f"{y_curr}-Q{p_curr}"
    fy_prev_key = f"{y_fy}-Q4"
    q_prev_yoy_key = f"{y_curr - 1}-Q{p_curr}"

    interim_curr_str = _get_presentation_currency(interim_json)
    fy_curr_str = _get_presentation_currency(fy_json)
    interim_mult, interim_base = _parse_currency_spec(interim_curr_str)
    fy_mult, fy_base = _parse_currency_spec(fy_curr_str)

    lines: list[str] = [
        "## LTM (Son 12 Ay) Otomatik Hesaplama Özeti",
        "",
    ]

    if interim_base and fy_base and interim_base != fy_base:
        lines.append(
            f"- **Not:** Sunum para birimleri farklı olduğu için "
            f"(`{interim_curr_str}` vs `{fy_curr_str}`) otomatik LTM hesaplaması atlandı."
        )
        lines.append("")
        return lines

    target_mult = interim_mult
    target_currency_label = interim_curr_str or fy_curr_str or "Rapor Birimi"
    interim_scale = Decimal("1")
    fy_scale = fy_mult / target_mult

    interim_is = _find_table(interim_json, "income")
    interim_cf = _find_table(interim_json, "cashflow")
    fy_is = _find_table(fy_json, "income")
    fy_cf = _find_table(fy_json, "cashflow")

    is_curr_col, is_prev_col = (
        _select_interim_columns(list(interim_is.get("columns") or []))
        if interim_is
        else (0, None)
    )
    cf_curr_col, cf_prev_col = (
        _select_interim_columns(list(interim_cf.get("columns") or []))
        if interim_cf
        else (0, None)
    )
    fy_is_col = _select_fy_column(list(fy_is.get("columns") or [])) if fy_is else 0
    fy_cf_col = _select_fy_column(list(fy_cf.get("columns") or [])) if fy_cf else 0

    lines.append(f"- **Formül:** `LTM = {q_curr_key} + {fy_prev_key} - {q_prev_yoy_key}`")
    lines.append(f"- **Ortak Birim:** {target_currency_label}")
    if interim_curr_str and fy_curr_str and interim_curr_str != fy_curr_str:
        lines.append(
            f"- **Birim Ölçekleme:** `{fy_prev_key}` ({fy_curr_str}) verileri "
            f"`{target_currency_label}` birimine ölçeklenmiştir."
        )
    lines.append("")

    lines.append(
        f"| Kalem | Cari Ara Dönem ({q_curr_key}) | Önceki Yıllık ({fy_prev_key}) | "
        f"Önceki Yıl Aynı Ara Dönem ({q_prev_yoy_key}) | LTM (Son 12 Ay) |"
    )
    lines.append("| :--- | ---: | ---: | ---: | ---: |")

    ltm_values: dict[str, Decimal | None] = {}
    for spec in _LTM_METRIC_SPECS:
        if spec.table_kind == "income":
            t_interim, col_c, col_p = interim_is, is_curr_col, is_prev_col
            t_fy, col_f = fy_is, fy_is_col
        else:
            t_interim, col_c, col_p = interim_cf, cf_curr_col, cf_prev_col
            t_fy, col_f = fy_cf, fy_cf_col

        v_curr_raw = _extract_metric_value(t_interim, spec, col_c)
        v_fy_raw = _extract_metric_value(t_fy, spec, col_f)
        v_prev_raw = _extract_metric_value(t_interim, spec, col_p)

        v_curr = v_curr_raw * interim_scale if v_curr_raw is not None else None
        v_fy = v_fy_raw * fy_scale if v_fy_raw is not None else None
        v_prev = v_prev_raw * interim_scale if v_prev_raw is not None else None

        ltm_val: Decimal | None = None
        if v_curr is not None and v_fy is not None and v_prev is not None:
            ltm_val = v_curr + v_fy - v_prev

        ltm_values[spec.name] = ltm_val
        lines.append(
            f"| {spec.name} | {_format_decimal(v_curr)} | {_format_decimal(v_fy)} | "
            f"{_format_decimal(v_prev)} | **{_format_decimal(ltm_val)}** |"
        )

    ltm_rev = ltm_values.get("Hasılat")
    ltm_gp = ltm_values.get("Brüt Kâr")
    ltm_ebit = ltm_values.get("Esas Faaliyet Kârı")
    ltm_net = ltm_values.get("Dönem Net Kârı (Ana Ortaklık)")
    ltm_da = ltm_values.get("Amortisman ve İtfa Gideri")
    ltm_cfo = ltm_values.get("İşletme Faaliyetlerinden Nakit Akışı")
    ltm_capex = ltm_values.get("Yatırım Harcamaları (CAPEX)")

    ltm_ebitda = (
        ltm_ebit + ltm_da if (ltm_ebit is not None and ltm_da is not None) else None
    )
    ltm_fcf = (
        ltm_cfo - abs(ltm_capex)
        if (ltm_cfo is not None and ltm_capex is not None)
        else None
    )

    lines.append(
        f"| **LTM FAVÖK (EFK + Amortisman ve İtfa)** | — | — | — | **{_format_decimal(ltm_ebitda)}** |"
    )
    lines.append(
        f"| **LTM Serbest Nakit Akışı (FCF = CFO - \\|CAPEX\\|)** | — | — | — | **{_format_decimal(ltm_fcf)}** |"
    )

    def _margin(num: Decimal | None) -> Decimal | None:
        if num is None or ltm_rev is None or ltm_rev == 0:
            return None
        return (num / ltm_rev) * Decimal("100")

    lines.append("")
    lines.append("### LTM Kârlılık Marjları")
    lines.append("")
    lines.append("| Oran | Değer |")
    lines.append("| :--- | ---: |")
    lines.append(f"| LTM Brüt Kâr Marjı (%) | {_format_pct(_margin(ltm_gp))} |")
    lines.append(f"| LTM EFK Marjı (%) | {_format_pct(_margin(ltm_ebit))} |")
    lines.append(f"| LTM FAVÖK Marjı (%) | {_format_pct(_margin(ltm_ebitda))} |")
    lines.append(f"| LTM Net Kâr Marjı (%) | {_format_pct(_margin(ltm_net))} |")
    lines.append("")
    return lines


def _demote_markdown_headings(content: str) -> str:
    """Dönem içi Markdown başlıklarını 1 seviye aşağı kaydırır (# -> ##)."""
    out_lines: list[str] = []
    in_fence = False
    for line in content.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            out_lines.append(line)
            continue
        if not in_fence:
            match = _HEADING_RE.match(line)
            if match:
                hashes, rest = match.groups()
                new_level = min(len(hashes) + 1, 6)
                out_lines.append("#" * new_level + rest)
                continue
        out_lines.append(line)
    return "\n".join(out_lines).strip()


def merge_analysis_package(
    md_paths: list[Path],
    output_path: Path,
    ticker: str = "",
    company_title: str = "",
    json_paths: list[Path] | None = None,
) -> Path:
    """Birden fazla döneme ait Tablolar.md dosyasını tek Analiz_Paketi.md belgesinde birleştirir."""
    if not md_paths:
        raise ValueError("En az bir Markdown (.md) dosya yolu verilmelidir.")

    normalized_mds = [Path(p) for p in md_paths]
    for path in normalized_mds:
        if not path.exists():
            raise FileNotFoundError(f"Markdown dosyası bulunamadı: {path}")

    json_by_yp: dict[tuple[int, int], dict[str, Any]] = {}
    if json_paths is not None:
        for jp in json_paths:
            j_path = Path(jp)
            if j_path.is_file():
                payload = _load_json_safe(j_path)
                if payload is not None:
                    parsed = _parse_period_from_json(payload)
                    if parsed is None:
                        parsed = _parse_period_from_text(
                            j_path.name
                        ) or _parse_period_from_text(j_path.parent.name)
                    if parsed is not None:
                        json_by_yp.setdefault((parsed[0], parsed[1]), payload)

    entries: list[_PeriodEntry] = []
    for idx, md_path in enumerate(normalized_mds):
        content = md_path.read_text(encoding="utf-8")
        matched_json_path: Path | None = None
        matched_payload: dict[str, Any] | None = None

        if json_paths is None:
            sibling = _resolve_sibling_json(md_path)
            if sibling is not None:
                matched_json_path = sibling
                matched_payload = _load_json_safe(sibling)
            year, period, period_key = _infer_period_info(
                md_path, content, matched_payload
            )
            if matched_payload is not None and year is not None and period is not None:
                json_by_yp.setdefault((year, period), matched_payload)
        else:
            year, period, period_key = _infer_period_info(md_path, content, None)
            if year is not None and period is not None and (year, period) in json_by_yp:
                matched_payload = json_by_yp[(year, period)]
            elif idx < len(json_paths):
                cand = Path(json_paths[idx])
                if cand.is_file():
                    matched_json_path = cand
                    matched_payload = _load_json_safe(cand)
                    if year is None or period is None:
                        year, period, period_key = _infer_period_info(
                            md_path, content, matched_payload
                        )

        entries.append(
            _PeriodEntry(
                md_path=md_path,
                json_path=matched_json_path,
                json_payload=matched_payload,
                period_key=period_key,
                year=year,
                period=period,
                sort_order=idx,
                content=content,
            )
        )

    # En yeniden en eskiye sırala; bilinmeyenleri ve eşitlikleri göreli sırada koru
    entries.sort(
        key=lambda e: (
            (0, -e.year, -e.period)
            if (e.year is not None and e.period is not None)
            else (1, 0, 0)
        )
    )

    resolved_title = company_title.strip()
    if not resolved_title:
        for entry in entries:
            if entry.json_payload:
                meta_title = str(
                    (entry.json_payload.get("metadata") or {}).get("company_title") or ""
                ).strip()
                if meta_title:
                    resolved_title = meta_title
                    break

    clean_ticker = ticker.strip().upper()
    doc_title = (
        f"# {clean_ticker} — Birleşik Finansal Analiz Paketi"
        if clean_ticker
        else "# Birleşik Finansal Analiz Paketi"
    )
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    lines: list[str] = [doc_title, ""]
    if resolved_title:
        lines.append(f"- **Şirket:** {resolved_title}")
    lines.append(f"- **Oluşturulma Zamanı:** {generated_at}")
    lines.append(f"- **Dönem Sayısı:** {len(entries)}")
    lines.append("")
    lines.append("## Dahil Edilen Dönemler ve Kaynak Dosyalar")
    lines.append("")
    for idx, entry in enumerate(entries, start=1):
        lines.append(
            f"- **Dönem {idx} ({entry.period_key}):** `{entry.md_path.name}` "
            f"(`{entry.md_path}`)"
        )
    lines.append("")

    if json_by_yp:
        ltm_lines = _render_ltm_section(json_by_yp)
        if ltm_lines:
            lines.extend(ltm_lines)

    for idx, entry in enumerate(entries, start=1):
        lines.append("---")
        lines.append("")
        lines.append(f"<!-- DÖNEM {idx}: {entry.period_key} -->")
        lines.append(f"## DÖNEM {idx}: {entry.period_key}")
        lines.append("")
        lines.append(_demote_markdown_headings(entry.content))
        lines.append("")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out.with_name(f"{out.name}.part")
    tmp_path.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp_path, out)
    return out


def build_ticker_analysis_package(
    ticker_dir: Path,
    quarters: list[str] | None = None,
    output_path: Path | None = None,
) -> Path | None:
    """Bir hisse klasöründeki çeyrek tabloları tarayıp Analiz_Paketi.md üretir."""
    base_dir = Path(ticker_dir)
    if not base_dir.is_dir():
        return None

    allowed_quarters: set[str] | None = None
    if quarters is not None:
        allowed_quarters = {q.strip().upper() for q in quarters if q.strip()}

    candidates: list[tuple[tuple[int, int], str, Path]] = []
    for md_path in sorted(base_dir.glob("*/*_Tablolar.md")):
        if not md_path.is_file():
            continue
        q_dir_name = md_path.parent.name
        parsed = _parse_period_from_text(q_dir_name) or _parse_period_from_text(
            md_path.name
        )
        if parsed is not None:
            year, period, q_key = parsed
        else:
            year, period, q_key = 0, 0, q_dir_name

        if allowed_quarters is not None:
            if q_key.upper() not in allowed_quarters and q_dir_name.upper() not in allowed_quarters:
                continue

        candidates.append(((year, period), q_key, md_path))

    if len(candidates) < 2:
        return None

    candidates.sort(key=lambda item: (item[0][0], item[0][1], item[1]), reverse=True)
    selected_quarters = [item[1] for item in candidates]
    selected_mds = [item[2] for item in candidates]

    ticker = base_dir.name.strip().upper()
    company_title = ""
    manifest_path = base_dir / "manifest.json"
    if manifest_path.is_file():
        manifest_data = _load_json_safe(manifest_path)
        if manifest_data:
            ticker = str(manifest_data.get("ticker") or ticker).strip().upper()
            company_title = str(manifest_data.get("company_title") or "").strip()

    target_output = output_path
    if target_output is None:
        prefix = f"{ticker}_" if ticker else ""
        if len(selected_quarters) == 2:
            q_new, q_old = selected_quarters[0], selected_quarters[1]
            target_output = base_dir / f"{prefix}{q_new}_{q_old}_Analiz_Paketi.md"
        else:
            target_output = base_dir / f"{prefix}Analiz_Paketi.md"

    return merge_analysis_package(
        md_paths=selected_mds,
        output_path=target_output,
        ticker=ticker,
        company_title=company_title,
        json_paths=None,
    )
