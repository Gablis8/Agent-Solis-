# Faz 6 — Regresyon + Kapanış

**Durum:** ✅ TAMAM / **Önceki faz:** 5 / **Sonraki faz:** — (özellik tamamlandı)

## Amaç

Özelliğin son fazı: (1) tekrar "ANALİZ ET" senaryosunda OpenCode meşgulse promptun
araya girmesini önleyen **idle-kapısı**nı eklemek, (2) tüm modüllerin regresyonunu
toplu doğrulamak ve (3) kapanışı yapmak.

## Dosyalar

| Dosya | Değişiklik |
|---|---|
| `backend/imaj/imaj_kopru.py` | `baslat()` içine `wait_until_idle()` idle-kapısı |
| `backend/imaj/__init__.py` | docstring son duruma getirildi |

## Adımlar

1. **İdle-kapısı:** `ImajKopru.baslat()` artık promptu yazmadan önce
   `wait_until_idle()` çağırır (ana akıştaki `_run_agent_forward` ile aynı davranış):
   OpenCode hâlâ veri üretiyorsa boşta duruma geçmesi beklenir; aşılırsa yine gönderilir
   (kilitlenme yok). İlk analizde terminal boşta olduğu için anında geçer.
2. **Regresyon:** tüm self-testler + derleme + JS sözdizimi toplu çalıştırıldı.

## Regresyon Sonuçları (26.11.2026)

| Test | Sonuç |
|---|---|
| `python -m backend.imaj.imaj_prompt` | ✅ |
| `python -m backend.imaj.imaj_scorer` | ✅ |
| `python -m backend.imaj.imaj_kopru` | ✅ (idle-kapısı dahil) |
| `python -m desktop.analyze_window` | ✅ (`puanla` senaryoları) |
| `python -m backend.prompt_detector` | ✅ (mevcut, bozulmadı) |
| `py_compile` (tüm değişen .py) | ✅ |
| `node --check analyze.js` + `app.js` | ✅ |

## Kabul Kriterleri

- [x] Tekrar "ANALİZ ET"te OpenCode meşgulse prompt araya girmiyor (idle-kapısı).
- [x] Mevcut modüller (prompt_detector vb.) bozulmadı.
- [x] Tüm yeni modüllerin self-testi offline geçiyor.
- [x] Mevcut chat → Gemini → OpenCode → AGENT_TASK_DONE zincirine dokunulmadı.

## Kapanış Özeti

Özellik tamamlandı. Kullanıcı deneyimi:

1. Ana ekran sağ-alt **"ANALİZ ET"** → ayrı **İmaj Analizi** penceresi açılır.
2. Soldaki cmd'de kullanıcı ajanını **elle** açar (örn. `opencode`).
3. Sağdaki beyaz panelde **"ANALİZ ET"** → sistem ajanı çağırır (frontend/UI'yi okutur),
   `AGENT_TASK_DONE` bekler, çıktıyı **mevcut kayıtlı Gemini (flash-lite)** ile
   **7 kategoride 10 üzerinden** puanlar.
4. Sonuç: skor kartları (Güven, Ulaşılmazlık, Erişilebilirlik, Kalite Algısı,
   Modernlik, Profesyonellik, Tutarlılık) + Flash Lite ham çıktısı ekranda gösterilir.
5. Şu an **geliştirme önerisi sunulmaz** (yalnızca puanlama) — istenirse sonraki iş.

## Bilinen Sınırlar / Sonraki Olası İşler

- Geliştirme önerisi üretimi (kullanıcı "şu anlık yok" dedi).
- Skor geçmişi / karşılaştırma (her analiz kaydının tutulması).
- Puanlama kategorilerinin panelden özelleştirilmesi.
