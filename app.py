
import os
import re
import uuid
import sqlite3
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from datetime import datetime
from flask import (
    Flask, render_template, request,
    redirect, url_for, flash, send_from_directory
)
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent

if os.environ.get("STORAGE_DIR"):
    RUNTIME_DIR = Path(os.environ["STORAGE_DIR"])
elif (
    os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
    or os.environ.get("VERCEL")
    or str(BASE_DIR).startswith("/var/task")
):
    RUNTIME_DIR = Path(tempfile.gettempdir()) / "cloudspace"
else:
    RUNTIME_DIR = BASE_DIR

UPLOAD_DIR = RUNTIME_DIR / "uploads"
DB_PATH = RUNTIME_DIR / "cloudspace.db"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "local-demo-secret")
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

ALLOWED_EXTENSIONS = {
    ".html", ".htm", ".css", ".js",
    ".png", ".jpg", ".jpeg", ".gif",
    ".webp", ".svg", ".ico",
    ".woff", ".woff2", ".ttf", ".otf",
    ".txt", ".json"
}

MAX_FILES = 100
MAX_EXTRACTED_SIZE = 30 * 1024 * 1024


def get_db():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS websites (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                folder TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)


init_db()


def extract_website(zip_file, destination):
    total_size = 0
    file_count = 0

    try:
        with zipfile.ZipFile(zip_file) as archive:
            entries = archive.infolist()

            if len(entries) > MAX_FILES:
                raise ValueError("ZIP contains too many files.")

            # Validate every entry before extracting anything.
            for item in entries:
                raw_name = item.filename

                if "\\" in raw_name or ":" in raw_name:
                    raise ValueError("Invalid file path in ZIP.")

                path = PurePosixPath(raw_name)

                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("Unsafe file path in ZIP.")

                if not path.parts:
                    continue

                if item.is_dir():
                    continue

                # Reject symbolic links.
                unix_mode = (item.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    raise ValueError("Symbolic links are not allowed.")

                if path.suffix.lower() not in ALLOWED_EXTENSIONS:
                    raise ValueError(
                        f"File type not allowed: {path.name}"
                    )

                total_size += item.file_size
                file_count += 1

                if total_size > MAX_EXTRACTED_SIZE:
                    raise ValueError("ZIP expands beyond the allowed size.")

            if file_count == 0:
                raise ValueError("ZIP is empty.")

            # index.html must be directly inside the ZIP root.
            if not any(
                item.filename.lower() == "index.html"
                for item in entries
                if not item.is_dir()
            ):
                raise ValueError(
                    "ZIP must contain index.html in its main folder."
                )

            for item in entries:
                if item.is_dir():
                    continue

                path = PurePosixPath(item.filename)
                target = destination.joinpath(*path.parts)

                target.parent.mkdir(parents=True, exist_ok=True)

                with archive.open(item) as source:
                    with open(target, "wb") as output:
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            output.write(chunk)

    except zipfile.BadZipFile:
        raise ValueError("This is not a valid ZIP file.")


@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "POST":
        name = request.form.get("site_name", "").strip()
        uploaded_file = request.files.get("website_zip")

        if not name:
            flash("Please enter your website name.", "error")
            return redirect(url_for("home"))

        if not uploaded_file or not uploaded_file.filename:
            flash("Please select a ZIP file.", "error")
            return redirect(url_for("home"))

        if not uploaded_file.filename.lower().endswith(".zip"):
            flash("Only ZIP files are accepted.", "error")
            return redirect(url_for("home"))

        site_id = uuid.uuid4().hex[:10]
        safe_name = secure_filename(name)[:40] or "My Website"
        destination = UPLOAD_DIR / site_id

        try:
            destination.mkdir(parents=True, exist_ok=False)
            extract_website(uploaded_file, destination)

            with get_db() as db:
                db.execute("""
                    INSERT INTO websites (id, name, folder, created_at)
                    VALUES (?, ?, ?, ?)
                """, (
                    site_id,
                    safe_name,
                    site_id,
                    datetime.now().strftime("%Y-%m-%d %H:%M")
                ))

            flash("Website published successfully!", "success")

        except (ValueError, OSError) as error:
            if destination.exists():
                import shutil
                shutil.rmtree(destination)

            flash(str(error), "error")
            return redirect(url_for("home"))

        return redirect(url_for("home"))

    with get_db() as db:
        websites = db.execute(
            "SELECT * FROM websites ORDER BY created_at DESC"
        ).fetchall()

    return render_template("index.html", websites=websites)


@app.route("/site/<site_id>/")
def view_site(site_id):
    if not re.fullmatch(r"[a-f0-9]{10}", site_id):
        return "Invalid website ID", 404

    with get_db() as db:
        site = db.execute(
            "SELECT * FROM websites WHERE id = ?", (site_id,)
        ).fetchone()

    if not site:
        return "Website not found", 404

    folder = UPLOAD_DIR / site["folder"]
    return send_from_directory(folder, "index.html")


@app.route("/site/<site_id>/<path:filename>")
def site_files(site_id, filename):
    if not re.fullmatch(r"[a-f0-9]{10}", site_id):
        return "Invalid website ID", 404

    with get_db() as db:
        site = db.execute(
            "SELECT * FROM websites WHERE id = ?", (site_id,)
        ).fetchone()

    if not site:
        return "Website not found", 404

    folder = UPLOAD_DIR / site["folder"]
    return send_from_directory(folder, filename)


if __name__ == "__main__":
    app.run(debug=False, host="127.0.0.1", port=5000)
