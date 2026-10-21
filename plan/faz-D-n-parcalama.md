# FAZ D — N Parçalama Sistemi (task_planner)

> DURUM: ⏳ BEKLİYOR (kullanıcı onayı)

Kullanıcı büyük bir iş söyler; sistem işi değerlendirip N parçaya böler
(çok devasa işse 10 parçaya kadar), önce PARÇA 1/N sonra 2/N ... sırayla
üretilir ve otonom çalıştırılır.

## D1. `backend/task_planner.py` (YENİ DOSYA)
- `plan_task(goal, context) -> {"parts": N(1..12), "steps": [{"no","title","scope","deliverable"}]}`
- Tek Gemini flash-lite çağrısı (JSON şeması zorunlu)
- Yerel clamp/doğrulama (N 1..12, her step'de title zorunlu)
- Bozuk JSON -> fallback `parts=3` (akış asla durmaz)
- Offline self-test: sahte Gemini yanıtlarıyla (gerçek API yok)

## D2. `backend/memory_store.py`
- `plans` tablosu: `(goal, parts, plan_json, current_part, status)`
- `set_plan / get_plan / advance_plan / clear_plan`
- `build_context_pack`'e kırpılmaz `[0] ÜRETİM PLANI` bloğu
  (hangi parçada olunduğu her istekte modele hatırlatılır)

## D3. `backend/chat_service.py` — SYSTEM_PROMPT yeniden yazımı
- Sabit "3 FAZ" kuralı KALDIRILIR
- Yerine: "SADECE sıradaki parçayı üret; başlık zorunlu:
  `PARÇA i/N — <başlık>`"
- Korunanlar: tek-etiket disiplini, insan olayı, TASK_COMPLETE,
  giriş-noktası (çalıştırılabilir sonuç) kuralları
- Yeni hedef gelince: `plan_task()` çağrılır, plan hafızaya yazılır
- Mevcut `first_task_only` davranışı (tek etikette ilk görev) ile uyumlu

## D4. `desktop/bridge.py`
- `AUTONOMOUS_MAX_STEPS` sabiti -> `max(plan.parts + 2, 10)` dinamik
- Trace satırları: `📐 Plan: N parça`, `✔ Parça i/N tamamlandı`
- İlerleme: başarılı OpenCode adımında `current_part++`
- Adaptif replan: aynı parçada 2 başarısız fix -> yeniden planla
- Sıfırlama (`reset`) -> `clear_plan`

## D5. UI (minimum)
- Trace'e parça ilerlemesi yansır (ekstra panel yok, minimum dokunuş)

## Kabul kriteri
- Offline self-test (sahte Gemini) ile plan üretimi + ilerleme + replan yeşil
- Sonuç `durum-raporu.md`'ye yazılır, ONAY beklenir
