# İmaj Analizi — Mimari

## 1. Amaç

Projenin kullanıcıda bıraktığı "imajı" (algıyı) otonom olarak ölçmek: ajan frontend'i
okur → Gemini 7 kategoride 10 üzerinden puanlar → sonuç ekranda istatistik olarak
gösterilir. Geliştirme önerisi üretilmez (yalnızca puanlama).

## 2. Çalışma Akışı

```
ana ekran (sağ-alt "ANALİZ ET" butonu)
        │  tıkla
        ▼
┌─ Yeni OS penceresi (AnalyzeWindow) ─────────────────────────────┐
│  sol: cmd terminali (id=2, seçili proje klasöründe)            │
│         kullanıcı ajanı elle açar: "opencode" ↵                 │
│  sağ: beyaz panel [ANALİZ ET] butonu + sonuç alanı              │
└─────────────────────────────────────────────────────────────────┘
        │  [ANALİZ ET] tıklanır
        ▼
  1. imaj_kopru: detaylı prompt (frontend'i oku) → cmd'ye yaz + Enter
  2. ajan frontend'i okur, bitince "AGENT_TASK_DONE" yazar
  3. imaj_kopru: çıktıyı yakalar (ANSI temizli + tail)
  4. imaj_scorer.score(çıktı) → Gemini (flash-lite) 7 kategori puanlar
  5. sonuç → sağ panele JSON/sinyal ile akar, istatistik olarak gösterilir
```

## 3. Modüller

| Modül | Sorumluluk |
|---|---|
| `backend/imaj/imaj_prompt.py` | 7 kategori listesi + Gemini system/user promptları |
| `backend/imaj/imaj_scorer.py` | Ajan çıktısını Gemini ile puanlar; normalize dönüş + JSON parse + fallback |
| `backend/imaj/imaj_kopru.py` | (Faz 2) Analiz cmd'sine prompt yazma + `AGENT_TASK_DONE` dinleme + çıktı yakalama |
| `desktop/analyze_window.py` | (Faz 3) Ayrı `QMainWindow` + kendi `QWebEngineView`/`QWebChannel`/bridge'i |
| `frontend/analyze.html` + `analyze.js` + `analyze.css` | (Faz 4) Sol xterm cmd + sağ beyaz panel + sonuç alanı |

## 4. Entegrasyon Noktaları (mevcut koda minik kancalar)

- **`backend/terminal_manager.py`**: `TERM_IMAGES = 2` (veya `TERM_ANALIZ=2`) ikinci terminal
  eklenir; mevcut `TERM_OPENCODE=1` ve `oc_bridge` birebir korunur.
- **`desktop/bridge.py`**: `openAnalysisWindow` slotu (pencereyi aç/kapat) + gerekirse
  analiz sonucu sinyali. Mevcut sohbet/OpenCode akışına dokunulmaz.
- **`frontend/index.html` + `app.js` + `style.css`**: sağ-alt sabit "ANALİZ ET" butonu.

## 5. Veri Sözleşmesi (`imaj_scorer.score()` dönüşü)

```json
{
  "success": true,
  "parsed": true,
  "categories": [{"key": "guven", "label": "Güven", "score": 7, "note": "..."}, ...],
  "scores": {"guven": 7, "...": 8},
  "average": 7.4,
  "text": "Gemini'nin ham metni",
  "model": "gemini-3.5-flash-lite",
  "error": null
}
```

- `parsed=false` olursa `categories`/`scores`/`average` boş kalır ama `text` dolu gelir
  (UI ham Flash Lite çıktısını her zaman gösterebilir).
- `success=false` olursa `error` dolu gelir (boş çıktı, anahtar yok, kota vb.).

## 6. Güvenlik / İzolasyon

- Ajan çıktısı Gemini'ye ham değil, `imaj_prompt.kullanici_prompu()` sarmalıyla gider.
- API anahtarı hiçbir yerde loglanmaz / döndürülen veriye konmaz.
- Analiz terminali (id=2) ile ana OpenCode terminali (id=1) tamamen ayrıdır; biri
  diğerinin akışını bozamaz.
- Puanlar 0..10 aralığına kıstırılır; geçersiz kategori adları sessizce elenir.
