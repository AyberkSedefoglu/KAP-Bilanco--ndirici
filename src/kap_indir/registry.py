"""BIST şirket kodlarını KAP mkkMemberOid değerleriyle eşleştiren önbellekli rehber."""

from __future__ import annotations

import difflib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from kap_indir.client import KapRateLimitError, RATE_LIMIT_STATUS_CODES, USER_AGENT
from kap_indir.models import CompanyInfo, tr_upper

BIST_COMPANIES_URL = "https://www.kap.org.tr/tr/bist-sirketler"
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

_COMPANY_OBJ_RE = re.compile(
    r'\{\s*"mkkMemberOid"\s*:\s*"([^"]+)"[^}]*?"stockCode"\s*:\s*"([^"]+)"[^}]*?\}',
    re.DOTALL,
)


class TickerNotFoundError(LookupError):
    """Girilen hisse kodu BIST rehberinde bulunamadığında fırlatılır."""

    def __init__(self, ticker: str, suggestions: list[str] | None = None) -> None:
        self.ticker = ticker
        self.suggestions = suggestions or []
        msg = f"BIST şirket listesinde '{ticker}' kodu bulunamadı."
        if self.suggestions:
            msg += f" Bunu mu demek istediniz: {', '.join(self.suggestions)}"
        super().__init__(msg)


class RegistryError(RuntimeError):
    """BIST şirket rehberi indirilemediğinde veya ayrıştırılamadığında fırlatılır."""


def _extract_companies_from_html(html: str) -> dict[str, CompanyInfo]:
    """KAP BIST şirketler SSR/RSC HTML çıktısından tüm şirketleri ayıklar."""
    # Next.js RSC stream içinde JSON dizileri \" ile kaçışlanmış olabilir.
    normalized = html.replace('\\"', '"').replace("\\\\", "\\")
    decoder = json.JSONDecoder()
    companies: dict[str, CompanyInfo] = {}

    # Önce tam JSON dizisi olarak ayrıştırmayı dene ("mkkMemberOid" içeren ilk array)
    for match in re.finditer(r'\[\s*\{\s*"mkkMemberOid"\s*:', normalized):
        try:
            arr, _ = decoder.raw_decode(normalized, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(arr, list) and len(arr) > 100:
            for item in arr:
                if not isinstance(item, dict):
                    continue
                _register_item(item, companies)
            if len(companies) >= 400:
                return companies

    # Yedek yol: tek tek nesne eşleştirme
    for match in _COMPANY_OBJ_RE.finditer(normalized):
        try:
            item = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            _register_item(item, companies)

    if len(companies) < 400:
        raise RegistryError(
            f"KAP BIST şirket listesi beklenen sayının altında ayrıştırıldı ({len(companies)} kayıt)."
        )
    return companies


def _register_item(item: dict[str, Any], companies: dict[str, CompanyInfo]) -> None:
    oid = str(item.get("mkkMemberOid") or "").strip()
    raw_codes = str(item.get("stockCode") or "").strip()
    title = str(item.get("kapMemberTitle") or item.get("title") or "").strip()
    city = str(item.get("cityName") or "").strip()
    member_type = str(item.get("kapMemberType") or "IGS").strip() or "IGS"

    if not oid or not raw_codes or not title:
        return

    for part in raw_codes.split(","):
        code = tr_upper(part.strip())
        if not code:
            continue
        companies[code] = CompanyInfo(
            stock_code=code,
            mkk_member_oid=oid,
            title=title,
            city=city,
            member_type=member_type,
        )


def normalize_ticker(ticker: str) -> str:
    """Kullanıcı girdisini (örn. 'thyao', 'THYAO.IS') standart hisse koduna çevirir."""
    cleaned = tr_upper(ticker.strip())
    if cleaned.endswith(".IS"):
        cleaned = cleaned[:-3]
    return cleaned


def select_primary_code(codes: list[str]) -> str:
    """Aynı şirkete ait birden fazla BIST kodu varsa ana hisse kodunu seçer.

    Tercih sırası:
    1. 5 harfli BIST pay kodları (GARAN > TGB, QNBTR > FIN, A1CAP > ACP, ALBRK > ALK)
    2. 4 harfli kodlar
    3. 3 harfli borçlanma/tahvil kodları
    Eşit uzunlukta 'ISCTR' öncelikli, ardından alfabetik sıra.
    """
    unique = sorted({c.strip() for c in codes if c.strip()})
    if not unique:
        return ""
    if len(unique) == 1:
        return unique[0]

    def _rank(code: str) -> tuple[int, int, str]:
        length = len(code)
        if length == 5:
            len_bucket = 0
        elif length == 4:
            len_bucket = 1
        elif length > 5:
            len_bucket = 2
        else:
            len_bucket = 3
        special = 0 if code == "ISCTR" else 1
        return (len_bucket, special, code)

    return min(unique, key=_rank)


class BistRegistry:
    """Yerel JSON önbellekli BIST hisse kodu -> MKK Member OID rehberi."""

    def __init__(
        self,
        cache_path: Path = Path("cache/bist_companies.json"),
        ttl_days: int = 7,
        client: httpx.Client | None = None,
    ) -> None:
        self.cache_path = Path(cache_path)
        self.ttl = timedelta(days=ttl_days)
        self._external_client = client
        self._companies: dict[str, CompanyInfo] | None = None
        self._loaded_fresh: bool = False

    def _is_cache_fresh(self) -> bool:
        if not self.cache_path.exists():
            return False
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            fetched_str = payload.get("fetched_at")
            if not fetched_str:
                return False
            fetched_at = datetime.fromisoformat(fetched_str)
            if fetched_at.tzinfo is None:
                fetched_at = fetched_at.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - fetched_at) < self.ttl
        except (OSError, ValueError, json.JSONDecodeError):
            return False

    def _read_cache(self) -> dict[str, CompanyInfo] | None:
        if not self.cache_path.exists():
            return None
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            raw_companies = payload.get("companies") or {}
            result = {
                code: CompanyInfo.from_dict(data)
                for code, data in raw_companies.items()
            }
            return result if len(result) >= 400 else None
        except (OSError, KeyError, ValueError, json.JSONDecodeError):
            return None

    def _write_cache(self, companies: dict[str, CompanyInfo]) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "1.0",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "count": len(companies),
            "companies": {k: v.to_dict() for k, v in sorted(companies.items())},
        }
        tmp_path = self.cache_path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, self.cache_path)

    def _fetch_remote(self) -> dict[str, CompanyInfo]:
        if self._external_client is not None:
            resp = self._external_client.get(BIST_COMPANIES_URL, headers=DEFAULT_HEADERS)
            if resp.status_code in RATE_LIMIT_STATUS_CODES:
                raise KapRateLimitError(
                    f"KAP erişim/hız sınırı (HTTP {resp.status_code}): {BIST_COMPANIES_URL}",
                    status_code=resp.status_code,
                )
            resp.raise_for_status()
            return _extract_companies_from_html(resp.text)

        with httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(30.0, connect=15.0),
            headers=DEFAULT_HEADERS,
        ) as client:
            resp = client.get(BIST_COMPANIES_URL)
            if resp.status_code in RATE_LIMIT_STATUS_CODES:
                raise KapRateLimitError(
                    f"KAP erişim/hız sınırı (HTTP {resp.status_code}): {BIST_COMPANIES_URL}",
                    status_code=resp.status_code,
                )
            resp.raise_for_status()
            return _extract_companies_from_html(resp.text)

    def load(self, force_refresh: bool = False) -> dict[str, CompanyInfo]:
        """BIST şirket sözlüğünü bellekten, önbellekten veya canlı KAP'tan yükler."""
        if self._companies is not None and not force_refresh:
            return self._companies

        if not force_refresh and self._is_cache_fresh():
            cached = self._read_cache()
            if cached is not None:
                self._companies = cached
                self._loaded_fresh = False
                return self._companies

        try:
            companies = self._fetch_remote()
            self._write_cache(companies)
            self._companies = companies
            self._loaded_fresh = True
            return self._companies
        except Exception as exc:
            # Ağ hatasında süresi dolmuş olsa bile yerel önbelleğe düş
            cached = self._read_cache()
            if cached is not None and not force_refresh:
                self._companies = cached
                self._loaded_fresh = False
                return self._companies
            raise RegistryError(f"KAP BIST şirket listesi alınamadı: {exc}") from exc

    def resolve(self, ticker: str, auto_refresh: bool = True) -> CompanyInfo:
        """Hisse kodunu birebir eşleştirir; bulunamazsa önbelleği bir kez yeniler."""
        code = normalize_ticker(ticker)
        companies = self.load(force_refresh=False)
        if code in companies:
            return companies[code]

        if auto_refresh and not self._loaded_fresh:
            companies = self.load(force_refresh=True)
            if code in companies:
                return companies[code]

        suggestions = difflib.get_close_matches(code, companies.keys(), n=5, cutoff=0.6)
        raise TickerNotFoundError(code, suggestions=suggestions)

    def list_unique_companies(self, force_refresh: bool = False) -> list[CompanyInfo]:
        """Her mkkMemberOid için ana hisse kodunu seçerek tekil BIST şirket listesi döner."""
        companies = self.load(force_refresh=force_refresh)
        by_oid: dict[str, list[CompanyInfo]] = {}
        for info in companies.values():
            by_oid.setdefault(info.mkk_member_oid, []).append(info)

        unique_list: list[CompanyInfo] = []
        for group in by_oid.values():
            primary_code = select_primary_code([item.stock_code for item in group])
            chosen = next((item for item in group if item.stock_code == primary_code), group[0])
            unique_list.append(chosen)

        unique_list.sort(key=lambda c: c.stock_code)
        return unique_list
