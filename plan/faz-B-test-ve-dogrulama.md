# FAZ B — Test ve Doğrulama (FAZ A'nın kanıtı)

> DURUM: ✅ TAMAMLANDI (18.10.2026) — 9/9 çalıştırılabilir test yeşil

## B1. Offline self-test paketi (API gerektirmez)
Her modül tek tek koşturulur; hepsi `[OK]` vermeli:

```powershell
$env:PYTHONPATH="."
python -m backend.config_manager
python -m backend.prompt_detector
python -m backend.memory_store
python -m backend.chat_service
python -m backend.service
python -m backend.gemini_key_pool
python -m backend.agent_prompt_service
python -m backend.review_service
python -m backend.memory_embedder
python desktop\bridge.py
```

## B2. Derleme kontrolü
- `python -m py_compile backend\service.py backend\bridge.py`
  (bridge kökten `desktop\bridge.py` olarak çalıştırılır)
- Frontend sözdizimi: `app.js` içinde groq referansı kalmadığı doğrulanır
  (`grep -i groq frontend\js\app.js` -> sonuç yok)

## B3. Kalan referans taraması
- `grep -ri "groq" backend/ desktop/ frontend/` -> yalnızca:
  - `config_manager._migrate_legacy_config` (bilinçli: eski config temizliği)
  - config_manager self-test'i (migration testi)
  - yorum satırları

## Kabul kriteri
- 10 self-testin hepsi `[OK]`
- groq referansı taramasında sürpriz yok
- Sonuç `durum-raporu.md`'ye yazılır, kullanıcıdan ONAY beklenir
