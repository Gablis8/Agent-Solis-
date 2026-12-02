# Faz 1 — Puanlama Servisi (`imaj_prompt` + `imaj_scorer`)

**Durum:** ✅ TAMAM / **Önceki faz:** 0 / **Sonraki faz:** 2

## Amaç

Özelliğin çekirdek backend'ini kurmak: ajanın ürettiği frontend/UI anlatımını,
**mevcut kayıtlı Gemini (gemini-3.5-flash-lite)** anahtarıyla 7 kategoride 10
üzerinden puanlayan servis. Bu fazda yalnızca backend + offline self-testler var;
UI/terminal/pencere henüz yok.

## Dosyalar

| Dosya | Değişiklik |
|---|---|
| `backend/imaj/__init__.py` | Paket docstring'i |
| `backend/imaj/imaj_prompt.py` | 7 kategori listesi + `sistem_prompu()` / `kullanici_prompu()` + self-test |
| `backend/imaj/imaj_scorer.py` | `score()` servisi + JSON parse/fallback + self-test |

## Adımlar

1. **Kategori listesi** (`imaj_prompt.py`): `KATEGORILER` tek kaynak. 7 kategori:
   Güven, Ulaşılmazlık, Erişilebilirlik, Kalite Algısı, Modernlik, Profesyonellik,
   Tutarlılık. Her biri `{key, label, aciklama}`.
2. **Prompt üretimi**: `sistem_prompu()` modeli "yalnızca JSON döndür" diye kısıtlar;
   şema `{"kategoriler":[{"ad","puan","not"}, ...]}`. `kullanici_prompu(çıktı, proje_adı)`
   ajan çıktısını "FRONTEND/UI TEKNİK ANLATIMI" bloğuna sarar.
3. **Puanlama servisi** (`imaj_scorer.py`): `score(agent_output, *, project_name, model)`
   → `gemini_client.generate_chat_response(messages, model=model)` çağırır (havuzlu/kota
   beklemeli; anahtar buradan gelir). Dönüş normalize: `success`, `parsed`,
   `categories`, `scores`, `average`, `text`, `model`, `error`.
4. **Ayrıştırma** (`_parse_score_text`): JSON (```json bloğu dahil) çıkarılır; hem
   `kategoriler` listesi hem `{"Güven": 7, ...}` düz nesnesi desteklenir. Etiket→anahtar
   eşlemesi Türkçe karakter duyarsız; puanlar 0..10'a kıstırılır, bilinmeyen kategori elenir.
5. **Zarif bozulma**: boş çıktı / Gemini hatası / JSON çıkarılamama durumları ayrı ayrı
   ele alınır; `parsed=False` iken ham `text` korunur.

## Self-testler / Kontroller

- `python -m backend.imaj.imaj_prompt` → kategori sayısı/anahtar benzersizliği, sabit+ek
  kategoriler, prompt içeriği.
- `python -m backend.imaj.imaj_scorer` → geçerli JSON, code fence, kıstırma, düz nesne,
  JSON yok, Gemini hata, boş çıktı, string puan, bilinmeyen kategori, istisna yutma.

## Kabul Kriterleri

- [x] 7 kategori tek yerde tanımlı; prompt ve ayrıştırıcı buradan besleniyor.
- [x] `score()` mevcut Gemini anahtarını kullanıyor (ayrı anahtar yok).
- [x] Her iki self-test offline geçiyor.
- [x] Mevcut modüllere dokunulmadı (yalnızca yeni `backend/imaj/` paketi eklendi).

## Riskler

- JSON formatına uymayan model çıktısı → `parsed=False` + ham metin korunur (UI yine gösterir).
- `gemini_client` bağımlılığı (`google.genai`) → projede zaten kurulu; yeni bağımlılık yok.
