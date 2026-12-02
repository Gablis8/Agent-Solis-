# Faz 5 — UI: Kırmızı "EVİL" Butonu + Kontrol Paneli

**Durum:** ✅ TAMAM (12.11.2026) / **Önceki faz:** 4 / **Sonraki faz:** 6

## Amaç
Topbar'a (PROJE KLASÖRÜ SEÇ / API GİR butonlarının olduğu satıra) **kırmızı "EVİL" butonu**
eklemek; açılacak panelde Evil Mode başlat/durdur/duraklat, durum, fikir listesi, ayarlar
ve canlı izleme olsun.

## Dosyalar
| Dosya | Değişiklik |
|---|---|
| `frontend/index.html` | topbar'a `#evil-btn` (index.html:65-72 satırındaki buton satırına) + `#evil-modal` (Hatırladıklarım modalı kalıbı, index.html:194-243) |
| `frontend/css/style.css` | `.btn-evil` kırmızı stil (API GİR butonu kalıbı) |
| `frontend/js/app.js` | ref'ler, `openEvilModal/closeEvilModal`, render + event bloğu, sinyal bağlantıları (app.js:1447-1456 kalıbı) |
| `desktop/bridge.py` | `evilStart/evilPause/evilStop/evilStatus/evilSaveSettings` slotları (`_Task` kalıbı bridge.py:64-87) + `evilStatusChanged(str)` / `evilLog(str)` sinyalleri |

## Adımlar
1. **Buton:** topbar'a `<button id="evil-btn" class="btn-evil">EVİL</button>`; kırmızı
   (`#c0392b` tonu), hover koyulaşır; tıklayınca `#evil-modal` açılır.
2. **Modal içeriği:**
   - Durum chip'i (aktif aşama + renkli rozet) — `showReviewStatus` kalıbı (app.js:1145).
   - Butonlar: `BAŞLAT` / `DURAKLAT` / `EVİL MODU DURDUR` (duruncaya kadar kırmızı onaylı).
   - Aktif fikir kartı: NNN-slug, aşama ilerlemesi (S1..S7), son güncelleme.
   - Fikir listesi: durum rozetleri (tamamlandı/hatalı/devam) — `fikir-indeksi.json`'dan.
   - Canlı izleme logu: `evilLog` sinyali → zaman damgalı satırlar (`appendTrace`
     kalıbı app.js:1071).
   - Ayarlar: Groq anahtarı (`evil_groq_api_key`, maskeleme), model ID, proje kökü,
     "opencode otomatik aç" anahtarı, günlük limit.
3. **Bridge slotları:** `evilStart` → engine worker'ı başlatır; `evilStop` → kill-switch
   (interruptible bekleme kesilir); `evilStatus` → `state.json` özeti JSON olarak;
   `evilSaveSettings` → `evil_config` yazımı.
4. Sinyaller worker thread'den güvenli yayınlanır (Qt queued connection; mevcut
   `agentTrace` kalıbı bridge.py:445).

## Self-testler / Kontroller
1. `py_compile` temiz; app.js'de referans kırığı yok (manuel tarama).
2. Buton modal aç/kapa; başlat/durdur butonları doğru slotlara gidiyor.
3. Durum sinyali → chip güncelleniyor; log satırları panele akıyor.
4. Ayarlar kaydet → `config.json`'da `evil_*` alanları güncelleniyor.

## Kabul Kriterleri
- [ ] Kırmızı EVİL butonu topbar'da görünür ve modalı açıyor.
- [ ] Panelden başlat/duraklat/durdur çalışır; durum canlı güncellenir.
- [ ] Groq anahtarı panelden girilip kaydedilebiliyor (maskeli görünüm).
- [ ] Mevcut paneller (hafıza, API, review) etkilenmemiş.

## Riskler
- Mevcut self-testlerin bridge eklemelerinden etkilenmesi → yeni slotlar sinyal-güvenli
  kalıpta eklenir, var olan slotlara dokunulmaz.
