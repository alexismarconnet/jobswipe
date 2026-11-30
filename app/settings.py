"""Réglages persistés (table settings, une valeur JSON par clé)."""
import copy
import json

from .db import get_conn

DEFAULTS: dict = {
    # Recherche
    "keywords": [],
    "excluded": ["stage", "alternance", "apprentissage"],
    "city": "",
    "radius_km": 30,
    "contracts": [],            # parmi CDI, CDD, Intérim, Freelance
    "max_age_days": 7,
    "collect_hour": 8,
    "sources_enabled": {"france_travail": True, "adzuna": True, "hellowork": True, "freework": True,
                        "service_public": True, "email": True},
    # Identifiants API
    "france_travail_client_id": "",
    "france_travail_client_secret": "",
    "adzuna_app_id": "",
    "adzuna_app_key": "",
    # Alertes e-mail (IMAP, lecture seule)
    "imap_host": "imap.gmail.com",
    "imap_user": "",
    "imap_password": "",
    "imap_folder": "INBOX",
    "email_days": 7,
    # Claude
    "claude_command": "claude",
    "claude_model": "",
    "letter_mode": "targeted",   # minimal | targeted | free
    # Suivi des candidatures
    "followup_days": 10,        # relance conseillée après N jours sans nouvelle
    "no_response_days": 30,     # proposer « Sans réponse » après N jours
    # Profil (texte libre)
    "profile_extra": "",
    "cv_filename": "",
    "letter_filename": "",
}

CONTRACTS = ["CDI", "CDD", "Intérim", "Freelance"]


def get_settings() -> dict:
    s = copy.deepcopy(DEFAULTS)
    with get_conn() as conn:
        for row in conn.execute("SELECT key, value FROM settings"):
            if row["key"] in s:
                s[row["key"]] = json.loads(row["value"])
    # complète les sources ajoutées après coup
    s["sources_enabled"] = {**DEFAULTS["sources_enabled"], **s["sources_enabled"]}
    return s


def update_settings(patch: dict) -> dict:
    with get_conn() as conn:
        for key, value in patch.items():
            if key not in DEFAULTS:
                continue
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )
    return get_settings()
