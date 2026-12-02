# Evil Mode — Hata Düzeltme Planı 2 (Canlı Çalışma Bulguları) Dizini

> Kural: Her faz dosyasındaki adımlar sırayla yapılır. Faz bitince
> `durum-raporu.md` güncellenir ve kullanıcıdan ONAY beklenir.
> Onaysız yeni faza geçilmez. Kritik olanlardan başlanır.

## Kapsam
12.11.2026 canlı denemesinde ortaya çıkan 3 kök neden (kanıtlı) + kalite ve
bulunabilirlik sorunları. (Önceki düzeltme seti: `plan/evil-mode/hata-duzeltme/`.)

## Kanıtlı Kök Nedenler (canlı çalışmanın zaman çizelgesi)

| Saat | Olay | Kanıt |
|---|---|---|
| 20:18:20 | `001-ai-fusion` teslim edildi; **PARÇA 1/3** gitti | plan kaydı: `parts: 3, current_part: 2` |
| 20:18:56 | **İkinci döngü başladı (002)** — 001 kodlanırken | state geçmişi; `60-kapanis.md` YOK → kapanış hiç tetiklenmemiş → döngüden değil, BAŞLAT'tan |
| 20:19:04→20:22:43 | Adım 1 bitti: `{'marker_seen': True, 'project_done': False}` | log — **"adım bitti" ile "proje bitti" karışmamış** (kullanıcı hipotezi çürütüldü) |
| ~20:22:43 | Sistem doğru şekilde **"Devam et…"** gönderdi | hafıza: `request: "Devam et. Otomatik modda..."` → **cevap YOK** |
| 20:23:03–42 | "Devam et" isteği **Gemini 503** ile 3 kez düştü | log: `Gemini chat request failed: 503 UNAVAILABLE` ×3 |
| 20:23:14 | 002 teslim edildi → klasör değişti → 001'in oturumu öldü | log: `Proje değişimi: bekleyen sohbet sonucu yoksayildı` |

**Sonuç:** Plan 3 parçaydı; 1. parça (arayüz: index.html+style.css) yapıldı,
**2-3. parçalar (çekirdek mantık/backend) hiç çalışmadı.** 002 ise kickoff'unda
503 yediği için 0 adım.

## Bug Tablosu

| # | Şiddet | Bug | Belirti | Fix Faz |
|---|---|---|---|---|
| 1 | 🔴 KRİTİK | "Devam et" zinciri kırılgan: tek Gemini çağrısı, 503'te yeniden deneme yok | Plan 1/3'te kaldı; backend yazılmadı | FIX-1 |
| 2 | 🔴 KRİTİK | Geliştirme sürerken yeni döngü/teslim engellenmiyor | 002, 001'in oturumunu öldürdü (klasör değişimi) | FIX-2 |
| 3 | 🟠 YÜKSEK | Yarım kalmış projeye "DEVAM ET" yolu yok | BAŞLAT hep yeni fikir üretiyor; kurtarma imkânsız | FIX-3 |
| 4 | 🟠 YÜKSEK | S5 kimlik sızıntısı: ürün "Agent Solis / yazılım geliştirme ortamı" olarak tanıtılmış | Çıktı kalitesi düşük/karışık | FIX-4 |
| 5 | 🟢 DÜŞÜK | Projeler panelde "kayıp" görünüyor | Tam yol görünmüyor, klasörü aç butonu yok | FIX-5 |

## Fazlar

| Faz | Dosya | Kapsam | Durum |
|---|---|---|---|
| FIX-1 | `fix-faz-1-devam-zinciri.md` | Bug #1 — devam isteği yeniden deneme + "devam bekliyor" durumu | ✅ TAMAM |
| FIX-2 | `fix-faz-2-yarim-proje-korumasi.md` | Bug #2 — geliştirme sürerken yeni döngü/teslim engeli | ✅ TAMAM |
| FIX-3 | `fix-faz-3-gelistirmeye-devam.md` | Bug #3 — yarım proje kurtarma ("GELİŞTİRMEYE DEVAM ET") | ✅ TAMAM |
| FIX-4 | `fix-faz-4-s5-kimlik.md` | Bug #4 — S5 ürün kimliği sızıntısı + kalite kontrolü | ✅ TAMAM |
| FIX-5 | `fix-faz-5-bulunabilirlik-regresyon.md` | Bug #5 — klasör yolu + KLASÖRÜ AÇ + tam regresyon | ✅ TAMAM |

**HATA DÜZELTME PLANI 2 TAMAMLANDI — 5/5 bug, 5/5 faz.**

## Dokunulacak Dosyalar (tahmini)

```
desktop/bridge.py                  # FIX-1, 2, 3, 5 (kancalar, slotlar)
backend/evil/evil_engine.py        # FIX-1 (karar), FIX-3 (yarım proje tespiti)
backend/evil/evil_stages.py        # FIX-2 (koruma), FIX-4 (S5 bağlamı)
backend/evil/evil_prompt.py        # FIX-4 (S5 şablonu + kalite kontrolü)
frontend/js/app.js + index.html    # FIX-3 (DEVAM ET), FIX-5 (yol + buton)
```

Mevcut Agent Solis akışına (Gemini/OpenCode zinciri) dokunulmaz; yalnızca
sağlamlık kancaları eklenir.
