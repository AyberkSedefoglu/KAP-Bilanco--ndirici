"""Finansal tablolardan hızlı özet metrikleri ve türetilmiş rasyoları çıkaran modül."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from kap_indir.models import tr_upper

_LEASE_LEAF_CONCEPTS: tuple[str, ...] = (
    "kap-fr_CurrentLeasingDebtsToRelatedParties",
    "kap-fr_CurrentLeasingDebtsToUnrelatedParties",
    "kap-fr_CurrentPortionOfLongTermLeasingDebtsToRelatedParties",
    "kap-fr_CurrentPortionOfLongTermLeasingDebtsToUnrelatedParties",
    "kap-fr_LongTermLeasingDebtsToRelatedParties",
    "kap-fr_LongTermLeasingDebtsToUnrelatedParties",
)

_LEASE_FALLBACK_PAIR: tuple[str, str] = (
    "kap-fr_ShortTermFinanceLeaseLiabilities",
    "kap-fr_LongTermFinanceLeaseLiabilities",
)

_LEASE_NOTE = (
    "UFRS 16 (Toplam Finansal Borçlar kalemlerinin içindedir, net borçta mükerrer sayılmaz)"
)


def parse_currency_multiplier(currency: str) -> tuple[int, str]:
    """Sunum para birimi metninden çarpanı ve temel para birimini ayrıştırır."""
    if not currency or not currency.strip():
        return 1, "TL"

    upper = tr_upper(currency).strip()
    multiplier = 1
    if (
        "1.000.000" in upper
        or "1,000,000" in upper
        or "1000000" in upper
        or "MİLYON" in upper
        or "MILLION" in upper
    ):
        multiplier = 1_000_000
    elif (
        "1.000" in upper
        or "1,000" in upper
        or "1000" in upper
        or "BİN" in upper
        or "THOUSAND" in upper
    ):
        multiplier = 1_000

    cleaned = upper
    for token in (
        "1.000.000",
        "1,000,000",
        "1000000",
        "1.000",
        "1,000",
        "1000",
        "MİLYON",
        "MILLION",
        "BİN",
        "THOUSAND",
    ):
        cleaned = cleaned.replace(token, " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if not cleaned or cleaned in {"TL", "TRY", "TÜRK LİRASI"}:
        unit = "TL"
    elif cleaned in {"USD", "ABD DOLARI", "$"}:
        unit = "USD"
    elif cleaned in {"EUR", "EURO", "AVRO", "€"}:
        unit = "EUR"
    elif cleaned in {"GBP", "İNGİLİZ STERLİNİ", "£"}:
        unit = "GBP"
    else:
        alpha_match = re.search(r"[A-ZÇĞİÖŞÜ]+", cleaned)
        unit = alpha_match.group(0) if alpha_match else "TL"
        if unit == "TRY":
            unit = "TL"

    return multiplier, unit


def _parse_cell_decimal(cell: dict[str, Any] | None) -> Decimal | None:
    """Tablo hücresindeki raw veya formatted değeri Decimal'e çevirir."""
    if not cell:
        return None

    raw = cell.get("raw")
    if raw is not None:
        raw_str = str(raw).strip()
        if raw_str and raw_str not in {"-", "–", "—"}:
            if raw_str.startswith("(") and raw_str.endswith(")"):
                raw_str = "-" + raw_str[1:-1].strip()
            try:
                return Decimal(raw_str)
            except InvalidOperation:
                normalized = raw_str.replace(".", "").replace(",", ".")
                try:
                    return Decimal(normalized)
                except InvalidOperation:
                    return None

    fmt = cell.get("formatted")
    if fmt is not None:
        fmt_str = str(fmt).strip()
        if fmt_str and fmt_str not in {"-", "–", "—"}:
            if fmt_str.startswith("(") and fmt_str.endswith(")"):
                fmt_str = "-" + fmt_str[1:-1].strip()
            normalized = fmt_str.replace(".", "").replace(",", ".")
            try:
                return Decimal(normalized)
            except InvalidOperation:
                return None

    return None


def _decimal_to_raw(value: Decimal | None) -> str | None:
    """Decimal değeri JSON'a uygun sade metne çevirir."""
    if value is None:
        return None
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def _format_tr_number(value: Decimal | None, decimal_places: int | None = None) -> str:
    """Sayıyı Türkçe binlik nokta ve ondalık virgül biçiminde formatlar."""
    if value is None:
        return "-"

    neg = value < 0
    abs_val = abs(value)

    if decimal_places is not None:
        quantum = Decimal(10) ** (-decimal_places)
        quantized = abs_val.quantize(quantum, rounding=ROUND_HALF_UP)
        if quantized == 0:
            neg = False
        fixed = f"{quantized:f}"
        if decimal_places > 0 and "." in fixed:
            int_part, frac_part = fixed.split(".", 1)
            int_fmt = f"{int(int_part):,}".replace(",", ".")
            return f"{'-' if neg else ''}{int_fmt},{frac_part}"
        int_fmt = f"{int(fixed):,}".replace(",", ".")
        return f"{'-' if neg else ''}{int_fmt}"

    if abs_val == 0:
        return "0"

    if abs_val == abs_val.to_integral_value():
        int_fmt = f"{int(abs_val):,}".replace(",", ".")
        return f"{'-' if neg else ''}{int_fmt}"

    plain = format(abs_val.normalize(), "f")
    if "." in plain:
        int_part, frac_part = plain.split(".", 1)
        int_fmt = f"{int(int_part):,}".replace(",", ".")
        return f"{'-' if neg else ''}{int_fmt},{frac_part}"

    int_fmt = f"{int(plain):,}".replace(",", ".")
    return f"{'-' if neg else ''}{int_fmt}"


def _concept_key(row: dict[str, Any]) -> str:
    cid = str(row.get("concept_id") or "")
    return cid.split("|", 1)[0].strip()


def _identify_tables(
    tables: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Bilanço, Gelir Tablosu ve Nakit Akış tablolarını role_class ve başlık ile bulur."""
    bs_table: dict[str, Any] | None = None
    is_table: dict[str, Any] | None = None
    cf_table: dict[str, Any] | None = None

    for table in tables:
        rc = str(table.get("role_class") or "")
        title_up = tr_upper(str(table.get("title") or ""))

        if bs_table is None:
            if "2100" in rc or (
                "2105" not in rc
                and ("FİNANSAL DURUM TABLOSU" in title_up or "BİLANÇO" in title_up)
            ):
                bs_table = table
                continue

        if is_table is None:
            if "3100" in rc:
                is_table = table
                continue

        if cf_table is None:
            if "5200" in rc or "5100" in rc or "NAKİT AKIŞ" in title_up:
                cf_table = table
                continue

    if is_table is None:
        for table in tables:
            rc = str(table.get("role_class") or "")
            title_up = tr_upper(str(table.get("title") or ""))
            if "4200" in rc:
                continue
            if "KAR VEYA ZARAR" in title_up and not title_up.startswith("DİĞER KAPSAMLI GELİR"):
                is_table = table
                break

    return bs_table, is_table, cf_table


def _select_bs_cols(table: dict[str, Any] | None) -> tuple[int | None, int | None, list[str]]:
    if not table:
        return None, None, []
    cols: list[str] = list(table.get("columns") or [])
    if not cols:
        return None, None, []

    total_indices = [
        idx for idx, col in enumerate(cols) if tr_upper(col).strip().endswith("TOPLAM")
    ]
    if total_indices:
        curr_idx = total_indices[0]
        prev_idx = total_indices[1] if len(total_indices) > 1 else None
    else:
        curr_idx = 0
        prev_idx = 1 if len(cols) > 1 else None

    periods = [cols[i] for i in (curr_idx, prev_idx) if i is not None]
    return curr_idx, prev_idx, periods


def _select_is_cols(table: dict[str, Any] | None) -> tuple[int | None, int | None, list[str]]:
    if not table:
        return None, None, []
    cols: list[str] = list(table.get("columns") or [])
    if not cols:
        return None, None, []

    curr_idx = 0
    prev_idx: int | None = None
    if len(cols) >= 3:
        col1_up = tr_upper(cols[1])
        col2_up = tr_upper(cols[2])
        col2_is_cum_prior = "01.01." in cols[2] and "3 AYLIK" not in col2_up
        col1_is_not_cum = "01.01." not in cols[1] or "3 AYLIK" in col1_up
        if col2_is_cum_prior and col1_is_not_cum:
            prev_idx = 2
        else:
            prev_idx = 1
    elif len(cols) == 2:
        prev_idx = 1

    periods = [cols[i] for i in (curr_idx, prev_idx) if i is not None]
    return curr_idx, prev_idx, periods


def _select_cf_cols(table: dict[str, Any] | None) -> tuple[int | None, int | None, list[str]]:
    if not table:
        return None, None, []
    cols: list[str] = list(table.get("columns") or [])
    if not cols:
        return None, None, []

    curr_idx = 0
    prev_idx = 1 if len(cols) > 1 else None
    periods = [cols[i] for i in (curr_idx, prev_idx) if i is not None]
    return curr_idx, prev_idx, periods


def _read_row_pair(
    row: dict[str, Any] | None,
    curr_idx: int | None,
    prev_idx: int | None,
) -> tuple[Decimal | None, Decimal | None]:
    if not row:
        return None, None
    vals: list[dict[str, Any]] = row.get("values") or []
    curr_val = (
        _parse_cell_decimal(vals[curr_idx])
        if curr_idx is not None and curr_idx < len(vals)
        else None
    )
    prev_val = (
        _parse_cell_decimal(vals[prev_idx])
        if prev_idx is not None and prev_idx < len(vals)
        else None
    )
    return curr_val, prev_val


def _find_by_concepts(
    table: dict[str, Any] | None,
    concepts: tuple[str, ...],
    curr_idx: int | None,
    prev_idx: int | None,
) -> tuple[Decimal | None, Decimal | None, bool]:
    """Konsept listesini öncelik sırasıyla arar; (curr, prev, matched) döndürür."""
    if not table:
        return None, None, False

    rows = table.get("rows") or []
    for target in concepts:
        fallback_empty_match = False
        for row in rows:
            if row.get("is_abstract"):
                continue
            if _concept_key(row) == target:
                curr_val, prev_val = _read_row_pair(row, curr_idx, prev_idx)
                if curr_val is not None or prev_val is not None:
                    return curr_val, prev_val, True
                fallback_empty_match = True
        if fallback_empty_match:
            continue
    return None, None, False


def _find_by_labels(
    table: dict[str, Any] | None,
    labels: tuple[str, ...],
    curr_idx: int | None,
    prev_idx: int | None,
    exclude_substrings: tuple[str, ...] = (),
) -> tuple[Decimal | None, Decimal | None]:
    """Etiket listesini Türkçe büyük harf eşleşmesiyle arar."""
    if not table:
        return None, None

    target_set = {tr_upper(lbl).strip() for lbl in labels}
    for row in table.get("rows") or []:
        if row.get("is_abstract"):
            continue
        lbl_up = tr_upper(str(row.get("label") or "")).strip()
        if any(ex in lbl_up for ex in exclude_substrings):
            continue
        if lbl_up in target_set:
            curr_val, prev_val = _read_row_pair(row, curr_idx, prev_idx)
            if curr_val is not None or prev_val is not None:
                return curr_val, prev_val
    return None, None


def _extract_single_metric(
    table: dict[str, Any] | None,
    concepts: tuple[str, ...],
    label_fallbacks: tuple[str, ...],
    curr_idx: int | None,
    prev_idx: int | None,
    exclude_label_substrings: tuple[str, ...] = (),
) -> tuple[Decimal | None, Decimal | None]:
    curr_val, prev_val, matched = _find_by_concepts(table, concepts, curr_idx, prev_idx)
    if matched:
        return curr_val, prev_val
    return _find_by_labels(
        table,
        label_fallbacks,
        curr_idx,
        prev_idx,
        exclude_substrings=exclude_label_substrings,
    )


def _sum_optional(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    if a is None and b is None:
        return None
    return (a or Decimal(0)) + (b or Decimal(0))


def _extract_current_financial_investments(
    bs_table: dict[str, Any] | None,
    curr_idx: int | None,
    prev_idx: int | None,
) -> tuple[Decimal | None, Decimal | None]:
    curr_val, prev_val, matched = _find_by_concepts(
        bs_table, ("kap-fr_CurrentFinancialInvestments",), curr_idx, prev_idx
    )
    if matched:
        return curr_val, prev_val

    if not bs_table:
        return None, None

    in_current_assets = False
    for row in bs_table.get("rows") or []:
        cid = _concept_key(row)
        lbl_up = tr_upper(str(row.get("label") or "")).strip()
        if cid == "ifrs-full_CurrentAssetsAbstract" or lbl_up == "DÖNEN VARLIKLAR":
            in_current_assets = True
            continue
        if in_current_assets and (
            cid in {"ifrs-full_NoncurrentAssetsAbstract", "ifrs-full_CurrentAssets"}
            or lbl_up in {"DURAN VARLIKLAR", "TOPLAM DÖNEN VARLIKLAR", "YÜKÜMLÜLÜKLER", "KAYNAKLAR"}
        ):
            break
        if in_current_assets and not row.get("is_abstract") and lbl_up == "FİNANSAL YATIRIMLAR":
            return _read_row_pair(row, curr_idx, prev_idx)

    return None, None


def _sum_concepts_across_rows(
    table: dict[str, Any] | None,
    concepts: set[str],
    curr_idx: int | None,
    prev_idx: int | None,
) -> tuple[Decimal | None, Decimal | None, bool]:
    if not table:
        return None, None, False

    curr_sum = Decimal(0)
    prev_sum = Decimal(0)
    has_curr = False
    has_prev = False

    for row in table.get("rows") or []:
        if row.get("is_abstract"):
            continue
        if _concept_key(row) in concepts:
            c_val, p_val = _read_row_pair(row, curr_idx, prev_idx)
            if c_val is not None:
                curr_sum += c_val
                has_curr = True
            if p_val is not None:
                prev_sum += p_val
                has_prev = True

    if not has_curr and not has_prev:
        return None, None, False
    return (curr_sum if has_curr else None), (prev_sum if has_prev else None), True


def _extract_lease_liabilities(
    bs_table: dict[str, Any] | None,
    curr_idx: int | None,
    prev_idx: int | None,
) -> tuple[Decimal | None, Decimal | None]:
    curr_val, prev_val, matched = _sum_concepts_across_rows(
        bs_table, set(_LEASE_LEAF_CONCEPTS), curr_idx, prev_idx
    )
    if matched:
        return curr_val, prev_val

    c_pay, p_pay, matched_pay = _find_by_concepts(
        bs_table, ("kap-fr_LeasePayables",), curr_idx, prev_idx
    )
    if matched_pay:
        return c_pay, p_pay

    st_c, st_p, m1 = _find_by_concepts(bs_table, (_LEASE_FALLBACK_PAIR[0],), curr_idx, prev_idx)
    lt_c, lt_p, m2 = _find_by_concepts(bs_table, (_LEASE_FALLBACK_PAIR[1],), curr_idx, prev_idx)
    if m1 or m2:
        return _sum_optional(st_c, lt_c), _sum_optional(st_p, lt_p)

    if not bs_table:
        return None, None

    in_liabilities = False
    curr_sum = Decimal(0)
    prev_sum = Decimal(0)
    has_curr = False
    has_prev = False
    target_labels = {
        "KİRALAMA İŞLEMLERİNDEN BORÇLAR",
        "FİNANSAL KİRALAMA İŞLEMLERİNDEN BORÇLAR",
        "KİRALAMA İŞLEMLERİNDEN YÜKÜMLÜLÜKLER",
        "KİRALAMA İŞLEMLERİNDEN YÜKÜMLÜLÜKLER (NET)",
    }

    for row in bs_table.get("rows") or []:
        cid = _concept_key(row)
        lbl_up = tr_upper(str(row.get("label") or "")).strip()
        if (
            cid in {"ifrs-full_LiabilitiesAbstract", "ifrs-full_CurrentLiabilitiesAbstract"}
            or lbl_up in {"YÜKÜMLÜLÜKLER", "KAYNAKLAR", "KISA VADELİ YÜKÜMLÜLÜKLER"}
        ):
            in_liabilities = True
            continue
        if in_liabilities and not row.get("is_abstract") and lbl_up in target_labels:
            c_val, p_val = _read_row_pair(row, curr_idx, prev_idx)
            if c_val is not None:
                curr_sum += c_val
                has_curr = True
            if p_val is not None:
                prev_sum += p_val
                has_prev = True

    return (curr_sum if has_curr else None), (prev_sum if has_prev else None)


def _extract_capex(
    cf_table: dict[str, Any] | None,
    curr_idx: int | None,
    prev_idx: int | None,
) -> tuple[Decimal | None, Decimal | None]:
    c_comb, p_comb, matched = _find_by_concepts(
        cf_table,
        ("kap-fr_PurchaseOfPropertyPlantEquipmentAndIntangibleAssetsClassifiedAsInvestingActivities",),
        curr_idx,
        prev_idx,
    )
    if matched:
        return c_comb, p_comb

    c_ppe, p_ppe, m_ppe = _find_by_concepts(
        cf_table,
        ("ifrs-full_PurchaseOfPropertyPlantEquipmentClassifiedAsInvestingActivities",),
        curr_idx,
        prev_idx,
    )
    c_int, p_int, m_int = _find_by_concepts(
        cf_table,
        ("ifrs-full_PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",),
        curr_idx,
        prev_idx,
    )
    if m_ppe or m_int:
        return _sum_optional(c_ppe, c_int), _sum_optional(p_ppe, p_int)

    c_lbl, p_lbl = _find_by_labels(
        cf_table,
        ("MADDİ VE MADDİ OLMAYAN DURAN VARLIKLARIN ALIMINDAN KAYNAKLANAN NAKİT ÇIKIŞLARI",),
        curr_idx,
        prev_idx,
    )
    if c_lbl is not None or p_lbl is not None:
        return c_lbl, p_lbl

    c_ppe_l, p_ppe_l = _find_by_labels(
        cf_table,
        ("MADDİ DURAN VARLIK ALIMINDAN KAYNAKLANAN NAKİT ÇIKIŞLARI",),
        curr_idx,
        prev_idx,
    )
    c_int_l, p_int_l = _find_by_labels(
        cf_table,
        ("MADDİ OLMAYAN DURAN VARLIK ALIMINDAN KAYNAKLANAN NAKİT ÇIKIŞLARI",),
        curr_idx,
        prev_idx,
    )
    return _sum_optional(c_ppe_l, c_int_l), _sum_optional(p_ppe_l, p_int_l)


def _make_metric_entry(
    label: str,
    curr_val: Decimal | None,
    prev_val: Decimal | None,
    note: str = "",
) -> dict[str, Any]:
    return {
        "label": label,
        "current_raw": _decimal_to_raw(curr_val),
        "current_formatted": _format_tr_number(curr_val),
        "previous_raw": _decimal_to_raw(prev_val),
        "previous_formatted": _format_tr_number(prev_val),
        "note": note,
    }


def _make_ratio_entry(
    label: str,
    value: Decimal | None,
    formula: str,
    kind: str = "amount",
) -> dict[str, Any]:
    if value is None:
        return {
            "label": label,
            "value": None,
            "formatted": "-",
            "formula": formula,
        }

    if kind == "percent":
        rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return {
            "label": label,
            "value": float(rounded),
            "formatted": f"%{_format_tr_number(rounded, decimal_places=2)}",
            "formula": formula,
        }

    if kind == "multiple":
        rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return {
            "label": label,
            "value": float(rounded),
            "formatted": f"{_format_tr_number(rounded, decimal_places=2)}x",
            "formula": formula,
        }

    return {
        "label": label,
        "value": float(value),
        "formatted": _format_tr_number(value),
        "formula": formula,
    }


def _safe_divide(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


def extract_quick_summary(
    tables: list[dict[str, Any]],
    metadata: dict[str, Any],
    presentation_currency: str = "",
) -> dict[str, Any]:
    """Ayrıştırılmış tablolardan 16 temel metrik ve türetilmiş rasyoları hesaplar."""
    effective_currency = presentation_currency.strip() or str(
        metadata.get("presentation_currency", "") or ""
    ).strip()
    multiplier, currency_unit = parse_currency_multiplier(effective_currency)

    bs_table, is_table, cf_table = _identify_tables(tables)
    bs_curr, bs_prev, bs_periods = _select_bs_cols(bs_table)
    is_curr, is_prev, is_periods = _select_is_cols(is_table)
    cf_curr, cf_prev, cf_periods = _select_cf_cols(cf_table)

    # 1. Ödenmiş Sermaye & Toplam Hisse Adedi
    paid_c, paid_p = _extract_single_metric(
        bs_table,
        ("ifrs-full_IssuedCapital", "kap-fr_PaidInCapital"),
        ("ÖDENMİŞ SERMAYE",),
        bs_curr,
        bs_prev,
    )
    mult_dec = Decimal(multiplier)
    shares_c = paid_c * mult_dec if paid_c is not None else None
    shares_p = paid_p * mult_dec if paid_p is not None else None
    paid_note = (
        f"Toplam Hisse Adedi (1 TL nominal): {_format_tr_number(shares_c)} adet"
        if shares_c is not None and currency_unit == "TL"
        else ""
    )
    shares_note = (
        f"Ödenmiş Sermaye × {_format_tr_number(mult_dec)} (1 TL nominal pay adedi)"
        if currency_unit == "TL"
        else f"Ödenmiş Sermaye × {_format_tr_number(mult_dec)} ({currency_unit})"
    )

    # 2-4. Varlıklar
    curr_assets_c, curr_assets_p = _extract_single_metric(
        bs_table, ("ifrs-full_CurrentAssets",), ("TOPLAM DÖNEN VARLIKLAR",), bs_curr, bs_prev
    )
    noncurr_assets_c, noncurr_assets_p = _extract_single_metric(
        bs_table, ("ifrs-full_NoncurrentAssets",), ("TOPLAM DURAN VARLIKLAR",), bs_curr, bs_prev
    )
    tot_assets_c, tot_assets_p = _extract_single_metric(
        bs_table,
        ("ifrs-full_Assets",),
        ("TOPLAM VARLIKLAR", "VARLIKLAR TOPLAMI", "AKTİF TOPLAMI", "TOPLAM AKTİFLER"),
        bs_curr,
        bs_prev,
    )

    # 5. KV Finansal Borçlar
    st_borr_c, st_borr_p = _extract_single_metric(
        bs_table, ("kap-fr_CurrentBorowings",), ("KISA VADELİ BORÇLANMALAR",), bs_curr, bs_prev
    )
    cp_lt_borr_c, cp_lt_borr_p = _extract_single_metric(
        bs_table,
        ("kap-fr_CurrentPortionOfNoncurrentBorrowings",),
        ("UZUN VADELİ BORÇLANMALARIN KISA VADELİ KISIMLARI",),
        bs_curr,
        bs_prev,
    )
    kv_debt_c = _sum_optional(st_borr_c, cp_lt_borr_c)
    kv_debt_p = _sum_optional(st_borr_p, cp_lt_borr_p)
    if kv_debt_c is not None:
        kv_debt_note = (
            f"KV Borçlanmalar ({_format_tr_number(st_borr_c)}) + "
            f"UV Borç. KV Kısım ({_format_tr_number(cp_lt_borr_c)}) "
            "(UFRS 16 kira yükümlülükleri dahildir)"
        )
    else:
        kv_debt_note = "KV Borçlanmalar + UV Borç. KV Kısım (UFRS 16 kira yükümlülükleri dahildir)"

    # 6. UV Finansal Borçlar
    uv_debt_c, uv_debt_p = _extract_single_metric(
        bs_table, ("ifrs-full_LongtermBorrowings",), ("UZUN VADELİ BORÇLANMALAR",), bs_curr, bs_prev
    )

    # 7. Toplam Kira Yükümlülükleri (UFRS 16)
    lease_c, lease_p = _extract_lease_liabilities(bs_table, bs_curr, bs_prev)

    # 8. Nakit ve Nakit Benzerleri (yalnızca Bilanço)
    cash_c, cash_p = _extract_single_metric(
        bs_table,
        ("ifrs-full_CashAndCashEquivalents",),
        ("NAKİT VE NAKİT BENZERLERİ",),
        bs_curr,
        bs_prev,
    )

    # 9. KV Finansal Yatırımlar
    kv_fin_inv_c, kv_fin_inv_p = _extract_current_financial_investments(bs_table, bs_curr, bs_prev)

    # Dahili Bilanço Rasyo Girdileri
    kv_liab_c, _ = _extract_single_metric(
        bs_table,
        ("ifrs-full_CurrentLiabilities",),
        ("TOPLAM KISA VADELİ YÜKÜMLÜLÜKLER",),
        bs_curr,
        bs_prev,
    )
    equity_c, _ = _extract_single_metric(
        bs_table,
        ("ifrs-full_Equity",),
        ("TOPLAM ÖZKAYNAKLAR", "ÖZKAYNAKLAR", "ÖZKAYNAKLAR TOPLAMI"),
        bs_curr,
        bs_prev,
    )

    # 10-14. Gelir Tablosu Metrikleri
    rev_c, rev_p = _extract_single_metric(
        is_table, ("ifrs-full_Revenue",), ("HASILAT",), is_curr, is_prev
    )
    gp_c, gp_p = _extract_single_metric(
        is_table,
        ("ifrs-full_GrossProfit", "kap-fr_GrossProfitLossFromCommercialOperations"),
        ("BRÜT KAR (ZARAR)", "TİCARİ FAALİYETLERDEN BRÜT KAR (ZARAR)"),
        is_curr,
        is_prev,
    )
    ebit_c, ebit_p = _extract_single_metric(
        is_table,
        ("ifrs-full_ProfitLossFromOperatingActivities",),
        ("ESAS FAALİYET KARI (ZARARI)", "NET FAALİYET KARI (ZARARI)"),
        is_curr,
        is_prev,
    )

    ni_c, ni_p, ni_matched = _find_by_concepts(
        is_table, ("ifrs-full_ProfitLossAttributableToOwnersOfParent",), is_curr, is_prev
    )
    if not ni_matched:
        ni_c, ni_p, ni_matched = _find_by_concepts(
            is_table, ("ifrs-full_ProfitLoss",), is_curr, is_prev
        )
    if not ni_matched:
        ni_c, ni_p = _find_by_labels(
            is_table,
            ("ANA ORTAKLIK PAYLARI", "GRUBUN KARI (ZARARI)"),
            is_curr,
            is_prev,
            exclude_substrings=("KAPSAMLI",),
        )
        if ni_c is None and ni_p is None:
            ni_c, ni_p = _find_by_labels(
                is_table,
                ("DÖNEM KARI (ZARARI)", "DÖNEM NET KARI VEYA ZARARI"),
                is_curr,
                is_prev,
                exclude_substrings=("KAPSAMLI", "SÜRDÜRÜLEN", "DURDURULAN"),
            )

    mon_c, mon_p = _extract_single_metric(
        is_table,
        ("ifrs-full_GainsLossesOnNetMonetaryPosition",),
        ("NET PARASAL POZİSYON KAZANÇLARI (KAYIPLARI)", "NET PARASAL POZİSYON KARI (ZARARI)"),
        is_curr,
        is_prev,
    )

    # 15-16. Nakit Akış Tablosu Metrikleri + Dahili CFO
    da_c, da_p = _extract_single_metric(
        cf_table,
        ("ifrs-full_AdjustmentsForDepreciationAndAmortisationExpense",),
        ("AMORTİSMAN VE İTFA GİDERİ İLE İLGİLİ DÜZELTMELER",),
        cf_curr,
        cf_prev,
    )
    capex_c, capex_p = _extract_capex(cf_table, cf_curr, cf_prev)
    lease_pay_c, lease_pay_p = _extract_single_metric(
        cf_table,
        (
            "kap-fr_PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities",
            "ifrs-full_PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities",
        ),
        (
            "KİRA SÖZLEŞMELERİNDEN KAYNAKLANAN BORÇ ÖDEMELERİNE İLİŞKİN NAKİT ÇIKIŞLARI",
            "KİRA SÖZLEŞMELERİNDEN KAYNAKLANAN BORÇ ÖDEMELERİ",
            "KİRALAMA YÜKÜMLÜLÜKLERİNE İLİŞKİN NAKİT ÇIKIŞLARI",
        ),
        cf_curr,
        cf_prev,
    )
    cfo_c, _ = _extract_single_metric(
        cf_table,
        ("ifrs-full_CashFlowsFromUsedInOperatingActivities",),
        ("İŞLETME FAALİYETLERİNDEN NAKİT AKIŞLARI",),
        cf_curr,
        cf_prev,
    )

    metrics: dict[str, dict[str, Any]] = {
        "odenmis_sermaye": _make_metric_entry("Ödenmiş Sermaye", paid_c, paid_p, paid_note),
        "toplam_hisse_adedi": _make_metric_entry(
            "Toplam Hisse Adedi (1 TL Nominal)", shares_c, shares_p, shares_note
        ),
        "donen_varliklar": _make_metric_entry("Toplam Dönen Varlıklar", curr_assets_c, curr_assets_p),
        "duran_varliklar": _make_metric_entry(
            "Toplam Duran Varlıklar", noncurr_assets_c, noncurr_assets_p
        ),
        "toplam_varliklar": _make_metric_entry("Toplam Varlıklar", tot_assets_c, tot_assets_p),
        "kv_finansal_borclar": _make_metric_entry(
            "Kısa Vadeli Finansal Borçlar", kv_debt_c, kv_debt_p, kv_debt_note
        ),
        "uv_finansal_borclar": _make_metric_entry(
            "Uzun Vadeli Finansal Borçlar", uv_debt_c, uv_debt_p
        ),
        "toplam_kira_yukumlulukleri": _make_metric_entry(
            "Toplam Kira Yükümlülükleri (UFRS 16)", lease_c, lease_p, _LEASE_NOTE
        ),
        "nakit_ve_nakit_benzerleri": _make_metric_entry(
            "Nakit ve Nakit Benzerleri", cash_c, cash_p
        ),
        "kv_finansal_yatirimlar": _make_metric_entry(
            "Kısa Vadeli Finansal Yatırımlar", kv_fin_inv_c, kv_fin_inv_p
        ),
        "hasilat": _make_metric_entry("Hasılat", rev_c, rev_p),
        "brut_kar": _make_metric_entry("Brüt Kâr (Zarar)", gp_c, gp_p),
        "esas_faaliyet_kari": _make_metric_entry("Esas Faaliyet Kârı (Zararı)", ebit_c, ebit_p),
        "donem_net_kari_ana_ortaklik": _make_metric_entry(
            "Dönem Net Kârı (Ana Ortaklık)", ni_c, ni_p
        ),
        "parasal_pozisyon": _make_metric_entry("Net Parasal Pozisyon Kazancı (Kaybı)", mon_c, mon_p),
        "amortisman_ve_itfa": _make_metric_entry("Amortisman ve İtfa Gideri", da_c, da_p),
        "capex": _make_metric_entry(
            "Yatırım Harcamaları (CAPEX)",
            capex_c,
            capex_p,
            "Ham nakit çıkışı işareti korunmuştur; SNA hesabında mutlak değer alınır",
        ),
        "kira_odemeleri_finansman": _make_metric_entry(
            "Kira Ödemeleri (Nakit Akış Finansman)",
            lease_pay_c,
            lease_pay_p,
            "Finansman faaliyetleri nakit çıkışı (UFRS 16 kira ödemesi)",
        ),
    }

    # Türetilmiş rasyolar (Cari Dönem)
    tot_debt = _sum_optional(kv_debt_c, uv_debt_c)
    tot_cash = _sum_optional(cash_c, kv_fin_inv_c)
    net_debt = (
        tot_debt - tot_cash if tot_debt is not None and tot_cash is not None else None
    )
    favok = ebit_c + da_c if ebit_c is not None and da_c is not None else None
    fcf = cfo_c - abs(capex_c) if cfo_c is not None and capex_c is not None else None

    gp_margin = _safe_divide(gp_c, rev_c)
    ebit_margin = _safe_divide(ebit_c, rev_c)
    favok_margin = _safe_divide(favok, rev_c)
    net_margin = _safe_divide(ni_c, rev_c)
    current_ratio = _safe_divide(curr_assets_c, kv_liab_c)
    net_debt_equity = _safe_divide(net_debt, equity_c)

    derived_ratios: dict[str, dict[str, Any]] = {
        "toplam_finansal_borc": _make_ratio_entry(
            "Toplam Finansal Borç (UFRS 16 dahil)",
            tot_debt,
            "KV Finansal Borçlar + UV Finansal Borçlar",
            kind="amount",
        ),
        "toplam_nakit_ve_kv_yatirim": _make_ratio_entry(
            "Toplam Nakit ve KV Finansal Yatırımlar",
            tot_cash,
            "Nakit ve Nakit Benzerleri + (KV Finansal Yatırımlar veya 0)",
            kind="amount",
        ),
        "net_borc": _make_ratio_entry(
            "Net Borç",
            net_debt,
            "Toplam Finansal Borç - Toplam Nakit ve KV Finansal Yatırımlar",
            kind="amount",
        ),
        "favok": _make_ratio_entry(
            "Statüter FAVÖK (Ham)",
            favok,
            "EFK + Amortisman/İtfa",
            kind="amount",
        ),
        "kira_odemeleri_finansman": _make_ratio_entry(
            "Kira Ödemeleri (Nakit Akış Finansman)",
            lease_pay_c,
            "Nakit Akış — Finansman Faaliyetleri (UFRS 16 kira ödemesi)",
            kind="amount",
        ),
        "serbest_nakit_akisi": _make_ratio_entry(
            "Serbest Nakit Akışı (SNA / FCF)",
            fcf,
            "İşletme Nakit Akışı (CFO) - |CAPEX|",
            kind="amount",
        ),
        "brut_kar_marji": _make_ratio_entry(
            "Brüt Kâr Marjı",
            gp_margin * Decimal(100) if gp_margin is not None else None,
            "(Brüt Kâr / Hasılat) × 100",
            kind="percent",
        ),
        "efk_marji": _make_ratio_entry(
            "Esas Faaliyet Kârı Marjı",
            ebit_margin * Decimal(100) if ebit_margin is not None else None,
            "(Esas Faaliyet Kârı / Hasılat) × 100",
            kind="percent",
        ),
        "favok_marji": _make_ratio_entry(
            "Statüter FAVÖK (Ham) Marjı",
            favok_margin * Decimal(100) if favok_margin is not None else None,
            "(Statüter FAVÖK (Ham) / Hasılat) × 100",
            kind="percent",
        ),
        "net_kar_marji": _make_ratio_entry(
            "Net Kâr Marjı (Ana Ortaklık)",
            net_margin * Decimal(100) if net_margin is not None else None,
            "(Dönem Net Kârı (Ana Ortaklık) / Hasılat) × 100",
            kind="percent",
        ),
        "cari_oran": _make_ratio_entry(
            "Cari Oran",
            current_ratio,
            "Dönen Varlıklar / Kısa Vadeli Yükümlülükler",
            kind="multiple",
        ),
        "net_borc_ozkaynak": _make_ratio_entry(
            "Net Borç / Özkaynak",
            net_debt_equity,
            "Net Borç / Toplam Özkaynaklar",
            kind="multiple",
        ),
    }

    return {
        "currency": effective_currency,
        "currency_multiplier": multiplier,
        "balance_sheet_periods": bs_periods,
        "income_statement_periods": is_periods,
        "cash_flow_periods": cf_periods,
        "metrics": metrics,
        "derived_ratios": derived_ratios,
    }


def _escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def render_quick_summary_markdown(summary: dict[str, Any]) -> str:
    """Hızlı özet ve rasyo sözlüğünü Tablolar.md başına eklenecek Markdown'a dönüştürür."""
    currency = str(summary.get("currency") or "Belirtilmemiş")
    multiplier = int(summary.get("currency_multiplier") or 1)
    bs_periods = summary.get("balance_sheet_periods") or []
    is_periods = summary.get("income_statement_periods") or []
    cf_periods = summary.get("cash_flow_periods") or []

    lines: list[str] = [
        "## Hızlı Özet ve Otomatik Rasyo Ön-Hesaplama",
        "",
        f"- **Sunum Para Birimi:** {_escape_md_cell(currency)} (Çarpan: {_format_tr_number(Decimal(multiplier))})",
        f"- **Bilanço Dönemleri:** {', '.join(_escape_md_cell(p) for p in bs_periods) if bs_periods else '-'}",
        f"- **Gelir Tablosu Dönemleri:** {', '.join(_escape_md_cell(p) for p in is_periods) if is_periods else '-'}",
        f"- **Nakit Akış Dönemleri:** {', '.join(_escape_md_cell(p) for p in cf_periods) if cf_periods else '-'}",
        "",
        "### Temel Finansal Kalemler",
        "",
        "| Kalem | Cari Dönem | Önceki Dönem | Not |",
        "| :--- | ---: | ---: | :--- |",
    ]

    metrics: dict[str, dict[str, Any]] = summary.get("metrics") or {}
    for entry in metrics.values():
        label = _escape_md_cell(str(entry.get("label") or ""))
        curr_fmt = _escape_md_cell(str(entry.get("current_formatted") or "-"))
        prev_fmt = _escape_md_cell(str(entry.get("previous_formatted") or "-"))
        note = _escape_md_cell(str(entry.get("note") or ""))
        lines.append(f"| {label} | {curr_fmt} | {prev_fmt} | {note} |")

    lines.extend(
        [
            "",
            "### Otomatik Türetilmiş Rasyolar (Cari Dönem)",
            "",
            "| Rasyo / Metrik | Değer | Formül |",
            "| :--- | ---: | :--- |",
        ]
    )

    ratios: dict[str, dict[str, Any]] = summary.get("derived_ratios") or {}
    for entry in ratios.values():
        label = _escape_md_cell(str(entry.get("label") or ""))
        formatted = _escape_md_cell(str(entry.get("formatted") or "-"))
        formula = _escape_md_cell(str(entry.get("formula") or ""))
        lines.append(f"| {label} | {formatted} | {formula} |")

    lines.append("")
    return "\n".join(lines)
