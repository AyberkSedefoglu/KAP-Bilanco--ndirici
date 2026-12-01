"""KAP (Kamuyu Aydınlatma Platformu) finansal rapor ve faaliyet raporu indirici."""

from __future__ import annotations

from kap_indir.batch import BatchRunResult, BatchState, run_batch
from kap_indir.bundle import build_ticker_analysis_package, merge_analysis_package
from kap_indir.pdf_trimmer import FootnoteTrimResult, default_trimmed_pdf_path, trim_footnotes_pdf
from kap_indir.service import download_many, download_ticker, list_available_quarters, parse_quarters_spec
from kap_indir.table_parser import parse_financial_tables, reprocess_json_payload

__all__ = [
    "__version__",
    "BatchRunResult",
    "BatchState",
    "FootnoteTrimResult",
    "build_ticker_analysis_package",
    "default_trimmed_pdf_path",
    "download_many",
    "download_ticker",
    "list_available_quarters",
    "merge_analysis_package",
    "parse_financial_tables",
    "parse_quarters_spec",
    "reprocess_json_payload",
    "run_batch",
    "trim_footnotes_pdf",
]
__version__ = "0.1.0"
