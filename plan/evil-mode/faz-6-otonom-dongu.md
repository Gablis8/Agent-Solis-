# Faz 6 — Sürekli Otonom Döngü + Güvenlik + Kota + Resume

**Durum:** ✅ TAMAM (12.11.2026) / **Önceki faz:** 5 / **Sonraki faz:** 7

## Amaç
Döngüyü kapatmak: proje bitince kendiliğinden yeni fikir keşfi başlasın; hata/kota
durumunda sistem kontrolsüz üretim yapmasın; durdurulup yeniden başlatıldığında kaldığı
yerden devam etsin (§8-§9).

## Dosyalar
| Dosya | İş |
|---|---|
| `backend/evil/evil_engine.py` | ana döngü (S7 izleme + politikalar) — Faz 4'teki iskeletin tamamlanması |

Mevcut dosyalara dokunuş: minimal (yalnızca gerekirse ek sinyal kancaları).

## Adımlar
1. **Döngü (S7):** `projectCompleted` + kapanış çağrısı (Faz 4/B8) → `evil_cycle_cooldown_sn`
   (30) bekleme → günlük limit kontrolü → S1. `projectFailed` → döngü **durur**;
   panelde `hatali`; kullanıcı "ATLA" ile sıradaki fikre geçebilir (yeni proje kendiliğinden açılmaz).
2. **Kota politikası:** Groq 429 → `kota_bekliyor` + üstel geri çekilme (60→600 sn,
   interruptible); kota aşım/deneme limitleri `usage.jsonl`'dan izlenir; günlük proje
   limiti (3) aşılmaz.
3. **Hata politikası:** aşama hatası 2 tekrar → `hatali`; opencode açılamazsa → `hatali`;
   watchdog timeout → `projectFailed`. Hiçbir durumda "hata → yeni proje üretme" yok.
4. **Resume:** uygulama açılışında `evil_enabled` ve `state.json` durumu `gelistirme_uygulamada`
   ise → izleme moduna dön (memory_store `get_running_step` göstergesiyle uyumlu);
   `fikir_ariyor/tasarım` durumundaysa checkpoint'ten aşama devamı (Faz 3).
5. **Güvenlik (§9):**
   - Yalnızca `evil_projects_root` altında yazma; klasörler izole; mevcut projelere dokunma.
   - Silme / dışa yayınlama / hassas işlemler → UI onay diyaloğu (Faz 5 modalında onaylı buton).
   - Kill-switch: `evilStop` her an keser; yarım klasör bırakmaz (atomik checkpoint).
   - API anahtarı `config.json`'da (mevcut Gemini anahtarıyla aynı güvenlik seviyesi);
     loglarda maskeli.
6. **Kaynak kullanımı:** tek worker thread; beklemede 10-30 sn dilimli uyku; yalnızca aktif
   aşamada Groq çağrısı; ek süreç/thread yok.

## Self-testler
1. Döngü simülasyonu (sahte sinyaller): tamamlandı → kapanış → cooldown → S1 başlıyor.
2. `projectFailed` → döngü duruyor, yeni S1 başlamıyor; ATLA çalışıyor.
3. 429 simülasyonu → `kota_bekliyor` → geri çekilme → devam.
4. Kill-switch: bekleme diliminde kesme ≤1 dilimde etkili.
5. Resume: state.json senaryoları (3 durum) doğru modda başlıyor.

## Kabul Kriterleri
- [ ] Uçtan uca: 2 proje arka arkaya otomatik üretiliyor (limit içinde).
- [ ] Hata/kota senaryolarında döngü kendi kendine patlamıyor; panelde görünür durum.
- [ ] Uygulama kapatılıp açılınca kaldığı yerden devam.
- [ ] Günlük limit ve cooldown etkili.

## Riskler
- Sınırsız otonomi kaygısı → günlük limit + cooldown + kill-switch + onay kapıları
  (bölüm 5) ile sınırlı; kullanıcı her an durdurabilir.
