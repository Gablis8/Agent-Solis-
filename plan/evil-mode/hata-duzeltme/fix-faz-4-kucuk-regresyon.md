# FIX FAZ 4 — Küçük İyileştirmeler + Tam Regresyon (Bug #9, #10)

**Durum:** ✅ TAMAM (12.11.2026) / **Şiddet:** 🟢 DÜŞÜK / **Önceki faz:** FIX-3 / **Sonraki:** yok (kapanış)

## Kapsam
| Bug | Başlık |
|---|---|
| #9 | `_evil_proje_mi` Windows'ta case-sensitive yol karşılaştırması |
| #10 | `usage.jsonl` sınırsız büyüyor |

---

## Bug #9 — Yol karşılaştırması (Windows)

**Belirti:** Nadiren proje bitişi/kapanış (Groq bildirimi) tetiklenmiyor.

**Kök neden (kod + mantık):** `desktop/bridge.py → _evil_proje_mi` içinde
`os.path.normpath(folder).startswith(kok)` kontrolü var; `normpath` büyük/küçük
harfi **düzeltmez**. Windows dosya sistemi case-insensitive olduğu için
`C:\Users\...` yerine `c:\users\...` gelen bir yol (farklı kaynaklardan
birleşince: config, dialog, os.listdir) karşılaştırmada eşleşmiyor →
`_evil_kapanis_baslat` / `_evil_proje_basarisiz` sessizce `return` ediyor.

**Etkilenen kod:** `desktop/bridge.py → _evil_proje_mi`.

### Düzeltme adımları
1. Her iki yolu `os.path.normcase(os.path.normpath(...))` ile normalize et.
2. `realpath` gerekiyorsa (junction/symlink) `os.path.realpath` ekle.
3. Self-test: farklı harf kasalarıyla yazılan aynı yolun eşleştiğini doğrula.

---

## Bug #10 — `usage.jsonl` büyümesi

**Belirti:** Her Groq çağrısı tek satır ekliyor; aylarca çalışan sistemde dosya
büyüyor (tek başına kritik değil; disk düzeni).

**Kök neden (kod):** `evil_groq_client._log_usage` yalnızca ekleme (`"a" modu`)
yapıyor; budama/rotasyon yok. `evil_state` günlük sayaç tutuyor ama usage
dosyasına uygulanmıyor.

### Düzeltme adımları
1. `_log_usage` yazmadan önce (ör. gün değişimi tespitinde) dosya boyutu/yaş
   kontrolü: > 2 MB veya > 30 günlük satır varsa son 10.000 satırı tutup kırp
   (atomik yazım: tmp + `os.replace`).
2. `evil_config`: `evil_usage_budama_satir` (varsayılan 10.000) ayarı.

---

## Tam Regresyon (bu fazın ana işi)
1. Evil Mode self-testleri (FIX-1..4 sonrası güncel haliyle): `evil_config`,
   `evil_groq_client`, `evil_research`, `evil_prompt`, `evil_state`,
   `evil_stages`, `evil_engine`.
2. Mevcut modül self-testleri: `config_manager`, `prompt_detector`,
   `memory_store`, `chat_service`, `service`, `gemini_key_pool`,
   `memory_embedder`, `desktop/bridge.py`.
3. `python -m compileall` tüm paket.
4. UI cross-check (DOM/fonksiyon/sinyal).
5. Senaryo kontrolleri:
   - Burst simülasyonu: S1→S5 tam koşu 429'suz (veya tek pencere beklemesiyle).
   - S3/S4/S5-only resume: state drift yok.
   - Anahtar yok → anında duruş.
   - Elle proje akışı (sohbet→plan→prompt→review) etkilenmemiş.
6. `durum-raporu.md` kapanış girdisi.

## Test Planı (offline)
1. `normcase` eşleşmesi (2 senaryo: farklı kasalar, junction'sız).
2. usage budama: 10.000+ satır yaz → kırpma sonrası ≤10.000; tmp artmaz.
3. FIX-1..3'ün tüm testleri yeşil.

## Kabul Kriterleri
- [ ] #9: farklı kasalı yollar eşleşiyor.
- [ ] #10: usage.jsonl sınırı aşmıyor.
- [ ] 16 hedeflik regresyon bataryası yeşil.
- [ ] Kapanış raporu yazıldı; kullanıcı onayı alındı.
