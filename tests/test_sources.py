import json
from datetime import datetime

from app.sources import adzuna, france_travail, hellowork
from app.sources.base import Offer, html_to_text, normalize_contract
from conftest import FIXTURES


def test_france_travail_parse():
    data = json.loads((FIXTURES / "france_travail.json").read_text())
    offers = [france_travail.parse_offer(o) for o in data["resultats"]]
    a, b = offers
    assert a.title == "Développeur Python H/F" and a.company == "ACME"
    assert a.contract == "CDI" and a.location == "69 - LYON 03"
    assert a.url.endswith("/detail/123ABCD")          # pas d'urlOrigine -> lien France Travail
    assert b.contract == "Intérim" and b.url == "https://exemple.fr/offre/456" and b.company == ""


def test_adzuna_parse():
    o = adzuna.parse_offer(json.loads((FIXTURES / "adzuna.json").read_text())["results"][0])
    assert o.title == "Développeur Python (H/F)"       # balises retirées
    assert o.contract == "CDI"
    assert o.salary == "42 000 - 52 000 € / an"


def test_hellowork_search_and_details():
    offers = hellowork.parse_search((FIXTURES / "hellowork_search.html").read_text())
    assert len(offers) == 3
    o = offers[0]
    assert o.source_id.isdigit() and o.url.startswith("https://www.hellowork.com/fr-fr/emplois/")
    assert o.title and o.company and o.location and o.contract
    hellowork.apply_details(o, (FIXTURES / "hellowork_detail.html").read_text())
    assert "Développer des services Python." in o.description
    assert "• FastAPI" in o.description
    assert o.published_at.startswith("20")


def test_relative_dates():
    today = datetime(2026, 11, 27)
    assert hellowork._relative_date("il y a 2 jours", today) == "2026-11-25"
    assert hellowork._relative_date("Hier", today) == "2026-11-26"
    assert hellowork._relative_date("il y a 3 heures", today) == "2026-11-27"


def test_normalize_contract():
    assert normalize_contract("Contrat à durée indéterminée") == "CDI"
    assert normalize_contract("CDD de 6 mois") == "CDD"
    assert normalize_contract("Intérim") == "Intérim"
    assert normalize_contract("Freelance / Indépendant") == "Freelance"
    assert normalize_contract("Alternance") == "Alternance"


def test_html_to_text():
    assert html_to_text("<p>a<br>b</p><ul><li>x</li></ul>") == "a\nb\n\n• x"
