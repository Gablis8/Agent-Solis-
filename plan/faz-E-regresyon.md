# FAZ E — Regresyon, Temizlik ve Kapanış

> DURUM: ⏳ BEKLİYOR (kullanıcı onayı)

## E1. Regresyon testleri
- Hafıza paneli (MEMORY FAZ 3): listele/ara/sil/tercih/budama/export-import
- Review/rollback akışı: BEĞENDİM / BEĞENMEDİM + fix prompt
- Tag-recovery: etiketsiz adımda yeniden üretim
- Otonom devam: TASK_COMPLETE -> durma; auto-continue -> sıradaki parça
- Kota olayları: switch/invalid/all_cooling/wait_done izleri

## E2. Temizlik
- `requirements.txt`: groq bağımlılığı varsa kaldır (kontrol edilecek)
- Kullanıcının eski `config.json`'ı açılışta otomatik temizlenir
  (migrasyon zaten yazıldı) — manuel müdahale GEREKMEZ
- `orchestrator.py` kök dosyası: silinmez, sadece not düşüldü
  (hiçbir yerden import edilmiyor)

## E3. Dokümantasyon
- `plan/durum-raporu.md` final hali yazılır
- `git status` -> değişiklik listesi kullanıcıya sunulur
- (Commit atılmaz; kullanıcı isterse kendisi atar veya isterse biz atarız)

## Kabul kriteri
- Tüm self-testler yeşil
- Uygulama tek Gemini anahtarıyla uçtan uca çalışır durumda
- Kapanış raporu kullanıcıya sunulur
