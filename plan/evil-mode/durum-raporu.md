# Durum Raporu — Evil Mode Geliştirme Planı

> Her faz sonunda güncellenir. Yeni faza geçmeden kullanıcı onayı alınır.

## Genel İlerleme

| Faz | Konu | Durum |
|---|---|---|
| 0 | Plan dokümanlarının yazımı + kararların kilitlenmesi | ✅ TAMAM |
| 1 | Groq istemcisi + evil config + kullanım kaydı | ✅ TAMAM (12.11.2026) |
| 2 | Web araştırma modülü (anahtarsız kaynaklar) | ✅ TAMAM (12.11.2026) |
| 3 | Aşamalı motor S1-S5 + durum makinesi + dedupe | ✅ TAMAM (12.11.2026) |
| 4 | Tam otomatik teslim + opencode otomatik açılış + bitişte Groq bildirimi | ✅ TAMAM (12.11.2026) |
| 5 | UI: kırmızı EVİL butonu + kontrol paneli | ✅ TAMAM (12.11.2026) |
| 6 | Sürekli otonom döngü + güvenlik + kota + resume | ✅ TAMAM (12.11.2026) |
| 7 | Regresyon + kapanış | ✅ TAMAM (12.11.2026) |

**PROJE TAMAMLANDI — 7/7 faz.**

---

## FAZ 0 Raporu (planlama) — ✅ TAMAM

### Yapılanlar
1. Agent Solis mimarisi incelendi (canlı geliştirme zinciri, durum takibi, API katmanı,
   UI/bridge desenleri, `orchestrator.py` durum makinesi, git geçmişi Groq kalıbı).
2. Kullanıcıyla kararlar kilitlendi:
   - **TAM OTOMATİK teslim** — Evil Mode `opencode`'u cmd'den kendisi açar
   - **Anahtarsız araştırma** (Reddit JSON + DDG + sayfa çekme)
   - **Proje kökü:** `%USERPROFILE%\Documents\AgentSpace-Evil\`
   - **UI:** topbar'a kırmızı "EVİL" butonu
   - **Proje bitişinde Groq'a bildirim** → kapanış değerlendirmesi çağrısı olarak
     uygulanacak (daha güçlü çözüm; `01-mimari.md` §B8)
3. Plan dokümanları `plan/evil-mode/` altına yazıldı (bu dizi).
4. Kod değişikliği: **YOK** (yalnızca plan MD dosyaları).

### Sonraki adım
Kullanıcı onayıyla **Faz 1** (`faz-1-groq-istemcisi.md`) başlar.

---

## FAZ 1 Raporu (Groq istemcisi + config + API modalı) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`backend/evil/__init__.py`** — paket tanımı (modül haritası).
2. **`backend/evil/evil_config.py`** — `evil_*` config anahtarları (config.json içinde):
   `evil_enabled`, `evil_groq_api_key`, `evil_groq_model` (varsayılan
   `openai/gpt-oss-120b`), `evil_projects_root` (varsayılan
   `Documents\AgentSpace-Evil`), `evil_auto_launch_opencode`, `evil_daily_project_limit`,
   `evil_cycle_cooldown_sn`, `evil_stage_max_tokens`, `evil_research_min_interval_sn`;
   `mask_key()` + `usage_log_path()`. **Migrasyon tuzağı çözüldü:** `groq_*` anahtarları
   silinirken `evil_*` anahtarları sağ kalıyor (self-test madde 4 ile kanıtlı).
3. **`backend/evil/evil_groq_client.py`** — GPT-OSS-120B Groq istemcisi (urllib, SDK yok):
   `chat()` asla istisna atmaz; 5xx→2 deneme, 429→`skipped`+Retry-After, 401/403→geçersiz
   anahtar işareti, boş yanıt tespiti; `test_connection()`; **her çağrı `usage.jsonl`'a**
   model+istek/cevap token+sure satırı yazar; anahtar maskeleme (loglarda asla tam anahtar yok).
   `gemini_client`'ı import etmez — tam bağımsız.
4. **API GİR modaline "Groq (Evil Mode)" alanı eklendi** (kullanıcı isteği):
   - `frontend/index.html`: modalde Groq bölümü (`#groq-key-input`, model notu).
   - `frontend/js/app.js`: ön-doldurma + KAYDET ile birlikte gönderim
     (`{gemini, groq}`); boş bırakılıp kaydedilirse anahtar temizlenir.
   - `desktop/bridge.py`: `getApiKeys` artık `groq` alanını da döndürüyor;
     `saveGeminiKeys` payload'ındaki `groq`'u `service.save_modal_api_keys`'e geçiriyor
     (`groq: null` → Groq'a dokunulmaz; eski çağrı uyumu korundu).
   - `backend/service.py`: `save_evil_groq_key()` (401/403 → kaydetmez; ağ/kota → kaydeder
     + uyarı) ve `save_modal_api_keys()` (Gemini + Groq tek işlemde).

### Test sonuçları
| Test | Sonuç |
|---|---|
| `python -m backend.evil.evil_config` | ✅ (9+ madde; migrasyon tuzağı dahil) |
| `python -m backend.evil.evil_groq_client` | ✅ (8 madde; usage.jsonl + gizlilik dahil) |
| `python -m backend.config_manager` | ✅ (mevcut migrasyon testi etkilenmedi) |
| `python -m backend.service` | ✅ (11 madde; Groq kayıt senaryoları eklendi) |
| `python -m desktop.bridge` | ✅ |
| `python -m backend.chat_service` | ✅ |
| `python -m backend.prompt_detector` / `backend.memory_store` | ✅ |
| `py_compile` (5 dosya) | ✅ temiz |

### Notlar
- Yeni bağımlılık yok (yalnızca stdlib `urllib`); `requirements.txt` değişmedi.
- Canlı doğrulama: uygulamada **API GİR → Groq anahtarı gir → KAYDET** ile bağlantı
  testi otomatik yapılır (anahtar geçerliyse "doğrulandı" mesajı).
- **Kullanıcı onayı bekleniyor** → Faz 2 (araştırma modülü).

### Sonraki adım
Onayla **Faz 2** (`faz-2-arastirma.md`) başlar.

---

## FAZ 2 Raporu (web araştırma modülü) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`backend/evil/evil_research.py`** — anahtarsız web araştırma modülü:
   - **Reddit public JSON** (`search_reddit`): subreddit/genel arama; başlık + gövde özeti +
     permalink + tarih + puan/yorum sayısı kaydedilir.
   - **DuckDuckGo** (`search_ddg`): önce `html.duckduckgo.com`; bot koruma sayfasına
     (HTTP 202 / sonuç yok) takılırsa **`lite.duckduckgo.com`'a düşer**. Her iki HTML
     biçimi (çift/tek tırnak, href sıra farkı) parse ediliyor; `/l/?uddg=` sarmalayıcısı
     gerçek URL'ye açılıyor.
   - **Bing son-care fallback** (`search_bing`): `ck/a?...&u=a1<base64>` redirect URL'leri
     çözülerek gerçek hedefler kaydediliyor.
   - **`fetch_page`**: sayfadan düz metin (script/style/etiket temizleme, ~8k karakter
     sınırı); hata → "" (asla istisna yok).
   - **`kaynaklari_kaydet/yukle`**: `kaynaklar/sources.json` — her bulgu
     `{kaynak, baslik, url, ozet, tarih, dogrulama, ek}`; `dogrulama` alanı
     `dogrulandi|varsayim` (gereksinim §3: doğrulanmamış varsayım asla gerçek gibi sunulmaz).
   - **`arastir()`**: reddit + ddg birleşimi, URL dedupe; hiç sonuç yoksa Bing'e düşer.
   - Naziklik: host bazlı istek aralığı (`evil_research_min_interval_sn`, varsayılan 2 sn).
   - Yeni bağımlılık yok (stdlib `urllib` + `re` + `base64`).

### Test sonuçları
| Test | Sonuç |
|---|---|
| `python -m backend.evil.evil_research` (offline, 10+ madde) | ✅ — Reddit JSON parse, DDG html+lite parse (tek tırnak), uddg çözme, Bing ck/a base64 çözme, fetch_page temizleme/kesme, sources.json turu + dedupe + `varsayim` etiketi, ağ hatası zarif bozulma, arastir bing fallback |
| `py_compile` | ✅ temiz |
| **Canlı duman testi** | ✅ `arastir()` 6 kaynaklı sonuç döndürdü (DDG-lite üzerinden), `fetch_page` 2254 karakter metin çekti |

### Canlı doğrulama notu (önemli)
- Bu geliştirme ortamının IP'si (sunucu) **Reddit tarafından 403 ile engelleniyor**
  (IP bazlı; UA değiştirince de aynı). Modül Reddit'i destekliyor ve zarif bozulma ile
  diğer kaynaklara düşüyor; Reddit canlı doğrulaması **kullanıcının kendi makinesinden**
  yapılmalı (ev IP'lerinde Reddit public JSON normal çalışır).
- DDG `html.` ucu bu IP'de bot koruma sayfası (202) döndürüyor; **`lite.` yedek zinciri
  devreye girip sonuç getiriyor** — canlı test bunu doğruladı.

### Sonraki adım
Kullanıcı onayıyla **Faz 3** (`faz-3-asamali-motor.md`: S1-S5 aşama motoru + durum
makinesi + dedupe) başlar.

---

## FAZ 3 Raporu (aşamalı motor + durum makinesi + dedupe) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`backend/evil/evil_state.py`** — durum makinesi + checkpoint:
   - 11 durum (`kapali`…`tamamlandi`, `hatali`, `kota_bekliyor`, `duraklatildi`) +
     **geçerli geçiş haritası** (geçersiz geçiş reddedilir, kaydedilmez).
   - `state.json` **atomik** yazılır (tmp + `os.replace`); bozuk dosya → varsayılan durum.
   - `resume_bilgisi()` + `mevcut_asama()`: yeniden başlatmada klasördeki eksik ilk
     aşama dosyasına bakarak "nerede kaldık" (S1..S5) cevabı.
   - `fikir-indeksi.json`: dedupe imzaları; `imza_uret()` + Jaccard `benzerlik()`.
   - Proje klasörleri: `projeler/NNN-slug` + `00-durum.md`; S2'de fikir adı belli olunca
     klasör `NNN-<urun-slug>` olarak yeniden adlandırılır; günlük proje sayacı.
2. **`backend/evil/evil_prompt.py`** — S5 başlangıç promptu üretimi:
   - Gereksinim §5'teki 9 madde = 9 zorunlu başlık; model asla kod yazmaz.
   - `kalite_kontrol()`: 9 başlık + minimum uzunluk; Türkçe karakter duyarsız eşleşme.
   - `duzeltme_talebi()`: eksik bölümler için 1 düzeltme turu.
3. **`backend/evil/evil_stages.py`** — S1-S5 üretim motoru:
   - Her aşama ayrı Groq çağrısı; çıktı doğrulama (eksik bölüm listesi geri bildirimle
     **2 tekrar**); başarıda dosyaya yazım + checkpoint.
   - S1: Faz 2 araştırma çağrılarıyla destekli problem adayları (`kaynaklar/sources.json`).
   - S2: 12 soruluk girişimci matrisi + sonunda JSON imza bloğu (`urun_adi`, `problem_alani`,
     `hedef_kitle`, `anahtar_kelimeler`).
   - **Dedupe**: Jaccard ≥ 0.7 → red; 0.2-0.7 arası → GPT-OSS hakem (EVET/HAYIR);
     red sonrası yeni fikir denenir, **en fazla 2 red/gün** — sonra döngü durur.
   - S3: zorunlu web araştırması (kaynak URL'li), `⚠️ VARSAYIM` etiketleme zorunlu.
   - S4: 16 başlıklı ürün tanımı.
   - S5: başlangıç promptu + kalite kontrolü + **1 düzeltme turu**.
   - Kota hatası (429/anahtar yok) → `kota_bekliyor`, döngü durur; aşaması biten fikir
     `prompt_hazir` + indeks kaydı.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_state` (10 madde: geçişler, atomik yazma, resume, klasör/NNN, rename, indeks, Jaccard) | ✅ |
| `evil_prompt` (7 madde: 9 başlık kontrolü, TR duyarsızlık, düzeltme talebi) | ✅ |
| `evil_stages` (6 grup: tam S1-S5 koşu → 5 doküman + `prompt_hazir`, bozuk çıktı → 3 deneme → `hatali`, kota → `kota_bekliyor`, dedupe red limiti, S5 düzeltme turu 2 çağrı, yardımcı birimler) | ✅ |
| Tüm evil suite (6 modül) + `py_compile` | ✅ |
| Regresyon: `config_manager`, `service` | ✅ etkilenmedi |

### Notlar
- Offline self-testlerde Groq ve web **mock'lanır**; gerçek ağ/API çağrısı yapılmaz.
- Bulunan ve düzeltilen 3 hata: S5 düzeltme turunda erken `break`, red yolunda stale
  klasör yolu, Türkçe çoğul ek nedeniyle alt-dize doğrulaması (`başarı kriteri` ⊄
  `başarı kriterleri`) — doğrulamalar kök kelimelerle yapılmaya başlandı.
- Canlı uçtan uca koşu (gerçek GPT-OSS-120B ile S1-S5) Faz 4'te teslim akışı bağlanınca
  kullanıcı ortamında yapılacak.

### Sonraki adım
Kullanıcı onayıyla **Faz 4** (`faz-4-otomatik-teslim.md`: otomatik klasör + opencode
otomatik açılış + prompt gönderimi + bitişte Groq bildirimi) başlar.

---

## FAZ 4 Raporu (tam otomatik teslim + opencode açılış + Groq bildirimi) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`backend/evil/evil_engine.py`** (yeni) — teslim motoru (Qt'den bağımsız):
   - **`TuiHazirlikIzleyici` + `opencode_bekle()`**: `opencode` komutu cmd PTY'ye
     yazıldıktan sonra TUI'nin hazır olduğu, PTY çıktısındaki **kutu-çizgi TUI izleri +
     1.5 sn sessizlik penceresiyle** doğrulanır. Komut hiç çalışmazsa (örn.
     "'opencode' is not recognized") açık hata deseniyle **beklemeden** döner;
     60 sn timeout'ta güvenli `hazir: False`. Sahte saat/uyku enjeksiyonuyla offline test.
   - `opencode_komut_kontrol()`: PATH ön kontrolü (`shutil.which`).
   - `teslim_payload_kontrol()` + `teslim_kaydet()`/`gelistirme_kaydet()`:
     durum geçişleri `prompt_hazir → teslim_bekliyor → gelistirme_uygulamada`.
   - **`kapanis_cagrisi()` — Groq'a proje bitişi bildirimi (gereksinim §8)**:
     GPT-OSS-120B'ye kapanış değerlendirmesi yazdırılır (SONUÇ / DEĞERLENDİRME /
     DERSLER + JSON karar bloğu) → `60-kapanis.md` yazılır → `fikir-indeksi.json`
     güncellenir (`indeksi_guncelle` eklendi). Groq'a ulaşılamazsa **yerel kayıt +
     `BILDIRIM: bekliyor`** — asla istisna yok, döngü kırılmaz.
   - `proje_tamamlandi_isle()` / `proje_basarisiz_isle()`: durum geçişi + kapanış.
2. **`desktop/bridge.py`** kancaları (minimal):
   - `switchProjectFolder` gövdesi **`_do_switch_project_folder(path)`** olarak
     çıkarıldı; hem UI hem Evil Mode aynı geçiş mantığını kullanıyor (epoch sıfırlama,
     hafıza temizliği, terminal yeniden başlatma).
   - Yeni slot `evilLaunchProject(payload)`: klasörü açar → `opencode`'u otomatik
     başlatır → TUI hazır olunca **başlangıç promptunu mevcut sohbet zincirine verir**
     (Gemini planlar → `[AGENT_SOLIS_PROMPT]` → OpenCode; mimariyi Agent Solis belirler).
     `auto_launch_opencode: false` ise prompt doğrudan gider (manuel TUI modu).
   - Yeni sinyaller: `evilLaunchResult`, **`projectCompleted`**, **`projectFailed`**.
   - **İzleme kancaları**: `_report_project_completion` → `projectCompleted` + Groq
     kapanış çağrısı; `deliverAgentForwardResult` başarısızlık/süre aşımı →
     `projectFailed` + kapanış; otonom adım sınırı → `projectFailed` (kapanış DEĞİL —
     kullanıcı "devam et" diyebilir, karar Faz 6 motorunda).
   - **Güvenlik**: `_evil_proje_mi()` koruması — Evil Mode yalnızca kendi
     (`evil_projects_root/projeler`) klasörlerinde ve `50-agentspace-prompt.md` içeren
     projelerde işlem yapar; kullanıcının normal projelerine asla dokunulmaz.
   - `_on_terminal_data` TUI izleyicisini besler (kancalar mevcut akışı bozmaz).
3. **`backend/evil/evil_state.py`**: `indeksi_guncelle(slug, alanlar)` eklendi.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_engine` (7 grup: TUI izleme, bekleme timeout/hata/hazır, payload, durum geçişleri, kapanış gonderildi, kapanış bekliyor (Groq kapalı), istisna yutma) | ✅ |
| `evil_state` (indeks güncelleme dahil 10+ madde) | ✅ |
| `desktop.bridge` (Faz 4 kurgu testleri: diyalogsuz geçiş + epoch + terminal, geçersiz payload, `_evil_proje_mi` izolasyonu) | ✅ |
| evil suite 7 modül + `py_compile` + regresyon (`config_manager`, `service`, `chat_service`) | ✅ |

### Notlar
- **Uçtan uca canlı test kullanıcı ortamında yapılacak** (Faz 4 kabul kriteri):
  Groq anahtarını gir → bir S1-S5 koşusu üret → `evilLaunchProject` ile teslim:
  klasör açılıyor mu, `opencode` otomatik başlıyor mu, prompt gidiyor mu,
  TASK_COMPLETE sonrası `60-kapanis.md` + Groq bildirimi oluşuyor mu.
- `opencode` PATH'te değilse sistem güvenli şekilde `hatali`'ye düşer, yeni proje açmaz.

### Sonraki adım
Kullanıcı onayıyla **Faz 5** (`faz-5-ui.md`: kırmızı EVİL butonu + kontrol paneli) başlar.

---

## FAZ 5 Raporu (kırmızı EVİL butonu + kontrol paneli) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`frontend/index.html`**:
   - Topbar'a (API GİR / HAFIZA / PROJE KLASÖRÜ SEÇ satırına) **kırmızı "EVİL" butonu**
     (`#topbar-evil-btn`, `.btn-evil`).
   - **`#evil-modal`** kontrol paneli (Hatırladıklarım modalı kalıbı):
     durum chip'i + aktif fikir satırı, **BAŞLAT / DURAKLAT / EVİL MODU DURDUR**
     (durdurma iki adımlı onaylı — "Emin misin? Tıkla" kalıbı), fikir listesi
     (durum rozetli), canlı izleme logu, ayarlar (Groq anahtarı, model, proje kökü,
     günlük limit, "opencode otomatik aç" anahtarı) + KAYDET.
2. **`frontend/css/style.css`**: `.btn-evil` kırmızı stil (hover koyulaşır),
   `.evil-*` panel stilleri (durum satırı, rozetler, log, ayar ızgarası).
3. **`frontend/js/app.js`**: 18 DOM referansı, `open/closeEvilModal`, durum render
   (`renderEvilStatus`), log akışı (`appendEvilLog`, 200 satır sınırı), buton
   işleyicileri, ayar kaydetme, 5 sinyal bağlantısı.
4. **`desktop/bridge.py`** panel slotları:
   - `evilStart`: tek otomatik döngü başlatır (`evil_stages.asamalari_uret()` worker'ı
     → üretim bitince **`evilLaunchProject` ile tam otomatik teslim**).
   - `deliverEvilCycleResult`: durdurma/duraklatma istendiyse **teslimi atlar**
     (üretim kayıtlı kalır — güvenlik); yoksa prompt dosyasını okuyup teslimi tetikler.
   - `evilPause` / `evilStop`: durum geçişleri (`duraklatildi` / `kapali`) + bayrak
     (döngü Faz 6'da bu bayrağı okuyacak).
   - `evilStatus`: panel durum/ayar paketi (JSON).
   - `evilSaveSettings`: Groq anahtarı/model, proje kökü, günlük limit, auto-launch
     kaydı; kısa anahtar reddi + bozuk payload'da açık hata.
   - Yeni sinyaller: `evilStatusChanged`, `evilLog`, `evilCycleResult`, `evilSettingsResult`.
   - Kapanış/başarısızlık olayları panelden de izlenir (`_evil_log`).

### Test sonuçları
| Test | Sonuç |
|---|---|
| `desktop.bridge` (Faz 5: kısa anahtar reddi, ayar yazımı, bozuk payload, durum paketi, slot/sinyal varlığı) | ✅ |
| JS sözdizimi (`node --check app.js`) | ✅ |
| UI cross-check: 18 DOM referansı ↔ HTML id, 16 fonksiyon tanımı, 5 sinyal connect | ✅ eksik yok |
| evil suite 7 modül + `py_compile` + regresyon (`config_manager`, `service`) | ✅ |

### Notlar
- BAŞLAT = tek tam döngü (S1-S5 + otomatik teslim). Sürekli döngü (proje bitince
  kendiliğinden yeni fikir) **Faz 6**'da eklenecek; `evilPause/evilStop` bayrakları
  şimdiden durum makinesine yazılıyor.
- Paneldeki Groq alanı, Faz 1'deki API GİR alanıyla aynı `evil_groq_api_key`'i
  kullanır (tek kayıt kaynağı).

### Sonraki adım
Kullanıcı onayıyla **Faz 6** (`faz-6-otonom-dongu.md`: sürekli döngü + güvenlik +
kota + kill-switch + resume) başlar.

---

## FAZ 6 Raporu (sürekli otonom döngü + politikalar + resume) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`backend/evil/evil_engine.py`** — saf karar fonksiyonları (offline testli):
   - `dongu_karari(dongu_aktif, dur_iste, olay, kota_deneme)`: döngünün sıradaki
     adımını kararlaştırır. **Hata → döngü durur** (hiçbir durumda "hata → yeni proje"
     yok); **tamamlandı → cooldown (30 sn) + sıradaki fikir**; **kota → üstel geri
     çekilme** (60→120→240→480→600 sn) ile checkpoint'ten yeniden dener, 5. denemede
     durur; **günlük limit → durur**; durdurma isteği → her zaman durur.
   - `bekleme_durumu()`: **interruptible** bekleme (1 sn dilimler; kill-switch her
     dilimde kontrol → kesme ≤1 dilimde etkili).
   - `gunluk_limit_doldu()` + `kota_bekleme_suresi()`.
   - `resume_karari()`: restart sonrası mod — `izleme` (geliştirme sürüyor) /
     `devam` (yarım üretim, BAŞLAT checkpoint'ten devam eder) / `kota` / `bekle` / `kapali`.
2. **`backend/evil/evil_stages.py`** — **checkpoint-resume**:
   - `asamalari_uret()` artık önce **yarım kalan fikri** tamamlar (`_yarim_fikir_klasoru`
     + `_fikir_kosu(devam=True)`): eksik ilk aşamadan başlar, yazılı dosyaları bağlama
     ekler, dedupe'ü atlar (zaten geçilmişti). Yeni fikir üretmez.
   - **Kota hatasında fikir KAPANMAZ**: durum `kota_bekliyor` + `00-durum.md`'ye not;
     döngü geri çekilme sonrası aynı fikirden devam eder.
   - `evil_state.fikir_baslat(..., sayac_artir=False)`: resume aynı projeyi ikinci kez
     saymaz (günlük limit doğru çalışır).
3. **`desktop/bridge.py`** — sürekli döngü:
   - `evilStart` artık **sürekli döngü** başlatır; `deliverEvilCycleResult` karar
     fonksiyonuna göre: kota → bekleme + yeniden dene; hata/limit → dur; başarı → teslim.
   - `deliverEvilKapanis` (`olay` etiketli): **proje tamamlanınca cooldown + sonraki
     döngü kendiliğinden başlar**; başarısız kapanışta döngü durur (ATLA = BAŞLAT).
   - `evilPause`/`evilStop` → döngü bayrağı kapanır; kill-switch beklemede ≤1 dilimde keser.
   - Uygulama açılışında `resume_karari()` okunur: Evil Mode açık + durum uygunsa döngü
     bayrağı kurulur (proje bitince sıradaki tetiklenir) ama **açılışta kendiliğinden
     üretim başlatılmaz** (güvenlik). Panel durumunda `dongu` + `resume` alanları.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_engine` (Faz 6: karar akışı tamamlandı/hata/kota/limit, kota süreleri 60→600, kill-switch dilim ≤1 sn, resume 6 senaryo) | ✅ |
| `evil_stages` (resume: S1-S3 yazılı fikir yalnız S4+S5 çalıştırır; kota fikri kapatmaz) | ✅ |
| `evil_state` (sayacsız resume başlatma) | ✅ |
| `desktop.bridge` (Faz 6: kota→geri çekilme+yeniden dene, hata→döngü durur, durdurmada teslim atlanır, kapanış→cooldown+sonraki döngü, başarısız kapanış→dur, kill-switch, iptal) | ✅ |
| evil suite 7 modül + `py_compile` + regresyon (`config_manager`, `service`, `chat_service`) | ✅ |

### Notlar
- "ATLA" davranışı: başarısızlıkta döngü durur; **BAŞLAT**'a basmak sıradaki yeni
  fikri başlatır (yarım fikir yoksa). Kota durumunda BAŞLAT aynı fikirden devam eder.
- Kaynak kullanımı: tek worker thread; bekleme dilimli uyku; Groq çağrısı yalnızca
  aktif aşamada.

### Sonraki adım
Kullanıcı onayıyla **Faz 7** (`faz-7-regresyon.md`: tam regresyon + kapanış) başlar.

---

## FAZ 7 Raporu (tam regresyon + kapanış) — ✅ TAMAM (12.11.2026)

### Regresyon bataryası (16 hedef)
| Hedef | Sonuç |
|---|---|
| `backend.config_manager` | ✅ |
| `backend.prompt_detector` | ✅ |
| `backend.memory_store` | ✅ (bilinçli negatif vakalar loglanır) |
| `backend.chat_service` | ✅ (canlı Gemini 503 → task_planner fallback ile zarif bozulma) |
| `backend.service` | ✅ |
| `backend.gemini_key_pool` | ✅ |
| `backend.memory_embedder` | ✅ |
| `desktop/bridge.py` | ✅ (Faz 4-6 tüm kurgu testleri) |
| `backend.review_service` | ✅ sessiz exit 0 (bilinen durum; self-test yok) |
| `backend.agent_prompt_service` | ⏭️ canlı API — kullanıcı ortamında anahtarla koşulmalı |
| Evil Mode 7 modül | ✅ |
| `python -m compileall backend desktop main.py paths.py` | ✅ temiz |
| UI cross-check (18 DOM / 16 fonksiyon / 5 sinyal) | ✅ |
| `evil_*` migrasyon sağkalımı | ✅ |
| Elle proje akışı (sohbet→plan→prompt→review) | ✅ self-testlerle doğrulandı |
| TAM/YARI OTONOM + BEĞENDİM/BEĞENMEDİM + hafıza | ✅ dokunulmadı |

### Kapanış Özeti — teslim edilen sistem
- **`backend/evil/` paketi** (7 modül, ~3.000 satır, yeni bağımlılık YOK):
  `evil_config` (ayarlar), `evil_groq_client` (GPT-OSS-120B), `evil_research`
  (anahtarsız web araştırması), `evil_state` (durum makinesi + checkpoint + dedupe),
  `evil_stages` (S1-S5 + resume), `evil_prompt` (başlangıç promptu + kalite kontrolü),
  `evil_engine` (TUI hazır algılama, kapanış bildirimi, döngü politikaları).
- **Kancalar**: `desktop/bridge.py` (teslim, tamamlanma/başarısızlık sinyalleri, döngü),
  `frontend` (kırmızı EVİL butonu + panel + API modalinde Groq alanı),
  `backend/service.py` (Groq anahtar kaydı).
- **Döngü**: BAŞLAT → fikir keşfi (araştırma destekli) → ürün tasarımı → başlangıç
  promptu → otomatik klasör + `opencode` açılışı + teslim → geliştirme → TASK_COMPLETE
  → **Groq'a kapanış bildirimi** (`60-kapanis.md`) → cooldown → **kendiliğinden yeni fikir**.
- **Güvenlik**: kota/hata/limit/durdurma kontrolleri, kill-switch, günlük limit,
  yalnızca kendi klasörlerinde işlem, `evil_*` izole API, her aşamanın disk kaydı + resume.

### Manuel doğrulama listesi (kullanıcı ortamında)
1. API GİR → Groq anahtarı gir → "doğrulandı" mesajı.
2. Kırmızı EVİL → BAŞLAT → S1-S5 loglarını izle → otomatik teslim + `opencode` açılışı.
3. Proje bitiminde `60-kapanis.md` + panelde "Kapanış değerlendirmesi Groq'a gönderildi".
4. 30 sn sonra kendiliğinden yeni döngü; DURDUR ile anında kesme.
5. Uygulamayı kapatıp aç: panelde `resume` modu + BAŞLAT ile checkpoint'ten devam.

**Evil Mode projesi tamamlandı (7/7 faz).**
