from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app import config
from app.config import DEFAULT_MASTERY_SETTINGS

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS knowledge_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL,
    canonical_key TEXT UNIQUE NOT NULL,
    term TEXT NOT NULL,
    reading TEXT NOT NULL DEFAULT '',
    jlpt_level TEXT NOT NULL DEFAULT '',
    pos TEXT NOT NULL DEFAULT '',
    meaning_zh TEXT NOT NULL DEFAULT '',
    meaning_en TEXT NOT NULL DEFAULT '',
    explanation TEXT NOT NULL DEFAULT '',
    examples_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'manual',
    personal_note TEXT NOT NULL DEFAULT '',

    status TEXT NOT NULL DEFAULT 'unseen',
    proficiency_score REAL NOT NULL DEFAULT 0.0,
    fsrs_stability REAL NOT NULL DEFAULT 0.0,
    fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
    fsrs_state INTEGER NOT NULL DEFAULT 0,
    review_count INTEGER NOT NULL DEFAULT 0,
    correct_count INTEGER NOT NULL DEFAULT 0,
    wrong_count INTEGER NOT NULL DEFAULT 0,
    lapse_count INTEGER NOT NULL DEFAULT 0,
    streak INTEGER NOT NULL DEFAULT 0,
    active_recall_correct INTEGER NOT NULL DEFAULT 0,
    distinct_correct_days INTEGER NOT NULL DEFAULT 0,
    correct_dates_json TEXT NOT NULL DEFAULT '[]',
    last_reviewed_at TEXT DEFAULT NULL,
    next_review_at TEXT DEFAULT NULL,
    mastered_at TEXT DEFAULT NULL,
    encounter_count INTEGER NOT NULL DEFAULT 0,

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ki_type ON knowledge_items(item_type);
CREATE INDEX IF NOT EXISTS idx_ki_level ON knowledge_items(jlpt_level);
CREATE INDEX IF NOT EXISTS idx_ki_status ON knowledge_items(status);
CREATE INDEX IF NOT EXISTS idx_ki_term ON knowledge_items(term);
CREATE INDEX IF NOT EXISTS idx_ki_reading ON knowledge_items(reading);
CREATE INDEX IF NOT EXISTS idx_ki_next_review ON knowledge_items(next_review_at);
CREATE INDEX IF NOT EXISTS idx_ki_source ON knowledge_items(source);

CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_ai TEXT NOT NULL DEFAULT 'manual',
    raw_input TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'processed',
    extracted_item_ids_json TEXT NOT NULL DEFAULT '[]',
    ingest_receipt_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_ai TEXT NOT NULL DEFAULT 'system',
    mode TEXT NOT NULL DEFAULT 'mixed',
    status TEXT NOT NULL DEFAULT 'open',
    total_questions INTEGER NOT NULL DEFAULT 0,
    correct_questions INTEGER NOT NULL DEFAULT 0,
    score_percent REAL DEFAULT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    submitted_at TEXT DEFAULT NULL,
    graded_at TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS exam_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    order_no INTEGER NOT NULL,
    question_type TEXT NOT NULL DEFAULT 'single_choice',
    recall_depth TEXT NOT NULL DEFAULT 'recognition',
    prompt TEXT NOT NULL,
    context_ja TEXT NOT NULL DEFAULT '',
    options_json TEXT NOT NULL DEFAULT '[]',
    correct_answer TEXT NOT NULL DEFAULT '',
    acceptable_answers_json TEXT NOT NULL DEFAULT '[]',
    explanation TEXT NOT NULL DEFAULT '',
    knowledge_item_ids_json TEXT NOT NULL DEFAULT '[]',
    user_answer TEXT DEFAULT NULL,
    is_correct INTEGER DEFAULT NULL,
    score REAL DEFAULT NULL,
    rating INTEGER DEFAULT NULL,
    ai_feedback TEXT NOT NULL DEFAULT '',
    mistake_reason TEXT NOT NULL DEFAULT '',
    graded_by TEXT NOT NULL DEFAULT '',
    graded_at TEXT DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_eq_exam ON exam_questions(exam_id, order_no);

CREATE TABLE IF NOT EXISTS review_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES knowledge_items(id) ON DELETE CASCADE,
    exam_id INTEGER DEFAULT NULL,
    question_id INTEGER DEFAULT NULL,
    source TEXT NOT NULL DEFAULT 'exam',
    rating INTEGER NOT NULL,
    is_correct INTEGER NOT NULL,
    recall_depth TEXT NOT NULL DEFAULT 'recognition',
    prev_status TEXT NOT NULL,
    new_status TEXT NOT NULL,
    prev_stability REAL NOT NULL,
    new_stability REAL NOT NULL,
    prev_proficiency REAL NOT NULL,
    new_proficiency REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rl_item ON review_logs(item_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_rl_reviewed ON review_logs(reviewed_at);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_secret TEXT NOT NULL DEFAULT '',
    client_name TEXT NOT NULL DEFAULT '',
    redirect_uris_json TEXT NOT NULL DEFAULT '[]',
    grant_types_json TEXT NOT NULL DEFAULT '["authorization_code","refresh_token"]',
    response_types_json TEXT NOT NULL DEFAULT '["code"]',
    token_endpoint_auth_method TEXT NOT NULL DEFAULT 'none',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_codes (
    code TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL DEFAULT '',
    code_challenge_method TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'mcp:tools',
    resource TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    access_token TEXT PRIMARY KEY,
    refresh_token TEXT UNIQUE NOT NULL,
    client_id TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'mcp:tools',
    resource TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    refresh_expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    jlpt_level TEXT NOT NULL DEFAULT 'N3',
    focus TEXT NOT NULL DEFAULT 'balanced',
    topic TEXT NOT NULL DEFAULT '',
    source_ai TEXT NOT NULL DEFAULT 'external_ai',
    status TEXT NOT NULL DEFAULT 'in_progress',
    item_ids_json TEXT NOT NULL DEFAULT '[]',
    bridge_item_ids_json TEXT NOT NULL DEFAULT '[]',
    outcomes_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    dialogue_ja TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_lessons_status ON lessons(status, created_at);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    # DELETE journal mode avoids orphaned -wal/-shm files inside SynologyDrive sync folders
    conn.execute("PRAGMA journal_mode = DELETE;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        now = utc_now_iso()
        for key, value in DEFAULT_MASTERY_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), now),
            )
