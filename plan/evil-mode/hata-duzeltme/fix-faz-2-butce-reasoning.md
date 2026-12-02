# FIX FAZ 2 — Aşama Bütçeleri + Reasoning + Kesik Yanıt (Bug #3, #4)

**Durum:** ✅ TAMAM (12.11.2026) / **Şiddet:** 🔴 KRİTİK + 🟠 YÜKSEK / **Önceki faz:** FIX-1 / **Sonraki:** FIX-3

## Kapsam
| Bug | Başlık |
|---|---|
| #3 | S4/S5 bütçesi 2000 token → kesik çıktı → doğrulama retry storm |
| #4 | Aşama çağrılarında `reasoning_effort` yok → thinking bütçeyi yiyor |

---

## Bug #3 — Aşama bütçesi yetersizliği

**Belirti:** S4 (16 bölümlük ürün tanımı) hiçbir zaman tam üretilemiyor; doğrulama
"eksik bölüm" diyor, 2 tekrar daha yapılıyor (her biri ~2.000 token) → rate limit
daha da kötüleşiyor. S5'te (9 bölüm, 700-1400 kelime) aynı risk.

**Kök neden (kod):**
- `evil_config.STAGE_MAX_TOKENS_DEFAULT = 2000` ve `evil_stages._cagri`
  **tüm aşamalara aynı** `max_tokens`'ı veriyor (aşama bazlı çarpan yok —
  planlandığı halde uygulanmamış).
- S4'ün 16 bölümlük çıktısı rahat 3.000-6.000 token (≈2.000-4.000 kelime);
  2.000 tokene sığmaz → model `finish_reason: "length"` ile **kesik** döner.
- Kesiklik tespit edilmiyor: `chat()` `finish_reason`'ı hiç çıkarmıyor;
  `_dogrula_s4` eksik bölüm görünce "eksik bolumler" geri bildirimiyle **aynı
  bütçeyle** tekrar deniyor → aynı şekilde kesiliyor → 3 başarısız istek = burst.
- `chat()`'teki boş-content genişletmesi bütçeyi ×4 (8.000) yapıyor — TPM penceresini
  tek istekte patlatan gereksiz büyük bir talep.

**Etkilenen kod:** `evil_config.py` (varsayılan), `evil_stages._cagri` /
`_asama_uret_impl`, `evil_groq_client.chat` / `_extract_content`.

### Düzeltme adımları
1. `evil_config.py`: aşama bazlı bütçe fonksiyonu —
   `get_evil_stage_max_tokens(asama)` → S1-S3: 4096, S4: 8192, S5: 8192
   (kullanıcı `evil_stage_max_tokens` ile tabanı yükseltebilir; asamalar çarpanla).
2. `evil_stages._cagri`: `max_tokens` hesabını aşama bazlı al.
3. `evil_groq_client.chat`:
   - `finish_reason`'ı çıkar (`_extract_finish_reason`); sonuç dict'ine ekle.
   - `finish_reason == "length"` → **doğrudan** bütçeyi büyüt (×2, üst sınır
     16.384) ve bir kez yeniden dene — validation retry'su harcamadan.
   - Boş-content genişletmesini ×4 yerine ×2 yap (8.000'lik tek istek TPM'yi
     boğmasın).
4. `evil_stages._asama_uret_impl`: doğrulama tekrarlarında (2 tekrar) art arda
   patlama yapmaması için aralarında 3 sn nefes (FIX-1'deki throttle ile birleşik).

---

## Bug #4 — `reasoning_effort` gönderilmemesi

**Belirti:** Çıktılar gereğinden kısa/boş; thinking tokenları bütçeyi yiyor.
Ölçüm: önemsiz bir istekte bile çıktı 1.150-1.930 token (büyük kısmı thinking).

**Kök neden (kod):** `evil_groq_client.chat()` `reasoning_effort` parametresini
destekliyor ama `evil_stages._cagri` **hiç göndermiyor** (yalnızca
`test_connection` "low" gönderiyor). `gpt-oss-120b` varsayılan reasoning eforuyla
çalışınca thinking tokenları `max_tokens` bütçesinden yiyor → content kısalıyor
veya boş kalıyor.

**Etkilenen kod:** `evil_stages._cagri` (çağrı parametreleri).

### Düzeltme adımları
1. `evil_stages._cagri`: tüm aşama çağrılarına `reasoning_effort="low"` gönder;
   S4 (en uzun/yapısal çıktı) için `"medium"` — `evil_config`'en ayarlanabilir
   (`evil_reasoning_effort`, varsayılan "low").
2. `_hakem_karari` (dedupe) gibi kısa çağrılarda "low" yeterli.
3. `evil_groq_client`: `reasoning_effort` yalnızca reasoning modellerine gider
   (mevcut `_supports_reasoning` korunur).

---

## Test Planı (offline)
1. Bütçe: S1 çağrısı 4096, S4/S5 çağrıları 8192 `max_tokens` alıyor (mock gövde).
2. `finish_reason=length` → bütçe ×2 ile 1 otomatik retry; ikinci kez length → hata.
3. Boş content → ×2 bütçe retry'su (mevcut testin çarpanı güncellenir).
4. `reasoning_effort` gpt-oss çağrısında `low`/`medium`, düz modelde yok.
5. Kesik-öncesi/sonrası doğrulama: kesik çıktı üretip retry'nin validation'sız
   doğrudan büyüme yaptığını doğrula (çağrı sayısı = 2).

## Kabul Kriterleri
- [ ] S4 gerçek çıktısı doğrulamayı ilk denemede (veya tek büyümeyle) geçiyor.
- [ ] Bir aşamanın toplam istek sayısı ≤ 3; burst yok.
- [ ] `reasoning_effort` aşama çağrılarında görünüyor.
- [ ] Mevcut self-testler yeşil.
