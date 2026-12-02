"""KAP Çeyreklik Rapor İndirici — Masaüstü Seçim Ekranı (Tkinter)."""

from __future__ import annotations

import os
import queue
import re
import sys
import threading
import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any

from kap_indir.batch import (
    BATCH_POLICIES,
    BatchState,
    DEFAULT_POLICY_NAME,
    FAST_MODE_MAX_TICKERS,
    get_policy,
    load_batch_state,
    run_batch,
)
from kap_indir.bundle import merge_analysis_package
from kap_indir.models import CompanyInfo, tr_lower, tr_upper
from kap_indir.pdf_trimmer import trim_footnotes_pdf
from kap_indir.registry import BistRegistry


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _default_quarter_for_today(today: date | None = None) -> tuple[int, int]:
    d = today or date.today()
    # Finansal tablolar dönem bitiminden 1-3 ay sonra açıklandığı için en güncel olası çeyrek
    if d.month <= 3:
        return (d.year - 1, 4)
    if d.month <= 6:
        return (d.year, 1)
    if d.month <= 9:
        return (d.year, 2)
    return (d.year, 3)


class KapIndirApp:
    """BIST hisse, çeyrek dönem ve blok korumalı toplu indirme arayüzü."""

    def __init__(
        self,
        root: tk.Tk,
        output_dir: Path = Path("raporlar"),
        cache_dir: Path = Path("cache"),
        registry: BistRegistry | None = None,
        auto_load: bool = True,
    ) -> None:
        self.root = root
        self.output_dir = Path(output_dir)
        self.cache_dir = Path(cache_dir)
        self.registry = registry or BistRegistry(cache_path=self.cache_dir / "bist_companies.json")

        self.all_companies: list[CompanyInfo] = []
        self.filtered_companies: list[CompanyInfo] = []
        self.event_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.stop_event: threading.Event | None = None
        self.worker_thread: threading.Thread | None = None
        self.is_running = False
        self._poll_job: str | None = None

        self.root.title("kap-indir — BIST Finansal Rapor İndirici (Resmi Olmayan Araç)")
        self.root.geometry("980x810")
        self.root.minsize(860, 700)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._init_variables()
        self._build_ui()

        if auto_load:
            self._load_companies_async(force_refresh=False)
        self._refresh_resume_button()
        self._schedule_queue_poll()

    def _init_variables(self) -> None:
        today = date.today()
        def_year, def_q = _default_quarter_for_today(today)

        self.registry_status_var = tk.StringVar(value="Şirket listesi yükleniyor...")
        self.stock_mode_var = tk.StringVar(value="selected")  # selected | all
        self.search_var = tk.StringVar(value="")

        self.quarter_mode_var = tk.StringVar(value="specific")  # specific | last_n | year_range
        self.specific_year_var = tk.StringVar(value=str(def_year))
        self.q_vars: dict[int, tk.BooleanVar] = {
            1: tk.BooleanVar(value=(def_q == 1)),
            2: tk.BooleanVar(value=(def_q == 2)),
            3: tk.BooleanVar(value=(def_q == 3)),
            4: tk.BooleanVar(value=(def_q == 4)),
        }
        self.include_prev_fy_var = tk.BooleanVar(value=False)
        self.last_n_var = tk.StringVar(value="4")
        self.from_year_var = tk.StringVar(value=str(today.year - 1))
        self.to_year_var = tk.StringVar(value=str(today.year))

        self.footnotes_var = tk.BooleanVar(value=True)
        self.markdown_json_var = tk.BooleanVar(value=True)
        self.force_var = tk.BooleanVar(value=False)
        self.trim_footnotes_var = tk.BooleanVar(value=True)
        self.merge_package_var = tk.BooleanVar(value=False)

        self.consolidation_var = tk.StringVar(value="auto")
        self.lang_var = tk.StringVar(value="tr")
        self.policy_label_to_key = {p.label: p.name for p in BATCH_POLICIES.values()}
        self.policy_key_to_label = {p.name: p.label for p in BATCH_POLICIES.values()}
        self.policy_var = tk.StringVar(value=self.policy_key_to_label[DEFAULT_POLICY_NAME])

        self.out_dir_var = tk.StringVar(value=str(self.output_dir.resolve()))
        self.status_var = tk.StringVar(value="Hazır. Hisse ve çeyrek seçip başlatabilirsiniz.")
        self.progress_var = tk.DoubleVar(value=0.0)

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill=tk.BOTH, expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(4, weight=1)

        # Üst Başlık
        header = ttk.Frame(main)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        header.columnconfigure(0, weight=1)

        ttk.Label(
            header,
            text="kap-indir — BIST Bilanço ve Faaliyet Raporu İndirici",
            font=("Segoe UI", 13, "bold"),
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            header,
            text="Resmi araç değildir — KAP / MKK ile bağlantısı yoktur (Bireysel araştırma ve eğitim amaçlı)",
            foreground="#6b7280",
            font=("Segoe UI", 8),
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(1, 0))
        ttk.Label(header, textvariable=self.registry_status_var).grid(
            row=0, column=1, sticky="e", padx=(0, 8)
        )
        self.refresh_btn = ttk.Button(
            header,
            text="Şirket Listesini Yenile",
            command=lambda: self._load_companies_async(force_refresh=True),
        )
        self.refresh_btn.grid(row=0, column=2, sticky="e")

        # 1. Bölüm: Hisse Seçimi
        stock_frame = ttk.LabelFrame(main, text="1. Hisse Seçimi", padding=8)
        stock_frame.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        stock_frame.columnconfigure(0, weight=1)

        mode_row = ttk.Frame(stock_frame)
        mode_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Radiobutton(
            mode_row,
            text="Belirli Hisseler Seç / Yaz",
            variable=self.stock_mode_var,
            value="selected",
            command=self._on_stock_mode_change,
        ).pack(side=tk.LEFT, padx=(0, 18))
        ttk.Radiobutton(
            mode_row,
            text="Tüm BIST Şirketleri (Sıralı ve Molalı)",
            variable=self.stock_mode_var,
            value="all",
            command=self._on_stock_mode_change,
        ).pack(side=tk.LEFT)

        self.picker_container = ttk.Frame(stock_frame)
        self.picker_container.grid(row=1, column=0, sticky="ew")
        self.picker_container.columnconfigure(0, weight=3)
        self.picker_container.columnconfigure(1, weight=0)
        self.picker_container.columnconfigure(2, weight=2)

        # Sol taraf: Arama + Listbox
        left_box = ttk.Frame(self.picker_container)
        left_box.grid(row=0, column=0, sticky="nsew")
        left_box.columnconfigure(0, weight=1)

        search_row = ttk.Frame(left_box)
        search_row.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        search_row.columnconfigure(1, weight=1)
        ttk.Label(search_row, text="Ara:").grid(row=0, column=0, padx=(0, 6))
        self.search_entry = ttk.Entry(search_row, textvariable=self.search_var)
        self.search_entry.grid(row=0, column=1, sticky="ew")
        self.search_var.trace_add("write", lambda *_: self._apply_search_filter())

        list_wrap = ttk.Frame(left_box)
        list_wrap.grid(row=1, column=0, sticky="nsew")
        list_wrap.columnconfigure(0, weight=1)
        self.company_listbox = tk.Listbox(list_wrap, height=6, selectmode=tk.EXTENDED)
        self.company_listbox.grid(row=0, column=0, sticky="nsew")
        self.company_listbox.bind("<Double-Button-1>", lambda _e: self._add_selected_from_listbox())
        lb_scroll = ttk.Scrollbar(list_wrap, orient=tk.VERTICAL, command=self.company_listbox.yview)
        lb_scroll.grid(row=0, column=1, sticky="ns")
        self.company_listbox.configure(yscrollcommand=lb_scroll.set)

        # Orta butonlar
        mid_btns = ttk.Frame(self.picker_container, padding=(8, 22, 8, 0))
        mid_btns.grid(row=0, column=1, sticky="n")
        self.add_btn = ttk.Button(
            mid_btns, text="Ekle ->", width=11, command=self._add_selected_from_listbox
        )
        self.add_btn.pack(pady=(0, 4))
        self.load_file_btn = ttk.Button(
            mid_btns, text="Dosyadan...", width=11, command=self._load_tickers_from_file
        )
        self.load_file_btn.pack(pady=(0, 4))
        self.clear_btn = ttk.Button(
            mid_btns, text="Temizle", width=11, command=self._clear_selected_tickers
        )
        self.clear_btn.pack()

        # Sağ taraf: Seçilen hisseler metin alanı
        right_box = ttk.Frame(self.picker_container)
        right_box.grid(row=0, column=2, sticky="nsew")
        right_box.columnconfigure(0, weight=1)
        ttk.Label(right_box, text="Seçilen Hisseler (virgül/satır ile de yazabilirsiniz):").grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        self.selected_text = tk.Text(right_box, height=6, width=28, wrap=tk.WORD)
        self.selected_text.grid(row=1, column=0, sticky="nsew")
        self.selected_text.insert("1.0", "THYAO, FROTO")

        # 2. Bölüm: Çeyrek / Dönem Seçimi
        quarter_frame = ttk.LabelFrame(main, text="2. Çeyrek / Dönem Seçimi", padding=8)
        quarter_frame.grid(row=2, column=0, sticky="ew", pady=(0, 8))

        today_y = date.today().year
        years = [str(y) for y in range(today_y, 2015, -1)]

        # Satır 1: Belirli Çeyrek Seç
        r1 = ttk.Frame(quarter_frame)
        r1.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Radiobutton(
            r1,
            text="Belirli Çeyrek Seç:",
            variable=self.quarter_mode_var,
            value="specific",
        ).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(r1, text="Yıl:").pack(side=tk.LEFT, padx=(0, 4))
        self.year_combo = ttk.Combobox(
            r1, textvariable=self.specific_year_var, values=years, width=6, state="readonly"
        )
        self.year_combo.pack(side=tk.LEFT, padx=(0, 12))
        for q_num, q_lbl in (
            (1, "Q1 (3 Aylık)"),
            (2, "Q2 (6 Aylık)"),
            (3, "Q3 (9 Aylık)"),
            (4, "Q4 (Yıllık)"),
        ):
            ttk.Checkbutton(r1, text=q_lbl, variable=self.q_vars[q_num]).pack(
                side=tk.LEFT, padx=(0, 10)
            )

        r1b = ttk.Frame(quarter_frame)
        r1b.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        ttk.Checkbutton(
            r1b,
            text="+ Önceki Yıl Yıllık (FY - LTM için)",
            variable=self.include_prev_fy_var,
        ).pack(side=tk.LEFT, padx=(24, 0))

        # Satır 2: Son N Çeyrek
        r2 = ttk.Frame(quarter_frame)
        r2.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        ttk.Radiobutton(
            r2,
            text="Son N Çeyrek:",
            variable=self.quarter_mode_var,
            value="last_n",
        ).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Spinbox(r2, from_=1, to=24, textvariable=self.last_n_var, width=5).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Label(r2, text="(1 = Sadece en son açıklanan çeyrek)").pack(side=tk.LEFT)

        # Satır 3: Yıl Aralığı
        r3 = ttk.Frame(quarter_frame)
        r3.grid(row=3, column=0, sticky="ew")
        ttk.Radiobutton(
            r3,
            text="Yıl Aralığı:",
            variable=self.quarter_mode_var,
            value="year_range",
        ).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Spinbox(r3, from_=2016, to=today_y, textvariable=self.from_year_var, width=6).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Label(r3, text="-").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Spinbox(r3, from_=2016, to=today_y, textvariable=self.to_year_var, width=6).pack(
            side=tk.LEFT
        )

        # 3. Bölüm: Dosya, Çıktı ve İstek Hız Sınırlama Ayarları
        opts_frame = ttk.LabelFrame(main, text="3. Dosya ve İstek Hız Sınırlama Ayarları", padding=8)
        opts_frame.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        opts_frame.columnconfigure(1, weight=1)

        check_row = ttk.Frame(opts_frame)
        check_row.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        ttk.Checkbutton(check_row, text="Dipnot PDF'leri", variable=self.footnotes_var).pack(
            side=tk.LEFT, padx=(0, 14)
        )
        ttk.Checkbutton(
            check_row,
            text="Doğrulanmış Markdown & JSON Tablolar",
            variable=self.markdown_json_var,
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(
            check_row,
            text="Önbelleği Yoksay (Yeniden İndir)",
            variable=self.force_var,
        ).pack(side=tk.LEFT)

        check_row2 = ttk.Frame(opts_frame)
        check_row2.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        ttk.Checkbutton(
            check_row2,
            text="Dipnot PDF Kırp (Özet)",
            variable=self.trim_footnotes_var,
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(
            check_row2,
            text="Birleşik Analiz Paketi (Analiz_Paketi.md)",
            variable=self.merge_package_var,
        ).pack(side=tk.LEFT)

        combo_row = ttk.Frame(opts_frame)
        combo_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        ttk.Label(combo_row, text="Tip:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Combobox(
            combo_row,
            textvariable=self.consolidation_var,
            values=["auto", "konsolide", "solo", "hepsi"],
            width=10,
            state="readonly",
        ).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(combo_row, text="Dil:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Combobox(
            combo_row,
            textvariable=self.lang_var,
            values=["tr", "en", "all"],
            width=6,
            state="readonly",
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(combo_row, text="Hız Sınırı Profili:").pack(side=tk.LEFT, padx=(0, 4))
        self.policy_combo = ttk.Combobox(
            combo_row,
            textvariable=self.policy_var,
            values=list(self.policy_label_to_key.keys()),
            width=46,
            state="readonly",
        )
        self.policy_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.policy_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_policy_change())

        self.policy_info_label = ttk.Label(opts_frame, text="", wraplength=880)
        self.policy_info_label.grid(row=3, column=0, columnspan=3, sticky="w", pady=(0, 6))
        self._on_policy_change()

        dir_row = ttk.Frame(opts_frame)
        dir_row.grid(row=4, column=0, columnspan=3, sticky="ew")
        dir_row.columnconfigure(1, weight=1)
        ttk.Label(dir_row, text="Kayıt Klasörü:").grid(row=0, column=0, padx=(0, 6))
        ttk.Entry(dir_row, textvariable=self.out_dir_var).grid(row=0, column=1, sticky="ew", padx=(0, 6))
        ttk.Button(dir_row, text="Klasör Seç...", command=self._browse_output_dir).grid(
            row=0, column=2, padx=(0, 4)
        )
        ttk.Button(dir_row, text="Klasörü Aç", command=self._open_output_dir).grid(row=0, column=3)

        # 4. Bölüm: Çalıştırma, İlerleme ve Günlük
        run_frame = ttk.LabelFrame(main, text="4. İşlem ve Canlı Durum", padding=8)
        run_frame.grid(row=4, column=0, sticky="nsew")
        run_frame.columnconfigure(0, weight=1)
        run_frame.rowconfigure(2, weight=1)

        btn_row = ttk.Frame(run_frame)
        btn_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self.start_btn = ttk.Button(
            btn_row, text="İndirmeyi Başlat", command=self._start_new_batch
        )
        self.start_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.stop_btn = ttk.Button(
            btn_row, text="Duraklat / Durdur", command=self._stop_batch, state=tk.DISABLED
        )
        self.stop_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.resume_btn = ttk.Button(
            btn_row, text="Kaldığı Yerden Devam Et", command=self._resume_batch, state=tk.DISABLED
        )
        self.resume_btn.pack(side=tk.LEFT)

        ttk.Button(
            btn_row,
            text="Dipnot PDF Kırp...",
            command=self._trim_local_footnote_pdf,
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            btn_row,
            text="Tablolar.md Birleştir...",
            command=self._merge_local_markdowns,
        ).pack(side=tk.RIGHT, padx=(6, 0))

        prog_row = ttk.Frame(run_frame)
        prog_row.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        prog_row.columnconfigure(0, weight=1)
        self.progressbar = ttk.Progressbar(
            prog_row, orient=tk.HORIZONTAL, mode="determinate", variable=self.progress_var
        )
        self.progressbar.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        ttk.Label(prog_row, textvariable=self.status_var).grid(row=1, column=0, sticky="w")

        self.log_box = scrolledtext.ScrolledText(run_frame, height=10, state=tk.DISABLED, wrap=tk.WORD)
        self.log_box.grid(row=2, column=0, sticky="nsew")
        self.log_box.tag_configure("info", foreground="#1f2937")
        self.log_box.tag_configure("ok", foreground="#15803d")
        self.log_box.tag_configure("warn", foreground="#b45309")
        self.log_box.tag_configure("error", foreground="#b91c1c")

    def _load_companies_async(self, force_refresh: bool) -> None:
        self.registry_status_var.set("KAP şirket listesi güncelleniyor...")
        self.refresh_btn.configure(state=tk.DISABLED)

        def _worker() -> None:
            try:
                companies = self.registry.list_unique_companies(force_refresh=force_refresh)
                self.event_queue.put(("registry_loaded", companies))
            except Exception as exc:
                self.event_queue.put(("registry_error", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_search_filter(self) -> None:
        query = tr_lower(self.search_var.get().strip())
        if not query:
            self.filtered_companies = list(self.all_companies)
        else:
            self.filtered_companies = [
                c
                for c in self.all_companies
                if query in tr_lower(c.stock_code) or query in tr_lower(c.title)
            ]

        self.company_listbox.delete(0, tk.END)
        for c in self.filtered_companies:
            self.company_listbox.insert(tk.END, f"{c.stock_code} — {c.title}")

    def _on_policy_change(self) -> None:
        policy_key = self.policy_label_to_key.get(self.policy_var.get(), DEFAULT_POLICY_NAME)
        policy = get_policy(policy_key)
        if policy.is_fast:
            self.policy_info_label.configure(
                text=policy.warning,
                foreground="#b91c1c",
            )
        else:
            self.policy_info_label.configure(
                text=(
                    f"Nazik mod aktif: istekler arası {policy.request_delay[0]:.1f}-{policy.request_delay[1]:.1f} sn, "
                    f"hisseler arası {policy.ticker_delay[0]:.1f}-{policy.ticker_delay[1]:.1f} sn bekleme; "
                    f"oturum sınırı: maks. {policy.max_tickers_per_run} hisse / {policy.max_requests} istek."
                ),
                foreground="#374151",
            )

    def _on_stock_mode_change(self) -> None:
        is_all = self.stock_mode_var.get() == "all"
        state = tk.DISABLED if is_all else tk.NORMAL
        for widget in (
            self.search_entry,
            self.company_listbox,
            self.add_btn,
            self.load_file_btn,
            self.clear_btn,
            self.selected_text,
        ):
            widget.configure(state=state)
        if is_all:
            policy_key = self.policy_label_to_key.get(self.policy_var.get(), DEFAULT_POLICY_NAME)
            if get_policy(policy_key).is_fast:
                self.policy_var.set(self.policy_key_to_label[DEFAULT_POLICY_NAME])
            self._on_policy_change()

    def _add_selected_from_listbox(self) -> None:
        indices = self.company_listbox.curselection()
        if not indices:
            return
        existing = self.parse_selected_tickers()
        existing_set = set(existing)
        for idx in indices:
            if idx < len(self.filtered_companies):
                code = self.filtered_companies[idx].stock_code
                if code not in existing_set:
                    existing.append(code)
                    existing_set.add(code)
        self.selected_text.delete("1.0", tk.END)
        self.selected_text.insert("1.0", ", ".join(existing))

    def _load_tickers_from_file(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Hisse Listesi Seç (.txt)",
            filetypes=[("Metin Dosyaları", "*.txt"), ("Tüm Dosyalar", "*.*")],
        )
        if not file_path:
            return
        raw = Path(file_path).read_text(encoding="utf-8")
        tokens: list[str] = []
        for line in raw.splitlines():
            clean = line.split("#", 1)[0].strip()
            if clean:
                for tok in re.split(r"[\s,;]+", clean):
                    if tok:
                        tokens.append(tr_upper(tok))
        unique = list(dict.fromkeys(tokens))
        self.selected_text.delete("1.0", tk.END)
        self.selected_text.insert("1.0", ", ".join(unique))

    def _clear_selected_tickers(self) -> None:
        self.selected_text.delete("1.0", tk.END)

    def parse_selected_tickers(self) -> list[str]:
        raw = self.selected_text.get("1.0", tk.END)
        tokens = [
            tr_upper(tok.strip())
            for tok in re.split(r"[\s,;]+", raw)
            if tok.strip()
        ]
        return list(dict.fromkeys(tokens))

    def build_quarter_options(self) -> tuple[list[tuple[int, int]] | None, int | None, int | None, int | None]:
        """Seçili dönem moduna göre (quarters, last_n, from_year, to_year) döndürür."""
        mode = self.quarter_mode_var.get()
        if mode == "specific":
            year = int(self.specific_year_var.get())
            periods = [p for p, var in self.q_vars.items() if var.get()]
            if not periods:
                raise ValueError("En az bir çeyrek kutucuğu (Q1-Q4) seçmelisiniz.")
            quarter_set = {(year, p) for p in periods}
            if self.include_prev_fy_var.get():
                quarter_set.add((year - 1, 4))
            quarters = sorted(quarter_set, reverse=True)
            return quarters, None, None, None

        if mode == "last_n":
            n = int(self.last_n_var.get())
            if n < 1:
                raise ValueError("Son çeyrek sayısı en az 1 olmalıdır.")
            return None, n, None, None

        y1 = int(self.from_year_var.get())
        y2 = int(self.to_year_var.get())
        return None, None, min(y1, y2), max(y1, y2)

    def _browse_output_dir(self) -> None:
        chosen = filedialog.askdirectory(title="Raporların Kaydedileceği Klasör")
        if chosen:
            self.out_dir_var.set(chosen)
            self._refresh_resume_button()

    def _open_output_dir(self) -> None:
        out_path = Path(self.out_dir_var.get().strip() or "raporlar")
        out_path.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(out_path))  # type: ignore[attr-defined]

    def _refresh_resume_button(self) -> None:
        out_path = Path(self.out_dir_var.get().strip() or "raporlar")
        state = load_batch_state(out_path)
        if (
            not self.is_running
            and state is not None
            and state.status in {"paused", "halted_rate_limit", "running"}
            and state.remaining_tickers
        ):
            self.resume_btn.configure(
                state=tk.NORMAL,
                text=f"Devam Et ({len(state.remaining_tickers)} kaldı)",
            )
        else:
            self.resume_btn.configure(state=tk.DISABLED, text="Kaldığı Yerden Devam Et")

    def _append_log(self, message: str, tag: str = "info") -> None:
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.insert(tk.END, message + "\n", tag)
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _set_running_ui(self, running: bool) -> None:
        self.is_running = running
        self.start_btn.configure(state=tk.DISABLED if running else tk.NORMAL)
        self.stop_btn.configure(state=tk.NORMAL if running else tk.DISABLED)
        if running:
            self.resume_btn.configure(state=tk.DISABLED)
        else:
            self._refresh_resume_button()

    def _start_new_batch(self) -> None:
        if self.is_running:
            return
        try:
            quarters, last_n, from_y, to_y = self.build_quarter_options()
        except ValueError as exc:
            messagebox.showwarning("Eksik Seçim", str(exc))
            return

        policy_key = self.policy_label_to_key.get(self.policy_var.get(), DEFAULT_POLICY_NAME)
        policy = get_policy(policy_key)

        if self.stock_mode_var.get() == "all":
            if policy.is_fast:
                messagebox.showwarning(
                    "Hızlı Mod Sınırı",
                    f"Hızlı mod en fazla {FAST_MODE_MAX_TICKERS} hisse için kullanılabilir ve tüm BIST "
                    "taramasında kapalıdır. Lütfen 'Nazik / Varsayılan' veya 'Ekstra Nazik' profilini seçin.",
                )
                return
            if not self.all_companies:
                try:
                    self.all_companies = self.registry.list_unique_companies()
                except Exception as exc:
                    messagebox.showerror("Hata", f"Şirket listesi yüklenemedi: {exc}")
                    return
            tickers = [c.stock_code for c in self.all_companies]
            if not messagebox.askyesno(
                "Tüm BIST Şirketleri",
                f"Toplam {len(tickers)} BIST şirketi nazik hız sınırı, molalar ve oturum üst sınırı "
                f"(maks. {policy.max_tickers_per_run} hisse / {policy.max_requests} istek) ile "
                "sırayla taranacak. Başlatılsın mı?",
            ):
                return
        else:
            tickers = self.parse_selected_tickers()
            if not tickers:
                messagebox.showwarning("Eksik Seçim", "Lütfen en az bir hisse seçin veya yazın.")
                return
            if policy.is_fast:
                if len(tickers) > FAST_MODE_MAX_TICKERS:
                    messagebox.showwarning(
                        "Hızlı Mod Sınırı",
                        f"Hızlı mod en fazla {FAST_MODE_MAX_TICKERS} hisse için kullanılabilir. "
                        "Lütfen 'Nazik / Varsayılan' veya 'Ekstra Nazik' profilini seçin.",
                    )
                    return
                if not messagebox.askyesno(
                    "Hızlı Mod Uyarısı",
                    f"{policy.warning}\n\nYine de hızlı modda devam etmek istiyor musunuz?",
                ):
                    return

        out_path = Path(self.out_dir_var.get().strip() or "raporlar")

        self._launch_worker(
            tickers=tickers,
            output_dir=out_path,
            policy_name=policy.name,
            quarters=quarters,
            last_n=last_n,
            from_year=from_y,
            to_year=to_y,
            resume_state=None,
        )

    def _resume_batch(self) -> None:
        if self.is_running:
            return
        out_path = Path(self.out_dir_var.get().strip() or "raporlar")
        state = load_batch_state(out_path)
        if state is None or not state.remaining_tickers:
            messagebox.showinfo("Bilgi", "Devam edilecek yarım kalmış bir işlem bulunamadı.")
            self._refresh_resume_button()
            return

        self._launch_worker(
            tickers=None,
            output_dir=out_path,
            policy_name=state.policy_name,
            quarters=None,
            last_n=None,
            from_year=None,
            to_year=None,
            resume_state=state,
        )

    def _launch_worker(
        self,
        tickers: list[str] | None,
        output_dir: Path,
        policy_name: str,
        quarters: list[tuple[int, int]] | None,
        last_n: int | None,
        from_year: int | None,
        to_year: int | None,
        resume_state: BatchState | None,
    ) -> None:
        self.stop_event = threading.Event()
        self._set_running_ui(True)
        self.progress_var.set(0)
        self._append_log("--------------------------------------------------", "info")

        include_fn = self.footnotes_var.get()
        export_md_json = self.markdown_json_var.get()
        trim_fn = self.trim_footnotes_var.get()
        merge_pkg = self.merge_package_var.get()
        cons = self.consolidation_var.get()
        lang = self.lang_var.get()
        force = self.force_var.get()

        def _on_event(event: str, payload: dict[str, Any]) -> None:
            self.event_queue.put(("batch_event", (event, payload)))

        def _worker() -> None:
            try:
                result = run_batch(
                    tickers=tickers,
                    output_dir=output_dir,
                    cache_dir=self.cache_dir,
                    policy_name=policy_name,
                    quarters=quarters,
                    last_n=last_n,
                    from_year=from_year,
                    to_year=to_year,
                    include_footnotes=include_fn,
                    export_markdown=export_md_json,
                    export_json=export_md_json,
                    trim_footnotes=trim_fn,
                    merge_package=merge_pkg,
                    consolidation=cons,  # type: ignore[arg-type]
                    lang=lang,  # type: ignore[arg-type]
                    force=force,
                    resume_state=resume_state,
                    stop_event=self.stop_event,
                    on_event=_on_event,
                    registry=self.registry,
                )
                self.event_queue.put(("worker_finished", result))
            except Exception as exc:
                self.event_queue.put(("worker_crashed", str(exc)))

        self.worker_thread = threading.Thread(target=_worker, daemon=True)
        self.worker_thread.start()

    def _stop_batch(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()
            self.status_var.set("Durduruluyor (mevcut dosya güvenli şekilde tamamlanıyor)...")
            self._append_log("Duraklatma istendi — mevcut hisse tamamlanıp kaydediliyor...", "warn")
            self.stop_btn.configure(state=tk.DISABLED)

    def _schedule_queue_poll(self) -> None:
        self._process_queue()
        self._poll_job = self.root.after(100, self._schedule_queue_poll)

    def _process_queue(self) -> None:
        while True:
            try:
                kind, data = self.event_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "registry_loaded":
                self.all_companies = data
                self.registry_status_var.set(f"{len(self.all_companies)} BIST şirketi hazır")
                self.refresh_btn.configure(state=tk.NORMAL)
                self._apply_search_filter()
            elif kind == "registry_error":
                self.registry_status_var.set("Şirket listesi yüklenemedi")
                self.refresh_btn.configure(state=tk.NORMAL)
                self._append_log(f"Şirket listesi hatası: {data}", "error")
            elif kind == "batch_event":
                ev, payload = data
                self._handle_batch_event(ev, payload)
            elif kind == "worker_finished":
                self._set_running_ui(False)
                res = data
                if res.stopped_reason == "completed":
                    self.status_var.set(
                        f"Tamamlandı: {len(res.state.completed_tickers)}/{len(res.state.tickers)} "
                        f"(Hata: {len(res.state.failed_tickers)})"
                    )
                elif res.stopped_reason == "halted_rate_limit":
                    self.status_var.set(
                        "KAP hız sınırı nedeniyle güvenli durduruldu — daha sonra 'Devam Et' ile sürdürebilirsiniz."
                    )
                elif res.stopped_reason in {"paused_ticker_limit", "paused_request_limit"}:
                    self.status_var.set(
                        f"Oturum sınırı doldu ({len(res.state.completed_tickers)}/{len(res.state.tickers)}) "
                        "— kalanlar için 'Devam Et' kullanabilirsiniz."
                    )
                else:
                    self.status_var.set(
                        f"Duraklatıldı: {len(res.state.completed_tickers)}/{len(res.state.tickers)} tamamlandı."
                    )
            elif kind == "worker_crashed":
                self._set_running_ui(False)
                self.status_var.set("Beklenmeyen hata nedeniyle durdu.")
                self._append_log(f"Kritik hata: {data}", "error")

    def _handle_batch_event(self, ev: str, p: dict[str, Any]) -> None:
        if ev == "batch_start":
            total = p["total"]
            done = p["already_completed"]
            self.progressbar.configure(maximum=max(1, total))
            self.progress_var.set(done)
            msg = (
                f"Kaldığı yerden devam ediliyor ({done}/{total}) | Koruma: {p['policy']}"
                if p["resumed"]
                else f"Toplu indirme başladı: {total} hisse | Koruma: {p['policy']}"
            )
            self._append_log(msg, "info")
        elif ev == "fast_mode_warning":
            self._append_log(f"[UYARI] {p['warning']}", "warn")
        elif ev == "session_limit_reached":
            limit_kind = "hisse" if p.get("limit_type") == "tickers" else "istek"
            self._append_log(
                f"[SINIR] Oturum {limit_kind} sınırı ({p['limit']}) doldu "
                f"({p['completed']}/{p['total']}). Kalanlar için 'Devam Et' kullanabilirsiniz.",
                "warn",
            )
        elif ev == "ticker_start":
            self.status_var.set(f"[{p['index']}/{p['total']}] {p['ticker']} sorgulanıyor...")
        elif ev == "quarter_start":
            self.status_var.set(f"İndiriliyor: {p['ticker']} {p['quarter']}")
        elif ev == "quarter_done":
            rep = p["report"]
            integ = "OK" if (rep.integrity and rep.integrity.balance_sheet_matches) else "KONTROL"
            self._append_log(
                f"  + {p['ticker']} {rep.quarter_key}: {rep.status} ({len(rep.files)} dosya, Bütünlük: {integ})",
                "ok" if integ == "OK" else "warn",
            )
        elif ev == "quarter_skipped":
            self._append_log(f"  = {p['ticker']} {p['quarter']}: Önbellekten atlandı", "info")
        elif ev == "footnote_trimmed":
            self._append_log(
                f"  * {p['ticker']} {p['quarter']} dipnot özeti: {p['total_pages']} -> {p['kept_pages']} sayfa",
                "info",
            )
        elif ev == "analysis_package_created":
            self._append_log(
                f"  + {p['ticker']} Analiz Paketi: {p['path']}",
                "ok",
            )
        elif ev == "ticker_done":
            self.progress_var.set(p["completed"])
            missing = p.get("missing_quarters") or []
            if missing and not p.get("downloaded_quarters") and not p.get("skipped_quarters"):
                self._append_log(
                    f"  - {p['ticker']}: İstenen dönem KAP'ta yok ({', '.join(missing)})", "warn"
                )
        elif ev == "cooldown_tick":
            self.status_var.set(
                f"{p['reason']} — {p['remaining_seconds']} sn bekleniyor..."
            )
        elif ev == "cooldown_start":
            self._append_log(f"[MOLA] {p['reason']} ({p['total_seconds']} sn)", "warn")
        elif ev == "cooldown_end":
            if not p.get("cancelled"):
                self._append_log("[MOLA] Bekleme tamamlandı, devam ediliyor.", "info")
        elif ev == "rate_limit_warning":
            self._append_log(
                f"[UYARI] {p['ticker']} HTTP {p['status_code']} ({p['consecutive_blocks']}/{p['max_consecutive_blocks']})",
                "warn",
            )
        elif ev == "circuit_breaker_triggered":
            self._append_log(
                f"[KORUMA] Ardışık {p['consecutive_blocks']} KAP engeli nedeniyle durduruldu. "
                "Bir süre sonra 'Devam Et' butonuna basabilirsiniz.",
                "error",
            )
        elif ev == "ticker_error":
            self._append_log(f"[HATA] {p['ticker']}: {p['error']}", "error")
        elif ev == "batch_completed":
            self._append_log(
                f"BİTTİ: {p['completed']}/{p['total']} hisse işlendi (Başarısız: {p['failed']}).",
                "ok",
            )

    def _trim_local_footnote_pdf(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Kırpılacak Dipnotlar PDF Dosyasını Seç",
            filetypes=[("PDF Dosyaları", "*.pdf"), ("Tüm Dosyalar", "*.*")],
        )
        if not chosen:
            return
        try:
            res = trim_footnotes_pdf(Path(chosen))
            msg = (
                f"[DİPNOT ÖZET] {res.source_path.name}: "
                f"{res.total_pages} -> {len(res.kept_pages)} sayfa -> {res.output_path}"
            )
            self._append_log(msg, "ok")
            self.status_var.set(f"Dipnot PDF kırpıldı: {res.output_path.name}")
        except Exception as exc:
            self._append_log(f"[DİPNOT ÖZET HATA] {exc}", "error")
            messagebox.showerror("Kırpma Hatası", str(exc))

    def _merge_local_markdowns(self) -> None:
        files = filedialog.askopenfilenames(
            title="Birleştirilecek Tablolar.md Dosyalarını Seç",
            filetypes=[
                ("Tablo Markdown", "*_Tablolar.md"),
                ("Markdown Dosyaları", "*.md"),
                ("Tüm Dosyalar", "*.*"),
            ],
        )
        if not files:
            return
        if len(files) < 2:
            messagebox.showwarning(
                "Eksik Seçim", "Birleştirme için en az 2 Markdown dosyası seçmelisiniz."
            )
            return

        md_paths = [Path(f) for f in files]
        out_file = filedialog.asksaveasfilename(
            title="Birleşik Analiz Paketi Kaydet",
            defaultextension=".md",
            initialdir=str(md_paths[0].parent),
            initialfile="Analiz_Paketi.md",
            filetypes=[("Markdown Dosyaları", "*.md"), ("Tüm Dosyalar", "*.*")],
        )
        if not out_file:
            return

        try:
            pkg_path = merge_analysis_package(md_paths=md_paths, output_path=Path(out_file))
            self._append_log(
                f"[ANALİZ PAKETİ] {len(md_paths)} dönem birleştirildi -> {pkg_path}", "ok"
            )
            self.status_var.set(f"Analiz paketi oluşturuldu: {pkg_path.name}")
        except Exception as exc:
            self._append_log(f"[ANALİZ PAKETİ HATA] {exc}", "error")
            messagebox.showerror("Birleştirme Hatası", str(exc))

    def _on_close(self) -> None:
        if self.is_running:
            if not messagebox.askyesno(
                "Çıkış Onayı",
                "İndirme devam ediyor. Güvenli şekilde duraklatıp çıkmak istiyor musunuz?",
            ):
                return
            self._stop_batch()
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except Exception:
                pass
        self.root.destroy()


def main() -> int:
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    KapIndirApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
