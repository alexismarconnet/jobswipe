"""Interface commune des sources d'offres."""
import re
import unicodedata
from dataclasses import asdict, dataclass, field

import httpx
from bs4 import BeautifulSoup

USER_AGENT = "Mozilla/5.0 (compatible; JobSwipe/1.0)"


class SourceError(Exception):
    """Erreur lisible remontée dans le journal de collecte."""


@dataclass
class Offer:
    source: str
    source_id: str
    title: str
    company: str = ""
    location: str = ""
    contract: str = ""
    salary: str = ""
    description: str = ""
    url: str = ""
    published_at: str = ""   # ISO 8601 (date ou datetime)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchContext:
    """Localisation résolue + critères communs à toutes les sources."""
    city: str = ""
    insee: str = ""
    department: str = ""
    department_name: str = ""
    region_name: str = ""
    lat: float | None = None
    lon: float | None = None
    radius_km: int = 30
    max_age_days: int = 7
    contracts: list[str] = field(default_factory=list)


class JobSource:
    name = ""
    label = ""
    needs_details = False   # True si la description complète exige une requête par offre
    keyword_based = True    # False : une seule recherche par collecte (ex. boîte mail)
    filter_keywords = True  # False : ne pas exiger qu'un mot-clé apparaisse dans l'offre

    def is_configured(self, settings: dict) -> bool:
        return True

    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        raise NotImplementedError

    def fetch_details(self, offer: Offer, client: httpx.Client) -> Offer:
        return offer


def make_client() -> httpx.Client:
    return httpx.Client(
        timeout=30,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "fr-FR,fr;q=0.9"},
    )


def html_to_text(html: str) -> str:
    """HTML -> texte lisible en gardant les retours à la ligne."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "ul", "ol"]):
        if tag.name == "li":
            tag.insert_before("\n• ")
        else:
            tag.insert_before("\n")
            tag.insert_after("\n")
    text = soup.get_text()
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def normalize_contract(raw: str) -> str:
    """Ramène les libellés de contrat des différents sites à un vocabulaire commun."""
    t = strip_accents((raw or "").lower())
    if not t:
        return ""
    if "cdi" in t or "indetermin" in t or t == "permanent":
        return "CDI"
    if "cdd" in t or "determin" in t or t == "contract":
        return "CDD"
    if "interim" in t or t == "mis" or "travail temporaire" in t:
        return "Intérim"
    if "freelance" in t or "independant" in t or "liberal" in t or t == "lib":
        return "Freelance"
    if "alternance" in t or "apprenti" in t or "professionnalisation" in t:
        return "Alternance"
    if "stage" in t:
        return "Stage"
    if "saison" in t or t == "sai":
        return "Saisonnier"
    return raw.strip()


_DEPT = re.compile(r"\b(2[AB]|97\d|\d{2})\b")


def department_of(text: str) -> str:
    """Extrait un numéro de département d'un libellé (« Hérault (34) », « 69003 », « 69 - Lyon »)."""
    if not text:
        return ""
    m = re.search(r"\b(\d{5})\b", text)
    if m:
        cp = m.group(1)
        return cp[:3] if cp.startswith("97") else cp[:2]
    m = _DEPT.search(text)
    return m.group(1) if m else ""


def in_department(location_text: str, ctx: "SearchContext") -> bool:
    """Filtre géographique approché pour les sources sans recherche par ville."""
    if not ctx.department:
        return True
    dept = department_of(location_text)
    return not dept or dept == ctx.department
