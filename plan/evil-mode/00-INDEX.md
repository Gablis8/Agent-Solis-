# Evil Mode — Geliştirme Planı Dizini

> Kural: Her faz dosyasındaki adımlar sırayla yapılır. Faz bitince
> `durum-raporu.md` güncellenir ve kullanıcıdan ONAY beklenir.
> Onaysız yeni faza geçilmez.

## Kilitlenen Kararlar (kullanıcı onaylı)

| Konu | Karar |
|---|---|
| Geliştirme teslimi | **TAM OTOMATİK** — Evil Mode proje tesliminde kendisi `opencode`'u cmd'den açar, promptu otomatik gönderir |
| OpenCode başlatma | Uygulama kendisi otomatik başlatır (şu an sadece cmd açılıyor; Evil Mode `opencode` komutunu yazar) |
| Araştırma | **Anahtarsız kaynaklar** — Reddit public JSON + DuckDuckGo + sayfa çekme |
| Proje kökü | `%USERPROFILE%\Documents\AgentSpace-Evil\` (panelden değiştirilebilir) |
| UI | Topbar'a (PROJE KLASÖRÜ SEÇ / API GİR satırına) **kırmızı "EVİL" butonu** |
| Proje bitiş bildirimi | Proje tamamlandığında **Groq API'ine (GPT-OSS-120B) "proje bitti" bildirimi** gider; model kapanış değerlendirmesi üretir (bkz. `01-mimari.md` §B8) |
| Ana model | GPT-OSS-120B (`openai/gpt-oss-120b`) — Groq, OpenAI-uyumlu API |
| Gemini | Mevcut Gemini entegrasyonuna dokunulmaz; Evil Mode kodu `gemini_client`'ı import etmez |

## Mimari Özet (detay: `01-mimari.md`)

- Evil Mode **yan modül**dür: `backend/evil/` paketi + 3 kanca (bridge slotu, tamamlanma
  sinyalleri, UI paneli). Mevcut sohbet/Gemini/OpenCode zinciri değiştirilmez.
- Geliştirme hâlâ mevcut zincirden geçer: chat → Gemini planlar → `[AGENT_SOLIS_PROMPT]` →
  OpenCode'a yazım → `AGENT_TASK_DONE` → `TASK_COMPLETE`. Kodun mimarisini Agent Solis/OpenCode belirler.
- Durum makinesi: `kapali | fikir_ariyor | arastirma | tasarim | prompt_hazir |
  teslim_bekliyor | gelistirme_uygulamada | tamamlandi | hatali | kota_bekliyor | duraklatildi`.
- KRİTİK: config migrasyonu `groq_*` anahtarlarını siler → Evil Mode ayarları **`evil_*`**
  isim alanında tutulur (`config_manager.py:63-81` tuzağı).

## Fazlar

| Faz | Dosya | Konu | Durum |
|---|---|---|---|
| 0 | (bu dizi) | Plan dokümanlarının yazımı | ✅ TAMAM |
| 1 | `faz-1-groq-istemcisi.md` | `evil_groq_client` + `evil_config` + kullanım kaydı | ✅ TAMAM |
| 2 | `faz-2-arastirma.md` | Web araştırma modülü (anahtarsız kaynaklar) | ✅ TAMAM |
| 3 | `faz-3-asamali-motor.md` | S1-S5 aşamalı üretim + durum makinesi + dedupe | ✅ TAMAM |
| 4 | `faz-4-otomatik-teslim.md` | Otomatik klasör + **opencode otomatik açılış** + prompt gönderimi + bitişte Groq bildirimi | ✅ TAMAM |
| 5 | `faz-5-ui.md` | **Kırmızı EVİL butonu** + kontrol paneli | ✅ TAMAM |
| 6 | `faz-6-otonom-dongu.md` | Sürekli döngü + güvenlik + kota + kill-switch + resume | ✅ TAMAM |
| 7 | `faz-7-regresyon.md` | Regresyon testleri + kapanış | ✅ TAMAM |

## Dosyalar

- `01-mimari.md` — modüller, kancalar, aşama akışı, klasör düzeni, API/araştırma/güvenlik tasarımı
- `faz-N-*.md` — her fazın adımları, dosya listesi, kabul kriterleri
- `durum-raporu.md` — güncel ilerleme kaydı (faz sonunda güncellenir)

## Üretilmesi Planlanan Dosyalar (yalnızca ekleme; mevcut kodda minimal dokunuş)

```
backend/evil/__init__.py
backend/evil/evil_config.py        # Faz 1
backend/evil/evil_groq_client.py   # Faz 1
backend/evil/evil_research.py      # Faz 2
backend/evil/evil_state.py         # Faz 3
backend/evil/evil_stages.py        # Faz 3
backend/evil/evil_prompt.py        # Faz 3
backend/evil/evil_engine.py        # Faz 4-6
plan/evil-mode/ (bu dizi)
```

Mevcut dosyalardaki dokunuşlar (hepsi minik kanca):
- `desktop/bridge.py`: `evilLaunchProject` slotu, `projectCompleted/projectFailed` sinyalleri, EVİL slotları
- `frontend/index.html` + `frontend/js/app.js` + `frontend/css/style.css`: kırmızı buton + modal
- `backend/config_manager.py`: yalnızca `evil_*` get/set fonksiyonları (migrasyona dokunmadan)
