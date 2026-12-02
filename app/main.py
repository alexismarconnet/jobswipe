"""Serveur web local de JobSwipe."""
import json
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import claude_cli, collector, companies, config, db, docx_tools, manual, profile, scheduler, tailor, tracking
from .settings import CONTRACTS, get_settings, update_settings
from .sources import SOURCES

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    tailor.start_worker()
    scheduler.start()
    yield
    scheduler.stop()


app = FastAPI(title="JobSwipe", lifespan=lifespan)


@app.middleware("http")
async def no_stale_cache(request, call_next):
    """Le navigateur revalide toujours la page et ses scripts : une mise à jour est visible au rechargement."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# --- Statut ------------------------------------------------------------------

@app.get("/api/status")
def status():
    with db.get_conn() as conn:
        counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM offers GROUP BY status")}
        apps = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM applications GROUP BY status")}
        last = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    with db.get_conn() as conn:
        to_apply = conn.execute("SELECT COUNT(*) FROM offers o JOIN applications a ON a.offer_id = o.id "
                                "WHERE o.status = 'liked' AND a.stage = 'to_apply'").fetchone()[0]
    tracked = tracking.list_tracked()
    return {
        "offers": counts,
        "applications": apps,
        "to_apply": to_apply,
        "tracked": len(tracked),
        "followups_due": sum(t["followup_due"] for t in tracked),
        "agenda": tracking.agenda_summary(),
        "generation_paused_until": tailor.paused_until(),
        "claude_sites_pending": companies.pending_claude(),
        "collecting": collector.is_running(),
        "last_run": dict(last) if last else None,
        "next_run": scheduler.next_run(),
    }


# --- Offres / swipe ----------------------------------------------------------

@app.get("/api/offers/next")
def next_offers(limit: int = 5):
    with db.get_conn() as conn:
        offers = db.rows(conn.execute(
            "SELECT * FROM offers WHERE status = 'new' ORDER BY published_at DESC, id DESC LIMIT ?", (limit,)))
        remaining = conn.execute("SELECT COUNT(*) FROM offers WHERE status = 'new'").fetchone()[0]
    return {"offers": offers, "remaining": remaining}


class Swipe(BaseModel):
    direction: str  # left | right


@app.post("/api/offers/{offer_id}/swipe")
def swipe(offer_id: int, body: Swipe):
    if body.direction not in ("left", "right"):
        raise HTTPException(400, "direction doit valoir left ou right")
    status = "liked" if body.direction == "right" else "rejected"
    with db.get_conn() as conn:
        cur = conn.execute("UPDATE offers SET status = ?, swiped_at = ? WHERE id = ?", (status, db.now(), offer_id))
        if not cur.rowcount:
            raise HTTPException(404, "Offre introuvable")
    return {"ok": True}   # la rédaction par Claude ne démarre qu'à la demande (bouton « Générer »)


@app.post("/api/offers/undo")
def undo():
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT o.id FROM offers o LEFT JOIN applications a ON a.offer_id = o.id "
            "WHERE o.status IN ('liked', 'rejected') AND o.swiped_at IS NOT NULL "
            "AND COALESCE(a.stage, 'to_apply') = 'to_apply' ORDER BY o.swiped_at DESC, o.id DESC LIMIT 1"
        ).fetchone()
        if not row:
            raise HTTPException(404, "Rien à annuler")
        conn.execute("UPDATE offers SET status = 'new', swiped_at = NULL WHERE id = ?", (row["id"],))
    tailor.cancel(row["id"])
    return {"ok": True, "offer_id": row["id"]}


# --- Candidatures retenues ---------------------------------------------------

@app.get("/api/applications")
def applications(trash: bool = False):
    where = ("o.status = 'removed'" if trash
             else "o.status = 'liked' AND COALESCE(a.stage, 'to_apply') = 'to_apply'")
    with db.get_conn() as conn:
        items = db.rows(conn.execute(
            "SELECT o.id, o.title, o.company, o.location, o.contract, o.salary, o.url, o.source, o.swiped_at, "
            "o.published_at, a.status, a.notes, a.error, a.files, a.sent, a.updated_at "
            f"FROM offers o LEFT JOIN applications a ON a.offer_id = o.id WHERE {where} ORDER BY o.swiped_at DESC"))
    for it in items:
        it["files"] = list(json.loads(it["files"] or "{}").keys())
        it["status"] = it["status"] or "none"
    return items


@app.get("/api/applications/{offer_id}")
def application_detail(offer_id: int):
    """Offre complète + texte des documents adaptés (paragraphes modifiés signalés)."""
    with db.get_conn() as conn:
        offer = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
        app_row = conn.execute("SELECT * FROM applications WHERE offer_id = ?", (offer_id,)).fetchone()
    if not offer:
        raise HTTPException(404, "Offre introuvable")
    files = json.loads(app_row["files"]) if app_row else {}
    docs = {}
    for kind in ("cv", "letter"):
        path = files.get(kind)
        if not path or not Path(path).exists():
            continue
        model = profile.doc_path(kind)
        original = {p["text"] for p in docx_tools.read_paragraphs(model)} if model.exists() else set()
        docs[kind] = [{"text": p["text"], "changed": p["text"] not in original} for p in docx_tools.read_paragraphs(path)]
    return {
        "offer": dict(offer),
        "application": {**dict(app_row), "files": list(files)} if app_row else None,
        "documents": docs,
        "tracking": tracking.tracking_detail(offer_id),
    }


@app.post("/api/applications/{offer_id}/regenerate")
def regenerate(offer_id: int):
    tailor.enqueue(offer_id)
    return {"ok": True}


class Sent(BaseModel):
    sent: bool


@app.post("/api/applications/{offer_id}/sent")
def mark_sent(offer_id: int, body: Sent):
    tracking.set_stage(offer_id, "sent" if body.sent else "to_apply")
    return {"ok": True}


# --- Retirer / corbeille -----------------------------------------------------

class Ids(BaseModel):
    ids: list[int]


@app.post("/api/applications/remove")
def remove_offers(body: Ids):
    return {"removed": tracking.remove(body.ids)}


@app.post("/api/applications/restore")
def restore_offers(body: Ids):
    return {"restored": tracking.restore(body.ids)}


@app.post("/api/applications/purge")
def purge_offers(body: Ids):
    return {"purged": tracking.purge(body.ids)}


@app.post("/api/applications/generate")
def generate_selected(body: Ids):
    return {"queued": tailor.enqueue_many(body.ids)}


@app.post("/api/applications/{offer_id}/cancel-generation")
def cancel_generation(offer_id: int):
    return {"cancelled": tailor.cancel_pending(offer_id)}


@app.post("/api/applications/retry-errors")
def retry_errors():
    return {"retried": tailor.retry_errors()}


# --- Suivi des candidatures --------------------------------------------------

@app.get("/api/tracking")
def tracking_list():
    items = tracking.list_tracked()
    return {"items": items, "stats": tracking.stats(items), "stages": tracking.STAGES,
            "channels": tracking.CHANNELS}


@app.get("/api/tracking/export.csv")
def tracking_export():
    return Response(tracking.export_csv(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="candidatures.csv"'})


class StageChange(BaseModel):
    stage: str
    date: str | None = None
    note: str = ""


@app.post("/api/tracking/{offer_id}/stage")
def change_stage(offer_id: int, body: StageChange):
    try:
        tracking.set_stage(offer_id, body.stage, body.date, body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return tracking.tracking_detail(offer_id)


@app.put("/api/tracking/{offer_id}")
def edit_tracking(offer_id: int, data: dict):
    return tracking.update_tracking(offer_id, data)


class EventIn(BaseModel):
    text: str
    date: str | None = None


@app.post("/api/tracking/{offer_id}/events")
def new_event(offer_id: int, body: EventIn):
    if not body.text.strip():
        raise HTTPException(400, "Texte vide")
    at = f"{body.date}T12:00:00" if body.date and len(body.date) == 10 else None
    tracking.add_event(offer_id, body.text, "note", at)
    return tracking.tracking_detail(offer_id)


@app.delete("/api/tracking/events/{event_id}")
def remove_event(event_id: int):
    tracking.delete_event(event_id)
    return {"ok": True}


def _claude_text(fn, *args):
    try:
        return {"ok": True, "text": fn(*args)}
    except (ValueError, claude_cli.ClaudeError) as e:
        return {"ok": False, "message": str(e)}


@app.post("/api/tracking/{offer_id}/followup")
def followup_draft(offer_id: int):
    return _claude_text(tracking.draft_followup, offer_id)


# --- Entretiens --------------------------------------------------------------

@app.get("/api/interviews")
def interviews(start: str | None = None, end: str | None = None):
    return {"items": tracking.list_interviews(start, end), "kinds": tracking.INTERVIEW_KINDS,
            "outcomes": tracking.OUTCOMES, **tracking.agenda_summary()}


@app.post("/api/interviews")
def interview_create(data: dict):
    try:
        return tracking.create_interview(data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/interviews/{iid}")
def interview_update(iid: int, data: dict):
    try:
        it = tracking.update_interview(iid, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not it:
        raise HTTPException(404)
    return it


@app.delete("/api/interviews/{iid}")
def interview_delete(iid: int):
    tracking.delete_interview(iid)
    return {"ok": True}


@app.post("/api/interviews/{iid}/prep")
def interview_prep(iid: int):
    return _claude_text(tracking.draft_prep, iid)


@app.post("/api/interviews/{iid}/thanks")
def interview_thanks(iid: int):
    return _claude_text(tracking.draft_thanks, iid)


@app.get("/api/applications/{offer_id}/file/{kind}")
def download(offer_id: int, kind: str):
    with db.get_conn() as conn:
        row = conn.execute("SELECT files FROM applications WHERE offer_id = ?", (offer_id,)).fetchone()
    files = json.loads(row["files"]) if row else {}
    if kind not in files or not Path(files[kind]).exists():
        raise HTTPException(404, "Fichier introuvable")
    path = Path(files[kind])
    if config.output_dir().resolve() not in path.resolve().parents:
        raise HTTPException(403)
    return FileResponse(path, filename=f"{path.parent.name}_{path.name}")


# --- Réglages ----------------------------------------------------------------

@app.get("/api/settings")
def read_settings():
    return {
        "settings": get_settings(),
        "contracts": CONTRACTS,
        "sources": [{"name": s.name, "label": s.label} for s in SOURCES],
    }


@app.put("/api/settings")
def write_settings(patch: dict):
    before = get_settings()["collect_hour"]
    s = update_settings(patch)
    if s["collect_hour"] != before:
        scheduler.reschedule()
    return s


@app.post("/api/claude/test")
def claude_test():
    try:
        answer = claude_cli.run("Réponds uniquement : OK", get_settings(), timeout=120)
    except claude_cli.ClaudeError as e:
        return {"ok": False, "message": str(e)}
    return {"ok": True, "message": answer.strip()[:200]}


@app.post("/api/email/test")
def email_test():
    import imaplib
    from datetime import datetime, timedelta
    s = get_settings()
    if not (s["imap_user"] and s["imap_password"]):
        return {"ok": False, "message": "Renseigne l'adresse et le mot de passe d'application."}
    try:
        box = imaplib.IMAP4_SSL(s["imap_host"], timeout=30)
        try:
            box.login(s["imap_user"], s["imap_password"])
            folder = s["imap_folder"] or "INBOX"
            status, _ = box.select(f'"{folder}"', readonly=True)
            if status != "OK":
                return {"ok": False, "message": f"Connexion réussie, mais dossier « {folder} » introuvable."}
            since = (datetime.now() - timedelta(days=int(s["email_days"] or 7))).strftime("%d-%b-%Y")
            _, data = box.search(None, "SINCE", since)
            n = len(data[0].split()) if data and data[0] else 0
        finally:
            box.logout()
    except imaplib.IMAP4.error:
        return {"ok": False, "message": "Connexion refusée : vérifie l'adresse et le mot de passe d'application."}
    except OSError as e:
        return {"ok": False, "message": f"Serveur injoignable : {e}"}
    return {"ok": True, "message": f"Connecté. {n} e-mail(s) sur les {s['email_days']} derniers jours dans « {folder} »."}


# --- Offres ajoutées à la main ---------------------------------------------

@app.post("/api/offers/manual")
def manual_create(data: dict):
    try:
        oid = manual.create_manual_offer(data)
    except manual.DuplicateOffer as e:
        raise HTTPException(409, detail={"message": "Cette offre existe déjà dans JobSwipe.", "offer_id": e.offer_id})
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "offer_id": oid}


@app.put("/api/offers/{offer_id}/manual")
def manual_update(offer_id: int, data: dict):
    try:
        manual.update_manual_offer(offer_id, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    return {"ok": True}


# --- Entreprises suivies --------------------------------------------------

class CompanyIn(BaseModel):
    name: str = ""
    url: str


@app.get("/api/companies")
def companies_list():
    return companies.list_companies()


@app.post("/api/companies/analyze")
def companies_analyze(body: CompanyIn):
    try:
        return {"ok": True, **companies.analyze(body.url)}
    except Exception as e:
        return {"ok": False, "message": str(e)}


@app.post("/api/companies")
def companies_create(body: CompanyIn):
    try:
        return companies.create(body.name, body.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"Analyse impossible : {e}")


@app.put("/api/companies/{company_id}")
def companies_update(company_id: int, data: dict):
    c = companies.update(company_id, data)
    if not c:
        raise HTTPException(404)
    return c


@app.delete("/api/companies/{company_id}")
def companies_delete(company_id: int):
    companies.delete(company_id)
    return {"ok": True}


class CompanyIds(BaseModel):
    ids: list[int]


@app.post("/api/companies/claude-run")
def companies_claude_run(body: CompanyIds):
    return {"started": companies.run_claude_in_background(body.ids)}


@app.post("/api/companies/claude-skip")
def companies_claude_skip(body: CompanyIds):
    companies.skip_claude(body.ids)
    return {"ok": True}


@app.post("/api/companies/{company_id}/collect")
def companies_collect_one(company_id: int):
    c = companies.get(company_id)
    if not c:
        raise HTTPException(404)
    if c["kind"] == "claude":
        return {"started": companies.run_claude_in_background([company_id])}
    threading.Thread(target=collector.run_companies, args=([company_id],),
                     kwargs={"trigger": f"site carrière · {c['name']}"}, daemon=True).start()
    return {"started": True}


# --- Collecte ----------------------------------------------------------------

@app.post("/api/collect")
def collect():
    started = collector.start_in_background("manuel")
    return {"started": started, "collecting": True}


@app.get("/api/runs")
def runs(limit: int = 20):
    with db.get_conn() as conn:
        items = db.rows(conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)))
        for r in items:
            r["sources"] = db.rows(conn.execute("SELECT * FROM run_sources WHERE run_id = ?", (r["id"],)))
    return items


# --- Profil ------------------------------------------------------------------

def _table(kind: str) -> str:
    if kind not in profile.TABLES:
        raise HTTPException(404)
    return kind


@app.get("/api/profile/{kind}")
def list_items(kind: str):
    return profile.list_items(_table(kind))


@app.post("/api/profile/{kind}")
def create_item(kind: str, data: dict):
    return profile.create_item(_table(kind), data)


@app.put("/api/profile/{kind}/{item_id}")
def update_item(kind: str, item_id: int, data: dict):
    item = profile.update_item(_table(kind), item_id, data)
    if not item:
        raise HTTPException(404)
    return item


@app.delete("/api/profile/{kind}/{item_id}")
def delete_item(kind: str, item_id: int):
    profile.delete_item(_table(kind), item_id)
    return {"ok": True}


@app.post("/api/profile/{kind}/reorder")
def reorder(kind: str, ids: list[int]):
    profile.reorder(_table(kind), ids)
    return {"ok": True}


@app.post("/api/documents/swap")
def swap_documents():
    profile.swap_documents()
    return {"cv": profile.document_info("cv"), "letter": profile.document_info("letter")}


@app.get("/api/documents/{kind}")
def get_document(kind: str):
    if kind not in profile.DOC_KINDS:
        raise HTTPException(404)
    return profile.document_info(kind)


@app.post("/api/documents/{kind}")
def upload_document(kind: str, file: UploadFile = File(...)):
    if kind not in profile.DOC_KINDS:
        raise HTTPException(404)
    if not (file.filename or "").lower().endswith((".docx", ".pdf")):
        raise HTTPException(400, "Le fichier doit être un .docx (Word) ou un .pdf.")
    try:
        return profile.save_document(kind, file.filename, file.file)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/documents/{kind}/model.docx")
def download_model(kind: str):
    """Le modèle Word utilisé pour les adaptations (utile pour vérifier la conversion d'un PDF)."""
    if kind not in profile.DOC_KINDS or not profile.doc_path(kind).exists():
        raise HTTPException(404)
    name = "CV" if kind == "cv" else "Lettre"
    return FileResponse(profile.doc_path(kind), filename=f"{name}_modele.docx")


@app.delete("/api/documents/{kind}")
def delete_document(kind: str):
    if kind not in profile.DOC_KINDS:
        raise HTTPException(404)
    profile.delete_document(kind)
    return {"ok": True}


@app.post("/api/prefill")
def prefill():
    try:
        return {"ok": True, "added": profile.prefill_from_cv()}
    except (ValueError, claude_cli.ClaudeError) as e:
        return {"ok": False, "message": str(e)}


app.mount("/", StaticFiles(directory=config.STATIC_DIR, html=True), name="static")
