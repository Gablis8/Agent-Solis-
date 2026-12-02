# -*- coding: utf-8 -*-
"""İmaj Analizi — analiz köprüsü (cmd terminali, id=2).

Bu modül, "imaj analizi" penceresindeki cmd'ye ajanı çağıran detaylı promptu
yazar (+Enter) ve ajanın bitiş işaretini (`AGENT_TASK_DONE`) dinleyip çıktıyı
yakalar. Mevcut `backend.bridge_listener.OpenCodeBridge`'i İKİNCİ bir terminale
(id=2) bağlayan ince bir sarmalayıcıdır; echo-sleeve koruması, idle-kapısı,
marker doğrulama ve timeout zaten o köprüden gelir.

Qt'ye bağımlı DEĞİLDİR; `terminal` yerine bir `writer` callable'ı verilerek
offline test edilebilir (bkz. _self_test). `winpty`/`terminal_manager` import
edilmez (bridge_listener felsefesiyle aynı).

Offline self-test: python -m backend.imaj.imaj_kopru
"""

from backend.bridge_listener import OpenCodeBridge
from backend.prompt_detector import AGENT_TASK_MARKER, build_output_contract

# backend/terminal_manager.py'deki TERM_ANALIZ (2) ile aynı değer; winpty
# bağımlılığını bu modüle çekmemek için yerel tutulur (bridge_listener'ın
# TERM_OPENCODE_ID kalıbıyla aynı yaklaşım).
TERM_ANALIZ_ID = 2

# Analiz görevinin sonuç işaretinin beklenme azami süresi (sn). Ajan frontend'i
# okuyup anlattığı için kodlama görevinden daha kısa bir süre yeterlidir.
ANALIZ_RESULT_TIMEOUT = 600.0


def analiz_prompu(project_name="", project_folder=""):
    """Ajana gönderilen detaylı "frontend/UI'yi oku ve anlat" promptu (kontratsız).

    `project_name` / `project_folder` verilirse bağlam olarak eklenir (opsiyonel).
    Bu prompt, ajanın buton renkleri, arka plan renkleri, tipografi, düzen ve
    genel tasarımı TEKNİK olarak anlamasını sağlar; çıktı `imaj_scorer`'a beslenir.
    """
    baslik_parcalari = []
    if (project_name or "").strip():
        baslik_parcalari.append("Proje adı: %s" % project_name.strip())
    if (project_folder or "").strip():
        baslik_parcalari.append("Proje klasörü: %s" % project_folder.strip())
    baslik = ("\n".join(baslik_parcalari) + "\n\n") if baslik_parcalari else ""

    return (
        "Sen bu projenin FRONTEND/UI yapısını analiz eden bir ajanısın.\n\n"
        "%s"
        "GÖREV: Şu an bulunduğun proje klasörünü (ve alt klasörlerini) baştan sona "
        "İNCELE. Frontend/UI tarafını oluşturan dosyaları aç: HTML, CSS ve UI'yi "
        "etkileyen JS dosyaları. Tasarımın nasıl kurulduğunu TAM OLARAK anla.\n\n"
        "Aşağıdakileri TEKNİK ve DETAYLI biçimde, madde işaretleriyle anlat:\n"
        "- RENK PALETİ: arka plan renkleri, buton renkleri, vurgu/vurgulanan renkler, "
        "metin renkleri (mümkünse HEX/RGB değerleriyle), kontrast ve ton ilişkileri.\n"
        "- TİPOGRAFİ: font aileleri, boyutlar, kalınlıklar, başlık/gövde hiyerarşisi.\n"
        "- DÜZEN (layout): ızgara/sütun yapısı, boşluklar, hizalama, responsive davranış.\n"
        "- BİLEŞENLER: butonlar, kartlar, formlar, menüler, modallar — görünümleri, "
        "boyutları ve durumları (hover/focus gibi).\n"
        "- GENEL ESTETİK: modernlik hissi, tutarlılık, gölge/kenarlık/efekt kullanımı, "
        "boşluk (whitespace) kullanımı.\n\n"
        "KURALLAR:\n"
        "- Kod yazma, dosya değiştirme; yalnızca gözlemlerini ve teknik tasvirini anlat.\n"
        "- Çıktın, daha sonra bir 'imaj puanlama' sistemine beslenecek; bu yüzden DÜZ "
        "METİN ve olabildiğince somut ol (renkleri/değerleri adlandır).\n"
        "- Anlatımını bitirdiğinde, son mesajının en son satırına kelimesi kelimesine "
        "şu işareti ekle: %s" % (baslik, AGENT_TASK_MARKER)
    )


def kontratli_prompt(prompt):
    """Prompt'a output-contract ekler (marker + bitiş talimatı)."""
    return build_output_contract(prompt, AGENT_TASK_MARKER)


class ImajKopru:
    """Analiz cmd'sine prompt yazan + sonuç dinleyen köprü.

    Kullanım (worker thread içinde):
        kopru = ImajKopru(terminal=analiz_terminal_yoneticisi)
        # terminal verisi geldikçe:
        kopru.feed_incoming(term_id, text)
        # analizi başlat (bloklar; marker ya da timeout):
        sonuc = kopru.calistir(project_name="Projem")
    """

    def __init__(
        self,
        terminal=None,
        writer=None,
        term_id=TERM_ANALIZ_ID,
        result_timeout=ANALIZ_RESULT_TIMEOUT,
    ):
        self.term_id = term_id
        self._busy = False
        self._bridge = OpenCodeBridge(
            term_id=term_id,
            terminal=terminal,
            writer=writer,
            result_marker=AGENT_TASK_MARKER,
            result_timeout=result_timeout,
        )

    # -- terminal veri besleme + gözlem (Faz 3 desktop katmanı çağırır) --

    def feed_incoming(self, term_id, text):
        """Analiz terminalinden gelen ham veriyi köprüye besler."""
        self._bridge.feed_incoming(term_id, text)

    def seconds_since_last_data(self):
        return self._bridge.seconds_since_last_data()

    def wait_until_idle(self, timeout=None, quiet=None):
        return self._bridge.wait_until_idle(timeout=timeout, quiet=quiet)

    # -- akış --

    def baslat(self, project_name="", project_folder="", prompt=None):
        """Analiz promptunu yazar (+Enter) ve sonucu bekler.

        Returns:
            bridge_listener.ExecutionSnapshot (output, marker_seen, timed_out).

        Raises:
            RuntimeError: köprü zaten meşgulse.
        """
        if self._busy:
            raise RuntimeError("Analiz köprüsü zaten meşgul.")
        self._busy = True
        try:
            p = prompt or analiz_prompu(project_name, project_folder)
            # İdle-kapısı: OpenCode hâlâ veri üretiyorsa (önceki görev/redraw/spinner)
            # boşta duruma geçmesini bekle; aşılırsa yine de gönder (kilitlenme yok —
            # ana akıştaki `_run_agent_forward` ile aynı davranış).
            try:
                self.wait_until_idle()
            except Exception:  # noqa: BLE001
                pass
            self._bridge.send(kontratli_prompt(p), capture=True)
            return self._bridge.await_result()
        finally:
            self._busy = False

    def calistir(self, project_name="", project_folder="", prompt=None):
        """`baslat` sonucunu normalize bir sözlüğe çevirir (bridge katmanı için)."""
        snap = self.baslat(project_name, project_folder, prompt)
        return {
            "success": True,
            "output": snap.output,
            "marker_seen": bool(snap.marker_seen),
            "timed_out": bool(snap.timed_out),
        }

    def stop(self):
        """Bekleyen sonucu iptal eder (pencere kapanışı / iptal)."""
        self._bridge.stop()

    def reset(self):
        """Köprü durumunu sıfırlar (yeni analiz için)."""
        self._bridge.reset()


# ---------------------------------------------------------------------------
# Offline self-test: python -m backend.imaj.imaj_kopru
# ---------------------------------------------------------------------------


def _self_test():
    import threading
    import time

    failures = 0

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print("[imaj_kopru] FAIL: %s" % label)

    # 1) Prompt üretici kontrolleri.
    p = analiz_prompu("Projem", "D:\\projeler\\projem")
    check("promptta proje adı", "Proje adı: Projem" in p)
    check("promptta klasör", "Proje klasörü: D:\\projeler\\projem" in p)
    check("promptta renk görevi", "RENK" in p and "arka plan" in p)
    check("promptta marker talimatı", AGENT_TASK_MARKER in p)
    p_bos = analiz_prompu("", "")
    check("boş bağlamda prompt çalışır", "GÖREV" in p_bos and "Proje adı:" not in p_bos)

    k = kontratli_prompt("örnek görev")
    check("kontrat marker içerir", AGENT_TASK_MARKER in k)

    # 2) Köprü uçtan uca (sahte writer: echo + UZUN ajan çıktısı + marker).
    #    Not: OpenCodeBridge echo-sleeve koruması, gerçek ajan çıktısının
    #    prompt ekosundan sonra ECHO_MARGIN'den fazla gelmesini ister; gerçek
    #    OpenCode çıktısı uzun olduğu için burada da uzun bir anlatım üretilir.
    def _uzun_anlatim():
        satir = "mavi butonlar (#2f81f7), beyaz arka plan, koyu temalı üst bar, ince gri kenarlıklar"
        return "\n".join("- %s" % satir for _ in range(60))

    def fake_writer(text):
        def emit():
            time.sleep(0.05)
            kopru.feed_incoming(2, "\x1b[?2004h" + text + "\x1b[?2004l\r\n")
            time.sleep(0.3)
            kopru.feed_incoming(2, _uzun_anlatim() + "\r\nAGENT_TASK_DONE\r\n")

        threading.Thread(target=emit, daemon=True).start()

    kopru = ImajKopru(writer=fake_writer, term_id=2, result_timeout=10.0)
    sonuc = kopru.calistir(project_name="Projem")
    check("marker görüldü", sonuc["marker_seen"] is True)
    check("timeout yok", sonuc["timed_out"] is False)
    check("çıktı yakalandı", "mavi butonlar" in sonuc["output"])

    # 3) Yanlış terminal id'si beslenirse köprü yoksayar (izolasyon).
    kopru2 = ImajKopru(writer=lambda t: None, term_id=2)
    kopru2.feed_incoming(1, "başka terminalden veri")
    check("yanlış term_id yoksayılır", kopru2.seconds_since_last_data() > 1e9)

    # 4) stop/reset patlamadan çağrılabilir.
    kopru2.stop()
    kopru2.reset()
    check("stop/reset çağrılabilir", True)

    if failures:
        raise SystemExit("imaj_kopru self-test FAIL (hata sayısı=%d)" % failures)
    print("[OK] imaj_kopru self-test geçti.")


if __name__ == "__main__":
    _self_test()
