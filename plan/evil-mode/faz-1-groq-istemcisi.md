# Faz 1 — Groq İstemcisi + Evil Config + Kullanım Kaydı

**Durum:** ✅ TAMAM (12.11.2026) / **Önceki faz:** 0 (plan onayı) / **Sonraki faz:** 2

## Amaç
Evil Mode'un kendi API katmanını kurmak. Bu faz **hiçbir mevcut davranışı değiştirmez**;
yalnızca yeni dosyalar + `config_manager`'a `evil_*` get/set ekler.

## Dosyalar
| Dosya | İş |
|---|---|
| `backend/evil/__init__.py` | boş paket |
| `backend/evil/evil_config.py` | `evil_*` ayarlarının okuma/yazması |
| `backend/evil/evil_groq_client.py` | GPT-OSS-120B Groq çağrısı |
| `backend/evil/usage.jsonl` | (çalışma zamanında yazılır; APP_DATA yerine kökte — Bkz. `01-mimari.md` C) |

Mevcut dosyalarda dokunuş: yalnız `backend/config_manager.py`'ye `evil_*` accessor'ları
(yeni fonksiyonlar; `_migrate_legacy_config`'e **dokunulmaz**).

## Adımlar
1. `evil_config.py`:
   - Anahtarlar: `evil_enabled`, `evil_groq_api_key`, `evil_groq_model`
     (varsayılan `openai/gpt-oss-120b`), `evil_projects_root`
     (varsayılan `%USERPROFILE%\Documents\AgentSpace-Evil`), `evil_auto_launch_opencode`,
     `evil_daily_project_limit` (3), `evil_cycle_cooldown_sn` (30),
     `evil_stage_max_tokens`, `evil_research_min_interval_sn` (2).
   - `config_manager` deseni: `load_config()`/`save_config()` üzerinden okuma-yazma,
     anahtar doğrulama (>10 karakter), maskeleme yardımcıları.
2. `evil_groq_client.py` (eski `groq_client.py` kalıbı — git `dca5c46`):
   - `chat(messages, system=None, temperature=0.6, max_tokens=None, json_mode=False) -> dict`;
     normalize dönüş: `{"success", "text", "model", "status", "usage", "duration_sn"}`; asla istisna atmaz.
   - Retry: 5xx → 2 deneme; 429 → geri çekilme sinyali (`{"skipped": True, "reason": "kota"}`),
     401/403 → `anahtar_gecersiz`.
   - `transport` enjeksiyonu (offline test); anahtar asla loglanmaz.
   - Her çağrıda `usage.jsonl`'a satır: `{tarih, model, asama, istek_token, cevap_token, sure, durum}`.
3. Live doğrulama (kullanıcıdan Groq anahtarı istenerek UI henüz olmadığı için elle
   config'e yazılır veya Faz 5'e ertelenir; tercihen Faz 1 sonunda tek test çağrısı yapılır).

## Self-testler (offline — `python -m backend.evil.evil_config` / `evil_groq_client`)
1. `evil_*` anahtarları `load_config()` turundan **sağ çıkar** (migrasyon tuzağı testi:
   `groq_*` silinir, `evil_*` silinmez).
2. Anahtar doğrulama + maskeleme (logda tam anahtar yok).
3. `chat()` transport-mock ile: 200 → text; 500,500,200 → retry'lı başarı; 429 → `skipped`;
   401 → `anahtar_gecersiz`; ağ hatası → `{"success": False}` (istisna YOK).
4. `usage.jsonl` satırı yazılıyor ve JSON parse edilebilir.

## Kabul Kriterleri
- [ ] Self-testler yeşil (4/4).
- [ ] `py_compile` temiz.
- [ ] Mevcut modül self-testleri (config_manager, service, chat_service) **etkilenmemiş**.
- [ ] Tek canlı test çağrısı GPT-OSS-120B'den yanıt döndürüyor (anahtar varsa).

## Riskler
- `groq_*` migrasyon tuzağı → `evil_*` isim alanı + özel test (madde 1).
- Groq model ID'si yanlışsa 404 → canlı testte net hata mesajı; model ID config'den düzeltilebilir.
