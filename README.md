# KAP İndir — Çeyreklik Bilanço ve Faaliyet Raporu Aracı

**Türkçe** | [English](README.en.md)

> [!IMPORTANT]
> **Resmi Araç Değildir:** Bu proje **resmi bir araç değildir** ve Kamuyu Aydınlatma Platformu (**KAP**), Merkezi Kayıt Kuruluşu A.Ş. (**MKK**) veya Borsa İstanbul A.Ş. (**BIST**) ile hiçbir bağlantısı yoktur. Kullanım sorumluluğu tamamen **kullanıcıya aittir**; bu araç ve indirilen çıktılar **ticari kullanım ve ticari yeniden dağıtım için uygun değildir**.

`kap-indir`, **Kamuyu Aydınlatma Platformu (KAP)**'nun güncel (Mart 2025 sonrası) altyapısından hisse senetlerinin çeyreklik **Finansal Raporlarını (Bilanço, Gelir Tablosu, Nakit Akış, Dipnotlar)** ve **Yönetim Kurulu Faaliyet Raporlarını** bireysel araştırma amacıyla indiren ve doğrulayan Python aracıdır.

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

- **BIST Şirket Listesi Eşleştirme (`kap.org.tr/tr/bist-sirketler`):** `GARAN` gibi aramalarda yan kuruluşlara (`GARFL`) veya borçlanma kodlarına (`TGB`) takılmadan her şirketi tekil ana hisse koduyla eşleştirir.
- **Nazik Varsayılan Mod, İstek Arası Bekleme ve Sayı Sınırları (`--koruma`, `--maks-hisse`, `--maks-istek`):**
  - Varsayılan profil **`guvenli` (Nazik)** olarak çalışır: hisseleri eşzamanlı değil **sıralı** indirir, istekler arası `1.0–1.8 sn`, hisseler arası `2.0–4.0 sn` rastgele bekleme ekler, her 25 hissede bir 20–35 sn mola verir ve oturum başına **en fazla 50 hisse / 500 HTTP isteği** ile sınırlandırılır.
  - **`ekstra_nazik`** profili daha uzun beklemeler (`1.6–2.8 sn` istek arası) ve her 15 hissede bir 35–55 sn mola ile oturum başına en fazla 100 hisse / 800 istek işler.
  - **`hizli`** profili yalnızca **uyarı** ile açılır (`0.5–0.9 sn` bekleme) ve en fazla **10 hisse / 100 istek** ile sınırlandırılmıştır (`--tumu` ile kullanılamaz).
- **Şeffaf Kimlik (Honest User-Agent) ve Koruma Aşmama:** İsteklerde tarayıcı taklidi yapmayan açık `kap-indir/0.1.0` `User-Agent` başlığı kullanılır. Hiçbir CAPTCHA, WAF veya erişim koruması aşılmaya çalışılmaz; HTTP `403`, `429` veya `666` yanıtında işlem kendiliğinden durdurulur.
- **Kaldığı Yerden Devam (`--devam`):** Her hisse bittiğinde veya oturum sınırı dolduğunda `raporlar/_batch_state.json` güncellenir; yarıda kesilse bile aynı yerden devam eder.
- **Sıfır Veri Kaybı ve Bütünlük Doğrulaması:**
  - İndirilen tüm PDF'ler `%PDF-` başlık kontrolünden geçirilir ve SHA-256 hash ile `manifest.json` dosyasına kaydedilir.
  - Doğrudan KAP'ın XBRL-HTML DOM tablolarından (OCR olmadan, yuvarlama yapılmadan) **`Tablolar.md`** ve **`Tablolar.json`** üretilir.
  - `Sunum Para Birimi`, `Finansal Tablo Niteliği` ve bilanço denkliği (`TOPLAM VARLIKLAR == TOPLAM KAYNAKLAR` / bankalarda `VARLIKLAR TOPLAMI == YÜKÜMLÜLÜKLER TOPLAMI`) otomatik doğrulanır.

## Komut Satırı (CLI) Kullanım Örnekleri

```powershell
# Belirli hisselerin 2026-Q3 raporlarını varsayılan nazik modda (guvenli) indir
uv run kap-indir THYAO FROTO --ceyrek 2026-Q3

# Toplu indirmeyi nazik hız sınırı ve oturum üst sınırıyla çalıştır (varsayılan: maks. 50 hisse / 500 istek)
uv run kap-indir --tumu --ceyrek 2026-Q3 --koruma guvenli --maks-hisse 25

# Az sayıda hisse için uyarılı hızlı mod (en fazla 10 hisse / 100 istek)
uv run kap-indir THYAO FROTO --ceyrek 2026-Q3 --koruma hizli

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

## Yasal Uyarı ve Sorumluluk Reddi (Disclaimer)

- **Resmi Araç Değildir:** Bu proje **resmi bir araç değildir**; Kamuyu Aydınlatma Platformu (**KAP**), Merkezi Kayıt Kuruluşu A.Ş. (**MKK**) veya Borsa İstanbul A.Ş. (**BIST**) ile herhangi bir kurumsal bağlantısı, onayı veya ortaklığı yoktur.
- **Kullanıcı Sorumluluğu:** Aracın çalıştırılmasından, sorgu sıklığından ve indirilen verilerin kullanımından doğabilecek her türlü hukuki ve teknik sorumluluk tamamen **kullanıcıya aittir**.
- **Ticari Kullanım ve Yeniden Dağıtım:** Bu araç yalnızca bireysel araştırma ve eğitim amaçlıdır; **ticari kullanım ve ticari yeniden dağıtım için uygun değildir**. İndirilen finansal raporların ve kamuyu aydınlatma verilerinin tüm hakları ilgili şirketlere, MKK'ya ve KAP'a aittir.
- **Resmi Otomatik Erişim ve Ticari Veri İhtiyaçları:** MKK kullanım şartları uyarınca yüksek yoğunluklu otomatik veri talepleri veya ticari entegrasyonlar doğrudan web sitesi üzerinden yapılmamalıdır. Yüksek hacimli veya ticari erişim için Borsa İstanbul A.Ş. ile veri dağıtım sözleşmesi imzalanması ve MKK'nın resmi **KAP Veri Yayın Servisi (REST API — `apiportal.mkk.com.tr` / `kapdestek@mkk.com.tr`)** kullanılması gerekmektedir.
- **Marka, Logo ve `robots.txt` Notu:** Bu depoda KAP, MKK veya BIST'e ait hiçbir logo, ikon veya marka görseli kullanılmamaktadır; isimler yalnızca açıklayıcı (tanımlayıcı) amaçla geçmektedir. `kap.org.tr/robots.txt` isteği MKK WAF katmanı tarafından HTTP `666` yanıtıyla karşılanmaktadır; araç hiçbir WAF/CAPTCHA korumasını aşmaya çalışmaz ve `403`/`429`/`666` yanıtlarında işlemi durdurur.
- **Depo İçeriği:** Bu Git deposunda önceden indirilmiş herhangi bir finansal veri veya PDF dosyası barındırılmamaktadır.

## Lisans

Bu proje **MIT Lisansı** ile lisanslanmıştır. Ayrıntılar için [LICENSE](LICENSE) dosyasına bakabilirsiniz.
