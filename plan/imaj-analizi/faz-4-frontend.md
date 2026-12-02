# Faz 4 — Frontend UI (`analyze.html` + `analyze.js` + `analyze.css`)

**Durum:** ✅ TAMAM / **Önceki faz:** 3 / **Sonraki faz:** 5

## Amaç

İmaj analizi penceresinin tam arayüzünü kurmak: **sol** koyu temalı cmd terminali
(xterm.js, id=2), **sağ** beyaz arka planlı değerlendirme paneli ("ANALİZ ET"
butonu + durum + sonuç alanı). Arayüz, Faz 5'te gelecek puanlama sonucunu da
(7 kategori kartı + ham metin) şimdiden çizebilecek esneklikte yazılır.

## Dosyalar

| Dosya | Değişiklik |
|---|---|
| `frontend/analyze.html` | Tam layout (placeholder yerine): üst bar + sol cmd + sağ beyaz panel |
| `frontend/css/analyze.css` | Koyu sol / beyaz sağ tema; buton, durum, skor kartı, ham metin stilleri |
| `frontend/js/analyze.js` | QWebChannel + xterm kurulumu + paste + `ANALİZ ET` + sonuç görselleştirme |

## Adımlar

1. **Layout:** `.analyze-app` (dikey) → üst bar (`İmaj Analizi` + proje klasörü) →
   `.analyze-frame` (yatay) → `.analyze-left` (cmd) + `.analyze-right` (beyaz panel).
2. **Terminal:** xterm.js `TERM_ID=2` ile `#term2` içinde açılır (ana uygulamayla aynı
   tema: siyah bg, `Courier New`, `selectionBackground #264f78`). `terminalData` sinyali
   → `term.write`; yazma `onData` → `bridge.writeTerminal(2, ...)`. Ctrl+V / sağ-tık
   paste → panodan `writeTerminal` (bracketed paste korunur). `startTerminal(cols, rows)`
   fit sonrası çağrılır (terminal seçili proje klasöründe açılır).
3. **ANALİZ ET butonu:** tıklayınca `bridge.analizEt(projectName)` çağrılır; buton
   "ANALİZ EDİLİYOR…" durumuna geçer (disabled), `analizResult` gelince geri açılır.
4. **Sonuç görselleştirme (`renderResult`):** payload esnek ayrıştırılır:
   - `success=false` → hata kartı (`analyze-error`).
   - `categories` (Faz 5 puanları) → skor kartları (etiket + bar + `X/10` + not + ortalama).
   - `text`/`output` → ham ajan çıktısı (`raw-text`).
   Faz 4'te `analizEt` yalnızca `output` döndürdüğü için ham metin gösterilir; Faz 5
   puanları ekleyince aynı renderer kartları da çizer (kod değişmez).

## Self-testler / Kontroller

- `node --check frontend/js/analyze.js` → OK (sözdizimi geçerli).
- `node --check frontend/js/app.js` → OK (Faz 3 butonu dokunuşu bozmadı).
- `frontend/vendor/` içinde `xterm.js`, `xterm-addon-fit.js`, `xterm.css` mevcut;
  `analyze.html` bu yolları doğru referanslıyor.

> Not: Gerçek görsel doğrulama masaüstü penceresi çalıştırılarak yapılır (headless ortamda
> QWebEngine render edilemez). Faz 6'da uçtan uca el ile kontrol önerilir.

## Kabul Kriterleri

- [x] Sol tarafta cmd terminali (id=2), sağ tarafta beyaz bg'li değerlendirme paneli var.
- [x] "ANALİZ ET" butonu `bridge.analizEt()` çağırıyor; yüklenme durumu gösteriliyor.
- [x] Sonuç alanı hem ham çıktıyı hem (Faz 5) skor kartlarını çizebiliyor.
- [x] Terminal paste/yazma/resize ana uygulamayla aynı davranışta.

## Riskler

- `analyze.html` yerel dosyadan vendor kütüphanelerini göreli yolla yükler → dosya
  yolları doğrulandı (`frontend/vendor/*` mevcut).
- Sonuç payload şekli Faz 5'te değişecek → renderer esnek yazıldı (geriye uyumlu).
