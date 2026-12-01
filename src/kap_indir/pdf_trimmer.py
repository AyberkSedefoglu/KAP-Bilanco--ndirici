"""KAP Dipnotlar PDF dosyalarını hedef analiz bölümlerine göre kırpan modül."""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter

from kap_indir.models import tr_lower, tr_upper

# --- Sabitler ve Anahtar Kelime Kümeleri ---

_TOC_SCAN_LIMIT = 12
_MAX_NOTE_NUMBER = 50

_DIPNOT2_TITLE_KEYWORDS: tuple[str, ...] = (
    "SUNUMUNA İLİŞKİN ESASLAR",
    "MUHASEBE POLİTİKALARI",
    "FİNANSAL TABLOLARIN HAZIRLANMA ESASLARI",
)

_DIPNOT2_POLICY_MARKERS: tuple[str, ...] = (
    "YENİ VE REVİZE EDİLMİŞ",
    "MUHASEBE POLİTİKALARININ ÖZETİ",
)

_TMS29_ANCHOR_KEYWORDS: tuple[str, ...] = (
    "TMS 29",
    "ENFLASYON MUHASEBESİ",
    "YÜKSEK ENFLASYONLU EKONOMİLERDE",
)

_TMS29_INDEX_KEYWORDS: tuple[str, ...] = (
    "ENDEKS",
    "TÜFE",
    "DÜZELTME KATSAYI",
    "KATSAYI",
    "BİLEŞİK ENFLASYON",
)

_SUMMARY_STATEMENT_MARKERS: tuple[str, ...] = (
    "ÖZET KONSOLİDE FİNANSAL DURUM TABLOSU",
    "KONSOLİDE FİNANSAL DURUM TABLOSU",
    "FİNANSAL DURUM TABLOSU",
    "KAR VEYA ZARAR TABLOSU",
    "KAR VEYA ZARAR VE DİĞER KAPSAMLI GELİR",
    "DİĞER KAPSAMLI GELİR TABLO",
    "ÖZKAYNAKLAR DEĞİŞİM TABLOSU",
    "NAKİT AKIŞ TABLOSU",
    "KONSOLİDE BİLANÇO",
)

# --- Regex Kalıpları ---

# İçindekiler satırı: "NOT 1 ... 7" veya "NOT 2 ... 7-16" veya "1. ORGANİZASYON ... 7"
_TOC_NOTE_START_RE = re.compile(
    r"^(?:(?:DİPNOT|NOT)\s+(\d{1,2})\b\s*[-–:.]?\s*|(\d{1,2})\.\s+)(.+)$",
    re.IGNORECASE,
)
_TOC_PAGE_RANGE_TAIL_RE = re.compile(
    r"[.\s·…]*?(\d{1,4})(?:\s*[-–]\s*(\d{1,4}))?\s*$"
)
_TOC_DOTTED_LINE_RE = re.compile(
    r"(?:DİPNOT|NOT|\b\d{1,2}\.)\s*.*\.{3,}\s*\d+(?:\s*[-–]\s*\d+)?\s*$",
    re.IGNORECASE,
)

# Gövde başlığı: "NOT 1 - ..." veya "DİPNOT 1: ..."
_EXPLICIT_NOTE_HEADING_RE = re.compile(
    r"^(?:DİPNOT|NOT)\s+(\d{1,2})\s*(?:[-–:.]\s*|\s+)([^\n]{2,})$",
    re.IGNORECASE,
)
# Gövde başlığı (numaralı): "1. GRUP’UN ORGANİZASYONU..." veya "1 - GRUP..."
_NUMBERED_NOTE_HEADING_RE = re.compile(
    r"^(\d{1,2})\s*(?:\.|[-–])\s+([A-ZÇĞİÖŞÜ][^\n]{2,})$"
)

_DEVAMI_SUFFIX_RE = re.compile(r"\s*\(\s*devam[ıi]\s*\)\s*$", re.IGNORECASE)
_TABULAR_DATA_RE = re.compile(
    r"(?:\d{1,3}(?:\.\d{3})+|\(\s*\d{1,3}(?:\.\d{3})+\s*\)|(?:\s+-){2,}\s*$|\s+\d+\s+\d+\s*$)"
)
_DIPNOT2_POLICY_SUBSECTION_RE = re.compile(
    r"(?:^|\n)\s*(?:2\.[B-E]\b|2\.[2-9]\b|ÖNEMLİ\s+MUHASEBE\s+POLİTİKALARI)",
    re.IGNORECASE,
)
_HEADER_NOISE_LINE_RE = re.compile(
    r"^(?:sayfa|\(tutarlar|herkese\s+açık|sınırlı\s+denetim|bağımsız\s+denetim|\d{1,4})$",
    re.IGNORECASE,
)
_TR_MONTH_START_RE = re.compile(
    r"^(?:OCAK|ŞUBAT|MART|NİSAN|MAYIS|HAZİRAN|TEMMUZ|AĞUSTOS|EYLÜL|EKİM|KASIM|ARALIK)\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class FootnoteTrimResult:
    """Dipnot PDF kırpma işleminin yapılandırılmış sonucu."""

    source_path: Path
    output_path: Path
    total_pages: int
    kept_pages: list[int]
    dropped_pages: list[int]
    kept_sections: list[dict[str, Any]]
    strategy_used: str


@dataclass(slots=True)
class _TocEntry:
    note_num: int
    title: str
    printed_start: int
    printed_end: int


@dataclass(slots=True)
class _NoteSpan:
    note_num: int
    title: str
    start_page: int
    end_page: int
    explicit_pages: set[int]


def default_trimmed_pdf_path(pdf_path: Path) -> Path:
    """Verilen Dipnot PDF yolu için varsayılan kırpılmış `_Ozet` dosya yolunu üretir."""
    stem = pdf_path.stem
    suffix = pdf_path.suffix or ".pdf"
    if "dipnot" in tr_lower(stem):
        return pdf_path.with_name(f"{stem}_Ozet{suffix}")
    return pdf_path.with_name(f"{stem}_Dipnotlar_Ozet{suffix}")


def _clean_heading_title(raw_title: str) -> str:
    cleaned = _DEVAMI_SUFFIX_RE.sub("", raw_title).strip()
    cleaned = re.sub(r"[.\s·…]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def _uppercase_letter_ratio(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    upper_count = sum(1 for ch in letters if ch.isupper())
    return upper_count / len(letters)


def _starts_with_tr_month(raw_title: str) -> bool:
    """Tarih sütun başlıklarının ('30 Eylül ...') dipnot başlığı sanılmasını engeller."""
    return bool(_TR_MONTH_START_RE.match(tr_upper(raw_title.strip())))


def _is_plausible_numbered_heading(raw_title: str) -> bool:
    """Sayısal tablo satırlarını ve cümle içi madde imlerini gerçek dipnot başlıklarından ayırır."""
    if _TOC_DOTTED_LINE_RE.search(raw_title) or _starts_with_tr_month(raw_title):
        return False
    cleaned = _clean_heading_title(raw_title)
    if len(cleaned) < 4:
        return False
    if _TABULAR_DATA_RE.search(cleaned):
        return False
    # Gerçek KAP numaralı dipnot başlıkları büyük harf ağırlıklıdır (örn. "1. GRUP'UN ORGANİZASYONU...")
    return _uppercase_letter_ratio(cleaned) >= 0.70


def _detect_toc_pages(page_texts_upper: dict[int, str], total_pages: int) -> list[int]:
    toc_pages: list[int] = []
    scan_until = min(_TOC_SCAN_LIMIT, total_pages)
    for page_num in range(1, scan_until + 1):
        text_up = page_texts_upper[page_num]
        lines = [ln.strip() for ln in text_up.splitlines() if ln.strip()]
        dotted_count = sum(1 for ln in lines if _TOC_DOTTED_LINE_RE.search(ln))
        has_icindekiler = "İÇİNDEKİLER" in text_up
        if (has_icindekiler and (dotted_count >= 1 or page_num <= 6)) or dotted_count >= 3:
            toc_pages.append(page_num)
    return toc_pages


def _parse_toc_entries(page_texts: dict[int, str], toc_pages: list[int]) -> list[_TocEntry]:
    entries_by_num: dict[int, _TocEntry] = {}
    for page_num in toc_pages:
        lines = [ln.strip() for ln in page_texts[page_num].splitlines() if ln.strip()]
        pending_num: int | None = None
        pending_parts: list[str] = []

        def _flush_pending(candidate_text: str, note_num: int) -> bool:
            tail = _TOC_PAGE_RANGE_TAIL_RE.search(candidate_text)
            if tail and (
                ".." in candidate_text
                or "··" in candidate_text
                or "…" in candidate_text
                or re.search(r"\s{2,}\d{1,4}(?:\s*[-–]\s*\d{1,4})?\s*$", candidate_text)
            ):
                p_start = int(tail.group(1))
                p_end = int(tail.group(2)) if tail.group(2) else p_start
                title_part = candidate_text[: tail.start()].strip()
                title = _clean_heading_title(title_part)
                if title and 1 <= note_num <= _MAX_NOTE_NUMBER and 1 <= p_start <= 2000:
                    entries_by_num.setdefault(
                        note_num,
                        _TocEntry(
                            note_num=note_num,
                            title=title,
                            printed_start=p_start,
                            printed_end=max(p_start, p_end),
                        ),
                    )
                return True
            return False

        for line in lines:
            match = _TOC_NOTE_START_RE.match(line)
            if match:
                note_num = int(match.group(1) or match.group(2))
                rest = match.group(3).strip()
                if not _flush_pending(rest, note_num):
                    pending_num = note_num
                    pending_parts = [rest]
                else:
                    pending_num = None
                    pending_parts = []
                continue

            if pending_num is not None:
                pending_parts.append(line)
                joined = " ".join(pending_parts)
                if _flush_pending(joined, pending_num):
                    pending_num = None
                    pending_parts = []

    return sorted(entries_by_num.values(), key=lambda e: (e.printed_start, e.note_num))


def _scan_body_headings(
    page_texts: dict[int, str],
    start_page: int,
    total_pages: int,
) -> tuple[dict[int, tuple[int, str]], dict[int, set[int]], dict[tuple[int, int], int]]:
    """
    Gövde sayfalarındaki dipnot başlıklarını tarar.

    Dönüş:
    - first_starts: note_num -> (ilk_start_pdf_page, başlık)
    - page_notes: pdf_page -> bu sayfada başlığı görülen note_num kümesi
    - heading_line_indices: (pdf_page, note_num) -> başlığın sayfa satır indeksi
    """
    raw_hits: list[tuple[int, int, int, str, bool, bool]] = []
    # (page_num, line_idx, note_num, title, is_devami, is_explicit_not)
    explicit_count = 0

    for page_num in range(start_page, total_pages + 1):
        lines = [ln.strip() for ln in page_texts[page_num].splitlines() if ln.strip()]
        for line_idx, line in enumerate(lines):
            if _TOC_DOTTED_LINE_RE.search(line):
                continue

            m_exp = _EXPLICIT_NOTE_HEADING_RE.match(line)
            if m_exp:
                note_num = int(m_exp.group(1))
                if 1 <= note_num <= _MAX_NOTE_NUMBER:
                    raw_title = m_exp.group(2).strip()
                    if not _starts_with_tr_month(raw_title) and not _TABULAR_DATA_RE.search(raw_title):
                        is_devami = bool(_DEVAMI_SUFFIX_RE.search(raw_title))
                        title = _clean_heading_title(raw_title)
                        if len(title) >= 3:
                            explicit_count += 1
                            raw_hits.append((page_num, line_idx, note_num, title, is_devami, True))
                continue

            m_num = _NUMBERED_NOTE_HEADING_RE.match(line)
            if m_num:
                note_num = int(m_num.group(1))
                if 1 <= note_num <= _MAX_NOTE_NUMBER:
                    raw_title = m_num.group(2).strip()
                    if _is_plausible_numbered_heading(raw_title):
                        is_devami = bool(_DEVAMI_SUFFIX_RE.search(raw_title))
                        title = _clean_heading_title(raw_title)
                        raw_hits.append((page_num, line_idx, note_num, title, is_devami, False))

    # Belge açıkça "NOT X" / "DİPNOT X" stili kullanıyorsa çıplak "N. BAŞLIK" yanlış pozitiflerini ele
    use_explicit_only = explicit_count >= 3
    first_starts: dict[int, tuple[int, str]] = {}
    page_notes: dict[int, set[int]] = {}
    heading_line_indices: dict[tuple[int, int], int] = {}
    max_seen_note = 0

    for page_num, line_idx, note_num, title, is_devami, is_explicit in raw_hits:
        if use_explicit_only and not is_explicit:
            continue
        # Çıplak numaralı başlıklarda geriye sıçrayan tablo satırlarını engelle
        if not is_explicit and not is_devami and max_seen_note >= 2 and note_num < max_seen_note:
            continue

        page_notes.setdefault(page_num, set()).add(note_num)
        heading_line_indices.setdefault((page_num, note_num), line_idx)

        if note_num not in first_starts and not is_devami:
            first_starts[note_num] = (page_num, title)
            if note_num > max_seen_note:
                max_seen_note = note_num
        elif note_num not in first_starts and is_devami:
            # Başlangıç sayfası tespit edilememişse devam sayfasından yedek kayıt aç
            first_starts[note_num] = (page_num, title)
            if note_num > max_seen_note:
                max_seen_note = note_num

    return first_starts, page_notes, heading_line_indices


def _has_body_content_before_line(page_text: str, line_idx: int) -> bool:
    """Bir sayfadaki not başlığından önce önceki nota ait gövde içeriği olup olmadığını kontrol eder."""
    if line_idx <= 0:
        return False
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    preceding = lines[:line_idx]
    if len(preceding) <= 4:
        return False
    # Standart KAP tekrar eden sayfa üstbilgisi genelde ilk 4-6 satırdır
    body_like = 0
    for idx, ln in enumerate(preceding):
        if idx < 4:
            continue
        if _HEADER_NOISE_LINE_RE.match(ln):
            continue
        up = tr_upper(ln)
        if (
            "ÖZET KONSOLİDE" in up
            or "FİNANSAL TABLOLARA İLİŞKİN" in up
            or "TUTARLAR" in up
            or "HESAP DÖNEMİNE AİT" in up
            or "ANONİM" in up
            or "A.Ş." in up
            or up in {"EDİLMİŞTİR.)", "GÖSTERİLMİŞTİR.)", "İFADE EDİLMİŞTİR.)"}
            or up.endswith("EDİLMİŞTİR.)")
        ):
            continue
        body_like += 1
    return body_like >= 1


def _resolve_note1_start(raw_nodes: list[tuple[int, int, str, int | None]]) -> int:
    """Dipnot 1'in (yoksa en erken <=3 numaralı veya ilk dipnotun) başlangıç sayfasını döndürür."""
    for start_p, num, _, _ in raw_nodes:
        if num == 1:
            return start_p
    early_starts = [start_p for start_p, num, _, _ in raw_nodes if num <= 3]
    if early_starts:
        return min(early_starts)
    return raw_nodes[0][0]


def _build_note_spans(
    toc_entries: list[_TocEntry],
    first_starts: dict[int, tuple[int, str]],
    page_notes: dict[int, set[int]],
    heading_line_indices: dict[tuple[int, int], int],
    page_texts: dict[int, str],
    toc_end: int,
    total_pages: int,
) -> list[_NoteSpan]:
    toc_by_num = {entry.note_num: entry for entry in toc_entries}

    # Sayfa ofseti kalibrasyonu: pdf_page - printed_page
    offsets = [
        first_starts[num][0] - entry.printed_start
        for num, entry in toc_by_num.items()
        if num in first_starts
    ]
    page_offset = Counter(offsets).most_common(1)[0][0] if offsets else 0

    all_note_nums = sorted(set(first_starts) | set(toc_by_num))
    if not all_note_nums:
        return []

    raw_nodes: list[tuple[int, int, str, int | None]] = []
    min_body_page = min(total_pages, toc_end + 1)
    for num in all_note_nums:
        toc_entry = toc_by_num.get(num)
        if num in first_starts:
            start_p, head_title = first_starts[num]
            title = toc_entry.title if toc_entry and len(toc_entry.title) > len(head_title) else head_title
        else:
            assert toc_entry is not None
            start_p = max(min_body_page, min(total_pages, toc_entry.printed_start + page_offset))
            title = toc_entry.title

        toc_end_pdf: int | None = None
        if toc_entry is not None:
            toc_end_pdf = max(start_p, min(total_pages, toc_entry.printed_end + page_offset))

        raw_nodes.append((start_p, num, title, toc_end_pdf))

    raw_nodes.sort(key=lambda item: (item[0], item[1]))
    note1_start = _resolve_note1_start(raw_nodes)
    raw_nodes = [node for node in raw_nodes if node[0] >= note1_start]
    if not raw_nodes:
        return []

    spans: list[_NoteSpan] = []
    for idx, (start_p, num, title, toc_end_pdf) in enumerate(raw_nodes):
        explicit_pages = {p for p, nums in page_notes.items() if num in nums}
        if idx + 1 < len(raw_nodes):
            next_start, next_num, _, _ = raw_nodes[idx + 1]
            if next_start <= start_p:
                end_p = start_p
            else:
                shared_boundary = (
                    num in page_notes.get(next_start, set())
                    or (toc_end_pdf is not None and toc_end_pdf >= next_start)
                    or _has_body_content_before_line(
                        page_texts[next_start],
                        heading_line_indices.get((next_start, next_num), 0),
                    )
                )
                end_p = next_start if shared_boundary else next_start - 1
        else:
            end_p = total_pages

        end_p = max(start_p, min(total_pages, end_p))
        spans.append(
            _NoteSpan(
                note_num=num,
                title=title,
                start_page=start_p,
                end_page=end_p,
                explicit_pages=explicit_pages,
            )
        )

    return spans


def _is_dipnot2(note_num: int, title_upper: str) -> bool:
    if note_num == 2:
        return True
    return any(kw in title_upper for kw in _DIPNOT2_TITLE_KEYWORDS)


def _is_tms29_index_page(page_text: str, page_upper: str) -> bool:
    has_anchor = any(kw in page_upper for kw in _TMS29_ANCHOR_KEYWORDS)
    has_index_kw = any(kw in page_upper for kw in _TMS29_INDEX_KEYWORDS)
    if not (has_anchor and has_index_kw):
        return False

    # 2.b-2.e veya muhasebe politikaları alt başlığı varsa mutlaka endeks/katsayı sayıları içermeli
    if _DIPNOT2_POLICY_SUBSECTION_RE.search(page_upper):
        has_numeric_coeff = bool(re.search(r"\d+[.,]\d+", page_text))
        if not has_numeric_coeff:
            return False
    return True


def _is_dipnot2_policy_page(page_upper: str) -> bool:
    """Dipnot 2 içindeki standart TFRS/muhasebe politikası şablon sayfalarını tanır."""
    if _DIPNOT2_POLICY_SUBSECTION_RE.search(page_upper):
        return True
    return any(marker in page_upper for marker in _DIPNOT2_POLICY_MARKERS)


def _is_summary_statement_page(page_upper: str) -> bool:
    normalized = re.sub(r"\s+", " ", page_upper)
    return any(marker in normalized for marker in _SUMMARY_STATEMENT_MARKERS)


def _write_pdf_atomic(reader: PdfReader, kept_pages: list[int], target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f"{target_path.name}.part")
    writer = PdfWriter()
    for page_num in kept_pages:
        writer.add_page(reader.pages[page_num - 1])
    try:
        with tmp_path.open("wb") as handle:
            writer.write(handle)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def trim_footnotes_pdf(pdf_path: Path, output_path: Path | None = None) -> FootnoteTrimResult:
    """
    KAP Dipnotlar PDF dosyasını inceleyip hedef analiz dışı bölümleri kırpar.

    Kapak (1. sayfa), İçindekiler, Dipnot 2 içindeki TMS 29 endeks/katsayı sayfaları
    ve Dipnot 1'den son dipnota kadar tüm dipnot bölümleri korunur; Dipnot 1 öncesi
    özet finansal tablolar ve Dipnot 2'nin standart TFRS/muhasebe politikası sayfaları çıkarılır.
    """
    source = Path(pdf_path)
    target = Path(output_path) if output_path is not None else default_trimmed_pdf_path(source)

    reader = PdfReader(str(source))
    total_pages = len(reader.pages)
    if total_pages == 0:
        _write_pdf_atomic(reader, [], target)
        return FootnoteTrimResult(
            source_path=source,
            output_path=target,
            total_pages=0,
            kept_pages=[],
            dropped_pages=[],
            kept_sections=[],
            strategy_used="empty_pdf",
        )

    page_texts: dict[int, str] = {}
    page_texts_upper: dict[int, str] = {}
    for idx, page in enumerate(reader.pages, start=1):
        txt = page.extract_text() or ""
        page_texts[idx] = txt
        page_texts_upper[idx] = tr_upper(txt)

    toc_pages = _detect_toc_pages(page_texts_upper, total_pages)
    toc_end = max(toc_pages) if toc_pages else 1
    toc_entries = _parse_toc_entries(page_texts, toc_pages)

    body_scan_start = min(total_pages, toc_end + 1) if total_pages > 1 else 1
    first_starts, page_notes, heading_line_indices = _scan_body_headings(
        page_texts,
        start_page=body_scan_start,
        total_pages=total_pages,
    )

    spans = _build_note_spans(
        toc_entries=toc_entries,
        first_starts=first_starts,
        page_notes=page_notes,
        heading_line_indices=heading_line_indices,
        page_texts=page_texts,
        toc_end=toc_end,
        total_pages=total_pages,
    )

    kept_set: set[int] = {1}
    kept_sections: list[dict[str, Any]] = [
        {"note": None, "title": "Kapak", "pages": [1], "reason": "cover"}
    ]

    if toc_pages:
        toc_non_cover = [p for p in toc_pages if p != 1]
        kept_set.update(toc_pages)
        if toc_non_cover:
            kept_sections.append(
                {"note": None, "title": "İçindekiler", "pages": sorted(toc_non_cover), "reason": "toc"}
            )

    if spans:
        strategy_used = "toc_and_headings"
        last_span_idx = len(spans) - 1
        for idx, span in enumerate(spans):
            title_up = tr_upper(span.title)
            span_pages = list(range(span.start_page, span.end_page + 1))

            if _is_dipnot2(span.note_num, title_up):
                tms_pages = [
                    p
                    for p in span_pages
                    if _is_tms29_index_page(page_texts[p], page_texts_upper[p])
                ]
                if tms_pages:
                    kept_set.update(tms_pages)
                    kept_sections.append(
                        {
                            "note": str(span.note_num),
                            "title": span.title,
                            "pages": tms_pages,
                            "reason": "tms29_index_table",
                        }
                    )
                continue

            reason = "last_note" if idx == last_span_idx else "note_kept"
            kept_set.update(span_pages)
            kept_sections.append(
                {
                    "note": str(span.note_num),
                    "title": span.title,
                    "pages": span_pages,
                    "reason": reason,
                }
            )
    else:
        strategy_used = "keyword_fallback"
        fallback_pages: list[int] = []
        tms_pages_fb: list[int] = []
        seen_footnote = False
        for p in range(2, total_pages + 1):
            if p in kept_set:
                continue
            txt = page_texts[p]
            up = page_texts_upper[p]
            if _is_tms29_index_page(txt, up):
                kept_set.add(p)
                tms_pages_fb.append(p)
                seen_footnote = True
                continue
            if not seen_footnote and _is_summary_statement_page(up) and "FİNANSAL TABLOLARA İLİŞKİN" not in up:
                continue
            seen_footnote = True
            if _is_dipnot2_policy_page(up):
                continue
            kept_set.add(p)
            fallback_pages.append(p)

        if tms_pages_fb:
            kept_sections.append(
                {
                    "note": "2",
                    "title": "TMS 29 Enflasyon Endeksleri",
                    "pages": tms_pages_fb,
                    "reason": "tms29_index_table",
                }
            )
        if fallback_pages:
            kept_sections.append(
                {
                    "note": None,
                    "title": "Korunan Dipnot Sayfaları",
                    "pages": fallback_pages,
                    "reason": "keyword_fallback",
                }
            )

    kept_pages = sorted(kept_set)
    dropped_pages = [p for p in range(1, total_pages + 1) if p not in kept_set]

    _write_pdf_atomic(reader, kept_pages, target)

    return FootnoteTrimResult(
        source_path=source,
        output_path=target,
        total_pages=total_pages,
        kept_pages=kept_pages,
        dropped_pages=dropped_pages,
        kept_sections=kept_sections,
        strategy_used=strategy_used,
    )
