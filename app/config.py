import os
import secrets

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DATA_DIR}/helferplan.db")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")
# Seitentitel; leer = „Helferplan <Vereinsname>“. Name/Logo/Farbe stellt man im Admin ein (Einstellungen).
SITE_NAME = os.environ.get("SITE_NAME", "")
# Rate-Limit: max. Aktionen pro IP im Zeitfenster
RATE_LIMIT_COUNT = int(os.environ.get("RATE_LIMIT_COUNT", "15"))
RATE_LIMIT_WINDOW = int(os.environ.get("RATE_LIMIT_WINDOW", "600"))
# Ländervorwahl für Handynummern ohne „+“ (0171 … → +49171 …), geprüft mit phonenumbers
PHONE_COUNTRY = os.environ.get("PHONE_COUNTRY", "49").lstrip("+0") or "49"
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "true").lower() == "true"
# Mailversand (Einladungen, Passwort vergessen). Ohne SMTP_HOST wird der Link nur ins Log geschrieben.
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "") or SMTP_USER
SMTP_SECURITY = os.environ.get("SMTP_SECURITY", "starttls").lower()  # starttls | ssl | none
