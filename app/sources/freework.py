"""Free-Work (offres IT : CDI et missions freelance) via son API publique sans clé."""
import re

import httpx

from .base import JobSource, Offer, SearchContext, SourceError, html_to_text, in_department, strip_accents

API = "https://api.free-work.com/job_postings"
SITE = "https://www.free-work.com/fr/tech-it/job-mission/{job}/{slug}"
CONTRACTS = {"permanent": "CDI", "fixed-term": "CDD", "contractor": "Freelance", "internship": "Stage",
             "apprenticeship": "Alternance"}


class FreeWork(JobSource):
    name = "freework"
    label = "Free-Work (IT)"

    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        offers = []
        for page in (1, 2):
            r = client.get(API, params={"searchKeywords": keyword, "itemsPerPage": 50, "page": page},
                           headers={"Accept": "application/json"})
            if r.status_code != 200:
                raise SourceError(f"Free-Work HTTP {r.status_code}")
            items = r.json()
            for o in items:
                if matches_area(o, ctx):
                    offers.append(parse_offer(o))
            if len(items) < 50:
                break
        return offers


def matches_area(o: dict, ctx: SearchContext) -> bool:
    """Offres en France uniquement ; avec une ville choisie : même département, ou 100 % télétravail."""
    loc = o.get("location") or {}
    if (loc.get("countryCode") or "FR") != "FR":
        return False
    if not ctx.department or o.get("remoteMode") == "full":
        return True
    if loc.get("postalCode"):
        return in_department(loc["postalCode"], ctx)
    names = {normalize_name(loc.get(k) or "") for k in ("adminLevel2", "locality")} - {""}
    if not names:
        region = normalize_name(loc.get("adminLevel1") or "")
        if region and ctx.region_name:   # seule la région est connue
            return region == normalize_name(ctx.region_name)
        return True   # lieu non précisé
    return normalize_name(ctx.department_name) in names if ctx.department_name else True


def normalize_name(text: str) -> str:
    return re.sub(r"[^a-z]", "", strip_accents(text.lower()))


def _salary(o: dict) -> str:
    if o.get("annualSalary"):
        return str(o["annualSalary"])
    if o.get("dailySalary"):
        return f"{o['dailySalary']} / jour"
    lo, hi = o.get("minAnnualSalary"), o.get("maxAnnualSalary")
    if lo or hi:
        return f"{lo or '?'} - {hi or '?'} € / an"
    lo, hi = o.get("minDailySalary"), o.get("maxDailySalary")
    if lo or hi:
        return f"{lo or '?'} - {hi or '?'} € / jour"
    return ""


def parse_offer(o: dict) -> Offer:
    loc = o.get("location") or {}
    place = " ".join(x for x in (loc.get("postalCode"), loc.get("locality") or loc.get("adminLevel2") or loc.get("adminLevel1")) if x)
    remote = {"full": "télétravail complet", "partial": "télétravail partiel"}.get(o.get("remoteMode") or "", "")
    contracts = [CONTRACTS.get(c, c) for c in o.get("contracts") or []]
    desc = html_to_text(o.get("description") or "")
    if o.get("candidateProfile"):
        desc += "\n\nProfil recherché\n" + html_to_text(o["candidateProfile"])
    job_slug = (o.get("job") or {}).get("slug") or "offre"
    return Offer(
        source="freework",
        source_id=str(o["id"]),
        title=(o.get("title") or "").strip(),
        company=(o.get("company") or {}).get("name", "") or "",
        location=", ".join(x for x in (place, remote) if x),
        contract=contracts[0] if contracts else "",
        salary=_salary(o),
        description=desc,
        url=SITE.format(job=job_slug, slug=o.get("slug", "")),
        published_at=o.get("publishedAt") or o.get("createdAt") or "",
    )
