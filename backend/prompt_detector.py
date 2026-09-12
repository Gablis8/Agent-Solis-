"""
prompt_detector.py — AgentSpace kodlama-promptu KONTRATi ve ayiklayicisi.

Problem: Chat'te AI bir "kodlama promptu" urettignde bunu siradan sohbet
mesajlarindan (selamlasma, soru sorma vb.) ayirt etmek ve bastaki
"Iste istedigin prompt:" gibi doldurucu ifadeleri ayiklamak istiyoruz.

Cozum: Dogal dil "sezdirimine" guvenmek yerine YAPISAL KONTRAT kullaniyoruz:
AI, urettigi calistirilabilir promptu her zaman iki etiket arasina yazar:

    [AGENTSPACE_PROMPT] ... calistirilabilir prompt ... [/AGENTSPACE_PROMPT]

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

AGENT_PROMPT_START = "[AGENTSPACE_PROMPT]"
AGENT_PROMPT_END = "[/AGENTSPACE_PROMPT]"

# OpenCode gorev bitis isareti (bridge_listener.DEFAULT_RESULT_MARKER ile AYNI OLMALI).
AGENT_TASK_MARKER = "AGENT_TASK_DONE"

# Bir "calistirilabilir prompt" icin kabul edilebilir minimum uzunluk.
# Bundan kisalari yanlislikla tag'ler arasina girmis bos/elestiri metni sayilir.
_MIN_PROMPT_LEN = 25

_AGENT_BLOCK_RE = re.compile(
    r"\[AGENTSPACE_PROMPT\](.*?)\[/AGENTSPACE_PROMPT\]",
    re.DOTALL | re.IGNORECASE,
)

_FENCE_RE = re.compile(r"^\s*```[^\n]*\s*|\s*```\s*$", re.DOTALL)


# ---------------------------------------------------------------------------
# Ayiklama
# ---------------------------------------------------------------------------


def has_agent_prompt(text: str) -> bool:
    """Metinde en az bir gecerli [AGENTSPACE_PROMPT] blogu olup olmadigini soyler."""
    return _AGENT_BLOCK_RE.search(text or "") is not None


def extract_agent_prompt(text: str) -> Optional[str]:
    """Metinden ilk gecerli kodlama promptunu ayiklar.

    - Etiket yoksa -> None (siradan mesaj, OpenCode'a gonderilmez).
    - Etiketlerin disindaki tum sozler (preamble dahil) otomatik atilir.
    - Etiket icine sarilmis isaretli kod blogu (```) varsa cikarilir.
    - Icerik cok kisa / bos ise -> None.

    Args:
        text: AI'nin ham yaniti.

    Returns:
        Calistirilabilir prompt metni ya da None.
    """
    text = text or ""
    match = _AGENT_BLOCK_RE.search(text)
    if not match:
        return None
    inner = match.group(1)
    inner = _FENCE_RE.sub("", inner).strip()
    if len(inner) < _MIN_PROMPT_LEN or not _contains_letter(inner):
        return None
    return inner


def _contains_letter(text: str) -> bool:
    return any(ch.isalpha() for ch in text)


def split_agent_prompt(text: str) -> tuple[str, Optional[str]]:
    """Metni (on-soz, prompt) olarak ayirir.

    - Prompt blogu yoksa -> (metin, None) doner (siradan sohbet).
    - Varsa -> etiketlerin DISINDA kalan her sey (preamble / kisa aciklama)
      baslar, icerik geri doner. Prompt cok kisa/bos ise de (metin, None).
    """
    text = text or ""
    match = _AGENT_BLOCK_RE.search(text)
    if not match:
        return text.strip(), None
    inner = _FENCE_RE.sub("", match.group(1)).strip()
    if len(inner) < _MIN_PROMPT_LEN or not _contains_letter(inner):
        return text.strip(), None
    preamble = (text[: match.start()] + text[match.end() :]).strip()
    return preamble, inner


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
        "--- OUTPUT CONTRACT (AgentSpace otomatik kopru) ---\n"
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
            "Iste istedigin prompt:\n[AGENTSPACE_PROMPT]\n"
            "ROLE\nYou are a senior engineer.\nOBJECTIVE\nBuild a calculator.\n"
            "[/AGENTSPACE_PROMPT]\nIyi calismalar!",
            "ROLE\nYou are a senior engineer.\nOBJECTIVE\nBuild a calculator.",
        ),
        # Kucuk harfli etiketler de calisir (IGNORECASE).
        (
            "sohbet aciklamasi [agentspace_prompt]Adim 1: proje iskeleti olustur. "
            "Bu adimda bos bir web uygulamasinin temel dosyalarini kur: index.html, "
            "style.css ve app.js. Terminalde acilabilir sekilde yapilandir.[/agentspace_prompt]",
            "Adim 1: proje iskeleti olustur. Bu adimda bos bir web uygulamasinin "
            "temel dosyalarini kur: index.html, style.css ve app.js. Terminalde "
            "acilabilir sekilde yapilandir.",
        ),
        # Eticaret blogunun icine kod fence sarmalanmis -> fence cikar.
        (
            "[AGENTSPACE_PROMPT]\n```\nROLE: developer\nOBJECTIVE: write tests\n"
            "Verify with pytest.\n```\n[/AGENTSPACE_PROMPT]",
            "ROLE: developer\nOBJECTIVE: write tests\nVerify with pytest.",
        ),
# Bos / cok kisa icerik -> None.
    (f"[AGENTSPACE_PROMPT]      [/AGENTSPACE_PROMPT]", None),
    (f"[AGENTSPACE_PROMPT]kisa[/AGENTSPACE_PROMPT]", None),
    # Acilis etiketi var ama kapanis yok -> None.
    ("[AGENTSPACE_PROMPT] eksik kapanis", None),
]

    # split_agent_prompt vaka lari: (input, beklenen onsoz, beklenen prompt)
    split_cases = [
        ("Normal soru?", "Normal soru?", None),
        (
            "1. Adim: Arayuz tasarlaniyor...\n"
            "[AGENTSPACE_PROMPT]Object: index.html olustur. Bu adimda bos bir "
            "web uygulamasi sayfasi kurulacak ve tarayicida acilabilir olacak."
            "[/AGENTSPACE_PROMPT]",
            "1. Adim: Arayuz tasarlaniyor...",
            "Object: index.html olustur. Bu adimda bos bir web uygulamasi "
            "sayfasi kurulacak ve tarayicida acilabilir olacak.",
        ),
        ("etiket yok", "etiket yok", None),
    ]
    for inp, exp_preamble, exp_prompt in split_cases:
        preamble, prompt = split_agent_prompt(inp)
        if preamble != exp_preamble or prompt != exp_prompt:
            failures += 1
            print(f"[split] FAIL")
            print(f"    beklenen : {exp_preamble!r} | {exp_prompt!r}")
            print(f"    alinan   : {preamble!r} | {prompt!r}")

    failures = 0
    for idx, (inp, expected) in enumerate(cases, start=1):
        result = extract_agent_prompt(inp)
        if result != expected:
            failures += 1
            print(f"[{idx}] FAIL")
            print(f"    beklenen : {expected!r}")
            print(f"    alinan   : {result!r}")

    # build_output_contract isaret icermeli.
    contract = build_output_contract("Gorev promptu")
    if AGENT_TASK_MARKER not in contract:
        failures += 1
        print("[contract] FAIL: marker eksik")

    if failures:
        raise SystemExit(f"prompt_detector self-test FAIL (hata sayisi={failures})")
    print("[OK] prompt_detector self-test gecti "
          f"({len(cases)} ayiklama + {len(split_cases)} split + output-contract).")


if __name__ == "__main__":
    _self_test()