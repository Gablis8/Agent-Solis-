# FIX FAZ 2 — Yarım Proje Koruması (Bug #2)

**Durum:** ⚠️ KISMEN GERİ ALINDI (13.11.2026) / **Şiddet:** 🔴 KRİTİK / **Önceki faz:** FIX-1 / **Sonraki:** FIX-3

> **GÜNCELLEME (13.11.2026 — kullanıcı kararı):** Bu fazdaki ENGELLEME
> davranışları geri alındı: BAŞLAT artık yarım/bitmemiş proje olsa bile
> **her zaman yeni fikir bulur ve yeni projeye sessizce geçer**. Klasör
> değişimi/oturum kesilmesi kabul edildi; kesilen projeye yalnızca
> "ARAYA GİRDİ" notu düşülür ve GELİŞTİRMEYE DEVAM ET ile sürdürülebilir.
> Gereksinim §9'daki "izinsiz müdahale edilmez" kuralı bilinçli esnetildi.
> FIX-1 (devam zinciri kurtarması) ve FIX-3 (kurtarma listesi/düğmesi) korundu.

## Kapsam
Geliştirme sürerken yeni döngü/teslim/klasör değişiminin engellenmesi.

---

## Bug #2 — Geliştirmeyi bölen yeni döngü

**Belirti:** 001 hâlâ kodlanırken (dosyalar 20:20-20:22'de yazıldı) 002 üretime
başladı (20:18:56) ve 20:23'te teslim edilince **proje klasörü değişti →
001'in OpenCode oturumu ve yoldaki "Devam et" cevabı öldürüldü**
(log: `Proje değişimi: bekleyen sohbet sonucu yoksayildı`).

**Kök neden (kod):**
- `desktop/bridge.py → evilStart` yalnızca `self._evil_calisiyor` bayrağına
  bakıyor; döngü döngü bittiğinde bu bayrak False olur. Durum
  `gelistirme_uygulamada` iken bile yeni döngü başlatılabiliyor.
- `evilLaunchProject` → `_do_switch_project_folder` koşulsuz terminali
  yeniden başlatıyor + yoldaki sohbet sonuçlarını bastırıyor
  (`_suppress_chat_result`) — devam eden geliştirmeyi sessizce kesiyor.
- Köprüde "geliştirme sürüyor mu?" koruması yok (gereksinim §9: mevcut
  projelere izinsiz müdahale edilmemeli).

**Etkilenen kod:** `desktop/bridge.py` (`evilStart`, `evilLaunchProject`),
`backend/evil/evil_stages.py` (`asamalari_uret` girişi).

### Düzeltme adımları
1. `desktop/bridge.py → evilStart`: başlangıçta durum kontrolü —
   `evil_state.durumu_yukle()["durum"] == gelistirme_uygulamada` İSE
   döngü başlatma; bunun yerine:
   - `evilLog` + `evilStatusChanged` ile "001-… geliştiriliyor; bitmesini
     bekle veya GELİŞTİRMEYE DEVAM ET / ATLA kullan" mesajı.
   - UI'dan gelen açık onay (`evilStart(force=True)` payload'ı) varsa devam
     edilebilir — ama bu, önceki geliştirmeyi bitirme/atla sorumluluğuyla.
2. `evilLaunchProject`: aynı durum kontrolü — `gelistirme_uygulamada` iken
   otomatik teslim reddedilir (panelde onaylı geçiş dışında).
3. `backend/evil/evil_stages.asamalari_uret`: başlangıçta durum
   `gelistirme_uygulamada` ise üretim başlatma (çift koruma).
4. `_do_switch_project_folder`'a `devam_eden_is` bilgisi: geçiş öncesi
   yoldaki `_chat_inflight`/`_forwarding` varsa trace'e "devam eden iş
   kesildi" uyarısı yazılır (şeffaflık).

### Test Planı (offline)
1. `gelistirme_uygulamada` iken `evilStart` → döngü BAŞLAMAZ, açıklayıcı log.
2. Aynı durumda `evilLaunchProject` → reddedilir; proje klasörü değişmez.
3. `force=True` onayı ile geçiş mümkün (manuel müdahale yolu).
4. `prompt_hazir`/`tamamlandi` gibi diğer durumlarda engel YOK.

## Kabul Kriterleri
- [ ] Geliştirme sürerken hiçbir otomatik yolla klasör değişmiyor/terminal
      yeniden başlamıyor.
- [ ] Kullanıcı onaylı müdahale yolu çalışıyor.
- [ ] Mevcut self-testler yeşil.
