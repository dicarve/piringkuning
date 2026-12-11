"""
Titik masuk utama untuk menjalankan server web PringKu.

Jalankan secara lokal dengan:
    python3 app.py
atau melalui Flask CLI:
    flask --app app run --debug
Di Vercel, aplikasi dijalankan langsung melalui objek WSGI `app` pada berkas ini.
"""

import os
from pringku import create_app
from pringku.db import ensure_db_ready

app = create_app()

# Saat DEMO_MODE aktif dan database masih kosong (termasuk cold start di /tmp Vercel),
# pastikan skema dan data demo awal selalu siap.
if app.config.get("DEMO_MODE"):
    ensure_db_ready(app, seed_demo=True)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "true").lower() in ("1", "true", "yes")
    app.run(host="127.0.0.1", port=port, debug=debug)
