"""KAP (kap.org.tr) web uç noktaları ve ek dosya istemcisi (resmi olmayan araç)."""

from __future__ import annotations

import hashlib
import os
import random
import re
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from kap_indir.classifier import detect_attachment_lang
from kap_indir.models import AttachmentCandidate, DisclosureRecord

BASE_URL = "https://www.kap.org.tr"
BY_CRITERIA_URL = f"{BASE_URL}/tr/api/disclosure/members/byCriteria"
DISCLOSURE_PAGE_URL = f"{BASE_URL}/tr/Bildirim/{{index}}"
BILDIRIM_PDF_URL = f"{BASE_URL}/tr/api/BildirimPdf/{{index}}"

USER_AGENT = "kap-indir/0.1.0 (+https://github.com/AyberkSedefoglu/KAP-Bilanco--ndirici)"
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
    "Origin": BASE_URL,
    "Referer": f"{BASE_URL}/tr/bildirim-sorgu",
}

DEFAULT_MIN_DELAY = 1.0
DEFAULT_MAX_REQUESTS = 500

_FILE_DOWNLOAD_RE = re.compile(r"/tr/api/file/download/([A-Za-z0-9]+)")
_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;\r\n]+)")
_FILENAME_QUOTED_RE = re.compile(r'filename\s*=\s*"([^"]+)"')
_FILENAME_PLAIN_RE = re.compile(r"filename\s*=\s*([^;\r\n]+)")
# KAP /tr/api/file/download/{objId} uç noktası PDF byte dizisini Java ObjectOutputStream
# byte[] sarmalayıcısı (23 byte tip başlığı + 4 byte big-endian uzunluk) ile dönebilmektedir.
_JAVA_BYTE_ARRAY_PREFIX = (
    b"\xac\xed\x00\x05ur\x00\x02[B\xac\xf3\x17\xf8\x06\x08T\xe0\x02\x00\x00xp"
)
_JAVA_HEADER_LEN = len(_JAVA_BYTE_ARRAY_PREFIX) + 4

RETRYABLE_STATUS_CODES = {500, 502, 503, 504}
RATE_LIMIT_STATUS_CODES = {403, 429, 666}
HARD_BLOCK_STATUS_CODES = {403, 666}


class KapApiError(RuntimeError):
    """KAP API veya indirme işlemi başarısız olduğunda fırlatılır."""


class KapRateLimitError(KapApiError):
    """KAP tarafından 403/429/666 hız veya erişim sınırı döndüğünde fırlatılır."""

    def __init__(self, message: str, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(message)


class KapRequestLimitError(KapApiError):
    """Oturum istek sayısı üst sınırına ulaşıldığında fırlatılır."""

    def __init__(self, message: str, request_count: int, max_requests: int) -> None:
        self.request_count = request_count
        self.max_requests = max_requests
        super().__init__(message)


class BatchStoppedError(InterruptedError):
    """Kullanıcı isteğiyle indirme duraklatıldığında/durdurulduğunda fırlatılır."""


def interruptible_sleep(
    seconds: float,
    stop_event: threading.Event | None = None,
    slice_seconds: float = 0.2,
) -> bool:
    """Stop sinyali gelirse anında kesilebilen bekleme; kesilmeden biterse True döner."""
    if seconds <= 0:
        return not (stop_event is not None and stop_event.is_set())
    deadline = time.monotonic() + seconds
    while True:
        if stop_event is not None and stop_event.is_set():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(slice_seconds, remaining))


def chunk_date_range(
    from_date: date,
    to_date: date,
    max_days: int = 360,
) -> list[tuple[date, date]]:
    """KAP'ın 1 yıllık sorgu sınırına takılmamak için tarih aralığını dilimlere böler."""
    if from_date > to_date:
        return []
    if max_days < 1:
        raise ValueError("max_days en az 1 olmalıdır.")

    windows: list[tuple[date, date]] = []
    cursor = from_date
    step = timedelta(days=max_days)
    while cursor <= to_date:
        window_end = min(cursor + step, to_date)
        windows.append((cursor, window_end))
        cursor = window_end + timedelta(days=1)
    return windows


def parse_content_disposition_filename(header_value: str | None, fallback: str = "") -> str:
    """HTTP Content-Disposition başlığından UTF-8 dosya adını çıkarır."""
    if not header_value:
        return fallback

    star_match = _FILENAME_STAR_RE.search(header_value)
    if star_match:
        return unquote(star_match.group(1).strip().strip('"'))

    quoted_match = _FILENAME_QUOTED_RE.search(header_value)
    if quoted_match:
        return unquote(quoted_match.group(1).strip())

    plain_match = _FILENAME_PLAIN_RE.search(header_value)
    if plain_match:
        return unquote(plain_match.group(1).strip().strip('"'))

    return fallback


def extract_attachment_urls(html: str) -> list[str]:
    """Bildirim HTML'indeki tekil /tr/api/file/download/{objId} bağlantılarını sırayla çıkarır."""
    seen: set[str] = set()
    urls: list[str] = []
    for match in _FILE_DOWNLOAD_RE.finditer(html):
        obj_id = match.group(1)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        urls.append(f"{BASE_URL}/tr/api/file/download/{obj_id}")
    return urls


class KapClient:
    """Rate-limit, rastgele gecikme (jitter) ve üstel yeniden deneme destekli KAP HTTP istemcisi."""

    def __init__(
        self,
        min_delay: float = DEFAULT_MIN_DELAY,
        max_delay: float | None = None,
        max_retries: int = 3,
        rate_limit_backoff: float = 15.0,
        timeout_seconds: float = 60.0,
        max_requests: int | None = DEFAULT_MAX_REQUESTS,
        stop_event: threading.Event | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.max_retries = max_retries
        self.rate_limit_backoff = rate_limit_backoff
        self.max_requests = max_requests
        self.request_count: int = 0
        self.stop_event = stop_event
        self._owns_client = client is None
        self._client = client or httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(timeout_seconds, connect=15.0),
            headers=DEFAULT_HEADERS,
        )
        self._last_request_ts: float = 0.0

    def __enter__(self) -> KapClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    @property
    def raw_client(self) -> httpx.Client:
        return self._client

    def _check_stopped(self) -> None:
        if self.stop_event is not None and self.stop_event.is_set():
            raise BatchStoppedError("İşlem kullanıcı tarafından durduruldu.")

    def _sleep_or_stop(self, seconds: float) -> None:
        if not interruptible_sleep(seconds, self.stop_event):
            raise BatchStoppedError("İşlem kullanıcı tarafından durduruldu.")

    def _throttle(self) -> None:
        self._check_stopped()
        if self.min_delay <= 0 and (self.max_delay is None or self.max_delay <= 0):
            return
        hi = self.max_delay if self.max_delay is not None and self.max_delay >= self.min_delay else self.min_delay
        target_delay = random.uniform(self.min_delay, hi) if hi > self.min_delay else self.min_delay
        now = time.monotonic()
        elapsed = now - self._last_request_ts
        if self._last_request_ts > 0 and elapsed < target_delay:
            self._sleep_or_stop(target_delay - elapsed)
        self._last_request_ts = time.monotonic()

    def _consume_request_budget(self, url: str) -> None:
        if self.max_requests is not None and self.request_count >= self.max_requests:
            raise KapRequestLimitError(
                f"Oturum istek sınırı ({self.max_requests} istek) doldu ({url}). "
                "Sunucu yükünü azaltmak için işlem güvenli şekilde durduruldu.",
                request_count=self.request_count,
                max_requests=self.max_requests,
            )
        self.request_count += 1

    @staticmethod
    def _parse_retry_after(resp: httpx.Response, fallback: float) -> float:
        raw = resp.headers.get("retry-after")
        if raw:
            try:
                val = float(raw.strip())
                if val > 0:
                    return max(fallback, min(val, 300.0))
            except ValueError:
                pass
        return fallback

    def _request_with_retry(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            self._consume_request_budget(url)
            try:
                response = self._client.request(method, url, **kwargs)
                if response.status_code in HARD_BLOCK_STATUS_CODES:
                    raise KapRateLimitError(
                        f"KAP erişim/WAF sınırı (HTTP {response.status_code}): {url}",
                        status_code=response.status_code,
                    )
                if response.status_code in RATE_LIMIT_STATUS_CODES:
                    if attempt < self.max_retries:
                        wait_s = self._parse_retry_after(
                            response, self.rate_limit_backoff * (2**attempt)
                        )
                        self._sleep_or_stop(wait_s)
                        continue
                    raise KapRateLimitError(
                        f"KAP erişim/hız sınırı (HTTP {response.status_code}): {url}",
                        status_code=response.status_code,
                    )
                if response.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    self._sleep_or_stop(1.0 * (2**attempt))
                    continue
                return response
            except (BatchStoppedError, KapRateLimitError, KapRequestLimitError):
                raise
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    self._sleep_or_stop(1.0 * (2**attempt))
                    continue
                raise KapApiError(f"Ağ hatası ({url}): {exc}") from exc

        raise KapApiError(f"İstek başarısız ({url}): {last_exc}")

    def fetch_fr_disclosures(
        self,
        mkk_member_oid: str,
        from_date: date,
        to_date: date,
        member_type: str = "IGS",
    ) -> list[DisclosureRecord]:
        """Belirtilen şirket ve tarih aralığındaki tüm FR bildirimlerini çeker."""
        windows = chunk_date_range(from_date, to_date, max_days=360)
        dedup: dict[int, DisclosureRecord] = {}

        for win_start, win_end in windows:
            payload = {
                "fromDate": win_start.isoformat(),
                "toDate": win_end.isoformat(),
                "memberType": member_type,
                "mkkMemberOidList": [mkk_member_oid],
                "disclosureClass": "FR",
            }
            resp = self._request_with_retry(
                "POST",
                BY_CRITERIA_URL,
                json=payload,
                headers={
                    **DEFAULT_HEADERS,
                    "Content-Type": "application/json",
                },
            )
            if resp.status_code != 200:
                raise KapApiError(
                    f"KAP bildirim sorgusu başarısız (HTTP {resp.status_code}, "
                    f"{win_start}..{win_end}): {resp.text[:250]}"
                )

            data = resp.json()
            if not isinstance(data, list):
                raise KapApiError(f"Beklenmeyen KAP API yanıt formatı: {type(data).__name__}")

            for item in data:
                if not isinstance(item, dict) or "disclosureIndex" not in item:
                    continue
                rec = DisclosureRecord.from_api(item)
                dedup[rec.disclosure_index] = rec

        records = list(dedup.values())
        records.sort(key=lambda r: (r.publish_dt, r.disclosure_index), reverse=True)
        return records

    def fetch_disclosure_html(self, disclosure_index: int) -> str:
        """Bildirim sayfasının tam SSR HTML içeriğini indirir."""
        url = DISCLOSURE_PAGE_URL.format(index=disclosure_index)
        resp = self._request_with_retry(
            "GET",
            url,
            headers={**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"},
        )
        if resp.status_code != 200:
            raise KapApiError(f"Bildirim sayfası açılamadı ({url}): HTTP {resp.status_code}")
        return resp.text

    def probe_attachment(self, url: str) -> AttachmentCandidate:
        """Ek dosyanın Content-Disposition üzerinden gerçek dosya adını ve dilini tespit eder."""
        obj_id = url.rstrip("/").split("/")[-1]
        headers = {**DEFAULT_HEADERS, "Accept": "*/*"}

        resp = self._request_with_retry("HEAD", url, headers=headers)
        if resp.status_code == 405 or (
            resp.status_code == 200 and not resp.headers.get("content-disposition")
        ):
            # HEAD desteklenmez veya başlık dönmezse stream ile yalnızca başlıkları oku
            self._throttle()
            self._consume_request_budget(url)
            with self._client.stream("GET", url, headers=headers) as stream_resp:
                if stream_resp.status_code in RATE_LIMIT_STATUS_CODES:
                    raise KapRateLimitError(
                        f"KAP erişim/hız sınırı (HTTP {stream_resp.status_code}): {url}",
                        status_code=stream_resp.status_code,
                    )
                if stream_resp.status_code != 200:
                    raise KapApiError(
                        f"Ek dosya sorgulanamadı ({url}): HTTP {stream_resp.status_code}"
                    )
                disp = stream_resp.headers.get("content-disposition")
                ctype = stream_resp.headers.get("content-type", "")
        else:
            if resp.status_code != 200:
                raise KapApiError(f"Ek dosya sorgulanamadı ({url}): HTTP {resp.status_code}")
            disp = resp.headers.get("content-disposition")
            ctype = resp.headers.get("content-type", "")

        filename = parse_content_disposition_filename(disp, fallback=f"{obj_id}.pdf")
        lang = detect_attachment_lang(filename)
        return AttachmentCandidate(
            obj_id=obj_id,
            download_url=url,
            filename=filename,
            content_type=ctype,
            lang=lang,
        )

    def download_file(
        self,
        url: str,
        dest_path: Path,
        expect_pdf: bool = True,
    ) -> tuple[int, str, bool, str]:
        """Dosyayı atomik olarak diske indirir; (size_bytes, sha256, verified, original_filename) döner."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest_path.with_name(dest_path.name + ".part")
        headers = {**DEFAULT_HEADERS, "Accept": "*/*"}

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            self._consume_request_budget(url)
            sha256_hash = hashlib.sha256()
            size_bytes = 0
            first_bytes = bytearray()
            header_buf = bytearray()
            header_resolved = False
            expected_java_len: int | None = None

            try:
                with self._client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code in HARD_BLOCK_STATUS_CODES:
                        raise KapRateLimitError(
                            f"KAP erişim/WAF sınırı (HTTP {resp.status_code}): {url}",
                            status_code=resp.status_code,
                        )
                    if resp.status_code in RATE_LIMIT_STATUS_CODES:
                        if attempt < self.max_retries:
                            wait_s = self._parse_retry_after(
                                resp, self.rate_limit_backoff * (2**attempt)
                            )
                            self._sleep_or_stop(wait_s)
                            continue
                        raise KapRateLimitError(
                            f"KAP erişim/hız sınırı (HTTP {resp.status_code}): {url}",
                            status_code=resp.status_code,
                        )
                    if resp.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                        self._sleep_or_stop(1.0 * (2**attempt))
                        continue
                    if resp.status_code != 200:
                        raise KapApiError(
                            f"Dosya indirilemedi ({url}): HTTP {resp.status_code}"
                        )

                    orig_name = parse_content_disposition_filename(
                        resp.headers.get("content-disposition"),
                        fallback=dest_path.name,
                    )

                    def _emit_payload(data: bytes, fp: Any) -> None:
                        nonlocal size_bytes
                        if not data:
                            return
                        if len(first_bytes) < 5:
                            need = 5 - len(first_bytes)
                            first_bytes.extend(data[:need])
                        fp.write(data)
                        sha256_hash.update(data)
                        size_bytes += len(data)

                    with part_path.open("wb") as fp:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            self._check_stopped()
                            if not chunk:
                                continue
                            if not header_resolved:
                                header_buf.extend(chunk)
                                if len(header_buf) < _JAVA_HEADER_LEN:
                                    continue
                                header_resolved = True
                                if header_buf[: len(_JAVA_BYTE_ARRAY_PREFIX)] == _JAVA_BYTE_ARRAY_PREFIX:
                                    expected_java_len = int.from_bytes(
                                        header_buf[len(_JAVA_BYTE_ARRAY_PREFIX) : _JAVA_HEADER_LEN],
                                        "big",
                                    )
                                    _emit_payload(bytes(header_buf[_JAVA_HEADER_LEN:]), fp)
                                else:
                                    _emit_payload(bytes(header_buf), fp)
                                header_buf.clear()
                            else:
                                _emit_payload(chunk, fp)

                        if not header_resolved and header_buf:
                            _emit_payload(bytes(header_buf), fp)
                            header_buf.clear()

                if size_bytes == 0:
                    raise KapApiError(f"İndirilen dosya boş ({url}).")

                if expected_java_len is not None and size_bytes != expected_java_len:
                    raise KapApiError(
                        f"İndirilen dosya uzunluğu Java başlığıyla uyuşmuyor "
                        f"({size_bytes} != {expected_java_len}, {url})."
                    )

                verified = True
                if expect_pdf:
                    verified = bytes(first_bytes[:5]) == b"%PDF-"
                    if not verified:
                        raise KapApiError(
                            f"İndirilen dosya geçerli PDF başlığına (%PDF-) sahip değil ({url})."
                        )

                os.replace(part_path, dest_path)
                return size_bytes, sha256_hash.hexdigest(), verified, orig_name

            except (BatchStoppedError, KapRateLimitError, KapRequestLimitError):
                if part_path.exists():
                    part_path.unlink(missing_ok=True)
                raise
            except httpx.TransportError as exc:
                last_exc = exc
                if part_path.exists():
                    part_path.unlink(missing_ok=True)
                if attempt < self.max_retries:
                    self._sleep_or_stop(1.0 * (2**attempt))
                    continue
                raise KapApiError(f"Dosya indirme ağ hatası ({url}): {exc}") from exc
            except Exception:
                if part_path.exists():
                    part_path.unlink(missing_ok=True)
                raise

        raise KapApiError(f"Dosya indirilemedi ({url}): {last_exc}")
