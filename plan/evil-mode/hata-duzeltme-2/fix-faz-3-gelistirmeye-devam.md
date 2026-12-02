# FIX FAZ 3 — "GELİŞTİRMEYE DEVAM ET" Kurtarma (Bug #3)

**Durum:** ✅ TAMAM — davranış güncellendi (13.11.2026) / **Önceki faz:** FIX-2 / **Sonraki:** FIX-4

> **GÜNCELLEME (13.11.2026 — kullanıcı kararı):** GELİŞTİRMEYE DEVAM ET artık
> **engel değil, seçenek**: BAŞLAT her zaman yeni projeye başlar; yarım projeler
> panelde listelenmeye devam eder ve istenirse bu düğmeyle sürdürülür.

## Kapsam
Yarım kalmış (planı bitmemiş) projeleri kaldığı yerden sürdürme yolu.

---

## Bug #3 — Kurtarma yolu yok

**Belirti:** Planı 1/3'te kalmış proje öylece duruyor; BAŞLAT'a basınca sistem
yeni fikir üretiyor. Kullanıcı "devam et" diyemiyor.

**Kök neden (kod):**
- `evil_stages.asamalari_uret`'in resume mekanizması yalnızca **S1-S5 üretimi**
  yarım kalan fikirlerle ilgili (`_yarim_fikir_klasoru`). Teslim edilmiş ama
  geliştirmesi bitmemiş projeler için bir devam yolu yok.
- Oysa veri tam: `memory.db` içinde o projenin `plans` kaydı
  (`parts: 3, current_part: 2, status: active`) + `steps` geçmişi var;
  `chat_service` "Devam et" ile kaldığı yerden sürdürebilir.
- UI'da da böyle bir düğme/aksiyon yok.

**Etkilenen kod:** `backend/evil/evil_engine.py` (tespit), `desktop/bridge.py`
(slot), `frontend/js/app.js` + `index.html` (düğme), `backend/service.py`
(yardımcı sorgu).

### Düzeltme adımları
1. `backend/evil/evil_engine.py`:
   - `yarim_gelistirme_bul() -> liste`: Evil proje klasörlerini tarar; hafızada
     planı `active` ve `current_part < parts` olan projeleri döndürür
     (`{klasor, slug, parca: "2/3"}`). Memory sorgusu `service` üzerinden
     (memory_store'da `get_plan` zaten var).
2. `desktop/bridge.py`:
   - Yeni slot `evilResumeDevelopment(payload)`: klasörü seçer →
     `_do_switch_project_folder` (FIX-2 koruması bu slotu engellemez; bu bilinçli
     devam yoludur) → terminali kurar → gerekirse `opencode`'u başlatır
     (Faz 4'teki `evilLaunchProject` mekanizması) → sohbete **"Devam et. Otomatik
     modda sıradaki adımı üret."** gönderir (FIX-1'in yeniden deneme güvencesiyle).
   - `evilStatus` paketine `yarim_projeler` alanı eklenir.
3. `frontend`: panelde "Geliştirme Bekleyenler" listesi + her satırda
   **GELİŞTİRMEYE DEVAM ET** düğmesi; FIX-2 koruma mesajında da bu yol
   gösterilir ("devam etmek için: GELİŞTİRMEYE DEVAM ET").
4. `evilStart` davranışı: `yarim_gelistirme_bul()` doluysa yeni fikir üretmeden
   kullanıcıyı bu listeye yönlendiren uyarı verir (FIX-2 ile birlikte).

### Test Planı (offline)
1. Plan `parts:3, current_part:2` + klasör → `yarim_gelistirme_bul` buluyor.
2. `evilResumeDevelopment`: klasör geçişi + "Devam et" gönderimi tetikleniyor
   (stub test; mevcut `_do_switch_project_folder` kurgu testi kalıbı).
3. Tamamlanmış projeler (current_part >= parts) listelenmiyor.
4. Hafızasız/bozuk projeler sessizce atlanıyor.

## Kabul Kriterleri
- [ ] Yarım kalan proje panelde görünüyor ve tek düğmeyle sürüyor.
- [ ] Devam, FIX-1'in yeniden deneme güvencesiyle çalışıyor.
- [ ] Mevcut self-testler yeşil.
