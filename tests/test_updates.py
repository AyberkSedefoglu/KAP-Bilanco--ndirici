"""KAP indirici 5 temel güncelleme paketi için kapsamlı birim ve entegrasyon testleri."""

from __future__ import annotations

import json
import re
import shutil
import tkinter as tk
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from kap_indir import cli
from kap_indir.bundle import build_ticker_analysis_package, merge_analysis_package
from kap_indir.equity_columns import is_equity_changes_table
from kap_indir.gui import KapIndirApp
from kap_indir.models import tr_upper
from kap_indir.pdf_trimmer import trim_footnotes_pdf
from kap_indir.registry import BistRegistry
from kap_indir.service import parse_quarters_spec
from kap_indir.table_parser import parse_financial_tables, reprocess_json_payload

REPO_ROOT = Path(__file__).resolve().parent.parent
RAPORLAR_DIR = REPO_ROOT / "raporlar"

_TR_PDF_CMAP = """/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Usage 0 >> def
/CMapName /Adobe-Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
6 beginbfchar
<80> <011E>
<81> <0130>
<82> <015E>
<83> <011F>
<84> <0131>
<85> <015F>
endbfchar
endcmap
CMapName currentdict /CMap defineresource pop
end
end"""

_TR_BYTE_MAP: dict[str, bytes] = {
    "Ğ": b"\x80",
    "İ": b"\x81",
    "Ş": b"\x82",
    "ğ": b"\x83",
    "ı": b"\x84",
    "ş": b"\x85",
}


def _encode_pdf_turkish(text: str) -> bytes:
    """Türkçe karakterleri WinAnsi + ToUnicode CMap baytlarına dönüştürür."""
    out = bytearray()
    for ch in text:
        if ch in _TR_BYTE_MAP:
            out.extend(_TR_BYTE_MAP[ch])
        else:
            out.extend(ch.encode("cp1252", errors="replace"))
    return bytes(out)


def _create_synthetic_pdf(dest: Path, pages_lines: list[list[str]]) -> Path:
    """pypdf kullanarak metin çıkarılabilir sentetik çok sayfalı PDF üretir."""
    writer = PdfWriter()
    cmap_stream = DecodedStreamObject()
    cmap_stream.set_data(_TR_PDF_CMAP.encode("ascii"))
    cmap_ref = writer._add_object(cmap_stream)

    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            NameObject("/ToUnicode"): cmap_ref,
        }
    )
    font_ref = writer._add_object(font_dict)

    for lines in pages_lines:
        page = writer.add_blank_page(width=595, height=842)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        ops = [b"BT", b"/F1 11 Tf", b"50 780 Td", b"14 TL"]
        for ln in lines:
            raw = _encode_pdf_turkish(ln).replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
            ops.append(b"(" + raw + b") Tj T*")
        ops.append(b"ET")
        stream = DecodedStreamObject()
        stream.set_data(b"\n".join(ops))
        page[NameObject("/Contents")] = writer._add_object(stream)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as handle:
        writer.write(handle)
    return dest


def _sample_metadata(ticker: str = "TEST", quarter_key: str = "2025-Q3") -> dict[str, Any]:
    year_str, q_str = quarter_key.split("-Q")
    return {
        "ticker": ticker,
        "company_title": f"{ticker} A.Ş.",
        "quarter_key": quarter_key,
        "year": int(year_str),
        "period": int(q_str),
        "rule_type": "9 Aylık" if q_str == "3" else "Yıllık",
        "disclosure_index": 1234567,
        "publish_date": "01.11.2025 18:00:00",
        "source_url": "https://www.kap.org.tr/tr/Bildirim/1234567",
    }


def _make_row_html(
    concept_id: str,
    label: str,
    values: list[tuple[str | None, str]],
    *,
    indent: int = 0,
    is_abstract: bool = False,
    is_total: bool = False,
) -> str:
    spaces = "".join('<span class="space"> </span>' for _ in range(indent))
    row_cls = ' class="abstract-row"' if is_abstract else ""
    panel_classes = ["taxonomy-title-panel"]
    if is_abstract:
        panel_classes.append("taxonomy-abstract-title")
    if is_total:
        panel_classes.append("totalLabel")
    panel_cls_str = " ".join(panel_classes)

    val_cells: list[str] = []
    if not is_abstract:
        for raw, fmt in values:
            lbl_cls = "taxonomy-label-field totalLabel" if is_total else "taxonomy-label-field"
            title_attr = f' title="{raw}"' if raw is not None else ""
            val_cells.append(
                f'<td class="taxonomy-context-value"><div class="{lbl_cls}"{title_attr}>{fmt}</div></td>'
            )

    return f"""
    <tr{row_cls}>
      <td class="taxonomy-field-name-cell"><div class="taxonomy-field-name">{concept_id}|</div></td>
      <td></td>
      <td class="taxonomy-field-title">
        <table class="{panel_cls_str}">
          <tbody><tr><td>{spaces}</td><td><div class="content-tr">{label}</div></td></tr></tbody>
        </table>
      </td>
      <td class="taxonomy-footnote-cell"><div class="taxonomy-footnote-value"></div></td>
      {"".join(val_cells)}
    </tr>
    """


# ---------------------------------------------------------------------------
# 1. Gereksinim: Boş Satır ve Boş Soyut Başlık Temizleme
# ---------------------------------------------------------------------------


def test_prunes_empty_rows_and_nested_abstract_headers_while_preserving_zero() -> None:
    """Boş veri satırları ve içi tamamen boş iç içe soyut başlıklar ayıklanmalı, '0' korunmalıdır."""
    rows_html = "".join(
        [
            _make_row_html("kap_BS", "Finansal Durum Tablosu", [], indent=0, is_abstract=True),
            _make_row_html("kap_CurAbs", "Dönen Varlıklar", [], indent=1, is_abstract=True),
            _make_row_html(
                "ifrs-full_CashAndCashEquivalents",
                "Nakit ve Nakit Benzerleri",
                [("0", "0"), ("100", "100")],
                indent=2,
            ),
            _make_row_html(
                "kap_EmptyData",
                "Tamamen Boş Veri Kalemi",
                [(None, ""), (None, "")],
                indent=2,
            ),
            _make_row_html("kap_EmptyBranch1", "Boş Dal Üst", [], indent=1, is_abstract=True),
            _make_row_html("kap_EmptyBranch2", "Boş Dal Alt", [], indent=2, is_abstract=True),
            _make_row_html(
                "kap_EmptyBranchLeaf",
                "Boş Dal Yaprak",
                [(None, ""), (None, "")],
                indent=3,
            ),
            _make_row_html(
                "ifrs-full_Assets",
                "TOPLAM VARLIKLAR",
                [("1000", "1.000"), ("900", "900")],
                indent=0,
                is_total=True,
            ),
            _make_row_html(
                "ifrs-full_EquityAndLiabilities",
                "TOPLAM KAYNAKLAR",
                [("1000", "1.000"), ("900", "900")],
                indent=0,
                is_total=True,
            ),
        ]
    )
    eps_rows_html = "".join(
        [
            _make_row_html("kap_IS", "Kar veya Zarar Tablosu", [], indent=0, is_abstract=True),
            _make_row_html(
                "ifrs-full_Revenue",
                "Hasılat",
                [("500", "500"), ("400", "400")],
                indent=1,
            ),
            _make_row_html("kap_EPS1", "Pay Başına Kazanç", [], indent=1, is_abstract=True),
            _make_row_html("kap_EPS2", "Pay Başına Kazanç (Zarar)", [], indent=2, is_abstract=True),
            _make_row_html(
                "kap_EPS3",
                "Sulandırılmış Pay Başına Kazanç",
                [(None, ""), (None, "")],
                indent=3,
            ),
        ]
    )

    html = f"""
    <html><body>
      <table class="financial-header-table">
        <tr><td>Sunum Para Birimi</td><td>1.000.000 TL</td></tr>
        <tr><td>Finansal Tablo Niteliği</td><td>Konsolide</td></tr>
      </table>
      <table class="financial-table tbl_general_role_210015">
        <tbody>
          <tr>
            <td colSpan="3"></td>
            <td class="taxonomy-footnote-header"><div class="content-tr">Dipnot</div></td>
            <td class="context-header"><div class="content-tr">Cari Dönem 30.09.2025</div></td>
            <td class="context-header"><div class="content-tr">Önceki Dönem 31.12.2024</div></td>
          </tr>
          {rows_html}
        </tbody>
      </table>
      <table class="financial-table tbl_general_role_310015">
        <tbody>
          <tr>
            <td colSpan="3"></td>
            <td class="taxonomy-footnote-header"><div class="content-tr">Dipnot</div></td>
            <td class="context-header"><div class="content-tr">Cari Dönem 01.01.2025 - 30.09.2025</div></td>
            <td class="context-header"><div class="content-tr">Önceki Dönem 01.01.2024 - 30.09.2024</div></td>
          </tr>
          {eps_rows_html}
        </tbody>
      </table>
    </body></html>
    """

    payload, md, report = parse_financial_tables(html, _sample_metadata())
    assert report.balance_sheet_matches is True

    all_labels = [r["label"] for t in payload["tables"] for r in t["rows"]]
    assert "Nakit ve Nakit Benzerleri" in all_labels
    assert "Dönen Varlıklar" in all_labels
    assert "Finansal Durum Tablosu" in all_labels
    assert "Hasılat" in all_labels

    for dropped_label in (
        "Tamamen Boş Veri Kalemi",
        "Boş Dal Üst",
        "Boş Dal Alt",
        "Boş Dal Yaprak",
        "Pay Başına Kazanç",
        "Pay Başına Kazanç (Zarar)",
        "Sulandırılmış Pay Başına Kazanç",
    ):
        assert dropped_label not in all_labels
        assert dropped_label not in md


def test_reprocess_thyao_real_json_prunes_empty_rows_and_preserves_integrity() -> None:
    """Gerçek THYAO_2025-Q3_Tablolar.json bellekte yeniden işlendiğinde boş satırlar temizlenmeli."""
    json_path = RAPORLAR_DIR / "THYAO" / "2025-Q3" / "THYAO_2025-Q3_Tablolar.json"
    if not json_path.exists():
        pytest.skip("Gerçek THYAO_2025-Q3_Tablolar.json dosyası bulunamadı.")

    raw_payload = json.loads(json_path.read_text(encoding="utf-8"))
    old_total_rows = sum(len(t.get("rows") or []) for t in raw_payload.get("tables") or [])
    assert old_total_rows == 723

    updated_payload, _ = reprocess_json_payload(raw_payload)
    new_total_rows = sum(len(t.get("rows") or []) for t in updated_payload["tables"])
    assert new_total_rows < 400
    assert updated_payload["integrity"]["balance_sheet_matches"] is True

    for table in updated_payload["tables"]:
        for row in table["rows"]:
            if not row.get("is_abstract"):
                has_non_none = any(
                    v.get("raw") is not None and str(v.get("raw")).strip() != ""
                    for v in (row.get("values") or [])
                )
                assert has_non_none, f"Boş veri satırı kalmış: {table['title']} / {row['label']}"


# ---------------------------------------------------------------------------
# 2. Gereksinim: Özkaynaklar Değişim Tablosu Sütun Eşleme ve Boş Sütun Atma
# ---------------------------------------------------------------------------


def test_equity_table_extracts_dimensional_headers_and_drops_empty_columns() -> None:
    """context-header sınıfı olmayan boyutsal başlıklar çözülmeli ve boş sütunlar atılmalıdır."""
    html = """
    <html><body>
      <table class="financial-header-table">
        <tr><td>Sunum Para Birimi</td><td>1.000.000 TL</td></tr>
        <tr><td>Finansal Tablo Niteliği</td><td>Konsolide</td></tr>
      </table>
      <table class="financial-table tbl_general_role_610000">
        <tbody>
          <tr>
            <td colSpan="3"></td>
            <td class="taxonomy-footnote-header"></td>
            <td colspan="2"><div class="content-tr">Sermaye Bileşenleri</div></td>
            <td rowspan="2"><div class="content-tr">Boş Yedek</div></td>
            <td rowspan="2"><div class="content-tr">TOPLAM ÖZKAYNAKLAR</div></td>
          </tr>
          <tr>
            <td colSpan="3"></td>
            <td class="taxonomy-footnote-header"></td>
            <td><div class="content-tr">Ödenmiş Sermaye</div></td>
            <td><div class="content-tr">Boş Sütun</div></td>
          </tr>
          <tr class="abstract-row">
            <td class="taxonomy-field-name-cell"><div class="taxonomy-field-name">kap_EqAbs|</div></td>
            <td></td>
            <td class="taxonomy-field-title"><table class="taxonomy-title-panel taxonomy-abstract-title"><tbody><tr><td><div class="content-tr">Özkaynaklar Değişim Tablosu</div></td></tr></tbody></table></td>
          </tr>
          <tr>
            <td class="taxonomy-field-name-cell"><div class="taxonomy-field-name">kap_EqEnd|</div></td>
            <td></td>
            <td class="taxonomy-field-title"><table class="taxonomy-title-panel totalLabel"><tbody><tr><td><div class="content-tr">Dönem Sonu Bakiyesi</div></td></tr></tbody></table></td>
            <td class="taxonomy-footnote-cell"><div class="taxonomy-footnote-value"></div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field" title="1380">1.380</div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field"></div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field"></div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field" title="500000">500.000</div></td>
          </tr>
        </tbody>
      </table>
    </body></html>
    """

    payload, md, _ = parse_financial_tables(html, _sample_metadata())
    eq_table = payload["tables"][0]
    assert is_equity_changes_table(eq_table)
    assert eq_table["columns"] == [
        "Sermaye Bileşenleri - Ödenmiş Sermaye",
        "TOPLAM ÖZKAYNAKLAR",
    ]
    assert "Boş Sütun" not in md
    assert "Boş Yedek" not in md
    assert not any(re.match(r"^Dönem\s+\d+$", col) for col in eq_table["columns"])


@pytest.mark.parametrize(
    ("ticker", "expected_cols", "expected_total_col"),
    [
        ("THYAO", 21, "TOPLAM ÖZKAYNAKLAR"),
        ("FROTO", 12, "TOPLAM ÖZKAYNAKLAR"),
        ("AKSA", 19, "TOPLAM ÖZKAYNAKLAR"),
        ("AKBNK", 16, "Toplam Özkaynak"),
    ],
)
def test_reprocess_real_equity_tables_columns_and_names(
    ticker: str, expected_cols: int, expected_total_col: str
) -> None:
    """Gerçek şirket özkaynak değişim tablolarında jenerik Dönem X adları ve boş sütunlar kalkmalıdır."""
    json_path = RAPORLAR_DIR / ticker / "2025-Q3" / f"{ticker}_2025-Q3_Tablolar.json"
    if not json_path.exists():
        pytest.skip(f"Gerçek {json_path.name} dosyası bulunamadı.")

    raw_payload = json.loads(json_path.read_text(encoding="utf-8"))
    updated_payload, _ = reprocess_json_payload(raw_payload)
    eq_tables = [t for t in updated_payload["tables"] if is_equity_changes_table(t)]
    assert len(eq_tables) == 1
    cols = eq_tables[0]["columns"]

    assert len(cols) == expected_cols
    assert not any(re.match(r"^Dönem\s+\d+$", c) for c in cols)
    assert "Ödenmiş Sermaye" in cols
    assert expected_total_col in cols


# ---------------------------------------------------------------------------
# 3. Gereksinim: Hızlı Özet ve Otomatik Rasyo Ön-Hesaplama
# ---------------------------------------------------------------------------


def test_quick_summary_section_order_and_thyao_real_metrics() -> None:
    """Hızlı Özet bölümü Tablolar.md başında yer almalı ve THYAO metrik/rasyoları birebir eşleşmelidir."""
    json_path = RAPORLAR_DIR / "THYAO" / "2025-Q3" / "THYAO_2025-Q3_Tablolar.json"
    if not json_path.exists():
        pytest.skip("Gerçek THYAO_2025-Q3_Tablolar.json dosyası bulunamadı.")

    raw_payload = json.loads(json_path.read_text(encoding="utf-8"))
    updated_payload, md = reprocess_json_payload(raw_payload)

    summary_heading = "## Hızlı Özet ve Otomatik Rasyo Ön-Hesaplama"
    bs_heading = "## Finansal Durum Tablosu"
    assert summary_heading in md
    assert bs_heading in md
    assert md.index(summary_heading) < md.index(bs_heading)

    qs = updated_payload["quick_summary"]
    metrics = qs["metrics"]
    ratios = qs["derived_ratios"]

    expected_metrics_raw = {
        "odenmis_sermaye": "1380",
        "toplam_hisse_adedi": "1380000000",
        "donen_varliklar": "425657",
        "duran_varliklar": "1368789",
        "toplam_varliklar": "1794446",
        "kv_finansal_borclar": "150890",
        "uv_finansal_borclar": "493725",
        "toplam_kira_yukumlulukleri": "570796",
        "nakit_ve_nakit_benzerleri": "100325",
        "kv_finansal_yatirimlar": "159028",
        "hasilat": "690825",
        "brut_kar": "118687",
        "esas_faaliyet_kari": "67607",
        "donem_net_kari_ana_ortaklik": "81064",
        "parasal_pozisyon": "216",
        "amortisman_ve_itfa": "67762",
        "capex": "-52218",
        "kira_odemeleri_finansman": "-61307",
    }
    assert set(metrics.keys()) == set(expected_metrics_raw.keys())
    for key, expected_raw in expected_metrics_raw.items():
        assert metrics[key]["current_raw"] == expected_raw
    assert metrics["toplam_hisse_adedi"]["current_formatted"] == "1.380.000.000"

    assert ratios["net_borc"]["value"] == 385262.0
    assert ratios["favok"]["label"] == "Statüter FAVÖK (Ham)"
    assert ratios["favok"]["value"] == 135369.0
    assert ratios["kira_odemeleri_finansman"]["value"] == -61307.0
    assert ratios["favok_marji"]["label"] == "Statüter FAVÖK (Ham) Marjı"
    assert ratios["toplam_finansal_borc"]["value"] == 644615.0
    assert ratios["toplam_nakit_ve_kv_yatirim"]["value"] == 259353.0
    assert ratios["serbest_nakit_akisi"]["value"] == 87931.0

    md_lines = md.splitlines()
    favok_idx = next(i for i, ln in enumerate(md_lines) if "| Statüter FAVÖK (Ham) |" in ln)
    assert md_lines[favok_idx + 1].startswith("| Kira Ödemeleri (Nakit Akış Finansman) | -61.307 |")


def test_quick_summary_bank_akbnk_graceful_handling() -> None:
    """Banka bilançosu (AKBNK) hata fırlatmadan işlenmeli, eksik kalemler '-' olarak render edilmelidir."""
    json_path = RAPORLAR_DIR / "AKBNK" / "2025-Q3" / "AKBNK_2025-Q3_Tablolar.json"
    if not json_path.exists():
        pytest.skip("Gerçek AKBNK_2025-Q3_Tablolar.json dosyası bulunamadı.")

    raw_payload = json.loads(json_path.read_text(encoding="utf-8"))
    updated_payload, md = reprocess_json_payload(raw_payload)

    qs = updated_payload["quick_summary"]
    metrics = qs["metrics"]
    ratios = qs["derived_ratios"]

    assert metrics["toplam_varliklar"]["current_raw"] == "3231443118"
    assert metrics["donem_net_kari_ana_ortaklik"]["current_raw"] == "38923016"
    assert metrics["hasilat"]["current_raw"] is None
    assert metrics["hasilat"]["current_formatted"] == "-"
    assert metrics["donen_varliklar"]["current_formatted"] == "-"
    assert ratios["favok"]["value"] is None
    assert ratios["favok"]["formatted"] == "-"
    assert "| Hasılat | - | - |" in md
    assert "| Statüter FAVÖK (Ham) | - |" in md


# ---------------------------------------------------------------------------
# 4. Gereksinim: Dipnotlar PDF Kırpıcı
# ---------------------------------------------------------------------------


def test_trim_footnotes_pdf_synthetic_keeps_targets_and_drops_policies_and_boilerplate(
    tmp_path: Path,
) -> None:
    """Sentetik Dipnot PDF'te Kapak, İçindekiler, TMS 29 endeks ve Not 1..26 korunup özet FS ile 2.b-2.e atılmalıdır."""
    pages: list[list[str]] = [
        # 1: Kapak (keep)
        ["TEST A.Ş.", "30 EYLÜL 2025 KONSOLİDE FİNANSAL TABLOLARA İLİŞKİN DİPNOTLAR"],
        # 2: İçindekiler (keep)
        [
            "İÇİNDEKİLER",
            "ÖZET KONSOLİDE FİNANSAL DURUM TABLOSU ........................ 1",
            "ÖZET KONSOLİDE KAR VEYA ZARAR TABLOSU ........................ 2",
            "ÖZET KONSOLİDE ÖZKAYNAKLAR DEĞİŞİM TABLOSU ................... 3",
            "ÖZET KONSOLİDE NAKİT AKIŞ TABLOSU ........................... 4",
            "NOT 1 - ŞİRKETİN ORGANİZASYONU ............................... 5",
            "NOT 2 - FİNANSAL TABLOLARIN SUNUMUNA İLİŞKİN ESASLAR .......... 6-7",
            "NOT 3 - İŞLETME BİRLEŞMELERİ ................................... 8",
            "NOT 7 - TİCARİ ALACAKLAR ....................................... 12",
            "NOT 8 - STOKLAR ................................................ 13",
            "NOT 9 - ÇALIŞANLARA SAĞLANAN FAYDALAR .......................... 14",
            "NOT 25 - VERGİ VARLIK VE YÜKÜMLÜLÜKLERİ ........................ 30",
            "NOT 26 - RAPORLAMA DÖNEMİNDEN SONRAKİ OLAYLAR .................. 31",
        ],
        # 3: Tekrarlanan Özet Finansal Durum Tablosu (drop)
        [
            "TEST A.Ş.",
            "ÖZET KONSOLİDE FİNANSAL DURUM TABLOSU",
            "TOPLAM VARLIKLAR 10.000",
        ],
        # 4: Tekrarlanan Özet Kar veya Zarar Tablosu (drop)
        [
            "TEST A.Ş.",
            "ÖZET KONSOLİDE KAR VEYA ZARAR TABLOSU",
            "Hasılat 5.000",
        ],
        # 5: Tekrarlanan Özet Özkaynaklar Değişim Tablosu (drop)
        [
            "TEST A.Ş.",
            "ÖZET KONSOLİDE ÖZKAYNAKLAR DEĞİŞİM TABLOSU",
            "Dönem Sonu Bakiyesi 4.000",
        ],
        # 6: Tekrarlanan Özet Nakit Akış Tablosu + tarih sütun başlığı satırı (drop)
        [
            "TEST A.Ş.",
            "ÖZET KONSOLİDE NAKİT AKIŞ TABLOSU",
            "30 Eylül 30 Eylül 30 Eylül 30 Eylül",
            "İşletme Faaliyetlerinden Nakit Akışları 1.200",
        ],
        # 7: Dipnot 1 (keep)
        ["NOT 1 - ŞİRKETİN ORGANİZASYONU", "Ortaklık yapısı ve faaliyet konusu açıklamaları."],
        # 8: Dipnot 2.a TMS 29 Endeks (keep)
        [
            "NOT 2 - FİNANSAL TABLOLARIN SUNUMUNA İLİŞKİN ESASLAR",
            "2.a Yüksek Enflasyonlu Ekonomilerde Finansal Raporlama (TMS 29)",
            "TÜFE Endeks ve Düzeltme Katsayısı Tablosu: 30.09.2025 Endeks 3.456,12 Katsayı 1,245",
        ],
        # 9: Dipnot 2.b-2.e muhasebe politikaları (drop)
        [
            "NOT 2 - FİNANSAL TABLOLARIN SUNUMUNA İLİŞKİN ESASLAR (devamı)",
            "2.b Önemli Muhasebe Politikalarının Özeti",
            "2.c Yeni ve Revize Edilmiş TFRS Standartları",
            "2.d Konsolidasyon Esasları ve 2.e Tahminler",
        ],
        # 10..32: Not 3..Not 25 (keep all, including Not 7, Not 8, Not 9)
        ["NOT 3 - İŞLETME BİRLEŞMELERİ", "İşletme birleşmesi ve bağlı ortaklık detayı."],
        ["NOT 4 - İLİŞKİLİ TARAF AÇIKLAMALARI", "İlişkili taraflardan alacak ve borçlar."],
        ["NOT 5 - NAKİT VE NAKİT BENZERLERİ", "Bankalardaki vadeli ve vadesiz mevduatlar."],
        ["NOT 6 - FİNANSAL BORÇLAR", "Kısa ve uzun vadeli banka kredileri ve kira yükümlülükleri."],
        ["NOT 7 - TİCARİ ALACAKLAR", "Müşterilerden ticari alacaklar yaşlandırma tablosu."],
        ["NOT 8 - STOKLAR", "İlk madde, malzeme ve mamul stokları."],
        ["NOT 9 - ÇALIŞANLARA SAĞLANAN FAYDALAR", "Kıdem tazminatı karşılığı aktüeryal varsayımları."],
        ["NOT 10 - MADDİ DURAN VARLIKLAR", "Arazi, bina, makine ve tesis hareket tablosu."],
        ["NOT 11 - MADDİ OLMAYAN DURAN VARLIKLAR", "Yazılım ve lisanslar itfa hareketleri."],
        ["NOT 12 - KARŞILIKLAR, KOŞULLU VARLIK VE YÜKÜMLÜLÜKLER", "Dava ve diğer karşılıklar."],
        ["NOT 13 - TAAHHÜTLER", "Verilen teminat, rehin, ipotek ve kefalet (TRİK) pozisyonu."],
        ["NOT 14 - ÖZKAYNAKLAR", "Ödenmiş sermaye ve yedekler."],
        ["NOT 15 - DİĞER VARLIK VE YÜKÜMLÜLÜKLER", "Peşin ödenmiş giderler ve diğer kalemler."],
        ["NOT 16 - YATIRIM AMAÇLI GAYRİMENKULLER", "Rayiç değer bilgileri."],
        ["NOT 17 - HASILAT", "Yurt içi ve yurt dışı satış gelirleri."],
        ["NOT 18 - NİTELİKLERİNE GÖRE GİDERLER", "Amortisman ve personel giderleri dağılımı."],
        ["NOT 19 - DİĞER FAALİYET GELİR VE GİDERLERİ", "Kur farkı ve faiz gelirleri."],
        ["NOT 20 - YATIRIM FAALİYETLERİNDEN GELİRLER", "Duran varlık satış karları."],
        ["NOT 21 - FİNANSMAN GELİR VE GİDERLERİ", "Kredi ve kira faiz giderleri."],
        ["NOT 22 - KURUMSAL YÖNETİM", "Üst düzey yönetici ücretleri."],
        ["NOT 23 - TÜREV ARAÇLAR", "Forward ve swap sözleşmeleri."],
        ["NOT 24 - FİNANSAL ARAÇLARDAN KAYNAKLANAN RİSKLER", "Kur riski ve döviz pozisyonu tablosu."],
        ["NOT 25 - VERGİ VARLIK VE YÜKÜMLÜLÜKLERİ", "Dönem vergisi ve ertelenmiş vergi detayı."],
        # 33: Son Not 26 (keep)
        ["NOT 26 - RAPORLAMA DÖNEMİNDEN SONRAKİ OLAYLAR", "Bilanço tarihinden sonra gerçekleşen olay bulunmamaktadır."],
    ]

    src_pdf = _create_synthetic_pdf(tmp_path / "TEST_2025-Q3_Dipnotlar.pdf", pages)
    out_pdf = tmp_path / "TEST_2025-Q3_Dipnotlar_Ozet.pdf"
    res = trim_footnotes_pdf(src_pdf, out_pdf)

    assert res.strategy_used == "toc_and_headings"
    assert res.total_pages == 33
    assert out_pdf.is_file()
    reader = PdfReader(str(out_pdf))
    assert len(reader.pages) == len(res.kept_pages)

    # Kapak (1), İçindekiler (2), Not 1 (7), Not 2.a TMS 29 (8), Not 3..25 (10..32, Not 7/8/9 dahil), Son Not 26 (33)
    expected_kept = [1, 2, 7, 8, *range(10, 34)]
    for expected_p in expected_kept:
        assert expected_p in res.kept_pages
    assert 14 in res.kept_pages  # Not 7
    assert 15 in res.kept_pages  # Not 8
    assert 16 in res.kept_pages  # Not 9
    assert 33 in res.kept_pages  # Son Not 26

    # Not 1 öncesi tekrarlanan ana finansal tablolar (3..6) ve Not 2.b-2.e muhasebe politikaları (9) atılmalı
    for dropped_p in (3, 4, 5, 6, 9):
        assert dropped_p in res.dropped_pages
        assert dropped_p not in res.kept_pages


@pytest.mark.parametrize(
    ("ticker", "quarter_key"),
    [
        ("MPARK", "2026-Q3"),
        ("THYAO", "2025-Q3"),
        ("FROTO", "2025-Q3"),
        ("AKSA", "2025-Q3"),
    ],
)
def test_trim_real_footnotes_pdfs_to_tmp_path(ticker: str, quarter_key: str, tmp_path: Path) -> None:
    """Gerçek MPARK, THYAO, FROTO, AKSA Dipnotlar PDF'leri tmp_path'te >=%15 küçülmeli ve hedef içeriği korumalıdır."""
    src_pdf = RAPORLAR_DIR / ticker / quarter_key / f"{ticker}_{quarter_key}_Dipnotlar.pdf"
    if not src_pdf.exists():
        pytest.skip(f"Gerçek {src_pdf.name} dosyası bulunamadı.")

    out_pdf = tmp_path / f"{ticker}_{quarter_key}_Dipnotlar_Ozet.pdf"
    res = trim_footnotes_pdf(src_pdf, out_pdf)

    assert out_pdf.is_file()
    src_reader = PdfReader(str(src_pdf))
    reader = PdfReader(str(out_pdf))
    assert len(reader.pages) == len(res.kept_pages)
    assert len(res.kept_pages) < res.total_pages
    reduction_ratio = (res.total_pages - len(res.kept_pages)) / res.total_pages
    assert reduction_ratio >= 0.15

    # Not 1 öncesi tekrarlanan "FİNANSAL DURUM TABLOSU" sayfaları (İçindekiler hariç) kept_pages'te olmamalıdır
    front_fs_pages: list[int] = []
    for idx, page in enumerate(src_reader.pages[:8]):
        norm_up = tr_upper(re.sub(r"\s+", " ", page.extract_text() or ""))
        if "FİNANSAL DURUM TABLOSU" in norm_up and "İÇİNDEKİLER" not in norm_up:
            front_fs_pages.append(idx + 1)
    assert front_fs_pages, f"{ticker} için ön finansal durum tablosu sayfası tespit edilemedi."
    for fs_page in front_fs_pages:
        assert fs_page not in res.kept_pages

    # Son sayfa (Son Dipnot / Raporlama Döneminden Sonraki Olaylar) korunmalıdır
    assert res.total_pages in res.kept_pages

    combined_text = "\n".join((p.extract_text() or "") for p in reader.pages)
    combined_up = tr_upper(combined_text)
    assert "TMS 29" in combined_up
    assert "ENDEKS" in combined_up or "KATSAYI" in combined_up
    assert "2.b" not in combined_text.lower()


# ---------------------------------------------------------------------------
# 5. Gereksinim: Çok Dönemli Analiz_Paketi.md, LTM ve CLI/GUI Entegrasyonu
# ---------------------------------------------------------------------------


def test_parse_quarters_spec_supports_fy_and_yillik() -> None:
    """parse_quarters_spec FY ve Yıllık anahtar kelimelerini 4. döneme çözümlemelidir."""
    assert parse_quarters_spec("2025-Q3, 2024-FY") == [(2025, 3), (2024, 4)]
    assert parse_quarters_spec("2024-Yıllık") == [(2024, 4)]


def _build_ltm_payload(
    *,
    ticker: str,
    quarter_key: str,
    currency: str,
    is_columns: list[str],
    cf_columns: list[str],
    metrics: dict[str, list[str]],
) -> dict[str, Any]:
    year_str, q_str = quarter_key.split("-Q")
    is_rows = [
        {
            "concept_id": "ifrs-full_Revenue",
            "label": "Hasılat",
            "values": [{"raw": v, "formatted": v} for v in metrics["rev"]],
        },
        {
            "concept_id": "ifrs-full_GrossProfit",
            "label": "Brüt Kar (Zarar)",
            "values": [{"raw": v, "formatted": v} for v in metrics["gp"]],
        },
        {
            "concept_id": "ifrs-full_ProfitLossFromOperatingActivities",
            "label": "Esas Faaliyet Karı (Zararı)",
            "values": [{"raw": v, "formatted": v} for v in metrics["ebit"]],
        },
        {
            "concept_id": "ifrs-full_ProfitLossAttributableToOwnersOfParent",
            "label": "Ana Ortaklık Payları",
            "values": [{"raw": v, "formatted": v} for v in metrics["ni"]],
        },
        {
            "concept_id": "ifrs-full_GainsLossesOnNetMonetaryPosition",
            "label": "Net Parasal Pozisyon Kazançları (Kayıpları)",
            "values": [{"raw": v, "formatted": v} for v in metrics["mon"]],
        },
    ]
    cf_rows = [
        {
            "concept_id": "ifrs-full_AdjustmentsForDepreciationAndAmortisationExpense",
            "label": "Amortisman ve İtfa Gideri İle İlgili Düzeltmeler",
            "values": [{"raw": v, "formatted": v} for v in metrics["da"]],
        },
        {
            "concept_id": "kap-fr_PurchaseOfPropertyPlantEquipmentAndIntangibleAssetsClassifiedAsInvestingActivities",
            "label": "Maddi ve Maddi Olmayan Duran Varlıkların Alımından Kaynaklanan Nakit Çıkışları",
            "values": [{"raw": v, "formatted": v} for v in metrics["capex"]],
        },
        {
            "concept_id": "ifrs-full_CashFlowsFromUsedInOperatingActivities",
            "label": "İşletme Faaliyetlerinden Nakit Akışları",
            "values": [{"raw": v, "formatted": v} for v in metrics["cfo"]],
        },
    ]
    return {
        "schema_version": "1.0",
        "metadata": {
            "ticker": ticker,
            "company_title": f"{ticker} A.Ş.",
            "quarter_key": quarter_key,
            "year": int(year_str),
            "period": int(q_str),
            "presentation_currency": currency,
        },
        "integrity": {"presentation_currency": currency},
        "tables": [
            {
                "index": 1,
                "title": "Kar veya Zarar Tablosu",
                "role_class": "tbl_general_role_310015",
                "columns": is_columns,
                "rows": is_rows,
            },
            {
                "index": 2,
                "title": "Nakit Akış Tablosu",
                "role_class": "tbl_general_role_520015",
                "columns": cf_columns,
                "rows": cf_rows,
            },
        ],
    }


def test_merge_analysis_package_synthetic_ltm_and_unit_scaling(tmp_path: Path) -> None:
    """Farklı birimlerdeki (1.000.000 TL vs 1.000 TL) 2025-Q3 + 2024-Q4 raporları LTM ile doğru birleştirilmelidir."""
    q3_dir = tmp_path / "2025-Q3"
    q4_dir = tmp_path / "2024-Q4"
    q3_dir.mkdir()
    q4_dir.mkdir()

    # 2025-Q3 (1.000.000 TL): Cari=2025-Q3, Önceki=2024-Q3
    q3_payload = _build_ltm_payload(
        ticker="SENT",
        quarter_key="2025-Q3",
        currency="1.000.000 TL",
        is_columns=["Cari Dönem 01.01.2025 - 30.09.2025", "Önceki Dönem 01.01.2024 - 30.09.2024"],
        cf_columns=["Cari Dönem 01.01.2025 - 30.09.2025", "Önceki Dönem 01.01.2024 - 30.09.2024"],
        metrics={
            "rev": ["600", "500"],
            "gp": ["150", "120"],
            "ebit": ["90", "70"],
            "ni": ["80", "60"],
            "mon": ["15", "10"],
            "da": ["30", "20"],
            "capex": ["-40", "-25"],
            "cfo": ["110", "85"],
        },
    )
    # 2024-Q4 (1.000 TL) -> 1.000.000 TL birimine ölçeklenince /1000 yapılır
    q4_payload = _build_ltm_payload(
        ticker="SENT",
        quarter_key="2024-Q4",
        currency="1.000 TL",
        is_columns=["Cari Dönem 01.01.2024 - 31.12.2024", "Önceki Dönem 01.01.2023 - 31.12.2023"],
        cf_columns=["Cari Dönem 01.01.2024 - 31.12.2024", "Önceki Dönem 01.01.2023 - 31.12.2023"],
        metrics={
            "rev": ["800000", "700000"],    # 800 -> LTM Hasılat = 600 + 800 - 500 = 900
            "gp": ["200000", "160000"],     # 200 -> LTM Brüt Kar = 150 + 200 - 120 = 230
            "ebit": ["120000", "100000"],   # 120 -> LTM EFK = 90 + 120 - 70 = 140
            "ni": ["100000", "80000"],      # 100 -> LTM Net Kar = 80 + 100 - 60 = 120
            "mon": ["20000", "15000"],      # 20  -> LTM Parasal = 15 + 20 - 10 = 25
            "da": ["40000", "30000"],       # 40  -> LTM D&A = 30 + 40 - 20 = 50 -> LTM FAVOK = 140 + 50 = 190
            "capex": ["-55000", "-40000"],  # -55 -> LTM CAPEX = -40 + (-55) - (-25) = -70
            "cfo": ["150000", "120000"],    # 150 -> LTM CFO = 110 + 150 - 85 = 175 -> LTM FCF = 175 - 70 = 105
        },
    )

    q3_md = q3_dir / "SENT_2025-Q3_Tablolar.md"
    q4_md = q4_dir / "SENT_2024-Q4_Tablolar.md"
    q3_dir.joinpath("SENT_2025-Q3_Tablolar.json").write_text(json.dumps(q3_payload), encoding="utf-8")
    q4_dir.joinpath("SENT_2024-Q4_Tablolar.json").write_text(json.dumps(q4_payload), encoding="utf-8")
    q3_md.write_text("# SENT — 2025-Q3\n\n## Kar veya Zarar Tablosu\n\nQ3 İçerik\n", encoding="utf-8")
    q4_md.write_text("# SENT — 2024-Q4\n\n## Kar veya Zarar Tablosu\n\nQ4 İçerik\n", encoding="utf-8")

    out_pkg = tmp_path / "SENT_Analiz_Paketi.md"
    result_path = merge_analysis_package(
        md_paths=[q4_md, q3_md],  # Bilerek eski-yeni sırayla verip sıralamayı doğrula
        output_path=out_pkg,
        ticker="SENT",
    )
    assert result_path == out_pkg
    content = out_pkg.read_text(encoding="utf-8")

    assert "## LTM (Son 12 Ay) Otomatik Hesaplama Özeti" in content
    assert "`LTM = 2025-Q3 + 2024-Q4 - 2024-Q3`" in content
    assert "`2024-Q4` (1.000 TL) verileri `1.000.000 TL` birimine ölçeklenmiştir." in content
    assert "| Hasılat | 600 | 800 | 500 | **900** |" in content
    assert "| Brüt Kâr | 150 | 200 | 120 | **230** |" in content
    assert "| Esas Faaliyet Kârı | 90 | 120 | 70 | **140** |" in content
    assert "| Dönem Net Kârı (Ana Ortaklık) | 80 | 100 | 60 | **120** |" in content
    assert "| Parasal Pozisyon Kazanç/Kaybı | 15 | 20 | 10 | **25** |" in content
    assert "| Amortisman ve İtfa Gideri | 30 | 40 | 20 | **50** |" in content
    assert "| Yatırım Harcamaları (CAPEX) | -40 | -55 | -25 | **-70** |" in content
    assert "| **LTM FAVÖK (EFK + Amortisman ve İtfa)** | — | — | — | **190** |" in content
    assert "| **LTM Serbest Nakit Akışı (FCF = CFO - \\|CAPEX\\|)** | — | — | — | **105** |" in content

    # Dönemler en yeniden eskiye alt alta eklenmeli
    assert content.index("<!-- DÖNEM 1: 2025-Q3 -->") < content.index("<!-- DÖNEM 2: 2024-Q4 -->")
    assert "### Kar veya Zarar Tablosu" in content


def test_build_ticker_analysis_package_ekgyo_real_data_in_tmp_path(tmp_path: Path) -> None:
    """EKGYO 2026-Q3 ve 2025-Q3 gerçek tabloları tmp_path içine kopyalanıp en yeniden eskiye birleştirilmelidir."""
    src_2026_md = RAPORLAR_DIR / "EKGYO" / "2026-Q3" / "EKGYO_2026-Q3_Tablolar.md"
    src_2026_js = RAPORLAR_DIR / "EKGYO" / "2026-Q3" / "EKGYO_2026-Q3_Tablolar.json"
    src_2025_md = RAPORLAR_DIR / "EKGYO" / "2025-Q3" / "EKGYO_2025-Q3_Tablolar.md"
    src_2025_js = RAPORLAR_DIR / "EKGYO" / "2025-Q3" / "EKGYO_2025-Q3_Tablolar.json"
    if not all(p.exists() for p in (src_2026_md, src_2026_js, src_2025_md, src_2025_js)):
        pytest.skip("Gerçek EKGYO 2026-Q3 / 2025-Q3 dosyaları bulunamadı.")

    ekgyo_dir = tmp_path / "EKGYO"
    (ekgyo_dir / "2026-Q3").mkdir(parents=True)
    (ekgyo_dir / "2025-Q3").mkdir(parents=True)
    shutil.copy2(src_2026_md, ekgyo_dir / "2026-Q3" / src_2026_md.name)
    shutil.copy2(src_2026_js, ekgyo_dir / "2026-Q3" / src_2026_js.name)
    shutil.copy2(src_2025_md, ekgyo_dir / "2025-Q3" / src_2025_md.name)
    shutil.copy2(src_2025_js, ekgyo_dir / "2025-Q3" / src_2025_js.name)

    pkg_path = build_ticker_analysis_package(ekgyo_dir)
    assert pkg_path is not None and pkg_path.is_file()
    text = pkg_path.read_text(encoding="utf-8")
    assert "<!-- DÖNEM 1: 2026-Q3 -->" in text
    assert "<!-- DÖNEM 2: 2025-Q3 -->" in text
    assert text.index("<!-- DÖNEM 1: 2026-Q3 -->") < text.index("<!-- DÖNEM 2: 2025-Q3 -->")


def test_cli_offline_modes_on_tmp_path(tmp_path: Path) -> None:
    """CLI --dipnot-kirp, --yeniden-isle ve --birlestir çevrimdışı modları tmp_path üzerinde çalışmalıdır."""
    # 1) --dipnot-kirp
    pdf_path = _create_synthetic_pdf(
        tmp_path / "CLI_2025-Q3_Dipnotlar.pdf",
        [
            ["KAPAK SAYFASI"],
            ["NOT 1 - ORGANİZASYON", "Şirket bilgisi"],
            ["NOT 8 - STOKLAR", "Stok detayı"],
        ],
    )
    rc_trim = cli.main(["--dipnot-kirp", str(pdf_path)])
    assert rc_trim == 0
    assert (tmp_path / "CLI_2025-Q3_Dipnotlar_Ozet.pdf").is_file()

    # 2) --yeniden-isle
    sample_payload = {
        "schema_version": "1.0",
        "metadata": {
            "ticker": "CLI",
            "company_title": "CLI A.Ş.",
            "quarter_key": "2025-Q3",
            "rule_type": "9 Aylık",
            "disclosure_index": 999,
            "publish_date": "01.11.2025",
            "presentation_currency": "1.000.000 TL",
            "consolidation_type": "konsolide",
        },
        "integrity": {"presentation_currency": "1.000.000 TL", "consolidation_type": "konsolide"},
        "tables": [
            {
                "index": 1,
                "title": "Finansal Durum Tablosu",
                "role_class": "tbl_general_role_210015",
                "columns": ["Cari Dönem 30.09.2025", "Önceki Dönem 31.12.2024"],
                "rows": [
                    {
                        "concept_id": "ifrs-full_Assets",
                        "label": "TOPLAM VARLIKLAR",
                        "indent": 0,
                        "is_abstract": False,
                        "is_total": True,
                        "footnote": "",
                        "values": [
                            {"raw": "1000", "formatted": "1.000"},
                            {"raw": "900", "formatted": "900"},
                        ],
                    },
                    {
                        "concept_id": "ifrs-full_EquityAndLiabilities",
                        "label": "TOPLAM KAYNAKLAR",
                        "indent": 0,
                        "is_abstract": False,
                        "is_total": True,
                        "footnote": "",
                        "values": [
                            {"raw": "1000", "formatted": "1.000"},
                            {"raw": "900", "formatted": "900"},
                        ],
                    },
                    {
                        "concept_id": "kap_Empty",
                        "label": "Silinecek Boş Satır",
                        "indent": 0,
                        "is_abstract": False,
                        "is_total": False,
                        "footnote": "",
                        "values": [{"raw": None, "formatted": ""}, {"raw": None, "formatted": ""}],
                    },
                ],
            }
        ],
    }
    json_file = tmp_path / "CLI_2025-Q3_Tablolar.json"
    json_file.write_text(json.dumps(sample_payload), encoding="utf-8")
    rc_reproc = cli.main(["--yeniden-isle", str(json_file)])
    assert rc_reproc == 0

    updated = json.loads(json_file.read_text(encoding="utf-8"))
    md_file = tmp_path / "CLI_2025-Q3_Tablolar.md"
    assert md_file.is_file()
    assert "quick_summary" in updated
    assert "Silinecek Boş Satır" not in md_file.read_text(encoding="utf-8")
    assert "## Hızlı Özet ve Otomatik Rasyo Ön-Hesaplama" in md_file.read_text(encoding="utf-8")

    # 3) --birlestir ... --paket-out ...
    md_2024 = tmp_path / "CLI_2024-Q4_Tablolar.md"
    md_2024.write_text("# CLI — 2024-Q4\n\n## Finansal Durum Tablosu\n\n2024 içeriği\n", encoding="utf-8")
    paket_out = tmp_path / "CLI_Analiz_Paketi.md"
    rc_merge = cli.main(["--birlestir", str(md_file), str(md_2024), "--paket-out", str(paket_out)])
    assert rc_merge == 0
    assert paket_out.is_file()
    paket_text = paket_out.read_text(encoding="utf-8")
    assert "<!-- DÖNEM 1: 2025-Q3 -->" in paket_text
    assert "<!-- DÖNEM 2: 2024-Q4 -->" in paket_text


def test_gui_smoke_new_checkbox_vars_and_include_prev_fy(tmp_path: Path) -> None:
    """GUI'deki yeni onay kutusu değişkenleri ve include_prev_fy_var çeyrek oluşturucusu doğrulanmalıdır."""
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
        assert app.trim_footnotes_var.get() is True
        assert app.merge_package_var.get() is False
        assert app.include_prev_fy_var.get() is False

        app.quarter_mode_var.set("specific")
        app.specific_year_var.set("2025")
        for p in (1, 2, 3, 4):
            app.q_vars[p].set(p == 3)

        app.include_prev_fy_var.set(False)
        q_list, last_n, fy, ty = app.build_quarter_options()
        assert q_list == [(2025, 3)]
        assert last_n is None and fy is None and ty is None

        app.include_prev_fy_var.set(True)
        q_list_with_fy, last_n2, fy2, ty2 = app.build_quarter_options()
        assert q_list_with_fy == [(2025, 3), (2024, 4)]
        assert last_n2 is None and fy2 is None and ty2 is None
    finally:
        root.destroy()


# ---------------------------------------------------------------------------
# 6. Gereksinim: MPARK Regresyon Testleri (Özkaynak, Hızlı Özet, Dipnot Kırpıcı)
# ---------------------------------------------------------------------------


def test_mpark_equity_table_alignment_no_column_shift() -> None:
    """MPARK 2025-Q3 ve 2026-Q3 özkaynak değişim tablolarında sütun kayması ve artık önek olmamalıdır."""
    path_2025 = RAPORLAR_DIR / "MPARK" / "2025-Q3" / "MPARK_2025-Q3_Tablolar.json"
    path_2026 = RAPORLAR_DIR / "MPARK" / "2026-Q3" / "MPARK_2026-Q3_Tablolar.json"
    if not path_2025.exists() or not path_2026.exists():
        pytest.skip("Gerçek MPARK 2025-Q3 / 2026-Q3 Tablolar.json dosyaları bulunamadı.")

    payloads_by_quarter: dict[str, dict[str, Any]] = {}
    for quarter_key, path in (("2025-Q3", path_2025), ("2026-Q3", path_2026)):
        raw_payload = json.loads(path.read_text(encoding="utf-8"))
        updated_payload, _ = reprocess_json_payload(raw_payload)
        eq_tables = [t for t in updated_payload["tables"] if is_equity_changes_table(t)]
        assert len(eq_tables) == 1
        cols = eq_tables[0]["columns"]
        assert not any(re.match(r"^Dönem\s+\d+$", c) for c in cols)
        assert not any("Önceki Dönem" in c for c in cols)
        assert not any(c.startswith("Özkaynaklar -") for c in cols)
        payloads_by_quarter[quarter_key] = eq_tables[0]

    eq_2026 = payloads_by_quarter["2026-Q3"]
    cols_2026 = eq_2026["columns"]
    opening_rows = [r for r in eq_2026["rows"] if "Dönem Başı Bakiyeler" in r.get("label", "")]
    assert opening_rows, "MPARK 2026-Q3 özkaynak tablosunda 'Dönem Başı Bakiyeler' satırı bulunamadı."
    col_to_raw = {col: val.get("raw") for col, val in zip(cols_2026, opening_rows[0]["values"])}

    assert col_to_raw["Ödenmiş Sermaye"] == "191012"
    assert col_to_raw["Sermaye Düzeltme Farkları"] == "5272950"
    assert col_to_raw["Geri Alınmış Paylar (-)"] == "-1276994"

    share_premium_col = (
        "Paylara İlişkin Primler (İskontolar)"
        if "Paylara İlişkin Primler (İskontolar)" in col_to_raw
        else "Pay İhraç Primleri / İskontoları"
    )
    assert col_to_raw[share_premium_col] == "6216119"

    remeasure_col = (
        "Tanımlanmış Fayda Planları Yeniden Ölçüm Kazançları (Kayıpları)"
        if "Tanımlanmış Fayda Planları Yeniden Ölçüm Kazançları (Kayıpları)" in col_to_raw
        else "Tanımlanmış Fayda Planları Yeniden Ölçüm Kazançları/Kayıpları"
    )
    assert col_to_raw[remeasure_col] == "-138601"


def test_mpark_quick_summary_statutory_ebitda_and_lease_payments() -> None:
    """MPARK 2026-Q3 Hızlı Özet'te Statüter FAVÖK (Ham) hemen ardından Kira Ödemeleri satırı gelmelidir."""
    json_path = RAPORLAR_DIR / "MPARK" / "2026-Q3" / "MPARK_2026-Q3_Tablolar.json"
    if not json_path.exists():
        pytest.skip("Gerçek MPARK_2026-Q3_Tablolar.json dosyası bulunamadı.")

    raw_payload = json.loads(json_path.read_text(encoding="utf-8"))
    updated_payload, md = reprocess_json_payload(raw_payload)
    ratios = updated_payload["quick_summary"]["derived_ratios"]

    assert ratios["favok"]["label"] == "Statüter FAVÖK (Ham)"
    assert ratios["kira_odemeleri_finansman"]["value"] == -2505824.0

    md_lines = md.splitlines()
    favok_idx = next(i for i, ln in enumerate(md_lines) if "| Statüter FAVÖK (Ham) |" in ln)
    assert md_lines[favok_idx + 1].startswith("| Kira Ödemeleri (Nakit Akış Finansman) | -2.505.824 |")


def test_mpark_dipnot_trimmer_keeps_not7_8_9_and_last_note_drops_front_fs_and_not2_policies(
    tmp_path: Path,
) -> None:
    """MPARK 2026-Q3 Dipnotlar PDF kırpıcısı ön tabloları ve 2.b-2.e politikalarını atıp Not 7-9 ile son notu korumalıdır."""
    src_pdf = RAPORLAR_DIR / "MPARK" / "2026-Q3" / "MPARK_2026-Q3_Dipnotlar.pdf"
    if not src_pdf.exists():
        pytest.skip("Gerçek MPARK_2026-Q3_Dipnotlar.pdf dosyası bulunamadı.")

    out_pdf = tmp_path / "MPARK_2026-Q3_Dipnotlar_Ozet.pdf"
    res = trim_footnotes_pdf(src_pdf, out_pdf)

    assert out_pdf.is_file()
    assert res.total_pages == 41
    assert res.dropped_pages == [3, 4, 5, 6, 7, 10, 11, 14, 15, 16]

    expected_kept = [1, 2, 8, 9, 12, 13, *range(17, 42)]
    for page_num in expected_kept:
        assert page_num in res.kept_pages
    assert 24 in res.kept_pages  # Not 7
    assert 25 in res.kept_pages  # Not 8-9
    assert 41 in res.kept_pages  # Son Not 26

