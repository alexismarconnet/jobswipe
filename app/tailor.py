"""Adaptation du CV et de la lettre pour une offre retenue (file d'attente en arrière-plan)."""
import json
import logging
import queue
import re
import shutil
import subprocess
import threading
from datetime import date
from pathlib import Path

from . import claude_cli, config, db, docx_tools, profile
from .settings import get_settings
from .sources.base import strip_accents

log = logging.getLogger(__name__)
_queue: "queue.Queue[int]" = queue.Queue()
_worker: threading.Thread | None = None

MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]

PROMPT = """Tu es un expert du recrutement en France. Tu adaptes le CV et la lettre de motivation
d'un candidat à une offre d'emploi précise.

# Offre
Intitulé : {title}
Entreprise : {company}
Lieu : {location}
Contrat : {contract}
Salaire : {salary}
Description :
{description}

# Profil détaillé du candidat (SOURCE DE VÉRITÉ)
{profile}

# CV actuel (un paragraphe par ligne, préfixé par son numéro)
{cv}

# Lettre de motivation actuelle (un paragraphe par ligne, préfixé par son numéro)
{letter}

# Consignes
- N'invente JAMAIS d'expérience, de diplôme, de compétence, de chiffre ou de date absents du profil
  détaillé ou du CV. Tu peux reformuler, réordonner les mots, mettre en avant, et puiser dans le
  profil détaillé des éléments pertinents absents du CV actuel.
- CV : garde la même structure. Modifie surtout le titre/accroche, le résumé, les compétences et la
  formulation des missions pour coller au vocabulaire de l'offre. Garde une longueur proche de
  l'original pour chaque paragraphe (la mise en page doit tenir sur la même surface).
- Lettre : réécris-la entièrement pour cette entreprise et ce poste (accroche, adéquation
  profil/poste, motivation pour l'entreprise, conclusion). Mets la date du jour ({today}) et le
  destinataire/l'entreprise si la lettre en contient. Ton professionnel, naturel, sans formules creuses.
- Ne modifie pas les coordonnées du candidat.

# Format de réponse
Réponds UNIQUEMENT avec un objet JSON, sans texte autour :
{{
  "cv": [{{"index": 3, "text": "nouveau texte du paragraphe 3"}}],
  "letter": [{{"index": 5, "text": "nouveau texte", "insert_after": ["paragraphe ajouté après le 5"]}}],
  "notes": "3 à 6 puces courtes : points forts du candidat pour ce poste, écarts éventuels, conseils pour l'entretien"
}}
- Ne liste que les paragraphes que tu modifies. "text": "" supprime un paragraphe.
- "insert_after" (facultatif) ajoute des paragraphes avec la même mise en forme.
- Utilise uniquement les numéros de paragraphes fournis.
"""


def today_fr() -> str:
    d = date.today()
    return f"{d.day} {MOIS[d.month - 1]} {d.year}"


def _numbered(paragraphs: list[dict]) -> str:
    return "\n".join(f"[{p['index']}] {p['text']}" for p in paragraphs) or "(aucun document)"


def build_prompt(offer: dict, cv_pars: list[dict], letter_pars: list[dict]) -> str:
    return PROMPT.format(
        title=offer["title"], company=offer["company"] or "(non précisée)", location=offer["location"],
        contract=offer["contract"], salary=offer["salary"] or "(non précisé)",
        description=(offer["description"] or "(pas de description)")[:12000],
        profile=profile.profile_text(), cv=_numbered(cv_pars), letter=_numbered(letter_pars), today=today_fr(),
    )


def validate(data, cv_pars: list[dict], letter_pars: list[dict]) -> dict:
    if not isinstance(data, dict):
        raise ValueError("La réponse n'est pas un objet JSON")
    out = {"notes": data.get("notes") if isinstance(data.get("notes"), str) else ""}
    if isinstance(data.get("notes"), list):
        out["notes"] = "\n".join(f"• {n}" for n in data["notes"])
    for key, pars in (("cv", cv_pars), ("letter", letter_pars)):
        allowed = {p["index"] for p in pars}
        edits = []
        for e in data.get(key) or []:
            if not isinstance(e, dict) or e.get("index") not in allowed:
                continue
            clean = {"index": e["index"]}
            if isinstance(e.get("text"), str):
                clean["text"] = e["text"]
            if isinstance(e.get("insert_after"), list):
                clean["insert_after"] = [str(x) for x in e["insert_after"] if str(x).strip()]
            edits.append(clean)
        out[key] = edits
    return out


def slug(text: str, n: int = 30) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", strip_accents(text or "")).strip("-")
    return s[:n].strip("-") or "x"


def _to_pdf(docx_path: Path) -> Path | None:
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        return None
    try:
        subprocess.run([office, "--headless", "--convert-to", "pdf", "--outdir", str(docx_path.parent), str(docx_path)],
                       capture_output=True, timeout=120, check=True)
    except (subprocess.SubprocessError, OSError) as e:
        log.warning("Conversion PDF impossible : %s", e)
        return None
    pdf = docx_path.with_suffix(".pdf")
    return pdf if pdf.exists() else None


def _set(offer_id: int, **fields) -> None:
    fields["updated_at"] = db.now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    with db.get_conn() as conn:
        conn.execute(f"UPDATE applications SET {sets} WHERE offer_id = ?", (*fields.values(), offer_id))


def _still_wanted(offer_id: int) -> bool:
    with db.get_conn() as conn:
        return conn.execute("SELECT 1 FROM applications WHERE offer_id = ?", (offer_id,)).fetchone() is not None


def process(offer_id: int) -> None:
    if not _still_wanted(offer_id):
        return
    _set(offer_id, status="running", error="")
    try:
        with db.get_conn() as conn:
            offer = dict(conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone())
        cv_src, letter_src = profile.doc_path("cv"), profile.doc_path("letter")
        if not cv_src.exists() and not letter_src.exists():
            raise ValueError("Aucun CV ni lettre importés (onglet « Mon profil »).")
        cv_pars = docx_tools.read_paragraphs(cv_src) if cv_src.exists() else []
        letter_pars = docx_tools.read_paragraphs(letter_src) if letter_src.exists() else []

        prompt = build_prompt(offer, cv_pars, letter_pars)
        settings = get_settings()
        result, last_err = None, None
        for _ in range(2):  # une nouvelle tentative si le JSON est invalide
            try:
                result = validate(claude_cli.parse_json(claude_cli.run(prompt, settings)), cv_pars, letter_pars)
                break
            except (ValueError, json.JSONDecodeError) as e:
                last_err = e
        if result is None:
            raise ValueError(f"Réponse de Claude inexploitable : {last_err}")
        if not _still_wanted(offer_id):  # swipe annulé pendant la génération
            return

        folder = config.output_dir() / f"{date.today().isoformat()}_{slug(offer['company'])}_{slug(offer['title'])}_{offer_id}"
        folder.mkdir(parents=True, exist_ok=True)
        files = {}
        if cv_src.exists():
            files["cv"] = str(folder / "CV.docx")
            docx_tools.apply_edits(cv_src, files["cv"], result["cv"])
        if letter_src.exists():
            files["letter"] = str(folder / "Lettre.docx")
            docx_tools.apply_edits(letter_src, files["letter"], result["letter"])
        for kind in list(files):
            pdf = _to_pdf(Path(files[kind]))
            if pdf:
                files[f"{kind}_pdf"] = str(pdf)
        (folder / "notes.txt").write_text(result["notes"], encoding="utf-8")
        _set(offer_id, status="ready", notes=result["notes"], output_dir=str(folder), files=json.dumps(files))
    except Exception as e:
        log.exception("Adaptation de l'offre %s", offer_id)
        _set(offer_id, status="error", error=str(e)[:1000])


def enqueue(offer_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO applications(offer_id, status, created_at, updated_at) VALUES(?, 'pending', ?, ?) "
            "ON CONFLICT(offer_id) DO UPDATE SET status = 'pending', error = '', updated_at = excluded.updated_at",
            (offer_id, db.now(), db.now()),
        )
    _queue.put(offer_id)


def cancel(offer_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM applications WHERE offer_id = ?", (offer_id,))


def _loop() -> None:
    while True:
        offer_id = _queue.get()
        try:
            process(offer_id)
        finally:
            _queue.task_done()


def start_worker() -> None:
    global _worker
    if _worker and _worker.is_alive():
        return
    _worker = threading.Thread(target=_loop, daemon=True, name="tailor")
    _worker.start()
    with db.get_conn() as conn:  # reprend ce qui était en cours à la fermeture précédente
        pending = [r[0] for r in conn.execute(
            "SELECT offer_id FROM applications WHERE status IN ('pending', 'running') ORDER BY created_at")]
    for offer_id in pending:
        _queue.put(offer_id)
