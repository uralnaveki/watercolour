import io
import json
import os
import secrets
import sqlite3
import time
from datetime import timedelta
from pathlib import Path

from flask import (
    Flask, abort, flash, g, redirect, render_template, request, send_file, session, url_for,
)
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash

ROOT = Path(__file__).resolve().parent
LIMIT = 16 * 1024 * 1024
PIXEL_LIMIT = 25_000_000
IMAGE_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
EXAMPLES = json.loads((ROOT / "examples.json").read_text(encoding="utf-8"))
CONTENT = json.loads((ROOT / "content.json").read_text(encoding="utf-8"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS gallery (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    year INTEGER NOT NULL,
    technique TEXT NOT NULL,
    size TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    mime TEXT,
    original BLOB,
    thumb BLOB,
    example TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS login_attempts (
    address TEXT PRIMARY KEY,
    started INTEGER NOT NULL,
    failures INTEGER NOT NULL
);
"""


def create_app():
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ["SITE_SECRET_KEY"],
        ADMIN_PASSWORD_HASH=os.environ["ADMIN_PASSWORD_HASH"],
        DB_PATH=Path(os.environ.get("DATA_DIR", ROOT / "data")) / "gallery.sqlite3",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") != "0",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=LIMIT + 64 * 1024,
    )
    if len(app.secret_key) < 32 or not app.config["ADMIN_PASSWORD_HASH"].startswith("scrypt:"):
        raise RuntimeError("Настройте SITE_SECRET_KEY и ADMIN_PASSWORD_HASH через make_credentials.py")
    if os.environ.get("TRUST_PROXY") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    with app.app_context():
        initialize()

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if request.path.startswith("/admin"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.teardown_appcontext
    def disconnect(_error):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.context_processor
    def helpers():
        return {"csrf_token": csrf_token}

    @app.get("/")
    def site():
        works = []
        assets = dict(EXAMPLES["art"])
        for row in gallery_rows():
            key = str(row["id"])
            example = row["example"]
            if example:
                assets[key] = assets[example]
            else:
                assets[key] = {
                    "url": url_for("image", work_id=row["id"], kind="original"),
                    "thumb": url_for("image", work_id=row["id"], kind="thumb"),
                    "width": row["width"], "height": row["height"],
                }
            works.append(dict(id=key, demo=bool(example), **{
                field: row[field] for field in ("title", "year", "technique", "size")
            }))
        return render_template("site.html", gallery={"art": assets, "works": works}, content=CONTENT)

    @app.get("/media/<int:work_id>/<any(original,thumb):kind>")
    def image(work_id, kind):
        if kind == "thumb":
            row = db().execute("SELECT thumb, 'image/webp' AS mime FROM gallery WHERE id = ?", (work_id,)).fetchone()
        else:
            row = db().execute("SELECT original, mime FROM gallery WHERE id = ?", (work_id,)).fetchone()
        if row is None or row[0] is None:
            abort(404)
        return send_file(io.BytesIO(row[0]), mimetype=row["mime"], max_age=3600)

    @app.route("/admin/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            if session.get("admin"):
                return redirect(url_for("admin"))
            return render_template("admin.html", login=True)
        require_csrf()
        now = int(time.time())
        address = request.remote_addr or "local"
        connection = db()
        attempt = connection.execute(
            "SELECT failures FROM login_attempts WHERE address = ? AND started > ?",
            (address, now - 900),
        ).fetchone()
        if attempt and attempt["failures"] >= 8:
            flash("Слишком много попыток. Попробуйте через 15 минут.")
            return render_template("admin.html", login=True), 429
        password = request.form.get("password", "")
        if len(password) > 1024 or not check_password_hash(app.config["ADMIN_PASSWORD_HASH"], password):
            with connection:
                connection.execute("DELETE FROM login_attempts WHERE started <= ?", (now - 900,))
                connection.execute(
                    "INSERT INTO login_attempts VALUES (?, ?, 1) "
                    "ON CONFLICT(address) DO UPDATE SET failures = failures + 1",
                    (address, now),
                )
            flash("Неверный пароль.")
            return render_template("admin.html", login=True), 401
        with connection:
            connection.execute("DELETE FROM login_attempts WHERE address = ?", (address,))
        session.clear()
        session["admin"] = True
        session.permanent = True
        return redirect(url_for("admin"), code=303)

    @app.get("/admin")
    def admin():
        if not session.get("admin"):
            return redirect(url_for("login"))
        return render_template("admin.html", works=gallery_rows(), examples=EXAMPLES["art"])

    @app.post("/admin/logout")
    def logout():
        require_admin()
        session.clear()
        return redirect(url_for("login"), code=303)

    @app.post("/admin/works")
    def add():
        require_admin()
        try:
            fields = read_fields()
            source = request.files.get("image")
            if not source or not source.filename:
                raise ValueError("Выберите изображение.")
            original = source.stream.read(LIMIT + 1)
            width, height, mime, thumb = inspect_image(original)
            with db() as connection:
                connection.execute(
                    "INSERT INTO gallery (title, year, technique, size, width, height, mime, original, thumb) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*fields, width, height, mime, original, thumb),
                )
            flash("Работа добавлена в галерею.")
        except ValueError as error:
            flash(str(error))
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/works/<int:work_id>/edit")
    def edit(work_id):
        require_admin()
        try:
            fields = read_fields()
            with db() as connection:
                result = connection.execute(
                    "UPDATE gallery SET title = ?, year = ?, technique = ?, size = ? WHERE id = ?",
                    (*fields, work_id),
                )
                if not result.rowcount:
                    abort(404)
            flash("Подпись сохранена.")
        except ValueError as error:
            flash(str(error))
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/works/<int:work_id>/delete")
    def delete(work_id):
        require_admin()
        if request.form.get("confirm") != "yes":
            abort(400)
        with db() as connection:
            if not connection.execute("DELETE FROM gallery WHERE id = ?", (work_id,)).rowcount:
                abort(404)
        flash("Работа удалена из галереи.")
        return redirect(url_for("admin"), code=303)

    @app.errorhandler(413)
    def too_large(_error):
        if session.get("admin"):
            flash("Размер изображения превышает 16 МБ.")
            return redirect(url_for("admin"), code=303)
        return "Запрос слишком большой.", 413

    return app


def db():
    if "db" not in g:
        from flask import current_app
        path = current_app.config["DB_PATH"]
        path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(path, timeout=15)
        g.db.row_factory = sqlite3.Row
    return g.db


def initialize():
    connection = db()
    connection.executescript(SCHEMA)
    with connection:
        if connection.execute("INSERT OR IGNORE INTO settings VALUES ('initialized')").rowcount:
            for work in EXAMPLES["works"]:
                asset = EXAMPLES["art"][work["id"]]
                connection.execute(
                    "INSERT INTO gallery (title, year, technique, size, width, height, example) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (work["title"], work["year"], work["technique"], work["size"],
                     asset["width"], asset["height"], work["id"]),
                )
    connection.close()
    g.pop("db", None)


def gallery_rows():
    return db().execute(
        "SELECT id, title, year, technique, size, width, height, example FROM gallery ORDER BY year DESC, id DESC"
    ).fetchall()


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def require_csrf():
    expected = session.get("csrf")
    sent = request.form.get("csrf", "")
    if not expected or not sent.isascii() or not secrets.compare_digest(expected, sent):
        abort(400, description="Форма устарела. Обновите страницу и повторите действие.")


def require_admin():
    if not session.get("admin"):
        abort(403)
    require_csrf()


def read_fields():
    values = []
    for field, limit in (("title", 160), ("technique", 120), ("size", 45)):
        value = request.form.get(field, "").strip()
        if field == "size":
            value = value.removesuffix("см").strip()
        if not value or len(value) > limit:
            raise ValueError("Укажите название, технику и размер работы.")
        values.append(value)
    year = request.form.get("year", "").strip()
    if not year.isascii() or not year.isdecimal() or len(year) > 4 or int(year) < 1:
        raise ValueError("Укажите год создания работы.")
    return values[0], int(year), values[1], values[2]


def inspect_image(original):
    if not original or len(original) > LIMIT:
        raise ValueError("Выберите изображение размером до 16 МБ.")
    try:
        with Image.open(io.BytesIO(original)) as source:
            mime = IMAGE_TYPES.get(source.format)
            if not mime or getattr(source, "is_animated", False):
                raise ValueError("Поддерживаются статичные изображения JPG, PNG и WebP.")
            if source.width * source.height > PIXEL_LIMIT:
                raise ValueError("Изображение должно быть не больше 25 мегапикселей.")
            source.verify()
        with Image.open(io.BytesIO(original)) as source:
            oriented = ImageOps.exif_transpose(source)
            width, height = oriented.size
            mode = "RGBA" if "A" in oriented.getbands() or "transparency" in oriented.info else "RGB"
            thumbnail = ImageOps.fit(oriented.convert(mode), (500, 500), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            thumbnail.save(buffer, "WEBP", quality=86)
            return width, height, mime, buffer.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Файл изображения не удалось прочитать.") from error
