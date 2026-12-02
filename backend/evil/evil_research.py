# -*- coding: utf-8 -*-
"""Evil Mode — web arastirmasi (anahtarsiz kaynaklar).

Amaç (gereksinim §3): Evil Mode kendi model bilgisiyle pazar VARSAYIMI
uretmez; gercek kullanici verisiyle calisir. Bu modul Reddit kullanici
sikayet/taleplerini ve web arama sonuclarini toplar; her bulgu KAYNAK URL'li
olarak `kaynaklar/sources.json` dosyasina yazilir. Dogrulanmamis cikarimlar
`dogrulama: "varsayim"` olarak isaretlenir — asla gercek bilgi gibi sunulmaz.

Kaynaklar (API anahtari gerekmez):
  - Reddit public JSON: https://www.reddit.com/r/{sub}/search.json?q=...
  - DuckDuckGo HTML:    https://html.duckduckgo.com/html/?q=...
  - Sayfa cekme:        herhangi bir URL'den duz metin (fetch_page)

Tasarim:
  - Ag hatasi hicbir yerde istisna firlatmaz; bos liste / "" doner + log.
  - Istekler arasi `evil_research_min_interval_sn` bekleme (tek host icin nazik).
  - Arayuz soyuttur: ileride Tavily/Brave/Serper gibi ucretli arama API'leri
    `search_*` fonksiyonlari yanina eklenerek `arastir()` icine baglanabilir.

Offline self-test: python -m backend.evil.evil_research
"""

import base64
import html
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from backend.evil import evil_config

logger = logging.getLogger(__name__)

USER_AGENT = "AgentSpace-Evil/1.0 (product research; local desktop app)"
_DEFAULT_TIMEOUT = 20
_PAGE_MAX_CHARS = 8000
_SUMMARY_MAX_CHARS = 300

# Sonuc ozeti icin kabul edilen dogrulama etiketleri (gereksinim §3).
DOGRULANDI = "dogrulandi"
VARSAYIM = "varsayim"

_REDDIT_BASE = "https://www.reddit.com"
_DDG_URL = "https://html.duckduckgo.com/html/"
_DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"

# Sonuc baglantisi + ozet desenleri (tek/cift tirnak farkina duyarsiz).
_A_TAG_RE = re.compile(r"<a\b[^>]*>(.*?)</a>", re.S | re.I)
_HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.S | re.I)
_CLASS_RE = re.compile(r"""class=["']([^"']*)["']""", re.S | re.I)
_SNIPPET_RE = re.compile(
    r"""class=["'][^"']*result__snippet[^"']*["'][^>]*>(.*?)</(?:a|td|span|div)>""",
    re.S | re.I,
)
# DDG lite surumu: <td class='result-snippet'>...</td>
_SNIPPET_LITE_RE = re.compile(
    r"""class=["'][^"']*result-snippet[^"']*["'][^>]*>(.*?)</td>""", re.S | re.I
)
# Bing: <li class="b_algo"> bloklari icinde <h2><a href> + <p> ozet.
_BING_BLOCK_RE = re.compile(r'<li class="b_algo".*?</li>', re.S | re.I)
_BING_ANCHOR_RE = re.compile(
    r"""<h2>\s*<a[^>]*href=["']([^"']+)["'][^>]*>(.*?)</a>""", re.S | re.I
)
_BING_SNIPPET_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.S | re.I)

# Son istek zamani (host bazli naziklik bekleme).
_last_request_ts = {}


# ---------------------------------------------------------------------------
# Temel HTTP + metin yardimcilari
# ---------------------------------------------------------------------------

def _get(url, timeout=_DEFAULT_TIMEOUT):
    """Tek HTTP GET. (status, text, headers) doner.

    Yalnizca AG hatasinda `urllib.error.URLError` firlatir (cagiran yakalar);
    HTTP hata kodlari `status` olarak doner.
    """
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html, application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            charset = None
            try:
                charset = resp.headers.get_content_charset()
            except Exception:
                charset = None
            text = raw.decode(charset or "utf-8", "replace")
            return resp.status, text, dict(resp.headers)
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        return e.code, raw, dict(e.headers or {})


def _throttle(url):
    """Ayni hosta giden istekler arasinda nazik bekleme (hata yutar)."""
    try:
        interval = int(evil_config.get_evil_research_min_interval_sn())
        if interval <= 0:
            return
        host = urllib.parse.urlparse(url).netloc
        last = _last_request_ts.get(host)
        now = time.time()
        if last is not None:
            wait = interval - (now - last)
            if wait > 0:
                time.sleep(wait)
        _last_request_ts[host] = time.time()
    except Exception:
        logger.debug("throttle atlandi", exc_info=True)


def _clean_text(fragment):
    """HTML parcasi icinden duz metin cikarir (etiket + entity temizleme)."""
    text = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", fragment or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def ozetle(metin, uzunluk=_SUMMARY_MAX_CHARS):
    """Metni kisa ozete indirir (asim varsa '...' ile biter)."""
    text = re.sub(r"\s+", " ", str(metin or "")).strip()
    if len(text) <= uzunluk:
        return text
    return text[: uzunluk - 1].rstrip() + "..."


def _bulgu(kaynak, baslik, url, ozet, tarih="", dogrulama=DOGRULANDI, ek=None):
    """Standart bulgu kaydi (sozluk; JSON-uyumlu)."""
    return {
        "kaynak": kaynak,
        "baslik": ozetle(baslik, 200),
        "url": url,
        "ozet": ozetle(ozet),
        "tarih": tarih or "",
        "dogrulama": dogrulama,
        "ek": ek or {},
    }


# ---------------------------------------------------------------------------
# Reddit (kullanici sikayet/talep kaynagi)
# ---------------------------------------------------------------------------

def _parse_reddit(raw, limit=4):
    """Reddit search.json govdesini bulgulara cevirir (bozuksa bos liste)."""
    try:
        data = json.loads(raw)
    except Exception:
        return []
    children = (data.get("data") or {}).get("children") or []
    out = []
    for child in children[: max(1, int(limit))]:
        post = child.get("data") or {}
        title = _clean_text(post.get("title") or "")
        if not title:
            continue
        permalink = str(post.get("permalink") or "")
        url = permalink if permalink.startswith("http") else (_REDDIT_BASE + permalink)
        body = _clean_text(post.get("selftext") or "")
        ts = post.get("created_utc")
        tarih = ""
        try:
            tarih = time.strftime("%Y-%m-%d", time.gmtime(float(ts)))
        except Exception:
            tarih = ""
        out.append(
            _bulgu(
                "reddit",
                title,
                url,
                body,
                tarih=tarih,
                ek={
                    "subreddit": str(post.get("subreddit") or ""),
                    "puan": int(post.get("score") or 0),
                    "yorum": int(post.get("num_comments") or 0),
                },
            )
        )
    return out


def search_reddit(query, sub=None, limit=4):
    """Reddit'te arama yapar. `sub` verilirse o subreddit'te, yoksa genelde."""
    query = str(query or "").strip()
    if not query:
        return []
    params = {
        "q": query,
        "restrict_sr": "1" if sub else "0",
        "sort": "relevance",
        "limit": str(max(1, int(limit))),
    }
    if sub:
        url = "%s/r/%s/search.json?%s" % (
            _REDDIT_BASE,
            urllib.parse.quote(str(sub).strip()),
            urllib.parse.urlencode(params),
        )
    else:
        url = "%s/search.json?%s" % (_REDDIT_BASE, urllib.parse.urlencode(params))
    _throttle(url)
    try:
        status, raw, _ = _get(url)
    except urllib.error.URLError as e:
        logger.info("Reddit araması başarısız: %s", getattr(e, "reason", e))
        return []
    except Exception as e:
        logger.info("Reddit araması hatası: %s", type(e).__name__)
        return []
    if not (200 <= status < 300):
        logger.info("Reddit HTTP %s döndü", status)
        return []
    return _parse_reddit(raw, limit=limit)


# ---------------------------------------------------------------------------
# DuckDuckGo (genel web aramasi)
# ---------------------------------------------------------------------------

def _decode_ddg_href(href):
    """DDG'nin /l/?uddg=... sarmalayicisini gercek URL'ye acar."""
    href = html.unescape(href or "")
    if href.startswith("//"):
        href = "https:" + href
    try:
        parsed = urllib.parse.urlparse(href)
        if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
            qs = urllib.parse.parse_qs(parsed.query)
            target = (qs.get("uddg") or [""])[0]
            if target:
                return target
    except Exception:
        pass
    return href


def _parse_ddg_page(raw, limit=5, anchor_class="result__a", snippet_re=_SNIPPET_RE):
    """DDG (html/lite) sonuclarini bulgulara cevirir (bozuksa bos liste)."""
    out = []
    if not raw:
        return out
    snippets = [m.group(1) for m in snippet_re.finditer(raw)]
    sn_index = 0
    for m in _A_TAG_RE.finditer(raw):
        tag_open = m.group(0)[: m.group(0).find(">") + 1]
        classes = _CLASS_RE.search(tag_open)
        if not classes or anchor_class not in classes.group(1):
            continue
        href = _HREF_RE.search(tag_open)
        if not href:
            continue
        url = _decode_ddg_href(href.group(1))
        if not url.startswith("http"):
            continue
        title = _clean_text(m.group(1))
        if not title:
            continue
        snippet = snippets[sn_index] if sn_index < len(snippets) else ""
        sn_index += 1
        out.append(_bulgu("ddg", title, url, _clean_text(snippet)))
        if len(out) >= max(1, int(limit)):
            break
    return out


def search_ddg(query, limit=5):
    """DuckDuckGo araması yapar (API anahtari gerekmez).

    Once `html.duckduckgo.com` denenir; sonuc vermezse (bot koruma sayfasi
    gibi) `lite.duckduckgo.com` surumune duser. Ikisi de bos ise bos liste.
    """
    query = str(query or "").strip()
    if not query:
        return []
    for base, anchor_class, snippet_re in (
        (_DDG_URL, "result__a", _SNIPPET_RE),
        (_DDG_LITE_URL, "result-link", _SNIPPET_LITE_RE),
    ):
        url = base + "?" + urllib.parse.urlencode({"q": query})
        _throttle(url)
        try:
            status, raw, _ = _get(url)
        except urllib.error.URLError as e:
            logger.info("DDG araması başarısız (%s): %s", base, getattr(e, "reason", e))
            continue
        except Exception as e:
            logger.info("DDG araması hatası (%s): %s", base, type(e).__name__)
            continue
        if not (200 <= status < 300):
            logger.info("DDG HTTP %s (%s)", status, base)
            continue
        found = _parse_ddg_page(raw, limit=limit, anchor_class=anchor_class, snippet_re=snippet_re)
        if found:
            return found
    return []


# ---------------------------------------------------------------------------
# Bing (son care web aramasi — DDG hic sonuc vermezse)
# ---------------------------------------------------------------------------

def _decode_bing_href(href):
    """Bing'in /ck/a?...&u=a1<base64> yonlendirmesini gercek URL'ye acar."""
    href = html.unescape(href or "")
    try:
        parsed = urllib.parse.urlparse(href)
        if "bing.com" in parsed.netloc and parsed.path.startswith("/ck/"):
            qs = urllib.parse.parse_qs(parsed.query)
            target = (qs.get("u") or [""])[0]
            if target.startswith("a1"):
                b64 = target[2:]
                b64 += "=" * (-len(b64) % 4)
                decoded = base64.urlsafe_b64decode(b64).decode("utf-8", "replace")
                if decoded.startswith("http"):
                    return decoded
    except Exception:
        pass
    return href


def _parse_bing(raw, limit=5):
    """Bing arama sonuclarini bulgulara cevirir (bozuksa bos liste)."""
    out = []
    if not raw:
        return out
    for block in _BING_BLOCK_RE.finditer(raw):
        chunk = block.group(0)
        anchor = _BING_ANCHOR_RE.search(chunk)
        if not anchor:
            continue
        url = _decode_bing_href(anchor.group(1))
        if not url.startswith("http"):
            continue
        title = _clean_text(anchor.group(2))
        if not title:
            continue
        sn = _BING_SNIPPET_RE.search(chunk)
        out.append(_bulgu("bing", title, url, _clean_text(sn.group(1)) if sn else ""))
        if len(out) >= max(1, int(limit)):
            break
    return out


def search_bing(query, limit=5):
    """Bing araması yapar (API anahtari gerekmez; son care kaynak)."""
    query = str(query or "").strip()
    if not query:
        return []
    url = "https://www.bing.com/search?" + urllib.parse.urlencode({"q": query})
    _throttle(url)
    try:
        status, raw, _ = _get(url)
    except urllib.error.URLError as e:
        logger.info("Bing araması başarısız: %s", getattr(e, "reason", e))
        return []
    except Exception as e:
        logger.info("Bing araması hatası: %s", type(e).__name__)
        return []
    if not (200 <= status < 300):
        logger.info("Bing HTTP %s döndü", status)
        return []
    return _parse_bing(raw, limit=limit)


def search(query, kaynak="ddg", limit=5, sub=None):
    """Tekil arama gecidi: `kaynak` = "ddg" | "reddit" | "bing"."""
    kaynak = str(kaynak).lower()
    if kaynak == "reddit":
        return search_reddit(query, sub=sub, limit=limit)
    if kaynak == "bing":
        return search_bing(query, limit=limit)
    return search_ddg(query, limit=limit)


# ---------------------------------------------------------------------------
# Sayfa cekme
# ---------------------------------------------------------------------------

def fetch_page(url, max_chars=_PAGE_MAX_CHARS):
    """Sayfadan duz metin cikarir. Hata durumunda "" (asla istisna atmaz)."""
    url = str(url or "").strip()
    if not url.startswith("http"):
        return ""
    _throttle(url)
    try:
        status, raw, _ = _get(url)
    except urllib.error.URLError as e:
        logger.info("Sayfa çekilemedi %s: %s", url, getattr(e, "reason", e))
        return ""
    except Exception as e:
        logger.info("Sayfa çekme hatası %s: %s", url, type(e).__name__)
        return ""
    if not (200 <= status < 300):
        logger.info("Sayfa HTTP %s: %s", status, url)
        return ""
    text = _clean_text(raw)
    if max_chars and len(text) > max_chars:
        text = text[: max_chars - 3].rstrip() + "..."
    return text


# ---------------------------------------------------------------------------
# Kaynak kaydi (sources.json)
# ---------------------------------------------------------------------------

def kaynaklari_kaydet(proje_klasoru, bulgular):
    """Bulgulari `<proje>/kaynaklar/sources.json` dosyasina yazar.

    Var olan kayitlar korunur; ayni URL'li bulgu guncellenir (dedupe).
    Yol doner; hata durumunda None (asla istisna atmaz).
    """
    try:
        klasor = os.path.join(str(proje_klasoru), "kaynaklar")
        os.makedirs(klasor, exist_ok=True)
        path = os.path.join(klasor, "sources.json")
        mevcut = []
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    mevcut = json.load(f) or []
                if not isinstance(mevcut, list):
                    mevcut = []
            except Exception:
                mevcut = []
        index = {b.get("url"): b for b in mevcut if isinstance(b, dict)}
        for b in bulgular or []:
            if not isinstance(b, dict) or not b.get("url"):
                continue
            index[b["url"]] = b
        with open(path, "w", encoding="utf-8") as f:
            json.dump(list(index.values()), f, ensure_ascii=False, indent=2)
        return path
    except Exception as e:
        logger.warning("sources.json yazılamadı: %s", e)
        return None


def kaynaklari_yukle(proje_klasoru):
    """`<proje>/kaynaklar/sources.json` kayitlarini okur (yoksa bos liste)."""
    path = os.path.join(str(proje_klasoru), "kaynaklar", "sources.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Birlesik arastirma (Faz 3 asamalari icin kolaylik)
# ---------------------------------------------------------------------------

def arastir(konu, subreddits=None, limit=3):
    """Konuyla ilgili reddit + DDG taramasi yapip teklesmis bulgu listesi doner.

    - `subreddits`: reddit alt'larinin listesi (varsayilan: genel arama).
    - URL bazinda dedupe yapilir; sirada bulgu kaynagi onceligi korunur.
    - Herhangi bir kaynakta hata olsa bile digerleri devam eder (zarif bozulma).
    """
    bulgular = []
    kelimeler = [k for k in re.split(r"[,;]+", str(konu or "")) if k.strip()]
    if not kelimeler:
        return []

    for sub in (subreddits or [None]):
        for kelime in kelimeler[:2]:
            bulgular.extend(search_reddit(kelime.strip(), sub=sub, limit=limit))
    for kelime in kelimeler[:2]:
        bulgular.extend(search_ddg(kelime.strip(), limit=limit))

    tek = {}
    for b in bulgular:
        url = (b or {}).get("url")
        if url and url not in tek:
            tek[url] = b

    # Son care: hic sonuc yoksa Bing (zarif bozulma zincirinin son halkasi).
    if not tek:
        for kelime in kelimeler[:2]:
            for b in search_bing(kelime.strip(), limit=limit):
                if b.get("url") and b["url"] not in tek:
                    tek[b["url"]] = b
    return list(tek.values())


# ---------------------------------------------------------------------------
# Offline self-test (ag'a HIC gitmez): python -m backend.evil.evil_research
# ---------------------------------------------------------------------------


def _self_test():
    import shutil
    import tempfile

    failures = 0
    tmp = tempfile.mkdtemp(prefix="evil_research_test_")
    orig_get = globals()["_get"]
    orig_interval = evil_config.get_evil_research_min_interval_sn

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print(f"[evil_research] FAIL: {label}")

    reddit_json = json.dumps(
        {
            "data": {
                "children": [
                    {
                        "data": {
                            "title": "I wish there was a tool for invoice reminders",
                            "selftext": "Every month I forget <b>invoices</b>. This is so frustrating.",
                            "permalink": "/r/smallbusiness/comments/abc123/wish_tool/",
                            "created_utc": 1761600000,
                            "subreddit": "smallbusiness",
                            "score": 120,
                            "num_comments": 14,
                        }
                    },
                    {
                        "data": {
                            "title": "Is there an app that tracks subscriptions?",
                            "selftext": "",
                            "permalink": "/r/productivity/comments/xyz/subs/",
                            "created_utc": 1761700000,
                            "subreddit": "productivity",
                            "score": 45,
                            "num_comments": 3,
                        }
                    },
                ]
            }
        }
    )

    ddg_html = """
    <html><body>
    <div class="result">
      <a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fbest-invoice-tools&amp;rut=x">Best <b>invoice</b> tools</a>
      <a class="result__snippet" href="#">A <b>roundup</b> of invoice reminder tools.</a>
    </div>
    <div class="result">
      <a rel="nofollow" class="result__a" href="https://blog.example.org/subscription-trackers">Subscription trackers compared</a>
      <a class="result__snippet" href="#">We compared 9 subscription trackers.</a>
    </div>
    </body></html>
    """

    # DDG lite surumu: TEK tirnakli class + href sira farki (canli gozlem).
    ddg_lite_html = """
    <html><body><table>
    <tr><td>1.&nbsp;</td><td>
      <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Finvoiceremind.org%2F&amp;rut=x" class='result-link'>Invoice Reminder &#8211; Get paid</a>
    </td></tr>
    <tr><td></td><td class='result-snippet'>Create and send <b>friendly</b> reminders.</td></tr>
    </table></body></html>
    """

    # Bing: ck/a yonlendirmeli URL (base64 sarmali) — canli gozlem.
    _bing_target = "https://tools.example.net/invoice-reminder"
    _bing_u = "a1" + base64.urlsafe_b64encode(_bing_target.encode("utf-8")).decode("ascii").rstrip("=")
    bing_html = """
    <html><body><ol>
    <li class="b_algo"><h2><a href="https://www.bing.com/ck/a?&&p=xx&u=%s">Invoice Reminder Tool</a></h2>
    <p>Automated <b>invoice</b> reminders for small teams.</p></li>
    <li class="b_algo"><h2><a href="https://plain.example.com/direct">Direct link result</a></h2>
    <p>Another snippet here.</p></li>
    </ol></body></html>
    """ % _bing_u

    page_html = "<html><head><style>.x{color:red}</style><script>alert(1)</script></head><body><h1>Invoice Tools</h1><p>Track &amp; remind. " + ("word " * 4000) + "</p></body></html>"

    def _fake_get(url, timeout=None):
        if "hatali" in url:
            return 404, "not found", {}
        if "reddit.com" in url:
            return 200, reddit_json, {}
        if "html.duckduckgo.com" in url:
            return 200, ddg_html, {}
        if "lite.duckduckgo.com" in url:
            return 200, ddg_lite_html, {}
        if "bing.com" in url:
            return 200, bing_html, {}
        if "example.com/page" in url:
            return 200, page_html, {}
        raise urllib.error.URLError("no route to host")

    try:
        evil_config.get_evil_research_min_interval_sn = lambda: 0
        globals()["_get"] = _fake_get

        # 1) Reddit JSON -> bulgu listesi dogru ayristiriliyor.
        rs = search_reddit("invoice reminders", sub="smallbusiness", limit=5)
        check("reddit sonuc sayisi", len(rs) == 2)
        if rs:
            check("reddit url permalink", rs[0]["url"] == "https://www.reddit.com/r/smallbusiness/comments/abc123/wish_tool/")
            check("reddit ozet metin temiz", "<b>" not in rs[0]["ozet"] and "frustrating" in rs[0]["ozet"])
            check("reddit dogrulama etiketi", rs[0]["dogrulama"] == DOGRULANDI)
            check("reddit ek alanlari", rs[0]["ek"].get("subreddit") == "smallbusiness" and rs[0]["ek"].get("puan") == 120)

        # 2) DDG HTML -> baslik + cozulmus URL + ozet.
        ds = search_ddg("invoice tools", limit=5)
        check("ddg sonuc sayisi", len(ds) == 2)
        if len(ds) == 2:
            check("ddg uddg cozumu", ds[0]["url"] == "https://example.com/best-invoice-tools")
            check("ddg baslik temiz", ds[0]["baslik"] == "Best invoice tools")
            check("ddg ozet temiz", "roundup" in ds[0]["ozet"])
            check("ddg ikinci url", ds[1]["url"] == "https://blog.example.org/subscription-trackers")

        # 3) fetch_page: etiket temizleme + uzunluk kesme.
        text = fetch_page("https://example.com/page", max_chars=8000)
        check("fetch_page temiz metin", text.startswith("Invoice Tools") and "<" not in text and "alert" not in text)
        check("fetch_page uzunluk kesildi", len(text) <= 8000 and text.endswith("..."))
        check("fetch_page hata -> bos", fetch_page("https://hatali.example.com/page") == "")
        check("fetch_page gecersiz url -> bos", fetch_page("ftp://x") == "")

        # 4) sources.json yaz/oku turu + dogrulama etiketi korunuyor.
        varsayim = _bulgu("model", "Varsayim: kucuk isletmeler bunu istiyor", "https://varsayim.example/x", "model cikarimi", dogrulama=VARSAYIM)
        path = kaynaklari_kaydet(tmp, rs + [varsayim])
        check("sources.json yazildi", path and os.path.exists(path))
        geri = kaynaklari_yukle(tmp)
        check("sources.json okundu", len(geri) == len(rs) + 1)
        etiketler = {b.get("dogrulama") for b in geri}
        check("dogrulama etiketleri korunuyor", DOGRULANDI in etiketler and VARSAYIM in etiketler)

        # 4b) Ayni URL tekrar yazilinca dedupe (kayit sayisi artmaz).
        kaynaklari_kaydet(tmp, rs)
        geri = kaynaklari_yukle(tmp)
        check("kaynak dedupe", len(geri) == len(rs) + 1)

        # 5) Ag hatasi -> bos liste, istisna yok.
        def _boom(url, timeout=None):
            raise urllib.error.URLError("no route to host")

        globals()["_get"] = _boom
        check("ag hatasi reddit -> bos", search_reddit("x") == [])
        check("ag hatasi ddg -> bos", search_ddg("x") == [])
        check("ag hatasi arastir -> bos", arastir("x y") == [])

        # 6) arastir(): birlesim + URL dedupe.
        globals()["_get"] = _fake_get
        all_found = arastir("invoice reminders; subscription trackers", subreddits=["smallbusiness", "productivity"], limit=3)
        urls = [b["url"] for b in all_found]
        check("arastir tekil url", len(urls) == len(set(urls)) and len(urls) > 0)

        # 7) Bos/eksik girisler guvenli.
        check("bos sorgu", search_ddg("") == [] and search_reddit("") == [])
        check("kaynaklari_kaydet bos bulgu", kaynaklari_kaydet(tmp, []) is not None)

        # 8) DDG lite parse (TEK tirnakli class) + html->lite fallback.
        def _html_challenge(url, timeout=None):
            if "html.duckduckgo.com" in url:
                return 202, "<html><body>anomaly challenge</body></html>", {}
            if "lite.duckduckgo.com" in url:
                return 200, ddg_lite_html, {}
            raise urllib.error.URLError("no route to host")

        globals()["_get"] = _html_challenge
        ds = search_ddg("invoice", limit=5)
        check("ddg html->lite fallback", len(ds) == 1)
        if ds:
            check("lite uddg cozumu", ds[0]["url"] == "https://invoiceremind.org/")
            check("lite baslik temiz", "Invoice Reminder" in ds[0]["baslik"] and "Get paid" in ds[0]["baslik"])
            check("lite ozet temiz", "friendly" in ds[0]["ozet"] and "<b>" not in ds[0]["ozet"])

        # 9) Bing parse + ck/a base64 URL cozumu.
        globals()["_get"] = _fake_get
        bs = search_bing("invoice reminder", limit=5)
        check("bing sonuc sayisi", len(bs) == 2)
        if len(bs) == 2:
            check("bing ck/a cozumu", bs[0]["url"] == _bing_target)
            check("bing baslik/ozet", bs[0]["baslik"] == "Invoice Reminder Tool" and "reminders" in bs[0]["ozet"])
            check("bing dogrudan url", bs[1]["url"] == "https://plain.example.com/direct")

        # 10) arastir() son care: reddit+ddg bos -> bing fallback.
        def _bing_only(url, timeout=None):
            if "bing.com" in url:
                return 200, bing_html, {}
            raise urllib.error.URLError("no route to host")

        globals()["_get"] = _bing_only
        af = arastir("invoice reminders", limit=3)
        check("arastir bing fallback", len(af) >= 1 and af[0]["url"] == _bing_target)
    finally:
        globals()["_get"] = orig_get
        evil_config.get_evil_research_min_interval_sn = orig_interval
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        raise SystemExit("evil_research self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] evil_research self-test gecti.")


if __name__ == "__main__":
    _self_test()
