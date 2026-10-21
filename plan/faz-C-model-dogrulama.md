# FAZ C — Model Doğrulama (canlı test)

> DURUM: ✅ TAMAMLANDI (18.10.2026)
> SONUÇ: `gemini-2.5-flash-lite` bu hesapta 404 → model
> **`gemini-3.5-flash-lite`** olarak değiştirildi ve canlı doğrulandı.

## C1. Canlı bağlantı testi
- `config_manager.save_gemini_api_key` ile anahtar kaydedilir (kullanıcıdan
  anahtar istenir veya mevcut config'te anahtar varsa kullanılır)
- `gemini_client.test_connection()` çağrılır -> model adı ve yanıt doğrulanır

## C2. Davranış doğrulaması
- `thinking_budget=0` ile tek prompt -> boş yanıt dönmemeli
- 5xx/timeout retry zinciri çalışmalı
- Boş yanıt kurtarma (fallback metin) tetiklenebilir olmalı

## C3. Bilinen riskler
- Model adı hatalıysa 404 -> `config_manager.GEMINI_MODEL` düzeltilir
- ThinkingConfig desteklenmiyorsa `_is_thinking_unsupported` retry'si devrede
- Kota darsa `critical=False` yollar (damıtma) atlamalı, akış durmamalı

## Kabul kriteri
- Tek gerçek Gemini çağrısı başarılı yanıt verir
- Sonuç `durum-raporu.md`'ye yazılır, ONAY beklenir
