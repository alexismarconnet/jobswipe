"""Suivi des candidatures : étapes, historique, offres retirées, relances, entretiens, statistiques."""
import csv
import io
import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from . import claude_cli, config, db, docx_tools, profile
from .settings import get_settings

STAGES = {
    "to_apply": "À envoyer",
    "sent": "Envoyée",
    "followed_up": "Relancée",
    "interview": "Entretien",
    "offer": "Offre reçue",
    "accepted": "Acceptée",
    "rejected": "Refusée",
    "withdrawn": "Abandonnée",
    "no_response": "Sans réponse",
}
WAITING_STAGES = ("sent", "followed_up")           # en attente d'une réponse
ANSWERED_STAGES = ("interview", "offer", "accepted", "rejected")
CHANNELS = {"site": "Site de l'offre", "email": "E-mail", "linkedin": "LinkedIn", "other": "Autre"}
INTERVIEW_KINDS = {"phone": "Téléphone", "visio": "Visio", "onsite": "Sur site", "test": "Test technique"}
OUTCOMES = {"": "À compléter", "waiting": "En attente", "positive": "Positif", "negative": "Négatif"}
TRACKING_FIELDS = ("sent_at", "channel", "contact_name", "contact_email", "contact_phone", "tracking_notes")
INTERVIEW_FIELDS = ("offer_id", "title", "start", "duration_min", "kind", "location", "people", "notes", "outcome")


def _parse(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


# --- Historique et étapes ------------------------------------------------------

def add_event(offer_id: int, text: str, kind: str = "note", at: str | None = None) -> dict:
    with db.get_conn() as conn:
        eid = conn.execute("INSERT INTO application_events(offer_id, at, kind, text) VALUES(?,?,?,?)",
                           (offer_id, at or db.now(), kind, text.strip())).lastrowid
        return dict(conn.execute("SELECT * FROM application_events WHERE id = ?", (eid,)).fetchone())


def delete_event(event_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM application_events WHERE id = ?", (event_id,))


def events(offer_id: int) -> list[dict]:
    with db.get_conn() as conn:
        return db.rows(conn.execute("SELECT * FROM application_events WHERE offer_id = ? ORDER BY at DESC, id DESC",
                                    (offer_id,)))


def _ensure_application(conn, offer_id: int) -> None:
    conn.execute("INSERT OR IGNORE INTO applications(offer_id, status, created_at, updated_at) VALUES(?, 'none', ?, ?)",
                 (offer_id, db.now(), db.now()))


def set_stage(offer_id: int, stage: str, date: str | None = None, note: str = "") -> None:
    """Change l'étape d'une candidature et l'inscrit dans l'historique."""
    if stage not in STAGES:
        raise ValueError(f"Étape inconnue : {stage}")
    now = db.now()
    with db.get_conn() as conn:
        _ensure_application(conn, offer_id)
        row = conn.execute("SELECT stage, sent_at FROM applications WHERE offer_id = ?", (offer_id,)).fetchone()
        if row["stage"] == stage and not note:
            return
        fields = {"stage": stage, "stage_changed_at": now, "updated_at": now}
        if stage == "sent" and not row["sent_at"]:
            fields["sent_at"] = (date or now)[:10]
            fields["sent"] = 1
        if stage == "to_apply":
            fields["sent"] = 0
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE applications SET {sets} WHERE offer_id = ?", (*fields.values(), offer_id))
    text = f"Étape : {STAGES[stage]}" + (f" — {note}" if note else "")
    add_event(offer_id, text, "stage", at=(f"{date}T{now[11:]}" if date and len(date) == 10 else None))


def update_tracking(offer_id: int, data: dict) -> dict:
    fields = {k: str(data[k] or "") for k in TRACKING_FIELDS if k in data}
    with db.get_conn() as conn:
        _ensure_application(conn, offer_id)
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE applications SET {sets}, updated_at = ? WHERE offer_id = ?",
                         (*fields.values(), db.now(), offer_id))
    return tracking_detail(offer_id)


def tracking_detail(offer_id: int) -> dict:
    with db.get_conn() as conn:
        row = conn.execute("SELECT stage, sent_at, channel, contact_name, contact_email, contact_phone, tracking_notes, "
                           "stage_changed_at, followup_text FROM applications WHERE offer_id = ?", (offer_id,)).fetchone()
        its = db.rows(conn.execute("SELECT * FROM interviews WHERE offer_id = ? ORDER BY start", (offer_id,)))
    out = dict(row) if row else {"stage": "to_apply"}
    out["events"] = events(offer_id)
    out["interviews"] = its
    out.update(reminder(out))
    return out


# --- Retirer / restaurer / supprimer -----------------------------------------

def remove(offer_ids: list[int]) -> int:
    with db.get_conn() as conn:
        n = sum(conn.execute("UPDATE offers SET status = 'removed' WHERE id = ? AND status = 'liked'", (i,)).rowcount
                for i in offer_ids)
        # une génération en attente ne doit pas tourner pour une offre retirée
        for i in offer_ids:
            conn.execute("UPDATE applications SET status = 'none', error = '' WHERE offer_id = ? "
                         "AND status IN ('pending', 'running')", (i,))
    return n


def restore(offer_ids: list[int]) -> int:
    with db.get_conn() as conn:
        n = sum(conn.execute("UPDATE offers SET status = 'liked' WHERE id = ? AND status = 'removed'", (i,)).rowcount
                for i in offer_ids)
    return n


def purge(offer_ids: list[int]) -> int:
    """Suppression définitive : documents générés effacés, offre masquée (elle ne sera pas recollectée)."""
    root = config.output_dir().resolve()
    n = 0
    for i in offer_ids:
        with db.get_conn() as conn:
            off = conn.execute("SELECT status FROM offers WHERE id = ?", (i,)).fetchone()
            if not off or off["status"] != "removed":
                continue
            app = conn.execute("SELECT output_dir FROM applications WHERE offer_id = ?", (i,)).fetchone()
            folder = Path(app["output_dir"]).resolve() if app and app["output_dir"] else None
            if folder and root in folder.parents and folder.exists():
                shutil.rmtree(folder)
            conn.execute("DELETE FROM applications WHERE offer_id = ?", (i,))
            conn.execute("DELETE FROM application_events WHERE offer_id = ?", (i,))
            conn.execute("UPDATE interviews SET offer_id = NULL WHERE offer_id = ?", (i,))
            conn.execute("UPDATE offers SET status = 'purged', description = '' WHERE id = ?", (i,))
            n += 1
    return n


# --- Relances -----------------------------------------------------------------

def reminder(app: dict, settings: dict | None = None, now: datetime | None = None) -> dict:
    """followup_due : relance conseillée ; suggest_no_response : proposer « Sans réponse »."""
    settings = settings or get_settings()
    now = now or datetime.now()
    out = {"days_since_sent": None, "followup_due": False, "suggest_no_response": False}
    sent = _parse(app.get("sent_at") or "")
    if sent:
        out["days_since_sent"] = (now - sent).days
    if app.get("stage") not in WAITING_STAGES:
        return out
    since = _parse(app.get("stage_changed_at") or "") or sent
    if not since:
        return out
    idle = (now - since).days
    total = (now - sent).days if sent else idle
    if total >= int(settings["no_response_days"]):
        out["suggest_no_response"] = True
    elif idle >= int(settings["followup_days"]):
        out["followup_due"] = True
    return out


# --- Liste, statistiques, export -----------------------------------------------

def list_tracked() -> list[dict]:
    """Candidatures envoyées (toutes étapes sauf « À envoyer »)."""
    settings = get_settings()
    with db.get_conn() as conn:
        items = db.rows(conn.execute(
            "SELECT o.id, o.title, o.company, o.location, o.contract, o.url, o.source, o.origin, "
            "a.stage, a.sent_at, a.channel, a.stage_changed_at, a.contact_name, "
            "(SELECT MAX(at) FROM application_events e WHERE e.offer_id = o.id) AS last_event, "
            "(SELECT MIN(start) FROM interviews i WHERE i.offer_id = o.id AND i.start >= ?) AS next_interview "
            "FROM applications a JOIN offers o ON o.id = a.offer_id "
            "WHERE o.status = 'liked' AND a.stage != 'to_apply'", (datetime.now().isoformat(timespec="minutes"),)))
    for it in items:
        it.update(reminder(it, settings))
        it["last_activity"] = max(x for x in (it["last_event"] or "", it["stage_changed_at"] or "", it["sent_at"] or ""))
    items.sort(key=lambda x: x["last_activity"], reverse=True)
    return items


def stats(items: list[dict] | None = None, now: datetime | None = None) -> dict:
    items = list_tracked() if items is None else items
    now = now or datetime.now()
    by_stage = {k: 0 for k in STAGES if k != "to_apply"}
    for it in items:
        by_stage[it["stage"]] = by_stage.get(it["stage"], 0) + 1
    week_start = (now - timedelta(days=now.weekday())).date().isoformat()
    month_start = now.date().replace(day=1).isoformat()
    sent_dates = [it["sent_at"] for it in items if it["sent_at"]]
    answered = [it for it in items if it["stage"] in ANSWERED_STAGES]
    interviews = [it for it in items if it["stage"] in ("interview", "offer", "accepted")]
    with db.get_conn() as conn:
        # délai de réponse : de l'envoi au premier passage à une étape « réponse »
        delays = []
        for it in answered:
            row = conn.execute("SELECT MIN(at) FROM application_events WHERE offer_id = ? AND kind = 'stage' "
                               "AND (text LIKE 'Étape : Entretien%' OR text LIKE 'Étape : Refusée%' "
                               "OR text LIKE 'Étape : Offre reçue%')", (it["id"],)).fetchone()
            s, r = _parse(it["sent_at"]), _parse(row[0] or "")
            if s and r and r >= s:
                delays.append((r - s).days)
    total = len(items)
    by_source: dict[str, int] = {}
    for it in items:
        by_source[it["source"]] = by_source.get(it["source"], 0) + 1
    return {
        "total": total,
        "by_stage": by_stage,
        "this_week": sum(d >= week_start for d in sent_dates),
        "this_month": sum(d >= month_start for d in sent_dates),
        "response_rate": round(100 * len(answered) / total) if total else 0,
        "interview_rate": round(100 * len(interviews) / total) if total else 0,
        "avg_response_days": round(sum(delays) / len(delays), 1) if delays else None,
        "by_source": by_source,
        "followups_due": sum(it["followup_due"] for it in items),
        "no_response_suggested": sum(it["suggest_no_response"] for it in items),
    }


def source_label(source: str, origin: str = "") -> str:
    if source == "manual":
        return "Ajout manuel" + (f" · {origin}" if origin else "")
    if source.startswith("site:"):
        return f"Site carrière · {source[5:]}"
    return source


def export_csv() -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Date d'envoi", "Entreprise", "Poste", "Lieu", "Contrat", "Lien de l'offre", "Canal", "Étape",
                "Contact", "Entretiens", "Source"])
    with db.get_conn() as conn:
        for it in list_tracked():
            dates = [r[0].replace("T", " ") for r in
                     conn.execute("SELECT start FROM interviews WHERE offer_id = ? ORDER BY start", (it["id"],))]
            w.writerow([it["sent_at"], it["company"], it["title"], it["location"], it["contract"], it["url"],
                        CHANNELS.get(it["channel"], it["channel"]), STAGES.get(it["stage"], it["stage"]),
                        it["contact_name"], ", ".join(dates), source_label(it["source"], it.get("origin", ""))])
    return "﻿" + buf.getvalue()   # BOM : accents corrects à l'ouverture dans Excel


# --- Entretiens ---------------------------------------------------------------

def _interview_row(conn, iid: int) -> dict | None:
    row = conn.execute("SELECT i.*, o.title AS offer_title, o.company AS offer_company FROM interviews i "
                       "LEFT JOIN offers o ON o.id = i.offer_id WHERE i.id = ?", (iid,)).fetchone()
    return dict(row) if row else None


def list_interviews(start: str | None = None, end: str | None = None) -> list[dict]:
    q = ("SELECT i.*, o.title AS offer_title, o.company AS offer_company FROM interviews i "
         "LEFT JOIN offers o ON o.id = i.offer_id WHERE 1=1")
    args: list = []
    if start:
        q += " AND i.start >= ?"
        args.append(start)
    if end:
        q += " AND i.start < ?"
        args.append(end)
    with db.get_conn() as conn:
        return db.rows(conn.execute(q + " ORDER BY i.start", args))


def _clean_interview(data: dict) -> dict:
    out = {}
    for k in INTERVIEW_FIELDS:
        if k not in data:
            continue
        v = data[k]
        if k == "offer_id":
            out[k] = int(v) if v not in (None, "", 0, "0") else None
        elif k == "duration_min":
            out[k] = max(5, int(v or 60))
        else:
            out[k] = str(v or "").strip()
    if "start" in out:
        if not _parse(out["start"]):
            raise ValueError("Date et heure de l'entretien invalides.")
        out["start"] = out["start"][:16]
    if "kind" in out and out["kind"] not in INTERVIEW_KINDS:
        out["kind"] = "visio"
    if "outcome" in out and out["outcome"] not in OUTCOMES:
        out["outcome"] = ""
    return out


def create_interview(data: dict) -> dict:
    fields = _clean_interview(data)
    if "start" not in fields:
        raise ValueError("La date de l'entretien est obligatoire.")
    fields["created_at"] = db.now()
    with db.get_conn() as conn:
        cols = ", ".join(fields)
        iid = conn.execute(f"INSERT INTO interviews({cols}) VALUES({', '.join('?' * len(fields))})",
                           tuple(fields.values())).lastrowid
        it = _interview_row(conn, iid)
    if it["offer_id"]:
        when = it["start"].replace("T", " à ")
        add_event(it["offer_id"], f"Entretien planifié le {when} ({INTERVIEW_KINDS[it['kind']]})", "interview")
        with db.get_conn() as conn:
            row = conn.execute("SELECT stage FROM applications WHERE offer_id = ?", (it["offer_id"],)).fetchone()
        if not row or row["stage"] in ("to_apply", "sent", "followed_up", "no_response"):
            if not row or row["stage"] == "to_apply":
                set_stage(it["offer_id"], "sent")
            set_stage(it["offer_id"], "interview")
    return it


def update_interview(iid: int, data: dict) -> dict | None:
    fields = _clean_interview(data)
    with db.get_conn() as conn:
        before = _interview_row(conn, iid)
        if not before:
            return None
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE interviews SET {sets} WHERE id = ?", (*fields.values(), iid))
        it = _interview_row(conn, iid)
    if it["offer_id"] and fields.get("outcome") and fields["outcome"] != before["outcome"]:
        add_event(it["offer_id"], f"Résultat de l'entretien du {it['start'][:10]} : {OUTCOMES[it['outcome']]}", "interview")
    return it


def delete_interview(iid: int) -> None:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM interviews WHERE id = ?", (iid,))


def agenda_summary(now: datetime | None = None) -> dict:
    now_s = (now or datetime.now()).isoformat(timespec="minutes")
    with db.get_conn() as conn:
        nxt = conn.execute("SELECT i.*, o.title AS offer_title, o.company AS offer_company FROM interviews i "
                           "LEFT JOIN offers o ON o.id = i.offer_id WHERE i.start >= ? ORDER BY i.start LIMIT 1",
                           (now_s,)).fetchone()
        to_complete = db.rows(conn.execute(
            "SELECT i.*, o.title AS offer_title, o.company AS offer_company FROM interviews i "
            "LEFT JOIN offers o ON o.id = i.offer_id WHERE i.start < ? AND i.outcome = '' ORDER BY i.start DESC",
            (now_s,)))
    return {"next": dict(nxt) if nxt else None, "to_complete": to_complete}


# --- Textes rédigés par Claude -------------------------------------------------

def _offer(offer_id: int) -> dict:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
    if not row:
        raise ValueError("Offre introuvable")
    return dict(row)


def _sent_letter(offer_id: int) -> str:
    with db.get_conn() as conn:
        row = conn.execute("SELECT files FROM applications WHERE offer_id = ?", (offer_id,)).fetchone()
    path = json.loads(row["files"]).get("letter") if row and row["files"] else None
    if path and Path(path).exists():
        return docx_tools.plain_text(path)
    return "(lettre non disponible)"


def _offer_block(o: dict) -> str:
    return (f"Intitulé : {o['title']}\nEntreprise : {o['company'] or '(non précisée)'}\nLieu : {o['location']}\n"
            f"Contrat : {o['contract']}\nDescription :\n{(o['description'] or '(pas de description)')[:8000]}")


def _history(offer_id: int) -> str:
    evs = list(reversed(events(offer_id)))
    return "\n".join(f"- {e['at'][:10]} : {e['text']}" for e in evs) or "(aucun)"


FOLLOWUP_PROMPT = """Rédige un e-mail de relance pour une candidature restée sans réponse.

# Offre
{offer}

# Historique de la candidature
Envoyée le : {sent_at}
{history}
Contact connu : {contact}

# Lettre de motivation envoyée
{letter}

Consignes : en français, court (6 à 10 lignes), poli et direct, sans insistance ni formule creuse.
Rappelle le poste et la date d'envoi, redis en une phrase l'intérêt du candidat et un atout concret tiré
de sa lettre, propose un échange. Commence par une ligne « Objet : … ». Réponds uniquement avec l'e-mail.
"""

PREP_PROMPT = """Prépare le candidat à un entretien d'embauche.

# Entretien
Date : {start} — Type : {kind} — Interlocuteurs : {people}
Notes du candidat : {notes}

# Offre
{offer}

# Profil détaillé du candidat
{profile}

# Lettre de motivation envoyée
{letter}

Rédige en français une fiche de préparation structurée avec ces titres :
1. L'essentiel en 30 secondes (pitch de présentation adapté au poste)
2. Questions probables et pistes de réponse (8 à 10, appuyées sur des expériences RÉELLES du profil)
3. Expériences et réalisations à mettre en avant
4. Points faibles ou écarts avec l'offre, et comment les aborder
5. Questions à poser au recruteur (5 à 6)
6. Rappels pratiques selon le type d'entretien
N'invente aucune expérience. Réponds uniquement avec la fiche.
"""

THANKS_PROMPT = """Rédige un court e-mail de remerciement après un entretien d'embauche.

# Entretien
Date : {start} — Type : {kind} — Interlocuteurs : {people}
Notes du candidat sur l'entretien : {notes}

# Offre
{offer}

Consignes : en français, 5 à 8 lignes, chaleureux mais professionnel. Remercie pour l'échange, reprends
un point précis évoqué si les notes en mentionnent un, réaffirme la motivation. Commence par une ligne
« Objet : … ». Réponds uniquement avec l'e-mail.
"""


def draft_followup(offer_id: int) -> str:
    o = _offer(offer_id)
    t = tracking_detail(offer_id)
    contact = ", ".join(x for x in (t.get("contact_name"), t.get("contact_email")) if x) or "(inconnu)"
    text = claude_cli.run(FOLLOWUP_PROMPT.format(offer=_offer_block(o), sent_at=t.get("sent_at") or "(inconnue)",
                                                 history=_history(offer_id), contact=contact,
                                                 letter=_sent_letter(offer_id)), get_settings(), timeout=180).strip()
    with db.get_conn() as conn:
        conn.execute("UPDATE applications SET followup_text = ? WHERE offer_id = ?", (text, offer_id))
    return text


def _interview_prompt(template: str, iid: int, with_profile: bool) -> tuple[dict, str]:
    with db.get_conn() as conn:
        it = _interview_row(conn, iid)
    if not it:
        raise ValueError("Entretien introuvable")
    o = _offer(it["offer_id"]) if it["offer_id"] else {"title": it["title"], "company": "", "location": "",
                                                       "contract": "", "description": ""}
    values = dict(start=it["start"].replace("T", " à "), kind=INTERVIEW_KINDS.get(it["kind"], it["kind"]),
                  people=it["people"] or "(non précisés)", notes=it["notes"] or "(aucune)", offer=_offer_block(o))
    if with_profile:
        values["profile"] = profile.profile_text()
        values["letter"] = _sent_letter(it["offer_id"]) if it["offer_id"] else "(non disponible)"
    return it, template.format(**values)


def draft_prep(iid: int) -> str:
    it, prompt = _interview_prompt(PREP_PROMPT, iid, with_profile=True)
    text = claude_cli.run(prompt, get_settings(), timeout=300).strip()
    with db.get_conn() as conn:
        conn.execute("UPDATE interviews SET prep_text = ? WHERE id = ?", (text, iid))
    return text


def draft_thanks(iid: int) -> str:
    it, prompt = _interview_prompt(THANKS_PROMPT, iid, with_profile=False)
    text = claude_cli.run(prompt, get_settings(), timeout=180).strip()
    with db.get_conn() as conn:
        conn.execute("UPDATE interviews SET thanks_text = ? WHERE id = ?", (text, iid))
    return text

