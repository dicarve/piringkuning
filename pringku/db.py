"""
Utilitas koneksi dan inisialisasi basis data SQLite.

Mendukung lingkungan lokal (instance/pringku.db) maupun serverless Vercel
(/tmp/pringku.db) dengan inisialisasi otomatis yang aman terhadap cold start.
"""

import os
import shutil
import sqlite3
import threading
from pathlib import Path
from flask import current_app, g

_DB_INIT_LOCK = threading.Lock()
_INITIALIZED_DB_IDENTITIES = {}


def _ensure_parent_dir(db_path):
    """Memastikan direktori induk file SQLite ada (aman untuk path relatif maupun /tmp)."""
    if not db_path or db_path == ":memory:":
        return
    parent_dir = os.path.dirname(os.path.abspath(db_path))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)


def _file_identity(abs_path):
    try:
        st = os.stat(abs_path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


def _is_path_initialized(abs_path):
    expected = _INITIALIZED_DB_IDENTITIES.get(abs_path)
    if expected is None:
        return False
    current = _file_identity(abs_path)
    return current is not None and current == expected


def _mark_path_initialized(abs_path):
    ident = _file_identity(abs_path)
    if ident is not None:
        _INITIALIZED_DB_IDENTITIES[abs_path] = ident


def _copy_bundled_db_if_available(app, abs_path):
    """
    Saat berjalan di lingkungan ephemeral (mis. /tmp di Vercel) dan berkas DB belum ada,
    salin berkas SQLite bawaan jika memang ikut dikemas pada deployment.
    """
    if app.config.get("TESTING"):
        return False
    if os.path.exists(abs_path):
        return False

    bundled_path = app.config.get("BUNDLED_DATABASE_PATH")
    if not bundled_path:
        return False

    bundled_abs = os.path.abspath(bundled_path)
    if bundled_abs == abs_path:
        return False
    if os.path.isfile(bundled_abs) and os.path.getsize(bundled_abs) > 0:
        shutil.copy2(bundled_abs, abs_path)
        return True
    return False


def ensure_db_ready(app, seed_demo=True):
    """
    Memastikan berkas SQLite dan skema tabel sudah terinisialisasi.
    Jika berkas SQLite di /tmp belum ada (cold start atau container baru di Vercel),
    basis data dibuat ulang otomatis beserta data demo (jika DEMO_MODE aktif).
    """
    db_path = app.config["DATABASE_PATH"]
    if db_path == ":memory:":
        return

    abs_path = os.path.abspath(db_path)
    if _is_path_initialized(abs_path):
        return

    with _DB_INIT_LOCK:
        if _is_path_initialized(abs_path):
            return

        init_db(app)

        if seed_demo and app.config.get("DEMO_MODE") and not app.config.get("TESTING"):
            from seed_data import ensure_demo_admin_and_logs, seed_demo_data_if_empty

            seed_demo_data_if_empty(app)
            ensure_demo_admin_and_logs(app)

        _mark_path_initialized(abs_path)


def get_db():
    """Mengembalikan koneksi SQLite untuk request saat ini (disimpan di flask.g)."""
    if "db" not in g:
        ensure_db_ready(current_app)
        db_path = current_app.config["DATABASE_PATH"]
        _ensure_parent_dir(db_path)
        conn = sqlite3.connect(db_path, detect_types=sqlite3.PARSE_DECLTYPES)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        g.db = conn
    return g.db


def close_db(error=None):
    """Menutup koneksi basis data di akhir request."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _migrate_users_table_if_needed(conn):
    """
    Memigrasikan tabel `users` lama (sebelum fitur Admin) secara aman
    agar mendukung peran 'Admin', auth_provider 'Internal', dan kolom `is_active`,
    tanpa kehilangan data yang sudah ada.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'"
    ).fetchone()
    if not row or not row["sql"]:
        return

    table_sql = row["sql"]
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    needs_migration = (
        "'Admin'" not in table_sql
        or "'Internal'" not in table_sql
        or "is_active" not in cols
    )
    if not needs_migration:
        return

    has_is_active = "is_active" in cols
    is_active_expr = "is_active" if has_is_active else "1"

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        conn.execute(
            """
            CREATE TABLE users_new (
                user_id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name             TEXT NOT NULL,
                email            TEXT NOT NULL UNIQUE,
                role             TEXT NOT NULL CHECK (role IN ('Mahasiswa', 'Mitra Kantin', 'Admin')),
                phone_number     TEXT NOT NULL DEFAULT '',
                profile_image    TEXT DEFAULT NULL,
                auth_provider    TEXT NOT NULL CHECK (auth_provider IN ('SSO UI', 'Google', 'Internal')),
                provider_user_id TEXT NOT NULL,
                canteen_id       INTEGER DEFAULT NULL,
                is_active        INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (canteen_id) REFERENCES kantins(canteen_id) ON DELETE SET NULL
            )
            """
        )
        conn.execute(
            f"""
            INSERT INTO users_new (
                user_id, name, email, role, phone_number, profile_image,
                auth_provider, provider_user_id, canteen_id, is_active,
                created_at, updated_at
            )
            SELECT
                user_id, name, email, role, phone_number, profile_image,
                auth_provider, provider_user_id, canteen_id, {is_active_expr},
                created_at, updated_at
            FROM users
            """
        )
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE users_new RENAME TO users")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def init_db(app):
    """Membuat tabel sesuai schema.sql, migrasi jika perlu, dan mengisi 16 kantin UI."""
    db_path = app.config["DATABASE_PATH"]
    abs_path = os.path.abspath(db_path) if db_path != ":memory:" else db_path
    _ensure_parent_dir(db_path)
    if db_path != ":memory:":
        _copy_bundled_db_if_available(app, abs_path)

    schema_path = Path(app.root_path).parent / "schema.sql"
    if not schema_path.exists():
        schema_path = Path(app.root_path) / "schema.sql"

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")

    _migrate_users_table_if_needed(conn)

    with open(schema_path, "r", encoding="utf-8") as f:
        conn.executescript(f.read())

    # Pastikan 16 lokasi kantin referensi (PRD §4.1) selalu tersedia
    for canteen_name, location_label, description in app.config["REFERENCE_CANTEENS"]:
        conn.execute(
            """
            INSERT OR IGNORE INTO kantins (canteen_name, location_label, description)
            VALUES (?, ?, ?)
            """,
            (canteen_name, location_label, description),
        )
    conn.commit()
    conn.close()

    if db_path != ":memory:":
        _mark_path_initialized(abs_path)
