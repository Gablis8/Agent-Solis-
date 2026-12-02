# Faz 4 — Tam Otomatik Teslim + OpenCode Otomatik Açılış + Bitişte Groq Bildirimi

**Durum:** ✅ TAMAM (12.11.2026) / **Önceki faz:** 3 / **Sonraki faz:** 5

## Amaç
Faz 3'te hazırlanan başlangıç promptunu Agent Solis'e **tam otomatik** aktarmak: klasör
oluşturma → proje geçişi → **`opencode`'u cmd'den otomatik açma** → prompt gönderimi →
izleme → bitişte Groq'a kapanış bildirimi → yeni döngüye hazırlık (döngü tetiği Faz 6'da).

## Dosyalar
| Dosya | İş |
|---|---|
| `backend/evil/evil_engine.py` | worker; teslim akışını sürer (iskelet burada kurulur) |

Mevcut dosyalardaki minimal dokunuşlar:
| Dosya | Kancalar |
|---|---|
| `desktop/bridge.py` | `evilLaunchProject(folder, prompt)` slotu; `projectCompleted`/`projectFailed` sinyalleri (mevcut `_report_project_completion` bridge.py:591 ve timeout/yolardan) |
| `backend/terminal_manager.py` | opencode başlatma yardımı (`write("opencode\r")` — var olan `Terminal.write` yeterliyse dokunuş olmayabilir) |

## Adımlar
1. **Klasör oluşturma:** `evil_projects_root\proje\NNN-slug\` → `00-durum.md` + 5 doküman +
   `kaynaklar\` yazılır; slug üretimi (Türkçe karakter sadeleştirme, benzersiz NNN).
2. **Proje geçişi:** `evilLaunchProject` → mevcut `switchProjectFolder` mantığı
   (bridge.py:191-245 + `_reset_project_state` bridge.py:259-276; epoch sıfırlama,
   hafıza temizliği, terminal yeniden başlatma) programatik sürülür.
3. **OpenCode otomatik açılış (TAM OTOMATİK karar):**
   - Ön kontrol: `where opencode` → yoksa net hata mesajı, durum `hatali`, yeni proje açılmaz.
   - `opencode\r` terminalde yazılır (cmd PTY).
   - **TUI hazır olma doğrulaması:** PTY çıktısında TUI izleri (kutu çizgi karakterleri /
     prompt) + 1.5 sn sessizlik penceresi; timeout 60 sn → `opencode başlatılamadı`
     uyarısı + `hatali`.
   - Zaten çalışır durumda TUI varsa (yeniden deneme) ek komut yazılmaz.
4. **Prompt gönderimi:** hazır olduğunda `chatSend` zincirine kickoff promptu verilir;
   mevcut akış aynen işler (Gemini planlar → `[AGENT_SOLIS_PROMPT]` → OpenCode'a yazım →
   `AGENT_TASK_DONE`). Üretime **kod yazdırmıyoruz**; Agent Solis'in mevcut geliştirme
   mekanizmasını kullanıyoruz (§5: mimariyi Agent Solis/OpenCode belirler).
5. **İzleme kancaları:** `projectCompleted` (TASK_COMPLETE + giriş noktası doğrulaması),
   `projectFailed` (AGENT_RESULT_TIMEOUT 900 sn, otonom adım limiti, hata) → engine'e sinyal.
6. **Bitişte Groq bildirimi (kullanıcı isteği):** `projectCompleted` gelince engine bir
   **kapanış çağrısı** yapar — GPT-OSS-120B'ye proje durumu + kanıtlar (giriş noktası
   sonucu, adım sayısı, `50-agentspace-prompt.md` özeti) gönderilir; modelden:
   1) `60-kapanis.md` değerlendirmesi (başarılı/başarısız + gerekçe + dersler),
   2) fikir indeksi sonuç etiketi, 3) yeni döngü için yön önerisi — istenir.
   Groq'a ulaşılamazsa kapanış yerel yazılır + `bildirim: bekliyor`; döngü kırılmaz.

## Self-testler
1. `evilLaunchProject` kurgu testi: doğru klasöre geçiş + epoch sıfırlama tetikleniyor.
2. TUI hazır olma ayıklayıcı: örnek PTY çıktıları (hazır/hazır değil/timeout).
3. Kapanış çağrısı transport-mock: `60-kapanis.md` + indeks etiketi yazılıyor.
4. Groq kapalıyken kapanış: yerel kayıt + `bekliyor`, istisna yok.

## Kabul Kriterleri
- [ ] Uçtan uca manuel test: S5 çıktısı → otomatik klasör → opencode açılıyor → prompt
      gidiyor → TASK_COMPLETE → `60-kapanis.md` + Groq bildirimi kaydı.
- [ ] `where opencode` başarısızsa ve TUI timeout'ta güvenli `hatali` davranışı.
- [ ] Mevcut manuel akış (elle başlatılmış proje) bozulmamış.

## Riskler
- TUI hazır olma sezgisi yanılabilir → konservatif timeout + kullanıcıya görünür uyarı
  (Faz 5'te durum satırı) + manuel "TEKRAR DENE" butonu.
- Terminal yarış durumları → mevcut `wait_until_idle` (bridge_listener.py:487) deseni kullanılır.
