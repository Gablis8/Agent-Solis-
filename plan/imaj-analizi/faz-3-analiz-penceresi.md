# Faz 3 — Ayrı OS Penceresi + "ANALİZ ET" Butonu

**Durum:** ✅ TAMAM / **Önceki faz:** 2 / **Sonraki faz:** 4

## Amaç

İmaj analizinin desktop katmanını kurmak: ana ekrandan bağımsız, kendi
`QWebEngineView` + `QWebChannel` + `AnalyzeBridge` + kendi terminali (id=2) olan
ayrı bir OS penceresi. Ana ekranın sağ altına "ANALİZ ET" butonu eklenir; tıklayınca
bu pencere açılır. Mevcut OpenCode terminali/sohbet akışına dokunulmaz.

## Dosyalar

| Dosya | Değişiklik |
|---|---|
| `desktop/analyze_window.py` | `AnalyzeWindow` (QMainWindow) + `AnalyzeBridge` (QObject) + `_Task` (QRunnable) |
| `desktop/bridge.py` | `openAnalysisWindow` / `closeAnalysisWindow` slotları + `_analyze_window` referansı |
| `desktop/window.py` | `closeEvent` içinde analiz penceresinin de kapatılması |
| `frontend/index.html` | sağ-alt `#analyze-btn` (ANALİZ ET) butonu |
| `frontend/js/app.js` | `analyzeBtn` referansı + tıklama → `bridge.openAnalysisWindow()` |
| `frontend/css/style.css` | `.analyze-fab` sabit sağ-alt buton stili |
| `frontend/analyze.html` | **minimal placeholder** (Faz 4'te tam UI ile değiştirilecek) |

## Adımlar

1. **`AnalyzeBridge` (QObject):** kendi `TerminalManager(term_ids=(TERM_ANALIZ,))` +
   `ImajKopru(terminal=..., term_id=TERM_ANALIZ)` tutar. Sinyaller: `terminalData(int,str)`,
   `analizResult(str)`. Slotlar: `getProjectInfo`, `startTerminal`, `writeTerminal`,
   `resizeTerminal`, `analizEt`.
2. **`analizEt`:** `_Task` (QRunnable) ile arka planda `imaj_kopru.calistir()` çalıştırır;
   terminal çalışmıyorsa anında hata döner (600 sn takılma önlenir). Faz 5'te bu akışa
   `imaj_scorer.score()` puanlaması eklenecek.
3. **`AnalyzeWindow` (QMainWindow):** kendi web view'ı + channel'ı; `frontend/analyze.html`
   yükler; `closeEvent` → terminali ve köprüyü durdurur.
4. **Ana köprü kancası:** `Bridge.openAnalysisWindow` açar/öne getirir; `WA_DeleteOnClose`
   ile kapanınca referans temizlenir. `MainWindow.closeEvent` analiz penceresini de kapatır.
5. **Sağ-alt buton:** `index.html` + `app.js` + `style.css` ile sabit "ANALİZ ET" butonu.

## Self-testler / Kontroller

- `py_compile` temiz (analyze_window, bridge, window, terminal_manager, imaj_kopru).
- `import desktop.analyze_window` / `import desktop.bridge` başarılı (dairesel import yok).
- `Bridge`'te `openAnalysisWindow` + `closeAnalysisWindow` slotları mevcut.
- `AnalyzeBridge` sinyalleri (`terminalData`, `analizResult`) ve slotları
  (`getProjectInfo`, `startTerminal`, `writeTerminal`, `resizeTerminal`, `analizEt`) mevcut.

> Not: Qt GUI penceresi başsız (headless) ortamda anlamlı biçimde çalıştırılamaz; bu yüzden
> Faz 3'ün doğrulaması derleme + import + slot/sinyal varlığı kontrolüyle yapıldı
> (mevcut `desktop/window.py` için de self-test yoktur, aynı kural).

## Kabul Kriterleri

- [x] Ayrı `AnalyzeWindow` (kendi web view + channel + bridge + terminali) var.
- [x] `AnalyzeBridge` kendi terminalini (id=2) ve `ImajKopru`'yu yönetiyor.
- [x] Sağ-alt "ANALİZ ET" butonu ana ekranda görünüyor ve `openAnalysisWindow`'a bağlı.
- [x] Mevcut OpenCode terminali/sohbet akışı değişmedi (yalnızca kanca eklendi).

## Riskler

- `desktop/bridge.py` ↔ `desktop/analyze_window.py` dairesel import riski → analyze_window
  `desktop.bridge`'i import etmez (kendi `_Task`'ini tanımlar), doğrulandı.
- Pencere kapanışında cmd.exe süreci kalmasın → `closeEvent` terminali durdurur; ana pencere
  kapanışı da analiz penceresini kapatır.
