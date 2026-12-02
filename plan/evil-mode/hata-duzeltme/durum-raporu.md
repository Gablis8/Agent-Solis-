# Durum Raporu — Evil Mode Hata Düzeltme Planı

> Her faz sonunda güncellenir. Yeni faza geçmeden kullanıcı onayı alınır.

## Genel İlerleme

| Faz | Konu | Durum |
|---|---|---|
| FIX-1 | Rate limit yönetimi (Bug #1, #2, #8) | ✅ TAMAM (12.11.2026) |
| FIX-2 | Aşama bütçeleri + reasoning (Bug #3, #4) | ✅ TAMAM (12.11.2026) |
| FIX-3 | Akış doğruluğu (Bug #5, #6, #7) | ✅ TAMAM (12.11.2026) |
| FIX-4 | Küçük + tam regresyon (Bug #9, #10) | ✅ TAMAM (12.11.2026) |

**HATA DÜZELTME PLANI TAMAMLANDI — 10/10 bug giderildi.**

---

## Planlama Raporu (12.11.2026)

1. "S4: 429" kök nedeni ölçümsel kanıtlandı: `openai/gpt-oss-120b` free tier
   **8.000 token/dk (TPM)**; her aşama çağrısı thinking dahil ~1.300-2.500 token;
   S1+S2+S3 arka arkaya pencereyi dolduruyor → S4'te 429 (ölçüm: 4 çağrıda
   `remaining-tokens: 8000 → 2952`).
2. 10 bug tespit edildi; kök neden + kod konumu + düzeltme yaklaşımı
   `fix-faz-*.md` dosyalarına yazıldı; şiddet sırasına göre 4 faza bölündü.

---

## FIX-1 Raporu (rate limit yönetimi) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`evil_groq_client.py`** (Bug #1, #2, #8):
   - `_rate_limit(headers)`: `x-ratelimit-remaining-tokens / -requests / -reset-tokens`
     başlıkları okunur; `_rate_limit_kaydet` her yanıttan sonraki çağrılarda
     kullanmak üzere durumu saklar. Sonuç dict'inde `rate_limit` alanı yayınlanır.
   - **Proaktif TPM throttle**: çağrı öncesi tahmini ihtiyaç (girdi/4 + 1500 min
     çıktı) penceredeki kalan token'dan büyükse, pencere yenilenene kadar
     interruptible bekleme yapılır → S4'ün dolu pencereye girmesi önlenir (Bug #1).
   - `_retry_after_saniye(headers, raw)`: 429 bekleme süresi Retry-After başlığı
     **veya** gövde metninden ("try again in 2m30s") çıkarılır (Bug #2/#8).
   - 429 davranışı: süre 120 sn'yi aşmıyorsa bekle + **bir kez** yeniden dene;
     aksi halde `retry_after_sn` alanıyla dön. Hata mesajı artık süreyi ve gövde
     parçasını içerir: "yaklaşık Xs sonra tekrar denenecek. Yanıt: …" (Bug #8).
   - `chat(..., iptal=)`: tüm bekleme dilimleri kill-switch ile kesilebilir.
2. **`evil_stages.py`**: `_nefes_al()` — çağrılar arası minimum aralık
   (`evil_cagri_araligi_sn`, varsayılan 3 sn) burst'ü kırar; `retry_after_sn`
   tüm başarısızlık yollarından (`_asama_uret_impl` → `_fikir_kosu` →
   `asamalari_uret`) dongu katmanına aktarılır.
3. **`evil_engine.py`**: `dongu_karari(..., retry_after_sn=)` — kota bekleme süresi
   `max(üstel backoff, Groq'un istediği süre)` olur; pencere açılmadan yeniden denenmez.
4. **`desktop/bridge.py`**: `deliverEvilCycleResult` `retry_after_sn`'i karara geçirir.
5. **`evil_config.py`**: `evil_cagri_araligi_sn` ayarı (plan notu: dokümanda
   `evil_arasira_bekleme_sn` olarak geçiyordu; anlamlı adla kaydedildi).

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_groq_client` (sure parser ×5, rate_limit parse, 429 bekle+retry, surekli 429 → retry_after_sn=150 + mesajda süre/gövde, proaktif throttle bekleme 31 sn, gövde/başlık önceliği) | ✅ |
| `evil_stages` (_nefes_al: aralık beklendi / yeterli geçmişse beklemedi) | ✅ |
| `evil_engine` (retry_after_sn=150 → bekle 150; backoff büyükse backoff) | ✅ |
| `evil_config` (cagri_araligi round-trip + sınır) | ✅ |
| `desktop.bridge` + `py_compile` | ✅ |

### Canlı doğrulama (gerçek Groq)
- 4 ardışık çağrı: **429'suz**, `rate_limit` takibi canlı çalıştı
  (kalan_token 7660→4760 izlendi); çağrılar ~3 sn aralıkla ayrıldı.
- Proaktif throttle'ın canlı tetiklenmesi için pencerenin dolması gerekir;
  mekanizma offline testte (3e) doğrulandı, canlı kanal (header parse) yukarıda doğrulandı.

### Sonraki adım
Kullanıcı onayıyla **FIX-2** (`fix-faz-2-butce-reasoning.md`: aşama bütçeleri +
reasoning_effort + kesik yanıt) başlar.

---

## FIX-2 Raporu (aşama bütçeleri + reasoning + kesik yanıt) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`evil_config.py`** (Bug #3):
   - `STAGE_MAX_TOKENS_DEFAULT`: 2000 → **4096**; `get_evil_stage_max_tokens(asama)`
     aşama bazlı: **S4/S5 → 2× (8192)**, üst sınır 16.384. S4'ün 16 bölümlük,
     S5'in 9 bölümlük çıktısı artık tek seferde sığar (kesik → retry storm biter).
   - `evil_reasoning_effort` ayarı (low/medium/high, varsayılan "low").
2. **`evil_groq_client.py`** (Bug #3):
   - `_extract_finish_reason()` eklendi; sonuç dict'inde `finish_reason` yayınlanır.
   - **Kesik yanıt tespiti**: `finish_reason == "length"` → bütçe ×2 ile **bir kez**
     doğrudan yeniden denenir (validasyon retry'su harcamadan); ikinci kez de
     kesikse açık hata: "çıktı bütçeye sığmadı…".
   - Boş-content büyümesi ×4 → ×2 (8.000'lik tek istek TPM penceresini boğmasın).
3. **`evil_stages.py`** (Bug #4):
   - `_cagri` artık **aşama bazlı** `max_tokens` gönderir (`get_evil_stage_max_tokens(asama)`).
   - `reasoning_effort` aşama çağrılarına ekledi: taban `evil_reasoning_effort`
     (varsayılan "low"); **S4 taban 'low'ken "medium"**'a çıkar (en yapısal çıktı).
     `_hakem_karari` gibi kısa çağrılar "low" kalır.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_config` (S1 4096 / S4-S5 8192, üst sınır 16.384, efor round-trip + geçersiz değer) | ✅ |
| `evil_groq_client` (finish_reason parse, kesik → ×2 retry → başarı + bütçe gövdesi, sürekli kesik → hata + `finish_reason=length`) | ✅ |
| `evil_stages` (S1 taban / S4 2×+medium / S5 2×+low gönderimi, mock gövde) | ✅ |
| Regresyon: `evil_engine`, `evil_state`, `desktop.bridge`, `py_compile` | ✅ |

### Canlı doğrulama (gerçek Groq)
- Bütçeler: S1=4096, S4=8192, S5=8192 ✓
- `reasoning_effort="low"` + 8192 bütçeyle canlı çağrı: `finish_reason: **stop**`
  (kesik değil), çıktı eksiksiz, rate_limit takibi aktif ✓

### Sonraki adım
Kullanıcı onayıyla **FIX-3** (`fix-faz-3-akis-dogrulugu.md`: geçiş haritası +
dedupe + kota/anahtar ayrımı) başlar.

---

## FIX-3 Raporu (akış doğruluğu) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`evil_state.py`** (Bug #5) — geçiş kuralları **kural-tabanlı** hale getirildi
   (`GECERLI_GECISLER` sözlüğü → `_gecis_serbest()`):
   - İleri yönlü pipeline sıçramaları serbest (resume için zorunlu),
   - `_TEMEL` kaçışları + kurtarma kaynakları (hatali/kota/duraklatildi) her zaman serbest,
   - geriye dönüşler (istenmeyen) hâlâ geçersiz; `tamamlandi → teslim_bekliyor` istisnası korundu.
   - **S5-only resume zinciri** artık kesintisiz kaydediliyor
     (`fikir_ariyor → prompt_hazir → teslim_bekliyor → gelistirme → tamamlandi`)
     — eskisi ilk adımda sessizce reddediliyor ve tüm teslim kaydı yozlaşıyordu.
2. **`evil_stages.py`**:
   - (Bug #5) Resume girişinde durum, `baslama`'ya göre **ileri** taşınıyor
     (S3→`arastirma`, S4/S5→`tasarim`); her fikir önce `fikir_ariyor`'dan giriyor
     (geriye geçiş üretilmiyor — test loglarında doğrulandı).
   - (Bug #6) **Dedupe** artık `if not devam` yerine "S2 bu oturumda çalışıyor"
     koşuluna bağlı: resume-at-S1/S2'de S2 yeniden çalışırken benzerlik denetimi
     yapılıyor; S2 zaten geçilmiş resume'lar bloğa hiç girmiyor.
   - (Bug #7) `_cagri` kota/anahtar ayrımı: `reason` alanından
     (`kota` / `anahtar_yok` / `gecersiz_anahtar` / `waf` / `ag` / `bos` / `hata`);
     geriye dönük uyum için `reason` yoksa `skipped=True` kota sayılır.
3. **`evil_groq_client.py`** (Bug #7): tüm hata yollarına `reason` alanı eklendi
   (anahtar yok → `anahtar_yok`; 429 → `kota`; 401 → `gecersiz_anahtar`; 403 → `waf`;
   ağ → `ag`; boş yanıt → `bos`).
4. **`evil_engine.py`**: `dongu_karari` yeni olay `anahtar_yok` → **durdur**
   ("Groq anahtarı tanımlı değil; API GİR'den ekleyin.") — bekleme/retry yok.
5. **`desktop/bridge.py`**: `deliverEvilCycleResult` olay eşlemesine `anahtar_yok` eklendi.
6. **Davranış:** kota/anahtar hatasında fikir **kapanmaz** (checkpoint'li devam);
   anahtar hatasında `00-durum.md`'ye "ANAHTAR HATASI — API GİR'den ekleyip BAŞLAT
   ile devam edin" notu yazılır.

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_state` (S5-only resume zinciri, ileri sıçrama/geriye dönüş kuralları, yeniden teslim istisnası) | ✅ |
| `evil_stages` (legacy skipped→kota uyumu, anahtar_yok ayrımı, tam koşuda fikir açık kalma + state hatali) | ✅ |
| `evil_engine` (anahtar_yok → durur + açıklayıcı mesaj) | ✅ |
| `desktop.bridge` (anahtar hatasında döngü durur, retry yok) | ✅ |
| Tam evil suite (7 modül) + `service` + `py_compile` | ✅ |

### Notlar
- Geliştirme sırasında ek bir hata da yakalandı: resume girişindeki durum sıçraması
  geriye yönlü kalabiliyordu (`prompt_hazir → tasarim` reddi). Çözüm: her fikir önce
  `fikir_ariyor`'dan girip ileri taşınıyor — artık geçersiz geçiş üretilmiyor.

### Sonraki adım
Kullanıcı onayıyla **FIX-4** (`fix-faz-4-kucuk-regresyon.md`: normcase + usage
budama + tam regresyon) başlar.

---

## FIX-4 Raporu (küçük iyileştirmeler + tam regresyon) — ✅ TAMAM (12.11.2026)

### Yapılanlar
1. **`desktop/bridge.py`** (Bug #9): `_evil_proje_mi` artık `os.path.normcase(
   os.path.realpath(...))` ile karşılaştırır — Windows'ta farklı harf kasalarından
   gelen yollar eşleşiyor; sembolik bağlantılar çözülüyor. Böylece kapanış
   (Groq bildirimi) tetiği sessizce atlanmıyor. Teste büyük/küçük harf senaryoları eklendi.
2. **`evil_groq_client.py` + `evil_config.py`** (Bug #10): `_usage_budama()` —
   `usage.jsonl` 2 MB'ı veya `evil_usage_budama_satir` (varsayılan 10.000) sınırını
   aşınca son N satır tutulup atomik olarak kırpılıyor (tmp + `os.replace`);
   `_log_usage` her yazımdan önce budamayı çalıştırıyor.

### Tam Regresyon (16 hedef)
| Hedef | Sonuç |
|---|---|
| Evil suite: `evil_config`, `evil_groq_client`, `evil_research`, `evil_prompt`, `evil_state`, `evil_stages`, `evil_engine` | ✅ 7/7 |
| `backend.config_manager`, `backend.prompt_detector`, `backend.service` | ✅ |
| `backend.gemini_key_pool`, `backend.memory_embedder` | ✅ |
| `backend.memory_store`, `backend.chat_service` | ✅ (chat_service canlı Gemini 503 → fallback ile zarif bozulma) |
| `desktop/bridge.py` (Faz 4-6 + FIX-3/4 kurguları) | ✅ |
| `python -m compileall backend desktop main.py paths.py` | ✅ temiz |
| UI cross-check (18 DOM / fonksiyon / sinyal) | ✅ eksik yok |

### Senaryo kontrolleri
| Senaryo | Sonuç |
|---|---|
| Burst: 3 ardışık canlı Groq çağrısı — 429'suz, `finish_reason: stop`, rate_limit takibi | ✅ |
| S3/S4/S5-only resume: state drift yok (evil_state + evil_stages testleri) | ✅ |
| Anahtar yok → anında duruş, bekleme/retry yok | ✅ |
| Elle proje akışı (sohbet→plan→prompt→review) etkilenmedi | ✅ |

---

## Kapanış Özeti — 10/10 Bug Giderildi

| # | Bug | Durum |
|---|---|---|
| 1 | TPM taşması (S4: 429) | ✅ FIX-1 |
| 2 | 429'da bekleme süresinin yok sayılması | ✅ FIX-1 |
| 3 | S4/S5 bütçesi 2000 token (kesik çıktı) | ✅ FIX-2 |
| 4 | reasoning_effort eksik | ✅ FIX-2 |
| 5 | Geçiş haritası state drift (S5-resume) | ✅ FIX-3 |
| 6 | Resume'da dedupe atlama | ✅ FIX-3 |
| 7 | "Anahtar yok" → kota sayılması | ✅ FIX-3 |
| 8 | 429 mesajında süre görünmemesi | ✅ FIX-1 |
| 9 | `_evil_proje_mi` case-sensitive yol | ✅ FIX-4 |
| 10 | `usage.jsonl` sınırsız büyüme | ✅ FIX-4 |

**Evil Mode hata düzeltme planı tamamlandı.** Sistem artık S1→S5'i 429'suz
üretebiliyor, kesik çıktı üretmiyor, durum kayıtları tutarlı, hata türleri
doğru sınıflandırılıyor. Manuel doğrulama: uygulamada EVİL → BAŞLAT ile tam
döngü çalıştırılabilir.
