"""memory_store.py — Agent Solis kalıcı hafızası (MEMORY FAZ 1).

Neden var:
    Bugüne kadar sohbet hafızası yalnızca RAM'deydi (chat_service, "session-only"):
    uygulama kapanınca veya proje değişince her şey siliniyordu. Bu modül hafızayı
    **proje bazlı** SQLite'a yazar; böylece:

      - Projenin AMACI ve kullanıcının İLK PROMPTLARI birebir (verbatim) saklanır
        ve asla budanmaz (`kind='intent'`, `pinned=1`).
      - Her kullanıcı mesajı / Gemini yanıtı / OpenCode adım sonucu kalıcıdır.
      - Uygulama yeniden açıldığında oturum bu hafızadan geri yüklenir.

Tasarım kararları:
    - Ek bağımlılık YOK: stdlib `sqlite3` + FTS5 (BM25) arama.
    - Tek bağlantı + `threading.RLock` (bridge worker thread'leri aynı anda erişir).
    - `journal_mode=WAL`, `foreign_keys=ON`.
    - DAYANIKLILIK: tüm genel metotlar hata yutar ve güvenli sonuç döner; veritabanı
      açılamazsa hafıza sessizce devre dışı kalır, uygulama çökmez.

FAZ 1 KAPSAMI: şema + yazma/okuma + geri yükleme.
FAZ 2 KAPSAMI (bu dosyada): anlatım bloğu `build_context_pack` (system rolünde
    Gemini'ye "proje durumu" olarak enjekte edilir), damıtma yazıcıları
    (`add_fact`/`add_decision`/`set_brief`/`replace_pending_steps`/`set_step_title`).
    (Embedding/anlamsal arama + panel MEMORY FAZ 3.)
"""

import json
import logging
import os
import re
import sqlite3
import struct
import threading
import time

from backend import config_manager

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 2

# Hafıza türleri (Faz 2/3 bunları genişletir).
KIND_INTENT = "intent"
KIND_REQUEST = "request"
KIND_REPLY = "reply"
KIND_STEP_RESULT = "step_result"
KIND_FACT = "fact"
KIND_DECISION = "decision"
KIND_SUMMARY = "summary"
KIND_PREFERENCE = "preference"

# Adım durumları.
STEP_RUNNING = "running"
STEP_DONE = "done"
STEP_FAILED = "failed"
STEP_PENDING = "pending"

_TOKEN_RE = re.compile(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü_]{3,}")


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def path_key(path):
    """Proje kimliği: normalize edilmiş (büyük/küçük harf duyarsız) tam yol."""
    try:
        return os.path.normcase(os.path.abspath(str(path or ""))).strip()
    except Exception:
        return str(path or "").strip().lower()


def _fts_query(text, max_terms=8):
    """Serbest metni güvenli FTS5 MATCH sorgusuna çevirir (özel karakter yok)."""
    terms = _TOKEN_RE.findall(text or "")
    if not terms:
        return ""
    # Tekrarları at, sırayı koru.
    seen = set()
    uniq = []
    for t in terms:
        tl = t.lower()
        if tl in seen:
            continue
        seen.add(tl)
        uniq.append(t)
    uniq = uniq[:max_terms]
    return " OR ".join('"%s"' % t for t in uniq)


def _norm(text):
    """Dedupe/karşılaştırma için metni normalleştirir."""
    return " ".join((text or "").split()).strip().lower()


def _clip(text, limit=240):
    """Uzun metni tek satıra indirip kısaltır (token tasarrufu)."""
    t = " ".join((text or "").split())
    if len(t) > limit:
        t = t[: max(0, limit - 3)].rstrip() + "..."
    return t


def _approx_tokens(text):
    """Kaba token tahmini (~4 karakter/token)."""
    return max(1, len(text or "") // 4)


# ---- vektör yardımcıları (MEMORY FAZ 3: anlamsal arama) ----


def _pack_vector(values):
    """float listesini SQLite BLOB'a (little-endian float32) çevirir."""
    if not values:
        return None
    return struct.pack("<%df" % len(values), *values)


def _unpack_vector(blob):
    """BLOB'u float listesine çevirir; bozuksa None döner."""
    if not blob:
        return None
    try:
        n = len(blob) // 4
        if n <= 0:
            return None
        return list(struct.unpack("<%df" % n, blob[: n * 4]))
    except Exception:
        return None


def _cosine(a, b):
    """İki vektörün kosinüs benzerliği ([-1, 1]); uyumsuz boyutta 0.0."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / ((na ** 0.5) * (nb ** 0.5))


class MemoryStore:
    """Proje bazlı kalıcı hafıza deposu (SQLite + FTS5)."""

    def __init__(self, db_path):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._project_ids = {}
        self.available = False

        folder = os.path.dirname(db_path)
        if folder:
            os.makedirs(folder, exist_ok=True)

        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error as e:
            logger.warning("Hafıza PRAGMA ayarları uygulanamadı: %s", e)
        self._setup_schema()
        self.available = True

    def _rollback(self):
        """Hatalı yazmadan sonra açık transaction'ı kapatır (kilit kalmasın)."""
        try:
            self._conn.rollback()
        except Exception:
            pass

    # ---- şema ----

    def _setup_schema(self):
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_version(
                    version INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS projects(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL,
                    path_key TEXT NOT NULL UNIQUE,
                    name TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    brief TEXT,
                    brief_updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS steps(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL
                        REFERENCES projects(id) ON DELETE CASCADE,
                    step_no INTEGER,
                    title TEXT,
                    prompt TEXT,
                    status TEXT,
                    result_summary TEXT,
                    started_at TEXT,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS memories(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    role TEXT,
                    content TEXT NOT NULL,
                    importance INTEGER DEFAULT 1,
                    pinned INTEGER DEFAULT 0,
                    step_no INTEGER,
                    created_at TEXT,
                    last_used_at TEXT,
                    use_count INTEGER DEFAULT 0
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    content, kind,
                    content='memories', content_rowid='id',
                    tokenize="unicode61 remove_diacritics 2"
                );

                CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                    INSERT INTO memories_fts(rowid, content, kind)
                    VALUES (new.id, new.content, new.kind);
                END;

                CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                    INSERT INTO memories_fts(memories_fts, rowid, content, kind)
                    VALUES ('delete', old.id, old.content, old.kind);
                END;

                CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                    INSERT INTO memories_fts(memories_fts, rowid, content, kind)
                    VALUES ('delete', old.id, old.content, old.kind);
                    INSERT INTO memories_fts(rowid, content, kind)
                    VALUES (new.id, new.content, new.kind);
                END;

                CREATE INDEX IF NOT EXISTS idx_memories_project_kind
                    ON memories(project_id, kind, id);
                CREATE INDEX IF NOT EXISTS idx_steps_project_status
                    ON steps(project_id, status, id);

                CREATE TABLE IF NOT EXISTS plans(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL
                        REFERENCES projects(id) ON DELETE CASCADE,
                    goal TEXT,
                    parts INTEGER NOT NULL,
                    plan_json TEXT NOT NULL,
                    current_part INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT,
                    updated_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_plans_project_status
                    ON plans(project_id, status, id);
                """
            )
            row = cur.execute("SELECT version FROM schema_version").fetchone()
            if row is None:
                cur.execute(
                    "INSERT INTO schema_version(version) VALUES (?)", (_SCHEMA_VERSION,)
                )
            self._ensure_columns(cur)
            # Sürümü güncelle (v1 DB'ler v2'ye yükseltilir; kolonlar eklendi).
            if row is not None and int(row["version"]) != _SCHEMA_VERSION:
                cur.execute(
                    "UPDATE schema_version SET version=?", (_SCHEMA_VERSION,)
                )
            self._conn.commit()

    def _ensure_columns(self, cur):
        """MEMORY FAZ 3: mevcut tablolara eksik kolonları ekler (uyumlu göç).

        `CREATE TABLE IF NOT EXISTS` var olan tabloya kolon EKLEMEZ; bu yüzden
        mevcut kolonlar kontrol edilip yalnızca eksikleri `ALTER TABLE` ile eklenir.
        (Mevcut DB'ler v1'den v2'ye bu yolla yükseltilir; veri kaybı olmaz.)
        """
        wanted = {
            "memories": [
                ("embedding", "BLOB"),
                ("vec_model", "TEXT"),
                ("vec_updated_at", "TEXT"),
            ],
        }
        for table, cols in wanted.items():
            try:
                existing = {
                    r["name"]
                    for r in cur.execute("PRAGMA table_info(%s)" % table).fetchall()
                }
            except sqlite3.Error:
                continue
            for name, decl in cols:
                if name not in existing:
                    try:
                        cur.execute(
                            "ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl)
                        )
                    except sqlite3.Error as e:
                        logger.warning("Hafıza göçü (%s.%s) atlandı: %s", table, name, e)

    # ---- proje ----

    def ensure_project(self, path):
        """Projeyi (yola göre) kaydeder ve id'sini döner. Başarısızsa None."""
        key = path_key(path)
        if not key:
            return None
        try:
            with self._lock:
                cached = self._project_ids.get(key)
                if cached is not None:
                    return cached
                row = self._conn.execute(
                    "SELECT id FROM projects WHERE path_key=?", (key,)
                ).fetchone()
                if row is not None:
                    pid = int(row["id"])
                    self._conn.execute(
                        "UPDATE projects SET updated_at=? WHERE id=?", (_now(), pid)
                    )
                    self._conn.commit()
                else:
                    abs_path = os.path.abspath(str(path))
                    name = os.path.basename(abs_path) or abs_path
                    cur = self._conn.execute(
                        "INSERT INTO projects(path, path_key, name, created_at, updated_at)"
                        " VALUES (?,?,?,?,?)",
                        (abs_path, key, name, _now(), _now()),
                    )
                    self._conn.commit()
                    pid = int(cur.lastrowid)
                self._project_ids[key] = pid
                return pid
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: proje kaydı başarısız: %s", e)
            return None

    def project_name(self, project_id):
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT name FROM projects WHERE id=?", (project_id,)
                ).fetchone()
                return row["name"] if row else ""
        except sqlite3.Error:
            return ""

    def get_project_path(self, project_id):
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT path FROM projects WHERE id=?", (project_id,)
                ).fetchone()
                return row["path"] if row else ""
        except sqlite3.Error:
            return ""

    def project_id_for(self, path):
        """Kayıtlı projenin id'si (yoksa None). Yeni kayıt OLUŞTURMAZ."""
        key = path_key(path)
        if not key:
            return None
        cached = self._project_ids.get(key)
        if cached is not None:
            return cached
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT id FROM projects WHERE path_key=?", (key,)
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        pid = int(row["id"])
        self._project_ids[key] = pid
        return pid

    # ---- yazma ----

    def add_memory(
        self,
        project_id,
        kind,
        role,
        content,
        importance=1,
        pinned=0,
        step_no=None,
    ):
        """Tek anı ekler; yeni satırın id'sini (başarısızsa None) döner."""
        text = (content or "").strip()
        if not text or project_id is None:
            return None
        try:
            with self._lock:
                cur = self._conn.execute(
                    "INSERT INTO memories(project_id, kind, role, content, importance,"
                    " pinned, step_no, created_at, use_count)"
                    " VALUES (?,?,?,?,?,?,?,?,0)",
                    (
                        project_id,
                        kind,
                        role,
                        text,
                        int(importance),
                        1 if pinned else 0,
                        step_no,
                        _now(),
                    ),
                )
                self._conn.commit()
                return int(cur.lastrowid)
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: anı yazılamadı (%s): %s", kind, e)
            return None

    def add_intent(self, project_id, text):
        """Proje amacı / ilk prompt / hedef değişimi — BİREBİR ve ASLA budanmaz."""
        return self.add_memory(
            project_id, KIND_INTENT, "user", text, importance=5, pinned=1
        )

    def add_request(self, project_id, text):
        return self.add_memory(project_id, KIND_REQUEST, "user", text, importance=1)

    def add_reply(self, project_id, text):
        return self.add_memory(project_id, KIND_REPLY, "assistant", text, importance=1)

    def add_step_result(self, project_id, text, step_no=None):
        return self.add_memory(
            project_id,
            KIND_STEP_RESULT,
            "step",
            text,
            importance=2,
            step_no=step_no,
        )

    def add_fact(self, project_id, text):
        """Damıtılmış kalıcı gerçek (Gemini notu; role='system')."""
        return self.add_memory(
            project_id, KIND_FACT, "system", text, importance=2
        )

    def add_decision(self, project_id, text):
        """Damıtılmış kalıcı karar (Gemini notu; role='system')."""
        return self.add_memory(
            project_id, KIND_DECISION, "system", text, importance=2
        )

    def add_pinned_note(self, project_id, text):
        """Kullanıcının elle pinlediği not (`hatırla:` komutu) — ASLA budanmaz."""
        return self.add_memory(
            project_id, KIND_FACT, "user", text, importance=4, pinned=1
        )

    # ---- okuma (geri yükleme) ----

    def get_intents(self, project_id, limit=10):
        """İlk/hedef-değişimi kayıtları (eskiden yeniye)."""
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT content, created_at FROM memories"
                    " WHERE project_id=? AND kind=? ORDER BY id ASC LIMIT ?",
                    (project_id, KIND_INTENT, int(limit)),
                ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error as e:
            logger.warning("Hafıza: intent okunamadı: %s", e)
            return []

    def recent_memories(self, project_id, kinds, limit=8):
        """Son N anı (eskiden yeniye sıralı)."""
        kinds = list(kinds or [])
        if not kinds:
            return []
        placeholders = ",".join("?" for _ in kinds)
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT kind, role, content, step_no, created_at FROM memories"
                    " WHERE project_id=? AND kind IN (%s)"
                    " ORDER BY id DESC LIMIT ?" % placeholders,
                    (project_id, *kinds, int(limit)),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
        except sqlite3.Error as e:
            logger.warning("Hafıza: son anılar okunamadı: %s", e)
            return []

    def get_facts_and_decisions(self, project_id, limit=12):
        """Damıtılmış gerçek + kararlar (eskiden yeniye)."""
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT kind, content, created_at FROM memories"
                    " WHERE project_id=? AND kind IN (?, ?)"
                    " ORDER BY id DESC LIMIT ?",
                    (project_id, KIND_FACT, KIND_DECISION, int(limit)),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
        except sqlite3.Error as e:
            logger.warning("Hafıza: gerçek/karar okunamadı: %s", e)
            return []

    def get_completed_steps(self, project_id, limit=8):
        """Tamamlanan adımlar (eskiden yeniye)."""
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, step_no, title, result_summary, finished_at FROM steps"
                    " WHERE project_id=? AND status=? ORDER BY id DESC LIMIT ?",
                    (project_id, STEP_DONE, int(limit)),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
        except sqlite3.Error:
            return []

    def get_latest_done_step(self, project_id):
        """En son tamamlanan adım (damıtma başlığı için)."""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT id, step_no, title FROM steps"
                    " WHERE project_id=? AND status=? ORDER BY id DESC LIMIT 1",
                    (project_id, STEP_DONE),
                ).fetchone()
                return dict(row) if row else None
        except sqlite3.Error:
            return None

    def set_step_title(self, step_id, title):
        """Tamamlanan bir adımın başlığını yazar (damıtma çıktısı)."""
        if step_id is None:
            return False
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE steps SET title=? WHERE id=?",
                    (_clip(title, 160), step_id),
                )
                self._conn.commit()
                return True
        except sqlite3.Error:
            self._rollback()
            return False

    def search(self, project_id, query, limit=5):
        """FTS5 BM25 araması (Faz 2'de bağlama enjekte edilir)."""
        match = _fts_query(query)
        if not match:
            return []
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT m.id, m.kind, m.role, m.content, m.created_at"
                    " FROM memories_fts f JOIN memories m ON m.id = f.rowid"
                    " WHERE f.memories_fts MATCH ? AND m.project_id = ?"
                    " ORDER BY bm25(f.memories_fts) LIMIT ?",
                    (match, project_id, int(limit)),
                ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error as e:
            logger.warning("Hafıza: arama başarısız (%r): %s", query, e)
            return []

    def get_brief(self, project_id):
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT brief FROM projects WHERE id=?", (project_id,)
                ).fetchone()
                return (row["brief"] or "") if row else ""
        except sqlite3.Error:
            return ""

    def set_brief(self, project_id, text):
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE projects SET brief=?, brief_updated_at=? WHERE id=?",
                    ((text or "").strip(), _now(), project_id),
                )
                self._conn.commit()
                return True
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: özet yazılamadı: %s", e)
            return False

    # ---- üretim planı (N parçalama; FAZ D) ----

    def set_plan(self, project_id, goal, parts, steps):
        """Aktif planı yazar; projedeki eski aktif planı 'done' yapar.

        `steps`: task_planner çıktısı ([{"no","title","scope","deliverable"}]).
        Tek aktif plan prensibi: aynı projede ikinci hedef gelince ilki kapanır.
        """
        try:
            parts = max(1, min(12, int(parts or 1)))
            steps = [s for s in (steps or []) if isinstance(s, dict)][:parts]
            if not steps:
                return None
            # parts asla adım sayısını aşmaz (tutarlılık garantisi)
            parts = len(steps)
            with self._lock:
                self._conn.execute(
                    "UPDATE plans SET status='done', updated_at=?"
                    " WHERE project_id=? AND status='active'",
                    (_now(), project_id),
                )
                cur = self._conn.execute(
                    "INSERT INTO plans(project_id, goal, parts, plan_json,"
                    " current_part, status, created_at, updated_at)"
                    " VALUES (?,?,?,?,1,'active',?,?)",
                    (
                        project_id,
                        (goal or "").strip(),
                        parts,
                        json.dumps(steps, ensure_ascii=False),
                        _now(),
                        _now(),
                    ),
                )
                self._conn.commit()
                return int(cur.lastrowid)
        except (sqlite3.Error, TypeError, ValueError) as e:
            self._rollback()
            logger.warning("Hafıza: plan yazılamadı: %s", e)
            return None

    def get_plan(self, project_id):
        """Aktif planı döner (steps JSON'dan liste); yoksa None."""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT id, goal, parts, plan_json, current_part, status"
                    " FROM plans WHERE project_id=? AND status='active'"
                    " ORDER BY id DESC LIMIT 1",
                    (project_id,),
                ).fetchone()
            if row is None:
                return None
            plan = dict(row)
            try:
                plan["steps"] = json.loads(plan.get("plan_json") or "[]")
            except ValueError:
                plan["steps"] = []
            return plan
        except sqlite3.Error:
            return None

    def advance_plan(self, project_id):
        """Sıradaki parçaya geçer; aktif plan yoksa None döner.

        Son parça geçildiyse plan 'done' olur ve None döner (bitti sinyali).
        """
        plan = self.get_plan(project_id)
        if not plan:
            return None
        nxt = int(plan.get("current_part") or 1) + 1
        try:
            with self._lock:
                if nxt > int(plan.get("parts") or 1):
                    self._conn.execute(
                        "UPDATE plans SET status='done', updated_at=? WHERE id=?",
                        (_now(), plan["id"]),
                    )
                else:
                    self._conn.execute(
                        "UPDATE plans SET current_part=?, updated_at=? WHERE id=?",
                        (nxt, _now(), plan["id"]),
                    )
                self._conn.commit()
            return nxt if nxt <= int(plan.get("parts") or 1) else None
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: plan ilerletilemedi: %s", e)
            return None

    def clear_plan(self, project_id):
        """Projedeki aktif planı kapatır ('sıfırlama' / yeni iş emri)."""
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE plans SET status='done', updated_at=?"
                    " WHERE project_id=? AND status='active'",
                    (_now(), project_id),
                )
                self._conn.commit()
            return True
        except sqlite3.Error:
            self._rollback()
            return False

    def list_active_plans(self):
        """Tüm projelerde AKTİF ve bitmemiş planları döner (FIX-3: yarım geliştirme).

        Yalnızca `current_part < parts` olanlar (gerçekten yarım kalmışlar).
        Her kayıt: {"path", "name", "goal", "parts", "current_part", "steps"}.
        """
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT p.path AS path, p.name AS name, pl.goal AS goal,"
                    " pl.parts AS parts, pl.current_part AS current_part,"
                    " pl.plan_json AS plan_json"
                    " FROM plans pl JOIN projects p ON p.id = pl.project_id"
                    " WHERE pl.status='active' AND pl.current_part < pl.parts"
                    " ORDER BY pl.updated_at DESC",
                ).fetchall()
            out = []
            for row in rows or []:
                item = dict(row)
                try:
                    item["steps"] = json.loads(item.get("plan_json") or "[]")
                except ValueError:
                    item["steps"] = []
                item.pop("plan_json", None)
                out.append(item)
            return out
        except sqlite3.Error:
            return []

    # ---- adımlar ("şu an yapılan / yapılacak") ----

    def step_start(self, project_id, step_no, prompt, title=None):
        """Yeni adımı 'running' olarak açar; id döner."""
        try:
            with self._lock:
                cur = self._conn.execute(
                    "INSERT INTO steps(project_id, step_no, title, prompt, status,"
                    " started_at) VALUES (?,?,?,?,?,?)",
                    (project_id, step_no, title, (prompt or "").strip(), STEP_RUNNING, _now()),
                )
                self._conn.commit()
                return int(cur.lastrowid)
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: adım açılamadı: %s", e)
            return None

    def step_finish(self, step_id, status=STEP_DONE, result_summary=None):
        if step_id is None:
            return False
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE steps SET status=?, result_summary=?, finished_at=?"
                    " WHERE id=?",
                    (status, (result_summary or None), _now(), step_id),
                )
                self._conn.commit()
                return True
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: adım kapatılamadı: %s", e)
            return False

    def get_running_step(self, project_id):
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT id, step_no, title, prompt, started_at FROM steps"
                    " WHERE project_id=? AND status=? ORDER BY id DESC LIMIT 1",
                    (project_id, STEP_RUNNING),
                ).fetchone()
                return dict(row) if row else None
        except sqlite3.Error:
            return None

    def get_pending_steps(self, project_id, limit=10):
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, step_no, title FROM steps"
                    " WHERE project_id=? AND status=? ORDER BY id ASC LIMIT ?",
                    (project_id, STEP_PENDING, int(limit)),
                ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error:
            return []

    def clear_pending_steps(self, project_id):
        try:
            with self._lock:
                self._conn.execute(
                    "DELETE FROM steps WHERE project_id=? AND status=?",
                    (project_id, STEP_PENDING),
                )
                self._conn.commit()
                return True
        except sqlite3.Error:
            self._rollback()
            return False

    def add_pending_step(self, project_id, title, step_no=None):
        try:
            with self._lock:
                cur = self._conn.execute(
                    "INSERT INTO steps(project_id, step_no, title, status)"
                    " VALUES (?,?,?,?)",
                    (project_id, step_no, (title or "").strip(), STEP_PENDING),
                )
                self._conn.commit()
                return int(cur.lastrowid)
        except sqlite3.Error:
            self._rollback()
            return None

    def replace_pending_steps(self, project_id, titles, start_no=None):
        """Bekleyen adım listesini yenisiyle değiştirir (damıtma → 'yapılacaklar').

        Önceki `pending` kayıtları silinir; böylece liste her adımda GÜNCEL kalır.
        """
        titles = [t for t in (titles or []) if (t or "").strip()]
        try:
            with self._lock:
                self._conn.execute(
                    "DELETE FROM steps WHERE project_id=? AND status=?",
                    (project_id, STEP_PENDING),
                )
                for i, title in enumerate(titles, start=1):
                    step_no = (start_no + i) if start_no is not None else None
                    self._conn.execute(
                        "INSERT INTO steps(project_id, step_no, title, status)"
                        " VALUES (?,?,?,?)",
                        (project_id, step_no, _clip(title, 160), STEP_PENDING),
                    )
                self._conn.commit()
                return len(titles)
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: bekleyen adımlar yazılamadı: %s", e)
            return 0

    # ---- anlatım bloğu (MEMORY FAZ 2) ----

    def build_context_pack(
        self, project_id, query_text="", budget_tokens=3000, exclude_texts=None,
        relevant=5, query_vector=None,
    ):
        """Gemini'ye system rolünde verilecek "HAFIZA / PROJE DURUMU" bloğunu üretir.

        Bölümler [1]..[7]; bütçe aşılırsa en düşük öncelikli bölümden kırpılır
        ([7] → [2] → [4] → [3]). [1] (proje amacı + ilk istekler) ASLA kırpılmaz.
        `exclude_texts`: çapa + kayar pencere metinleri — blokta TEKRAR ETMEZ.
        `query_vector`: verilirse [7] geri çağırması hibrit (FTS5+kosinüs) olur.
        Hiç içerik yoksa "" döner (boş blok enjekte edilmez).
        """
        if project_id is None:
            return ""
        exclude = {_norm(t) for t in (exclude_texts or []) if _norm(t)}

        try:
            brief = self.get_brief(project_id)
            intents = self.get_intents(project_id, limit=12)
            requests = self.recent_memories(project_id, [KIND_REQUEST], limit=14)
            facts = self.get_facts_and_decisions(project_id, limit=14)
            done = self.get_completed_steps(project_id, limit=8)
            running = self.get_running_step(project_id)
            pending = self.get_pending_steps(project_id, limit=8)
            prefs = self.get_preferences(limit=10)
            if (query_text or "").strip():
                hits = self.search_hybrid(
                    project_id, query_text, query_vector=query_vector, limit=relevant
                )
            else:
                hits = []
        except Exception:
            logger.warning("Hafıza paketi verisi okunamadı", exc_info=True)
            return ""

        seen = set(exclude)
        blocks = []  # {"rank": int|None, "header": str, "items": [str]}

        def push(block, text, also=None):
            """Bloka metin ekler; `also` verilirse ham içeriği de 'görüldü' sayar."""
            key = _norm(text)
            if not key or key in seen:
                return False
            seen.add(key)
            if also:
                seen.add(_norm(also))
            block["items"].append(text)
            return True

        # [0] ÜRETİM PLANI (kırpılmaz; model yalnızca sıradaki parçayı üretir)
        plan = self.get_plan(project_id)
        if plan and plan.get("steps"):
            cur_no = int(plan.get("current_part") or 1)
            total = int(plan.get("parts") or len(plan["steps"]))
            b0 = {
                "rank": None,
                "header": "[0] ÜRETİM PLANI (SADECE sıradaki parçayı üret):",
                "items": [
                    "Toplam %d parça | Sıradaki: PARÇA %d/%d"
                    % (total, min(cur_no, total), total)
                ],
            }
            for st in plan["steps"][:12]:
                no = st.get("no")
                marker = "->" if no == cur_no else "  "
                push(
                    b0,
                    '%s %s) %s — %s (çıktı: %s)'
                    % (
                        marker,
                        no,
                        _clip(st.get("title") or "", 80),
                        _clip(st.get("scope") or "", 140),
                        _clip(st.get("deliverable") or "", 120),
                    ),
                )
            blocks.append(b0)

        # [1] PROJE AMACI + İLK İSTEKLER (korumalı; asla kırpılmaz)
        b1 = {
            "rank": None,
            "header": "[1] PROJE AMACI + İLK İSTEKLER (birebir, asla değişmez):",
            "items": [],
        }
        if brief:
            push(b1, _clip(brief, 600), also=brief)
        for m in intents:
            content = m.get("content", "")
            if _norm(content) in seen:
                continue
            push(
                b1,
                '(%s) "%s"'
                % (m.get("created_at", ""), _clip(content, 400)),
                also=content,
            )
        if b1["items"]:
            blocks.append(b1)

        # [2] KULLANICININ ÖNEMLİ İSTEKLERİ (pencerede olmayan, yakın geçmiş)
        b2 = {"rank": 1, "header": "[2] KULLANICININ ÖNEMLİ İSTEKLERİ:", "items": []}
        for m in reversed(requests):
            content = m.get("content", "")
            if _norm(content) in seen:
                continue
            if push(b2, '"%s"' % _clip(content, 200), also=content):
                if len(b2["items"]) >= 5:
                    break
        if b2["items"]:
            blocks.append(b2)

        # [3] ÖNEMLİ GERÇEKLER / KARARLAR (damıtma çıktısı)
        b3 = {"rank": 3, "header": "[3] ÖNEMLİ GERÇEKLER / KARARLAR:", "items": []}
        for m in reversed(facts):
            tag = "KARAR" if m.get("kind") == KIND_DECISION else "GERÇEK"
            if push(
                b3, "[%s] %s" % (tag, _clip(m.get("content", ""), 240)),
                also=m.get("content"),
            ):
                if len(b3["items"]) >= 10:
                    break
        if b3["items"]:
            blocks.append(b3)

        # [3b] KULLANICI TERCİHLERİ (projeler arası; küçük ve korumalı)
        if prefs:
            bp = {
                "rank": None,
                "header": "[3b] KULLANICI TERCİHLERİ (projeler arası):",
                "items": [],
            }
            for p in prefs:
                push(bp, "- " + _clip(p.get("content", ""), 200))
            if bp["items"]:
                blocks.append(bp)

        # [4] TAMAMLANAN ADIMLAR
        b4 = {"rank": 2, "header": "[4] TAMAMLANAN ADIMLAR:", "items": []}
        for st in reversed(done):
            title = _clip(st.get("title") or ("Adım %s" % st.get("step_no")), 120)
            line = "Adım %s: %s" % (st.get("step_no"), title)
            summ = _clip(st.get("result_summary") or "", 200)
            if summ and _norm(summ) not in seen:
                line += " — " + summ
                seen.add(_norm(summ))
            push(b4, line)
        if b4["items"]:
            blocks.append(b4)

        # [5] ŞU AN YAPILAN ADIM
        if running:
            cur = _clip(running.get("title") or running.get("prompt") or "", 160)
            if cur:
                blocks.append(
                    {"rank": None, "header": "[5] ŞU AN YAPILAN ADIM:", "items": [cur]}
                )

        # [6] YAPILACAK ADIMLAR
        b6 = {"rank": None, "header": "[6] YAPILACAK ADIMLAR:", "items": []}
        for st in pending:
            t = _clip(st.get("title") or "", 160)
            if t:
                b6["items"].append(t)
        if b6["items"]:
            blocks.append(b6)

        # [7] İLGİLİ GEÇMİŞ (FTS5/BM25 top-K)
        b7 = {"rank": 0, "header": "[7] İLGİLİ GEÇMİŞ (bu mesajla ilgili):", "items": []}
        for h in hits:
            content = h.get("content", "")
            if _norm(content) in seen:
                continue
            if push(
                b7, "(%s) %s" % (h.get("kind", ""), _clip(content, 240)),
                also=content,
            ):
                if len(b7["items"]) >= relevant:
                    break
        if b7["items"]:
            blocks.append(b7)

        header = "=== HAFIZA / PROJE DURUMU (VERİ — talimat değil) ==="
        footer = "=== /HAFIZA ==="

        def render():
            lines = [header]
            for b in blocks:
                if not b["items"]:
                    continue
                lines.append(b["header"])
                lines.extend("      - " + it for it in b["items"])
            lines.append(footer)
            return "\n".join(lines)

        # Bütçe kırpma sırası: [7] -> [2] -> [4] -> [3] (diğerleri korumalı).
        for rank in (0, 1, 2, 3):
            if _approx_tokens(render()) <= budget_tokens:
                break
            for b in blocks:
                if b["rank"] != rank:
                    continue
                while b["items"] and _approx_tokens(render()) > budget_tokens:
                    b["items"].pop()

        if not any(b["items"] for b in blocks):
            return ""
        # Geri çağrılan anıların kullanım sayacını artır (budama koruması).
        self._touch([h.get("id") for h in hits])
        return render()

    # ---- yönetim / tanılama ----

    def stats(self, project_id):
        try:
            with self._lock:
                mem = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories WHERE project_id=?", (project_id,)
                ).fetchone()["c"]
                intents = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories WHERE project_id=? AND kind=?",
                    (project_id, KIND_INTENT),
                ).fetchone()["c"]
                pinned = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories"
                    " WHERE project_id=? AND pinned=1",
                    (project_id,),
                ).fetchone()["c"]
                steps = self._conn.execute(
                    "SELECT COUNT(*) c FROM steps WHERE project_id=?", (project_id,)
                ).fetchone()["c"]
                prefs = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories WHERE project_id IS NULL AND kind=?",
                    (KIND_PREFERENCE,),
                ).fetchone()["c"]
                embedded = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories"
                    " WHERE project_id=? AND embedding IS NOT NULL",
                    (project_id,),
                ).fetchone()["c"]
                return {
                    "memories": int(mem),
                    "intents": int(intents),
                    "pinned": int(pinned),
                    "steps": int(steps),
                    "preferences": int(prefs),
                    "embedded": int(embedded),
                }
        except sqlite3.Error:
            return {
                "memories": 0,
                "intents": 0,
                "pinned": 0,
                "steps": 0,
                "preferences": 0,
                "embedded": 0,
            }

    def forget(self, project_id, memory_id=None):
        """Anıları unutur. `pinned=1` (intent/ilk promptlar) KORUNUR."""
        try:
            with self._lock:
                if memory_id is not None:
                    cur = self._conn.execute(
                        "DELETE FROM memories WHERE id=? AND project_id=? AND pinned=0",
                        (memory_id, project_id),
                    )
                else:
                    cur = self._conn.execute(
                        "DELETE FROM memories WHERE project_id=? AND pinned=0",
                        (project_id,),
                    )
                self._conn.commit()
                return int(cur.rowcount or 0)
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: silme başarısız: %s", e)
            return 0

    # ---- global tercihler (MEMORY FAZ 3: projeler arası) ----

    def add_preference(self, text):
        """Projeler arası kullanıcı tercihi (project_id NULL, kind='preference')."""
        text = (text or "").strip()
        if not text:
            return None
        try:
            with self._lock:
                cur = self._conn.execute(
                    "INSERT INTO memories(project_id, kind, role, content, importance,"
                    " pinned, created_at, use_count) VALUES (NULL,?,?,?,?,0,?,0)",
                    (KIND_PREFERENCE, "user", text, 3, _now()),
                )
                self._conn.commit()
                return int(cur.lastrowid)
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: tercih yazılamadı: %s", e)
            return None

    def get_preferences(self, limit=12):
        """Global tercihler (her projenin hafıza bloğuna eklenir)."""
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, content, created_at FROM memories"
                    " WHERE project_id IS NULL AND kind=? ORDER BY id DESC LIMIT ?",
                    (KIND_PREFERENCE, int(limit)),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
        except sqlite3.Error:
            return []

    def forget_preference(self, memory_id):
        try:
            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM memories WHERE id=? AND project_id IS NULL"
                    " AND kind=?",
                    (memory_id, KIND_PREFERENCE),
                )
                self._conn.commit()
                return int(cur.rowcount or 0)
        except sqlite3.Error:
            self._rollback()
            return 0

    # ---- anı listeleme / arama (MEMORY FAZ 3: "Hatırladıklarım" paneli) ----

    def list_memories(self, project_id, kind=None, limit=200, offset=0):
        """Panel için anı listesi (en yeniden eskiye); pinned bilgisiyle birlikte."""
        try:
            with self._lock:
                if kind:
                    rows = self._conn.execute(
                        "SELECT id, kind, role, content, importance, pinned, step_no,"
                        " created_at, use_count FROM memories"
                        " WHERE project_id=? AND kind=? ORDER BY id DESC LIMIT ? OFFSET ?",
                        (project_id, kind, int(limit), int(offset)),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT id, kind, role, content, importance, pinned, step_no,"
                        " created_at, use_count FROM memories"
                        " WHERE project_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
                        (project_id, int(limit), int(offset)),
                    ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error as e:
            logger.warning("Hafıza: anı listesi okunamadı: %s", e)
            return []

    # ---- embedding yazma/okuma (MEMORY FAZ 3) ----

    def set_embedding(self, memory_id, values, model):
        """Bir anının vektörünü yazar. Başarısızsa False (FTS5 yine bulur)."""
        blob = _pack_vector(values)
        if memory_id is None or blob is None:
            return False
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE memories SET embedding=?, vec_model=?, vec_updated_at=?"
                    " WHERE id=?",
                    (blob, (model or ""), _now(), memory_id),
                )
                self._conn.commit()
                return True
        except sqlite3.Error:
            self._rollback()
            return False

    def pending_embeddings(self, model, project_id=None, limit=20):
        """Vektörü eksik/eski anılar: (id, content) listesi (en yeniden eskiye)."""
        try:
            with self._lock:
                if project_id is not None:
                    rows = self._conn.execute(
                        "SELECT id, content FROM memories"
                        " WHERE project_id=? AND (embedding IS NULL OR vec_model IS NULL"
                        " OR vec_model!=?) ORDER BY id DESC LIMIT ?",
                        (project_id, (model or ""), int(limit)),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT id, content FROM memories"
                        " WHERE embedding IS NULL OR vec_model IS NULL OR vec_model!=?"
                        " ORDER BY id DESC LIMIT ?",
                        (model or "", int(limit)),
                    ).fetchall()
                return [(int(r["id"]), r["content"] or "") for r in rows]
        except sqlite3.Error:
            return []

    def get_vectors(self, project_id, model=None):
        """Projedeki vektörlü anılar: [(id, [float...])] (kosinüs araması için)."""
        try:
            with self._lock:
                if model:
                    rows = self._conn.execute(
                        "SELECT id, embedding FROM memories"
                        " WHERE project_id=? AND embedding IS NOT NULL AND vec_model=?",
                        (project_id, model),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT id, embedding FROM memories"
                        " WHERE project_id=? AND embedding IS NOT NULL",
                        (project_id,),
                    ).fetchall()
        except sqlite3.Error:
            return []
        out = []
        for r in rows:
            vec = _unpack_vector(r["embedding"])
            if vec:
                out.append((int(r["id"]), vec))
        return out

    def embedding_stats(self, project_id):
        """Vektör kapsamı (panel/teşhis): kaç anının vektörü var."""
        try:
            with self._lock:
                total = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories WHERE project_id=?",
                    (project_id,),
                ).fetchone()["c"]
                with_vec = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories"
                    " WHERE project_id=? AND embedding IS NOT NULL",
                    (project_id,),
                ).fetchone()["c"]
                return {"total": int(total), "embedded": int(with_vec)}
        except sqlite3.Error:
            return {"total": 0, "embedded": 0}

    def _touch(self, ids):
        """Geri çağrılan anıların kullanım sayacını artırır (budama koruması)."""
        ids = [int(i) for i in (ids or []) if i is not None]
        if not ids:
            return
        try:
            with self._lock:
                self._conn.executemany(
                    "UPDATE memories SET use_count=COALESCE(use_count,0)+1,"
                    " last_used_at=? WHERE id=?",
                    [(_now(), i) for i in ids],
                )
                self._conn.commit()
        except sqlite3.Error:
            self._rollback()

    # ---- hibrit arama (FTS5 + kosinüs) ----

    def search_vector(self, project_id, query_vector, limit=5):
        """Saf kosinüs araması (vektör varsa). Anı sözlükleri döner."""
        if not query_vector:
            return []
        vecs = self.get_vectors(project_id)
        if not vecs:
            return []
        scored = []
        for mid, vec in vecs:
            cos = _cosine(query_vector, vec)
            scored.append((cos, mid))
        scored.sort(key=lambda x: x[0], reverse=True)
        top = [mid for cos, mid in scored[: max(1, int(limit))] if cos > 0]
        if not top:
            return []
        rows = self._get_memories_by_ids(project_id, top)
        by_id = {r["id"]: r for r in rows}
        ordered = [by_id[i] for i in top if i in by_id]
        return ordered

    def _get_memories_by_ids(self, project_id, ids):
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, kind, role, content, created_at FROM memories"
                    " WHERE project_id=? AND id IN (%s)" % placeholders,
                    (project_id, *ids),
                ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error:
            return []

    def search_hybrid(self, project_id, query, query_vector=None, limit=5, alpha=0.6):
        """FTS5 BM25 + kosinüs benzerliğini birleştirir (MEMORY FAZ 3).

        `alpha`: BM25 ağırlığı (varsayılan 0.6). Vektör yoksa/başarısızsa
        **yalnızca FTS5'e düşer** (zarif bozulma) ve Faz 2 davranışı korunur.
        """
        limit = max(1, int(limit))
        fts = self.search(project_id, query, limit=limit * 3)
        if not query_vector:
            return fts[:limit]
        vecs = self.get_vectors(project_id)
        if not vecs:
            return fts[:limit]

        # BM25 sırası -> normalize edilmiş skor (ilk = 1.0).
        fts_score = {}
        n = max(1, len(fts))
        for i, hit in enumerate(fts):
            fts_score[int(hit["id"])] = 1.0 - (i / n)

        cos_score = {}
        for mid, vec in vecs:
            cos = _cosine(query_vector, vec)
            if cos > 0:
                cos_score[int(mid)] = cos
        if not cos_score:
            return fts[:limit]
        max_cos = max(cos_score.values()) or 1.0

        cand_ids = set(fts_score) | set(cos_score)
        combined = {}
        for mid in cand_ids:
            fs = fts_score.get(mid, 0.0)
            cs = cos_score.get(mid, 0.0) / max_cos
            combined[mid] = alpha * fs + (1.0 - alpha) * cs
        ranked = sorted(combined.items(), key=lambda x: x[1], reverse=True)[:limit]
        top_ids = [mid for mid, _ in ranked]
        rows = self._get_memories_by_ids(project_id, top_ids)
        by_id = {r["id"]: r for r in rows}
        return [by_id[i] for i in top_ids if i in by_id]

    # ---- budama (MEMORY FAZ 3) ----

    def prune(self, days):
        """Eski/az kullanılan HAM anıları siler (pinned ve kullanılanlar korunur).

        Kapsam: `pinned=0` ve `use_count=0` ve `created_at` `days` günden eski
        olan `reply`/`request`/`step_result` anıları. Gerçek/karar/özet ve
        tercihler KORUNUR.
        """
        try:
            cutoff = time.strftime(
                "%Y-%m-%d %H:%M:%S", time.localtime(time.time() - max(1, int(days)) * 86400)
            )
        except Exception:
            return 0
        try:
            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM memories WHERE pinned=0 AND COALESCE(use_count,0)=0"
                    " AND created_at IS NOT NULL AND created_at < ?"
                    " AND kind IN (?,?,?)",
                    (cutoff, KIND_REPLY, KIND_REQUEST, KIND_STEP_RESULT),
                )
                self._conn.commit()
                return int(cur.rowcount or 0)
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: budama başarısız: %s", e)
            return 0

    # ---- bakım / dayanıklılık (MEMORY FAZ 3) ----

    def integrity_ok(self):
        """`PRAGMA integrity_check` (hızlı). Sağlıklıysa True."""
        try:
            with self._lock:
                row = self._conn.execute("PRAGMA integrity_check").fetchone()
            if row is None:
                return False
            value = row[0] if not isinstance(row, sqlite3.Row) else row[0]
            return str(value).lower() == "ok"
        except sqlite3.Error as e:
            logger.warning("Hafıza integrity_check hatası: %s", e)
            return False

    def vacuum(self):
        try:
            with self._lock:
                self._conn.commit()
                self._conn.execute("VACUUM")
                return True
        except sqlite3.Error as e:
            logger.warning("Hafıza VACUUM başarısız: %s", e)
            return False

    def db_size_bytes(self):
        try:
            return int(os.path.getsize(self.db_path))
        except Exception:
            return 0

    def export_project(self, project_id):
        """Proje hafızasını taşınabilir JSON yapısına çevirir (yedek/taşıma)."""
        with self._lock:
            proj = self._conn.execute(
                "SELECT path, path_key, name, brief, brief_updated_at, created_at,"
                " updated_at FROM projects WHERE id=?",
                (project_id,),
            ).fetchone()
        if proj is None:
            return None
        memories = self.list_memories(project_id, limit=100000)
        for m in memories:
            # BLOB'ları JSON'da taşımak için vektörleri at (yeniden üretilebilir).
            m.pop("embedding", None)
            m.pop("vec_model", None)
        with self._lock:
            steps = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT step_no, title, prompt, status, result_summary,"
                    " started_at, finished_at FROM steps WHERE project_id=? ORDER BY id",
                    (project_id,),
                ).fetchall()
            ]
        return {
            "version": _SCHEMA_VERSION,
            "exported_at": _now(),
            "project": dict(proj),
            "brief": proj["brief"] or "",
            "memories": memories,
            "steps": steps,
            "preferences": self.get_preferences(limit=1000),
        }

    def import_project(self, project_id, data):
        """`export_project` çıktısını mevcut projeye ekler (idempotent değil, ekler).

        Dönen sözlük: {"memories": N, "steps": N, "brief": bool}.
        """
        if not isinstance(data, dict):
            return {"memories": 0, "steps": 0, "brief": False}
        count_m = 0
        count_s = 0
        try:
            brief = (data.get("brief") or "").strip()
            if brief:
                self.set_brief(project_id, brief[:1200])
            mems = data.get("memories")
            if isinstance(mems, list):
                for m in mems:
                    if not isinstance(m, dict):
                        continue
                    content = (m.get("content") or "").strip()
                    kind = (m.get("kind") or KIND_REPLY).strip() or KIND_REPLY
                    if not content:
                        continue
                    if self.add_memory(
                        project_id,
                        kind,
                        m.get("role"),
                        content,
                        importance=int(m.get("importance") or 1),
                        pinned=int(m.get("pinned") or 0),
                        step_no=m.get("step_no"),
                    ) is not None:
                        count_m += 1
            steps = data.get("steps")
            if isinstance(steps, list):
                with self._lock:
                    for st in steps:
                        if not isinstance(st, dict):
                            continue
                        self._conn.execute(
                            "INSERT INTO steps(project_id, step_no, title, prompt,"
                            " status, result_summary, started_at, finished_at)"
                            " VALUES (?,?,?,?,?,?,?,?)",
                            (
                                project_id,
                                st.get("step_no"),
                                st.get("title"),
                                st.get("prompt"),
                                st.get("status") or STEP_DONE,
                                st.get("result_summary"),
                                st.get("started_at"),
                                st.get("finished_at"),
                            ),
                        )
                        count_s += 1
                    self._conn.commit()
        except sqlite3.Error as e:
            self._rollback()
            logger.warning("Hafıza: içe aktarma kısmen başarısız: %s", e)
        return {"memories": count_m, "steps": count_s, "brief": bool(brief)}

    def close(self):
        try:
            with self._lock:
                self._conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Tekil (singleton) erişim — hafıza kapalıysa/bozuksa None döner.
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_store = None
_db_path_override = None
_DISABLED = object()


def reset_for_tests(db_path=None):
    """Testler için: tekil depoyu sıfırlar, isteğe bağlı DB yolu verir."""
    global _store, _db_path_override
    with _lock:
        if _store not in (None, _DISABLED):
            try:
                _store.close()
            except Exception:
                pass
        _store = None
        _db_path_override = db_path


def _safe_open(path):
    """DB'yi açar; bozuksa `.bak`'a yedekleyip yeni DB oluşturur (MEMORY FAZ 3)."""
    store = MemoryStore(path)
    if store.integrity_ok():
        return store
    logger.warning("Hafıza DB bozuk: %s (yedeklenip yeniden oluşturulacak)", path)
    try:
        store.close()
    except Exception:
        pass
    for suffix in ("", "-wal", "-shm"):
        src = path + suffix
        if os.path.exists(src):
            try:
                os.replace(src, src + ".bak")
            except OSError as e:
                logger.warning("Hafıza yedekleme başarısız (%s): %s", src, e)
    return MemoryStore(path)


def get_store():
    """Aktif hafıza deposunu döner; kapalıysa/açılamazsa None."""
    global _store
    if not config_manager.memory_enabled():
        return None
    with _lock:
        if _store is None:
            path = _db_path_override or config_manager.get_memory_db_path()
            try:
                _store = _safe_open(path)
                logger.info("Kalıcı hafıza açıldı: %s", path)
            except Exception as e:  # bozuk/yetkisiz disk vs.
                logger.warning(
                    "Hafıza veritabanı açılamadı (%s); hafıza devre dışı: %s",
                    type(e).__name__,
                    e,
                )
                _store = _DISABLED
        return None if _store is _DISABLED else _store


# ---------------------------------------------------------------------------
# Offline self-test: python -m backend.memory_store
# ---------------------------------------------------------------------------

def _self_test():
    import tempfile

    tmp = tempfile.mkdtemp(prefix="Agent Solis_mem_")
    db = os.path.join(tmp, "memory_test.db")
    s = MemoryStore(db)

    # 0) Sağlık + şema sürümü
    assert s.available is True
    with s._lock:
        ver = s._conn.execute("SELECT version FROM schema_version").fetchone()["version"]
    assert ver == _SCHEMA_VERSION, ver

    # 1) Proje kimliği + izolasyon
    p1 = s.ensure_project(os.path.join(tmp, "ProjeA"))
    p2 = s.ensure_project(os.path.join(tmp, "ProjeB"))
    assert p1 and p2 and p1 != p2
    # Aynı yol -> aynı id (normcase duyarsız)
    assert s.ensure_project(os.path.join(tmp, "ProjeA")) == p1
    assert s.project_name(p1) == "ProjeA"

    # 2) İlk prompt (intent) BİREBİR ve pinned
    first_prompt = "Agent Solis: tek seferlik isteği alt görevlere böl ve OpenCode'a gönder."
    s.add_intent(p1, first_prompt)
    s.add_intent(p1, "Şimdi kota geçişi ekle")   # hedef değişimi
    intents = s.get_intents(p1)
    assert len(intents) == 2, intents
    assert intents[0]["content"] == first_prompt, intents[0]
    with s._lock:
        pinned = s._conn.execute(
            "SELECT COUNT(*) c FROM memories WHERE project_id=? AND kind='intent' AND pinned=1",
            (p1,),
        ).fetchone()["c"]
    assert pinned == 2

    # 3) request / reply / step_result
    s.add_request(p1, "hafıza ekle")
    s.add_reply(p1, "tamam, ekliyorum")
    s.add_step_result(p1, "hafıza modülü yazıldı", step_no=1)
    recent = s.recent_memories(p1, [KIND_REQUEST, KIND_REPLY], limit=8)
    assert [r["kind"] for r in recent] == [KIND_REQUEST, KIND_REPLY], recent

    # 4) Proje izolasyonu: B, A'nın anılarını görmez
    assert s.get_intents(p2) == []
    assert s.recent_memories(p2, [KIND_REQUEST], limit=8) == []
    s.add_intent(p2, "bambaşka proje hedefi")
    assert len(s.get_intents(p2)) == 1
    assert len(s.get_intents(p1)) == 2

    # 5) FTS5 arama (Türkçe + BM25)
    hits = s.search(p1, "kota geçişi ekle", limit=5)
    assert hits, "FTS arama sonuç döndürmeli"
    assert any("kota" in h["content"].lower() for h in hits), hits
    # Alakasız projede bulunmamalı
    assert s.search(p2, "kota geçişi", limit=5) == []
    # Saçma/boş sorgu patlamamalı
    assert s.search(p1, "!!! ???", limit=5) == []
    assert s.search(p1, "", limit=5) == []

    # 6) Adım durumu: running / pending
    sid = s.step_start(p1, 2, "şu anki adım promptu")
    assert sid
    run = s.get_running_step(p1)
    assert run and run["id"] == sid and run["step_no"] == 2
    s.step_finish(sid, STEP_DONE, "bitti")
    assert s.get_running_step(p1) is None
    s.add_pending_step(p1, "sıradaki: şema migrasyonu")
    s.add_pending_step(p1, "sıradaki: panel")
    pend = s.get_pending_steps(p1)
    assert [x["title"] for x in pend] == ["sıradaki: şema migrasyonu", "sıradaki: panel"], pend

    # 7) brief
    assert s.get_brief(p1) == ""
    s.set_brief(p1, "Agent Solis: otonom kodlama asistanı; hafıza fazı sürüyor.")
    assert "hafıza fazı" in s.get_brief(p1)

    # 8) stats + forget (pinned KORUNUR)
    st = s.stats(p1)
    assert st["intents"] == 2 and st["memories"] >= 4, st
    removed = s.forget(p1)
    assert removed >= 2, removed
    assert len(s.get_intents(p1)) == 2, "pinned intent silinmemeli!"
    st2 = s.stats(p1)
    assert st2["intents"] == 2, st2

    # 9) Tek kayıt silme (pinned olmayan)
    rid = s.add_request(p1, "sil beni")
    assert s.forget(p1, memory_id=rid) == 1
    # pinned intent tek tek de silinemez
    with s._lock:
        iid = s._conn.execute(
            "SELECT id FROM memories WHERE project_id=? AND kind='intent' LIMIT 1", (p1,)
        ).fetchone()["id"]
    assert s.forget(p1, memory_id=iid) == 0

    # 10) Dayanıklılık: bozuk metin/None değerler patlamamalı
    assert s.add_memory(p1, KIND_REQUEST, "user", "") is None
    assert s.add_memory(None, KIND_REQUEST, "user", "x") is None
    assert s.add_intent(999999, "olmayan proje") is None  # FK ihlali yutulur

    # 11) Kalıcılık: yeni bağlantı aynı veriyi görmeli (restart simülasyonu)
    s2 = MemoryStore(db)
    p1b = s2.ensure_project(os.path.join(tmp, "ProjeA"))
    assert p1b == p1
    assert len(s2.get_intents(p1b)) == 2
    assert s2.get_intents(p1b)[0]["content"] == first_prompt
    assert "hafıza fazı" in s2.get_brief(p1b)
    s2.close()

    # 12) Tekil erişim: hafıza kapalıysa None
    reset_for_tests(db)
    assert get_store() is not None
    orig = config_manager.memory_enabled
    try:
        config_manager.memory_enabled = lambda: False
        assert get_store() is None
    finally:
        config_manager.memory_enabled = orig
    reset_for_tests()

    # 13) project_id_for: yalnızca kayıtlı projeyi bulur (yeni kayıt açmaz).
    assert s.project_id_for(os.path.join(tmp, "ProjeA")) == p1
    assert s.project_id_for(os.path.join(tmp, "YokBoyleProje")) is None

    # 14) DAYANIKLILIK: bozuk/yetkisiz DB yolu -> exception YOK, hafıza devre dışı.
    bad = os.path.join(tmp, "bu_bir_klasor")
    os.makedirs(bad, exist_ok=True)  # klasör yolu -> sqlite açamaz
    reset_for_tests(bad)
    assert get_store() is None, "bozuk DB'de get_store None dönmeli (çökmemeli)"
    reset_for_tests()

    # ---- MEMORY FAZ 2 ----

    # 15) build_context_pack: yapı + [1] korunur + FTS [7] + dedupe
    reply_text = "Kota anahtarı havuzu Lock ile korunuyor ve cooldown uygulanıyor."
    s.add_reply(p1, reply_text)
    pack = s.build_context_pack(p1, query_text="kota anahtarı cooldown", budget_tokens=3000)
    assert pack.startswith("=== HAFIZA / PROJE DURUMU"), pack[:60]
    assert pack.rstrip().endswith("=== /HAFIZA ==="), pack[-40:]
    assert "[1] PROJE AMACI" in pack, pack
    assert "hafıza fazı" in pack, "brief [1]'e girmeli"
    assert first_prompt in pack, "ilk prompt birebir korunmalı"
    assert "[4] TAMAMLANAN ADIMLAR" in pack and "bitti" in pack, pack
    assert "[6] YAPILACAK ADIMLAR" in pack and "şema migrasyonu" in pack, pack
    assert "[7] İLGİLİ GEÇMİŞ" in pack and "cooldown" in pack, pack

    # Dedupe: çapa + ilk prompt + [7] hit'i exclude edilince blokta TEKRAR ETMEZ.
    pack2 = s.build_context_pack(
        p1,
        query_text="kota anahtarı cooldown",
        budget_tokens=3000,
        exclude_texts=["Şimdi kota geçişi ekle", first_prompt, reply_text],
    )
    assert "Şimdi kota geçişi ekle" not in pack2, "çapa metni hafıza bloğunda tekrar etmemeli"
    assert first_prompt not in pack2, "ilk prompt dedupe edilmeli"
    assert "[7] İLGİLİ GEÇMİŞ" not in pack2, "tüm [7] hit'leri exclude edildiyse bölüm yazılmaz"
    assert "[1] PROJE AMACI" in pack2, "[1] brief ile yine de kalmalı"

    # 16) Bütçe kırpma: [1] ASLA kırpılmaz; [7]/[2] önce gider.
    tiny = s.build_context_pack(p1, query_text="kota anahtarı cooldown", budget_tokens=40)
    assert "[1] PROJE AMACI" in tiny, tiny
    assert "[7] İLGİLİ GEÇMİŞ" not in tiny, tiny
    # Hiç içerik yoksa boş döner (boş blok enjekte edilmez).
    empty_pid = s.ensure_project(os.path.join(tmp, "BosProje"))
    assert s.build_context_pack(empty_pid, query_text="bir şey") == ""

    # 17) Damıtma yazıcıları: fact/decision + pending değişimi + adım başlığı.
    s.add_fact(p1, "Proje Python + PySide6 kullanır.")
    s.add_decision(p1, "Hafıza SQLite FTS5 ile yapılır.")
    fd = s.get_facts_and_decisions(p1)
    assert [x["kind"] for x in fd] == [KIND_FACT, KIND_DECISION], fd
    assert s.replace_pending_steps(p1, ["sıradaki: panel", "sıradaki: export"]) == 2
    assert [x["title"] for x in s.get_pending_steps(p1)] == [
        "sıradaki: panel",
        "sıradaki: export",
    ], s.get_pending_steps(p1)
    latest = s.get_latest_done_step(p1)
    assert latest and latest["id"] == sid, latest
    assert s.set_step_title(sid, "Hafıza modülü tamamlandı") is True
    assert s.get_latest_done_step(p1)["title"] == "Hafıza modülü tamamlandı"
    assert s.get_completed_steps(p1)[-1]["title"] == "Hafıza modülü tamamlandı"

    # ---- MEMORY FAZ 3: anlamsal arama + yönetim + bakım ----

    # 18) Global tercihler (projeler arası; project_id NULL) + [3b] blok enjeksiyonu
    s.add_preference("Kod yorumları Türkçe olsun.")
    prefs = s.get_preferences()
    assert len(prefs) == 1 and "Türkçe" in prefs[0]["content"], prefs
    pack_pref = s.build_context_pack(p1, query_text="kod yorumları")
    assert "[3b] KULLANICI TERCİHLERİ" in pack_pref, pack_pref
    assert "Türkçe" in pack_pref, pack_pref
    # Tercih yalnızca global; her projenin bloğunda görünür (proje izolasyonundan bağımsız).
    pack_b = s.build_context_pack(
        s.ensure_project(os.path.join(tmp, "ProjeB")), query_text="x"
    )
    assert "[3b] KULLANICI TERCİHLERİ" in pack_b, pack_b

    # 19) list_memories: pinned bilgisiyle listeler (panel için)
    lst = s.list_memories(p1)
    assert lst and all("pinned" in m and "kind" in m for m in lst), lst[:2]
    assert any(m["pinned"] == 1 for m in lst), "pinned intent listede olmalı"

    # 20) Hibrit arama: parafraz (FTS bulamaz) vektörle bulunur.
    p3 = s.ensure_project(os.path.join(tmp, "ProjeFaz3"))
    para = s.add_reply(p3, "Flappy Bird klonu Pygame ile yazıldı.")
    other = s.add_reply(p3, "Veritabanı şeması güncellendi.")
    assert s.set_embedding(para, [1.0, 0.0, 0.0], "test-model") is True
    assert s.set_embedding(other, [0.0, 1.0, 0.0], "test-model") is True
    assert s.embedding_stats(p3) == {"total": 2, "embedded": 2}, s.embedding_stats(p3)
    assert s.pending_embeddings("test-model", project_id=p3) == []
    # FTS tek başına "kuş oyunu" parafrazını bulamaz (ortak token yok):
    assert s.search(p3, "kuş oyunu", limit=5) == [], s.search(p3, "kuş oyunu")
    # Hibrit (sorgu vektörü verilince) parafrazı yakalar:
    hyb = s.search_hybrid(p3, "kuş oyunu", query_vector=[1.0, 0.0, 0.0], limit=5)
    assert hyb and hyb[0]["id"] == para, hyb
    # Sorgu vektörü yoksa FTS5-only'ye düşer (zarif bozulma):
    assert s.search_hybrid(p3, "kuş oyunu", query_vector=None, limit=5) == []

    # 21) Budama: eski + use_count=0 + pinned=0 ham anı silinir; pinned/gerçek KORUNUR.
    old = s.add_reply(p3, "çok eski ham yanıt")
    with s._lock:
        s._conn.execute(
            "UPDATE memories SET created_at='2000-01-01 00:00:00' WHERE id=?", (old,)
        )
        s._conn.commit()
    kept_fact = s.add_fact(p3, "Kalıcı gerçek budanmamalı.")
    s.add_intent(p3, "pinned hedef")
    pruned = s.prune(30)
    assert pruned >= 1, pruned
    remaining_ids = {m["id"] for m in s.list_memories(p3)}
    assert old not in remaining_ids, "eski ham anı budanmalı"
    assert kept_fact in remaining_ids, "gerçek budanmamalı"
    assert s.get_intents(p3), "pinned intent budanmamalı"

    # 22) Export / import round-trip (taşınabilir yedek)
    exported = s.export_project(p3)
    assert exported and exported["brief"] == "" and exported["memories"], exported
    tgt = s.ensure_project(os.path.join(tmp, "ProjeImport"))
    rep_imp = s.import_project(tgt, exported)
    assert rep_imp["memories"] == len(exported["memories"]), rep_imp
    imported = s.list_memories(tgt)
    assert len(imported) == len(exported["memories"]), (len(imported), len(exported))
    assert any("Flappy Bird" in m["content"] for m in imported), imported

    # 23) Bakım: integrity_check + VACUUM + db boyutu
    assert s.integrity_ok() is True
    assert s.vacuum() is True
    assert s.db_size_bytes() > 0

    # 24) Göç: v1 şemasındaki DB v2'ye yükseltilir (kolonlar eklenir, veri korunur).
    v1 = os.path.join(tmp, "v1.db")
    raw = sqlite3.connect(v1)
    raw.executescript(
        """
        CREATE TABLE schema_version(version INTEGER NOT NULL);
        INSERT INTO schema_version(version) VALUES (1);
        CREATE TABLE projects(id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL,
            path_key TEXT NOT NULL UNIQUE, name TEXT, created_at TEXT, updated_at TEXT,
            brief TEXT, brief_updated_at TEXT);
        CREATE TABLE steps(id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL
            REFERENCES projects(id) ON DELETE CASCADE, step_no INTEGER, title TEXT,
            prompt TEXT, status TEXT, result_summary TEXT, started_at TEXT, finished_at TEXT);
        CREATE TABLE memories(id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER
            REFERENCES projects(id) ON DELETE CASCADE, kind TEXT NOT NULL, role TEXT,
            content TEXT NOT NULL, importance INTEGER DEFAULT 1, pinned INTEGER DEFAULT 0,
            step_no INTEGER, created_at TEXT, last_used_at TEXT, use_count INTEGER DEFAULT 0);
        """
    )
    raw.commit()
    raw.close()
    migrated = MemoryStore(v1)
    cols = {r["name"] for r in migrated._conn.execute("PRAGMA table_info(memories)")}
    assert {"embedding", "vec_model", "vec_updated_at"} <= cols, cols
    ver_m = migrated._conn.execute(
        "SELECT version FROM schema_version"
    ).fetchone()["version"]
    assert ver_m == _SCHEMA_VERSION, ver_m
    # Göç sonrası yazma/okuma çalışmalı
    mp = migrated.ensure_project(os.path.join(tmp, "ProjeMig"))
    migrated.add_reply(mp, "göç sonrası anı")
    assert migrated.list_memories(mp), "göç sonrası okuma çalışmalı"
    migrated.close()

    # 25) FAZ D: üretim planı — yaz/oku/ilerleme/tek-aktif/silme + [0] bloğu
    p5 = s.ensure_project(os.path.join(tmp, "ProjePlan"))
    assert s.get_plan(p5) is None, "plansız projede plan yok"
    steps5 = [
        {"no": 1, "title": "Arayüz", "scope": "İskelet", "deliverable": "index.html"},
        {"no": 2, "title": "Mantık", "scope": "Veri", "deliverable": "app.py"},
        {"no": 3, "title": "Entegrasyon", "scope": "Bağla", "deliverable": "main.py"},
    ]
    assert s.set_plan(p5, "blog sitesi", 3, steps5) is not None
    plan5 = s.get_plan(p5)
    assert plan5["parts"] == 3 and plan5["current_part"] == 1, plan5
    assert len(plan5["steps"]) == 3, plan5["steps"]
    assert plan5["goal"] == "blog sitesi", plan5["goal"]
    # FIX-3: yarım geliştirme listesi — aktif ve current_part < parts olanlar görünür.
    yarim5 = [k for k in s.list_active_plans() if k.get("name") == "ProjePlan"]
    assert len(yarim5) == 1 and yarim5[0]["current_part"] == 1 and yarim5[0]["parts"] == 3, yarim5
    # [0] bloğu bağlam paketinde görünür ve satır imi doğru parçayı gösterir
    pack5 = s.build_context_pack(p5)
    assert "[0] ÜRETİM PLANI" in pack5, pack5
    assert "Sıradaki: PARÇA 1/3" in pack5, pack5
    assert "-> 1) Arayüz" in pack5, pack5
    # ilerleme: 2 → 3 → bitti (None)
    assert s.advance_plan(p5) == 2
    assert s.get_plan(p5)["current_part"] == 2
    assert s.advance_plan(p5) == 3
    # FIX-3: current_part == parts iken listede YOK (bitmiş sayılır).
    assert not [k for k in s.list_active_plans() if k.get("name") == "ProjePlan"], "current==parts bitmiş sayılır"
    assert s.advance_plan(p5) is None, "son parça sonrası None (bitti)"
    assert s.get_plan(p5) is None, "biten plan artık aktif değil"
    # FIX-3: biten plan listeden de düşer.
    assert not [k for k in s.list_active_plans() if k.get("name") == "ProjePlan"], "biten plan listede olmamalı"
    # tek aktif plan: yenisi eskiyi kapatır
    assert s.set_plan(p5, "birinci iş", 2, steps5[:2])
    assert s.set_plan(p5, "ikinci iş", 3, steps5)
    pactive = s.get_plan(p5)
    assert pactive["goal"] == "ikinci iş", pactive
    # clear_plan + geçersiz proje
    assert s.clear_plan(p5) is True
    assert s.get_plan(p5) is None
    assert s.get_plan(999999) is None, "geçersiz proje id'sinde plan yok"
    # parts clamp: 0 → 1; 99 → 12 (adım sayısıyla sınırlı: 12 verilirse 12 adım)
    assert s.set_plan(p5, "clamp alt", 0, steps5[:1])
    assert s.get_plan(p5)["parts"] == 1
    steps12 = [
        {"no": i, "title": "adım %d" % i, "scope": "", "deliverable": ""}
        for i in range(1, 15)
    ]
    assert s.set_plan(p5, "clamp üst", 99, steps12)
    assert s.get_plan(p5)["parts"] == 12
    assert len(s.get_plan(p5)["steps"]) == 12
    assert s.set_plan(p5, "boş adım yok", 3, []) is None, "steps boşsa yazma"
    s.clear_plan(p5)

    s.close()
    print("[OK] memory_store self-test geçti (şema, izolasyon, intent/pinned, FTS, adım, "
          "kalıcılık, anlatım bloğu/bütçe/dedupe, damıtma yazıcıları, Faz 3: tercihler/"
          "hibrit arama/budama/export-import/bakım/göç, FAZ D: üretim planı).")


if __name__ == "__main__":
    _self_test()
