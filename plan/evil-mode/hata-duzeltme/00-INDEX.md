# Evil Mode — Hata Düzeltme Planı (Bug Fix) Dizini

> Kural: Her faz dosyasındaki adımlar sırayla yapılır. Faz bitince
> `durum-raporu.md` güncellenir ve kullanıcıdan ONAY beklenir.
> Onaysız yeni faza geçilmez. Kritik bug'lardan başlanır.

## Bug Tablosu (şiddet sırasıyla)

| # | Şiddet | Bug | Belirti | Fix Faz |
|---|---|---|---|---|
| 1 | 🔴 KRİTİK | TPM penceresi bilinçli yönetilmiyor (S1-S3 burst → S4'te taşma) | Her koşuda S4: 429 | FIX-1 |
| 2 | 🔴 KRİTİK | 429'da Retry-After/reset süresi yok sayılıyor; sabit 60 sn backoff | Tekrar denemeler de 429 → döngü durur | FIX-1 |
| 3 | 🔴 KRİTİK | S4/S5 bütçesi 2000 token (16/9 bölümlük çıktı sığmaz) → kesik → retry storm | S4 asla tam üretilemiyor | FIX-2 |
| 4 | 🟠 YÜKSEK | Aşama çağrılarında `reasoning_effort` yok → thinking bütçeyi yiyor | Verimsiz/boş çıktı, ek retry | FIX-2 |
| 5 | 🟠 YÜKSEK | Durum geçiş haritası bug'ı (S5-resume → state drift) | Panelde yanlış durum; yanlış resume | FIX-3 |
| 6 | 🟡 ORTA | Resume'da S2 çalışırken dedupe atlanıyor | Benzer fikir tekrar üretilebilir | FIX-3 |
| 7 | 🟡 ORTA | "Anahtar yok" hatası kota sayılıyor (`skipped` aşırı yükü) | Anahtar eksikken 5 anlamsız tekrar | FIX-3 |
| 8 | 🟢 DÜŞÜK | 429 mesajında bekleme süresi görünmüyor | Teşhis zor | FIX-1 |
| 9 | 🟢 DÜŞÜK | `_evil_proje_mi` Windows'ta case-sensitive yol karşılaştırması | Nadiren kapanış tetiklenmez | FIX-4 |
| 10 | 🟢 DÜŞÜK | `usage.jsonl` sınırsız büyüyor | Disk | FIX-4 |

## Kök Neden Kanıtı (ölçüm — 12.11.2026, gerçek Groq hesabı)

Gerçek API yanıt başlıkları (`x-ratelimit-*`):

| Ölçüm | Değer |
|---|---|
| Token limiti (dakika) | **8.000 token/dk** (yürüyen pencere) |
| İstek limiti | 1.000/gün |
| Tek çağrı tüketimi | ~90 girdi + **1.150–1.930 çıktı** (reasoning dahil) |
| 4 çağrı sonrası kalan | 8.000 → **2.952** (≈1 dakika içinde) |
| Pencere sıfırlanma | `reset-tokens: 3–37 sn` |

**Süreç:** S1+S2+S3 arka arkaya ≈ 7-8K token yakar → pencere S4'ten önce dolar →
S4 pencere dolu girer → **her koşuda S4: 429**. Katalizörler: 2000 token'lık
aşama bütçesi (S4'ün 16 bölümlük belgesi sığmaz → kesik → 2 tekrar → burst) ve
aşama çağrılarında `reasoning_effort` olmaması (thinking bütçeyi yer).

## Fazlar

| Faz | Dosya | Kapsam | Durum |
|---|---|---|---|
| FIX-1 | `fix-faz-1-rate-limit.md` | Bug #1, #2, #8 — TPM takibi + 429 bekleme + teşhis mesajı | ✅ TAMAM |
| FIX-2 | `fix-faz-2-butce-reasoning.md` | Bug #3, #4 — aşama bütçeleri + reasoning_effort + kesik yanıt | ✅ TAMAM |
| FIX-3 | `fix-faz-3-akis-dogrulugu.md` | Bug #5, #6, #7 — geçiş haritası + dedupe + hata ayrımı | ✅ TAMAM |
| FIX-4 | `fix-faz-4-kucuk-regresyon.md` | Bug #9, #10 — normcase + usage budama + tam regresyon | ✅ TAMAM |

**HATA DÜZELTME PLANI TAMAMLANDI — 10/10 bug, 4/4 faz.**

## Dosyalar

- `fix-faz-N-*.md` — her bug'ın kök nedeni, kod konumu, düzeltme adımları, test planı
- `durum-raporu.md` — güncel ilerleme kaydı (faz sonunda güncellenir)

## Dokunulacak Dosyalar (tahmini)

```
backend/evil/evil_groq_client.py   # FIX-1, FIX-2, FIX-4
backend/evil/evil_stages.py        # FIX-2, FIX-3
backend/evil/evil_state.py         # FIX-3
backend/evil/evil_engine.py        # FIX-1 (backoff birleştirme), FIX-4
backend/evil/evil_config.py        # FIX-2 (bütçe ayarları)
desktop/bridge.py                  # FIX-4 (normcase)
```

Mevcut Agent Solis akışına (Gemini/OpenCode zinciri) dokunulmaz.
