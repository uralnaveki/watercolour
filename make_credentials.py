from getpass import getpass
from secrets import token_urlsafe
from werkzeug.security import generate_password_hash

password = getpass("Пароль редактора (не менее 12 символов): ")
if len(password) < 12:
    raise SystemExit("Пароль слишком короткий.")
if password != getpass("Повторите пароль: "):
    raise SystemExit("Пароли не совпадают.")
print("SITE_SECRET_KEY='" + token_urlsafe(48) + "'")
print("ADMIN_PASSWORD_HASH='" + generate_password_hash(password) + "'")
