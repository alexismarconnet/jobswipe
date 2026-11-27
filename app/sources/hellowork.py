"""HelloWork : lecture des pages de résultats publiques + données structurées (JSON-LD) des offres."""
import json
import re
import time
from datetime import datetime, timedelta

import httpx
from bs4 import BeautifulSoup

from .base import JobSource, Offer, SearchContext, html_to_text, normalize_contract

BASE = "https://www.hellowork.com"
SEARCH_URL = BASE + "/fr-fr/emploi/recherche.html"
PAGES = 3


class HelloWork(JobSource):
    name = "hellowork"
    label = "HelloWork"
    needs_details = True

    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        params = {"k": keyword, "d": _date_filter(ctx.max_age_days)}
        if ctx.city:
            params["l"] = ctx.city
            params["ray"] = ctx.radius_km
        offers: list[Offer] = []
        for page in range(1, PAGES + 1):
            if page > 1:
                params["p"] = page
                time.sleep(1)
            r = client.get(SEARCH_URL, params=params)
            r.raise_for_status()
            found = parse_search(r.text)
            offers += found
            if len(found) < 20:
                break
        return offers

    def fetch_details(self, offer: Offer, client: httpx.Client) -> Offer:
        time.sleep(0.7)
        r = client.get(offer.url)
        r.raise_for_status()
        return apply_details(offer, r.text)


def _date_filter(max_age_days: int) -> str:
    if max_age_days <= 1:
        return "h"
    if max_age_days <= 7:
        return "w"
    if max_age_days <= 31:
        return "m"
    return "all"


def _relative_date(text: str, today: datetime | None = None) -> str:
    today = today or datetime.now()
    t = text.lower()
    m = re.search(r"il y a (\d+) (jour|heure|minute|semaine|mois)", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"jour": timedelta(days=n), "semaine": timedelta(weeks=n), "mois": timedelta(days=30 * n)}.get(unit, timedelta())
        return (today - delta).date().isoformat()
    if "hier" in t:
        return (today - timedelta(days=1)).date().isoformat()
    if "aujourd" in t or "instant" in t:
        return today.date().isoformat()
    return ""


def parse_search(html: str) -> list[Offer]:
    soup = BeautifulSoup(html, "html.parser")
    offers = []
    for card in soup.select('[data-cy="serpCard"]'):
        link = card.select_one('a[data-cy="offerTitle"]')
        if not link or not link.get("href"):
            continue
        m = re.search(r"/emplois/(\d+)\.html", link["href"])
        if not m:
            continue
        spans = link.select("h3 span")
        title = spans[0].get_text(strip=True) if spans else link.get_text(strip=True)
        company = spans[1].get_text(strip=True) if len(spans) > 1 else ""
        loc = card.select_one('[data-cy="localisationCard"]')
        contract = card.select_one('[data-cy="contractCard"]')
        salary = next((t.get_text(strip=True) for t in card.select(".tag-secondary-s") if "€" in t.get_text()), "")
        date_text = next((d.get_text(strip=True) for d in card.select("div") if re.match(r"(il y a|hier|aujourd)", d.get_text(strip=True).lower())), "")
        offers.append(Offer(
            source="hellowork",
            source_id=m.group(1),
            title=title,
            company=company,
            location=loc.get_text(strip=True) if loc else "",
            contract=normalize_contract(contract.get_text(strip=True) if contract else ""),
            salary=salary.replace(" ", " ").replace("\xa0", " "),
            url=BASE + link["href"].split("?")[0],
            published_at=_relative_date(date_text),
        ))
    return offers


def apply_details(offer: Offer, html: str) -> Offer:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                offer.description = html_to_text(item.get("description", ""))
                if item.get("datePosted"):
                    offer.published_at = item["datePosted"]
                if not offer.company:
                    offer.company = (item.get("hiringOrganization") or {}).get("name", "")
                return offer
    return offer
