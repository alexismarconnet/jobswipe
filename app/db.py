"""Accès SQLite."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    other_sources TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    contract TEXT NOT NULL DEFAULT '',
    salary TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    collected_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',      -- new | liked | rejected | removed | purged
    swiped_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_offers_status ON offers(status);

CREATE TABLE IF NOT EXISTS experiences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    sector TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    start TEXT NOT NULL DEFAULT '',
    end TEXT NOT NULL DEFAULT '',
    contract TEXT NOT NULL DEFAULT '',
    missions TEXT NOT NULL DEFAULT '',
    achievements TEXT NOT NULL DEFAULT '',
    skills TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS educations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position INTEGER NOT NULL DEFAULT 0,
    degree TEXT NOT NULL DEFAULT '',
    school TEXT NOT NULL DEFAULT '',
    start TEXT NOT NULL DEFAULT '',
    end TEXT NOT NULL DEFAULT '',
    specialty TEXT NOT NULL DEFAULT '',
    honors TEXT NOT NULL DEFAULT '',
    projects TEXT NOT NULL DEFAULT '',
    certifications TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS applications (
    offer_id INTEGER PRIMARY KEY REFERENCES offers(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending | running | ready | error
    notes TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    output_dir TEXT NOT NULL DEFAULT '',
    files TEXT NOT NULL DEFAULT '{}',          -- JSON {cv, letter, cv_pdf, letter_pdf}
    sent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS application_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',      -- stage | note | interview
    text TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_offer ON application_events(offer_id);

CREATE TABLE IF NOT EXISTS interviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER REFERENCES offers(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT '',
    start TEXT NOT NULL,                     -- AAAA-MM-JJTHH:MM
    duration_min INTEGER NOT NULL DEFAULT 60,
    kind TEXT NOT NULL DEFAULT 'visio',      -- phone | visio | onsite | test
    location TEXT NOT NULL DEFAULT '',
    people TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',        -- '' | positive | negative | waiting
    prep_text TEXT NOT NULL DEFAULT '',
    thanks_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_interviews_start ON interviews(start);

CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    kind TEXT NOT NULL,                      -- workday | smartrecruiters | greenhouse | lever | jsonld | claude | blocked
    config TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_status TEXT NOT NULL DEFAULT '',
    last_message TEXT NOT NULL DEFAULT '',
    last_count INTEGER NOT NULL DEFAULT 0,
    last_checked TEXT NOT NULL DEFAULT '',
    claude_pending INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    message TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS email_seen (
    message_id TEXT PRIMARY KEY,
    subject TEXT NOT NULL DEFAULT '',
    offers INTEGER NOT NULL DEFAULT 0,
    processed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_sources (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    fetched INTEGER NOT NULL DEFAULT 0,
    kept INTEGER NOT NULL DEFAULT 0,
    new INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_conn():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# Colonnes ajoutées après la première version : créées au démarrage si elles manquent.
MIGRATIONS = {
    "offers": {
        "origin": "TEXT NOT NULL DEFAULT ''",   # offres ajoutées à la main : LinkedIn, cooptation…
    },
    "applications": {
        "stage": "TEXT NOT NULL DEFAULT 'to_apply'",
        "sent_at": "TEXT NOT NULL DEFAULT ''",
        "channel": "TEXT NOT NULL DEFAULT ''",
        "contact_name": "TEXT NOT NULL DEFAULT ''",
        "contact_email": "TEXT NOT NULL DEFAULT ''",
        "contact_phone": "TEXT NOT NULL DEFAULT ''",
        "tracking_notes": "TEXT NOT NULL DEFAULT ''",
        "stage_changed_at": "TEXT NOT NULL DEFAULT ''",
        "followup_text": "TEXT NOT NULL DEFAULT ''",
    },
}


def migrate(conn: sqlite3.Connection) -> None:
    for table, columns in MIGRATIONS.items():
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    # ancienne case « Candidature envoyée » -> étape « Envoyée »
    conn.execute("UPDATE applications SET stage = 'sent', sent_at = substr(updated_at, 1, 10), "
                 "stage_changed_at = updated_at WHERE sent = 1 AND stage = 'to_apply'")


def init_db() -> None:
    config.ensure_dirs()
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        migrate(conn)


def rows(cursor) -> list[dict]:
    return [dict(r) for r in cursor.fetchall()]
