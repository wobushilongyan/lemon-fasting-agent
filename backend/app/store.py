"""数据仓库层（MySQL 8.0）。

独立数据服务：业务表全部落在 MySQL 8.0，
本模块就是它的 DAO 层。线上还会叠加 Milvus（稠密向量）+ ElasticSearch（稀疏）
+ Redis（会话缓存），这里用 numpy 稠密余弦 + 关键词倒排做检索侧替代，
二路 RRF 融合，链路与线上一致。

实现约定：
- 只依赖 pymysql，不做多后端抽象，保持单一实现路径；
- 连接按线程缓存（threading.local），FastAPI 的线程池里每线程复用一条连接；
- SQL 统一用 ``?`` 占位，交给驱动前转成 ``%s``，避免代码里到处写方言；
- DDL 幂等（CREATE TABLE IF NOT EXISTS），库不存在时自动建库。
"""
from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

import pymysql

DATA_DIR = Path(__file__).resolve().parent / "data"
_LOCK = threading.Lock()


@dataclass
class Recipe:
    id: int
    name: str
    meal_type: int
    kcal: int
    portion: str
    tags: list[str]


@dataclass
class KbChild:
    child_id: int
    parent_id: int
    content: str
    keywords: list[str]


@dataclass
class KbParent:
    parent_id: int
    title: str
    category: str
    content: str


def _load_json(name: str) -> dict[str, Any]:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# 连接适配层：把 sqlite3 / pymysql 的差异收口在这里
# --------------------------------------------------------------------------
class _Cursor:
    """统一游标：fetchone/fetchall 一律返回 dict，支持 ``row["col"]`` 与 ``dict(row)``。"""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def fetchone(self) -> dict[str, Any] | None:
        row = self._raw.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._raw.fetchall()]

    def __iter__(self):
        for r in self._raw:
            yield dict(r)


class _Conn:
    """统一连接：``with conn`` 退出时 commit/rollback，execute 自动转换占位符。"""

    def __init__(self, raw: Any, *, persistent: bool = True) -> None:
        self._raw = raw
        self._persistent = persistent

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("?", "%s")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _Cursor:
        # 注意 pymysql 的 cursor.execute 返回 rowcount（int），必须先把游标存下来；
        # 无参数时要传 None，否则 pymysql 会把 () 当成参数序列去做格式化
        cur = self._raw.cursor()
        cur.execute(self._sql(sql), tuple(params) or None)
        return _Cursor(cur)

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> _Cursor:
        cur = self._raw.cursor()
        cur.executemany(self._sql(sql), [tuple(p) for p in seq])
        return _Cursor(cur)

    def executescript(self, script: str) -> None:
        cur = self._raw.cursor()
        for stmt in script.split(";"):
            if stmt.strip():
                cur.execute(stmt)

    def __enter__(self) -> "_Conn":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self._raw.commit()
        else:
            self._raw.rollback()
        # 线程缓存连接不能在语句结束时关闭
        if not self._persistent:
            self._raw.close()


# --------------------------------------------------------------------------
# 食谱库
# --------------------------------------------------------------------------
class RecipeRepo:
    def __init__(self, store: "Store | None" = None) -> None:
        rows = store.fetch_recipes() if store is not None else []
        source = rows or _load_json("recipes.json")["recipes"]
        self._recipes: dict[int, Recipe] = {r["id"]: Recipe(**r) for r in source}

    def all(self) -> list[Recipe]:
        return list(self._recipes.values())

    def get(self, recipe_id: int) -> Recipe | None:
        return self._recipes.get(recipe_id)

    def by_meal(self, meal_type: int) -> list[Recipe]:
        return [r for r in self._recipes.values() if r.meal_type == meal_type]

    def filter_out(self, tags_blacklist: set[str]) -> list[Recipe]:
        """黑名单硬过滤：NOT IN 排除，模型根本拿不到这些菜品。"""
        if not tags_blacklist:
            return self.all()
        return [r for r in self._recipes.values() if not (set(r.tags) & tags_blacklist)]


# --------------------------------------------------------------------------
# 知识库（父子块）
# --------------------------------------------------------------------------
class KbRepo:
    def __init__(self, store: "Store | None" = None) -> None:
        parents, children = (store.fetch_kb() if store is not None else ([], []))
        if not children:
            raw = _load_json("kb.json")
            parents, children = raw["parents"], []

        self.parents: dict[int, KbParent] = {}
        self.children: list[KbChild] = []
        if children:
            # DB 形态：父子块已经拍平
            for p in parents:
                self.parents[p["parent_id"]] = KbParent(
                    parent_id=p["parent_id"], title=p["title"], category=p["category"], content=p["content"]
                )
            self.children = [KbChild(**c) for c in children]
        else:
            for p in parents:
                texts = []
                for c in p["children"]:
                    self.children.append(
                        KbChild(
                            child_id=c["child_id"],
                            parent_id=p["parent_id"],
                            content=c["content"],
                            keywords=c["keywords"],
                        )
                    )
                    texts.append(c["content"])
                self.parents[p["parent_id"]] = KbParent(
                    parent_id=p["parent_id"],
                    title=p["title"],
                    category=p["category"],
                    content="\n".join(texts),
                )
        self._build_dense_index()

    # --- 稠密侧：字符 + 词级混合哈希向量（离线版 bge-m3 的替身） ---
    def _embed(self, text: str, dim: int = 512) -> np.ndarray:
        vec = np.zeros(dim, dtype=np.float32)
        tokens = list(self._tokenize(text))
        for tok in tokens:
            h = 0
            for ch in tok:
                h = (h * 131 + ord(ch)) & 0xFFFFFFFF
            vec[h % dim] += 1.0
        norm = np.linalg.norm(vec)
        return vec / norm if norm else vec

    @staticmethod
    def _tokenize(text: str) -> Iterable[str]:
        import re

        text = re.sub(r"\s+", "", text.lower())
        for m in re.finditer(r"[a-z0-9:]+", text):
            yield m.group(0)
        # 中文：单字 + 相邻二字，粗糙但足以表达语义相近度
        han = re.findall(r"[一-鿿]", text)
        yield from han
        yield from ("".join(han[i : i + 2]) for i in range(len(han) - 1))

    def _build_dense_index(self) -> None:
        self._child_vecs = np.stack([self._embed(f"{c.content}{''.join(c.keywords)}") for c in self.children])

    def dense_search(self, query: str, top_k: int = 6, min_score: float = 0.18) -> list[tuple[KbChild, float]]:
        q = self._embed(query)
        scores = self._child_vecs @ q
        idx = np.argsort(-scores)[:top_k]
        # 相似度下限：哈希向量对完全无关的句子也会给出小正值，必须设门槛，
        # 否则「宇宙飞船怎么造」也会召回孕期知识（线上 Lucene/Milvus 同样需要 score 阈值）
        return [(self.children[i], float(scores[i])) for i in idx if scores[i] >= min_score]

    def keyword_search(self, query: str, top_k: int = 6) -> list[tuple[KbChild, float]]:
        hits: list[tuple[KbChild, float]] = []
        for c in self.children:
            score = sum(1.0 for kw in c.keywords if kw and kw in query)
            if score > 0:
                hits.append((c, score))
        hits.sort(key=lambda x: -x[1])
        return hits[:top_k]

    def hybrid_search(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        """RRF 融合 + 按父块回填的混合检索与重排。

        RRF = Σ 1/(k + rank)，k 取 60 是行业常见经验值。
        注意：融合分只用于排序，同名分（并列）时需要补一个语义相似度副键，
        否则纯关键词命中会把语义更贴近的条目挤下去。
        """
        dense = self.dense_search(query, top_k=6)
        sparse = self.keyword_search(query, top_k=6)
        dense_score = {c.child_id: s for c, s in dense}
        by_id = {c.child_id: c for c, _ in dense + sparse}

        rank_dense = {c.child_id: i for i, (c, _) in enumerate(dense)}
        rank_sparse = {c.child_id: i for i, (c, _) in enumerate(sparse)}
        K = 60
        fused: list[tuple[KbChild, float]] = []
        for cid, child in by_id.items():
            score = 0.0
            if cid in rank_dense:
                score += 1.0 / (K + rank_dense[cid] + 1)
            if cid in rank_sparse:
                score += 1.0 / (K + rank_sparse[cid] + 1) * 1.6
            # 副键：语义相似度，用于同分时区分「关键词碰巧命中」与「真正相关」
            fused.append((child, score + dense_score.get(cid, 0.0) * 0.15))
        fused.sort(key=lambda x: -x[1])

        # 父块去重回填
        results: list[dict[str, Any]] = []
        seen_parents: set[int] = set()
        for child, score in fused:
            if child.parent_id in seen_parents:
                continue
            seen_parents.add(child.parent_id)
            parent = self.parents[child.parent_id]
            results.append(
                {
                    "parent_id": parent.parent_id,
                    "title": parent.title,
                    "category": parent.category,
                    "content": parent.content,
                    "hit_child": child.content,
                    "score": round(score, 5),
                }
            )
            if len(results) >= top_k:
                break
        return results


# --------------------------------------------------------------------------
# 安全规则
# --------------------------------------------------------------------------
class SafetyRepo:
    def __init__(self, store: "Store | None" = None) -> None:
        rules, markers = (store.fetch_safety() if store is not None else (None, None))
        if rules is None:
            raw = _load_json("safety_rules.json")
            rules = raw["rules"]
            markers = {
                "self_markers": raw["self_markers"],
                "third_party_markers": raw["third_party_markers"],
                "past_markers": raw["past_markers"],
                "hypothetical_markers": raw["hypothetical_markers"],
            }
        self.rules = rules
        self.self_markers = markers.get("self_markers", [])
        self.third_party_markers = markers.get("third_party_markers", [])
        self.past_markers = markers.get("past_markers", [])
        self.hypothetical_markers = markers.get("hypothetical_markers", [])


# --------------------------------------------------------------------------
# DDL：业务表 + 字典数据表
# --------------------------------------------------------------------------
COMMON_TABLES = {
    "plan_main": """
        plan_no VARCHAR(32) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL,
        scheme VARCHAR(16) NOT NULL,
        start_date VARCHAR(10) NOT NULL,
        end_date VARCHAR(10) NOT NULL,
        total_kcal INT NOT NULL,
        status INT NOT NULL DEFAULT 1,
        version INT NOT NULL DEFAULT 1,
        request_id VARCHAR(64) NOT NULL UNIQUE,
        degraded INT NOT NULL DEFAULT 0,
        created_at VARCHAR(19) NOT NULL
    """,
    "plan_day_detail": """
        id {pk},
        plan_no VARCHAR(32) NOT NULL,
        day_index INT NOT NULL,
        meal_type INT NOT NULL,
        recipe_id INT NOT NULL,
        portion VARCHAR(200) NOT NULL,
        kcal INT NOT NULL,
        eat_window VARCHAR(20) NOT NULL
    """,
    "chat_message": """
        id {pk},
        session_id VARCHAR(64) NOT NULL,
        role VARCHAR(16) NOT NULL,
        content TEXT NOT NULL,
        created_at VARCHAR(19) NOT NULL
    """,
    "chat_slot": """
        session_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL,
        slots TEXT NOT NULL,
        updated_at VARCHAR(19) NOT NULL
    """,
    "safety_hit_log": """
        id {pk},
        session_id VARCHAR(64) NOT NULL,
        rule_id INT NOT NULL,
        user_query VARCHAR(300) NOT NULL,
        hit_stage INT NOT NULL,
        handoff_flag INT NOT NULL,
        created_at VARCHAR(19) NOT NULL
    """,
    "handoff_ticket": """
        ticket_id VARCHAR(32) PRIMARY KEY,
        session_id VARCHAR(64) NOT NULL,
        risk_level INT NOT NULL,
        status INT NOT NULL DEFAULT 0,
        reply_content TEXT,
        created_at VARCHAR(19) NOT NULL
    """,
    "agent_task": """
        task_id VARCHAR(32) PRIMARY KEY,
        request_id VARCHAR(64) NOT NULL UNIQUE,
        task_type VARCHAR(32) NOT NULL,
        status INT NOT NULL DEFAULT 0,
        result_ref VARCHAR(64),
        cost_ms INT,
        created_at VARCHAR(19) NOT NULL
    """,
    "recipe": """
        id INT PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        meal_type INT NOT NULL,
        kcal INT NOT NULL,
        portion VARCHAR(200) NOT NULL,
        tags TEXT NOT NULL
    """,
    "kb_parent": """
        parent_id INT PRIMARY KEY,
        title VARCHAR(200) NOT NULL,
        category VARCHAR(50) NOT NULL,
        content TEXT NOT NULL
    """,
    "kb_child": """
        child_id INT PRIMARY KEY,
        parent_id INT NOT NULL,
        content TEXT NOT NULL,
        keywords TEXT NOT NULL
    """,
    "safety_rule": """
        rule_id INT PRIMARY KEY,
        rule_name VARCHAR(100) NOT NULL,
        risk_level INT NOT NULL,
        action INT NOT NULL,
        keywords TEXT NOT NULL,
        category VARCHAR(50) NOT NULL
    """,
    "safety_marker": """
        kind VARCHAR(32) NOT NULL,
        marker VARCHAR(50) NOT NULL,
        PRIMARY KEY (kind, marker)
    """,
}

EXTRA_DDL = [
    "CREATE INDEX idx_plan_day ON lemon_plan_day_detail(plan_no, day_index)",
    "CREATE INDEX idx_chat_session ON lemon_chat_message(session_id, id)",
    "CREATE INDEX idx_kb_child_parent ON lemon_kb_child(parent_id)",
]


def _schema() -> str:
    lines = [f"CREATE TABLE IF NOT EXISTS lemon_{name} ({body.format(pk='INT AUTO_INCREMENT PRIMARY KEY')})"
             for name, body in COMMON_TABLES.items()]
    return ";\n".join(lines) + ";"


class Store:
    def __init__(self, conf: dict[str, Any], *, seed: bool = True) -> None:
        self.conf = conf
        self._local = threading.local()
        self._init_schema()
        if seed:
            self.seed_reference_data()

    # ---------------- 连接 ----------------
    def _conn(self) -> _Conn:
        raw = getattr(self._local, "raw", None)
        if raw is None or not getattr(raw, "open", False):
            raw = pymysql.connect(
                host=self.conf.get("host", "127.0.0.1"),
                port=int(self.conf.get("port", 3306)),
                user=self.conf.get("user", "root"),
                password=self.conf.get("password", ""),
                database=self.conf.get("database", "lemon_fasting"),
                charset="utf8mb4",
                collation="utf8mb4_unicode_ci",
                cursorclass=pymysql.cursors.DictCursor,
                autocommit=False,
                connect_timeout=8,
                read_timeout=60,
                write_timeout=60,
            )
            self._local.raw = raw
        return _Conn(raw)

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(_schema())
            for stmt in EXTRA_DDL:
                existing = conn.execute(
                    "SELECT COUNT(*) c FROM information_schema.statistics "
                    "WHERE table_schema = DATABASE() AND index_name = %s",
                    (stmt.split(" ON ")[0].split()[-1],),
                ).fetchone()
                if existing and existing["c"]:
                    continue
                conn.execute(stmt)

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ---------------- 字典数据（食谱 / 知识库 / 规则） ----------------
    def seed_reference_data(self) -> None:
        """把 JSON 种子数据灌进库；库里已有数据时直接跳过（幂等）。"""
        recipes = _load_json("recipes.json")["recipes"]
        kb = _load_json("kb.json")
        safety = _load_json("safety_rules.json")

        with self._conn() as conn:
            exists = conn.execute("SELECT COUNT(*) c FROM lemon_recipe").fetchone()
            if not (exists and exists["c"]):
                conn.executemany(
                    "INSERT INTO lemon_recipe (id, name, meal_type, kcal, portion, tags) VALUES (?,?,?,?,?,?)",
                    [
                        (r["id"], r["name"], r["meal_type"], r["kcal"], r["portion"],
                         json.dumps(r["tags"], ensure_ascii=False))
                        for r in recipes
                    ],
                )

            kb_count = conn.execute("SELECT COUNT(*) c FROM lemon_kb_child").fetchone()
            if not (kb_count and kb_count["c"]):
                parent_rows, child_rows = [], []
                for p in kb["parents"]:
                    child_rows.extend(
                        (c["child_id"], p["parent_id"], c["content"], json.dumps(c["keywords"], ensure_ascii=False))
                        for c in p["children"]
                    )
                    parent_rows.append(
                        (p["parent_id"], p["title"], p["category"], "\n".join(c["content"] for c in p["children"]))
                    )
                conn.executemany(
                    "INSERT INTO lemon_kb_parent (parent_id, title, category, content) VALUES (?,?,?,?)", parent_rows
                )
                conn.executemany(
                    "INSERT INTO lemon_kb_child (child_id, parent_id, content, keywords) VALUES (?,?,?,?)", child_rows
                )

            rule_count = conn.execute("SELECT COUNT(*) c FROM lemon_safety_rule").fetchone()
            if not (rule_count and rule_count["c"]):
                conn.executemany(
                    "INSERT INTO lemon_safety_rule (rule_id, rule_name, risk_level, action, keywords, category) "
                    "VALUES (?,?,?,?,?,?)",
                    [
                        (r["rule_id"], r["rule_name"], r["risk_level"], r["action"],
                         json.dumps(r["keywords"], ensure_ascii=False), r["category"])
                        for r in safety["rules"]
                    ],
                )
                marker_rows = [
                    (kind, marker)
                    for kind in ("self_markers", "third_party_markers", "past_markers", "hypothetical_markers")
                    for marker in safety[kind]
                ]
                conn.executemany(
                    "INSERT INTO lemon_safety_marker (kind, marker) VALUES (?,?)", marker_rows
                )

    def fetch_recipes(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, name, meal_type, kcal, portion, tags FROM lemon_recipe ORDER BY id"
            ).fetchall()
        return [{**r, "tags": json.loads(r["tags"] or "[]")} for r in rows]

    def fetch_kb(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        with self._conn() as conn:
            parents = conn.execute(
                "SELECT parent_id, title, category, content FROM lemon_kb_parent ORDER BY parent_id"
            ).fetchall()
            children = conn.execute(
                "SELECT child_id, parent_id, content, keywords FROM lemon_kb_child ORDER BY child_id"
            ).fetchall()
        return parents, [{**c, "keywords": json.loads(c["keywords"] or "[]")} for c in children]

    def fetch_safety(self) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
        with self._conn() as conn:
            rules = conn.execute(
                "SELECT rule_id, rule_name, risk_level, action, keywords, category "
                "FROM lemon_safety_rule ORDER BY rule_id"
            ).fetchall()
            markers = conn.execute("SELECT kind, marker FROM lemon_safety_marker").fetchall()
        if not rules:
            return [], {}
        grouped: dict[str, list[str]] = {k: [] for k in
                                        ("self_markers", "third_party_markers", "past_markers", "hypothetical_markers")}
        for m in markers:
            grouped.setdefault(m["kind"], []).append(m["marker"])
        return [{**r, "keywords": json.loads(r["keywords"] or "[]")} for r in rules], grouped

    # ---------------- 计划 ----------------
    def find_plan_by_request(self, request_id: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute("SELECT plan_no FROM lemon_plan_main WHERE request_id = ?", (request_id,)).fetchone()
        return row["plan_no"] if row else None

    def save_plan(
        self,
        *,
        plan_no: str,
        user_id: str,
        scheme: str,
        start_date: str,
        details: list[dict[str, Any]],
        degraded: bool,
        request_id: str,
    ) -> None:
        """details 为扁平的明细行（7 天 × 3 餐 = 21 行），与 lemon_plan_day_detail 一一对应。"""
        day_count = max(d["day_index"] for d in details)
        end_date = (date.fromisoformat(start_date) + timedelta(days=day_count - 1)).isoformat()
        total_kcal = sum(d["kcal"] for d in details)
        with _LOCK, self._conn() as conn:
            conn.execute(
                """INSERT INTO lemon_plan_main
                (plan_no, user_id, scheme, start_date, end_date, total_kcal, status, version, request_id, degraded, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (plan_no, user_id, scheme, start_date, end_date, total_kcal, 1, 1, request_id, int(degraded), self._now()),
            )
            conn.executemany(
                """INSERT INTO lemon_plan_day_detail (plan_no, day_index, meal_type, recipe_id, portion, kcal, eat_window)
                VALUES (?,?,?,?,?,?,?)""",
                [
                    (plan_no, d["day_index"], d["meal_type"], d["recipe_id"], d["portion"], d["kcal"], d["eat_window"])
                    for d in details
                ],
            )

    def load_plan(self, plan_no: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            return conn.execute(
                "SELECT * FROM lemon_plan_day_detail WHERE plan_no = ? ORDER BY day_index, meal_type", (plan_no,)
            ).fetchall()

    def get_plan_main(self, plan_no: str) -> dict[str, Any]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM lemon_plan_main WHERE plan_no = ?", (plan_no,)).fetchone()
        if row is None:
            raise KeyError(f"计划不存在: {plan_no}")
        return row

    # ---------------- 对话 ----------------
    def add_message(self, session_id: str, role: str, content: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO lemon_chat_message (session_id, role, content, created_at) VALUES (?,?,?,?)",
                (session_id, role, content, self._now()),
            )

    def recent_messages(self, session_id: str, limit: int = 6) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT role, content FROM lemon_chat_message WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return list(reversed(rows))

    def upsert_slots(self, session_id: str, user_id: str, slots: dict[str, Any]) -> None:
        payload = json.dumps(slots, ensure_ascii=False)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO lemon_chat_slot (session_id, user_id, slots, updated_at) VALUES (?,?,?,?) "
                "ON DUPLICATE KEY UPDATE slots = VALUES(slots), updated_at = VALUES(updated_at)",
                (session_id, user_id, payload, self._now()),
            )

    def get_slots(self, session_id: str) -> dict[str, Any]:
        with self._conn() as conn:
            row = conn.execute("SELECT slots FROM lemon_chat_slot WHERE session_id = ?", (session_id,)).fetchone()
        return json.loads(row["slots"]) if row else {}

    # ---------------- 护栏 ----------------
    def log_safety_hit(self, session_id: str, rule_id: int, query: str, stage: int, handoff: bool) -> None:
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO lemon_safety_hit_log (session_id, rule_id, user_query, hit_stage, handoff_flag, created_at)
                VALUES (?,?,?,?,?,?)""",
                (session_id, rule_id, query, stage, int(handoff), self._now()),
            )

    def create_ticket(self, session_id: str, risk_level: int) -> str:
        ticket_id = "T" + datetime.now().strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:4].upper()
        with _LOCK, self._conn() as conn:
            conn.execute(
                "INSERT INTO lemon_handoff_ticket (ticket_id, session_id, risk_level, status, created_at) VALUES (?,?,?,?,?)",
                (ticket_id, session_id, risk_level, 0, self._now()),
            )
        return ticket_id

    def list_tickets(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            return conn.execute(
                "SELECT * FROM lemon_handoff_ticket ORDER BY created_at DESC LIMIT 50"
            ).fetchall()

    def stats(self) -> dict[str, Any]:
        with self._conn() as conn:
            plans = conn.execute(
                "SELECT COUNT(*) c, SUM(degraded) d, AVG(total_kcal) k FROM lemon_plan_main"
            ).fetchone()
            hits = conn.execute("SELECT COUNT(*) c, SUM(handoff_flag) h FROM lemon_safety_hit_log").fetchone()
            tickets = conn.execute("SELECT COUNT(*) c FROM lemon_handoff_ticket").fetchone()
            latest = conn.execute(
                "SELECT plan_no, scheme, total_kcal, degraded, created_at FROM lemon_plan_main "
                "ORDER BY created_at DESC, plan_no DESC LIMIT 5"
            ).fetchall()
        # MySQL 的 SUM/AVG 返回 Decimal，统一转成 int/float 再序列化
        plan_count = int(plans["c"] or 0)
        total_avg = float(plans["k"] or 0)
        return {
            "plan_count": plan_count,
            "degraded_count": int(plans["d"] or 0),
            # 主表 total_kcal 是七天总量：先对计划求均值，再除 7 得日均
            "avg_kcal": round(total_avg / 7, 1),
            "avg_total_kcal": round(total_avg, 1),
            "safety_hits": int(hits["c"] or 0),
            "handoff_hits": int(hits["h"] or 0),
            "ticket_count": int(tickets["c"] or 0),
            "recent_plans": latest,
        }


def build_store(settings: Any) -> Store:
    """按配置装配 Store；库不存在时自动建库，表结构 DDL 幂等。"""
    conf = {
        "host": settings.mysql_host,
        "port": settings.mysql_port,
        "user": settings.mysql_user,
        "password": settings.mysql_password,
        "database": settings.mysql_db,
    }
    # 先连到实例上建库（不存在才建），避免首次启动报 Unknown database
    admin = pymysql.connect(
        host=conf["host"], port=conf["port"], user=conf["user"], password=conf["password"],
        charset="utf8mb4", connect_timeout=8, autocommit=True,
    )
    try:
        with admin.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{conf['database']}` "
                "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        admin.close()
    return Store(conf)
