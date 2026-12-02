# Evil Mode — Mimari Tasarım

## A. Mevcut Sistemden Yararlanılan Mekanizmalar

| Mekanizma | Konum | Evil Mode Kullanımı |
|---|---|---|
| Sohbet → plan → prompt zinciri | `chat_service.py:1007`, `task_planner.py` | Kickoff promptu bu zincirden geçer; Agent Solis N parçalık plan üretir |
| Prompt yazma / sonucu bekleme | `bridge_listener.py:330, 504` (`send`, `_wait_result`) | Aynen kullanılır; `AGENT_TASK_DONE` izlenir |
| Tamamlanma algılama | `bridge.py:591` (`_report_project_completion`), `bridge.py:547` (`_find_runnable_entry`) | `projectCompleted` sinyaline bağlanır → yeni döngü + Groq bildirimi |
| Proje geçişi | `bridge.py:191` (`switchProjectFolder`), `bridge.py:259` (`_reset_project_state`) | `evilLaunchProject` bunu programatik sürer |
| Arka plan iş kalıbı | `bridge.py:64-87` (`_Task` + `QThreadPool`) | `evil_engine` aynı kalıpta worker olarak koşar |
| Durum makinesi şablonu | `orchestrator.py:226-292` (save/load, status enum) | `evil_state` deseni buradan adapte eder |
| Cooldown/kota deseni | `gemini_key_pool.py:162-182` | Groq 429 geri çekilmesi aynı mantıkla |
| Groq istemci kalıbı | git tarihi `dca5c46:backend/groq_client.py` (urllib, normalize dönüş, asla istisna atmaz) | `evil_groq_client` şablonu |

## B. Yeni Modüller (`backend/evil/`)

### B1. `evil_config.py`
`config.json` içinde **`evil_*`** anahtarları (migrasyon `groq_*` siler, `evil_*` silmez — bu
ayrım Faz 1'de test edilir):
- `evil_enabled`, `evil_groq_api_key`, `evil_groq_model` (= `openai/gpt-oss-120b`)
- `evil_projects_root` (varsayılan `%USERPROFILE%\Documents\AgentSpace-Evil`)
- `evil_auto_launch_opencode` (varsayılan `true` — tam otomatik karar)
- `evil_daily_project_limit` (varsayılan 3), `evil_cycle_cooldown_sn` (30)
- `evil_stage_max_tokens`, `evil_research_min_interval_sn` (2)

### B2. `evil_groq_client.py`
- `chat(messages, system=None, temperature, max_tokens, json_mode=False) -> dict`
  dönüş: `{"success", "text", "model", "status", "usage": {"prompt_tokens", "completion_tokens"}, "duration_sn"}`; **asla istisna fırlatmaz**.
- 5xx → 2 deneme; 429 → üstel geri çekilme (60→600 sn) + `kota_bekliyor` sinyali; 401/403 → anahtar geçersiz.
- Anahtar maskeleme (loglarda asla tam anahtar yok).
- Her çağrı `usage.jsonl`'a tek satır: `{tarih, model, asama, istek_token, cevap_token, sure, durum}`.
- Offline self-test için `transport` enjeksiyonu (gerçek HTTP'siz test).

### B3. `evil_research.py`
- `search(query, kaynak="reddit"|"ddg", limit) -> [Bulgu]`; `fetch_page(url) -> metin`.
- Reddit: `https://www.reddit.com/r/{sub}/search.json?q=...&restrict_sr=1` (User-Agent zorunlu).
- DDG: `https://html.duckduckgo.com/html/?q=...` (HTML'den başlık+URL ayıklama).
- Sayfa çekme: etiket temizleme, ~8k karakter kesme, istekler arası ≥2 sn (tek host için).
- Çıktı `kaynaklar/sources.json`: `{url, baslik, tarih, ozet, dogrulama: "dogrulandi"|"varsayim"}`.
- Ağ hatası → boş sonuç + log (akış asla kırılmaz). Arayüz soyut: `search()`; ileride
  Tavily/Brave/Serper eklenebilir.

### B4. `evil_state.py` + durum dosyaları
- `state.json` (kökte): `{durum, aktif_fikir, asama, asama_gecti_zamani, bugun_proje_sayisi, son_hata}`.
- Her durum geçişinde yazılır → yeniden başlatmada kaldığı aşamadan devam.
- `fikir-indeksi.json`: dedupe imzaları (problem alanı + anahtar kelimeler + tarih + sonuç).

### B5. `evil_stages.py` — aşamalı düşünce sistemi
Her aşama AYRI Groq çağrısıdır; çıktısı dosyaya yazılır, sonraki aşamaya yalnız ÖZET taşınır.

| Aşama | İş | Çıktı |
|---|---|---|
| S1 Keşif | Reddit/DDG taraması → 3-5 problem adayı (kaynaklı) | `10-kesif.md`, `kaynaklar/sources.json` |
| S2 Fikir | Girişimci 12-soru matrisi (gereksinim §2) → 1 ürün fikri | `20-fikir.md` |
| S3 Doğrulama | Rakip analizi + farklılaşma (web araştırması zorunlu; ⚠️ VARSAYIM etiketi) | `30-pazar-analizi.md` |
| S4 Tasarım | 16 başlık (vizyon→başarı kriterleri, gereksinim §4) | `40-urun-tanimi.md` |
| S5 Prompt | Agent Solis başlangıç promptu (§5'teki 9 madde) + kalite kontrol geçişi | `50-agentspace-prompt.md` |

Kurallar: aşama başarısızsa 2 tekrar → sonra `hatali` ve döngü durur. S5'te kalite
kontrolü: prompt 9 maddeyi kapsıyor mu (kendi kendine denetim) → eksikse 1 düzeltme turu.

### B6. `evil_prompt.py`
- Başlangıç promptu şablonu: ürün ne, hangi problem, hedef kitle, çalışma mantığı,
  özellik ilişkileri, kullanıcı akışları, teknik beklentiler, performans/güvenilirlik,
  geliştirme süreci. **Kod istemez** — mimariyi Agent Solis/OpenCode belirler (gereksinim §5).

### B7. `evil_engine.py`
- Tek daemon worker (`_Task` kalıbı); Qt sinyalleriyle GUI'ye durum yayar
  (`evilStatusChanged(str)`, `evilLog(str)`).
- Bekleme durumunda 10-30 sn uyku dilimleri (interruptible; kill-switch anında kesilir).
- Kill-switch: `durdur()` → en geç bir sonraki dilimde kesilir; asla yarım klasör bırakmaz
  (checkpoint sayesinde).

## B8. Proje Bitişinde Groq Bildirimi (kullanıcı isteği + önerilen çözüm)

Kullanıcı isteği: proje bittiğinde Groq API'ine "proje bitti" bildirimi gitsin.

**Uygulanacak çözüm (daha güçlü olan):** `projectCompleted` sinyali gelince engine bir
**"kapanış çağrısı"** yapar — GPT-OSS-120B'ye projenin durumu + kanıtlar (giriş noktası
doğrulama sonucu, adım sayısı, `50-agentspace-prompt.md` özeti) gönderilir ve modelden:

1. `60-kapanis.md` için kapanış değerlendirmesi (başarılı/başarısız + gerekçe + dersler),
2. fikir indeksine yazılacak sonuç etiketi,
3. yeni döngü için tek cümlelik yön önerisi

istenir. Çıktı dosyalanır → 30 sn bekleme → yeni S1 döngüsü. Böylece hem "Groq'a bildirim"
isteği karşılanır hem de kayıt üretken olur. Groq'a ulaşılamazsa: kapanış yerel olarak
yazılır, bildirim `bekliyor` olarak işaretlenir, döngü kırılmaz (sonraki dilimde tekrar denenir).

## C. Proje Klasör Düzeni

```
Documents\AgentSpace-Evil\
├── state.json
├── usage.jsonl
├── fikir-indeksi.json
└── projeler\
    └── 014-fatura-takip-saas\        # = Agent Solis proje klasörü (geliştirme burada)
        ├── 00-durum.md
        ├── 10-kesif.md
        ├── 20-fikir.md
        ├── 30-pazar-analizi.md
        ├── 40-urun-tanimi.md
        ├── 50-agentspace-prompt.md
        ├── 60-kapanis.md             # Faz 4'te döngü sonunda yazılır
        └── kaynaklar\sources.json
```

## D. Otomatik Teslim Akışı (Faz 4 — TAM OTOMATİK)

1. S5 tamam → engine proje klasörünü oluşturur, dokümanları yazar, indekse kaydeder.
2. `evilLaunchProject(folder, prompt)` bridge slotu → mevcut `switchProjectFolder` mantığı
   (epoch sıfırlama, hafıza temizliği, terminal yeniden başlatma).
3. Terminal (cmd) başlar başlamaz **`opencode` komutu yazılır** (`opencode\r`).
4. TUI hazır olma doğrulaması: PTY çıktısında TUI izleri (kutu karakterleri / prompt
   imleci) + 1.5 sn sessizlik; timeout 60 sn → `opencode başlatılamadı` uyarısı,
   döngü `hatali`'ye düşer, yeni proje açmaz. Ön kontrol: `where opencode` yoksa net hata.
5. Prompt mevcut zincirden geçer (chatSend → Gemini plan → OpenCode'a yazım).
6. İzleme: `AGENT_TASK_DONE` / `TASK_COMPLETE` / watchdog (900 sn) / otonom adım limiti.

## E. Güvenlik ve Kontrol (§9)

- Evil Mode yalnızca `evil_projects_root` altında ve kendi oluşturduğu klasörlerde yazar.
- Mevcut/elle açık projelere dokunmaz; klasörler birbirinden izole.
- Silme, dışa yayınlama gibi işlemler UI'dan onay ister.
- Hata/kota/timeout → döngü durur, yeni proje açmaz; panelde kırmızı durum.
- Günlük proje limiti; minimum döngü aralığı; "EVİL MODU DURDUR" her an keser.
- Başarısız projeler `fikir-indeksi.json` + `00-durum.md` içinde kalıcı kayıtlı.
