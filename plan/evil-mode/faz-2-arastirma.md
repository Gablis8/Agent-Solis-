# Faz 2 — Web Araştırma Modülü (Anahtarsız Kaynaklar)

**Durum:** ✅ TAMAM (12.11.2026) / **Önceki faz:** 1 / **Sonraki faz:** 3

## Amaç
Evil Mode'un kendi model bilgisine güvenmeyip gerçek kullanıcı verisiyle çalışmasını
sağlamak (gereksinim §3). Anahtar gerektirmeyen kaynaklarla başlanır; arayüz soyut
kalır, ileride Tavily/Brave/Serper eklenebilir.

## Dosyalar
| Dosya | İş |
|---|---|
| `backend/evil/evil_research.py` | arama + sayfa çekme + kaynak kaydı |

Mevcut dosyalara dokunuş: **YOK**.

## Adımlar
1. Arayüz: `search(query, kaynak="reddit"|"ddg", limit=5) -> [Bulgu]`;
   `fetch_page(url) -> metin`; `kaynaklari_kaydet(proje_klasoru, bulgular)`.
2. Reddit kaynağı: `https://www.reddit.com/r/{sub}/search.json?q=...&restrict_sr=1&sort=relevance`
   (User-Agent başlığı zorunlu; sonuçlardan başlık + selftext özeti + permalink).
3. DuckDuckGo: `https://html.duckduckgo.com/html/?q=...` → sonuç başlıkları + URL'leri.
4. `fetch_page`: `urllib` ile çekim, HTML etiket temizleme, ~8k karakter kesme,
   istekler arası ≥2 sn (aynı host).
5. Kaynak kaydı `kaynaklar/sources.json`: `{url, baslik, tarih, ozet, dogrulama}` —
   `dogrulama` alanı: `dogrulandi` (kaynak URL'li gerçek alıntı) | `varsayim`
   (model çıkarımı). Aşama çıktılarındaki doğrulanmamış iddialar `⚠️ VARSAYIM` etiketi taşır.
6. Zarif bozulma: ağ hatası/engelleme → boş liste + log; çağıran aşama akışı kırılmaz.

## Self-testler (offline — `python -m backend.evil.evil_research`)
1. HTTP transport-mock ile Reddit JSON → Bulgu listesi doğru ayrıştırılıyor.
2. DDG HTML örnek gövdesi → başlık+URL ayıklama doğru.
3. `fetch_page` etiket temizleme + uzunluk kesme.
4. Kaynak JSON yaz/oku turu; `dogrulama` etiketleri korunuyor.
5. Ağ hatası senaryosu → boş sonuç, istisna yok.

## Kabul Kriterleri
- [ ] Self-testler yeşil (5/5).
- [ ] Canlı duman testi: 1 arama ≥1 kaynak döndürüyor, `sources.json` yazılıyor.
- [ ] Kaynak URL'siz hiçbir bulgu `dogrulandi` olarak işaretlenmiyor.

## Riskler
- Reddit/DDG hız sınırlaması → istek aralığı (2 sn), User-Agent, tek sorgu denemesi + fallback.
- Sayfa çekme engellenirse → yalnızca arama özetleriyle devam; eksik veri `varsayim` işaretlenir.
