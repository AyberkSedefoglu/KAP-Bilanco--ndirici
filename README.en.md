# KAP İndir — Quarterly Financial Statement & Activity Report Automation

[Türkçe](README.md) | **English**

`kap-indir` is a Python tool that downloads and verifies quarterly **Financial Reports (Balance Sheet, Income Statement, Cash Flow, Footnotes)** and **Board of Directors Activity Reports** for Borsa Istanbul (BIST) equities from **Public Disclosure Platform (KAP)**'s modern (post-March 2025) infrastructure with zero data loss.

## Quick Start (Graphical Interface)

To select tickers and quarters visually without memorizing CLI flags, double-click **[KAP_Indir.bat](KAP_Indir.bat)** in the project folder or run the following command from your terminal:

```powershell
cd path/to/KAP-Bilanco-Indirici
uv run kap-indir-gui
```

From the graphical interface, you can:
- Search and add individual tickers or select **"Tüm BIST Şirketleri (Sıralı ve Molalı)"** (All BIST Companies — Sequential with Intervals),
- Choose a **Specific Quarter** (e.g., Year `2026` + `Q3`) or the **Last N Quarters**,
- Select a **Rate Limiting** profile to monitor live progress and cooldown countdowns, and **Pause** or **Resume** at any time from where you left off.

## Key Features

- **Official BIST Company Directory (`kap.org.tr/tr/bist-sirketler`):** Matches each company strictly by its primary equity ticker (e.g., `GARAN`) without colliding with subsidiaries (`GARFL`) or debt instrument codes (`TGB`).
- **Rate-Limited Batch Downloading (`--tumu` / `--koruma`):** Downloads tickers **sequentially** rather than concurrently to minimize server load, inserts randomized jitter between requests and tickers, takes automatic cooldown breaks every 25 tickers (20–35 seconds), and automatically halts on `403`/`429` HTTP responses.
- **Resume Support (`--devam`):** Updates `raporlar/_batch_state.json` after each completed ticker so interrupted runs resume cleanly from the last checkpoint.
- **Zero Data Loss & Integrity Verification:**
  - Every downloaded PDF undergoes `%PDF-` header validation and is recorded with its SHA-256 hash in `manifest.json`.
  - **`Tablolar.md`** and **`Tablolar.json`** are generated directly from KAP's XBRL-HTML DOM tables (without OCR or rounding).
  - `Sunum Para Birimi` (Presentation Currency), `Finansal Tablo Niteliği` (Consolidation Type), and balance sheet equilibrium (`TOPLAM VARLIKLAR == TOPLAM KAYNAKLAR` / for banks `VARLIKLAR TOPLAMI == YÜKÜMLÜLÜKLER TOPLAMI`) are automatically verified.

## Command-Line (CLI) Examples

```powershell
# Download a specific quarter only (e.g., 2026 Q3)
uv run kap-indir THYAO FROTO --ceyrek 2026-Q3

# Download 2026-Q3 reports for all BIST companies with rate limiting and intervals
uv run kap-indir --tumu --ceyrek 2026-Q3 --koruma guvenli

# Resume an interrupted batch download from the last checkpoint
uv run kap-indir --devam

# Download the last 4 quarters
uv run kap-indir THYAO KCHOL --son 4

# Download all tickers listed in a text file (one ticker per line)
uv run kap-indir --liste watchlist.txt --ceyrek 2026-Q3

# Preview available quarters on KAP without downloading
uv run kap-indir GARAN --son 4 --preview
```

## Output Directory Structure

```text
raporlar/
├── _batch_state.json            # Batch download resume checkpoint
└── THYAO/
    ├── manifest.json
    └── 2026-Q3/
        ├── THYAO_2026-Q3_Bilanco_Tablolari.pdf
        ├── THYAO_2026-Q3_Dipnotlar.pdf
        ├── THYAO_2026-Q3_Faaliyet_Raporu.pdf
        ├── THYAO_2026-Q3_Tablolar.md
        └── THYAO_2026-Q3_Tablolar.json
```

## Modular Python Usage

The core logic is decoupled from the CLI and GUI and can be imported directly from Python:

```python
from pathlib import Path
from kap_indir.service import download_ticker, parse_quarters_spec

manifest = download_ticker(
    "THYAO",
    quarters=parse_quarters_spec("2026-Q3"),
    output_dir=Path("raporlar"),
)
```

## Disclaimer

This project is developed strictly for individual research and educational purposes. All rights to downloaded financial reports and public disclosure data belong to the respective companies, the Central Securities Depository of Türkiye (MKK), and the Public Disclosure Platform (KAP). This repository does not host any bulk financial data; compliance with platform terms of use and data distribution rules is solely the user's responsibility.

## License

This project is licensed under the **MIT License**. See [LICENSE](LICENSE) for details.
