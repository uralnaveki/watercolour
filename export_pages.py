"""Export the public portfolio and its gallery for GitHub Pages."""

import argparse
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from flask import Flask, render_template


ROOT = Path(__file__).resolve().parent
IMAGE_SUFFIX = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def export(project, destination, database):
    examples = json.loads((project / "examples.json").read_text(encoding="utf-8"))
    content = json.loads((project / "content.json").read_text(encoding="utf-8"))
    app = Flask(__name__, template_folder=str(project / "templates"))
    art = {}
    works = []

    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp)
        for key, asset in examples["art"].items():
            path = asset["url"].removeprefix("/")
            if not re.fullmatch(r"static/examples/[^/]+", path):
                raise ValueError(f"Некорректный путь к иллюстрации: {path}")
            output = stage / path
            output.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(project / path, output)
            art[key] = {**asset, "url": path}

        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            for row in connection.execute("SELECT * FROM gallery ORDER BY year DESC, id DESC"):
                key = str(row["id"])
                example = row["example"]
                if example:
                    art[key] = art[example]
                else:
                    original = f"media/{key}{IMAGE_SUFFIX[row['mime']]}"
                    thumb = f"media/{key}-thumb.webp"
                    (stage / "media").mkdir(exist_ok=True)
                    (stage / original).write_bytes(row["original"])
                    (stage / thumb).write_bytes(row["thumb"])
                    art[key] = dict(url=original, thumb=thumb, width=row["width"], height=row["height"])
                work = {field: row[field] for field in ("title", "year", "technique", "size")}
                works.append(dict(id=key, demo=bool(example), **work))

        with app.app_context():
            html = render_template("site.html", content=content, gallery=dict(art=art, works=works))
        (stage / "index.html").write_text(html, encoding="utf-8")
        (stage / ".nojekyll").touch()

        destination.mkdir(exist_ok=True)
        for directory in ("media", "static/examples"):
            old = destination / directory
            if old.exists():
                shutil.rmtree(old)
        shutil.copytree(stage, destination, dirs_exist_ok=True)
    return len(works)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=ROOT, help="Папка локального сайта")
    parser.add_argument("--database", type=Path, help="База галереи, по умолчанию data/gallery.sqlite3")
    args = parser.parse_args()
    project = args.project.resolve()
    database = (args.database or project / "data/gallery.sqlite3").resolve()
    try:
        count = export(project, ROOT / "docs", database)
    except (OSError, sqlite3.Error, ValueError) as error:
        sys.exit(f"Экспорт не выполнен: {error}")
    print(f"Готово: {count} работ экспортировано в docs/.")


if __name__ == "__main__":
    main()
