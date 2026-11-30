"""Collecte : interroge les sources, filtre, déduplique et enregistre les nouvelles offres."""
import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timedelta

import httpx

from . import companies, db
from .settings import get_settings
from .sources import SOURCES, JobSource, Offer, SearchContext
from .sources.base import make_client, strip_accents

log = logging.getLogger(__name__)
_lock = threading.Lock()
MAX_DETAILS_PER_SOURCE = 80
_geo_cache: dict[str, dict] = {}


def is_running() -> bool:
    return _lock.locked()


# --- Normalisation / filtres -------------------------------------------------

_GENDER = re.compile(r"\(?\b(h|f|m|x)\s*/\s*(h|f|m|x)(\s*/\s*(h|f|m|x))?\b\)?")


def normalize(text: str) -> str:
    t = strip_accents((text or "").lower())
    t = _GENDER.sub(" ", t)
    t = re.sub(r"[^a-z0-9+#]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def fingerprint(o: Offer) -> str:
    company = normalize(o.company)
    if not company:  # sans entreprise, impossible de rapprocher deux sites : clé propre à la source
        key = f"{o.source}|{o.source_id}"
    else:
        key = f"{normalize(o.title)}|{company}"
    return hashlib.sha1(key.encode()).hexdigest()


def _contains(text: str, term: str) -> bool:
    term = normalize(term)
    return bool(term) and re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text) is not None


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def keep_offer(o: Offer, settings: dict, now: datetime | None = None, check_keywords: bool = True) -> bool:
    now = now or datetime.now()
    title = normalize(o.title)
    full = f"{title} {normalize(o.description)}"
    if check_keywords and settings["keywords"] and not any(_contains(full, k) for k in settings["keywords"]):
        return False
    if any(_contains(f"{title} {normalize(o.contract)}", x) for x in settings["excluded"]):
        return False
    if settings["contracts"] and o.contract and o.contract not in settings["contracts"]:
        return False
    published = _parse_date(o.published_at)
    if published and published < now - timedelta(days=settings["max_age_days"] + 1):
        return False
    return True


# --- Localisation ------------------------------------------------------------

def resolve_location(settings: dict, client: httpx.Client) -> SearchContext:
    ctx = SearchContext(
        radius_km=int(settings["radius_km"]),
        max_age_days=int(settings["max_age_days"]),
        contracts=list(settings["contracts"]),
    )
    city = settings["city"].strip()
    if not city:
        return ctx
    ctx.city = city
    if re.fullmatch(r"\d{2,3}|2[ab]", city.lower()):  # un numéro de département
        ctx.department = city.upper()
        ctx.city = ""
        try:
            r = client.get(f"https://geo.api.gouv.fr/departements/{ctx.department}", params={"fields": "nom,region"})
            if r.status_code == 200:
                ctx.department_name = r.json().get("nom", "")
                ctx.region_name = (r.json().get("region") or {}).get("nom", "")
        except (httpx.HTTPError, ValueError):
            pass
        return ctx
    if city not in _geo_cache:
        try:
            r = client.get(
                "https://geo.api.gouv.fr/communes",
                params={"nom": city, "fields": "code,codeDepartement,departement,region,centre", "boost": "population", "limit": 1},
            )
            r.raise_for_status()
            found = r.json()
            _geo_cache[city] = found[0] if found else {}
        except httpx.HTTPError as e:
            log.warning("Résolution de la ville impossible : %s", e)
            _geo_cache[city] = {}
    g = _geo_cache[city]
    if g:
        ctx.insee = g.get("code", "")
        ctx.department = g.get("codeDepartement", "")
        ctx.department_name = (g.get("departement") or {}).get("nom", "")
        ctx.region_name = (g.get("region") or {}).get("nom", "")
        coords = (g.get("centre") or {}).get("coordinates")
        if coords:
            ctx.lon, ctx.lat = coords
    return ctx


# --- Enregistrement ----------------------------------------------------------

def _existing(conn, fp: str):
    return conn.execute("SELECT id, source, other_sources FROM offers WHERE fingerprint = ?", (fp,)).fetchone()


def _note_other_source(conn, row, source: str) -> None:
    others = [s for s in row["other_sources"].split(",") if s]
    if source != row["source"] and source not in others:
        others.append(source)
        conn.execute("UPDATE offers SET other_sources = ? WHERE id = ?", (",".join(others), row["id"]))


def process_source(source: JobSource, settings: dict, ctx: SearchContext, client: httpx.Client) -> dict:
    stats = {"source": source.name, "fetched": 0, "kept": 0, "new": 0, "error": ""}
    batch: dict[str, Offer] = {}
    errors = []
    for kw in (settings["keywords"] if source.keyword_based else [""]):
        try:
            for o in source.search(kw, settings, ctx, client):
                stats["fetched"] += 1
                batch.setdefault(fingerprint(o), o)
        except Exception as e:  # une recherche qui échoue n'arrête pas les autres
            log.exception("%s / %s", source.name, kw)
            errors.append(f"« {kw} » : {e}" if kw else str(e))
        time.sleep(0.3)

    with db.get_conn() as conn:
        fresh = {}
        for fp, o in batch.items():
            row = _existing(conn, fp)
            if row:
                _note_other_source(conn, row, source.name)
            else:
                fresh[fp] = o

    if hasattr(source, "prefilter"):   # tri rapide avant de lire les fiches détaillées
        fresh = {fp: o for fp, o in fresh.items() if source.prefilter(o, ctx, settings)}

    if source.needs_details:
        for i, (fp, o) in enumerate(list(fresh.items())):
            if i >= MAX_DETAILS_PER_SOURCE:
                fresh.pop(fp)
                continue
            try:
                source.fetch_details(o, client)
            except Exception as e:
                log.warning("Détail %s %s : %s", source.name, o.source_id, e)

    kept = [(fp, o) for fp, o in fresh.items() if keep_offer(o, settings, check_keywords=source.filter_keywords)]
    if hasattr(source, "keep_location"):
        kept = [(fp, o) for fp, o in kept if source.keep_location(o, ctx)]
    stats["kept"] = len(kept)
    with db.get_conn() as conn:
        for fp, o in kept:
            cur = conn.execute(
                "INSERT OR IGNORE INTO offers(fingerprint, source, source_id, title, company, location, contract, "
                "salary, description, url, published_at, collected_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (fp, o.source, o.source_id, o.title, o.company, o.location, o.contract, o.salary,
                 o.description, o.url, o.published_at, db.now()),
            )
            stats["new"] += cur.rowcount
    stats["error"] = " | ".join(errors)
    return stats


def run_collection(trigger: str = "manual") -> dict:
    if not _lock.acquire(blocking=False):
        return {"status": "already_running"}
    try:
        settings = get_settings()
        with db.get_conn() as conn:
            run_id = conn.execute("INSERT INTO runs(trigger, started_at) VALUES(?, ?)", (trigger, db.now())).lastrowid
        if not settings["keywords"]:
            _finish(run_id, "Aucun mot-clé défini dans les réglages.")
            return {"status": "error", "message": "Aucun mot-clé"}

        results = []
        with make_client() as client:
            ctx = resolve_location(settings, client)
            for source in SOURCES:
                if not settings["sources_enabled"].get(source.name, True):
                    continue
                if not source.is_configured(settings):
                    results.append({"source": source.name, "fetched": 0, "kept": 0, "new": 0,
                                    "error": "Non configurée (identifiants manquants)"})
                    continue
                try:
                    results.append(process_source(source, settings, ctx, client))
                except Exception as e:
                    log.exception("Source %s", source.name)
                    results.append({"source": source.name, "fetched": 0, "kept": 0, "new": 0, "error": str(e)})
            results += companies.collect(settings, ctx, client, process_source, keyword_sources(settings))

        with db.get_conn() as conn:
            for r in results:
                conn.execute(
                    "INSERT INTO run_sources(run_id, source, fetched, kept, new, error) VALUES(?,?,?,?,?,?)",
                    (run_id, r["source"], r["fetched"], r["kept"], r["new"], r["error"]),
                )
        total = sum(r["new"] for r in results)
        _finish(run_id, f"{total} nouvelle(s) offre(s)")
        return {"status": "ok", "new": total, "sources": results}
    finally:
        _lock.release()


def keyword_sources(settings: dict) -> list[JobSource]:
    """Sources actives interrogeables par mot-clé (pour chercher une entreprise au site bloqué)."""
    return [s for s in SOURCES if s.keyword_based and settings["sources_enabled"].get(s.name, True)
            and s.is_configured(settings)]


def run_companies(ids: list[int], allow_claude: bool = False, trigger: str = "sites carrière (Claude)") -> dict:
    """Collecte de quelques entreprises seulement (ex. sites lus par Claude après accord)."""
    settings = get_settings()
    with db.get_conn() as conn:
        run_id = conn.execute("INSERT INTO runs(trigger, started_at) VALUES(?, ?)", (trigger, db.now())).lastrowid
    with make_client() as client:
        ctx = resolve_location(settings, client)
        results = companies.collect(settings, ctx, client, process_source, keyword_sources(settings),
                                    only_ids=set(ids), allow_claude=allow_claude)
    with db.get_conn() as conn:
        for r in results:
            conn.execute("INSERT INTO run_sources(run_id, source, fetched, kept, new, error) VALUES(?,?,?,?,?,?)",
                         (run_id, r["source"], r["fetched"], r["kept"], r["new"], r["error"]))
    total = sum(r["new"] for r in results)
    _finish(run_id, f"{total} nouvelle(s) offre(s)")
    return {"status": "ok", "new": total, "sources": results}


def _finish(run_id: int, message: str) -> None:
    with db.get_conn() as conn:
        conn.execute("UPDATE runs SET finished_at = ?, message = ? WHERE id = ?", (db.now(), message, run_id))


def start_in_background(trigger: str = "manual") -> bool:
    if is_running():
        return False
    threading.Thread(target=run_collection, args=(trigger,), daemon=True).start()
    return True


def last_run_finished() -> datetime | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT MAX(finished_at) AS f FROM runs").fetchone()
    return _parse_date(row["f"]) if row and row["f"] else None
