"""
prompt_detector.py — Agent Solis kodlama-promptu KONTRATi ve ayiklayicisi.

Problem: Chat'te AI bir "kodlama promptu" urettignde bunu siradan sohbet
mesajlarindan (selamlasma, soru sorma vb.) ayirt etmek ve bastaki
"Iste istedigin prompt:" gibi doldurucu ifadeleri ayiklamak istiyoruz.

Cozum: Dogal dil "sezdirimine" guvenmek yerine YAPISAL KONTRAT kullaniyoruz:
AI, urettigi calistirilabilir promptu her zaman iki etiket arasina yazar:

    [AGENT_SOLIS_PROMPT] ... calistirilabilir prompt ... [/AGENT_SOLIS_PROMPT]

Etiketlerin disinda kalan her sey (preamble, aciklama, kapanis sozu) ATILIR.
Etiket yoksa mesaj siradandir -> HICBIR SEY OpenCode'a gonderilmez.

Sadece standart kutuphane, bagimsiz, unit-test edilebilir.
"""

from __future__ import annotations

import re
from typing import Optional

# ---------------------------------------------------------------------------
# Kontrat sabitleri (frontend/backend arasinda tek kaynak)
# ---------------------------------------------------------------------------

AGENT_PROMPT_START = "[AGENT_SOLIS_PROMPT]"
AGENT_PROMPT_END = "[/AGENT_SOLIS_PROMPT]"

# OpenCode gorev bitis isareti (bridge_listener.DEFAULT_RESULT_MARKER ile AYNI OLMALI).
AGENT_TASK_MARKER = "AGENT_TASK_DONE"

# Bir "calistirilabilir prompt" icin kabul edilebilir minimum uzunluk.
# Bundan kisalari yanlislikla tag'ler arasina girmis bos/elestiri metni sayilir.
_MIN_PROMPT_LEN = 25

_AGENT_OPEN_RE = re.compile(r"\[\s*AGENT_SOLIS_PROMPT\]", re.IGNORECASE)
_AGENT_CLOSE_RE = re.compile(r"\[\s*/\s*AGENT_SOLIS_PROMPT\]", re.IGNORECASE)

_FENCE_RE = re.compile(r"^\s*```[^\n]*\s*|\s*```\s*$", re.DOTALL)

# "N. Adim/Step:" kalibini yakala (eticaret OLMADAN gelen fasli metin).
_ADIM_STEP_RE = re.compile(
    r"(?:^|\s)(?:ad[ıi]m|step)\s*[:#\-]?\s*\d+",
    re.IGNORECASE,
)

# BUG-1 kurtarma: kapanis etiketi unutulmus bloklarin sonuna eklenen sohbet
# sorusu / kapanis sozu turu gurultuyu keser (yalnizca fallback yolunda kullanilir).
_TRAILING_NOISE_RE = re.compile(
    r"^\s*(?:"
    r"devam\s+edelim\s+mi|devam\s+edeyim\s+mi|devam\s+eder\s+miyim|"
    r"devam\s+etmemi\s+ister\s+misin(?:iz)?|devam\s+edecek\s+miyiz|"
    r"devam\s+ettireyim\s+mi|devam\s+edelim\s+ing\b|"
    r"başka\s+bir\s+(?:istek|şey|soru)|baska\s+bir\s+(?:istek|sey|soru)|"
    r"yapmamı\s+ister\s+misin(?:iz)?|yapmami\s+ister\s+misin(?:iz)?|"
    r"bir\s+sor(un)?uz\s+var\s+mi|bir\s+sorun\s+var\s+mi|"
    r"edeyim\s+mi|edelim\s+mi\b|istemez\s+misin|"
    r"should\s+i\s+continue\b|want\s+me\s+to\s+continue\b|"
    r"let\s+me\s+know\s+if\b|anything\s+else\b|bir\s+şey\s+olsun\s+mu|"
    r"bir\s+sey\s+olsun\s+mu"
    r")[^\n]*\?\s*\*?\s*$",
    re.IGNORECASE | re.VERBOSE,
)


# BUG-2: TEK etiket blogunun icinde '→' ile art arda dizilmis IKINCİ GOREV
# baslangiclarini tanir. Boyle durumlarda yalnizca ILK gorev iletilecek, diger
# adimlar bir sonraki 'devam et' ile yeniden uretilecek (Gemini planin sahibi).
_ARROW_TASK_RE = re.compile(
    r"→[\s\*]{0,3}(?:"
    r"(?:\*\*)?\s*(?:ROLE|OBJECTIVE|CONTEXT)\s*[:.]"
    r"|You\s+are\b"
    r"|(?:Ad[ıi]m|Step|Faz|Paso)\s*\d*\s*[:.\-)]"
    r"|(?:Next|Sıradaki|Sonraki?)\s*(?:ad[ıi]m|step|görev|gorev|task|prompt)?\s*[:).\-]?"
    r"|(?:Frontend|Backend|Full.?stack|UI|API)\s+(?:Engineer|Developer)\b"
    r")",
    re.IGNORECASE,
)


def split_bundled_prompt(prompt: str) -> list[str]:
    """Paketlenmis bir promptu alt gorevlerine ayirir (bos kacak havayollari).

    TEK [AGENT_SOLIS_PROMPT] blogunda '→' ile ayrilmis birden cok gorev varsa
    bunlari ayri parcalara boler. Tek gorev varsa [orta] tek elemanli liste.
    """
    prompt = prompt or ""
    parts = []
    pos = 0
    for m in _ARROW_TASK_RE.finditer(prompt):
        seg = prompt[pos:m.start()].strip()
        if seg:
            parts.append(seg)
        pos = m.start()
    tail = prompt[pos:].strip()
    if tail:
        parts.append(tail)
    return parts or [prompt]


def first_task_only(prompt: str) -> str:
    """Paketlenmis bir prompttan YALNIZCA ILK gorevi alir (BUG-2).

    OpenCode'a tek seferde yalnizca su anki adim gider; art arda dizilmis
    diger adimlar bu islemin DIŞINDA birakilir (sonraki 'devam et' ile gelir).
    """
    m = _ARROW_TASK_RE.search(prompt or "")
    if not m:
        return (prompt or "").strip()
    return prompt[: m.start()].rstrip()


# ---------------------------------------------------------------------------
# Ayiklama (BUG-1 guclu parse: kapanis etiketi eksikse de kurtarir)
# ---------------------------------------------------------------------------


def _extract_block(text: str):
    """[AGENT_SOLIS_PROMPT] blogunu kurtarir.

    Donus: (icerik, blok_baslangic, blok_sonu) | icerik yoksa (None, 0, 0).

    - Kapanis etiketi VARSA icerik iki etiket arasindadir (degismez, geriye
      donuk uyumlu).
    - Kapanis etiketi YOKSA (Gemini'nin unuttugu durumlar -> BUG-1) acilis
      etiketinden SONRAKISI alinir; bu fallback YALNIZCA icerik yapisal bir
      gorev metnine benziyorsa gecerli sayilir (ROLE/OBJECTIVE/CONTEXT gibi
      basliklar iceriyor), siradan sohbet mesajlari yanlislikla "gorev" diye
      yakalanmaz. Sondaki 'Devam edelim mi?' turu gurultu kesilir.
    """
    text = text or ""
    om = _AGENT_OPEN_RE.search(text)
    if not om:
        return None, 0, 0
    content_start = om.end()
    cm = _AGENT_CLOSE_RE.search(text, content_start)
    if cm:
        inner = text[content_start:cm.start()]
        end = cm.end()
        closed = True
    else:
        # Kapanis unutulmus: bir sonraki acilis etiketine kadar (yoksa sona) al.
        nm = _AGENT_OPEN_RE.search(text, content_start)
        end = nm.start() if nm else len(text)
        inner = text[content_start:end]
        closed = False
    inner = _FENCE_RE.sub("", inner).strip()
    if len(inner) < _MIN_PROMPT_LEN or not _contains_letter(inner):
        return None, 0, 0
    if not closed:
        if not looks_like_untagged_task(inner):
            return None, 0, 0
        inner = _trim_trailing_noise(inner)
        if not inner:
            return None, 0, 0
    return inner, om.start(), end


def _trim_trailing_noise(content: str) -> str:
    """Fallback iceriginin sonda kalan 'Devam edelim mi?' turi satirlarini atar."""
    lines = content.split("\n")
    while lines:
        last = lines[-1].strip()
        if not last:
            lines.pop()
            continue
        # Madde/isaret ile baslayan satir gorevin kendisi olabilir; kesme.
        if last.startswith(("-", "*", "•", "**")) and len(last) > 2:
            break
        if _TRAILING_NOISE_RE.match(last):
            lines.pop()
            continue
        break
    return "\n".join(lines).strip()


def has_agent_prompt(text: str) -> bool:
    """Metinde kurtarilabilir [AGENT_SOLIS_PROMPT] blogu var mi (kapanis eksikse de)."""
    content, _, _ = _extract_block(text)
    return content is not None


def extract_agent_prompt(text: str) -> Optional[str]:
    """Metinden gecerli kodlama promptunu ayiklar (kapanis etiketi eksikse de).

    - Etiket yoksa -> None (siradan mesaj, OpenCode'a gonderilmez).
    - Etiketlerin disindaki tum sozler (preamble dahil) otomatik atilir.
    - Kapanis etiketi UNUTULMUSSA ama icerik yapisal bir goreve benziyorsa
      icerik kurtarilir (BUG-1); sonda kalan 'Devam edelim mi?' turu gurultu
      atilir. Yapisal olmayan/sohbet metinleri kurtarilMAZ.
    - Etiket icine sarmalanis isaretli kod blogu (```) varsa cikarilir.
    - Icerik '→' ile ayrilmis birden cok gorev iceriyorsa YALNIZCA ILK görev
      dondurulur (BUG-2); kalan adimlar bir sonraki devamda uretilir.
    - Icerik cok kisa / bos ise -> None.

    Args:
        text: AI'nin ham yaniti.

    Returns:
        Calistirilabilir prompt metni ya da None.
    """
    content, _, _ = _extract_block(text)
    if content is None:
        return None
    return first_task_only(content)


def _contains_letter(text: str) -> bool:
    return any(ch.isalpha() for ch in text)


def split_agent_prompt(text: str) -> tuple[str, Optional[str]]:
    """Metni (on-soz, prompt) olarak ayirir (kapanis eksikse de kurtarir).

    - Prompt blogu yoksa -> (metin, None) doner (siradan sohbet).
    - Varsa -> etiketlerin DISINDA kalan her sey (preamble / kisa aciklama)
      on-soz olur, icerik geri doner. Prompt cok kisa/bos ise (metin, None).
    """
    text = text or ""
    content, start, end = _extract_block(text)
    if content is None:
        return text.strip(), None
    preamble = (text[:start] + text[end:]).strip()
    return preamble, content


def looks_like_untagged_task(text: str) -> bool:
    """Etiket olmadan gelen bir KODLAMA GOREVI metnini ayirt eder.

    Gemini zaman zaman [AGENT_SOLIS_PROMPT] etiketini unutup adimi duz yazi
    yazabilir (ordu: "ROLE:\n..." ile baslayan yapilandirilmis istek). Bu
    yardimci, boyle metinleri "tag-recovery" icin yakalar; siradan sohbet
    mesajlari (seyahaat/tesekkur) yanlis pozitif vermez.

    Args:
        text: AI'nin ham yaniti (eticaret yok sayilir).

    Returns:
        Icerik yapilandirilmis bir kodlama gorevine benziyorsa True.
    """
    s = (text or "").strip().lower()
    if not s or len(s) < 40:
        return False
    structural = (
        "role:" in s
        or "objective:" in s
        or "context:" in s
        or "acceptance criteria" in s
        or "implementation:" in s
        or "testing:" in s
        or "adim:" in s
        or "gorev:" in s
        or "adım:" in s
        or "görev:" in s
    )
    if structural:
        return True
    # "N. Adim: ..." ya da "Adim N: ..." kalibi (etiket olmadan fasli metin).
    if _ADIM_STEP_RE.search(s):
        return True
    return False


# ---------------------------------------------------------------------------
# Prompt dekorasyonu (OpenCode ciktisinin nerede bittigini yakalamak icin)
# ---------------------------------------------------------------------------


def build_output_contract(prompt: str, marker: str = AGENT_TASK_MARKER) -> str:
    """Prompt'un sonuna 'gorev bitis isareti' kontratini ekler.

    OpenCode ciktisinin (stdout/stderr) nerede bittigini guvenilir yakalayabilmek
    icin ajanin son iletisine bir isaret satiri eklenir; bridge_listener bu
    satiri feed_incoming akisinda arayip sonucu orada bitirir.
    """
    prompt = (prompt or "").rstrip()
    return (
        f"{prompt}\n\n"
        "--- OUTPUT CONTRACT (Agent Solis otomatik kopru) ---\n"
        "Gorev tamamlaninca, son mesajinin EN SON satirina kelimesi kelimesine "
        f"su isareti ekle:\n{marker}\n"
        "Bu sadece bitis bildirimidir; kod degisikliklerini dosyalara yazmaya devam et."
    )


# ---------------------------------------------------------------------------
# Self-test (offline, API gerekmez): python backend/prompt_detector.py
# ---------------------------------------------------------------------------

def _self_test() -> None:
    cases = [
        # (input, beklenen cikti | None)
        ("Merhaba, nasilsin?", None),
        ("Gunaydin!", None),
        ("Bana bir API anahtari verir misin?", None),
        # Preamble + tagged prompt -> sadece iceri alinir.
        (
            "Iste istedigin prompt:\n[AGENT_SOLIS_PROMPT]\n"
            "ROLE\nYou are a senior engineer.\nOBJECTIVE\nBuild a calculator.\n"
            "[/AGENT_SOLIS_PROMPT]\nIyi calismalar!",
            "ROLE\nYou are a senior engineer.\nOBJECTIVE\nBuild a calculator.",
        ),
        # Kucuk harfli etiketler de calisir (IGNORECASE).
        (
            "sohbet aciklamasi [agent_solis_prompt]Adim 1: proje iskeleti olustur. "
            "Bu adimda bos bir web uygulamasinin temel dosyalarini kur: index.html, "
            "style.css ve app.js. Terminalde acilabilir sekilde yapilandir.[/agent_solis_prompt]",
            "Adim 1: proje iskeleti olustur. Bu adimda bos bir web uygulamasinin "
            "temel dosyalarini kur: index.html, style.css ve app.js. Terminalde "
            "acilabilir sekilde yapilandir.",
        ),
        # Eticaret blogunun icine kod fence sarmalanmis -> fence cikar.
        (
            "[AGENT_SOLIS_PROMPT]\n```\nROLE: developer\nOBJECTIVE: write tests\n"
            "Verify with pytest.\n```\n[/AGENT_SOLIS_PROMPT]",
            "ROLE: developer\nOBJECTIVE: write tests\nVerify with pytest.",
        ),
# Bos / cok kisa icerik -> None.
    (f"[AGENT_SOLIS_PROMPT]      [/AGENT_SOLIS_PROMPT]", None),
    (f"[AGENT_SOLIS_PROMPT]kisa[/AGENT_SOLIS_PROMPT]", None),
    # Acilis etiketi var ama kapanis yok -> icerik yapisal DEGILSE None.
    ("[AGENT_SOLIS_PROMPT] eksik kapanis", None),
    # BUG-1 kurtarma: kapanis etiketi UNUTULMUS ama yapisal gorev -> kurtarilir.
    (
        "[AGENT_SOLIS_PROMPT]\nROLE: developer\nOBJECTIVE: build signup page "
        "with client validation, password hashing and clear error messages so "
        "the form works reliably.\nIMPLEMENTATION: create signup.html, "
        "signup.js.\nACCEPTANCE CRITERIA: form validates input and shows errors.",
        "ROLE: developer\nOBJECTIVE: build signup page with client validation, "
        "password hashing and clear error messages so the form works reliably.\n"
        "IMPLEMENTATION: create signup.html, signup.js.\n"
        "ACCEPTANCE CRITERIA: form validates input and shows errors.",
    ),
    # BUG-1 kurtarma: sondaki 'Devam edelim mi?' gurultusu kesilir.
    (
        "[AGENT_SOLIS_PROMPT]\nROLE: developer\nOBJECTIVE: add login page with "
        "email and password fields and session handling so users can sign in.\n"
        "IMPLEMENTATION: create login.js, wire the route.\n"
        "ACCEPTANCE CRITERIA: login validates and stores session.\n\n"
        "Devam edelim mi?",
        "ROLE: developer\nOBJECTIVE: add login page with email and password "
        "fields and session handling so users can sign in.\n"
        "IMPLEMENTATION: create login.js, wire the route.\n"
        "ACCEPTANCE CRITERIA: login validates and stores session.",
    ),
    # BUG-1: kapanissiz ama YAPISAL OLMAYAN (sohbet) -> kurtarilMAZ.
    (
        "kullanici sadece soru soruyor [AGENT_SOLIS_PROMPT] buradaki isaret "
        "sistemi nedir vesilesiyle hicbir gorev uretmeden aciklama yapiyorum "
        "devam etmek isterseniz soyleyin",
        None,
    ),
    # BUG-1: ikinci bir acilis etiketi gelirse fallback orada durur.
    (
        "[AGENT_SOLIS_PROMPT]\nROLE: writer\nOBJECTIVE: draft README with "
        "install instructions and usage examples so developers can start "
        "quickly.\nIMPLEMENTATION: create README.md.\n"
        "[AGENT_SOLIS_PROMPT]\nROLE: second",
        "ROLE: writer\nOBJECTIVE: draft README with install instructions and "
        "usage examples so developers can start quickly.\n"
        "IMPLEMENTATION: create README.md.",
    ),
    # BUG-2: '→' ile paketlenmis ikinci gorev -> YALNIZCA ilk gorev doner.
    (
        "[AGENT_SOLIS_PROMPT]ROLE: FE developer\nOBJECTIVE: build product list "
        "page with a responsive grid and mock data so users can browse "
        "items.\nIMPLEMENTATION: create Products.jsx.\nACCEPTANCE CRITERIA: "
        "grid renders.\n\n→ You are a front‑end developer continuing the UI "
        "build, OBJECTIVE: create product detail page with gallery, quantity "
        "and add-to-cart placeholder buttons so users can view a product.",
        "ROLE: FE developer\nOBJECTIVE: build product list page with a "
        "responsive grid and mock data so users can browse items.\n"
        "IMPLEMENTATION: create Products.jsx.\nACCEPTANCE CRITERIA: grid renders.",
    ),
    # BUG-2: '→Backend developer (...)' kalibi da ayrilir.
    (
        "[AGENT_SOLIS_PROMPT]ROLE: FE developer\nOBJECTIVE: create static UI "
        "skeleton with tables and modals so product pages are ready.\n"
        "IMPLEMENTATION: index.html.\n"
        "→Backend developer (Node.js, Express) CONTEXT: frontend is ready, "
        "OBJECTIVE: create REST API endpoints so data flows.",
        "ROLE: FE developer\nOBJECTIVE: create static UI skeleton with tables "
        "and modals so product pages are ready.\nIMPLEMENTATION: index.html.",
    ),
    # BUG-2 yanlis-pozitif: aslina akis tarifleyen ok gorev-BASLATMAZ -> komple kalir.
    (
        "[AGENT_SOLIS_PROMPT]ROLE: UI dev\nOBJECTIVE: add cart interactions "
        "so users click add button → opens modal picker, and quantity "
        "updates in place.\nIMPLEMENTATION: cart.js.",
        "ROLE: UI dev\nOBJECTIVE: add cart interactions so users click add "
        "button → opens modal picker, and quantity updates in place.\n"
        "IMPLEMENTATION: cart.js.",
    ),
]

    # split_agent_prompt vaka lari: (input, beklenen onsoz, beklenen prompt)
    split_cases = [
        ("Normal soru?", "Normal soru?", None),
        (
            "1. Adim: Arayuz tasarlaniyor...\n"
            "[AGENT_SOLIS_PROMPT]Object: index.html olustur. Bu adimda bos bir "
            "web uygulamasi sayfasi kurulacak ve tarayicida acilabilir olacak."
            "[/AGENT_SOLIS_PROMPT]",
            "1. Adim: Arayuz tasarlaniyor...",
            "Object: index.html olustur. Bu adimda bos bir web uygulamasi "
            "sayfasi kurulacak ve tarayicida acilabilir olacak.",
        ),
        ("etiket yok", "etiket yok", None),
        # BUG-1: kapanis etiketi unutulmus -> on-soz + kurtarilan icerik.
        (
            "3. Adim: hata yonetimi\n[AGENT_SOLIS_PROMPT]ROLE: developer\n"
            "OBJECTIVE: add error handling middleware so all endpoints return "
            "json errors instead of exceptions.\nIMPLEMENTATION: create errors.js.",
            "3. Adim: hata yonetimi",
            "ROLE: developer\nOBJECTIVE: add error handling middleware so all "
            "endpoints return json errors instead of exceptions.\n"
            "IMPLEMENTATION: create errors.js.",
        ),
    ]
    failures = 0
    for idx, (inp, expected) in enumerate(cases, start=1):
        result = extract_agent_prompt(inp)
        if result != expected:
            failures += 1
            print(f"[{idx}] FAIL")
            print(f"    beklenen : {expected!r}")
            print(f"    alinan   : {result!r}")

    for inp, exp_preamble, exp_prompt in split_cases:
        preamble, prompt = split_agent_prompt(inp)
        if preamble != exp_preamble or prompt != exp_prompt:
            failures += 1
            print("[split] FAIL")
            print(f"    beklenen : {exp_preamble!r} | {exp_prompt!r}")
            print(f"    alinan   : {preamble!r} | {prompt!r}")

    # build_output_contract isaret icermeli.
    contract = build_output_contract("Gorev promptu")
    if AGENT_TASK_MARKER not in contract:
        failures += 1
        print("[contract] FAIL: marker eksik")

    # split_bundled_prompt: '→' ile paketlenmis iki gorevu dogru ayiriyor mu.
    bundled = (
        "ROLE: a\nOBJECTIVE: first task description that is long enough.\n"
        "→ You are a front‑end developer, OBJECTIVE: second task that should "
        "be split away."
    )
    segs = split_bundled_prompt(bundled)
    if len(segs) != 2 or "second task" in segs[0]:
        failures += 1
        print("[split_bundled] FAIL:", segs)

    if failures:
        raise SystemExit(f"prompt_detector self-test FAIL (hata sayisi={failures})")
    print("[OK] prompt_detector self-test gecti "
          f"({len(cases)} ayiklama + {len(split_cases)} split + output-contract).")


if __name__ == "__main__":
    _self_test()