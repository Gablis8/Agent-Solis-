# Faz 5 — Uçtan Uca Akış (ajan → Gemini puanlama → gösterim)

**Durum:** ✅ TAMAM / **Önceki faz:** 4 / **Sonraki faz:** 6

## Amaç

Zincirin son halkasını bağlamak: `ANALİZ ET` → ajan (cmd) frontend/UI'yi okur →
`AGENT_TASK_DONE` → çıktı yakalanır → `imaj_scorer.score()` ile Gemini (flash-lite)
7 kategoride puanlar → sonuç sağ panelde kartlar + ham metin olarak gösterilir.

## Dosyalar

| Dosya | Değişiklik |
|---|---|
| `desktop/analyze_window.py` | `puanla()` saf yardımcı + `_calistir` puanlamayı zincire ekler + self-test |
| `frontend/js/analyze.js` | ham çıktı etiketi "Ham çıktı (Flash Lite)" olarak güncellendi |

## Adımlar

1. **`puanla(output, project_name)`** (saf, Qt'siz): ajan çıktısını `imaj_scorer.score()`
   ile puanlar ve birleşik sözlük döndürür. `text` = Flash Lite ham çıktısı (puanlama
   başarılıysa), aksi halde ajan çıktısı (ekranda her zaman bir şey gösterilir).
2. **`_calistir`** (worker): terminal çalışmıyorsa hata → `imaj_kopru.calistir()` ile
   ajan çıktısı → boşsa hata → `puanla()` → sonuca `marker_seen`/`timed_out` eklenir.
3. **Akış tamam:** `analizResult` sinyali → `analyze.js renderResult` → skor kartları
   (`categories`) + ham metin (`text`). Renderer Faz 4'te esnek yazıldığı için değişmedi.
4. **Best-effort:** puanlama istisna/başarısız olsa bile ajan çıktısı gösterilir; akış
   kırılmaz.

## Self-testler / Kontroller

- `python -m desktop.analyze_window` → `puanla` senaryoları: ayrıştırılmış puan,
  ayrıştırılamayan puan (düz metin), puanlama başarısız (ajan çıktısına düşer),
  puanlama istisnası (patlama yok).
- `python -m backend.imaj.imaj_scorer` + `imaj_kopru` + `imaj_prompt` (regresyon) → OK.
- `node --check frontend/js/analyze.js` → OK.
- `import desktop.bridge` / `desktop.analyze_window` → OK.

## Kabul Kriterleri

- [x] `ANALİZ ET` butonu tüm zinciri tetikliyor: ajan → puanlama → sonuç.
- [x] Puanlar (7 kategori, 10 üzerinden) ekranda istatistik olarak gösteriliyor.
- [x] Flash Lite'ın ham çıktısı ekranda görünüyor.
- [x] Puanlama başarısız olsa bile ajan çıktısı gösteriliyor (akış kırılmıyor).
- [x] Mevcut chat/Gemini/OpenCode zincirine dokunulmadı.

## Riskler

- Tekrar "ANALİZ ET" tıklanırsa ve OpenCode hâlâ meşgulse prompt araya girebilir →
  Faz 6'da `wait_until_idle` idle-kapısı eklenmesi önerilir (ana akıştaki gibi).
- Gemini kotası darsa `generate_chat_response` bekler (kritik çağrı) → kullanıcı
  tetikli olduğu için kabul edilebilir.
