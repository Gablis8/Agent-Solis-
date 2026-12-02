# Durum Raporu — Evil Mode Tekrar Önleme Planı

## Genel İlerleme

| Faz | Konu | Durum |
|---|---|---|
| FIX-1 | Anlamsal dedupe (ürün parmak izi + hakem) | ✅ TAMAM (13.11.2026) |
| FIX-2 | Üretim çeşitliliği (sektör rotasyonu + geçmiş) | ✅ TAMAM (13.11.2026) |

## Uygulama Raporu (13.11.2026)

### Yapılanlar
1. **`evil_stages.py`**:
   - S2 şablonu: JSON bloğuna `problem`, `cozum_yaklasimi`, `ana_ozellikler`,
     `alan` alanları + TEKRAR KURALLARI; `_dogrula_s2` bu alanları zorunlu kıldı.
   - S1 şablonu: **CESITLILIK kuralı** (en az 3 farklı sektör; işlenen alanlara
     tekrar girme).
   - `_benzerlik_kontrol` yeniden yazıldı: Jaccard = birebir kopya süzgeci;
     **diğer her durumda hakem** (ürün özetleriyle, 3'lü karar + gerekçe).
   - `_hakem_karari`: `ayni`/`cok_benzer` → red, `farkli` → geç; hata → Jaccard'a
     düşer (üretim durmaz).
   - `_urun_ozeti`, `_s1_ek_bolumu`, `_s2_ek_bolumu`, `_SEKTOR_HAVUZU`,
     `HAKEM_SISTEM` yardımcıları.
   - Benzerlik red limiti `max_red=5` (ayrı/yüksek).
2. **`evil_state.py`**: indeks kayıtlarına `ozet` alanı (ürün parmak izi).

### Test sonuçları
| Test | Sonuç |
|---|---|
| `evil_stages` (hakem red/geç, birebir kopya → hakemsiz red, hakem hatası → geç, çeşitlilik ekleri, ürün özeti türetme) | ✅ |
| `evil_state` (indeks `ozet` saklama) | ✅ |
| Regresyon: evil suite + `desktop.bridge` + `service` + `compileall` | ✅ |

### Etki
- Aynı ürünün **farklı kelimelerle** anlatımı artık hakeme takılır
  (001/002 vakası gibi) — üçüncü bir AI hub fikri reddedilir.
- Üretim farklı sektörlere yayılır; işlenen alanlara tekrar girilmez.

### Sonraki tur (kapsam dışı bırakıldı — kullanıcı kararı)
- FIX-3 (öğrenen döngü: kapanış derslerinin üretime beslenmesi).
- API/ayarlar + ücretsizlik kuralı + teknoloji araştırması (önceki planın A-E).
