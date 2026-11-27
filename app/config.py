"""Chemins de l'application. JOBSWIPE_DATA permet de changer le dossier de données (tests)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "static"


def data_dir() -> Path:
    return Path(os.environ.get("JOBSWIPE_DATA", ROOT / "data"))


def db_path() -> Path:
    return data_dir() / "jobs.db"


def profile_dir() -> Path:
    return data_dir() / "profile"


def output_dir() -> Path:
    return data_dir() / "outputs"


def ensure_dirs() -> None:
    for d in (data_dir(), profile_dir(), output_dir()):
        d.mkdir(parents=True, exist_ok=True)
