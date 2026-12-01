# KAP İndir — Çeyreklik Bilanço ve Faaliyet Raporu Otomasyonu

**Türkçe** | [English](README.en.md)

`kap-indir`, **Kamuyu Aydınlatma Platformu (KAP)**'nun güncel (Mart 2025 sonrası) altyapısından hisse senetlerinin çeyreklik **Finansal Raporlarını (Bilanço, Gelir Tablosu, Nakit Akış, Dipnotlar)** ve **Yönetim Kurulu Faaliyet Raporlarını** sıfır veri kaybıyla indiren ve doğrulayan Python aracıdır.

## Hızlı Başlangıç (Görsel Seçim Ekranı)

Komut ezberlemeden görsel ekrandan hisse ve çeyrek seçmek için klasördeki **[KAP_Indir.bat](KAP_Indir.bat)** dosyasına çift tıklamanız veya terminalden şu komutu çalıştırmanız yeterlidir:

```powershell
cd path/to/KAP-Bilanco-Indirici
uv run kap-indir-gui
```

Görsel ekrandan:
- Tek tek hisse arayıp ekleyebilir veya **"Tüm BIST Şirketleri (Sıralı ve Molalı)"** seçeneğini işaretleyebilirsiniz,
- **Belirli Çeyrek Seç** (ör. Yıl `2026` + `Q3`) veya **Son N Çeyrek** seçebilirsiniz,
- **İstek Hız Sınırlama (Rate Limiting)** profilini seçip canlı ilerlemeyi ve bekleme geri sayımını takip edebilir, istediğiniz zaman **Duraklat**ıp daha sonra **Kaldığı Yerden Devam Et** diyebilirsiniz.

## Öne Çıkan Özellikler

- **Resmi BIST Şirket Rehberi (`kap.org.tr/tr/bist-sirketler`):** `GARAN` gibi aramalarda yan kuruluşlara (`GARFL`) veya borçlanma kodlarına (`TGB`) takılmadan her şirketi tekil ana hisse koduyla eşleştirir.
- **İstek Hız Sınırlamalı (Rate Limiting) Toplu İndirme (`--tumu` / `--koruma`):** Sunucu yükünü azaltmak amacıyla hisseleri eşzamanlı değil **sıralı** indirir; istekler ve hisseler arasına değişken bekleme süresi (jitter) ekler, her 25 hissede bir otomatik ara verir (20–35 sn) ve `403`/`429` HTTP yanıtlarında işlemi otomatik olarak durdurur.
- **Kaldığı Yerden Devam (`--devam`):** Her hisse bittiğinde `raporlar/_batch_state.json` güncellenir; yarıda kesilse bile aynı yerden devam eder.
- **Sıfır Veri Kaybı ve Bütünlük Doğrulaması:**
  - İndirilen tüm PDF'ler `%PDF-` başlık kontrolünden geçirilir ve SHA-256 hash ile `manifest.json` dosyasına kaydedilir.
  - Doğrudan KAP'ın XBRL-HTML DOM tablolarından (OCR olmadan, yuvarlama yapılmadan) **`Tablolar.md`** ve **`Tablolar.json`** üretilir.
  - `Sunum Para Birimi`, `Finansal Tablo Niteliği` ve bilanço denkliği (`TOPLAM VARLIKLAR == TOPLAM KAYNAKLAR` / bankalarda `VARLIKLAR TOPLAMI == YÜKÜMLÜLÜKLER TOPLAMI`) otomatik doğrulanır.

## Komut Satırı (CLI) Kullanım Örnekleri

```powershell
# Yalnızca belirli bir çeyreği indir (ör. 2026 3. Çeyrek)
uv run kap-indir THYAO FROTO --ceyrek 2026-Q3

# Tüm BIST şirketlerinin 2026-Q3 raporlarını istek hız sınırlamalı (rate limiting) ve aralıklı indir
uv run kap-indir --tumu --ceyrek 2026-Q3 --koruma guvenli

# Yarıda kalan toplu indirmeyi kaldığı yerden devam ettir
uv run kap-indir --devam

# Son 4 çeyreği indir
uv run kap-indir THYAO KCHOL --son 4

# Takip listesindeki tüm hisseleri indir (satır satır hisse kodu içeren dosya)
uv run kap-indir --liste watchlist.txt --ceyrek 2026-Q3

# İndirme yapmadan KAP'ta mevcut çeyrekleri önizle
uv run kap-indir GARAN --son 4 --preview
```

## Çıktı Klasör Yapısı

```text
raporlar/
├── _batch_state.json            # Toplu indirme kaldığı yerden devam kaydı
└── THYAO/
    ├── manifest.json
    └── 2026-Q3/
        ├── THYAO_2026-Q3_Bilanco_Tablolari.pdf
        ├── THYAO_2026-Q3_Dipnotlar.pdf
        ├── THYAO_2026-Q3_Faaliyet_Raporu.pdf
        ├── THYAO_2026-Q3_Tablolar.md
        └── THYAO_2026-Q3_Tablolar.json
```

## Modüler Python Kullanımı

Çekirdek mantık CLI ve GUI'den bağımsızdır ve doğrudan Python'dan içe aktarılabilir:

```python
from pathlib import Path
from kap_indir.service import download_ticker, parse_quarters_spec

manifest = download_ticker(
    "THYAO",
    quarters=parse_quarters_spec("2026-Q3"),
    output_dir=Path("raporlar"),
)
```

## Sorumluluk Reddi (Disclaimer)

Bu proje yalnızca bireysel araştırma ve eğitim amaçlı geliştirilmiştir. İndirilen finansal raporların ve kamuyu aydınlatma verilerinin tüm hakları ilgili şirketlere, Merkezi Kayıt Kuruluşu'na (MKK) ve Kamuyu Aydınlatma Platformu'na (KAP) aittir. Bu depo herhangi bir toplu finansal veri barındırmaz; aracın kullanım koşullarına ve veri sağlama kurallarına uygun şekilde kullanılması tamamen kullanıcının sorumluluğundadır.

## Lisans

Bu proje **MIT Lisansı** ile lisanslanmıştır. Ayrıntılar için [LICENSE](LICENSE) dosyasına bakabilirsiniz.
