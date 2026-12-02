# FIX FAZ 4 — S5 Kimlik Sızıntısı + Kalite Kontrolü (Bug #4)

**Durum:** ✅ TAMAM (12.11.2026) / **Şiddet:** 🟠 YÜKSEK / **Önceki faz:** FIX-3 / **Sonraki:** FIX-5

## Kapsam
Başlangıç promptunda ürünün yanlış tanıtılmasının (kalite düşüklüğünün) düzeltilmesi.

---

## Bug #4 — Ürün "Agent Solis" olarak tanıtılmış

**Belirti:** Üretilen başlangıç promptları ürünü şöyle tanıtıyor:
> "## ÜRÜN TANIMI **Agent Solis**, çoklu yapay zeka fonksiyonlarını … sunan bir
> **yazılım geliştirme ortamıdır**."

Yani **ürün = Agent Solis (geliştirme ortamı)** olarak yazılmış; oysa ürün
"All-in-One AI Hub / AI Fusion" gibi bir üründü. Ajan "geliştirme ortamı"
yapmaya çalıştığı için çıktı karışık/vasat.

**Kök neden (kod):**
- `backend/evil/evil_prompt.py → S5_SISTEM` diyor ki: *"Gorevin, asagidaki urun
  tanimindan hareketle **Agent Solis** icin bir BASLANGIC PROMPTU yazmak.
  Agent Solis, bir yazilim gelistirme ortamidir…"* — model bu tanımı
  **kopyalayıp ürün tanımının içine yazıyor** (her iki projede de aynı hata).
- `kalite_kontrol` 9 zorunlu başlığa bakıyor ama **ürün kimliği tutarlılığını**
  denetlemiyor; sızıntı tespit edilemiyor.
- S5'in bağlamında (`evil_stages._fikir_kosu` → `_asama_uret("S5", …)`) S2'deki
  `urun_adi` açıkça verilmiyor.

**Etkilenen kod:** `backend/evil/evil_prompt.py` (`S5_SISTEM`, `kalite_kontrol`,
`duzeltme_talebi`), `backend/evil/evil_stages.py` (S5 bloğu).

### Düzeltme adımları
1. `evil_prompt.py → S5_SISTEM`:
   - Ürün adı şablona parametre olarak girer: *"Ürünün adı: **{urun_adi}**.
     Promptta ürünü BU ADLA tanıt."*
   - Yasak kural: *"'Agent Solis' adını KULLANMA — o yalnızca bu promptu okuyan
     geliştirme ortamının adıdır; ürünle ilgisi yoktur. Kendi işleyişini anlatma."*
2. `evil_stages._fikir_kosu` S5 bloğu: `urun_adi`'ni (S2 JSON bloğundaki `blok`)
   S5 kullanıcı bağlamına ekler (`_asama_uret("S5", …, ek_bolum="ÜRÜN ADI: …")`).
3. `evil_prompt.kalite_kontrol(metin, urun_adi=None)`:
   - `urun_adi` metinde en az **2 kez** geçmeli.
   - **"Agent Solis" kelimesi hiç geçmemeli** (sızıntı tespiti).
   - Mevcut 9 başlık + uzunluk denetimi korunur.
4. `duzeltme_talebi` bu eksikleri de listeler (tek düzeltme turu yeterli).
5. Self-test: sızıntılı prompt (ürün adı "Agent Solis") → kalite kontrolü
   REDDEDİYOR; düzeltilmiş prompt geçiyor.

### Test Planı (offline)
1. `kalite_kontrol`: "Agent Solis" içeren prompt → geçersiz + eksik listesinde
   "ürün kimliği" notu.
2. `urun_adi` 2'den az geçiyorsa → geçersiz.
3. S5 akışı `urun_adi`'ni bağlama ekliyor (mock gövdede görünüyor).
4. 9 başlık denetimi etkilenmemiş.

## Kabul Kriterleri
- [ ] Üretilen promptta ürün, S2'deki adıyla tanıtılıyor; "Agent Solis" geçmiyor.
- [ ] Kalite kontrolü sızıntıyı otomatik yakalıyor + düzeltme turu çalıştırıyor.
- [ ] Mevcut self-testler yeşil.
