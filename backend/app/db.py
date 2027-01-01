import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    BCB_PASSWORD,
    BCB_USERNAME,
    DB_PATH,
    NEON_PASSWORD,
    NEON_USERNAME,
)
from .passwords import hash_password, password_matches

_DB_LOCK = threading.RLock()


def get_conn() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.create_function("is_test", 1, lambda run_uid: int(str(run_uid).startswith("test::")), deterministic=True)
    return conn


_CONN: Optional[sqlite3.Connection] = None


def conn() -> sqlite3.Connection:
    global _CONN
    with _DB_LOCK:
        if _CONN is None:
            _CONN = get_conn()
        return _CONN


@contextmanager
def tx():
    with _DB_LOCK:
        c = conn()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


def init_db() -> None:
    with tx() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_uid TEXT PRIMARY KEY,
                city_url TEXT NOT NULL,
                run_id TEXT NOT NULL,
                epoch INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'CONNECTING',
                starts_at TEXT,
                ends_at TEXT,
                seconds_per_minute INTEGER DEFAULT 9,
                last_n INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_uid TEXT NOT NULL,
                n INTEGER NOT NULL,
                kind TEXT NOT NULL,
                at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                processed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(run_uid, n)
            );

            CREATE TABLE IF NOT EXISTS bank_connections (
                run_uid TEXT NOT NULL,
                bank TEXT NOT NULL,
                name TEXT,
                token TEXT NOT NULL,
                connected INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(run_uid, bank)
            );

            CREATE TABLE IF NOT EXISTS run_documents (
                run_uid TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                issuer TEXT NOT NULL,
                title TEXT,
                effective TEXT,
                replaces TEXT,
                body TEXT,
                withdrawn INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(run_uid, doc_id)
            );

            CREATE TABLE IF NOT EXISTS cases (
                run_uid TEXT NOT NULL,
                case_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                outcome TEXT,
                case_type TEXT DEFAULT 'THEFT',
                caller_customer_id TEXT,
                caller_bank TEXT,
                victim_account_id TEXT,
                reported_account_id TEXT,
                claimed_amount INTEGER DEFAULT 0,
                traced_stolen_amount INTEGER DEFAULT 0,
                frozen_amount INTEGER DEFAULT 0,
                confidence_label TEXT DEFAULT 'MEDIUM',
                uncertainty_reason TEXT DEFAULT '',
                what_would_change TEXT DEFAULT '',
                llm_cost_usd REAL DEFAULT 0.0,
                report_to_bank TEXT DEFAULT '',
                message_to_caller TEXT DEFAULT '',
                involved_banks_json TEXT DEFAULT '[]',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                closed_at TEXT,
                PRIMARY KEY(run_uid, case_id)
            );

            CREATE TABLE IF NOT EXISTS case_messages (
                run_uid TEXT NOT NULL,
                message_id TEXT NOT NULL,
                case_id TEXT,
                bank TEXT NOT NULL,
                customer_id TEXT NOT NULL,
                text_summary TEXT NOT NULL,
                transfer_ref TEXT,
                attachments_json TEXT DEFAULT '[]',
                at TEXT NOT NULL,
                PRIMARY KEY(run_uid, message_id)
            );

            CREATE TABLE IF NOT EXISTS case_steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_uid TEXT NOT NULL,
                case_id TEXT NOT NULL,
                at TEXT NOT NULL,
                step_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                evidence_json TEXT DEFAULT '[]',
                basis_doc TEXT DEFAULT '',
                result_json TEXT DEFAULT '{}',
                uncertainty TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS actions (
                run_uid TEXT NOT NULL,
                action_id TEXT NOT NULL,
                case_id TEXT NOT NULL,
                action_type TEXT NOT NULL,
                account_id TEXT,
                amount INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'INTENT',
                payload_json TEXT NOT NULL,
                result_json TEXT DEFAULT '{}',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(run_uid, action_id)
            );

            CREATE TABLE IF NOT EXISTS freezes (
                run_uid TEXT NOT NULL,
                freeze_id TEXT NOT NULL,
                case_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                bank TEXT NOT NULL,
                amount INTEGER NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                basis_doc TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(run_uid, freeze_id)
            );

            CREATE TABLE IF NOT EXISTS stolen_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_uid TEXT NOT NULL,
                case_id TEXT NOT NULL,
                transfer_ref TEXT NOT NULL,
                from_account TEXT NOT NULL,
                from_bank TEXT NOT NULL,
                to_account TEXT NOT NULL,
                to_bank TEXT NOT NULL,
                tainted_amount INTEGER NOT NULL,
                hop INTEGER NOT NULL DEFAULT 1,
                at TEXT NOT NULL,
                UNIQUE(run_uid, case_id, transfer_ref)
            );

            CREATE TABLE IF NOT EXISTS linked_cases (
                run_uid TEXT NOT NULL,
                criminal_account_id TEXT NOT NULL,
                case_id TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(run_uid, criminal_account_id, case_id)
            );

            CREATE TABLE IF NOT EXISTS officer_corrections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bank TEXT NOT NULL,
                run_uid TEXT NOT NULL,
                case_id TEXT NOT NULL,
                officer_user TEXT NOT NULL,
                wrong_decision TEXT NOT NULL,
                correction_note TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS bank_notices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bank TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS portal_users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                bank TEXT,
                status TEXT NOT NULL DEFAULT 'APPROVED',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS llm_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_uid TEXT NOT NULL,
                case_id TEXT,
                model TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                candidates_tokens INTEGER NOT NULL DEFAULT 0,
                thoughts_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                purpose TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS case_evidence (
                run_uid TEXT NOT NULL,
                case_id TEXT NOT NULL,
                evidence_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                text TEXT DEFAULT '',
                at TEXT NOT NULL,
                PRIMARY KEY(run_uid, case_id, evidence_id)
            );

            CREATE TABLE IF NOT EXISTS bank_policies (
                run_uid TEXT NOT NULL,
                bank TEXT NOT NULL,
                policy_json TEXT NOT NULL,
                PRIMARY KEY(run_uid, bank)
            );

            CREATE TABLE IF NOT EXISTS lab_tests (
                run_uid TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                scene_json TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS account_checks (
                run_uid TEXT NOT NULL,
                account_id TEXT NOT NULL,
                bank TEXT NOT NULL,
                view_type TEXT NOT NULL,
                data_json TEXT NOT NULL,
                checked_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(run_uid, account_id)
            );
            """
        )

        columns = {row["name"] for row in c.execute("PRAGMA table_info(cases)").fetchall()}
        if "caller_accounts_json" not in columns:
            c.execute("ALTER TABLE cases ADD COLUMN caller_accounts_json TEXT NOT NULL DEFAULT '[]'")

        columns = {row["name"] for row in c.execute("PRAGMA table_info(freezes)").fetchall()}
        if "locked_since" not in columns:
            c.execute("ALTER TABLE freezes ADD COLUMN locked_since TEXT NOT NULL DEFAULT ''")
            c.execute("UPDATE freezes SET locked_since = created_at")

        columns = {row["name"] for row in c.execute("PRAGMA table_info(cases)").fetchall()}
        if "victim_name" not in columns:
            c.execute("ALTER TABLE cases ADD COLUMN victim_name TEXT")
            c.execute("ALTER TABLE cases ADD COLUMN payment_count INTEGER NOT NULL DEFAULT 0")

        columns = {row["name"] for row in c.execute("PRAGMA table_info(case_messages)").fetchall()}
        if "reply_text" not in columns:
            c.execute("ALTER TABLE case_messages ADD COLUMN reply_text TEXT NOT NULL DEFAULT ''")
            c.execute("ALTER TABLE case_messages ADD COLUMN intent TEXT NOT NULL DEFAULT ''")

        if "understood_json" not in columns:
            c.execute("ALTER TABLE case_messages ADD COLUMN understood_json TEXT NOT NULL DEFAULT '{}'")

        for username, password, role, bank in (
            (ADMIN_USERNAME, ADMIN_PASSWORD, "ADMIN", None),
            (BCB_USERNAME, BCB_PASSWORD, "BANK", "BCB"),
            (NEON_USERNAME, NEON_PASSWORD, "BANK", "NEON"),
        ):
            known = c.execute("SELECT password_hash FROM portal_users WHERE username = ?", (username,)).fetchone()
            if not known:
                c.execute("INSERT INTO portal_users (username, password_hash, role, bank, status) VALUES (?, ?, ?, ?, 'APPROVED')",
                          (username, hash_password(password), role, bank))
            elif not password_matches(password, known["password_hash"]):  # keeps the status: a suspended bank stays suspended
                c.execute("UPDATE portal_users SET password_hash = ? WHERE username = ?", (hash_password(password), username))
