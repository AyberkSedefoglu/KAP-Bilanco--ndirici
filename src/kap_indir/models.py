"""KAP veri çekme sistemi için tip güvenli veri modelleri."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal

ConsolidationType = Literal["konsolide", "solo", "bilinmiyor"]
AttachmentLang = Literal["tr", "en", "unknown"]
DisclosureCategory = Literal["financial", "activity", "ignore"]
QuarterStatus = Literal["complete", "partial", "missing", "error"]


def tr_lower(text: str) -> str:
    """Türkçe karakter duyarlı küçük harfe çevirme."""
    return text.replace("İ", "i").replace("I", "ı").lower()


def tr_upper(text: str) -> str:
    """Türkçe karakter duyarlı büyük harfe çevirme."""
    return text.replace("i", "İ").replace("ı", "I").upper()


def parse_kap_datetime(value: str | None) -> datetime | None:
    """KAP tarih dizesini ('DD.MM.YYYY HH:MM:SS' vb.) datetime nesnesine çevirir."""
    if not value:
        return None
    cleaned = value.strip()
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


@dataclass(slots=True)
class CompanyInfo:
    """KAP BIST şirket künye bilgisi."""

    stock_code: str
    mkk_member_oid: str
    title: str
    city: str = ""
    member_type: str = "IGS"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CompanyInfo:
        return cls(
            stock_code=str(data["stock_code"]),
            mkk_member_oid=str(data["mkk_member_oid"]),
            title=str(data["title"]),
            city=str(data.get("city", "")),
            member_type=str(data.get("member_type", "IGS")),
        )


@dataclass(slots=True)
class DisclosureRecord:
    """KAP bildirim arama API'sinden dönen tek bir bildirim kaydı."""

    disclosure_index: int
    stock_codes: str
    kap_title: str
    year: int | None
    period: int | None
    rule_type: str
    disclosure_class: str
    disclosure_type: str
    subject: str
    summary: str
    publish_date: str
    attachment_count: int = 0
    modify_status: str | None = None

    @property
    def publish_dt(self) -> datetime:
        parsed = parse_kap_datetime(self.publish_date)
        return parsed if parsed is not None else datetime.min

    @property
    def quarter_key(self) -> str:
        if self.year is None or self.period is None:
            return "unknown"
        return f"{self.year}-Q{self.period}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> DisclosureRecord:
        year_val = raw.get("year")
        period_val = raw.get("period")
        return cls(
            disclosure_index=int(raw["disclosureIndex"]),
            stock_codes=str(raw.get("stockCodes") or ""),
            kap_title=str(raw.get("kapTitle") or ""),
            year=int(year_val) if year_val is not None else None,
            period=int(period_val) if period_val is not None else None,
            rule_type=str(raw.get("ruleType") or ""),
            disclosure_class=str(raw.get("disclosureClass") or ""),
            disclosure_type=str(raw.get("disclosureType") or ""),
            subject=str(raw.get("subject") or ""),
            summary=str(raw.get("summary") or ""),
            publish_date=str(raw.get("publishDate") or ""),
            attachment_count=int(raw.get("attachmentCount") or 0),
            modify_status=raw.get("modifyStatus"),
        )


@dataclass(slots=True)
class AttachmentCandidate:
    """Bildirim sayfasından çıkarılan indirilebilir ek dosya adayı."""

    obj_id: str
    download_url: str
    filename: str
    content_type: str = ""
    lang: AttachmentLang = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DownloadedFile:
    """Diske indirilmiş veya üretilmiş ve doğrulanmış tek bir çıktı dosyası."""

    kind: str  # bilanco_pdf | dipnot_pdf | faaliyet_pdf | tablolar_md | tablolar_json
    relative_path: str
    original_filename: str
    source_url: str
    size_bytes: int
    sha256: str
    lang: str = "tr"
    consolidation: str = "bilinmiyor"
    disclosure_index: int | None = None
    verified: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DownloadedFile:
        return cls(
            kind=str(data["kind"]),
            relative_path=str(data["relative_path"]),
            original_filename=str(data.get("original_filename", "")),
            source_url=str(data.get("source_url", "")),
            size_bytes=int(data.get("size_bytes", 0)),
            sha256=str(data.get("sha256", "")),
            lang=str(data.get("lang", "tr")),
            consolidation=str(data.get("consolidation", "bilinmiyor")),
            disclosure_index=data.get("disclosure_index"),
            verified=bool(data.get("verified", True)),
        )


@dataclass(slots=True)
class TableIntegrityReport:
    """HTML finansal tablo ayrıştırma bütünlük ve doğrulama raporu."""

    table_count: int = 0
    total_rows: int = 0
    presentation_currency: str = ""
    consolidation_type: str = "bilinmiyor"
    total_assets_raw: str | None = None
    total_liabilities_and_equity_raw: str | None = None
    balance_sheet_matches: bool | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TableIntegrityReport:
        return cls(
            table_count=int(data.get("table_count", 0)),
            total_rows=int(data.get("total_rows", 0)),
            presentation_currency=str(data.get("presentation_currency", "")),
            consolidation_type=str(data.get("consolidation_type", "bilinmiyor")),
            total_assets_raw=data.get("total_assets_raw"),
            total_liabilities_and_equity_raw=data.get("total_liabilities_and_equity_raw"),
            balance_sheet_matches=data.get("balance_sheet_matches"),
            warnings=list(data.get("warnings") or []),
        )


@dataclass(slots=True)
class QuarterReport:
    """Tek bir çeyrek döneme ait KAP indirme ve doğrulama özeti."""

    quarter_key: str
    year: int
    period: int
    rule_type: str = ""
    financial_disclosure_index: int | None = None
    activity_disclosure_index: int | None = None
    financial_publish_date: str = ""
    activity_publish_date: str = ""
    consolidation_type: str = "bilinmiyor"
    presentation_currency: str = ""
    files: list[DownloadedFile] = field(default_factory=list)
    integrity: TableIntegrityReport | None = None
    status: QuarterStatus = "missing"
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "quarter_key": self.quarter_key,
            "year": self.year,
            "period": self.period,
            "rule_type": self.rule_type,
            "financial_disclosure_index": self.financial_disclosure_index,
            "activity_disclosure_index": self.activity_disclosure_index,
            "financial_publish_date": self.financial_publish_date,
            "activity_publish_date": self.activity_publish_date,
            "consolidation_type": self.consolidation_type,
            "presentation_currency": self.presentation_currency,
            "files": [f.to_dict() for f in self.files],
            "integrity": self.integrity.to_dict() if self.integrity else None,
            "status": self.status,
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuarterReport:
        integrity_data = data.get("integrity")
        return cls(
            quarter_key=str(data["quarter_key"]),
            year=int(data["year"]),
            period=int(data["period"]),
            rule_type=str(data.get("rule_type", "")),
            financial_disclosure_index=data.get("financial_disclosure_index"),
            activity_disclosure_index=data.get("activity_disclosure_index"),
            financial_publish_date=str(data.get("financial_publish_date", "")),
            activity_publish_date=str(data.get("activity_publish_date", "")),
            consolidation_type=str(data.get("consolidation_type", "bilinmiyor")),
            presentation_currency=str(data.get("presentation_currency", "")),
            files=[DownloadedFile.from_dict(f) for f in (data.get("files") or [])],
            integrity=TableIntegrityReport.from_dict(integrity_data) if integrity_data else None,
            status=data.get("status", "missing"),
            notes=list(data.get("notes") or []),
        )


@dataclass(slots=True)
class QuarterPreview:
    """İndirme yapmadan önizleme için çeyrek özeti."""

    quarter_key: str
    year: int
    period: int
    rule_type: str
    financial_records: list[DisclosureRecord] = field(default_factory=list)
    activity_records: list[DisclosureRecord] = field(default_factory=list)


@dataclass(slots=True)
class TickerManifest:
    """Bir hisse senedi için tüm indirilen çeyreklerin kalıcı manifest dosyası."""

    schema_version: str
    ticker: str
    company_title: str
    mkk_member_oid: str
    updated_at: str
    quarters: dict[str, QuarterReport] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        sorted_keys = sorted(
            self.quarters.keys(),
            key=lambda k: (self.quarters[k].year, self.quarters[k].period),
            reverse=True,
        )
        return {
            "schema_version": self.schema_version,
            "ticker": self.ticker,
            "company_title": self.company_title,
            "mkk_member_oid": self.mkk_member_oid,
            "updated_at": self.updated_at,
            "quarters": {k: self.quarters[k].to_dict() for k in sorted_keys},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TickerManifest:
        raw_quarters = data.get("quarters") or {}
        return cls(
            schema_version=str(data.get("schema_version", "1.0")),
            ticker=str(data["ticker"]),
            company_title=str(data.get("company_title", "")),
            mkk_member_oid=str(data.get("mkk_member_oid", "")),
            updated_at=str(data.get("updated_at", "")),
            quarters={k: QuarterReport.from_dict(v) for k, v in raw_quarters.items()},
        )
