"""Sites carrière d'entreprises : détection du logiciel de recrutement et récupération des offres.

Logiciels pris en charge (données publiques, sans clé) : Workday, SmartRecruiters, Greenhouse, Lever.
Autres pages : données structurées JobPosting (JSON-LD), sinon lecture par Claude (avec accord).
Un site qui refuse les programmes automatiques n'est jamais contourné : on cherche alors
l'entreprise sur les autres sources.
"""
import json
import math
import re
import time
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from .base import (USER_AGENT, JobSource, Offer, SearchContext, SourceError, department_of, html_to_text,
                   normalize_contract, strip_accents)

MAX_PER_KEYWORD = 40      # offres listées par mot-clé (Workday, SmartRecruiters)
BLOCK_MARKERS = ("captcha", "datadome", "cf-chl", "challenge-platform", "enable js", "access denied",
                 "attention required", "are you a robot", "perimeterx", "px-captcha")

KIND_LABELS = {
    "workday": "Workday",
    "smartrecruiters": "SmartRecruiters",
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "jsonld": "Données structurées de la page",
    "claude": "Page lue par Claude",
    "blocked": "Site bloqué",
}


def polite_request(client: httpx.Client, method: str, url: str, **kw) -> httpx.Response:
    """Requête avec reprise si le site demande de ralentir (429 / 503) : on attend, sans insister."""
    for attempt in range(3):
        r = client.request(method, url, **kw)
        if r.status_code not in (429, 503):
            return r
        wait = r.headers.get("Retry-After", "")
        time.sleep(min(int(wait), 30) if wait.isdigit() else 5 * (attempt + 1))
    return r


def _total_label(n: int) -> str:
    return f"plus de {n}" if n >= 2000 else str(n)   # Workday plafonne le total affiché à 2000


# --- Détection -------------------------------------------------------------------

def detect_from_url(url: str) -> dict | None:
    """Reconnaît un logiciel de recrutement d'après l'adresse. Renvoie {kind, config} ou None."""
    u = urlparse(url.strip())
    host, parts = (u.netloc or "").lower(), [p for p in u.path.split("/") if p]
    if host.endswith(".myworkdayjobs.com"):
        tenant = host.split(".")[0]
        # /fr-FR/Careers/job/...  ou  /Careers
        parts = [p for p in parts if not re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", p)]
        if parts:
            return {"kind": "workday", "config": {"host": host, "tenant": tenant, "site": parts[0]}}
    if host in ("careers.smartrecruiters.com", "jobs.smartrecruiters.com") and parts:
        return {"kind": "smartrecruiters", "config": {"company": parts[0]}}
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io",
                "boards.eu.greenhouse.io") and parts:
        return {"kind": "greenhouse", "config": {"board": parts[0], "eu": ".eu." in host}}
    if host == "boards-api.greenhouse.io" and len(parts) >= 3:
        return {"kind": "greenhouse", "config": {"board": parts[2], "eu": False}}
    if host in ("jobs.lever.co", "jobs.eu.lever.co") and parts:
        return {"kind": "lever", "config": {"company": parts[0], "eu": host == "jobs.eu.lever.co"}}
    return None


_EMBED = re.compile(r"https?://(?:[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com/[^\s\"'<>]+"
                    r"|(?:careers|jobs)\.smartrecruiters\.com/[^\s\"'<>]+"
                    r"|(?:job-)?boards(?:\.eu)?\.greenhouse\.io/[^\s\"'<>]+"
                    r"|boards-api\.greenhouse\.io/[^\s\"'<>]+"
                    r"|jobs(?:\.eu)?\.lever\.co/[^\s\"'<>]+)", re.I)


def robots_allowed(url: str, client: httpx.Client) -> bool:
    u = urlparse(url)
    try:
        r = client.get(f"{u.scheme}://{u.netloc}/robots.txt", timeout=15)
    except httpx.HTTPError:
        return True
    if r.status_code != 200:
        return True
    rp = RobotFileParser()
    rp.parse(r.text.splitlines())
    return rp.can_fetch(USER_AGENT, url) and rp.can_fetch("JobSwipe", url)


def looks_blocked(r: httpx.Response) -> bool:
    if r.status_code in (401, 403, 429, 503):
        return True
    head = r.text[:6000].lower() if "html" in r.headers.get("content-type", "html") else ""
    return len(r.text) < 20000 and any(m in head for m in BLOCK_MARKERS)


def jsonld_postings(html: str) -> list[dict]:
    """JobPosting présents dans la page (y compris dans @graph ou une ItemList)."""
    out = []

    def visit(node):
        if isinstance(node, list):
            for n in node:
                visit(n)
        elif isinstance(node, dict):
            t = node.get("@type")
            if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
                out.append(node)
            for key in ("@graph", "itemListElement", "item"):
                if key in node:
                    visit(node[key])

    for tag in BeautifulSoup(html, "html.parser").find_all("script", type="application/ld+json"):
        try:
            visit(json.loads(tag.string or ""))
        except ValueError:
            continue
    return out


def detect(url: str, client: httpx.Client) -> dict:
    """Analyse un lien de site carrière. Renvoie {kind, config, message, count?}."""
    url = url.strip()
    if not re.match(r"https?://", url):
        url = "https://" + url
    found = detect_from_url(url)
    if found:
        return {**found, "url": url, **preview(found, client)}
    if not robots_allowed(url, client):
        return {"kind": "blocked", "config": {}, "url": url,
                "message": "Le site interdit la lecture automatique de cette page (robots.txt)."}
    try:
        r = client.get(url, timeout=30)
    except httpx.HTTPError as e:
        return {"kind": "blocked", "config": {}, "url": url, "message": f"Site injoignable : {e}"}
    if looks_blocked(r):
        return {"kind": "blocked", "config": {}, "url": url,
                "message": f"Le site refuse les programmes automatiques (réponse {r.status_code})."}
    if r.status_code >= 400:
        return {"kind": "blocked", "config": {}, "url": url, "message": f"Page inaccessible (réponse {r.status_code})."}
    for m in _EMBED.finditer(r.text):
        embedded = detect_from_url(unescape(m.group(0)))
        if embedded:
            return {**embedded, "url": url, **preview(embedded, client),
                    "note": f"Logiciel trouvé dans la page : {m.group(0)[:120]}"}
    postings = jsonld_postings(r.text)
    if postings:
        return {"kind": "jsonld", "config": {"page": str(r.url)}, "url": url, "count": len(postings),
                "message": f"{len(postings)} offre(s) trouvée(s) dans les données de la page."}
    return {"kind": "claude", "config": {"page": str(r.url)}, "url": url,
            "message": "Aucun logiciel de recrutement reconnu : Claude devra lire la page "
                       "(ton accord sera demandé à chaque collecte)."}


def preview(found: dict, client: httpx.Client) -> dict:
    """Nombre d'offres disponibles (pour l'affichage lors de l'analyse)."""
    kind, cfg = found["kind"], found["config"]
    try:
        if kind == "workday":
            data = _workday_search(cfg, "", client, limit=1)
            france = _workday_france_facet(data)
            total = data.get("total", 0)
            if france:
                fr = _workday_search(cfg, "", client, limit=1, facets=france).get("total", 0)
                return {"count": fr, "message": f"Workday détecté — {_total_label(total)} offres, "
                                                f"dont {_total_label(fr)} en France."}
            return {"count": total, "message": f"Workday détecté — {_total_label(total)} offres."}
        if kind == "smartrecruiters":
            r = client.get(f"https://api.smartrecruiters.com/v1/companies/{cfg['company']}/postings",
                           params={"limit": 1, "country": "fr"})
            r.raise_for_status()
            n = r.json().get("totalFound", 0)
            if n == 0:
                return {"count": 0, "message": "SmartRecruiters détecté, mais aucune offre en France pour l'instant "
                                               "(vérifie le nom de l'entreprise dans le lien)."}
            return {"count": n, "message": f"SmartRecruiters détecté — {n} offres en France."}
        if kind == "greenhouse":
            n = len(_greenhouse_jobs(cfg, client, content=False))
            return {"count": n, "message": f"Greenhouse détecté — {n} offres."}
        if kind == "lever":
            n = len(_lever_jobs(cfg, client))
            return {"count": n, "message": f"Lever détecté — {n} offres."}
    except (httpx.HTTPError, ValueError) as e:
        raise SourceError(f"{KIND_LABELS[kind]} reconnu, mais la lecture a échoué : {e}")
    return {}


# --- Workday -----------------------------------------------------------------------

def _workday_base(cfg: dict) -> str:
    return f"https://{cfg['host']}/wday/cxs/{cfg['tenant']}/{cfg['site']}"


def _workday_search(cfg, text, client, limit=20, offset=0, facets=None) -> dict:
    r = polite_request(client, "POST", f"{_workday_base(cfg)}/jobs", json={"appliedFacets": facets or {}, "limit": limit,
                                                       "offset": offset, "searchText": text})
    if r.status_code != 200:
        raise SourceError(f"Workday HTTP {r.status_code}")
    return r.json()


def _workday_france_facet(data: dict) -> dict | None:
    """Trouve le filtre « pays = France » propre à ce site Workday (identifiants différents par entreprise)."""
    def walk(f):
        for v in f.get("values", []):
            if strip_accents(v.get("descriptor", "")).lower() == "france" and v.get("id"):
                return {f.get("facetParameter"): [v["id"]]}
            if v.get("values"):
                hit = walk(v)
                if hit:
                    return hit
        return None
    for f in data.get("facets", []):
        hit = walk(f)
        if hit:
            return hit
    return None


def workday_offer(cfg: dict, posting: dict, source: str, company: str) -> Offer:
    path = posting.get("externalPath", "")
    return Offer(source=source, source_id=path.rsplit("_", 1)[-1] or path, title=posting.get("title", "").strip(),
                 company=company, location=posting.get("locationsText", ""),
                 url=f"https://{cfg['host']}/{cfg['site']}{path}",
                 published_at=relative_posted(posting.get("postedOn", "")))


def workday_apply_detail(offer: Offer, data: dict) -> Offer:
    info = data.get("jobPostingInfo", {})
    offer.description = html_to_text(info.get("jobDescription", ""))
    offer.location = info.get("location") or offer.location
    country = (info.get("country") or {}).get("descriptor", "")
    if country and country != "France":
        offer.location = f"{offer.location} ({country})"
    offer.published_at = offer.published_at or relative_posted(info.get("postedOn", "")) or info.get("startDate", "")
    offer.url = info.get("externalUrl") or offer.url
    offer.extra_country = country   # type: ignore[attr-defined]
    return offer


# --- SmartRecruiters ----------------------------------------------------------------

def smartrecruiters_offer(p: dict, source: str, company: str) -> Offer:
    loc = p.get("location") or {}
    place = ", ".join(x for x in (loc.get("city"), loc.get("region")) if x)
    if loc.get("remote"):
        place += " (télétravail)"
    return Offer(source=source, source_id=str(p["id"]), title=p.get("name", "").strip(),
                 company=(p.get("company") or {}).get("name") or company, location=place,
                 contract=normalize_contract((p.get("typeOfEmployment") or {}).get("id", "")),
                 url=p.get("ref", ""), published_at=p.get("releasedDate", ""))


def smartrecruiters_apply_detail(offer: Offer, data: dict) -> Offer:
    sections = (data.get("jobAd") or {}).get("sections") or {}
    parts = []
    for key in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"):
        sec = sections.get(key) or {}
        if sec.get("text"):
            parts.append(f"{sec.get('title') or ''}\n{html_to_text(sec['text'])}".strip())
    offer.description = "\n\n".join(parts)
    offer.url = data.get("postingUrl") or offer.url
    return offer


# --- Greenhouse / Lever -------------------------------------------------------------

def _greenhouse_jobs(cfg, client, content=True) -> list[dict]:
    host = "boards-api.eu.greenhouse.io" if cfg.get("eu") else "boards-api.greenhouse.io"
    r = client.get(f"https://{host}/v1/boards/{cfg['board']}/jobs", params={"content": "true"} if content else None)
    if r.status_code != 200:
        raise SourceError(f"Greenhouse HTTP {r.status_code} (tableau « {cfg['board']} » introuvable ?)")
    return r.json().get("jobs", [])


def greenhouse_offer(j: dict, source: str, company: str) -> Offer:
    return Offer(source=source, source_id=str(j["id"]), title=j.get("title", "").strip(),
                 company=j.get("company_name") or company, location=(j.get("location") or {}).get("name", ""),
                 description=html_to_text(unescape(j.get("content", ""))), url=j.get("absolute_url", ""),
                 published_at=j.get("first_published") or j.get("updated_at") or "")


def _lever_jobs(cfg, client) -> list[dict]:
    host = "api.eu.lever.co" if cfg.get("eu") else "api.lever.co"
    r = client.get(f"https://{host}/v0/postings/{cfg['company']}", params={"mode": "json"})
    if r.status_code != 200:
        raise SourceError(f"Lever HTTP {r.status_code} (entreprise « {cfg['company']} » introuvable ?)")
    data = r.json()
    if isinstance(data, dict):
        raise SourceError(f"Lever : {data.get('error', 'réponse inattendue')}")
    return data


def lever_offer(j: dict, source: str, company: str) -> Offer:
    cats = j.get("categories") or {}
    desc = j.get("descriptionPlain") or html_to_text(j.get("description", ""))
    for lst in j.get("lists") or []:
        desc += f"\n\n{lst.get('text', '')}\n{html_to_text('<ul>' + lst.get('content', '') + '</ul>')}"
    if j.get("additionalPlain"):
        desc += "\n\n" + j["additionalPlain"]
    created = j.get("createdAt")
    published = time.strftime("%Y-%m-%d", time.gmtime(created / 1000)) if isinstance(created, (int, float)) else ""
    loc = cats.get("location", "")
    if j.get("country") and j["country"] != "FR":
        loc = f"{loc} ({j['country']})"
    return Offer(source=source, source_id=j["id"], title=j.get("text", "").strip(), company=company, location=loc,
                 contract=normalize_contract(cats.get("commitment", "")), description=desc.strip(),
                 url=j.get("hostedUrl", ""), published_at=published)


# --- JSON-LD ------------------------------------------------------------------------

def jsonld_offer(p: dict, page: str, source: str, company: str, i: int) -> Offer:
    loc = p.get("jobLocation") or {}
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    addr = (loc.get("address") or {}) if isinstance(loc, dict) else {}
    if isinstance(addr, str):
        place = addr
    else:
        place = " ".join(x for x in (addr.get("postalCode"), addr.get("addressLocality")) if x)
    org = p.get("hiringOrganization") or {}
    emp = p.get("employmentType") or ""
    return Offer(source=source, source_id=str(p.get("identifier", {}).get("value") if isinstance(p.get("identifier"), dict)
                                              else p.get("identifier") or p.get("url") or f"{page}#{i}"),
                 title=str(p.get("title", "")).strip(), company=(org.get("name") if isinstance(org, dict) else "") or company,
                 location=place, contract=normalize_contract(emp if isinstance(emp, str) else (emp[0] if emp else "")),
                 description=html_to_text(p.get("description", "")), url=urljoin(page, p.get("url") or page),
                 published_at=str(p.get("datePosted", "")))


# --- Lieu ---------------------------------------------------------------------------

_city_cache: dict[str, dict] = {}


def city_info(name: str, client: httpx.Client) -> dict:
    """Département et coordonnées d'une commune française d'après son nom (geo.api.gouv.fr), {} si inconnue."""
    key = re.sub(r"\s*\(.*\)", "", name).split(",")[0]
    key = re.sub(r"\s+(\d+\s*(e|er|eme|ème)?|cedex.*)$", "", key, flags=re.I).strip()
    if not key or re.search(r"\d+ (locations?|lieux)", name, re.I):
        return {}
    if key not in _city_cache:
        try:
            r = client.get("https://geo.api.gouv.fr/communes",
                           params={"nom": key, "fields": "codeDepartement,centre", "boost": "population", "limit": 1},
                           timeout=15)
            found = r.json() if r.status_code == 200 else []
            if found:
                lon, lat = (found[0].get("centre") or {}).get("coordinates", (None, None))
                _city_cache[key] = {"dept": found[0].get("codeDepartement", ""), "lat": lat, "lon": lon}
            else:
                _city_cache[key] = {}
        except (httpx.HTTPError, ValueError):
            _city_cache[key] = {}
    return _city_cache[key]


def distance_km(lat1, lon1, lat2, lon2) -> float:
    r1, r2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = r2 - r1, math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(r1) * math.cos(r2) * math.sin(dlon / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def in_area(location: str, ctx: SearchContext, client: httpx.Client | None = None) -> bool:
    """Lieu compatible avec la recherche : dans ton rayon (ou ton département). Dans le doute, on garde."""
    if not ctx.department:
        return True
    text = strip_accents(location.lower())
    if not location or "teletravail" in text or "remote" in text or not any(c.isalpha() for c in text):
        return True
    info = city_info(location, client) if client is not None else {}
    if info.get("lat") is not None and ctx.lat is not None:
        return distance_km(ctx.lat, ctx.lon, info["lat"], info["lon"]) <= ctx.radius_km + 5
    dept = department_of(location) or info.get("dept", "")
    if dept:
        return dept == ctx.department
    names = [strip_accents(x.lower()) for x in (ctx.city, ctx.department_name) if x]
    return any(n and n in text for n in names) or not info   # lieu non reconnu : on garde


def relative_posted(text: str, today: datetime | None = None) -> str:
    """« Posted 3 Days Ago », « Publiée il y a 3 jours », « Posted Today », « Posted 30+ Days Ago »."""
    today = today or datetime.now()
    t = (text or "").lower()
    if "today" in t or "aujourd" in t:
        return today.date().isoformat()
    if "yesterday" in t or "hier" in t:
        return (today - timedelta(days=1)).date().isoformat()
    m = re.search(r"(\d+)\+?\s*(day|jour)", t)
    if m:
        n = int(m.group(1)) + (1 if "+" in t else 0)
        return (today - timedelta(days=n)).date().isoformat()
    return ""


def in_france(location: str) -> bool:
    """Pour les logiciels qui ne donnent qu'un texte libre : écarte les lieux explicitement hors de France."""
    t = strip_accents(location.lower())
    if "france" in t or not t:
        return True
    foreign = ("united states", "usa", "united kingdom", " uk", "london", "germany", "berlin", "munich", "spain",
               "madrid", "barcelona", "italy", "milan", "netherlands", "amsterdam", "belgium", "brussels",
               "brazil", "sao paulo", "india", "singapore", "canada", "new york", "san francisco", "portugal",
               "lisbon", "poland", "switzerland", "zurich", "geneva", "dubai", "australia", "japan", "china",
               "mexico", "(br)", "(us)", "(gb)", "(de)", "(es)", "(it)", "(nl)", "(be)", "(in)")
    return not any(f in t for f in foreign)


# --- Lecture de page par Claude -----------------------------------------------------

PAGE_PROMPT = """Voici le texte de la page « offres d'emploi » du site carrière de l'entreprise {company}.
Les liens sont notés [L<n>].

<page>
{text}
</page>

Liste des liens :
{links}

Extrais TOUTES les offres d'emploi listées sur cette page. Réponds UNIQUEMENT avec un JSON :
{{"offers": [{{"title": "", "location": "", "contract": "", "summary": "extrait éventuel", "link": <n du lien vers l'offre ou null>}}]}}
N'invente rien ; laisse "" si l'information est absente. S'il n'y a aucune offre, réponds {{"offers": []}}.
"""


def text_with_links(html: str) -> tuple[str, list[str]]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["style", "script", "head", "noscript", "svg"]):
        tag.decompose()
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        if href not in links:
            links.append(href)
        a.replace_with(f"{a.get_text(' ', strip=True)} [L{links.index(href)}]")
    return html_to_text(str(soup))[:20000], links


def claude_page_offers(page_url: str, html: str, company: str, source: str, settings: dict) -> list[Offer]:
    from .. import claude_cli   # import local : évite une boucle d'imports
    text, links = text_with_links(html)
    prompt = PAGE_PROMPT.format(company=company, text=text,
                                links="\n".join(f"[L{i}] {urljoin(page_url, u)[:300]}" for i, u in enumerate(links)) or "(aucun)")
    data = claude_cli.parse_json(claude_cli.run(prompt, settings, timeout=240))
    offers = []
    for i, o in enumerate(data.get("offers") or []):
        if not isinstance(o, dict) or not str(o.get("title") or "").strip():
            continue
        link = o.get("link")
        if isinstance(link, str):
            link = int(re.sub(r"\D", "", link) or -1)
        url = urljoin(page_url, links[link]) if isinstance(link, int) and 0 <= link < len(links) else page_url
        summary = str(o.get("summary") or "").strip()
        offers.append(Offer(source=source, source_id=url if url != page_url else f"{page_url}#{i}",
                            title=str(o["title"]).strip(), company=company, location=str(o.get("location") or ""),
                            contract=normalize_contract(str(o.get("contract") or "")),
                            description=(f"Offre lue sur le site carrière de {company}. Ouvre le lien pour la description "
                                         f"complète." + (f"\n\n{summary}" if summary else "")), url=url))
    return offers


# --- Source « entreprise » utilisable par collector.process_source -----------------

class CompanySource(JobSource):
    """Adapte une entreprise suivie à l'interface JobSource."""

    def __init__(self, company: dict, settings: dict, keyword_sources: list[JobSource] | None = None,
                 allow_claude: bool = False):
        self.company = company
        self.kind = company["kind"]
        self.cfg = company["config"] if isinstance(company["config"], dict) else json.loads(company["config"] or "{}")
        self.name = f"site:{company['name']}"
        self.label = f"Site carrière · {company['name']}"
        self.settings = settings
        self.allow_claude = allow_claude
        self.keyword_sources = keyword_sources or []
        self.keyword_based = self.kind in ("workday", "smartrecruiters")
        self.needs_details = self.kind in ("workday", "smartrecruiters", "blocked")
        self._client: httpx.Client | None = None

    # recherche
    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        self._client = client
        name, src = self.company["name"], self.name
        if self.kind == "workday":
            first = _workday_search(self.cfg, keyword, client, limit=20)
            france = _workday_france_facet(first)
            offers, offset = [], 0
            data = _workday_search(self.cfg, keyword, client, limit=20, facets=france) if france else first
            while True:
                offers += [workday_offer(self.cfg, p, src, name) for p in data.get("jobPostings", [])]
                offset += 20
                if offset >= min(data.get("total", 0), MAX_PER_KEYWORD) or not data.get("jobPostings"):
                    break
                time.sleep(1)
                data = _workday_search(self.cfg, keyword, client, limit=20, offset=offset, facets=france)
            return offers
        if self.kind == "smartrecruiters":
            r = client.get(f"https://api.smartrecruiters.com/v1/companies/{self.cfg['company']}/postings",
                           params={"q": keyword, "country": "fr", "limit": 100})
            if r.status_code != 200:
                raise SourceError(f"SmartRecruiters HTTP {r.status_code}")
            return [smartrecruiters_offer(p, src, name) for p in r.json().get("content", [])][:MAX_PER_KEYWORD]
        if self.kind == "greenhouse":
            return [o for o in (greenhouse_offer(j, src, name) for j in _greenhouse_jobs(self.cfg, client))
                    if in_france(o.location)]
        if self.kind == "lever":
            return [o for o in (lever_offer(j, src, name) for j in _lever_jobs(self.cfg, client))
                    if in_france(o.location)]
        if self.kind in ("jsonld", "claude"):
            page = self.cfg.get("page") or self.company["url"]
            if not robots_allowed(page, client):
                raise SourceError("Le site interdit désormais la lecture automatique de cette page (robots.txt).")
            r = client.get(page)
            if looks_blocked(r):
                raise SourceError(f"Le site refuse désormais les programmes automatiques (réponse {r.status_code}).")
            r.raise_for_status()
            if self.kind == "jsonld":
                return [jsonld_offer(p, str(r.url), src, name, i) for i, p in enumerate(jsonld_postings(r.text))]
            if not self.allow_claude:
                return []
            return claude_page_offers(str(r.url), r.text, name, src, self.settings)
        if self.kind == "blocked":
            return self._elsewhere(ctx, client)
        return []

    def _elsewhere(self, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        """Site bloqué : recherche du nom de l'entreprise sur les autres sources."""
        from ..collector import normalize   # import local : évite une boucle d'imports
        wanted = normalize(self.company["name"])
        found, errors = [], []
        for source in self.keyword_sources:
            try:
                for o in source.search(self.company["name"], self.settings, ctx, client):
                    if wanted and wanted in normalize(o.company):
                        found.append(o)
            except Exception as e:   # une source en panne n'empêche pas les autres
                errors.append(f"{source.label} : {e}")
            time.sleep(0.3)
        if errors and not found:
            raise SourceError(" | ".join(errors)[:500])
        return found

    # détails
    def fetch_details(self, offer: Offer, client: httpx.Client) -> Offer:
        if self.kind == "workday":
            path = urlparse(offer.url).path.split(f"/{self.cfg['site']}", 1)[-1]
            time.sleep(0.8)   # rythme raisonnable : une fiche par seconde environ
            r = polite_request(client, "GET", f"{_workday_base(self.cfg)}{path}")
            r.raise_for_status()
            return workday_apply_detail(offer, r.json())
        if self.kind == "smartrecruiters":
            time.sleep(0.3)
            r = polite_request(client, "GET", offer.url)
            r.raise_for_status()
            return smartrecruiters_apply_detail(offer, r.json())
        if self.kind == "blocked":   # offre venue d'une autre source : on délègue à cette source
            for source in self.keyword_sources:
                if source.name == offer.source and source.needs_details:
                    return source.fetch_details(offer, client)
        return offer

    def prefilter(self, offer: Offer, ctx: SearchContext, settings: dict) -> bool:
        """Tri rapide AVANT de lire les fiches : lieu, ancienneté et mots exclus connus dès la liste."""
        from ..collector import _contains, _parse_date, normalize   # import local : évite une boucle d'imports
        if any(_contains(normalize(offer.title), x) for x in settings["excluded"]):
            return False
        published = _parse_date(offer.published_at)
        if published and published < datetime.now() - timedelta(days=int(settings["max_age_days"]) + 1):
            return False
        if self.kind in ("workday", "smartrecruiters"):
            return in_area(offer.location, ctx, self._client)
        return True

    def keep_location(self, offer: Offer, ctx: SearchContext) -> bool:
        """Filtre de lieu appliqué après lecture des détails."""
        country = getattr(offer, "extra_country", "")
        if country and country != "France":
            return False
        if self.kind in ("workday", "smartrecruiters", "greenhouse", "lever", "jsonld", "claude"):
            return in_area(offer.location, ctx, self._client)
        return True
