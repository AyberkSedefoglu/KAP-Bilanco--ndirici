"""KAP özkaynak değişim tabloları için sütun adı eşleme ve boş sütun temizleme yardımcıları."""

from __future__ import annotations

import copy
import re
from typing import Any

from kap_indir.models import tr_upper

KAP_EQUITY_COLUMNS_49: tuple[str, ...] = (
    "Ödenmiş Sermaye",
    "Sermaye Düzeltme Farkları",
    "Birleşme Denkleştirme Hesabı",
    "Pay Sahiplerinin İlave Sermaye Katkıları",
    "Sermaye Avansı",
    "Geri Alınmış Paylar (-)",
    "Karşılıklı İştirak Sermaye Düzeltmesi (-)",
    "Pay İhraç Primleri / İskontoları",
    "Ortak Kontrole Tabi Teşebbüs veya İşletmeleri İçeren Birleşmelerin Etkisi",
    "Kontrol Gücü Olmayan Paylara İlişkin Satış Opsiyon Değerleme Fonu",
    "Pay Bazlı Ödemeler",
    "Özkaynağa Dayalı Finansal Araçlara Yatırımlardan Kaynaklanan Kazançlar (Kayıplar)",
    "Maddi Duran Varlık Yeniden Değerleme Artışları/Azalışları",
    "Maddi Olmayan Duran Varlık Yeniden Değerleme Artışları/Azalışları",
    "Kullanım Hakkı Varlıkları Yeniden Değerleme Artışları/Azalışları",
    "Tanımlanmış Fayda Planları Yeniden Ölçüm Kazançları/Kayıpları",
    "Diğer Yeniden Değerleme ve Ölçüm Kazanç/Kayıpları",
    "Yeniden Değerleme ve Ölçüm Kazanç/Kayıpları (Toplam)",
    "Kredi Riskindeki Değişikliğe Bağlı Kazançlar (Kayıplar)",
    "Özkaynağa Dayalı Finansal Araçlara Yapılan Yatırımlara İlişkin Finansal Riskten Korunma Kazançları (Kayıpları)",
    "Özkaynak Yöntemi ile Değerlenen Yatırımların Diğer Kapsamlı Gelirinden Kar/Zararda Sınıflandırılmayacak Paylar",
    "Yabancı Para Çevrim Farkları (Sınıflandırılmayacak)",
    "Diğer Kazanç/Kayıplar (Sınıflandırılmayacak)",
    "Kar veya Zararda Yeniden Sınıflandırılmayacak Birikmiş Diğer Kapsamlı Gelirler veya Giderler (Toplam)",
    "Yabancı Para Çevrim Farkları (Sınıflandırılacak)",
    "Nakit Akış Riskinden Korunma Kazançları (Kayıpları)",
    "Yurtdışındaki İşletmeye İlişkin Yatırım Riskinden Korunma Kazançları (Kayıpları)",
    "Diğer Riskten Korunma Kazançları (Kayıpları)",
    "Riskten Korunma Kazanç/Kayıpları (Toplam)",
    "Satılmaya Hazır Finansal Varlıkların Yeniden Değerleme ve/veya Sınıflandırma Kazançları (Kayıplar)",
    "Gerçeğe Uygun Değer Farkı Diğer Kapsamlı Gelire Yansıtılan Finansal Varlıklardan Kazançlar (Kayıplar)",
    "Diğer Yeniden Değerleme ve Sınıflandırma Kazanç/Kayıpları",
    "Yeniden Değerleme ve Sınıflandırma Kazanç/Kayıpları (Toplam)",
    "Opsiyonların Zaman Değerindeki Değişiklikler",
    "Forward Sözleşmesinin Forward Bileşeninin Değerindeki Değişiklikler",
    "Yabancı Para Alım Satım Marjlarındaki Değişiklikler",
    "Özkaynak Yöntemi ile Değerlenen Yatırımların Diğer Kapsamlı Gelirinden Kar/Zararda Sınıflandırılacak Paylar",
    "Diğer Kazanç/Kayıplar (Sınıflandırılacak)",
    "Kar veya Zararda Yeniden Sınıflandırılacak Birikmiş Diğer Kapsamlı Gelirler veya Giderler (Toplam)",
    "Kardan Ayrılan Kısıtlanmış Yedekler",
    "Diğer Özkaynak Payları",
    "Diğer Yedekler",
    "Ödenen Kar Payı Avansları (Net)",
    "Geçmiş Yıllar Kar/Zararları",
    "Net Dönem Karı/Zararı",
    "Birikmiş Karlar (Toplam)",
    "Ana Ortaklığa Ait Özkaynaklar",
    "Kontrol Gücü Olmayan Paylar",
    "TOPLAM ÖZKAYNAKLAR",
)

KAP_BANK_EQUITY_COLUMNS_18: tuple[str, ...] = (
    "Ödenmiş Sermaye",
    "Hisse Senedi İhraç Primleri",
    "Hisse Senedi İptal Karları",
    "Diğer Sermaye Yedekleri",
    "Duran Varlıklar Birikmiş Yeniden Değerleme Artışları/Azalışları (Sınıflandırılmayacak)",
    "Tanımlanmış Fayda Planlarının Birikmiş Yeniden Ölçüm Kazançları/Kayıpları (Sınıflandırılmayacak)",
    "Diğer Birikmiş Diğer Kapsamlı Gelirler/Giderler (Sınıflandırılmayacak)",
    "Kâr veya Zararda Yeniden Sınıflandırılmayacak Birikmiş Diğer Kapsamlı Gelirler ve Giderler (Toplam)",
    "Yabancı Para Çevrim Farkları (Sınıflandırılacak)",
    "Gerçeğe Uygun Değer Farkı Diğer Kapsamlı Gelire Yansıtılan Finansal Varlıkların Birikmiş Yeniden Değerleme ve/veya Sınıflandırma Kazançları/Kayıpları",
    "Diğer Birikmiş Diğer Kapsamlı Gelirler/Giderler (Sınıflandırılacak)",
    "Kâr veya Zararda Yeniden Sınıflandırılacak Birikmiş Diğer Kapsamlı Gelirler ve Giderler (Toplam)",
    "Kar Yedekleri",
    "Geçmiş Dönem Karı / (Zararı)",
    "Dönem Net Kar veya Zararı",
    "Azınlık Payları Hariç Toplam Özkaynak",
    "Azınlık Payları",
    "Toplam Özkaynak",
)

_GENERIC_COL_RE = re.compile(r"^Dönem\s+\d+$", re.IGNORECASE)


def is_equity_changes_table(table: dict[str, Any]) -> bool:
    """Tablonun özkaynaklar değişim tablosu olup olmadığını belirler."""
    role_class = str(table.get("role_class") or "")
    title_up = tr_upper(str(table.get("title") or ""))
    return (
        "61000" in role_class
        or "ÖZKAYNAKLAR DEĞİŞİM" in title_up
        or "ÖZKAYNAK DEĞİŞİM" in title_up
    )


def _has_non_empty_raw(val: dict[str, Any]) -> bool:
    raw = val.get("raw")
    return raw is not None and str(raw).strip() != ""


def _slice_table_columns(
    table: dict[str, Any],
    columns: list[str],
    keep_indices: list[int],
) -> dict[str, Any]:
    sliced_cols = [columns[idx] for idx in keep_indices]
    sliced_rows: list[dict[str, Any]] = []
    for row in table.get("rows") or []:
        vals = row.get("values") or []
        new_vals = [
            copy.deepcopy(vals[idx]) if idx < len(vals) else {"formatted": "", "raw": None}
            for idx in keep_indices
        ]
        new_row = {**row, "values": new_vals}
        sliced_rows.append(new_row)

    return {
        "index": table.get("index"),
        "title": table.get("title", ""),
        "role_class": table.get("role_class", ""),
        "has_footnote_column": bool(table.get("has_footnote_column", False)),
        "columns": sliced_cols,
        "rows": sliced_rows,
    }


def drop_empty_columns(table: dict[str, Any]) -> dict[str, Any]:
    """Tüm veri (soyut olmayan) satırlarında boş (None/'') olan sütunları kaldırır."""
    cols = list(table.get("columns") or [])
    rows = list(table.get("rows") or [])
    non_abstract_rows = [r for r in rows if not r.get("is_abstract")]
    if not cols or not non_abstract_rows:
        return _slice_table_columns(table, cols, list(range(len(cols))))

    keep_indices: list[int] = []
    for c_idx in range(len(cols)):
        has_value = False
        for row in non_abstract_rows:
            vals = row.get("values") or []
            if c_idx < len(vals) and _has_non_empty_raw(vals[c_idx]):
                has_value = True
                break
        if has_value:
            keep_indices.append(c_idx)

    return _slice_table_columns(table, cols, keep_indices)


def _find_balance_sheet_table(all_tables: list[dict[str, Any]]) -> dict[str, Any] | None:
    for table in all_tables:
        role_class = str(table.get("role_class") or "")
        if "21001" in role_class or role_class.endswith("210000"):
            return table
    for table in all_tables:
        title_up = tr_upper(str(table.get("title") or ""))
        if "BİLANÇO" in title_up or "FİNANSAL DURUM TABLOSU" in title_up:
            return table
    return None


def _get_bs_equity_rows(
    all_tables: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    bs = _find_balance_sheet_table(all_tables)
    if bs is None:
        return None, []

    bs_rows = bs.get("rows") or []
    start_idx = 0
    for idx, row in enumerate(bs_rows):
        lbl_up = tr_upper(str(row.get("label") or "")).strip()
        if (
            lbl_up in ("ÖZKAYNAKLAR", "ÖZSERMAYE")
            or lbl_up.startswith("ÖDENMİŞ SERMAYE")
            or lbl_up == "SERMAYE"
        ):
            start_idx = idx
            break
    return bs, bs_rows[start_idx:]


def _find_bs_curr_prev_col_indices(bs: dict[str, Any]) -> tuple[int, int | None]:
    cols = [tr_upper(str(c)) for c in (bs.get("columns") or [])]
    curr_idx = 0
    prev_idx: int | None = 1 if len(cols) > 1 else None

    for idx, col_up in enumerate(cols):
        if "CARİ DÖNEM" in col_up and "TOPLAM" in col_up:
            curr_idx = idx
            break
    for idx, col_up in enumerate(cols):
        if "ÖNCEKİ DÖNEM" in col_up and "TOPLAM" in col_up:
            prev_idx = idx
            break
    if prev_idx is None or prev_idx == curr_idx:
        for idx, col_up in enumerate(cols):
            if idx != curr_idx and "ÖNCEKİ" in col_up:
                prev_idx = idx
                break
    return curr_idx, prev_idx


def _resolve_raw_label_candidates(
    raw_to_candidates: dict[str, list[tuple[int, str]]],
) -> dict[str, str]:
    """Benzersiz ham değerleri veya tekil en derin alt kalem (yaprak) etiketlerini çözer."""
    resolved: dict[str, str] = {}
    for raw_str, candidates in raw_to_candidates.items():
        distinct_labels = {lbl for _, lbl in candidates}
        if len(distinct_labels) == 1:
            resolved[raw_str] = next(iter(distinct_labels))
            continue
        max_indent = max(indent for indent, _ in candidates)
        deepest_labels = {lbl for indent, lbl in candidates if indent == max_indent}
        if len(deepest_labels) == 1:
            resolved[raw_str] = next(iter(deepest_labels))
    return resolved


def _build_bs_equity_raw_map_by_col(
    all_tables: list[dict[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    """Bilançonun özkaynaklar bölümünden Cari ve Önceki dönem ham değer -> kalem adı eşlemeleri kurar."""
    bs, eq_rows = _get_bs_equity_rows(all_tables)
    if bs is None:
        return {}, {}

    curr_idx, prev_idx = _find_bs_curr_prev_col_indices(bs)
    curr_candidates: dict[str, list[tuple[int, str]]] = {}
    prev_candidates: dict[str, list[tuple[int, str]]] = {}

    for row in eq_rows:
        if row.get("is_abstract"):
            continue
        label = str(row.get("label") or "").strip()
        if not label:
            continue
        indent = int(row.get("indent", 0))
        vals = row.get("values") or []
        if curr_idx < len(vals):
            raw = vals[curr_idx].get("raw")
            raw_str = str(raw).strip() if raw is not None else ""
            if raw_str and raw_str not in ("0", "-0"):
                curr_candidates.setdefault(raw_str, []).append((indent, label))
        if prev_idx is not None and prev_idx < len(vals):
            raw = vals[prev_idx].get("raw")
            raw_str = str(raw).strip() if raw is not None else ""
            if raw_str and raw_str not in ("0", "-0"):
                prev_candidates.setdefault(raw_str, []).append((indent, label))

    return (
        _resolve_raw_label_candidates(curr_candidates),
        _resolve_raw_label_candidates(prev_candidates),
    )


def _build_bs_equity_raw_map(all_tables: list[dict[str, Any]]) -> dict[str, str]:
    """Bilançonun özkaynaklar bölümünden benzersiz ham değer -> kalem adı eşlemesi kurar."""
    bs, eq_rows = _get_bs_equity_rows(all_tables)
    if bs is None:
        return {}

    raw_candidates: dict[str, list[tuple[int, str]]] = {}
    for row in eq_rows:
        if row.get("is_abstract"):
            continue
        label = str(row.get("label") or "").strip()
        if not label:
            continue
        indent = int(row.get("indent", 0))
        for val in row.get("values") or []:
            raw = val.get("raw")
            if raw is None:
                continue
            raw_str = str(raw).strip()
            if not raw_str or raw_str in ("0", "-0"):
                continue
            raw_candidates.setdefault(raw_str, []).append((indent, label))

    return _resolve_raw_label_candidates(raw_candidates)


def _find_ending_balance_row(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    fallback: dict[str, Any] | None = None
    candidate: dict[str, Any] | None = None
    for row in rows:
        if row.get("is_abstract"):
            continue
        lbl_up = tr_upper(str(row.get("label") or ""))
        if "DÖNEM SONU" in lbl_up:
            fallback = row
            if "ÖNCEKİ" not in lbl_up:
                candidate = row
    return candidate if candidate is not None else fallback


def _find_beginning_balance_row(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Cari dönem bölümündeki en son Dönem Başı bakiyeleri satırını bulur."""
    candidate: dict[str, Any] | None = None
    fallback: dict[str, Any] | None = None
    for row in rows:
        if row.get("is_abstract"):
            continue
        lbl_up = tr_upper(str(row.get("label") or ""))
        if "DÖNEM BAŞI" in lbl_up:
            candidate = row
        elif "YENİ BAKİYE" in lbl_up or "ÖNCEKİ DÖNEM SONU" in lbl_up:
            fallback = row
    return candidate if candidate is not None else fallback


def _needs_column_repair(col_name: str) -> bool:
    """Sütun adının jenerik veya kaymış başlık kirliliği içerip içermediğini kontrol eder."""
    name = col_name.strip()
    return (
        bool(_GENERIC_COL_RE.match(name))
        or name == "Özkaynaklar"
        or name.startswith("Özkaynaklar -")
        or "Önceki Dönem" in name
        or "Cari Dönem" in name
    )


def normalize_equity_table(
    table: dict[str, Any],
    all_tables: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Özkaynaklar değişim tablosunun jenerik veya kaymış sütun adlarını çözer ve boş sütunları eler."""
    cols = list(table.get("columns") or [])
    rows = list(table.get("rows") or [])
    role_class = str(table.get("role_class") or "")

    if len(cols) == 49:
        cols = list(KAP_EQUITY_COLUMNS_49)
    elif len(cols) == 18 and (
        role_class.endswith("610003")
        or "61000" in role_class
        or is_equity_changes_table(table)
    ):
        cols = list(KAP_BANK_EQUITY_COLUMNS_18)
    elif all_tables and any(_needs_column_repair(c) for c in cols):
        curr_raw_map, prev_raw_map = _build_bs_equity_raw_map_by_col(all_tables)
        any_raw_map = _build_bs_equity_raw_map(all_tables)
        end_row = _find_ending_balance_row(rows)
        beg_row = _find_beginning_balance_row(rows)
        end_vals = (end_row.get("values") or []) if end_row is not None else []
        beg_vals = (beg_row.get("values") or []) if beg_row is not None else []

        for idx, col_name in enumerate(cols):
            if not _needs_column_repair(col_name):
                continue

            matched_label: str | None = None
            if idx < len(end_vals):
                raw = end_vals[idx].get("raw")
                raw_str = str(raw).strip() if raw is not None else ""
                if raw_str:
                    matched_label = curr_raw_map.get(raw_str) or any_raw_map.get(raw_str)

            if matched_label is None and idx < len(beg_vals):
                raw = beg_vals[idx].get("raw")
                raw_str = str(raw).strip() if raw is not None else ""
                if raw_str:
                    matched_label = prev_raw_map.get(raw_str) or any_raw_map.get(raw_str)

            if matched_label:
                cols[idx] = matched_label

    updated = {**table, "columns": cols}
    return drop_empty_columns(updated)
