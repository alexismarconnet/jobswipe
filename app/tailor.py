"""Adaptation du CV et de la lettre pour une offre retenue (file d'attente en arrière-plan)."""
import difflib
import json
import logging
import queue
import re
import shutil
import subprocess
import threading
import time
from datetime import date
from pathlib import Path

from . import claude_cli, config, db, docx_tools, profile
from .settings import get_settings
from .sources.base import strip_accents

log = logging.getLogger(__name__)
_queue: "queue.Queue[int]" = queue.Queue()
_worker: threading.Thread | None = None
PAUSE_SECONDS = 30 * 60
_pause_until = 0.0   # horodatage (time.time()) jusqu'auquel la file est en pause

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
{letter_rules}
- La date du jour est le {today}.
- Certains paragraphes numérotés de la lettre ou du CV peuvent être les lignes d'un même paragraphe
  (document issu d'un PDF) : garde ce découpage ligne par ligne, ne fusionne pas les lignes.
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


LETTER_RULES = {
    "minimal": """- Lettre — NIVEAU MINIMUM : la lettre fournie est écrite par le candidat et doit rester telle quelle.
  Modifie UNIQUEMENT : l'objet, la date, le destinataire (s'il y en a un), et le nom de l'entreprise ou
  l'intitulé du poste là où la lettre les cite. Toutes les autres phrases restent mot pour mot identiques.
  N'ajoute aucun paragraphe (pas d'"insert_after").""",
    "targeted": """- Lettre — RETOUCHES CIBLÉES : la lettre fournie est écrite par le candidat, c'est la base. Conserve
  à l'identique chaque phrase non concernée par les points suivants. Tu peux :
  1. mettre à jour l'objet, la date et le destinataire ;
  2. adapter les phrases qui visaient l'entreprise ou le poste de la candidature d'origine
     (nom d'entreprise, intitulé, domaine) pour qu'elles visent cette offre ;
  3. ajuster AU PLUS 1 à 2 phrases pour relier le parcours aux attentes principales de l'offre.
  Garde les formulations, le ton, la structure et une longueur proche de l'original. Au plus un
  paragraphe ajouté (par exemple le destinataire).""",
    "free": """- Lettre — RÉÉCRITURE LIBRE : réécris-la pour cette entreprise et ce poste (accroche, adéquation
  profil/poste, motivation pour l'entreprise, conclusion), en gardant le ton du candidat. Mets à jour la
  date et le destinataire/l'entreprise. Ton professionnel, naturel, sans formules creuses.""",
}
# Part minimale du texte de la lettre d'origine qui doit être conservée, par niveau.
LETTER_MIN_KEPT = {"minimal": 0.85, "targeted": 0.60}
MAX_LETTER_INSERTS = {"minimal": 0, "targeted": 1}


def today_fr() -> str:
    d = date.today()
    return f"{d.day} {MOIS[d.month - 1]} {d.year}"


def _numbered(paragraphs: list[dict]) -> str:
    return "\n".join(f"[{p['index']}] {p['text']}" for p in paragraphs) or "(aucun document)"


def build_prompt(offer: dict, cv_pars: list[dict], letter_pars: list[dict], letter_mode: str = "targeted") -> str:
    return PROMPT.format(
        letter_rules=LETTER_RULES.get(letter_mode, LETTER_RULES["targeted"]),
        title=offer["title"], company=offer["company"] or "(non précisée)", location=offer["location"],
        contract=offer["contract"], salary=offer["salary"] or "(non précisé)",
        description=(offer["description"] or "(pas de description)")[:12000],
        profile=profile.profile_text(), cv=_numbered(cv_pars), letter=_numbered(letter_pars), today=today_fr(),
    )


def validate(data, cv_pars: list[dict], letter_pars: list[dict], letter_mode: str = "free") -> dict:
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
    limit = MAX_LETTER_INSERTS.get(letter_mode)
    if limit is not None:  # nombre de paragraphes ajoutés à la lettre plafonné selon le niveau
        for e in out["letter"]:
            extra = e.get("insert_after", [])
            e["insert_after"] = extra[:limit]
            limit -= len(e["insert_after"])
            if not e["insert_after"]:
                e.pop("insert_after")
    return out


def letter_kept_ratio(letter_pars: list[dict], edits: list[dict]) -> float:
    """Part du texte de la lettre d'origine conservée après application des modifications (0 à 1)."""
    texts = {p["index"]: p["text"] for p in letter_pars}
    extra: dict[int, list[str]] = {}
    for e in edits:
        if "text" in e:
            texts[e["index"]] = e["text"]
        extra[e["index"]] = e.get("insert_after", [])
    after = []
    for p in letter_pars:
        if texts[p["index"]].strip():
            after.append(texts[p["index"]])
        after += extra.get(p["index"], [])
    before = " ".join(p["text"] for p in letter_pars)
    return difflib.SequenceMatcher(None, before, " ".join(after), autojunk=False).ratio() if before else 1.0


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
    """Vrai si la génération est toujours demandée (pas annulée) et que l'offre n'a pas été retirée."""
    with db.get_conn() as conn:
        return conn.execute("SELECT 1 FROM applications a JOIN offers o ON o.id = a.offer_id "
                            "WHERE a.offer_id = ? AND o.status = 'liked' AND a.status IN ('pending', 'running')",
                            (offer_id,)).fetchone() is not None


def paused_until() -> float:
    return _pause_until if _pause_until > time.time() else 0.0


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

        settings = get_settings()
        mode = settings.get("letter_mode") or "targeted"
        prompt = build_prompt(offer, cv_pars, letter_pars, mode)
        result = _ask(prompt, settings, cv_pars, letter_pars, mode)

        # Garde-fou : la lettre ne doit pas être plus modifiée que le niveau choisi
        min_kept = LETTER_MIN_KEPT.get(mode)
        if min_kept and letter_pars:
            kept = letter_kept_ratio(letter_pars, result["letter"])
            if kept < min_kept:
                reminder = (f"\n\n# RAPPEL IMPORTANT\nTa réponse précédente ne conservait que {kept:.0%} du texte de la "
                            f"lettre d'origine. Le niveau demandé impose d'en conserver au moins {min_kept:.0%} : "
                            "repars de la lettre fournie et limite-toi strictement aux modifications autorisées.")
                retry = _ask(prompt + reminder, settings, cv_pars, letter_pars, mode)
                retry_kept = letter_kept_ratio(letter_pars, retry["letter"])
                if retry_kept >= kept:
                    result, kept = retry, retry_kept
                if kept < min_kept:
                    result["notes"] = (f"⚠ Lettre plus modifiée que le niveau demandé ({kept:.0%} du texte d'origine "
                                       f"conservé). Relis-la ou régénère-la.\n" + result["notes"])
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
    except claude_cli.ClaudeLimitError as e:  # limite d'usage : pause puis nouvel essai automatique
        global _pause_until
        log.warning("Claude indisponible, pause de la file : %s", e)
        _pause_until = time.time() + PAUSE_SECONDS
        _set(offer_id, status="pending", error=str(e)[:1000])
        _queue.put(offer_id)
    except Exception as e:
        log.exception("Adaptation de l'offre %s", offer_id)
        _set(offer_id, status="error", error=str(e)[:1000])


def _ask(prompt: str, settings: dict, cv_pars: list[dict], letter_pars: list[dict], mode: str) -> dict:
    last_err = None
    for _ in range(2):  # une nouvelle tentative si le JSON est invalide
        try:
            return validate(claude_cli.parse_json(claude_cli.run(prompt, settings)), cv_pars, letter_pars, mode)
        except (ValueError, json.JSONDecodeError) as e:
            last_err = e
    raise ValueError(f"Réponse de Claude inexploitable : {last_err}")


def enqueue(offer_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO applications(offer_id, status, created_at, updated_at) VALUES(?, 'pending', ?, ?) "
            "ON CONFLICT(offer_id) DO UPDATE SET status = 'pending', error = '', updated_at = excluded.updated_at",
            (offer_id, db.now(), db.now()),
        )
    _queue.put(offer_id)


def enqueue_many(ids: list[int]) -> int:
    """Lance la rédaction pour les offres retenues choisies (sauf celles déjà en cours)."""
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    with db.get_conn() as conn:
        todo = [r[0] for r in conn.execute(
            f"SELECT o.id FROM offers o LEFT JOIN applications a ON a.offer_id = o.id WHERE o.id IN ({marks}) "
            "AND o.status = 'liked' AND COALESCE(a.status, 'none') NOT IN ('pending', 'running')", ids)]
    for offer_id in todo:
        enqueue(offer_id)
    return len(todo)


def cancel_pending(offer_id: int) -> bool:
    """Annule une rédaction encore en attente (une rédaction déjà commencée va jusqu'au bout)."""
    with db.get_conn() as conn:
        cur = conn.execute("UPDATE applications SET status = 'none', error = '', updated_at = ? "
                           "WHERE offer_id = ? AND status = 'pending'", (db.now(), offer_id))
        return cur.rowcount > 0


def cancel(offer_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM applications WHERE offer_id = ?", (offer_id,))


def _loop() -> None:
    while True:
        offer_id = _queue.get()
        while time.time() < _pause_until:
            time.sleep(15)
        try:
            process(offer_id)
        finally:
            _queue.task_done()


def retry_errors() -> int:
    """Relance toutes les générations en erreur (offres encore retenues)."""
    with db.get_conn() as conn:
        ids = [r[0] for r in conn.execute(
            "SELECT a.offer_id FROM applications a JOIN offers o ON o.id = a.offer_id "
            "WHERE a.status = 'error' AND o.status = 'liked'")]
    global _pause_until
    _pause_until = 0.0
    for offer_id in ids:
        enqueue(offer_id)
    return len(ids)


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
