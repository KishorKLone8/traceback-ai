import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Generator, List, Optional

from app.config import DB_PATH


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    """Context-managed SQLite connection with automatic commit/rollback."""
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Initialize database tables if they do not already exist."""
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                slug TEXT NOT NULL UNIQUE,
                sector TEXT NOT NULL,
                description TEXT NOT NULL,
                center_lat REAL NOT NULL,
                center_lng REAL NOT NULL,
                corridor_radius_km REAL NOT NULL DEFAULT 5.0,
                safe_zones_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'member',
                org_id TEXT NOT NULL,
                webhook_url TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (org_id) REFERENCES organizations(id)
            );

            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                reporter_email TEXT NOT NULL,
                reporter_name TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('lost', 'found')),
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                brand TEXT DEFAULT '',
                primary_color TEXT DEFAULT '',
                secondary_color TEXT DEFAULT '',
                distinguishing_marks TEXT DEFAULT '',
                hidden_forensic_notes TEXT DEFAULT '',
                location_name TEXT NOT NULL,
                zone_id TEXT DEFAULT '',
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                event_time TEXT NOT NULL,
                time_uncertainty_hours REAL NOT NULL DEFAULT 2.0,
                image_filename TEXT DEFAULT '',
                redacted_image_filename TEXT DEFAULT '',
                dhash TEXT DEFAULT '',
                color_hist_json TEXT DEFAULT '[]',
                ai_forensics_json TEXT DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                FOREIGN KEY (org_id) REFERENCES organizations(id)
            );

            CREATE TABLE IF NOT EXISTS matches (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                lost_item_id TEXT NOT NULL,
                found_item_id TEXT NOT NULL,
                total_score REAL NOT NULL,
                visual_score REAL NOT NULL,
                semantic_score REAL NOT NULL,
                spatial_score REAL NOT NULL,
                temporal_score REAL NOT NULL,
                reasoning_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'suggested',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(lost_item_id, found_item_id),
                FOREIGN KEY (lost_item_id) REFERENCES items(id),
                FOREIGN KEY (found_item_id) REFERENCES items(id)
            );

            CREATE TABLE IF NOT EXISTS verifications (
                id TEXT PRIMARY KEY,
                match_id TEXT NOT NULL UNIQUE,
                claimant_email TEXT NOT NULL,
                questions_json TEXT NOT NULL,
                answers_json TEXT DEFAULT '[]',
                evaluation_json TEXT DEFAULT '{}',
                confidence_score REAL DEFAULT 0.0,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                status TEXT NOT NULL DEFAULT 'pending',
                custody_code TEXT DEFAULT '',
                safe_zone_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (match_id) REFERENCES matches(id)
            );

            CREATE TABLE IF NOT EXISTS agent_events (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                item_id TEXT DEFAULT '',
                match_id TEXT DEFAULT '',
                agent_name TEXT NOT NULL,
                step_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                details_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                user_email TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'in_app',
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                match_id TEXT DEFAULT '',
                item_id TEXT DEFAULT '',
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_items_org_kind ON items(org_id, kind, status);
            CREATE INDEX IF NOT EXISTS idx_matches_org ON matches(org_id, total_score DESC);
            CREATE INDEX IF NOT EXISTS idx_events_org ON agent_events(org_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notif_email ON notifications(user_email, created_at DESC);
            """
        )


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return dict(row)


def rows_to_dicts(rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [dict(r) for r in rows]


def parse_json_field(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default
