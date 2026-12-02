# FIX FAZ 3 — Akış Doğruluğu (Bug #5, #6, #7)

**Durum:** ✅ TAMAM (12.11.2026) / **Şiddet:** 🟠 YÜKSEK + 🟡 ORTA / **Önceki faz:** FIX-2 / **Sonraki:** FIX-4

## Kapsam
| Bug | Başlık |
|---|---|
| #5 | Durum geçiş haritası: S5-resume → `fikir_ariyor → prompt_hazir` geçersiz → state drift |
| #6 | Resume'da S2 çalışırken dedupe atlanıyor |
| #7 | "Anahtar yok" hatası kota sayılıyor |

---

## Bug #5 — Durum geçiş haritası (state drift)

**Belirti:** Yalnızca S5 eksikken yeniden başlanınca (örn. S5'te kota/kesik sonrası)
panelde durum yanlış gösterilir; teslim/geliştirme/tamamlandı geçişleri kaydedilmez;
uygulama yeniden başlayınca yanlış resume modu gösterilir.

**Kök neden (kod + mantık):**
- `evil_state.GECERLI_GECISLER`: `FIKIR_ARIYOR` durumundan yalnızca
  `{ARASTIRMA, TASARIM}`'a geçiş serbest; `PROMPT_HAZIR` **serbest değil**.
- `_fikir_kosu(devam=True)` akışı: girişte `gec(FIKIR_ARIYOR)` yapar, eksik
  aşamadan başlar. **S5-only resume'da** S1-S4 blokları atlandığı için ara
  geçişler (`ARASTIRMA`, `TASARIM`) hiç çalışmaz; kapanıştaki `gec(PROMPT_HAZIR)`
  `fikir_ariyor → prompt_hazir` = **geçersiz** → `gec()` False döner, durum
  `fikir_ariyor`'da takılır.
- Kilitlenen durumdan sonra zincirleme bozulur: `teslim_kaydet`
  (`→ teslim_bekliyor` geçersiz), `gelistirme_kaydet` (`→ gelistirme` geçersiz),
  `proje_tamamlandi_isle` (`→ tamamlandi` geçersiz) — hiçbiri kaydedilemez.
  Durum makinesi sessizce yozlaşır (işleyiş bridge bayraklarıyla sürer ama
  kayıt/resume bozulur).

**Etkilenen kod:** `evil_state.GECERLI_GECISLER` + `gec()`, `evil_stages._fikir_kosu`.

### Düzeltme adımları
1. `evil_state.py`: geçiş haritasını gevşet — pipeline durumları (fikir_ariyor,
   arastirma, tasarim, prompt_hazir) birbirine ve ileri yönlere serbest geçebilsin
   (asıl amaç: anlamsız geriye dönüşleri engellemek; ileri sıçramalar resume için
   zorunlu). En basit güvenli kural: **ileri yönlü her geçiş serbest** (dönüş
   numaraları artan), geriye dönüşler yalnızca `_TEMEL` çıkışlarla.
2. `evil_stages._fikir_kosu(devam=True)`: girişte durumu `baslama`'ya göre kur
   (S3→`arastirma`, S4→`tasarim`, S5→`tasarim`) — haritadan bağımsız ikinci koruma.
3. `evil_state` self-testine S5-only resume senaryosu eklensin:
   `fikir_ariyor → prompt_hazir → teslim_bekliyor → gelistirme → tamamlandi`
   zinciri kesintisiz kaydedilebilmeli.

---

## Bug #6 — Resume'da dedupe atlama

**Belirti:** Checkpoint'ten devam edilen fikirde S2 yeniden çalışıyorsa benzerlik
denetimi yapılmıyor; çok benzer fikirler tekrar üretilebiliyor.

**Kök neden (kod):** `_fikir_kosu` içindeki dedupe bloğu `if not devam:` ile
korunuyor. Niyet: dedupe'den zaten geçmiş bir fikirde tekrar sormamak. Ama
`devam=True` + `baslama <= 1` (S1/S2 eksik) durumunda S2 **bu oturumda sıfırdan**
çalışıyor ve dedupe yine atlanıyor → bayrak yanlış değişkene bağlanmış.

**Etkilenen kod:** `evil_stages._fikir_kosu` (dedupe koruma koşulu).

### Düzeltme adımları
1. `s2_calisti` bayrağı ekle: S2 bloğu bu oturumda çalıştıysa dedupe **her zaman**
   çalışsın; yalnızca S2 bu oturumda atlandıysa (eski geçilmiş fikir) atlanır.
2. Self-test: resume-at-S1 senaryosunda dedupe'un çalıştığını doğrula.

---

## Bug #7 — "Anahtar yok" hatasının kota sayılması

**Belirti:** Groq anahtarı yok/geçersizken döngü 5 kez "kota geri çekilmesi" ile
boşuna bekliyor; kullanıcıya "kota" hatası gösteriliyor (asıl neden anahtar yok).

**Kök neden (kod + mantık):** `evil_groq_client.chat()` hem "anahtar yok" hem
"429 kota" durumlarında `skipped=True` dönüyor (eski `llm_router` çağrısındaki
"Groq kapalıysa Gemini'ye düş" semantiğinden kalma). `evil_stages._cagri` bunu
tek `kota` bayrağına indiriyor: `kota = bool(res.get("skipped"))` → anahtar
eksikliği kota politikasına (geri çekilme + 5 deneme) sokuluyor; oysa kota
açılmaz, döngü kalıcı olarak durmalı ve kullanıcı bilgilendirilmeli.

**Etkilenen kod:** `evil_groq_client.chat` (sonuç alanları), `evil_stages._cagri`,
`evil_engine.dongu_karari` (yeni olay tipi).

### Düzeltme adımları
1. `evil_groq_client.chat`: sonuca `reason` alanı ekle:
   `"anahtar_yok" | "kota" | "waf" | "gecersiz_anahtar" | "ag" | "bos" | "hata"`
   (`skipped` geriye dönük korunur).
2. `evil_stages._cagri`: `kota` yalnızca `reason == "kota"`; `anahtar_yok` için
   ayrı `anahtar_hatasi` bayrağı dönsün.
3. `evil_engine.dongu_karari`: `"anahtar_yok"` olayı → **durdur** (retry yok),
   neden metni "Groq anahtarı tanımlı değil; API GİR'den ekleyin."
4. `desktop/bridge.deliverEvilCycleResult`: `anahtar_hatasi` → döngü durur,
   panel mesajı açıklayıcı.

---

## Test Planı (offline)
1. S5-only resume: durum geçiş zinciri tam kaydediliyor (state.json doğrulaması).
2. Resume-at-S1: dedupe çalışıyor (benzer fikir reddediliyor).
3. `anahtar_yok` → `dongu_karari` "durdur"; bekleme/retry yok.
4. Mevcut kota senaryoları (geri çekilme) etkilenmemiş.

## Kabul Kriterleri
- [ ] Resume senaryolarında (S3/S4/S5) durum makinesi `prompt_hazir → teslim_bekliyor
      → gelistirme → tamamlandi` zincirini eksiksiz kaydediyor.
- [ ] Dedupe yalnızca gerçekten geçilmiş fikirlerde atlanıyor.
- [ ] Anahtar yokken döngü hemen duruyor ve kullanıcıyı doğru bilgilendiriyor.
- [ ] Mevcut self-testler yeşil.
