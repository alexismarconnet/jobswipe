"""Offres ajoutées à la main (candidature spontanée, offre vue ailleurs, cooptation…)."""
import uuid
from datetime import date

from . import db, tailor, tracking
from .collector import fingerprint
from .sources.base import Offer, normalize_contract

FIELDS = ("title", "company", "location", "contract", "salary", "url", "description", "origin")


class DuplicateOffer(Exception):
    def __init__(self, offer_id: int):
        super().__init__("Cette offre existe déjà")
        self.offer_id = offer_id


def _clean(data: dict) -> dict:
    out = {k: str(data.get(k) or "").strip() for k in FIELDS}
    if not out["title"] or not out["company"]:
        raise ValueError("L'intitulé du poste et l'entreprise sont obligatoires.")
    if out["url"] and not out["url"].startswith(("http://", "https://")):
        out["url"] = "https://" + out["url"]
    out["contract"] = normalize_contract(out["contract"]) if out["contract"] else ""
    return out


def create_manual_offer(data: dict) -> int:
    """Crée l'offre et la place dans Retenues (destination « liked ») ou Candidatures (« sent »)."""
    f = _clean(data)
    destination = data.get("destination") or "liked"
    generate = bool(data.get("generate", False))   # rédaction par Claude seulement si demandée
    offer = Offer(source="manual", source_id=uuid.uuid4().hex[:12], title=f["title"], company=f["company"],
                  location=f["location"], contract=f["contract"], salary=f["salary"], description=f["description"],
                  url=f["url"], published_at=date.today().isoformat())
    fp = fingerprint(offer)
    with db.get_conn() as conn:
        row = conn.execute("SELECT id FROM offers WHERE fingerprint = ? AND status != 'purged'", (fp,)).fetchone()
        if row:
            raise DuplicateOffer(row["id"])
        conn.execute("DELETE FROM offers WHERE fingerprint = ? AND status = 'purged'", (fp,))
        oid = conn.execute(
            "INSERT INTO offers(fingerprint, source, source_id, title, company, location, contract, salary, description, "
            "url, published_at, collected_at, status, swiped_at, origin) VALUES(?,?,?,?,?,?,?,?,?,?,?,?, 'liked', ?, ?)",
            (fp, offer.source, offer.source_id, offer.title, offer.company, offer.location, offer.contract,
             offer.salary, offer.description, offer.url, offer.published_at, db.now(), db.now(), f["origin"])).lastrowid
        conn.execute("INSERT INTO applications(offer_id, status, created_at, updated_at) VALUES(?, 'none', ?, ?)",
                     (oid, db.now(), db.now()))
    tracking.add_event(oid, "Offre ajoutée manuellement" + (f" ({f['origin']})" if f["origin"] else ""))
    if destination == "sent":
        tracking.update_tracking(oid, {"channel": data.get("channel") or "",
                                       "contact_name": data.get("contact_name") or ""})
        tracking.set_stage(oid, "sent", data.get("sent_at") or date.today().isoformat())
    if generate:
        tailor.enqueue(oid)
    return oid


def update_manual_offer(offer_id: int, data: dict) -> None:
    f = _clean(data)
    with db.get_conn() as conn:
        row = conn.execute("SELECT source FROM offers WHERE id = ?", (offer_id,)).fetchone()
        if not row:
            raise LookupError("Offre introuvable")
        if row["source"] != "manual":
            raise PermissionError("Seules les offres ajoutées à la main peuvent être modifiées.")
        sets = ", ".join(f"{k} = ?" for k in FIELDS)
        conn.execute(f"UPDATE offers SET {sets} WHERE id = ?", (*[f[k] for k in FIELDS], offer_id))
