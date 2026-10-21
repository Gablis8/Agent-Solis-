# AgentSpace Tek-API Dönüşüm Planı — Faz Dizini

> Kural: Her faz MD dosyasındaki adımlar sırayla yapılır. Faz bitince
> `durum-raporu.md` güncellenir ve kullanıcıdan ONAY beklenir.
> Onaysız yeni faza geçilmez.

## Hedef
- Sadece TEK API: Google Gemini (`gemini-3.5-flash-lite` — FAZ C'de canlı
  doğrulandı; 2.5-flash-lite bu hesapta 404)
- Groq ve çoklu-API bağlantıları tamamen kaldırılır
- Bellek/damıtma sistemi tek API'ye optimize edilir (kota tasarrufu)
- Büyük işler N parçaya bölünüp sırayla (1/N, 2/N, ...) üretilir

## Fazlar

| Faz | Dosya | Konu | Durum |
|-----|-------|------|-------|
| A | `faz-A-tek-api-gecisi.md` | Groq/coklu-API silme + tek anahtar UI | ✅ TAMAM |
| B | `faz-B-test-ve-dogrulama.md` | Tum self-testler + uygulama ici dogrulama | ✅ TAMAM |
| C | `faz-C-model-dogrulama.md` | Model canli baglanti testi | ✅ TAMAM |
| D | `faz-D-n-parcalama.md` | Iş boyutu -> N parca planlayici (task_planner) | ⏳ |
| E | `faz-E-regresyon.md` | Regresyon testleri + temizlik + rapor | ⏳ |

## Dosyalar
- `durum-raporu.md` — guncel ilerleme kaydi (faz sonunda guncellenir)
- Her faz dosyasi kendi adimlarini, silinecek/eklenecek dosyalari ve
  kabul kriterlerini icerir.
