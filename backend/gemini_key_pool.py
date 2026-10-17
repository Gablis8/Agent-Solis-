"""Gemini API anahtar havuzu (round-robin + cooldown).

Faz 1 (kota gecisi): anahtarlar arasinda OTOMATIK GECIS icin gerekli durumu tutar.

Kurallar:
  - Anahtar 429 / quota yerse mark_rate_limited() ile UYARLANABILIR cooldown yer:
    60 -> 120 -> 240 -> 480 -> maks 600 sn (strikes sayaci ile).
  - Anahtar gecersizse (API_KEY_INVALID / 401 / 403) mark_invalid() ile devre
    disi kalir (12 saat "cooldown" gorunur ama has_valid_key() False doner ve
    cagiran SONSUZ BEKLEMEZ — gecersiz anahtar kota degildir).
  - get_next_key() cooldown'daki ve gecersiz anahtarlari atlar; TUMU beklemedeyse
    None dondurur (cagiran kota donene dek bekler - sonsuz bekleme Faz1 cekirdegi).
  - Anahtar SIRASI config sirasidir ve SABITTIR (gecersiz olanlar da listede
    kalir) — boylece 1-based siralar izleme/trace metinlerinde kaymaz.
  - mark_ok() o anahtarin cooldown + strikes durumunu sifirlar.

Tum durum bellek icindedir (sifirlanmasi = anahtarlarin yeniden denenmesi);
kota bilgisi diske yazilmaz.
"""

import logging
import threading
import time

from backend import config_manager

logger = logging.getLogger(__name__)

# Kota (rate limit / quota) icin uyarlabilir cooldown zinciri.
_COOLDOWN_BASE = 60      # ilk kota: 60 sn
_COOLDOWN_MAX = 600      # azami cooldown: 600 sn (10 dk)
# Gecersiz anahtar: kota ile carpismasin diye uzun devre disi birakma.
_INVALID_COOLDOWN = 12 * 3600  # 12 saat

_MIN_COOLDOWN = 15


def mask_key(key):
    """Log/UI icin anahtari maskeler (asla tam metin dondurulmez)."""
    sk = str(key or "").strip()
    if not sk:
        return ""
    if len(sk) <= 8:
        return "*" * len(sk)
    return sk[:4] + "..." + sk[-4:]


class GeminiKeyPool:
    """Round-robin anahtar secici; kota/gecersizlik cooldown'uyla."""

    def __init__(self):
        self._index = 0
        self._cooldown_until = {}
        self._strikes = {}
        self._invalid = set()
        self._lock = threading.Lock()

    # ---- kaynak ----

    def _keys(self):
        """(kilit ALTINDA cagrilir) config'deki TUM anahtarlar, SABIT sirada."""
        keys = config_manager.get_gemini_api_keys()
        res = []
        for k in keys or []:
            sk = str(k or "").strip()
            if sk:
                res.append(sk)
        return res

    def keys_count(self):
        """Yapilandirilmis toplam anahtar sayisi (izleme metni icin)."""
        with self._lock:
            return len(self._keys())

    def has_valid_key(self):
        """En az bir GECERLI (invalid olmayan) anahtar var mi?

        False ise beklemenin anlami yoktur: tum anahtarlar yanlistir.
        """
        with self._lock:
            keys = self._keys()
            if keys:
                return any(k not in self._invalid for k in keys)
            s = str(config_manager.get_gemini_api_key() or "").strip()
            return bool(s) and s not in self._invalid

    def configured(self):
        """Kullanilabilir (gecerli) en az bir Gemini anahtari var mi?"""
        return self.has_valid_key()

    # ---- secim ----

    def get_next_key(self):
        """Sırada olan VE su an denenebilir anahtari verir; yoksa None.

        None donduruldugunde cagiran, next_available_in() sureyi bekleyip
        tekrar denemelidir (tum anahtarlar kotada demektir).
        """
        with self._lock:
            keys = self._keys()
            if not keys:
                # Tek anahtar (eski) yolu: gecersiz/cooldown'da olmamali.
                s = str(config_manager.get_gemini_api_key() or "").strip()
                if not s or s in self._invalid:
                    return None
                until = self._cooldown_until.get(s)
                if until and until > time.time():
                    return None
                return s
            now = time.time()
            for _ in range(len(keys)):
                k = keys[self._index % len(keys)]
                self._index = (self._index + 1) % len(keys)
                if k in self._invalid:
                    continue
                until = self._cooldown_until.get(k)
                if until and until > now:
                    continue
                return k
            return None

    def position_of(self, key):
        """Anahtarin SABIT listedeki 1-based sirasi (trace/izleme icin)."""
        sk = str(key or "").strip()
        with self._lock:
            keys = self._keys()
        try:
            return keys.index(sk) + 1
        except ValueError:
            return 0

    def all_keys_cooling(self):
        """Su an hicbir GECERLI anahtar denenebilir durumda degil mi?"""
        with self._lock:
            keys = self._keys()
            if not keys:
                return False
            now = time.time()
            for k in keys:
                if k in self._invalid:
                    continue
                if (self._cooldown_until.get(k) or 0) <= now:
                    return False
            return True

    def next_available_in(self):
        """En erken serbest olacak GECERLI anahtara kalan sure (sn). 0 = hemen var."""
        with self._lock:
            now = time.time()
            pending = [
                self._cooldown_until[k] - now
                for k in self._keys()
                if k not in self._invalid
                and (self._cooldown_until.get(k) or 0) > now
            ]
        if not pending:
            return 0.0
        return max(1.0, min(pending))

    # ---- durum guncelleme ----

    def cooldown_for(self, key):
        """Bir sonraki kota icin uyarlabilir cooldown suresi (sn) — strikes ARTIRMADAN."""
        with self._lock:
            strikes = int(self._strikes.get(key, 0)) + 1
            return min(_COOLDOWN_BASE * (2 ** (strikes - 1)), _COOLDOWN_MAX)

    def mark_rate_limited(self, key, seconds=None):
        """Anahtar kotaya/takildi: cooldown uygula (strikes artar)."""
        if not key:
            return
        sk = str(key).strip()
        if not sk:
            return
        with self._lock:
            # Her kotada strikes artar; cooldown yoksa uyarlabilir zincirden verilir.
            self._strikes[sk] = int(self._strikes.get(sk, 0)) + 1
            if seconds is None:
                seconds = min(
                    _COOLDOWN_BASE * (2 ** (self._strikes[sk] - 1)), _COOLDOWN_MAX
                )
            self._cooldown_until[sk] = time.time() + max(_MIN_COOLDOWN, int(seconds))

    def mark_invalid(self, key):
        """Anahtar gecersiz (API_KEY_INVALID / 401 / 403): devre disi birak."""
        if not key:
            return
        sk = str(key).strip()
        if not sk:
            return
        with self._lock:
            self._invalid.add(sk)
            self._cooldown_until[sk] = time.time() + _INVALID_COOLDOWN
        logger.warning("Gemini key marked invalid: %s", mask_key(sk))

    def mark_ok(self, key):
        """Basarili cagri: cooldown + strikes temizle."""
        if not key:
            return
        sk = str(key).strip()
        if not sk:
            return
        with self._lock:
            self._cooldown_until.pop(sk, None)
            self._strikes.pop(sk, None)

    def clear_cooldown(self):
        with self._lock:
            self._cooldown_until.clear()
            self._strikes.clear()
            self._invalid.clear()

    # ---- izleme (Faz 2 UI/trace tarafinda kullanilacak) ----

    def snapshot(self):
        """[{"index", "masked", "cooling", "seconds_left", "strikes", "invalid"}]"""
        with self._lock:
            keys = self._keys()
            now = time.time()
            out = []
            for i, k in enumerate(keys, 1):
                until = self._cooldown_until.get(k, 0)
                left = max(0, int(until - now)) if until > now else 0
                out.append(
                    {
                        "index": i,
                        "masked": mask_key(k),
                        "cooling": left > 0,
                        "seconds_left": left,
                        "strikes": int(self._strikes.get(k, 0)),
                        "invalid": k in self._invalid,
                    }
                )
            return out


_pool = GeminiKeyPool()


def get_pool():
    return _pool


# ---------------------------------------------------------------------------
# Offline test (API anahtari gerekmez)
# ---------------------------------------------------------------------------

def _self_test():
    p = GeminiKeyPool()

    # 1) Uyarlabilir cooldown zinciri: 60 -> 120 -> 240 -> 480 -> 600 (kapak)
    k = "AIzaFAKEKEY000000000001"
    seq = []
    for _ in range(5):
        # strikes'i kendimiz artirmak icin seconds=None birakilir
        p.mark_rate_limited(k)
        with p._lock:
            seq.append(int(p._cooldown_until[k] - time.time()))
    # ilk deger 60 (+1 sn yuvarlama payi), sonrakiler katlanir, 600'de durur
    assert 59 <= seq[0] <= 61, seq
    assert 119 <= seq[1] <= 121, seq
    assert 239 <= seq[2] <= 241, seq
    assert 479 <= seq[3] <= 481, seq
    assert 599 <= seq[4] <= 601, seq

    # 2) mark_ok sifirlar
    p.mark_ok(k)
    with p._lock:
        assert k not in p._cooldown_until
        assert k not in p._strikes
    assert p.next_available_in() == 0.0

    # 3) sabit sureli cooldown (retry-after benzeri) strikes artirir
    p.mark_rate_limited(k, seconds=90)
    with p._lock:
        left = p._cooldown_until[k] - time.time()
    assert 85 <= left <= 91, left
    p.mark_ok(k)

    # 4) mask_key hic tam anahtar dondurmez
    m = mask_key("AIzaSyABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890")
    assert m != "AIzaSyABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890" and "..." in m

    # ---- config'i GECICI sahte anahtarlarla calistir (gercek config'e dokunulmaz) ----
    orig_keys = config_manager.get_gemini_api_keys
    orig_one = config_manager.get_gemini_api_key

    def fake_keys():
        return ["AIzaKEY1", "AIzaKEY2", "AIzaKEY3"]

    try:
        config_manager.get_gemini_api_keys = fake_keys
        config_manager.get_gemini_api_key = lambda: "AIzaKEY1"

        # 5) round-robin + tumu kotada -> all_keys_cooling / get_next_key None
        p2 = GeminiKeyPool()
        assert p2.keys_count() == 3
        assert p2.position_of("AIzaKEY2") == 2
        first = p2.get_next_key()
        assert first in ("AIzaKEY1", "AIzaKEY2", "AIzaKEY3")
        for kk in ("AIzaKEY1", "AIzaKEY2", "AIzaKEY3"):
            p2.mark_rate_limited(kk, seconds=60)
        assert p2.all_keys_cooling() is True
        assert p2.get_next_key() is None
        assert p2.next_available_in() > 0
        p2.clear_cooldown()
        assert p2.get_next_key() is not None

        # 6) gecersiz anahtar listede KALIR (sira kaymaz) ama SECILMEZ
        p5 = GeminiKeyPool()
        p5.mark_invalid("AIzaKEY1")
        assert p5.keys_count() == 3                # uzunluk/sira korunur
        assert p5.position_of("AIzaKEY2") == 2     # sira kaymadi
        assert p5.has_valid_key() is True
        seen = {p5.get_next_key() for _ in range(6)}
        assert seen == {"AIzaKEY2", "AIzaKEY3"}, seen

        # 7) TUM anahtarlar gecersiz -> has_valid_key False (sonsuz bekleme yok)
        p6 = GeminiKeyPool()
        for kk in ("AIzaKEY1", "AIzaKEY2", "AIzaKEY3"):
            p6.mark_invalid(kk)
        assert p6.has_valid_key() is False
        assert p6.configured() is False
        assert p6.get_next_key() is None
        assert p6.next_available_in() == 0.0       # gecersizler icin beklenmez

        # 8) tek anahtar yolu (eski config): gecersizse secilmez
        p7 = GeminiKeyPool()
        config_manager.get_gemini_api_keys = lambda: []
        config_manager.get_gemini_api_key = lambda: "AIzaONLY"
        assert p7.get_next_key() == "AIzaONLY"
        assert p7.has_valid_key() is True
        p7.mark_invalid("AIzaONLY")
        assert p7.get_next_key() is None
        assert p7.has_valid_key() is False
        p7.clear_cooldown()
        assert p7.get_next_key() == "AIzaONLY"
    finally:
        config_manager.get_gemini_api_keys = orig_keys
        config_manager.get_gemini_api_key = orig_one

    # 9) snapshot ileride UI icin tutarli donuyor
    snap = GeminiKeyPool().snapshot()
    assert isinstance(snap, list)
    for row in snap:
        assert set(row) == {"index", "masked", "cooling", "seconds_left", "strikes", "invalid"}

    print("[OK] gemini_key_pool self-test gecti.")


if __name__ == "__main__":
    _self_test()
