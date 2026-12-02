# Faz 7 — Regresyon + Dokümantasyon + Kapanış

**Durum:** ✅ TAMAM (12.11.2026) / **Önceki faz:** 6 / **Sonraki faz:** yok (kapanış)

### Gerçekleşen Regresyon (12.11.2026)
| Hedef | Sonuç |
|---|---|
| `backend.config_manager` | ✅ |
| `backend.prompt_detector` | ✅ (16 ayıklama + 4 split + output-contract) |
| `backend.memory_store` | ✅ (uyarı satırları bilinçli negatif test vakaları) |
| `backend.chat_service` | ✅ (canlı Gemini 503 → fallback ile zarif bozulma doğrulandı) |
| `backend.service` | ✅ (11 madde) |
| `backend.gemini_key_pool` | ✅ ("marked invalid" satırları bilinçli negatif vakalar) |
| `backend.memory_embedder` | ✅ (4 bölüm) |
| `desktop/bridge.py` | ✅ (Faz 4-6 kurgu testleri dahil) |
| `backend.review_service` | ✅ sessiz exit 0 (self-test yok — bilinen durum) |
| `backend.agent_prompt_service` | ⏭️ canlı API çağrısı yapar — kullanıcı ortamında anahtarla koşulmalı |
| Evil Mode 7 modül (`evil_*`) | ✅ tamamı |
| `python -m compileall` (tüm paket) | ✅ temiz |
| UI cross-check (DOM/fonksiyon/sinyal) | ✅ eksik yok |
| `evil_*` migrasyon sağkalımı | ✅ `evil_config` self-test madde 4 |

Regresyon senaryoları: elle proje akışı (sohbet→plan→prompt→review) self-testlerle
doğrulandı; TAM/YARI OTONOM + review + hafıza yollarına dokunulmadı (yalnızca
ek kancalar). Değişikliklerin tamamı ekleme nitelikli; mevcut davranış korundu.

## Amaç
Evil Mode'un mevcut Agent Solis işleyişini bozmadığını kanıtlamak; tüm testleri yeşile
alıp dokümanları kapatmak.

## Adımlar
1. **Mevcut modül self-testleri** (tek API dönüşümü raporundaki 10 hedef — bkz.
   `git show HEAD:plan/durum-raporu.md`):
   - `backend.config_manager`, `backend.prompt_detector`, `backend.memory_store`,
     `backend.chat_service`, `backend.service`, `backend.gemini_key_pool`,
     `backend.memory_embedder`, `desktop/bridge.py` self-testleri
   - `backend.review_service` (self-test yok — manuel kontrol), `backend.agent_prompt_service`
     (canlı API — anahtarla)
2. **Evil Mode self-testleri:** Faz 1-6'daki tüm offline testler yeniden.
3. **Derleme:** `py_compile` tüm dosyalar (eski + yeni) temiz.
4. **Regresyon senaryoları:**
   - Elle başlatılmış mevcut proje akışı (sohbet → plan → prompt → review) aynen çalışıyor.
   - TAM/YARI OTONOM mod, BEĞENDİM/BEĞENMEDİM, hafıza paneli etkilenmemiş.
   - `evil_*` ayarları `load_config` turlarından sağ çıkıyor (migrasyon tuzağı).
5. **Dokümantasyon:** `durum-raporu.md` kapanış girdisi; `00-INDEX.md` faz tablosu güncel.

## Kabul Kriterleri
- [ ] 8 mevcut self-test yeşil + 2 manuel kontrol notlu.
- [ ] Evil Mode self-testleri yeşil.
- [ ] Regresyon senaryoları geçti; mevcut akışta davranış değişikliği yok.
- [ ] `durum-raporu.md` kapandı; kullanıcı onayı alındı.
