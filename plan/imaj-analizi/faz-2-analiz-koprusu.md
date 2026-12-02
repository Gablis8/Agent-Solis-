# Faz 2 — İkinci Terminal + Analiz Köprüsü (`imaj_kopru`)

**Durum:** ✅ TAMAM / **Önceki faz:** 1 / **Sonraki faz:** 3

## Amaç

İmaj analizinin "ajana ulaşma" katmanını kurmak: analiz penceresindeki cmd'ye
(ikinci terminal, id=2) ajanı çağıran detaylı promptu yazan + `AGENT_TASK_DONE`
işaretini dinleyip çıktıyı yakalayan köprü. Ayrıca terminal katmanına ikinci
terminal desteği eklenir (ana OpenCode terminaline dokunulmaz).

## Dosyalar

| Dosya | Değişiklik |
|---|---|
| `backend/terminal_manager.py` | `TERM_ANALIZ = 2` sabiti + `TerminalManager(term_ids=...)` (geriye uyumlu) |
| `backend/imaj/imaj_kopru.py` | `analiz_prompu()` + `kontratli_prompt()` + `ImajKopru` sarmalayıcı + self-test |

## Adımlar

1. **İkinci terminal:** `terminal_manager.py`'ye `TERM_ANALIZ = 2` eklendi;
   `TerminalManager.__init__` artık `term_ids` alıyor (varsayılan `(TERM_OPENCODE,)`
   → mevcut davranış aynen korunur). Analiz penceresi (Faz 3) `term_ids=(TERM_ANALIZ,)`
   ile kendi terminalini açacak.
2. **Analiz promptu** (`analiz_prompu`): ajana "frontend/UI'yi oku; renk paleti,
   tipografi, düzen, bileşenler, genel estetik — somut/teknik anlat" talimatı
   verir; sonunda `AGENT_TASK_DONE` işaretini yazmasını ister.
3. **Köprü** (`ImajKopru`): mevcut `bridge_listener.OpenCodeBridge`'i id=2'ye bağlayan
   ince sarmalayıcı. `baslat()` promptu yazar (+Enter) ve sonucu bekler; `calistir()`
   normalize sözlük döner (`output`, `marker_seen`, `timed_out`). Echo-sleeve koruması,
   idle-kapısı, marker doğrulama ve timeout `OpenCodeBridge`'ten miras alınır.
4. **İzolasyon:** `imaj_kopru` Qt'ye ve `winpty`/`terminal_manager`'a bağımlı DEĞİL
   (test için `writer` callable'ı verilir).

## Self-testler / Kontroller

- `python -m backend.imaj.imaj_kopru` → prompt üretici kontrolleri + sahte writer ile
  uçtan uca köprü (echo + uzun çıktı + marker yakalama) + yanlış term_id yoksayma +
  stop/reset.
- `TerminalManager` varsayılanı yalnızca `TERM_OPENCODE` üretiyor; `term_ids=(TERM_ANALIZ,)`
  yalnızca analiz terminalini üretiyor (geriye uyumluluk doğrulandı).

## Kabul Kriterleri

- [x] `TERM_ANALIZ=2` eklendi; mevcut ana terminal (id=1) davranışı değişmedi.
- [x] `imaj_kopru` promptu yazıp `AGENT_TASK_DONE` dinliyor ve çıktıyı yakalıyor.
- [x] Echo-spoof koruması çalışıyor (prompt ekosundaki marker yoksayılıyor).
- [x] Self-test offline geçiyor; mevcut modüllere (chat/Gemini/OpenCode) dokunulmadı.

## Riskler

- `OpenCodeBridge` echo-sleeve eşiği, ajanın prompt ekosundan sonra yeterli çıktı
  üretmesini bekler → gerçek OpenCode çıktısı uzun olduğu için sorun değil; testte
  uzun sahte çıktı kullanıldı.
- `imaj_kopru` worker thread içinde çağrılmalı (`baslat` bloklar); Faz 5'te QThreadPool
  üzerinden çalıştırılacak.
