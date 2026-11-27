"""API officielle Adzuna (https://developer.adzuna.com) : agrège de nombreux sites d'emploi."""
import httpx

from .base import JobSource, Offer, SearchContext, SourceError, html_to_text, normalize_contract

SEARCH_URL = "https://api.adzuna.com/v1/api/jobs/fr/search/{page}"
PAGES = 2


class Adzuna(JobSource):
    name = "adzuna"
    label = "Adzuna"

    def is_configured(self, settings: dict) -> bool:
        return bool(settings.get("adzuna_app_id") and settings.get("adzuna_app_key"))

    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        params = {
            "app_id": settings["adzuna_app_id"],
            "app_key": settings["adzuna_app_key"],
            "results_per_page": 50,
            "what_phrase": keyword,
            "max_days_old": ctx.max_age_days,
            "sort_by": "date",
        }
        if ctx.city:
            params["where"] = ctx.city
            params["distance"] = ctx.radius_km
        if ctx.contracts == ["CDI"]:
            params["permanent"] = 1
        elif ctx.contracts == ["CDD"]:
            params["contract"] = 1

        offers: list[Offer] = []
        for page in range(1, PAGES + 1):
            r = client.get(SEARCH_URL.format(page=page), params=params, headers={"Accept": "application/json"})
            if r.status_code in (401, 403):
                raise SourceError("Identifiants Adzuna refusés. Vérifie app_id / app_key.")
            if r.status_code != 200:
                raise SourceError(f"Adzuna HTTP {r.status_code} : {r.text[:200]}")
            results = r.json().get("results", [])
            offers += [parse_offer(o) for o in results]
            if len(results) < params["results_per_page"]:
                break
        return offers


def _salary(o: dict) -> str:
    lo, hi = o.get("salary_min"), o.get("salary_max")
    if not lo and not hi:
        return ""
    fmt = lambda v: f"{int(v):,}".replace(",", " ")  # noqa: E731
    approx = " (estimé)" if str(o.get("salary_is_predicted")) == "1" else ""
    if lo and hi and int(lo) != int(hi):
        return f"{fmt(lo)} - {fmt(hi)} € / an{approx}"
    return f"{fmt(lo or hi)} € / an{approx}"


def parse_offer(o: dict) -> Offer:
    return Offer(
        source="adzuna",
        source_id=str(o["id"]),
        title=html_to_text(o.get("title", "")),
        company=(o.get("company") or {}).get("display_name", "") or "",
        location=(o.get("location") or {}).get("display_name", "") or "",
        contract=normalize_contract(o.get("contract_type", "") or ""),
        salary=_salary(o),
        description=html_to_text(o.get("description", "")),
        url=o.get("redirect_url", ""),
        published_at=o.get("created", "") or "",
    )
