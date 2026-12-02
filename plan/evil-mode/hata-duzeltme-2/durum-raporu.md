# Durum Raporu — Evil Mode Hata Düzeltme Planı 2

> Her faz sonunda güncellenir. Yeni faza geçmeden kullanıcı onayı alınır.

## Genel İlerleme

| Faz | Konu | Durum |
|---|---|---|
| FIX-1 | "Devam et" zinciri sağlamlığı (Bug #1) | ✅ TAMAM (12.11.2026) |
| FIX-2 | Yarım proje koruması (Bug #2) | ✅ TAMAM (12.11.2026) |
| FIX-3 | GELİŞTİRMEYE DEVAM ET kurtarma (Bug #3) | ✅ TAMAM (12.11.2026) |
| FIX-4 | S5 kimlik sızıntısı (Bug #4) | ✅ TAMAM (12.11.2026) |
| FIX-5 | Bulunabilirlik + tam regresyon (Bug #5) | ✅ TAMAM (12.11.2026) |

**HATA DÜZELTME PLANI 2 TAMAMLANDI — 5/5 bug giderildi.**

---

## DAVRANIŞ DEĞİŞİKLİĞİ (13.11.2026) — "BAŞLAT her zaman yeni proje başlatır"

**Kullanıcı kararı:** Yarım/bitmemiş proje olsa bile BAŞLAT'a basınca yeni fikir
bulunsun ve yeni projeye geçilsin (sessiz geçiş).

### Yapılanlar
1. `evilStart`'aki iki engel kaldırıldı (geliştirme sürüyor + yarım proje var)
   → yerine **ARAYA GİRDİ** notu + iz satırı (onay/uyarı yok).
2. `evilLaunchProject`'teki teslim engeli kaldırıldı (yeni proje klasör değiştirebilir).
3. `asamalari_uret`'teki çift koruma kaldırıldı.
4. Kesilen projenin `00-durum.md`'sine: "ARAYA GİRDİ — yeni proje başlatıldı (tarih);
   GELİŞTİRMEYE DEVAM ET ile sürdürülebilir" (plan kayıtlı kalır).
5. Korunanlar: GELİŞTİRMEYE DEVAM ET listesi/düğmesi (artık SEÇENEK), FIX-1 devam
   zinciri kurtarması, kota/günlük limit/kill-switch.
6. Testler yeni davranışa göre güncellendi; hata-duzeltme-2 dokümanlarına geri
   alma notları işlendi.

### Akış Doğrulaması (testler + kod denetimi)
| Akış | Sonuç |
|---|---|
| Yarım proje varken BAŞLAT → yeni döngü başlıyor + ARAYA GİRDİ notu | ✅ |
| Geliştirme sürerken yeni proje teslimi → klasör geçişi çalışıyor (takılma yok) | ✅ |
| GELİŞTİRMEYE DEVAM ET → klasör geçişi + "Devam et" gönderimi | ✅ |
| `prompt_hazir`/`tamamlandi`/`force` (geriye dönük) yolları | ✅ |
| Tam regresyon: bridge + evil suite + `service` + `compileall` | ✅ |

### Akış Notu (bug değil, davranış farkı)
BAŞLAT'a basıldığında **üretimi yarım kalmış bir fikir** varsa (S1-S5 ortasında
kopmuş, teslim edilmemiş) sistem yeni fikir aramak yerine önce O fikri
tamamlar ve teslim eder. Bu bilinçli tasarım (Faz 6 — kaynak israfını önler);
istersen "her zaman sıfırdan yeni fikir" olarak değiştirilebilir.

---

## Planlama Raporu (12.11.2026 — canlı deneme incelemesi)

### Yapılanlar
1. Kullanıcının canlı denemesi (001-ai-fusion, 002-all-in-one-ai-hub) kod,
   hafıza (memory.db), durum dosyaları ve log üzerinden **kanıtlı olarak**
   incelendi.
2. Kullanıcının hipotezi ("adım bitince 'bitti' gönderdi, proje bitti sandı")
   **çürütüldü**: `project_done: False` ile ayrılmış; kapanış kaydı
   (`60-kapanis.md`) hiç oluşmamış. Asıl nedenler:
   - "Devam et" isteğinin Gemini 503 ile düşmesi ve yeniden deneme olmaması
     (plan 1/3'te kaldı → backend yazılmadı),
   - geliştirme sürerken başlayan ikinci döngünün (002) klasör değiştirerek
     001'in oturumunu öldürmesi,
   - yarım projeyi sürdürme yolunun olmaması.
3. Ek bulgular: S5 kimlik sızıntısı (ürün "Agent Solis" tanıtılmış) ve
   projelerin bulunabilirlik sorunu.
4. 5 bug, şiddet sırasına göre 5 faza bölündü; kök neden kanıtları
   `00-INDEX.md`'ye yazıldı.

### Notlar
- Bu plan yalnızca dokümantasyondur; **hiçbir koda dokunulmadı**, hiçbir faza
  başlanmadı.
- Proje dosyaları mevcut: `C:\Users\harua\Documents\AgentSpace-Evil\projeler\`
  (001: kod dahil; 002: yalnız dokümanlar).

### Sonraki adım
Kullanıcı onayıyla **FIX-1** (`fix-faz-1-devam-zinciri.md`) başlar.

---

## FIX-1 Raporu ("Devam et" zinciri sağlamlığı) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`desktop/bridge.py`** (Bug #1):
   - `deliverChatResult` hata yolunda **"Devam et" adımı kontrolü**: bu mesajla
     gelen istek başarısızsa (örn. Gemini 503) sessizce ölmez —
     `_devam_yeniden_dene()` ile **geri çekilmeli yeniden deneme** başlar
     (20 → 40 → 80 → 160 sn; en fazla 4 deneme).
   - `deliverDevamRetry` + `_devam_bekle(worker)`: bekleme **interruptible**
     (`evil_engine.bekleme_durumu`; kill-switch ve proje değişimi iptal eder —
     `_devam_iptal_mi` epoch kontrolü yapar, yanlış projeye sızmaz).
   - Başarılı cevap gelince sayaç sıfırlanır; `_reset_project_state` ile proje
     değişiminde temizlenir.
   - **Denemeler tükenirse**: `00-durum.md`'ye "DEVAM BEKLİYOR —
     GELİŞTİRMEYE DEVAM ET ile sürdürülebilir" notu + izleme logu + panel
     durum güncellemesi; **`dongu_karari("devam_basarisiz")` ile otonom döngü
     durur → yeni fikir ÜRETİLMEZ** (planın kuralı).
   - Kota iptali (`cancelled`) ve proje değişimi durumlarında yeniden deneme
     yapılmaz.
2. **`backend/evil/evil_engine.py`**: `dongu_karari`'ya `"devam_basarisiz"`
   olayı eklendi → "durdur" + açıklayıcı mesaj.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `desktop.bridge` (5 senaryo: 20/40/80/160 geri çekilmeli denemeler, başarıda sıfırlama, tükenmede `devam_bekliyor` + döngü duruşu + 5. deneme yok, proje değişimi/iptalde deneme yok, `cancelled`'da deneme yok) | ✅ |
| `evil_engine` (`devam_basarisiz` → durur + mesaj) | ✅ |
| Regresyon: `evil_state`, `evil_stages`, `evil_config`, `service`, `chat_service` + `py_compile` | ✅ |

### Etki
Canlı denemede olduğu bir senaryoda (Devam et → 503 ×3) sistem artık
**adımı kurtarır** veya kurtaramazsa **yarım projeyi korur** (yeni fikir üretmez,
"GELİŞTİRMEYE DEVAM ET" yolunu işaret eder — bu yol FIX-3'te eklenecek).

### Sonraki adım
Kullanıcı onayıyla **FIX-2** (`fix-faz-2-yarim-proje-korumasi.md`: geliştirme
sürerken yeni döngü/teslim engeli) başlar.

---

## FIX-2 Raporu (yarım proje koruması) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`desktop/bridge.py`** (Bug #2):
   - `_evil_gelistirme_suruyor()` yardımcı: durum `gelistirme_uygulamada` iken
     koruma devrede.
   - **`evilStart`** artık `@Slot(str)` payload'lı (`{"force": bool}`):
     geliştirme sürerken döngü **BAŞLATILMAZ**; "Mevcut geliştirme sürüyor;
     bitmesini bekleyin veya GELİŞTİRMEYE DEVAM ET / ATLA kullanın" mesajı.
     `force=True` **açık kullanıcı onayıyla** geçişi mümkün kılar.
   - **`evilLaunchProject`**: aynı koruma — otomatik teslim reddedilir,
     proje klasörü **değiştirilmez** (001'in yarıda kesilmesinin doğrudan
     sebebi olan klasör değişimi engellendi). `force` payload ile manuel geçiş.
   - `_do_switch_project_folder`: yoldaki iş (`_chat_inflight`/`_forwarding`)
     varken kesinti **açıkça** uyarılıyor (şeffaflık).
2. **`backend/evil/evil_stages.py`**: `asamalari_uret` girişi — ikinci koruma
   (`uretim_engelli` sonucu, model çağrısı bile yapılmaz).
3. **`frontend/js/app.js`**: BAŞLAT `{"force": false}` payload'ı gönderiyor.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `desktop.bridge` (FIX-2: geliştirme sürerken BAŞLAT engelli, teslim reddi + klasör değişmez, `force=True` ile geçiş mümkün, `prompt_hazir`/`tamamlandi`'da engel yok) | ✅ |
| `evil_stages` (çift koruma: `uretim_engelli`, sıfır model çağrısı) | ✅ |
| Regresyon: `evil_config`, `evil_engine`, `evil_state`, `evil_prompt`, `service`, UI cross-check, `compileall` | ✅ |

### Etki
Canlı denemede olan senaryo (001 kodlanırken 002 tesliminin klasörü
değiştirip oturumu öldürmesi) artık **imkânsız**: geliştirme bitene kadar yeni
döngü/teslim engelli; kullanıcı onayı olmadan hiçbir otomatik yol geçemez.

### Sonraki adım
Kullanıcı onayıyla **FIX-3** (`fix-faz-3-gelistirmeye-devam.md`: yarım proje
kurtarma — GELİŞTİRMEYE DEVAM ET) başlar.

---

## FIX-3 Raporu (GELİŞTİRMEYE DEVAM ET kurtarma) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`backend/memory_store.py`**: `list_active_plans()` — tüm projelerde aktif ve
   bitmemiş planlar (`current_part < parts`) proje yoluyla birlikte listelenir.
2. **`backend/evil/evil_engine.py`**: `yarim_gelistirme_bul(store=None)` —
   yalnızca **Evil proje kökündeki** klasörler döndürülür: `{klasor, slug,
   parca: "2/3", hedef}`; bitmiş/kayıp/kök dışı planlar ve hatalar sessizce atlanır.
3. **`desktop/bridge.py`**:
   - **`evilResumeDevelopment(payload)`** slotu: klasöre geçer → gerekirse
     `opencode`'u otomatik başlatır → sohbete **"Devam et. Otomatik modda
     sıradaki adımı üret."** gönderir (FIX-1'in yeniden deneme güvencesiyle).
     FIX-2 koruması bu **bilinçli devam yolunu engellemez**; yalnızca Evil
     projelerinde çalışır (güvenlik kontrolü).
   - `evilStatus` paketine **`yarim_projeler`** alanı eklendi.
   - `evilStart`: yarım kalmış geliştirme varken **yeni fikir üretmez** —
     "Önce GELİŞTİRMEYE DEVAM ET kullanın (ATLA için force)" diye yönlendirir.
4. **`frontend`**: panelde **"Geliştirmesi Yarım Kalanlar"** listesi — her satırda
   parça rozeti (2/3), proje adı ve **GELİŞTİRMEYE DEVAM ET** düğmesi.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `memory_store` (list_active_plans: aktif/dolu/bitmiş ayrımı) | ✅ |
| `evil_engine` (5 senaryo: yarım bulundu `2/3`, bitmiş/kayıp/kök dışı elenir, bozuk store → boş) | ✅ |
| `desktop.bridge` (DEVAM ET: klasör geçişi + "Devam et" gönderimi; geçersiz/Evil dışı klasör reddi; BAŞLAT yönlendirmesi + force/ATLA) | ✅ |
| Regresyon: evil suite 6 modül + `service` + UI cross-check (19 referans) + `compileall` | ✅ |

### Ek kanıt
Test sırasında sistem, kullanıcının **gerçekten yarım kalmış `001-ai-fusion`
(2/3)** planını buldu — mekanizmanın canlı veriyle doğru çalıştığı doğrulandı.

### Etki
Artık panelde yarım kalan projeler görünüyor ve **tek düğmeyle kaldığı yerden
sürdürülebiliyor** (plan 2/3'ten devam). Yeni fikir üretme, yarım proje varken
kullanıcıyı önce kurtarma yoluna yönlendiriyor.

### Sonraki adım
Kullanıcı onayıyla **FIX-4** (`fix-faz-4-s5-kimlik.md`: S5 ürün kimliği sızıntısı)
başlar.

---

## FIX-4 Raporu (S5 kimlik sızıntısı) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`backend/evil/evil_prompt.py`** (Bug #4):
   - `S5_SISTEM` yeniden yazıldı: **`{urun_adi}` parametresi** şablona giriyor
     ("ÜRÜNÜN ADI: X — promptta ürünü BU ADLA tanıt") ve **KRİTİK YASAK**:
     *"'Agent Solis' adını KULLANMA ve promptta geçirme — o yalnızca promptu
     okuyan geliştirme ortamının adıdır; ürünle hiçbir ilgisi yoktur. Ürünü
     'geliştirme ortamı' olarak da tanımlama."* (Sızıntının kaynağı olan
     "Agent Solis, bir yazılım geliştirme ortamıdır" tanımı kaldırıldı.)
   - `s5_sistem(urun_adi)`: ürün adı yerleştirilir; placeholder asla dışarı sızmaz.
   - `kalite_kontrol(metin, urun_adi)`:
     - `urun_adi` metinde **en az 2 kez** geçmeli,
     - **"Agent Solis" hiç geçmemeli** (sızıntı tespiti → otomatik düzeltme turu).
2. **`backend/evil/evil_stages.py`**:
   - `_asama_uret` S5'i ürün adıyla kurar (`s5_sistem(urun_adi)` + doğrulama da
     ürün adına göre); `_fikir_kosu` S5 bloğu S2'deki `urun_adi`'ni hem sistem
     hem bağlam mesajına geçirir (`URUN ADI: …`).

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_prompt` (sızıntı tespiti, ürün adı ≥2 kuralı, placeholder sızıntısı yok, boş-ad varyantı) | ✅ |
| `evil_stages` (S5 sistem + bağlam ürün adını taşıyor, tam üretim başarılı) | ✅ |
| Regresyon: evil suite 7 modül + `desktop.bridge` + `service` + `compileall` | ✅ |

### Etki
Üretilen başlangıç promptları artık ürünü **S2'deki adıyla** tanıtıyor ve
"Agent Solis / yazılım geliştirme ortamı" karışıklığı otomatik olarak
denetlenip düzeltiliyor — canlı denemedeki kalite sorununun kaynağı kapandı.

### Sonraki adım
Kullanıcı onayıyla **FIX-5** (`fix-faz-5-bulunabilirlik-regresyon.md`: klasör
yolu + KLASÖRÜ AÇ + tam regresyon) başlar.

---

## FIX-5 Raporu (bulunabilirlik + tam regresyon) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`desktop/bridge.py`** (Bug #5):
   - **`evilOpenFolder(path)`** slotu: proje klasörünü dosya yöneticisinde açar.
     **Güvenlik:** yalnızca Evil Mode kendi kökündeki (`evil_projects_root`)
     klasörler açılabilir (normcase/realpath karşılaştırması); kök dışı/yok/boş
     yollar reddedilir. Yeni sinyal: `evilFolderResult`.
   - Teslim mesajlarına **tam yol** eklendi ("Üretim tamam; teslim: 001-… (C:\…\001-…)").
2. **`frontend`**:
   - Aktif fikir kartında **tam yol** görünüyor.
   - Fikir satırlarında yolun **son iki bileşeni** + **KLASÖRÜ AÇ** düğmesi
     (yarım kalanlar listesinde de).
   - Ayarlar bölümünde **PROJE KÖKÜNÜ AÇ** düğmesi.

### Tam Regresyon (16/16 ✅)
| Hedef | Sonuç |
|---|---|
| Evil suite 7 modül (`evil_config`, `evil_groq_client`, `evil_research`, `evil_prompt`, `evil_state`, `evil_stages`, `evil_engine`) | ✅ |
| `config_manager`, `prompt_detector`, `service`, `gemini_key_pool`, `memory_embedder` | ✅ |
| `memory_store`, `chat_service` | ✅ |
| `desktop/bridge.py` (FIX-1..5 tüm kurgular) | ✅ |
| `compileall` + `node --check app.js` + UI cross-check (20 DOM referansı) | ✅ |

### Senaryo kontrolleri (self-test'lerde doğrulandı)
| Senaryo | Sonuç |
|---|---|
| "Devam et" 503 simülasyonu → 4 geri çekilmeli yeniden deneme / devam_bekliyor (FIX-1) | ✅ |
| `gelistirme_uygulamada` iken yeni döngü/teslim engelli (FIX-2) | ✅ |
| Yarım proje → GELİŞTİRMEYE DEVAM ET akışı (FIX-3) | ✅ |
| S5 "Agent Solis" sızıntısı yakalanıyor + ürün adı kuralı (FIX-4) | ✅ |
| KLASÖRÜ AÇ güvenlik kontrolü — kök dışı reddi (FIX-5) | ✅ |

---

## Kapanış Özeti — 5/5 Bug Giderildi

| # | Bug (canlı denemeden) | Durum |
|---|---|---|
| 1 | "Devam et" zinciri 503'te kayboldu → tek promptla kalma/backend'in yazılmaması | ✅ FIX-1 |
| 2 | Geliştirme sürerken yeni döngü klasör değiştirip oturumu öldürdü | ✅ FIX-2 |
| 3 | Yarım kalan projeye devam yolu yoktu | ✅ FIX-3 |
| 4 | Ürün "Agent Solis / yazılım geliştirme ortamı" olarak tanıtılmıştı | ✅ FIX-4 |
| 5 | Projeler "kayıp" görünüyordu (yol/klasör açma yok) | ✅ FIX-5 |

**Ek:** canlı denemede gerçekten yarım kalmış `001-ai-fusion` (2/3) planı, FIX-3
mekanizmasıyla panelde listelendi ve KLASÖRÜ AÇ ile bulunabilirliği doğrulandı.

### Manuel doğrulama (kullanıcı ortamında)
1. EVİL paneli → "Geliştirmesi Yarım Kalanlar"da **001-ai-fusion (2/3)** görünmeli.
2. **GELİŞTİRMEYE DEVAM ET** → plan 2. parçasından (çekirdek/backend) devam etmeli.
3. Yeni BAŞLAT → yarım proje varken yönlendirme uyarısı gelmeli.
4. KLASÖRÜ AÇ / PROJE KÖKÜNÜ AÇ → klasörler açılmalı.

**Evil Mode hata düzeltme planı 2 tamamlandı.**
