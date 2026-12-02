# İmaj Analizi — Geliştirme Planı Dizini

> Kural: Her faz dosyasındaki adımlar sırayla yapılır. Faz bitince
> `durum-raporu.md` güncellenir ve kullanıcıdan ONAY beklenir.
> Onaysız yeni faza geçilmez.

## Özelliğin Amacı (kayıt — unutmamak için)

> Kod yazarken projenin **şirket/kullanıcı açısından bıraktığı İMAJ (algı)** önemlidir
> ve sıradan geliştiriciler bu imaj işini yeterince iyi yönetemez. Bu özellik, otonom
> bir **"imaj puanlama / değerlendirme" ekranı** sunar:
>
> 1. Ana ekranın sağ altında **"ANALİZ ET"** butonu → **ayrı bir OS penceresi** açar.
> 2. Yeni pencerede **sol:** boş bir cmd (terminal, seçili proje klasöründe başlar),
>    **sağ:** beyaz arka planlı bir panel + "ANALİZ ET" butonu.
> 3. Kullanıcı ajanını cmd'de **elle** açar (örn. `opencode` yazar).
> 4. Butona basınca sistem ajanı çağırır: ajan projenin **frontend/UI'sini okur**
>    (buton renkleri, bg renkleri, tasarım vb.), bitince `task done` yazar.
> 5. Ajanın tüm çıktısı otomatik alınıp **mevcut kayıtlı Gemini (flash-lite)**
>    anahtarına gönderilir ve **7 kategoride 10 üzerinden puanlanır**.
> 6. Sonuç sağdaki panele **istatistik olarak** yazılır (örn. "Güven 6/10 …").
>
> **ŞU AN geliştirme önerisi SUNMAZ** (yalnızca puanlama; öneri ayrı bir sonraki iş).

## Kilitlenen Kararlar (kullanıcı onaylı)

| Konu | Karar |
|---|---|
| Pencere | **Ayrı bir OS penceresi** — kendi `QWebEngineView` + kendi cmd terminali |
| Ajan açılışı | **Elle** — kullanıcı cmd'de ajan adını (örn. `opencode`) kendisi yazar; otomatik açılış YOK |
| cmd başlangıç klasörü | Agent Solis'te o an **seçili olan proje klasörü** |
| Puanlama modeli / anahtar | **Mevcut kayıtlı Gemini anahtarı** (`gemini-3.5-flash-lite`); `gemini_client.generate_chat_response` kullanılır |
| Kategoriler | **7 adet, 10 üzerinden:** Güven, Ulaşılmazlık, Erişilebilirlik, Kalite Algısı, Modernlik, Profesyonellik, Tutarlılık |
| İşleyiş garantisi | Mevcut `chat → Gemini → OpenCode → AGENT_TASK_DONE` zincirine **DOKUNULMAZ**; özellik yan modül |

## Mimari Özet (detay: `01-mimari.md`)

- Yan modül: `backend/imaj/` paketi + **ayrı terminal (id=2)** + **ayrı pencere** + **ayrı bridge**.
- Akış: `[ANALİZ ET]` → ajan promptu cmd'ye yaz → ajan frontend'i okur → `AGENT_TASK_DONE`
  → çıktı yakalanır → `imaj_scorer.score()` → 7 kategori puan → sağ panelde gösterilir.

## Fazlar

| Faz | Dosya | Konu | Durum |
|---|---|---|---|
| 0 | (bu dizi) | Plan dokümanlarının yazımı | ✅ TAMAM |
| 1 | `faz-1-puanlama-servisi.md` | `imaj_prompt` + `imaj_scorer` (Gemini puanlama) | ✅ TAMAM |
| 2 | `faz-2-analiz-koprusu.md` | İkinci terminal (id=2) + analiz köprüsü | ✅ TAMAM |
| 3 | `faz-3-analiz-penceresi.md` | Ayrı OS penceresi + sağ-alt "ANALİZ ET" butonu | ✅ TAMAM |
| 4 | `faz-4-frontend.md` | `frontend/analyze.html` UI (sol cmd + sağ beyaz panel) | ✅ TAMAM |
| 5 | `faz-5-uctan-uca.md` | Uçtan uca akış (buton → prompt → puanlama → gösterim) | ✅ TAMAM |
| 6 | `faz-6-regresyon.md` | Self-testler + `durum-raporu.md` + kapanış | ✅ TAMAM |

## Üretilmesi Planlanan Dosyalar (yalnızca ekleme; mevcut kodda minimal dokunuş)

```
backend/imaj/__init__.py
backend/imaj/imaj_prompt.py      # Faz 1
backend/imaj/imaj_scorer.py      # Faz 1
backend/imaj/imaj_kopru.py       # Faz 2 (analiz köprüsü) ✅
desktop/analyze_window.py        # Faz 3 (yeni pencere)
frontend/analyze.html            # Faz 4
frontend/js/analyze.js           # Faz 4
frontend/css/analyze.css         # Faz 4
plan/imaj-analizi/ (bu dizi)
```

Mevcut dosyalardaki dokunuşlar (hepsi minik kanca):
- `backend/terminal_manager.py`: ikinci terminal (id=2)
- `desktop/bridge.py`: pencereyi açan slot + analiz akış slotları (Faz 3)
- `frontend/index.html` + `frontend/js/app.js` + `frontend/css/style.css`: sağ-alt "ANALİZ ET" butonu
