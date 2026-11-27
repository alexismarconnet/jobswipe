"""Choisir le service public (offres de la fonction publique) : pages de recherche publiques."""
import json
import re
import time
from datetime import date
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from .base import JobSource, Offer, SearchContext, html_to_text, in_department

BASE = "https://choisirleservicepublic.gouv.fr"
SEARCH = BASE + "/nos-offres/filtres/mot-cles/{kw}/{page}"
PAGES = 2
MOIS = {m: i for i, m in enumerate(["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
                                     "septembre", "octobre", "novembre", "décembre"], 1)}


def _decode(r: httpx.Response) -> str:
    return r.content.decode("utf-8", errors="replace")


class ServicePublic(JobSource):
    name = "service_public"
    label = "Choisir le service public"
    needs_details = True

    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        offers = []
        for page in range(1, PAGES + 1):
            url = SEARCH.format(kw=quote(keyword), page=f"page/{page}/" if page > 1 else "")
            r = client.get(url)
            r.raise_for_status()
            found = parse_search(_decode(r))
            offers += [o for o in found if in_department(o.location, ctx)]
            if len(found) < 10:
                break
            time.sleep(1)
        return offers

    def fetch_details(self, offer: Offer, client: httpx.Client) -> Offer:
        time.sleep(0.7)
        r = client.get(offer.url)
        r.raise_for_status()
        return apply_details(offer, _decode(r))


def _date(text: str) -> str:
    m = re.search(r"(\d{1,2})(?:er)? (\w+) (\d{4})", text)
    if m and m.group(2).lower() in MOIS:
        return date(int(m.group(3)), MOIS[m.group(2).lower()], int(m.group(1))).isoformat()
    return ""


def parse_search(html: str) -> list[Offer]:
    soup = BeautifulSoup(html, "html.parser")
    offers = []
    for card in soup.select(".fr-card--offer"):
        link = card.select_one(".fr-card__title a[href]")
        if not link:
            continue
        href = link["href"]
        m = re.search(r"reference-([^/]+)/?$", href)
        info = {}
        for li in card.select(".fr-card__desc li"):
            label = li.select_one(".sr-only")
            key = label.get_text(strip=True).rstrip(" :") if label else "date"
            if label:
                label.extract()
            info[key] = re.sub(r"\s+", " ", li.get_text(" ", strip=True))
        offers.append(Offer(
            source="service_public",
            source_id=m.group(1) if m else href,
            title=link.get_text(strip=True),
            company=info.get("Employeur", ""),
            location=info.get("Localisation", "").replace(" )", ")").replace("( ", "("),
            description=info.get("Fonction publique", ""),  # remplacée par la description complète
            url=href if href.startswith("http") else BASE + href,
            published_at=_date(info.get("date", "")),
        ))
    return offers


def apply_details(offer: Offer, html: str) -> Offer:
    soup = BeautifulSoup(html, "html.parser")
    fonction = offer.description
    offer.description = ""
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            desc = data.get("description") or data.get("Description") or ""
            offer.description = html_to_text(desc) if "<" in desc else desc.strip()
            salary = data.get("baseSalary")
            if isinstance(salary, str) and "renseign" not in salary.lower():
                offer.salary = salary
            if data.get("datePosted") and not offer.published_at:
                offer.published_at = str(data["datePosted"])[:10]
            break
    if not offer.description:  # repli : sections principales de la page
        parts = []
        for h in soup.select("h2"):
            title = h.get_text(strip=True)
            if title in ("Vos missions en quelques mots", "Profil recherché"):
                block = h.find_next_sibling()
                if block:
                    parts.append(f"{title}\n{html_to_text(str(block))}")
        offer.description = "\n\n".join(parts)
    if fonction:
        offer.description = f"{fonction}\n\n{offer.description}".strip()
    return offer
