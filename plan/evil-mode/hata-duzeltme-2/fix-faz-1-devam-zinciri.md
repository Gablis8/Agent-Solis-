# FIX FAZ 1 — "Devam Et" Zinciri Sağlamlığı (Bug #1)

**Durum:** ✅ TAMAM (12.11.2026) / **Şiddet:** 🔴 KRİTİK / **Sonraki faz:** FIX-2

## Kapsam
Planın sonraki parçalarını isteyen "Devam et" adımının başarısızlıkta kaybolmaması.

---

## Bug #1 — Devam zinciri kırılgan

**Belirti:** 3 parçalık planın sadece 1. parçası (arayüz) yapıldı; çekirdek
mantık/backend hiç yazılmadı. Proje "tek promptla yapılmış" gibi görünüyor.

**Kök neden (kod + kanıt):**
- `desktop/bridge.py → deliverAgentForwardResult`: adım `marker_seen` ile
  bitince `_advance_plan_progress()` + `_continue_autonomous()` çağrılır.
- `_continue_autonomous`: `chatSend(AUTO_CONTINUE_MESSAGE)` ("Devam et...")
  ile **TEK** bir Gemini çağrısı yapar. Bu çağrının başarısız olması için
  **yeniden deneme mekanizması YOK**.
- Kanıt (canlı): hafızada `request: "Devam et. Otomatik modda sıradaki adımı
  üret."` var ama **cevap kaydı yok**; logda 20:23:03-20:23:42 arası üç kez
  `Gemini chat request failed (ServerError): 503 UNAVAILABLE` ("model yüksek
  talep altında"). `deliverChatResult` hata yolunda yalnızca panele hata
  yazar; zincir sessizce ölür.
- `chat_service` tarafı sağlam (plan `parts: 3, current_part: 2` kayıtlı);
  sorun tamamen bu tek-nokta-arızasında.

**Etkilenen kod:**
- `desktop/bridge.py` → `_continue_autonomous`, `deliverChatResult` (hata yolu)
- `backend/evil/evil_engine.py` → `dongu_karari` (yeni olay: `devam_basarisiz`)

### Düzeltme adımları
1. `desktop/bridge.py`:
   - `_continue_autonomous` gönderimini takip edilebilir yap:
     `self._devam_tekrar = 0` sayacı + `self._devam_beklemede` durumu.
   - `deliverChatResult` hata yolunda: `self._last_chat_text == AUTO_CONTINUE_MESSAGE`
     ise (yani devam adımıysa) **otomatik yeniden dene**:
     - 4 denemeye kadar; geri çekilme 20 → 40 → 80 → 160 sn (interruptible
       `evil_engine.bekleme_durumu` deseni; `_evil_iptal_mi` ile kill-switch uyumlu).
   - Denemeler tükenirse: durum `devam_bekliyor` olarak kaydedilir,
     `evilLog` + `agentTrace` ile "Geliştirme devamı bekliyor — GELİŞTİRMEYE
     DEVAM ET ile sürdürülebilir" bildirimi; döngü yeni fikir üretmez.
2. `backend/evil/evil_engine.py`: `dongu_karari`'ya `"devam_basarisiz"` olayı →
   "durdur" (yeni fikir yok; FIX-3'teki DEVAM ET yolu işaret edilir).
3. `evil_state`: yeni durum gerekmez; `00-durum.md`'ye "DEVAM BEKLİYOR" notu
   (yardımcı: `proje_durumu_yaz`).

### Test Planı (offline)
1. "Devam et" başarısız → 4 otomatik yeniden deneme (sahte zaman; aralıklar 20/40/80/160).
2. 2. denemede başarı → adım 2 normal üretiliyor (retry'lar sayacı sıfırlıyor).
3. Denemeler tükenince: `devam_bekliyor` kaydı + yeni döngü BAŞLAMUYOR.
4. Kill-switch: bekleme diliminde iptal edilebiliyor.

## Kabul Kriterleri
- [ ] 503 simülasyonunda devam adımı en fazla 4 denemede kurtarılıyor.
- [ ] Kurtarılamazsa sistem yeni fikir üretmiyor; "devam bekliyor" görünür.
- [ ] Mevcut self-testler yeşil.
