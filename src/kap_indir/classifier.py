"""KAP bildirim ve ek dosya sınıflandırma, dil filtresi ve konsolidasyon seçimi."""

from __future__ import annotations

import re
from typing import Literal

from bs4 import BeautifulSoup

from kap_indir.models import (
    AttachmentCandidate,
    AttachmentLang,
    ConsolidationType,
    DisclosureCategory,
    DisclosureRecord,
    tr_lower,
)

ConsolidationPref = Literal["auto", "konsolide", "solo", "hepsi"]
LangPref = Literal["tr", "en", "all"]

_EN_TOKEN_RE = re.compile(
    r"(?<![a-zçğıöşü])(ing|eng|english|ingilizce|en|fs|fr_en)(?![a-zçğıöşü])"
)
_EN_PHRASES = (
    "financial statements",
    "activity report",
    "annual report",
    "interim report",
    "consolidated financial",
    "independent auditor",
    "board of directors report",
)
_TR_INDICATORS = (
    "eylül",
    "haziran",
    "mart",
    "aralık",
    "ocak",
    "şubat",
    "nisan",
    "mayıs",
    "temmuz",
    "ağustos",
    "ekim",
    "kasım",
    "faaliyet",
    "finansal",
    "dipnot",
    "konsolide",
    "raporu",
    "tablo",
    "yıllık",
    "ara dönem",
    "denetim",
    "solo",
    "bilanço",
)


def classify_disclosure(rec: DisclosureRecord) -> DisclosureCategory:
    """Bildirimi 'financial', 'activity' veya 'ignore' olarak sınıflandırır."""
    if rec.year is None or rec.period not in {1, 2, 3, 4}:
        return "ignore"

    subj = tr_lower(rec.subject).strip()
    if not subj:
        return "ignore"

    # Sorumluluk beyanları, sürdürülebilirlik ve entegre raporları ele
    if any(
        excluded in subj
        for excluded in ("sorumluluk", "sürdürülebilirlik", "entegre rapor", "tsrs")
    ):
        return "ignore"

    if subj == "finansal rapor" or subj.startswith("finansal rapor"):
        return "financial"

    if "faaliyet raporu" in subj:
        return "activity"

    return "ignore"


def detect_consolidation_from_html(html: str | None) -> ConsolidationType:
    """Bildirim HTML'indeki financial-header-table tablosundan konsolidasyon niteliğini okur."""
    if not html:
        return "bilinmiyor"

    # Hızlı regex/metin kontrolü önce, gerekirse BeautifulSoup
    if "financial-header-table" not in html:
        return "bilinmiyor"

    soup = BeautifulSoup(html, "lxml")
    header_table = soup.find("table", class_="financial-header-table")
    if not header_table:
        return "bilinmiyor"

    for row in header_table.find_all("tr"):
        cells = row.find_all(["td", "th"])
        if len(cells) < 2:
            continue
        key = tr_lower(cells[0].get_text(" ", strip=True))
        val = tr_lower(cells[1].get_text(" ", strip=True))
        if "finansal tablo niteliği" in key or "nitelik" in key:
            if "konsolide olmayan" in val or "solo" in val:
                return "solo"
            if "konsolide" in val:
                return "konsolide"
    return "bilinmiyor"


def detect_consolidation(
    html: str | None = None,
    subject: str = "",
    filenames: list[str] | None = None,
    summary: str = "",
) -> ConsolidationType:
    """Öncelik sırasıyla HTML header, subject/summary ve dosya adlarından konsolidasyon türünü bulur."""
    from_html = detect_consolidation_from_html(html)
    if from_html != "bilinmiyor":
        return from_html

    for text in (subject, summary):
        low = tr_lower(text)
        if "konsolide olmayan" in low or re.search(r"(?<![a-zçğıöşü])solo(?![a-zçğıöşü])", low):
            return "solo"
        if "konsolide" in low:
            return "konsolide"

    for fname in filenames or []:
        low = tr_lower(fname)
        if "konsolide olmayan" in low or re.search(r"(?<![a-zçğıöşü])solo(?![a-zçğıöşü])", low):
            return "solo"
        if "konsolide" in low:
            return "konsolide"

    return "bilinmiyor"


def detect_attachment_lang(filename: str) -> AttachmentLang:
    """Ek dosya adından (ör. 'THY AO İng Eylül 2026.pdf') Türkçe / İngilizce ayrımı yapar."""
    low_tr = tr_lower(filename)
    stem_tr = re.sub(r"\.[a-z0-9]{1,5}$", "", low_tr)
    # İngilizce kelimelerde büyük 'I' Türkçe küçültmede 'ı' olur (örn. 'Interim' -> 'ınterim');
    # İngilizce kontrolü için ASCII lowercase (I -> i) de kontrol edilmelidir.
    stem_ascii = re.sub(r"\.[a-z0-9]{1,5}$", "", filename.lower())

    if (
        any(phrase in stem_ascii for phrase in _EN_PHRASES)
        or any(phrase in stem_tr for phrase in _EN_PHRASES)
        or _EN_TOKEN_RE.search(stem_tr)
        or _EN_TOKEN_RE.search(stem_ascii)
    ):
        return "en"

    if any(tok in stem_tr for tok in _TR_INDICATORS):
        return "tr"

    return "unknown"


def filter_attachments_by_lang(
    candidates: list[AttachmentCandidate],
    lang: LangPref = "tr",
) -> list[AttachmentCandidate]:
    """Dil tercihine göre ekleri filtreler; tek ek varsa asla elemez."""
    if lang == "all" or len(candidates) <= 1:
        return list(candidates)

    if lang == "tr":
        non_en = [c for c in candidates if c.lang != "en"]
        return non_en if non_en else list(candidates)

    if lang == "en":
        only_en = [c for c in candidates if c.lang == "en"]
        return only_en if only_en else list(candidates)

    return list(candidates)


def pick_latest_by_consolidation(
    records: list[DisclosureRecord],
) -> dict[ConsolidationType, DisclosureRecord]:
    """Aynı kategori+çeyrek içindeki kayıtları konsolidasyon tipine göre gruplayıp en güncel revizyonu seçer."""
    by_cons: dict[ConsolidationType, DisclosureRecord] = {}
    ordered = sorted(records, key=lambda r: (r.publish_dt, r.disclosure_index), reverse=True)
    for rec in ordered:
        cons = detect_consolidation(subject=rec.subject, summary=rec.summary)
        if cons not in by_cons:
            by_cons[cons] = rec
    return by_cons


def choose_consolidation_variants(
    candidates_by_cons: dict[ConsolidationType, DisclosureRecord],
    pref: ConsolidationPref = "auto",
) -> list[tuple[ConsolidationType, DisclosureRecord]]:
    """Kullanıcı tercihine göre indirilecek konsolidasyon varyantlarını seçer."""
    if not candidates_by_cons:
        return []

    if pref == "hepsi":
        order: list[ConsolidationType] = ["konsolide", "solo", "bilinmiyor"]
        return [(c, candidates_by_cons[c]) for c in order if c in candidates_by_cons]

    if pref == "konsolide":
        if "konsolide" in candidates_by_cons:
            return [("konsolide", candidates_by_cons["konsolide"])]
        if "bilinmiyor" in candidates_by_cons:
            return [("bilinmiyor", candidates_by_cons["bilinmiyor"])]
        return []

    if pref == "solo":
        if "solo" in candidates_by_cons:
            return [("solo", candidates_by_cons["solo"])]
        if "bilinmiyor" in candidates_by_cons:
            return [("bilinmiyor", candidates_by_cons["bilinmiyor"])]
        return []

    # pref == "auto": Konsolide varsa önce onu, yoksa solo, yoksa bilinmiyor
    for key in ("konsolide", "solo", "bilinmiyor"):
        if key in candidates_by_cons:
            return [(key, candidates_by_cons[key])]
    return []
