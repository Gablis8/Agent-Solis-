# Faz 3 — Aşamalı Motor (S1-S5) + Durum Makinesi + Dedupe

**Durum:** ✅ TAMAM (12.11.2026) / **Önceki faz:** 2 / **Sonraki faz:** 4

## Amaç
"Fikirden olgun ürün tanımına" giden aşamalı düşünce sistemi. Her aşama ayrı Groq
çağrısı; çıktısı dosyaya; yalnız özetler sonraki aşamaya taşınır (token verimliliği, §7).
Ürün tasarımı olgunlaşmadan Agent Solis'e aktarım YOK (§4 son cümle).

## Dosyalar
| Dosya | İş |
|---|---|
| `backend/evil/evil_state.py` | durum makinesi + `state.json` + `fikir-indeksi.json` |
| `backend/evil/evil_stages.py` | S1-S5 aşama fonksiyonları |
| `backend/evil/evil_prompt.py` | S5 başlangıç promptu şablonu + kalite kontrolü |

Mevcut dosyalara dokunuş: **YOK**.

## Adımlar
1. `evil_state.py`:
   - Durumlar: `kapali | fikir_ariyor | arastirma | tasarim | prompt_hazir |
     teslim_bekliyor | gelistirme_uygulamada | tamamlandi | hatali | kota_bekliyor | duraklatildi`.
   - `gec(durum, bilgi)` → her geçişte `state.json` yaz (atomik yazma: tmp + rename).
   - Resume: başlangıçta aktif fikir + yazılmış aşama çıktıları varsa sonraki aşamadan devam.
   - `fikir-indeksi.json`: imza = {problem_alani, hedef_kitle, anahtar_kelimeler, tarih, sonuc}.
2. `evil_stages.py` — her aşama: şablon + özet bağlam → Groq çağrısı → çıktı doğrulama
   (zorunlu başlıklar / JSON şema) → dosyaya yaz → checkpoint.
   - **S1 Keşif** (`10-kesif.md`): Faz 2 araştırma çağrılarıyla 3-5 problem adayı, her biri
     soru-cevap biçiminde (§2 matrisi: problem kim, ne kadar önemli, şimdi nasıl çözülüyor).
   - **S2 Fikir** (`20-fikir.md`): adaylardan 1 ürün fikri + 12 soruluk girişimci değerlendirme
     + değer önerisi + MVP özelliği listesi + teknik fizibilite (tek geliştirici + AI).
   - **S3 Doğrulama** (`30-pazar-analizi.md`): zorunlu web araştırması (rakipler, eksiklikler,
     talep edilen özellikler) → rakip tablosu + farklılaşma stratejisi; varsayımlar ⚠️ etiketli.
   - **S4 Tasarım** (`40-urun-tanimi.md`): 16 başlık — vizyon, problem, hedef kullanıcı,
     değer önerisi, rakip analizi özeti, farklılaşma, çalışma mantığı, kullanıcı akışları,
     temel özellikler, ileri özellikler, MVP kapsamı, teknik beklentiler, performans,
     UI beklentileri, geliştirme aşamaları, başarı kriterleri.
   - **S5 Prompt** (`50-agentspace-prompt.md`): `evil_prompt.py` şablonuyla Agent Solis
     başlangıç promptu; kalite kontrolü 9 maddeyi (§5) zorunlu başlık olarak denetler,
     eksikse 1 düzeltme turu.
   - Aşama başarısızlığı: 2 tekrar → `hatali`, döngü durur (kontrolsüz üretim yok).
3. Dedupe (§6): S2'den sonra imza `fikir-indeksi.json` ile Jaccard benzerliği + GPT-OSS
   hakem karşılaştırması; eşik %70 → fikir reddedilir, S1'e dönülür (1 aday daha denenir,
   en fazla 2 red denemesi/gün).
4. Bağlam yönetimi: aşama çıktılarından `ozet()` üreten yardımcı (son 1-2k karakter),
   tam metinler yalnız dosyada; her aşamada `max_tokens` sınırı.

## Self-testler (offline)
1. Durum makinesi geçerli/ geçersiz geçişler + atomik yazma + resume turu.
2. Groq transport-mock ile S1→S5 tam koşu: 5 dosya + sources.json oluşuyor.
3. Bozuk aşama çıktısı → doğrulama hatası → retry → ikinci hata → `hatali`.
4. Dedupe: benzer fikir reddediliyor, farklı fikir geçiyor.
5. S5 kalite kontrolü: eksik başlıklı prompt → düzeltme turu → tam prompt.

## Kabul Kriterleri
- [ ] Self-testler yeşil (5/5).
- [ ] Manuel tam koşu: `Documents\AgentSpace-Evil\proje\NNN-slug\` altında 5 doküman + kaynaklar.
- [ ] Süreç öldürülüp yeniden başlatılınca kaldığı aşamadan devam ediyor.
- [ ] Aynı benzerlikte ikinci fikir üretilmiyor (indeks çalışıyor).

## Riskler
- Model çıktı formatı kayması → katı doğrulama + JSON modu + retry.
- Uzun bağlam → özetleme disiplini + aşama başına token sınırı (usage.jsonl'dan izlenir).
