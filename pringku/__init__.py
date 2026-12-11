"""
App Factory utama PringKu.

Menginisialisasi Flask, koneksi SQLite, filter Jinja2, context processor global
(ringkasan dampak, jumlah keranjang, notifikasi belum dibaca), serta semua Blueprint.
"""

import os
from flask import Flask, g, render_template, send_from_directory
from config import (
    Config,
    default_database_path,
    default_upload_folder,
    is_vercel_env,
)
from pringku.auth_utils import load_current_user
from pringku.db import close_db, ensure_db_ready, init_db
from pringku.helpers import format_rupiah, get_user_initials
from pringku.services.notification_service import count_unread_notifications
from pringku.services.order_service import get_cart_count
from pringku.services.report_service import get_global_impact_summary


def create_app(config_class=Config, init_database=True):
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app = Flask(
        __name__,
        template_folder=os.path.join(base_dir, "templates"),
        static_folder=os.path.join(base_dir, "static"),
    )
    app.config.from_object(config_class)

    # Saat menggunakan Config bawaan, evaluasi ulang path runtime dari env
    # agar VERCEL=1 / DATABASE_PATH / UPLOAD_FOLDER selalu akurat.
    if config_class is Config:
        app.config["IS_VERCEL"] = is_vercel_env()
        app.config["DATABASE_PATH"] = default_database_path()
        app.config["UPLOAD_FOLDER"] = default_upload_folder()

    # Pastikan folder uploads tersedia (di Vercel otomatis mengarah ke /tmp/pringku_uploads)
    os.makedirs(os.path.join(app.config["UPLOAD_FOLDER"], "foods"), exist_ok=True)
    os.makedirs(os.path.join(app.config["UPLOAD_FOLDER"], "profiles"), exist_ok=True)

    if init_database:
        if app.config.get("TESTING"):
            init_db(app)
        else:
            ensure_db_ready(app, seed_demo=True)

    # Sajikan berkas unggahan dari UPLOAD_FOLDER (agar foto yang disimpan di /tmp pada Vercel
    # tetap dapat diakses melalui URL standar /static/uploads/<subfold>/<file>).
    @app.route("/static/uploads/<path:filename>")
    def serve_uploaded_file(filename):
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

    # Lifecycle request: muat user saat ini & tutup koneksi DB di akhir request
    app.before_request(load_current_user)
    app.teardown_appcontext(close_db)

    # Filter template Jinja2 yang sering dipakai
    app.jinja_env.filters["rupiah"] = format_rupiah
    app.jinja_env.filters["initials"] = get_user_initials

    # Context processor global agar sidebar, topbar, dan modal selalu punya data terkini
    @app.context_processor
    def inject_global_context():
        user = getattr(g, "user", None)
        cart_count = 0
        unread_notif_count = 0
        impact = None

        if user:
            impact = get_global_impact_summary()
            unread_notif_count = count_unread_notifications(user["user_id"])
            if user["role"] == "Mahasiswa":
                cart_count = get_cart_count(user["user_id"])

        return {
            "current_user": user,
            "cart_count": cart_count,
            "unread_notif_count": unread_notif_count,
            "global_impact": impact,
            "pickup_slots": app.config["PICKUP_SLOTS"],
            "qris_timeout_seconds": app.config["QRIS_TIMEOUT_SECONDS"],
            "demo_mode": app.config["DEMO_MODE"],
        }

    # Daftarkan seluruh Blueprint secara modular
    from pringku.routes.admin import admin_bp
    from pringku.routes.api import api_bp
    from pringku.routes.auth import auth_bp
    from pringku.routes.mitra import mitra_bp
    from pringku.routes.profile import profile_bp
    from pringku.routes.student import student_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(profile_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(mitra_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(api_bp)

    # Halaman galat ramah pengguna
    @app.errorhandler(403)
    def forbidden(error):
        return render_template("errors/error.html", code=403, title="Akses Ditolak", message="Anda tidak memiliki hak akses ke halaman ini."), 403

    @app.errorhandler(404)
    def not_found(error):
        return render_template("errors/error.html", code=404, title="Halaman Tidak Ditemukan", message="Halaman yang Anda cari tidak tersedia."), 404

    return app
