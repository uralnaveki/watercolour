"""Start the portfolio on localhost using credentials from the project .env file."""
import os
from pathlib import Path

from app import create_app

ROOT = Path(__file__).resolve().parent
REQUIRED = ("SITE_SECRET_KEY", "ADMIN_PASSWORD_HASH")


def load_credentials():
    path = ROOT / ".env"
    if not path.is_file():
        raise SystemExit("Создайте файл .env рядом с run_local.py и вставьте две строки из make_credentials.py.")

    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if separator and key in REQUIRED:
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            values[key] = value

    if len(values.get("SITE_SECRET_KEY", "")) < 32 or not values.get("ADMIN_PASSWORD_HASH", "").startswith("scrypt:"):
        raise SystemExit("Заполните SITE_SECRET_KEY и ADMIN_PASSWORD_HASH в .env строками из make_credentials.py.")
    os.environ.update(values)


if __name__ == "__main__":
    load_credentials()
    os.environ["COOKIE_SECURE"] = "0"
    os.environ["TRUST_PROXY"] = "0"
    create_app().run(host="127.0.0.1", port=8000)
