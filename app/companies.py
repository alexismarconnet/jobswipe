"""Entreprises suivies : enregistrement, analyse du site carrière, collecte et accord Claude."""
import json
import logging
import threading

from . import db
from .sources.base import make_client
from .sources.company_sites import KIND_LABELS, CompanySource, detect

log = logging.getLogger(__name__)
_claude_lock = threading.Lock()


def _row(r) -> dict:
    d = dict(r)
    d["config"] = json.loads(d["config"] or "{}")
    d["kind_label"] = KIND_LABELS.get(d["kind"], d["kind"])
    return d


def list_companies() -> list[dict]:
    with db.get_conn() as conn:
        return [_row(r) for r in conn.execute("SELECT * FROM companies ORDER BY name COLLATE NOCASE")]


def get(company_id: int) -> dict | None:
    with db.get_conn() as conn:
        r = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    return _row(r) if r else None


def analyze(url: str) -> dict:
    with make_client() as client:
        return detect(url, client)


def create(name: str, url: str) -> dict:
    name = name.strip()
    if not name or not url.strip():
        raise ValueError("Indique le nom de l'entreprise et le lien de son site carrière.")
    found = analyze(url)
    with db.get_conn() as conn:
        cid = conn.execute(
            "INSERT INTO companies(name, url, kind, config, enabled, last_status, last_message, created_at) "
            "VALUES(?,?,?,?,1,?,?,?)",
            (name, found["url"], found["kind"], json.dumps(found.get("config", {})),
             "blocked" if found["kind"] == "blocked" else "ok", found.get("message", ""), db.now())).lastrowid
    return get(cid)


def update(company_id: int, data: dict) -> dict | None:
    fields = {}
    if "enabled" in data:
        fields["enabled"] = 1 if data["enabled"] else 0
    if "name" in data and str(data["name"]).strip():
        fields["name"] = str(data["name"]).strip()
    if fields:
        with db.get_conn() as conn:
            sets = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE companies SET {sets} WHERE id = ?", (*fields.values(), company_id))
    return get(company_id)


def delete(company_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))


def _set_result(company_id: int, status: str, message: str, count: int | None = None, pending: int | None = None):
    fields = {"last_status": status, "last_message": message[:500], "last_checked": db.now()}
    if count is not None:
        fields["last_count"] = count
    if pending is not None:
        fields["claude_pending"] = pending
    with db.get_conn() as conn:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE companies SET {sets} WHERE id = ?", (*fields.values(), company_id))


def pending_claude() -> list[dict]:
    with db.get_conn() as conn:
        return [{"id": r["id"], "name": r["name"], "url": r["url"]} for r in
                conn.execute("SELECT id, name, url FROM companies WHERE claude_pending = 1 AND enabled = 1 ORDER BY name")]


def collect(settings: dict, ctx, client, process_source, keyword_sources, only_ids=None, allow_claude=False) -> list[dict]:
    """Collecte les entreprises suivies actives. Les sites « Claude » attendent ton accord (sauf allow_claude)."""
    results = []
    for comp in list_companies():
        if not comp["enabled"] or (only_ids is not None and comp["id"] not in only_ids):
            continue
        if comp["kind"] == "claude" and not allow_claude:
            _set_result(comp["id"], "waiting", "En attente de ton accord pour la lecture par Claude.", pending=1)
            results.append({"source": f"site:{comp['name']}", "fetched": 0, "kept": 0, "new": 0,
                            "error": "En attente de ton accord (lecture par Claude)"})
            continue
        source = CompanySource(comp, settings, keyword_sources, allow_claude=allow_claude)
        try:
            stats = process_source(source, settings, ctx, client)
        except Exception as e:
            log.exception("Entreprise %s", comp["name"])
            stats = {"source": source.name, "fetched": 0, "kept": 0, "new": 0, "error": str(e)}
        if comp["kind"] == "blocked":
            note = "Site carrière bloqué pour les programmes automatiques : offres cherchées sur les autres sources."
            stats["error"] = f"{note} {stats['error']}".strip()
            _set_result(comp["id"], "blocked", note, stats["new"])
        else:
            _set_result(comp["id"], "error" if stats["error"] else "ok", stats["error"] or "OK", stats["new"], pending=0)
        results.append(stats)
    return results


def skip_claude(ids: list[int]) -> None:
    with db.get_conn() as conn:
        for cid in ids:
            conn.execute("UPDATE companies SET claude_pending = 0, last_status = 'skipped', "
                         "last_message = 'Lecture par Claude refusée pour cette collecte.' WHERE id = ?", (cid,))


def run_claude_in_background(ids: list[int]) -> bool:
    """Lit les sites « Claude » acceptés, en arrière-plan."""
    if not ids or _claude_lock.locked():
        return False

    def work():
        from . import collector   # import local : évite une boucle d'imports
        with _claude_lock:
            collector.run_companies(ids, allow_claude=True)

    threading.Thread(target=work, daemon=True).start()
    return True
