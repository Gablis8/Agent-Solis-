# FIX FAZ 1 — Rate Limit Yönetimi (Bug #1, #2, #8)

**Durum:** ✅ TAMAM (12.11.2026) / **Şiddet:** 🔴 KRİTİK / **Sonraki faz:** FIX-2

## Kapsam
| Bug | Başlık |
|---|---|
| #1 | TPM penceresi bilinçli yönetilmiyor → her koşuda S4: 429 |
| #2 | 429'da Retry-After/reset süresi yok sayılıyor; sabit backoff |
| #8 | 429 mesajında bekleme süresi görünmüyor (teşhis zorluğu) |

---

## Bug #1 — TPM taşması

**Belirti:** Her S1-S5 koşusunda S4 aşaması `Groq rate limit (429)` ile düşüyor.

**Kök neden (kod):** `evil_groq_client.chat()` her çağrıda Groq'un döndürdüğü
`x-ratelimit-remaining-tokens` / `x-ratelimit-reset-tokens` başlıklarını **okumuyor**
(`_post` başlıkları döndürüyor ama yalnızca `_retry_after` için kullanılıyor).
`evil_stages._asama_uret_impl` S1→S2→S3'ü art arda, bekleme olmadan çalıştırıyor.
Groq free tier `openai/gpt-oss-120b` limiti **8.000 token/dk** (yürüyen pencere);
her aşama çağrısı thinking dahil ~1.300-2.500 token yakıyor. S1+S2+S3 ≈ 7-8K
token → pencere S4'ten önce doluyor → S4 429 yiyor.

**Kanıt (ölçüm):** 4 çağrıda `remaining-tokens: 8000 → 2952`; çağrı başına çıktı
1.150-1.930 token; `reset-tokens: 3-37 sn`.

**Etkilenen kod:**
- `backend/evil/evil_groq_client.py` → `chat()` yanıt başlıklarını yok sayıyor
- `backend/evil/evil_stages.py` → `_asama_uret_impl` / `_fikir_kosu` aşamaları arka arkaya çağırıyor

### Düzeltme adımları
1. `evil_groq_client.py`:
   - Yanıt başlıklarından `_rate_limit(headers)` yardımcı fonksiyonuyla
     `kalan_token`, `kalan_istek`, `sifirlanma_sn` çıkar (parse güvenli; başlık yoksa None).
   - `chat()` **çağrı öncesi** proaktif kontrol: tahmini ihtiyaç (girdi + `max_tokens`)
     kalan token'dan büyükse `sifirlanma_sn + 1` kadar **interruptible** bekle
     (`bekleme_durumu` deseni; iptal edilebilir).
   - Yanıt sonrası rate-limit bilgisini `_done` alanlarına ekle (`rate_limit` dict)
     ki engine/istatistik görebilsin.
2. `evil_stages.py`:
   - Aşamalar arası **minimum aralık** (varsayılan 3 sn): `_cagri` çağrı öncesi
     `evil_engine`/yerel throttle ile bekle (son çağrı zamanını modülde tut).
3. `evil_config.py`: `evil_arasira_bekleme_sn` (varsayılan 3) ayarı ekle.

---

## Bug #2 — 429'da bekleme süresinin yok sayılması

**Belirti:** 429 sonrası döngü 60 sn'de tekrar deniyor; pencere henüz açılmamışsa
yine 429 → 5 deneme → "Kota deneme limiti doldu" → döngü duruyor.

**Kök neden (kod):**
- `evil_groq_client.chat()` 429'da **anında** `skipped=True` dönüyor; Retry-After
  başlığı yalnızca hata *metnine* yazılıyor, beklemek için kullanılmıyor.
- `evil_engine.dongu_karari` sabit üstel backoff (60→600 sn) uyguluyor ama Groq'un
  söylediği süreyi (Retry-After başlığı / gövdedeki "Please try again in Xm Ys")
  hesaba katmıyor → bazen gereğinden erken deniyor.

**Etkilenen kod:** `evil_groq_client.chat()` (429 dalı), `evil_engine.dongu_karari` +
`kota_bekleme_suresi`, `desktop/bridge.py → deliverEvilCycleResult` (backoff ataması).

### Düzeltme adımları
1. `evil_groq_client.py`:
   - `_retry_after_saniye(headers, raw)` yardımcı: Retry-After başlığı + gövdedeki
   `try again in (\d+)m(\d+)s|(\d+)s` kalıbından saniye çıkar.
   - 429'da bu süre kadar **interruptible** bekle + en fazla 1 kez yeniden dene;
   sonra `skipped=True` dön ama `retry_after_sn` alanını ekle (Bug #8).
2. `evil_engine.py`: `dongu_karari`'ya `retry_after_sn` parametresi ekle;
   bekleme süresi = `max(retry_after_sn, kota_bekleme_suresi(deneme))`.
3. `desktop/bridge.py`: `deliverEvilCycleResult` kota yolunda `retry_after_sn`'i
   `dongu_karari`'ya geçir.

---

## Bug #8 — 429 mesajında süre görünmemesi

**Belirti:** Kullanıcı "Groq rate limit (429)." görüyor; ne kadar bekleyeceğini bilmiyor.

**Kök neden:** 429 hata metni yalnızca `Retry-After` başlığı varsa süre ekliyor;
Groq'un gövdedeki "Please try again in ..." metni atılıyor (diğer hatalara eklenen
`_govde_parca` 429 mesajında kullanılmıyor).

### Düzeltme adımları
1. 429 hata mesajını şu kalıba getir:
   `Groq rate limit (429) — yaklaşık Xs sonra tekrar denenecek. Yanıt: <gövde parçası>`.

---

## Test Planı (offline self-test — `evil_groq_client` + `evil_engine` + `evil_stages`)
1. `_rate_limit` başlık parse'ı (tam/yarım/başlıksız durumlar).
2. Proaktif throttle: az kalan token ile çağrının bekleme yaptığı (sahte saat).
3. 429 + Retry-After=7 → 7 sn bekleme + 1 retry; ikinci 429 → `skipped=True` +
   `retry_after_sn=7` + mesajda süre.
4. 429 gövdesindeki "try again in 2m30s" → 150 sn doğru çıkarılıyor.
5. `dongu_karari(..., retry_after_sn=150)` → `bekle_sn >= 150`.
6. Aşamalar arası minimum aralık (çağrı zaman damgaları arası ≥3 sn).

## Kabul Kriterleri
- [ ] Burst simülasyonunda S4 çağrısı, pencere doluysa bekleme sonrası geçiyor (429'suz).
- [ ] 429 alan döngü, Groq'un istediği süre kadar bekleyip yeniden deniyor; döngü gereksiz durmuyor.
- [ ] 429 mesajında bekleme süresi görünüyor.
- [ ] Mevcut self-testler yeşil.
