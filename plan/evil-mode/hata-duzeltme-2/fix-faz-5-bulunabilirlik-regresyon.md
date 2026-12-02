# FIX FAZ 5 — Bulunabilirlik + Tam Regresyon (Bug #5)

**Durum:** ✅ TAMAM (12.11.2026) / **Şiddet:** 🟢 DÜŞÜK / **Önceki faz:** FIX-4 / **Sonraki:** yok (kapanış)

## Kapsam
Üretilen projelerin kolay bulunması + düzeltme setinin tam regresyonu.

---

## Bug #5 — Projeler "kayıp" görünüyor

**Belirti:** Kullanıcı üretilen projeyi bulamadı ("proje yok dosya yok").
Oysa dosyalar yerinde:
`C:\Users\harua\Documents\AgentSpace-Evil\projeler\001-ai-fusion\` (kod dahil),
`…\002-all-in-one-ai-hub\` (dokümanlar).

**Kök neden (kod + ortam):**
- Panel fikir listesinde yalnızca `slug` görünüyor; **tam yol gösterilmiyor** ve
  klasörü açacak bir düğme/aksiyon yok.
- Bilgisayarda "Belgeler" klasörü OneDrive'a yönlendirilmiş olabilir; o durumda
  `~\Documents\AgentSpace-Evil` (yerel) Explorer'ın "Belgeler" görünümünde
  görünmez — kullanıcı doğal olarak bulamıyor.
- Teslim mesajında ("Üretim tamam; teslim: 001-ai-fusion") tam yol yok.

**Etkilenen kod:** `desktop/bridge.py` (`evilStatus` paketi, yeni slot),
`frontend/js/app.js` + `index.html` (yol gösterimi + düğme).

### Düzeltme adımları
1. `desktop/bridge.py`:
   - `evilStatus` paketine aktif fikir + fikir listesi için **tam yollar** ekle.
   - Yeni slot `evilOpenFolder(path)`: güvenlik kontrolü — yol
     `evil_state.projeler_koku()` altında olmalı (normcase/realpath ile,
     FIX-4'teki `_evil_proje_mi` kalıbı) → `os.startfile(path)` ile açılır.
   - Teslim mesajına tam yol eklensin (`evilLog`/`evilCycleResult` metni).
2. `frontend`: panelde
   - Ayarlar bölümünde "Proje kökü" olarak tam yol görünür.
   - Fikir satırlarında yolun son iki bileşeni + her satırda **KLASÖRÜ AÇ**
     düğmesi; aktif fikir kartında tam yol.
3. (Opsiyonel, küçük) İlk açılışta proje kökü farklı bir yerdeyse panelde
   bilgi notu.

---

## Tam Regresyon (bu fazın ana işi)
1. Evil suite self-testleri: `evil_config`, `evil_groq_client`, `evil_research`,
   `evil_prompt`, `evil_state`, `evil_stages`, `evil_engine`.
2. Mevcut modül self-testleri: `config_manager`, `prompt_detector`,
   `memory_store`, `chat_service`, `service`, `gemini_key_pool`,
   `memory_embedder`, `desktop/bridge.py`.
3. `python -m compileall` tüm paket.
4. UI cross-check (DOM/fonksiyon/sinyal).
5. Senaryo kontrolleri:
   - "Devam et" 503 simülasyonu → FIX-1 kurtarması çalışıyor.
   - `gelistirme_uygulamada` iken yeni döngü engelli (FIX-2).
   - Yarım proje → GELİŞTİRMEYE DEVAM ET (FIX-3).
   - S5 sızıntısı yakalanıyor (FIX-4).
   - KLASÖRÜ AÇ güvenlik kontrolü (yalnızca kendi kökünde).
6. `durum-raporu.md` kapanış girdisi.

## Test Planı (offline)
1. `evilOpenFolder`: kök dışına çıkış REDDEDİLİYOR; iç geçerli yolda
   `startfile` çağrılıyor (mock).
2. `evilStatus` paketinde yollar tam görünüyor.
3. Tüm regresyon bataryası yeşil.

## Kabul Kriterleri
- [ ] Panelde her projenin tam yolu görünüyor ve KLASÖRÜ AÇ çalışıyor.
- [ ] 16+ hedeflik regresyon bataryası yeşil.
- [ ] Kapanış raporu yazıldı; kullanıcı onayı alındı.
