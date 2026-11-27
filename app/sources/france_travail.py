"""API officielle « Offres d'emploi v2 » de France Travail (https://francetravail.io)."""
import time

import httpx

from .base import JobSource, Offer, SearchContext, SourceError, normalize_contract

TOKEN_URL = "https://entreprise.francetravail.fr/connexion/oauth2/access_token?realm=%2Fpartenaire"
SEARCH_URL = "https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search"
DETAIL_URL = "https://candidat.francetravail.fr/offres/recherche/detail/{id}"
SCOPE = "api_offresdemploiv2 o2dsoffre"

CONTRACT_CODES = {"CDI": "CDI", "CDD": "CDD", "Intérim": "MIS", "Freelance": "LIB"}
# L'API refuse le code INSEE global des villes à arrondissements : on prend le 1er arrondissement.
ARRONDISSEMENTS = {"75056": "75101", "13055": "13201", "69123": "69381"}
PUBLIEE_DEPUIS = [1, 3, 7, 14, 31]


class FranceTravail(JobSource):
    name = "france_travail"
    label = "France Travail"

    def __init__(self):
        self._token: str | None = None
        self._token_exp = 0.0
        self._token_key: tuple | None = None

    def is_configured(self, settings: dict) -> bool:
        return bool(settings.get("france_travail_client_id") and settings.get("france_travail_client_secret"))

    def _get_token(self, settings: dict, client: httpx.Client) -> str:
        key = (settings["france_travail_client_id"], settings["france_travail_client_secret"])
        if self._token and self._token_key == key and time.time() < self._token_exp - 60:
            return self._token
        r = client.post(
            TOKEN_URL,
            data={"grant_type": "client_credentials", "client_id": key[0], "client_secret": key[1], "scope": SCOPE},
        )
        if r.status_code != 200:
            raise SourceError(f"Identifiants France Travail refusés (HTTP {r.status_code}). Vérifie client_id / client_secret.")
        data = r.json()
        self._token, self._token_key = data["access_token"], key
        self._token_exp = time.time() + int(data.get("expires_in", 1499))
        return self._token

    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        token = self._get_token(settings, client)
        params = {
            "motsCles": keyword.replace(",", " "),
            "range": "0-149",
            "sort": 1,  # par date
            "publieeDepuis": next((d for d in PUBLIEE_DEPUIS if d >= ctx.max_age_days), 31),
        }
        if ctx.insee:
            params["commune"] = ARRONDISSEMENTS.get(ctx.insee, ctx.insee)
            params["distance"] = ctx.radius_km
        elif ctx.department:
            params["departement"] = ctx.department
        codes = [CONTRACT_CODES[c] for c in ctx.contracts if c in CONTRACT_CODES]
        if codes:
            params["typeContrat"] = ",".join(codes)

        r = client.get(SEARCH_URL, params=params, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        if r.status_code == 204:
            return []
        if r.status_code not in (200, 206):
            raise SourceError(f"France Travail HTTP {r.status_code} : {r.text[:200]}")
        return [parse_offer(o) for o in r.json().get("resultats", [])]


def parse_offer(o: dict) -> Offer:
    origine = o.get("origineOffre") or {}
    return Offer(
        source="france_travail",
        source_id=str(o["id"]),
        title=o.get("intitule", "").strip(),
        company=(o.get("entreprise") or {}).get("nom", "") or "",
        location=(o.get("lieuTravail") or {}).get("libelle", "") or "",
        contract=normalize_contract(o.get("typeContrat", "")) or o.get("typeContratLibelle", ""),
        salary=(o.get("salaire") or {}).get("libelle", "") or "",
        description=o.get("description", "") or "",
        url=origine.get("urlOrigine") or DETAIL_URL.format(id=o["id"]),
        published_at=o.get("dateCreation", "") or "",
    )
