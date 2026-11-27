"""Profil mémorisé : parcours professionnel, parcours académique, infos complémentaires, documents."""
import re
import shutil
from pathlib import Path

from . import claude_cli, config, db, docx_tools
from .settings import get_settings, update_settings
from .sources.base import strip_accents

EXPERIENCE_FIELDS = ["title", "company", "sector", "location", "start", "end", "contract",
                     "missions", "achievements", "skills"]
EDUCATION_FIELDS = ["degree", "school", "start", "end", "specialty", "honors", "projects", "certifications"]
TABLES = {"experiences": EXPERIENCE_FIELDS, "educations": EDUCATION_FIELDS}
DOC_KINDS = {"cv": ("cv.docx", "cv_filename"), "letter": ("lettre.docx", "letter_filename")}


# --- Fiches (expériences / formations) --------------------------------------

def list_items(table: str) -> list[dict]:
    with db.get_conn() as conn:
        return db.rows(conn.execute(f"SELECT * FROM {table} ORDER BY position, id"))


def create_item(table: str, data: dict) -> dict:
    fields = TABLES[table]
    values = {f: str(data.get(f, "") or "") for f in fields}
    with db.get_conn() as conn:
        pos = conn.execute(f"SELECT COALESCE(MAX(position), -1) + 1 FROM {table}").fetchone()[0]
        cols = ", ".join(["position", *fields])
        marks = ", ".join("?" * (len(fields) + 1))
        new_id = conn.execute(f"INSERT INTO {table}({cols}) VALUES({marks})", (pos, *values.values())).lastrowid
        return dict(conn.execute(f"SELECT * FROM {table} WHERE id = ?", (new_id,)).fetchone())


def update_item(table: str, item_id: int, data: dict) -> dict | None:
    fields = [f for f in TABLES[table] if f in data]
    with db.get_conn() as conn:
        if fields:
            sets = ", ".join(f"{f} = ?" for f in fields)
            conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*[str(data[f] or "") for f in fields], item_id))
        row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None


def delete_item(table: str, item_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))


def reorder(table: str, ids: list[int]) -> None:
    with db.get_conn() as conn:
        for pos, item_id in enumerate(ids):
            conn.execute(f"UPDATE {table} SET position = ? WHERE id = ?", (pos, item_id))


# --- Documents ---------------------------------------------------------------

def doc_path(kind: str) -> Path:
    return config.profile_dir() / DOC_KINDS[kind][0]


def original_pdf_path(kind: str) -> Path:
    return doc_path(kind).with_name(f"{kind}_original.pdf")


def save_document(kind: str, filename: str, fileobj) -> dict:
    """Enregistre le modèle (.docx). Un PDF est converti en .docx ; l'original est conservé."""
    config.ensure_dirs()
    is_pdf = filename.lower().endswith(".pdf")
    upload = doc_path(kind).with_suffix(".upload.pdf" if is_pdf else ".upload")
    with open(upload, "wb") as f:
        shutil.copyfileobj(fileobj, f)
    converted = doc_path(kind).with_suffix(".converted.docx")
    try:
        if is_pdf:
            try:
                docx_tools.pdf_to_docx(upload, converted)
            except Exception as e:
                raise ValueError(f"PDF illisible ou protégé : {e}")
            if not docx_tools.read_paragraphs(converted):
                raise ValueError("Aucun texte trouvé dans ce PDF (PDF scanné en image ?). "
                                 "Exporte-le depuis ton logiciel d'origine, ou importe un .docx.")
            upload.replace(original_pdf_path(kind))
            converted.replace(doc_path(kind))
        else:
            try:
                docx_tools.read_paragraphs(upload)  # vérifie que c'est bien un .docx lisible
            except Exception as e:
                raise ValueError(f"Fichier .docx illisible : {e}")
            upload.replace(doc_path(kind))
            original_pdf_path(kind).unlink(missing_ok=True)
    finally:
        upload.unlink(missing_ok=True)
        converted.unlink(missing_ok=True)
    update_settings({DOC_KINDS[kind][1]: filename})
    return document_info(kind)


def guess_kind(filename: str, paragraphs: list[dict]) -> str:
    """Devine si un document est un CV ou une lettre (nom du fichier, puis contenu). "" si incertain."""
    name = strip_accents(filename.lower())
    is_letter_name = re.search(r"(^|[^a-z])(lm|lettre|motivation|cover)([^a-z]|$)", name)
    is_cv_name = re.search(r"(^|[^a-z])(cv|resume|curriculum)([^a-z]|$)", name)
    if is_letter_name and not is_cv_name:
        return "letter"
    if is_cv_name and not is_letter_name:
        return "cv"
    text = strip_accents(" ".join(p["text"] for p in paragraphs).lower())
    letter = sum(k in text for k in ("madame, monsieur", "objet :", "je vous prie", "veuillez agreer",
                                     "salutations", "dans l'attente", "ma candidature"))
    cv = sum(k in text for k in ("experiences professionnelles", "experience professionnelle", "formation",
                                 "competences", "langues", "centres d'interet", "loisirs"))
    if letter >= 2 and letter > cv:
        return "letter"
    if cv >= 3 and cv > letter:
        return "cv"
    return ""


def document_info(kind: str) -> dict:
    path = doc_path(kind)
    if not path.exists():
        return {"present": False, "filename": "", "from_pdf": False, "paragraphs": [], "warning": ""}
    filename = get_settings()[DOC_KINDS[kind][1]] or path.name
    paragraphs = docx_tools.read_paragraphs(path)
    guess = guess_kind(filename, paragraphs)
    warning = ""
    if guess and guess != kind:
        warning = ("Ce fichier ressemble à une lettre de motivation, pas à un CV."
                   if kind == "cv" else "Ce fichier ressemble à un CV, pas à une lettre de motivation.")
    return {"present": True, "filename": filename, "from_pdf": original_pdf_path(kind).exists(),
            "paragraphs": paragraphs, "warning": warning}


def swap_documents() -> None:
    """Échange le CV et la lettre (fichiers, PDF d'origine et noms)."""
    pairs = [(doc_path("cv"), doc_path("letter")), (original_pdf_path("cv"), original_pdf_path("letter"))]
    for a, b in pairs:
        tmp = a.with_suffix(a.suffix + ".swap")
        if a.exists():
            a.replace(tmp)
        if b.exists():
            b.replace(a)
        if tmp.exists():
            tmp.replace(b)
    s = get_settings()
    update_settings({"cv_filename": s["letter_filename"], "letter_filename": s["cv_filename"]})


def delete_document(kind: str) -> None:
    doc_path(kind).unlink(missing_ok=True)
    original_pdf_path(kind).unlink(missing_ok=True)
    update_settings({DOC_KINDS[kind][1]: ""})


# --- Texte de profil pour les prompts ----------------------------------------

LABELS = {
    "title": "Poste", "company": "Entreprise", "sector": "Secteur", "location": "Lieu", "contract": "Contrat",
    "missions": "Missions", "achievements": "Réalisations", "skills": "Compétences / outils",
    "degree": "Diplôme", "school": "Établissement", "specialty": "Spécialité", "honors": "Mention",
    "projects": "Projets / mémoire", "certifications": "Certifications",
}


def _format_item(item: dict, fields: list[str]) -> str:
    dates = " – ".join(x for x in (item.get("start"), item.get("end")) if x)
    lines = [f"  Dates : {dates}"] if dates else []
    for f in fields:
        if f in ("start", "end") or not item.get(f):
            continue
        value = item[f].strip().replace("\n", "\n    ")
        lines.append(f"  {LABELS[f]} : {value}")
    return "\n".join(lines)


def profile_text() -> str:
    parts = ["## Parcours professionnel"]
    exps = list_items("experiences")
    parts += [f"- Expérience {i}\n{_format_item(e, EXPERIENCE_FIELDS)}" for i, e in enumerate(exps, 1)] or ["(non renseigné)"]
    parts.append("\n## Parcours académique")
    edus = list_items("educations")
    parts += [f"- Formation {i}\n{_format_item(e, EDUCATION_FIELDS)}" for i, e in enumerate(edus, 1)] or ["(non renseigné)"]
    parts.append("\n## Informations complémentaires")
    parts.append(get_settings()["profile_extra"].strip() or "(non renseigné)")
    return "\n".join(parts)


# --- Pré-remplissage depuis le CV --------------------------------------------

PREFILL_PROMPT = """Tu aides un candidat à structurer son parcours à partir de son CV.
Voici le texte de son CV :

<cv>
{cv}
</cv>

Réponds UNIQUEMENT avec un objet JSON (sans texte autour) de la forme :
{{
  "experiences": [{{"title": "", "company": "", "sector": "", "location": "", "start": "", "end": "",
                    "contract": "", "missions": "", "achievements": "", "skills": ""}}],
  "educations": [{{"degree": "", "school": "", "start": "", "end": "", "specialty": "", "honors": "",
                   "projects": "", "certifications": ""}}],
  "extra": "langues, compétences transverses, centres d'intérêt... présents dans le CV"
}}
Règles : n'invente rien, laisse "" quand l'information n'est pas dans le CV. Expériences de la plus
récente à la plus ancienne. Dates au format « MM/AAAA » ou « AAAA » selon ce qui est disponible.
"""


def prefill_from_cv() -> dict:
    if not doc_path("cv").exists():
        raise ValueError("Importe d'abord ton CV (.docx).")
    settings = get_settings()
    answer = claude_cli.run(PREFILL_PROMPT.format(cv=docx_tools.plain_text(doc_path("cv"))), settings)
    data = claude_cli.parse_json(answer)
    added = {"experiences": 0, "educations": 0}
    for table in ("experiences", "educations"):
        for item in data.get(table) or []:
            if isinstance(item, dict):
                create_item(table, item)
                added[table] += 1
    extra = (data.get("extra") or "").strip()
    if extra:
        current = settings["profile_extra"].strip()
        update_settings({"profile_extra": f"{current}\n\n{extra}".strip() if current else extra})
    return added
