"""Pengujian mekanisme penyimpanan SQLite & unggahan untuk deployment Vercel (/tmp)."""

import json
import os
import sqlite3
from pathlib import Path

from config import (
    BASE_DIR,
    Config,
    default_database_path,
    default_upload_folder,
    is_vercel_env,
)
from pringku import create_app
from tests.conftest import make_test_png_bytes


def test_config_path_resolution_for_local_and_vercel():
    # Lokal tanpa env VERCEL -> default ke instance/ dan static/uploads
    local_env = {}
    assert is_vercel_env(local_env) is False
    assert default_database_path(local_env) == str(BASE_DIR / "instance" / "pringku.db")
    assert default_upload_folder(local_env) == str(BASE_DIR / "static" / "uploads")

    # Di Vercel (VERCEL=1 atau VERCEL_ENV=production) -> otomatis ke /tmp
    vercel_env = {"VERCEL": "1"}
    assert is_vercel_env(vercel_env) is True
    assert default_database_path(vercel_env) == "/tmp/pringku.db"
    assert default_upload_folder(vercel_env) == "/tmp/pringku_uploads"

    vercel_env_alt = {"VERCEL_ENV": "preview"}
    assert is_vercel_env(vercel_env_alt) is True
    assert default_database_path(vercel_env_alt) == "/tmp/pringku.db"

    # Override eksplisit melalui env var tetap dihormati bahkan di Vercel
    custom_env = {
        "VERCEL": "1",
        "DATABASE_PATH": "/tmp/custom_pringku.db",
        "UPLOAD_FOLDER": "/tmp/custom_uploads",
    }
    assert default_database_path(custom_env) == "/tmp/custom_pringku.db"
    assert default_upload_folder(custom_env) == "/tmp/custom_uploads"


def test_vercel_runtime_creates_db_in_writable_dir_and_serves_uploads(monkeypatch, tmp_path):
    db_file = tmp_path / "vercel_tmp" / "pringku.db"
    upload_dir = tmp_path / "vercel_tmp" / "pringku_uploads"

    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("UPLOAD_FOLDER", str(upload_dir))
    monkeypatch.setenv("DEMO_MODE", "true")

    application = create_app(config_class=Config, init_database=True)
    assert application.config["IS_VERCEL"] is True
    assert application.config["DATABASE_PATH"] == str(db_file)
    assert application.config["UPLOAD_FOLDER"] == str(upload_dir)
    assert db_file.exists()

    client = application.test_client()

    # Halaman landing & login demo langsung bekerja dari DB yang otomatis ter-seed
    assert client.get("/").status_code == 200
    assert client.get("/login/mahasiswa").status_code == 200

    # Login sebagai mahasiswa demo
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    student = conn.execute("SELECT user_id FROM users WHERE email = 'student@ui.ac.id'").fetchone()
    conn.close()
    assert student is not None

    resp_login = client.post(
        "/login/mahasiswa",
        data={"user_id": student["user_id"]},
        follow_redirects=False,
    )
    assert resp_login.status_code == 302

    # Unggah foto profil ke UPLOAD_FOLDER di luar static/ -> tetap dapat diakses via /static/uploads/...
    png_buf = make_test_png_bytes()
    expected_bytes = png_buf.getvalue()
    resp_upload = client.post(
        "/profil",
        data={
            "name": "PringKu Student",
            "phone_number": "081234567890",
            "profile_image": (png_buf, "vercel_avatar.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=False,
    )
    assert resp_upload.status_code == 302

    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    updated = conn.execute(
        "SELECT profile_image FROM users WHERE user_id = ?", (student["user_id"],)
    ).fetchone()
    conn.close()

    assert updated["profile_image"] is not None
    assert updated["profile_image"].startswith("uploads/profiles/")

    # Verifikasi berkas benar-benar tersimpan di UPLOAD_FOLDER (/tmp simulasi) dan disajikan dengan HTTP 200
    sub_rel = updated["profile_image"][len("uploads/"):]
    assert (upload_dir / sub_rel).is_file()

    resp_img = client.get(f"/static/{updated['profile_image']}")
    assert resp_img.status_code == 200
    assert resp_img.data == expected_bytes


def test_ephemeral_db_auto_recovers_if_file_disappears(monkeypatch, tmp_path):
    db_file = tmp_path / "ephemeral" / "pringku.db"
    upload_dir = tmp_path / "ephemeral" / "uploads"

    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("UPLOAD_FOLDER", str(upload_dir))
    monkeypatch.setenv("DEMO_MODE", "true")

    application = create_app(config_class=Config, init_database=True)
    client = application.test_client()
    assert db_file.exists()

    # Simulasikan /tmp terhapus / kosong kembali saat runtime
    os.remove(db_file)
    assert not db_file.exists()

    # Request berikutnya harus otomatis menginisialisasi ulang DB & demo data tanpa galat 500
    resp = client.get("/login/mahasiswa")
    assert resp.status_code == 200
    assert "PringKu Student" in resp.get_data(as_text=True)
    assert db_file.exists()


def test_bundled_db_copied_on_cold_start_if_present(tmp_path):
    # Buat DB bawaan (bundled) dengan satu akun khusus
    bundled_db = tmp_path / "bundled" / "pringku.db"
    bundled_db.parent.mkdir(parents=True, exist_ok=True)
    target_db = tmp_path / "runtime_tmp" / "pringku.db"
    upload_dir = tmp_path / "runtime_tmp" / "uploads"

    # Inisialisasi schema pada bundled_db
    class SeedBundledConfig(Config):
        TESTING = True
        DEMO_MODE = False
        DATABASE_PATH = str(bundled_db)
        UPLOAD_FOLDER = str(upload_dir)

    create_app(config_class=SeedBundledConfig, init_database=True)
    conn = sqlite3.connect(bundled_db)
    conn.execute(
        """
        INSERT INTO users (name, email, role, phone_number, auth_provider, provider_user_id, is_active)
        VALUES ('Bundled User', 'bundled@ui.ac.id', 'Mahasiswa', '081200009999', 'SSO UI', 'sso-bundled', 1)
        """
    )
    conn.commit()
    conn.close()

    # Saat target_db belum ada dan BUNDLED_DATABASE_PATH tersedia, DB harus tersalin otomatis
    class ColdStartConfig(Config):
        TESTING = False
        IS_VERCEL = True
        DEMO_MODE = False
        DATABASE_PATH = str(target_db)
        BUNDLED_DATABASE_PATH = str(bundled_db)
        UPLOAD_FOLDER = str(upload_dir)

    create_app(config_class=ColdStartConfig, init_database=True)
    assert target_db.exists()

    verify = sqlite3.connect(target_db)
    verify.row_factory = sqlite3.Row
    row = verify.execute("SELECT name FROM users WHERE email = 'bundled@ui.ac.id'").fetchone()
    verify.close()
    assert row is not None
    assert row["name"] == "Bundled User"


def test_vercel_json_is_valid_flask_config():
    vercel_json = Path(BASE_DIR) / "vercel.json"
    assert vercel_json.is_file()
    data = json.loads(vercel_json.read_text(encoding="utf-8"))
    assert data["framework"] == "flask"
