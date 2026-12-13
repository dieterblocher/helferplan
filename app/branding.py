"""Vereins-Branding: Name, Seitentitel, Hauptfarbe und Logo – einstellbar im Admin.

Reihenfolge: Admin-Einstellung (Tabelle settings) → Umgebungsvariable → neutraler Standard.
Das Logo liegt als Datei in DATA_DIR/branding/ (nur PNG/JPEG/WebP, kein SVG wegen Skript-Gefahr)
und dient auch als Favicon und App-Icon. Ohne Upload: static/default-logo.svg.
Die Werte werden pro Prozess zwischengespeichert und beim Speichern im Admin verworfen.
"""
import os
import re
from pathlib import Path

from . import config, models

DEFAULT_COLOR = "#2563EB"
DEFAULT_NAME = "Mein Verein"
MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_GUIDE_BYTES = 20 * 1024 * 1024
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
LOGO_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}

_cache: dict | None = None


def logo_dir() -> Path:
    return Path(config.DATA_DIR) / "branding"


def logo_file() -> Path | None:
    for ext in LOGO_TYPES:
        p = logo_dir() / f"logo.{ext}"
        if p.is_file():
            return p
    return None


def sniff_image(data: bytes) -> str | None:
    """Bildtyp an den ersten Bytes erkennen (nicht am Dateinamen)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def save_logo(data: bytes) -> str:
    """Speichert das Logo. Gibt eine Fehlermeldung zurück oder ''."""
    if len(data) > MAX_LOGO_BYTES:
        return "Das Logo ist zu groß (höchstens 2 MB)."
    ext = sniff_image(data)
    if not ext:
        return "Bitte ein Bild als PNG, JPEG oder WebP hochladen."
    logo_dir().mkdir(parents=True, exist_ok=True)
    tmp = logo_dir() / f".upload.{ext}"
    tmp.write_bytes(data)
    remove_logo()
    os.replace(tmp, logo_dir() / f"logo.{ext}")
    invalidate()
    return ""


def remove_logo() -> None:
    for ext in LOGO_TYPES:
        (logo_dir() / f"logo.{ext}").unlink(missing_ok=True)
    invalidate()


def guide_file() -> Path | None:
    """Vom Admin hochgeladene Anleitung für die Orga (PDF), Download im Admin-Bereich."""
    p = logo_dir() / "anleitung.pdf"
    return p if p.is_file() else None


def save_guide(data: bytes) -> str:
    """Speichert die Anleitung. Gibt eine Fehlermeldung zurück oder ''."""
    if len(data) > MAX_GUIDE_BYTES:
        return "Die Anleitung ist zu groß (höchstens 20 MB)."
    if not data.startswith(b"%PDF-"):
        return "Bitte die Anleitung als PDF hochladen."
    logo_dir().mkdir(parents=True, exist_ok=True)
    tmp = logo_dir() / ".upload.pdf"
    tmp.write_bytes(data)
    os.replace(tmp, logo_dir() / "anleitung.pdf")
    invalidate()
    return ""


def remove_guide() -> None:
    (logo_dir() / "anleitung.pdf").unlink(missing_ok=True)
    invalidate()


def _mix(hex_color: str, other: tuple[int, int, int], amount: float) -> str:
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    mixed = [round(c + (o - c) * amount) for c, o in zip((r, g, b), other)]
    return "#" + "".join(f"{c:02X}" for c in mixed)


def _luminance(hex_color: str) -> float:
    def ch(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def get() -> dict:
    global _cache
    if _cache is None:
        with models.SessionLocal() as db:
            st = models.get_settings(db, "brand_")
            lg = models.get_settings(db, "legal_")
        name = st.get("brand_name") or os.environ.get("CLUB_NAME", "") or DEFAULT_NAME
        color = st.get("brand_color") or os.environ.get("BRAND_COLOR", "")
        color = color.upper() if COLOR_RE.match(color or "") else DEFAULT_COLOR
        logo = logo_file()
        _cache = {
            "name": name,
            "title": st.get("brand_title") or config.SITE_NAME or f"Helferplan {name}",
            "color": color,
            "color_dark": _mix(color, (0, 0, 0), 0.45),
            # helle Farbe → dunkle Schrift auf Buttons/Leiste
            "ink": "#1C2430" if _luminance(color) > 0.45 else "#FFFFFF",
            "logo_url": f"/branding/logo?v={int(logo.stat().st_mtime)}" if logo else "/static/default-logo.svg",
            "logo_type": LOGO_TYPES[logo.suffix[1:]] if logo else "image/svg+xml",
            "has_logo": bool(logo),
            "has_guide": guide_file() is not None,
            "settings": st,
            # Rechtliches: Impressum-Link, allgemeine Datenschutzerklärung des Vereins, Verantwortlicher, Zusatztext
            "legal": {k: lg.get("legal_" + k, "") for k in LEGAL_KEYS},
        }
    return _cache


def invalidate() -> None:
    global _cache
    _cache = None


LEGAL_KEYS = ("imprint_url", "privacy_url", "controller", "extra")
URL_RE = re.compile(r"^https?://\S+$")


def save_legal(db, imprint_url: str, privacy_url: str, controller: str, extra: str) -> str:
    """Speichert die Angaben für Impressum und Datenschutz. Gibt eine Fehlermeldung zurück oder ''."""
    imprint_url, privacy_url = imprint_url.strip(), privacy_url.strip()
    for url in (imprint_url, privacy_url):
        if url and not URL_RE.match(url):
            return "Links bitte vollständig mit https:// angeben."
    vals = {"imprint_url": imprint_url[:500], "privacy_url": privacy_url[:500],
            "controller": controller.strip()[:1000], "extra": extra.strip()[:5000]}
    for k, v in vals.items():
        models.set_setting(db, "legal_" + k, v)
    db.commit()
    invalidate()
    return ""


def save(db, name: str, title: str, color: str) -> str:
    color = color.strip()
    if color and not COLOR_RE.match(color):
        return "Die Farbe bitte als #RRGGBB angeben, z. B. #1041B7."
    models.set_setting(db, "brand_name", name.strip()[:120])
    models.set_setting(db, "brand_title", title.strip()[:160])
    models.set_setting(db, "brand_color", color.upper())
    db.commit()
    invalidate()
    return ""
