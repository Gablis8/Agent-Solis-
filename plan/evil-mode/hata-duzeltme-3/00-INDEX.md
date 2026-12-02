# Evil Mode — Tekrar Önleme Planı (Aynı Programların Üretilmesi) Dizini

> Kararlar (13.11.2026): kısıtlılık **DENGE** düzeyinde; kapsam **FIX-1 + FIX-2**.

## Sorun
Evil Mode hep aynı programları üretiyordu (örn. 001-ai-fusion ve
002-all-in-one-ai-hub = aynı ürün).

## Kök Nedenler (kanıtlı)
1. **İmza eşleşmesi kelimelere bakıyordu**: iki ürünün imzaları farklı
   kelimelerden oluşuyordu → Jaccard ~0.1 → **0.2 eşiğinin altında → hakem hiç
   çağrılmadı** → "benzersiz" sayıldı.
2. **Üretim dar alanda sıkışıktı**: S1 her seferinde aynı genel sorgularla
   çalıştı → popüler/bariz fikirler tekrarlandı.
3. **Geçmiş bilgisi yoktu**: önceki ürünler S1/S2 bağlamına girmiyordu.

## Kapsam

| Faz | İçerik | Durum |
|---|---|---|
| FIX-1 | Anlamsal dedupe: ürün parmak izi + her zaman hakem (denge) | ✅ TAMAM |
| FIX-2 | Üretim çeşitliliği: sektör rotasyonu + kategori geçmişi + önceki ürünler bağlamı + red limiti ayrımı | ✅ TAMAM |

### FIX-1 — Anlamsal Dedupe
- S2 JSON bloğuna yapısal alanlar: `problem`, `cozum_yaklasimi`,
  `ana_ozellikler`, `alan` → indekse **ürün parmak izi** olarak yazılır
  (eski kayıtlarda `ozet` yoksa `imza`'dan türetilir — geçiş uyumu).
- `_benzerlik_kontrol`: Jaccard ≥ 0.7 = **birebir kopya süzgeci** (anında red,
  hakemsiz). Diğer TÜM durumlarda **GPT-OSS hakem**, ürün ÖZETLERİ üzerinden
  3'lü karar verir: `ayni`/`cok_benzer` → red, `farkli` → geç (gerekçe kayıtlı).
  **Denge kuralı:** aynı problem alanı + anlamlı farklı yaklaşım → geçebilir.
- Hakem çalışmazsa Jaccard sonucuna düşülür — üretim durmaz.

### FIX-2 — Üretim Çeşitliliği
- **Sektör havuzu** (14 alan) + S1'e bağlam: "işlenen alanlar (tekrar girme) +
  sektör havuzu + EN AZ 3 FARKLI sektörden aday".
- **Kategori geçmişi**: indeksteki `alan` kayıtları S1'e verilir.
- S2'ye **önceki ürünlerin özeti** + kural: "aynı problem alanına girme;
  girersen neden farklı olduğunu kanıtla".
- **Benzerlik red limiti** ayrı ve yüksek tutuldu (`max_red=5`) — anlamsal
  dedupe daha çok red üretebildiği için döngü takılmasın.

## Dosyalar
- `backend/evil/evil_stages.py` — S1/S2 şablonları, hakem, dedupe, bağlamlar
- `backend/evil/evil_state.py` — indeks `ozet` alanı
- Self-test'ler: hakem kararları (red/geç/hata), birebir kopya süzgeci,
  çeşitlilik ekleri, indeks özeti.
