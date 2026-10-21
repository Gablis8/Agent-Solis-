# FAZ A — Tek API Geçişi (Groq + Çoklu-API Silme)

> DURUM: ✅ TAMAMLANDI (kod tarafı) — doğrulama FAZ B'de.

## A1. Silinen dosyalar
- [x] `backend/groq_client.py`
- [x] `backend/groq_client_clean.py`
- [x] `backend/llm_router.py`
- [x] `backend/project_analyzer.py` (hiç import edilmiyordu)

## A2. `backend/config_manager.py`
- [x] `GEMINI_MODEL = "gemini-2.5-flash-lite"`
- [x] Groq config fonksiyonları silindi (`save/get_groq_api_key`,
      `groq_routing/distill/triage_enabled` + setterlar)
- [x] `FALLBACK_MODELS` + `get/set_fallback_models` silindi (yedek model yok)
- [x] `_migrate_legacy_config()`: açılışta `groq_*` artıklarını, çoklu
      anahtar listesini ve eski model adını temizler
- [x] `distill_every_n_steps()` eklendi (kota: damıtma N adımda bir, varsayılan 2)

## A3. `backend/chat_service.py`
- [x] Sohbet triyajı (casual -> Groq) kaldırıldı: her mesaj doğrudan Gemini
- [x] `_CASUAL_SYSTEM`, `_build_casual_messages`, `_emit_route_event` silindi
- [x] `distill_step`: tek Gemini çağrısı (critical=False) + frekans kapısı
- [x] Korunanlar: çapa/devam/sıfırla/soru niyet kuralları, yerel hafıza komutları

## A4. `backend/service.py`
- [x] `save_multi_api_keys` + `test_groq_connection` silindi
- [x] `save_gemini_key(key)` eklendi (tek anahtar; liste verilirse ilkini alır)

## A5. `desktop/bridge.py`
- [x] `groqTestResult` sinyali, `testGroqConnection`/`deliverGroqTestResult` silindi
- [x] `_ai_stats` / `_bump_ai_stat` / `getAiRoutingStats` / groq_route izleri silindi
- [x] `saveMultiApiKeys` -> `saveGeminiKeys` (tek anahtar), sinyal `geminiKeyResult`
- [x] `getApiKeys` sadece `{"gemini": [...]}` döner

## A6. Frontend
- [x] `index.html`: API modal 6 input -> 1 input (`#gemini-key-input`),
      Groq alanı/test/toggle/istatistik silindi, setup notu flash-lite
- [x] `app.js`: groq fonksiyonları silindi, `saveApiKeys` tek anahtara göre,
      `bridge.saveGeminiKeys` + `geminiKeyResult.connect`
- [x] `style.css`: `.modal-groq-tools` silindi

## A7. Diğer
- [x] `orchestrator.py`: `DEFAULT_MODEL = "gemini-2.5-flash-lite"` (modül ölü kod,
      hiçbir yerden import edilmiyor — dokunulmaz, sadece tutarlılık)

## Kabul kriteri
- Koda `groq` geçen tek satır kalmaz (yorum/migrasyon testi hariç)
- `python -m backend.X` self-testleri yeşil (FAZ B'de tek tek doğrulanır)
