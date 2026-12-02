"""kap_indir çekirdek modülleri için birim testleri."""

from __future__ import annotations

from datetime import date

from kap_indir.classifier import (
    choose_consolidation_variants,
    classify_disclosure,
    detect_attachment_lang,
    filter_attachments_by_lang,
    pick_latest_by_consolidation,
)
from kap_indir.client import (
    _JAVA_BYTE_ARRAY_PREFIX,
    DEFAULT_HEADERS,
    USER_AGENT,
    KapClient,
    KapRateLimitError,
    KapRequestLimitError,
    chunk_date_range,
    parse_content_disposition_filename,
)
from kap_indir.registry import DEFAULT_HEADERS as REGISTRY_HEADERS
from kap_indir.models import AttachmentCandidate, DisclosureRecord
from kap_indir.table_parser import parse_financial_tables


def _make_record(**overrides) -> DisclosureRecord:
    base = {
        "disclosureIndex": 1000,
        "stockCodes": "THYAO",
        "kapTitle": "TÜRK HAVA YOLLARI A.O.",
        "year": 2026,
        "period": 3,
        "ruleType": "9 Aylık",
        "disclosureClass": "FR",
        "disclosureType": "FR",
        "subject": "Finansal Rapor",
        "summary": "",
        "publishDate": "04.11.2026 08:00:18",
        "attachmentCount": 1,
        "modifyStatus": None,
    }
    base.update(overrides)
    return DisclosureRecord.from_api(base)


def test_chunk_date_range_splits_multi_year() -> None:
    windows = chunk_date_range(date(2024, 1, 1), date(2026, 11, 23), max_days=360)
    assert len(windows) == 3
    assert windows[0][0] == date(2024, 1, 1)
    assert windows[-1][1] == date(2026, 11, 23)
    for start, end in windows:
        assert (end - start).days <= 360


def test_classify_disclosure_filters_noise() -> None:
    assert classify_disclosure(_make_record(subject="Finansal Rapor")) == "financial"
    assert classify_disclosure(_make_record(subject="Faaliyet Raporu (Konsolide)")) == "activity"
    assert classify_disclosure(_make_record(subject="Faaliyet Raporu Sorumluluk Beyanı")) == "ignore"
    assert classify_disclosure(_make_record(subject="Sorumluluk Beyanı (Konsolide)")) == "ignore"
    assert (
        classify_disclosure(_make_record(subject="TSRS Uyumlu Sürdürülebilirlik Raporu"))
        == "ignore"
    )
    assert classify_disclosure(_make_record(subject="Entegre Rapor", period=None)) == "ignore"


def test_attachment_language_detection_and_filtering() -> None:
    tr_file = AttachmentCandidate(
        obj_id="1",
        download_url="https://www.kap.org.tr/tr/api/file/download/1",
        filename="THY AO Eylül 2026.pdf",
    )
    tr_file.lang = detect_attachment_lang(tr_file.filename)

    en_file = AttachmentCandidate(
        obj_id="2",
        download_url="https://www.kap.org.tr/tr/api/file/download/2",
        filename="THY AO İng Eylül 2026.pdf",
    )
    en_file.lang = detect_attachment_lang(en_file.filename)

    assert tr_file.lang == "tr"
    assert en_file.lang == "en"
    assert detect_attachment_lang("Ford Otosan 9M26 Interim Report.pdf") == "en"
    assert detect_attachment_lang("Ford Otosan 9A26 Ara Dönem Faaliyet Raporu.pdf") == "tr"

    filtered_tr = filter_attachments_by_lang([tr_file, en_file], lang="tr")
    assert [c.obj_id for c in filtered_tr] == ["1"]

    # Tek ek varsa asla elenmemeli
    sole_en = filter_attachments_by_lang([en_file], lang="tr")
    assert [c.obj_id for c in sole_en] == ["2"]


def test_consolidation_and_latest_revision_selection() -> None:
    old_cons = _make_record(
        disclosureIndex=100,
        subject="Faaliyet Raporu (Konsolide)",
        publishDate="01.03.2026 10:00:00",
    )
    rev_cons = _make_record(
        disclosureIndex=105,
        subject="Faaliyet Raporu (Konsolide)",
        publishDate="04.03.2026 18:00:00",
    )
    solo = _make_record(
        disclosureIndex=102,
        subject="Faaliyet Raporu (Konsolide Olmayan)",
        publishDate="02.03.2026 10:00:00",
    )
    by_cons = pick_latest_by_consolidation([old_cons, rev_cons, solo])
    assert by_cons["konsolide"].disclosure_index == 105
    assert by_cons["solo"].disclosure_index == 102

    auto_choice = choose_consolidation_variants(by_cons, pref="auto")
    assert len(auto_choice) == 1
    assert auto_choice[0][0] == "konsolide"

    all_choice = choose_consolidation_variants(by_cons, pref="hepsi")
    assert [c for c, _ in all_choice] == ["konsolide", "solo"]


def test_content_disposition_utf8_decoding() -> None:
    header = "inline; filename*=UTF-8''THY%20AO%20%C4%B0ng%20Eyl%C3%BCl%202026.pdf"
    assert parse_content_disposition_filename(header) == "THY AO İng Eylül 2026.pdf"


def test_download_file_unwraps_java_byte_array(tmp_path) -> None:
    import httpx

    pdf_bytes = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
    wrapped = _JAVA_BYTE_ARRAY_PREFIX + len(pdf_bytes).to_bytes(4, "big") + pdf_bytes

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=wrapped,
            headers={"content-disposition": "inline; filename*=UTF-8''Rapor.pdf"},
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    client = KapClient(min_delay=0.0, client=mock_http)
    dest = tmp_path / "out.pdf"
    size_b, _, verified, orig = client.download_file("https://example.test/file/1", dest)
    assert verified is True
    assert size_b == len(pdf_bytes)
    assert orig == "Rapor.pdf"
    assert dest.read_bytes() == pdf_bytes


def test_parse_financial_tables_corporate_and_integrity() -> None:
    sample_html = """
    <html><body>
      <script>var noise = "ignore me";</script>
      <table class="financial-header-table">
        <tr><td class="financial-header-title">Sunum Para Birimi</td><td>1.000.000 TL</td></tr>
        <tr><td class="financial-header-title">Finansal Tablo Niteliği</td><td>Konsolide</td></tr>
      </table>
      <table class="financial-table tbl_general_role_210015">
        <tbody>
          <tr>
            <td colSpan="3"></td>
            <td class="taxonomy-footnote-header"><div class="content-tr">Dipnot Referansı</div></td>
            <td class="context-header"><div class="content-tr">Cari Dönem<br/>30.09.2026</div></td>
            <td class="context-header"><div class="content-tr">Önceki Dönem<br/>31.12.2025</div></td>
          </tr>
          <tr class="abstract-row">
            <td class="taxonomy-field-name-cell"><div class="taxonomy-field-name">kap_BS|</div></td>
            <td></td>
            <td class="taxonomy-field-title"><table class="taxonomy-title-panel taxonomy-abstract-title"><tbody><tr><td><div class="content-tr">Finansal Durum Tablosu (Bilanço)</div></td></tr></tbody></table></td>
          </tr>
          <tr>
            <td class="taxonomy-field-name-cell"><div class="taxonomy-field-name">kap_Cash|</div></td>
            <td></td>
            <td class="taxonomy-field-title"><table class="taxonomy-title-panel"><tbody><tr><td><span class="space"> </span></td><td><div class="content-tr">Nakit ve Nakit Benzerleri</div></td></tr></tbody></table></td>
            <td class="taxonomy-footnote-cell"><div class="taxonomy-footnote-value">5</div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field" title="125000">125.000</div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field" title="100000">100.000</div></td>
          </tr>
          <tr>
            <td class="taxonomy-field-name-cell"><div class="taxonomy-field-name">kap_Assets|</div></td>
            <td></td>
            <td class="taxonomy-field-title"><table class="taxonomy-title-panel totalLabel"><tbody><tr><td><div class="content-tr">TOPLAM VARLIKLAR</div></td></tr></tbody></table></td>
            <td class="taxonomy-footnote-cell"><div class="taxonomy-footnote-value"></div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field totalLabel" title="2583379">2.583.379</div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field totalLabel" title="2200000">2.200.000</div></td>
          </tr>
          <tr>
            <td class="taxonomy-field-name-cell"><div class="taxonomy-field-name">kap_LiabEq|</div></td>
            <td></td>
            <td class="taxonomy-field-title"><table class="taxonomy-title-panel totalLabel"><tbody><tr><td><div class="content-tr">TOPLAM KAYNAKLAR</div></td></tr></tbody></table></td>
            <td class="taxonomy-footnote-cell"><div class="taxonomy-footnote-value"></div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field totalLabel" title="2583379">2.583.379</div></td>
            <td class="taxonomy-context-value"><div class="taxonomy-label-field totalLabel" title="2200000">2.200.000</div></td>
          </tr>
        </tbody>
      </table>
    </body></html>
    """
    payload, md, report = parse_financial_tables(
        sample_html,
        {
            "ticker": "THYAO",
            "company_title": "TÜRK HAVA YOLLARI A.O.",
            "quarter_key": "2026-Q3",
            "rule_type": "9 Aylık",
            "disclosure_index": 1691983,
            "publish_date": "04.11.2026 08:00:18",
            "source_url": "https://www.kap.org.tr/tr/Bildirim/1691983",
        },
    )
    assert report.presentation_currency == "1.000.000 TL"
    assert report.consolidation_type == "konsolide"
    assert report.balance_sheet_matches is True
    assert report.total_assets_raw == "2583379"
    assert payload["tables"][0]["columns"] == [
        "Cari Dönem 30.09.2026",
        "Önceki Dönem 31.12.2025",
    ]
    assert "Sunum Para Birimi:** 1.000.000 TL" in md
    assert "2.583.379" in md


def test_honest_user_agent_and_polite_defaults() -> None:
    assert USER_AGENT.startswith("kap-indir/")
    assert "Mozilla/" not in USER_AGENT
    assert "Chrome/" not in USER_AGENT
    assert DEFAULT_HEADERS["User-Agent"] == USER_AGENT
    assert REGISTRY_HEADERS["User-Agent"] == USER_AGENT

    client = KapClient()
    try:
        assert client.min_delay >= 1.0
        assert client.max_requests is not None and client.max_requests > 0
    finally:
        client.close()


def test_kap_client_request_limit_and_hard_block_no_retry() -> None:
    import httpx
    import pytest

    calls = 0

    def ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, text="<html></html>")

    limited_http = httpx.Client(transport=httpx.MockTransport(ok_handler))
    client = KapClient(min_delay=0.0, max_requests=2, client=limited_http)
    client.fetch_disclosure_html(1)
    client.fetch_disclosure_html(2)
    with pytest.raises(KapRequestLimitError):
        client.fetch_disclosure_html(3)
    assert calls == 2

    for block_code in (403, 666):
        block_calls = 0

        def block_handler(request: httpx.Request, code: int = block_code) -> httpx.Response:
            nonlocal block_calls
            block_calls += 1
            return httpx.Response(code, text="blocked")

        blocked_http = httpx.Client(transport=httpx.MockTransport(block_handler))
        blocked_client = KapClient(min_delay=0.0, max_retries=3, client=blocked_http)
        with pytest.raises(KapRateLimitError) as exc_info:
            blocked_client.fetch_disclosure_html(99)
        assert exc_info.value.status_code == block_code
        assert block_calls == 1
