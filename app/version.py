"""Versionsnummer – einzige Quelle für Webseite, Git-Tag (v…) und Image-Tag (v…).

Neue Version: VERSION hier erhöhen, committen, dann siehe „Release“ in CLAUDE.md.
"""
import os

VERSION = "0.4"
# Wird beim Bauen des Images gesetzt (docker build --build-arg GIT_COMMIT=…)
GIT_COMMIT = os.environ.get("GIT_COMMIT", "")[:7]
