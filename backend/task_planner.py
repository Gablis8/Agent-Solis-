"""task_planner.py — Iş boyutu -> N parca uretim planlayicisi (FAZ D).

Neden var:
    Eski sistem sabit "3 FAZ" ile calisiyordu; devasa islerde tek prompt
    cok uzun, kucuk islerde gereksizdi. Bu modul kullanici hedefini tek bir
    Gemini cagrisiyla **N parcali plana** donusturur (1..12; cok devasa
    isler 10+ parca). Plan `memory_store.plans` tablosuna yazilir; chat_service
    her istekte modelin bellek paketine "[0] URETIM PLANI" olarak enjekte eder
    ve model SADECE siradaki parcayi uretir ("PARCA i/N — <baslik>").

Tasarim kararlari:
    - TEK API: plan cagrisi da tek Gemini flash-lite modeline gider.
    - BOZULMA GUVENLI: JSON bozuksa/alan eksikse yerel 3'lu FALLBACK plan
      doner; akis asla durmaz (plan olmasa bile model 3 fazli eski davranista).
    - Yerel clamp: N her zaman 1..12; adim sayisi parts'i belirler.
    - Offline test: `python -m backend.task_planner` (sahte Gemini yanitlari).
"""

import json
import logging
import re

from backend.gemini_client import generate_chat_response

logger = logging.getLogger(__name__)

MIN_PARTS = 1
MAX_PARTS = 12
FALLBACK_PARTS = 3

PLANNER_SYSTEM = (
    "Sen Agent Solis'in gorev planlayicisisin. Kullanici bir yazilim isini "
    "tekil adlara (PARCA) bolersin. SADECE tek bir JSON nesnesi dondur; "
    "baska hicbir metin, aciklama veya markdown YAZMA.\n"
    'SEMA: {"parts": N, "steps": [{"no": 1, "title": "...", "scope": "...", '
    '"deliverable": "..."}]}\n'
    "KURALLAR:\n"
    "- parts (N): isin buyuklugune gore 1..12. Kucuk duzenleme/ek=1-2, orta "
    "boy proje=3-5, buyuk proje=6-9, devasa proje=10-12.\n"
    "- steps dizisi TAM N adim icerir ve `no` 1'den baslayarak siralidir.\n"
    "- title: kisa baslik (2-6 kelime). scope: adimin kapsami (1-2 cumle). "
    "deliverable: somut cikti (hangi dosya/ekran/modul uretilecek).\n"
    "- SON adim daima ENTEGRASYON ve BASLATMA olmali: onceki parcalari bagla, "
    "TEK calistirilabilir giris noktasi uret (web: index.html; Node: "
    "package.json + start; Python: main.py) ve nasil calistirilacagini yaz.\n"
    "- Adimlar birbirine bagli olsun; her adim oncekinin ciktisi uzerine kurulsun."
)


def _extract_json(text):
    """Yanittan ilk JSON nesnesini ayiklar (```json bloğu dahil)."""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL | re.IGNORECASE)
    if m:
        s = m.group(1).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(s[start : end + 1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _fallback_plan(goal):
    """Yerel 3'lu yedek plan (akik asla durmasin diye)."""
    steps = [
        {
            "no": 1,
            "title": "Arayuz yapisi",
            "scope": "Gorsel bileşenler ve ekran iskeleti.",
            "deliverable": "index.html (tek giris noktasi) + stil dosyalari",
        },
        {
            "no": 2,
            "title": "Cekirdek mantik",
            "scope": "Veri yapisi ve ana fonksiyonlar.",
            "deliverable": "Uygulama mantigi dosyalari",
        },
        {
            "no": 3,
            "title": "Entegrasyon ve baslatma",
            "scope": "Parcalari bagla, calistirabilir cikti uret.",
            "deliverable": "Calisan giris noktasi + calistirma talimati",
        },
    ]
    return {
        "parts": FALLBACK_PARTS,
        "steps": steps,
        "fallback": True,
        "goal": (goal or "").strip(),
    }


def _normalize_plan(data, goal):
    """Model JSON'unu guvenli plana cevirir; bozuksa fallback doner."""
    if not isinstance(data, dict):
        return _fallback_plan(goal)
    steps_in = data.get("steps")
    if not isinstance(steps_in, list) or not steps_in:
        logger.warning("task_planner: steps eksik/bozuk -> fallback")
        return _fallback_plan(goal)

    steps = []
    for st in steps_in[:MAX_PARTS]:
        if not isinstance(st, dict):
            continue
        title = str(st.get("title") or "").strip() or ("Adim %d" % (len(steps) + 1))
        scope = str(st.get("scope") or "").strip()
        deliverable = str(st.get("deliverable") or "").strip()
        steps.append(
            {
                "no": len(steps) + 1,
                "title": title[:120],
                "scope": scope[:400],
                "deliverable": deliverable[:400],
            }
        )
    if not steps:
        return _fallback_plan(goal)
    parts = max(MIN_PARTS, min(MAX_PARTS, len(steps)))
    return {"parts": parts, "steps": steps, "fallback": False, "goal": (goal or "").strip()}


def plan_task(goal, context=""):
    """Hedefi N parcali uretim planina donusturur (tek Gemini cagrisi).

    `context`: opsiyonel kisa baglam (brief/hafiza ozeti) — plan kalitesini
    artirir; kota icin 1500 karakterle sinirlanir. Kota/hata/bozuk JSON'da
    fallback plan doner (akik asla durmaz).
    """
    goal = (goal or "").strip()
    if not goal:
        return _fallback_plan("")

    user_parts = ["KULLANICININ YAZILIM HEDEFI:\n" + goal[:2000]]
    ctx = (context or "").strip()
    if ctx:
        user_parts.append("PROJE BAGLAMI (varsa):\n" + ctx[:1500])
    user_parts.append(
        "Yukaridaki isi kurallara uygun N parcali plana donustur; SADECE JSON dondur."
    )
    messages = [
        {"role": "system", "content": PLANNER_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]

    try:
        result = generate_chat_response(messages, critical=True)
    except Exception:
        logger.warning("task_planner: plan cagrisi patladi", exc_info=True)
        result = {"success": False}
    if not result.get("success"):
        logger.warning(
            "task_planner: plan alinamadi (%s) -> fallback", result.get("error")
        )
        return _fallback_plan(goal)

    plan = _normalize_plan(_extract_json(result.get("text", "")), goal)
    if plan.get("fallback"):
        logger.warning("task_planner: JSON bozuk -> fallback plan")
    return plan


# ---------------------------------------------------------------------------
# Self-test (offline; sahte Gemini yanitlari): python -m backend.task_planner
# ---------------------------------------------------------------------------

def _self_test():
    import backend.task_planner as tp

    failures = 0
    orig = tp.generate_chat_response

    def check(label, got, expected):
        nonlocal failures
        if got != expected:
            failures += 1
            print(f"[plan] FAIL: {label} -> {got!r} (beklenen {expected!r})")

    try:
        # 1) Gecerli JSON -> normalize (N adim, no sirali, fallback=False).
        valid = {
            "parts": 4,
            "steps": [
                {"no": 1, "title": "Ekranlar", "scope": "UI iskeleti.", "deliverable": "index.html"},
                {"no": 2, "title": "Veri", "scope": "SQLite semasi.", "deliverable": "db.py"},
                {"no": 3, "title": "Mantik", "scope": "Is kurallari.", "deliverable": "app.py"},
                {"no": 4, "title": "Entegrasyon", "scope": "Bagla ve calistir.", "deliverable": "main.py + start"},
            ],
        }
        tp.generate_chat_response = lambda msgs, **k: {
            "success": True,
            "text": "```json\n" + json.dumps(valid, ensure_ascii=False) + "\n```",
        }
        p = tp.plan_task("fatura takip programi")
        check("gecerli: parts", p["parts"], 4)
        check("gecerli: adim sayisi", len(p["steps"]), 4)
        check("gecerli: no sirasi", [s["no"] for s in p["steps"]], [1, 2, 3, 4])
        check("gecerli: fallback", p["fallback"], False)
        check("gecerli: goal", p["goal"], "fatura takip programi")

        # 2) Adim sayisi parts'i belirler; MAX_PARTS kirpmasi.
        big = {"parts": 99, "steps": [
            {"title": "a"}, {"title": "b"}, {"title": "c"}, {"title": "d"},
            {"title": "e"}, {"title": "f"}, {"title": "g"}, {"title": "h"},
            {"title": "i"}, {"title": "j"}, {"title": "k"}, {"title": "l"},
            {"title": "m"}, {"title": "n"},
        ]}
        tp.generate_chat_response = lambda msgs, **k: {
            "success": True, "text": json.dumps(big),
        }
        p2 = tp.plan_task("buyuk is")
        check("kirpma: parts", p2["parts"], 12)
        check("kirpma: adim", len(p2["steps"]), 12)

        # 3) Eksik alanlar tamamlanir (title yoksa 'Adim N').
        sparse = {"steps": [{"scope": "tek scope"}]}
        tp.generate_chat_response = lambda msgs, **k: {
            "success": True, "text": json.dumps(sparse),
        }
        p3 = tp.plan_task("kucuk is")
        check("sparse: parts", p3["parts"], 1)
        check("sparse: title", p3["steps"][0]["title"], "Adim 1")
        check("sparse: fallback", p3["fallback"], False)

        # 4) Bozuk JSON -> FALLBACK (akik durmaz).
        tp.generate_chat_response = lambda msgs, **k: {
            "success": True, "text": "JSON veremiyorum, uzgunum",
        }
        p4 = tp.plan_task("bozuk test")
        check("bozuk: fallback", p4["fallback"], True)
        check("bozuk: parts", p4["parts"], tp.FALLBACK_PARTS)
        check("bozuk: son adim entegrasyon", "Entegrasyon" in p4["steps"][-1]["title"], True)

        # 5) Kota/hata -> FALLBACK.
        tp.generate_chat_response = lambda msgs, **k: {
            "success": False, "skipped": True, "error": "all cooling",
        }
        p5 = tp.plan_task("kota test")
        check("kota: fallback", p5["fallback"], True)

        # 6) Bos hedef -> FALLBACK (goal bos).
        tp.generate_chat_response = lambda msgs, **k: (_ for _ in ()).throw(
            AssertionError("bos hedef cagri URETMEMELI")
        )
        p6 = tp.plan_task("   ")
        check("bos hedef: fallback", p6["fallback"], True)
        check("bos hedef: goal", p6["goal"], "")

        # 7) Adim disindaki tipler listeden dusmeli (robust).
        junk = {"steps": ["string", {"title": "gercek"}, 42, {"title": "ikinci"}]}
        tp.generate_chat_response = lambda msgs, **k: {
            "success": True, "text": json.dumps(junk),
        }
        p7 = tp.plan_task("robust test")
        check("junk: adim sayisi", len(p7["steps"]), 2)
        check("junk: no", [s["no"] for s in p7["steps"]], [1, 2])

    finally:
        tp.generate_chat_response = orig

    if failures:
        raise SystemExit(f"task_planner self-test FAIL (hata sayisi={failures})")
    print(
        "[OK] task_planner self-test gecti (normalize, kirpma, fallback, kota, robust)."
    )


if __name__ == "__main__":
    _self_test()
