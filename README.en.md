# KAP İndir — Quarterly Financial Statement & Activity Report Tool

[Türkçe](README.md) | **English**

> [!IMPORTANT]
> **Unofficial Tool:** This project is **not an official tool** and has **no affiliation with** the Public Disclosure Platform (**KAP**), the Central Securities Depository of Türkiye (**MKK**), or Borsa İstanbul (**BIST**). All usage is **solely the user's responsibility**, and neither this tool nor its downloaded outputs are **suitable for commercial use or commercial redistribution**.

`kap-indir` is a Python tool for individual research that downloads and verifies quarterly **Financial Reports (Balance Sheet, Income Statement, Cash Flow, Footnotes)** and **Board of Directors Activity Reports** for Borsa Istanbul (BIST) equities from **Public Disclosure Platform (KAP)**'s modern (post-March 2025) infrastructure.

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

- **BIST Company Directory Matching (`kap.org.tr/tr/bist-sirketler`):** Matches each company strictly by its primary equity ticker (e.g., `GARAN`) without colliding with subsidiaries (`GARFL`) or debt instrument codes (`TGB`).
- **Polite Default Mode, Request Delays & Count Caps (`--koruma`, `--maks-hisse`, `--maks-istek`):**
  - The default profile **`guvenli` (Polite)** runs **sequentially** (never concurrently), inserts `1.0–1.8s` randomized delays between requests and `2.0–4.0s` between tickers, pauses for 20–35s every 25 tickers, and enforces a per-session cap of **50 tickers / 500 HTTP requests**.
  - **`ekstra_nazik`** uses longer delays (`1.6–2.8s` per request), pauses 35–55s every 15 tickers, and caps each run at 100 tickers / 800 requests.
  - **`hizli` (Fast)** triggers an explicit **warning** (`0.5–0.9s` delay) and is strictly capped at **10 tickers / 100 requests** (blocked for `--tumu`).
- **Honest User-Agent & No Protection Bypass:** Sends a transparent `kap-indir/0.1.0` `User-Agent` header without spoofing a browser. Never attempts to solve or bypass CAPTCHAs, WAFs, or rate limits; immediately halts on HTTP `403`, `429`, or `666`.
- **Resume Support (`--devam`):** Updates `raporlar/_batch_state.json` after each completed ticker or session limit so interrupted runs resume cleanly from the last checkpoint.
- **Zero Data Loss & Integrity Verification:**
  - Every downloaded PDF undergoes `%PDF-` header validation and is recorded with its SHA-256 hash in `manifest.json`.
  - **`Tablolar.md`** and **`Tablolar.json`** are generated directly from KAP's XBRL-HTML DOM tables (without OCR or rounding).
  - `Sunum Para Birimi` (Presentation Currency), `Finansal Tablo Niteliği` (Consolidation Type), and balance sheet equilibrium (`TOPLAM VARLIKLAR == TOPLAM KAYNAKLAR` / for banks `VARLIKLAR TOPLAMI == YÜKÜMLÜLÜKLER TOPLAMI`) are automatically verified.

## Command-Line (CLI) Examples

```powershell
# Download a specific quarter using the polite default mode (guvenli)
uv run kap-indir THYAO FROTO --ceyrek 2026-Q3

# Run a rate-limited batch with explicit per-session ticker/request caps (default: max 50 tickers / 500 requests)
uv run kap-indir --tumu --ceyrek 2026-Q3 --koruma guvenli --maks-hisse 25

# Warned fast mode for small ticker sets (strictly capped at 10 tickers / 100 requests)
uv run kap-indir THYAO FROTO --ceyrek 2026-Q3 --koruma hizli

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

## Legal Notice & Disclaimer

- **Unofficial Tool:** This project is **not an official tool** and has no affiliation, endorsement, or partnership with the Public Disclosure Platform (**KAP**), the Central Securities Depository of Türkiye (**MKK**), or Borsa İstanbul (**BIST**).
- **User Responsibility:** Compliance with platform terms of use, request frequency, and downstream usage of downloaded files is **solely the user's responsibility**.
- **Commercial Use & Redistribution:** This tool is developed strictly for individual research and educational purposes and is **not suitable for commercial use or commercial redistribution**. All rights to downloaded reports and public disclosure data belong to the respective companies, MKK, and KAP.
- **Official Automated Access & Commercial Data Needs:** Under MKK terms, high-volume automated data retrieval or commercial integrations must not be performed directly against the website. High-volume or commercial access requires a data distribution agreement with Borsa İstanbul and MKK's official **KAP Data Broadcast Service (REST API — `apiportal.mkk.com.tr` / `kapdestek@mkk.com.tr`)**.
- **Trademarks, Logos & `robots.txt` Note:** No KAP, MKK, or BIST logo, icon, or brand asset is used anywhere in this repository; names are used solely for descriptive identification. Requests to `kap.org.tr/robots.txt` return HTTP `666` from MKK's WAF layer; this tool never attempts to bypass WAF/CAPTCHA protections and stops cleanly on HTTP `403`, `429`, or `666`.
- **Repository Contents:** This Git repository does not host any pre-downloaded financial datasets or PDF files.

## License

This project is licensed under the **MIT License**. See [LICENSE](LICENSE) for details.
