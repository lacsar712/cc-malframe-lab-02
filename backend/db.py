# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("MALFRAME_DATA") or "/data")
DB_PATH = DATA / "malframe.sqlite3"

SCHEMA = """

CREATE TABLE IF NOT EXISTS sample_inbound(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sample_tag TEXT NOT NULL,
  blob_kind TEXT NOT NULL,
  size_bytes REAL NOT NULL,
  fixture_path TEXT,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS frame_parse(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  frame_no TEXT NOT NULL,
  sample_tag TEXT NOT NULL,
  magic_hex TEXT NOT NULL,
  payload_len REAL NOT NULL,
  observed_len REAL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS inflate_job(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_no TEXT NOT NULL,
  frame_no TEXT NOT NULL,
  algo TEXT NOT NULL,
  ratio REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS archive_expand(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  arc_no TEXT NOT NULL,
  job_no TEXT NOT NULL,
  inner_count REAL NOT NULL,
  depth REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS checksum_verify(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chk_no TEXT NOT NULL,
  arc_no TEXT NOT NULL,
  algo TEXT NOT NULL,
  expect_hex TEXT NOT NULL,
  got_hex TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS fight_report(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rpt_no TEXT NOT NULL,
  chk_no TEXT NOT NULL,
  score REAL NOT NULL,
  verdict TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS release_sign(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rel_no TEXT NOT NULL,
  rpt_no TEXT NOT NULL,
  signer TEXT NOT NULL,
  seal TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);

-- FRM-TRUNC 定长口径：帧→解压正式挂靠边（账实对账边表）
CREATE TABLE IF NOT EXISTS inflate_edge(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  frame_no TEXT NOT NULL,
  job_no TEXT NOT NULL,
  edge_state TEXT NOT NULL DEFAULT 'bound',
  edge_torn INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT,
  UNIQUE(frame_no)
);

-- FRM-TRUNC 并发排他：同帧只允许一个正式解压赢家（frame_no 主键即排他锁）
CREATE TABLE IF NOT EXISTS frame_claim(
  frame_no TEXT PRIMARY KEY,
  job_no TEXT NOT NULL,
  actor TEXT,
  created_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_inflate_edge_job ON inflate_edge(job_no);
CREATE INDEX IF NOT EXISTS idx_inflate_job_frame ON inflate_job(frame_no);
CREATE INDEX IF NOT EXISTS idx_archive_job ON archive_expand(job_no);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    # 多线程（Waitress threads=8 / 测试线程）下让写锁等待而不是立刻 database is locked
    conn.execute("PRAGMA busy_timeout=6000")
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _backfill_observed(conn: sqlite3.Connection) -> None:
    """老库迁移：为缺 observed_len 的帧行按关联试档字节回填“实测收到负载字节”。

    口径：MF01 帧文件去掉 8 字节帧头后的实际字节数（对 truncated.bin 即 0）。
    """
    rows = conn.execute(
        "SELECT f.id AS id, f.frame_no AS frame_no, f.sample_tag AS sample_tag, "
        "s.fixture_path AS fixture_path FROM frame_parse f "
        "LEFT JOIN sample_inbound s ON s.sample_tag = f.sample_tag "
        "WHERE f.observed_len IS NULL"
    ).fetchall()
    for r in rows:
        observed = None
        fp = r["fixture_path"]
        if fp:
            try:
                blob = Path(fp).read_bytes()
                if len(blob) >= 8 and blob[:4] == b"MF01":
                    observed = float(max(0, len(blob) - 8))
            except OSError:
                observed = None
        if observed is None:
            # 无字节可测：沿用帧册自身的截断标记，保守记 0（长度域口径仍以 payload_len 为声明）
            st = conn.execute("SELECT status FROM frame_parse WHERE id=?", (r["id"],)).fetchone()
            if st and "截断" in str(st["status"] or ""):
                observed = 0.0
        if observed is not None:
            conn.execute("UPDATE frame_parse SET observed_len=? WHERE id=?", (observed, r["id"]))


def _migrate(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "frame_parse")
    if cols and "observed_len" not in cols:
        conn.execute("ALTER TABLE frame_parse ADD COLUMN observed_len REAL")
    _backfill_observed(conn)


def ensure_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
