"""Hisse bazlı indirilen raporların kalıcı manifest.json yönetimi."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from kap_indir.models import TickerManifest

SCHEMA_VERSION = "1.0"


def load_manifest(
    manifest_path: Path,
    ticker: str,
    company_title: str,
    mkk_member_oid: str,
) -> TickerManifest:
    """Varsa diskteki manifest.json dosyasını okur, yoksa boş bir manifest oluşturur."""
    if manifest_path.exists():
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = TickerManifest.from_dict(raw)
            manifest.company_title = company_title or manifest.company_title
            manifest.mkk_member_oid = mkk_member_oid or manifest.mkk_member_oid
            return manifest
        except (OSError, KeyError, ValueError, json.JSONDecodeError):
            pass

    return TickerManifest(
        schema_version=SCHEMA_VERSION,
        ticker=ticker,
        company_title=company_title,
        mkk_member_oid=mkk_member_oid,
        updated_at=datetime.now(timezone.utc).isoformat(),
        quarters={},
    )


def save_manifest(manifest_path: Path, manifest: TickerManifest) -> None:
    """Manifest dosyasını atomik olarak diske yazar."""
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest.schema_version = SCHEMA_VERSION
    manifest.updated_at = datetime.now(timezone.utc).isoformat()
    tmp_path = manifest_path.with_suffix(".tmp")
    tmp_path.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp_path, manifest_path)
