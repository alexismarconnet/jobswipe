import json
import sys
from datetime import datetime, timedelta

import httpx

from app import collector, companies, db
from app.settings import get_settings, update_settings
from app.sources import company_sites as cs
from app.sources.base import Offer, SearchContext
from conftest import FIXTURES

FX = lambda name: json.loads((FIXTURES / name).read_text())  # noqa: E731


def client_for(routes: dict) -> httpx.Client:
    """Client httpx hors ligne : routes {(méthode, morceau d'URL): réponse}."""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for (method, part), resp in routes.items():
            if request.method == method and part in url:
                return resp(request) if callable(resp) else resp
        return httpx.Response(404, text="not found")
    return httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "test"})


def test_detect_from_url():
    wd = cs.detect_from_url("https://thales.wd3.myworkdayjobs.com/fr-FR/Careers/job/Paris/Data_R1")
    assert wd == {"kind": "workday", "config": {"host": "thales.wd3.myworkdayjobs.com", "tenant": "thales", "site": "Careers"}}
    assert cs.detect_from_url("https://careers.smartrecruiters.com/Ubisoft2")["config"] == {"company": "Ubisoft2"}
    assert cs.detect_from_url("https://job-boards.greenhouse.io/mirakl/jobs/123")["config"]["board"] == "mirakl"
    assert cs.detect_from_url("https://jobs.lever.co/swile")["config"]["company"] == "swile"
    assert cs.detect_from_url("https://www.exemple.fr/carrieres") is None


def test_detect_page_variants():
    ok_robots = httpx.Response(200, text="User-agent: *\nDisallow: /admin/")
    embed = '<html><iframe src="https://acme.wd3.myworkdayjobs.com/fr-FR/AcmeJobs"></iframe></html>'
    wd_list = httpx.Response(200, json={"total": 5, "jobPostings": [], "facets": []})
    c = client_for({("GET", "robots.txt"): ok_robots, ("GET", "acme.fr/jobs"): httpx.Response(200, text=embed),
                    ("POST", "myworkdayjobs.com"): wd_list})
    r = cs.detect("https://acme.fr/jobs", c)
    assert r["kind"] == "workday" and r["config"]["site"] == "AcmeJobs"

    ld = {"@context": "https://schema.org", "@graph": [{"@type": "JobPosting", "title": "Ingénieur data",
          "description": "<p>Python</p>", "url": "/offre/1", "jobLocation": {"address": {"addressLocality": "Lyon", "postalCode": "69003"}}}]}
    page = f'<html><script type="application/ld+json">{json.dumps(ld)}</script></html>'
    c = client_for({("GET", "robots.txt"): ok_robots, ("GET", "exemple.fr/emplois"): httpx.Response(200, text=page)})
    r = cs.detect("https://exemple.fr/emplois", c)
    assert r["kind"] == "jsonld" and r["count"] == 1
    offer = cs.jsonld_offer(cs.jsonld_postings(page)[0], "https://exemple.fr/emplois", "site:X", "X", 0)
    assert offer.url == "https://exemple.fr/offre/1" and offer.location == "69003 Lyon" and offer.description == "Python"

    plain = "<html><body><h1>Nos offres</h1><a href='/o/1'>Ingénieur data</a>" + "x" * 30000 + "</body></html>"
    c = client_for({("GET", "robots.txt"): ok_robots, ("GET", "maison.fr"): httpx.Response(200, text=plain)})
    assert cs.detect("https://maison.fr/offres", c)["kind"] == "claude"


def test_detect_blocked_never_bypassed():
    c = client_for({("GET", "robots.txt"): httpx.Response(404), ("GET", "safran"): httpx.Response(403, text="Forbidden")})
    r = cs.detect("https://www.safran-group.com/fr/offres", c)
    assert r["kind"] == "blocked" and "403" in r["message"]
    c = client_for({("GET", "robots.txt"): httpx.Response(200, text="User-agent: *\nDisallow: /carrieres")})
    r = cs.detect("https://interdit.fr/carrieres", c)
    assert r["kind"] == "blocked" and "robots.txt" in r["message"]


def test_workday_parsing_and_france_facet():
    data = FX("workday_list.json")
    facet = cs._workday_france_facet(data)
    assert facet == {"locationCountry": ["54c5b6971ffb4bf0b116fe7651ec789a"]}
    cfg = {"host": "thales.wd3.myworkdayjobs.com", "tenant": "thales", "site": "Careers"}
    o = cs.workday_offer(cfg, data["jobPostings"][0], "site:Thales", "Thales")
    assert o.url.startswith("https://thales.wd3.myworkdayjobs.com/Careers/job/")
    cs.workday_apply_detail(o, FX("workday_detail.json"))
    assert "analyse de données" in o.description and "(India)" in o.location
    src = cs.CompanySource({"name": "Thales", "kind": "workday", "config": cfg, "url": ""}, get_settings())
    assert not src.keep_location(o, SearchContext())   # hors de France


def test_relative_posted():
    today = datetime(2026, 11, 30)
    assert cs.relative_posted("Posted Today", today) == "2026-11-30"
    assert cs.relative_posted("Posted 3 Days Ago", today) == "2026-11-27"
    assert cs.relative_posted("Posted 30+ Days Ago", today) == "2026-10-30"


def test_smartrecruiters_greenhouse_lever_parsing():
    p = FX("smartrecruiters_list.json")["content"][0]
    o = cs.smartrecruiters_offer(p, "site:Ubisoft", "Ubisoft")
    assert o.company == "Ubisoft" and "Paris" in o.location and o.contract == "CDI"
    cs.smartrecruiters_apply_detail(o, FX("smartrecruiters_detail.json"))
    assert "Texte jobDescription" in o.description and o.url.startswith("https://jobs.smartrecruiters.com/")
    g = cs.greenhouse_offer(FX("greenhouse.json")["jobs"][0], "site:Mirakl", "Mirakl")
    assert g.location == "Paris, France" and g.description == "Description Data"
    lv = cs.lever_offer(FX("lever.json")[0], "site:Swile", "Swile")
    assert "(BR)" in lv.location and not cs.in_france(lv.location) and "Python" in lv.description


def test_in_area_uses_radius():
    ctx = SearchContext(city="Paris", department="75", department_name="Paris", lat=48.8566, lon=2.3522, radius_km=30)
    geo = {"Vélizy-Villacoublay": [{"codeDepartement": "78", "centre": {"coordinates": [2.19, 48.78]}}],
           "Lyon": [{"codeDepartement": "69", "centre": {"coordinates": [4.83, 45.76]}}]}

    def handler(request):
        name = request.url.params.get("nom")
        return httpx.Response(200, json=geo.get(name, []))
    c = httpx.Client(transport=httpx.MockTransport(handler))
    cs._city_cache.clear()
    assert cs.in_area("Vélizy-Villacoublay", ctx, c)        # 78, mais à ~15 km de Paris
    assert not cs.in_area("Lyon", ctx, c)
    assert cs.in_area("Ville inconnue", ctx, c)               # dans le doute, on garde
    assert cs.in_area("2 Locations", ctx, c) and cs.in_area("", ctx, c)


class FakeKeywordSource:
    name, label, keyword_based, needs_details = "fake", "Fake", True, False

    def search(self, keyword, settings, ctx, client):
        return [Offer(source="fake", source_id="1", title="Ingénieur data", company="SAFRAN Aircraft Engines",
                      description="data"),
                Offer(source="fake", source_id="2", title="Ingénieur data", company="Autre entreprise", description="data")]


def test_blocked_company_searched_elsewhere():
    src = cs.CompanySource({"name": "Safran", "kind": "blocked", "config": {}, "url": "x"}, get_settings(),
                           keyword_sources=[FakeKeywordSource()])
    found = src.search("", get_settings(), SearchContext(), client=None)
    assert [o.company for o in found] == ["SAFRAN Aircraft Engines"]


def test_claude_site_waits_for_consent(tmp_path, monkeypatch):
    from test_docx_and_tailor import _fake_claude
    update_settings({"keywords": ["data"], "max_age_days": 3650,
                     "claude_command": _fake_claude(tmp_path, json.dumps({"offers": [
                         {"title": "Ingénieur data", "location": "Paris", "link": 0}]}))})
    monkeypatch.setattr(companies, "analyze", lambda url: {"kind": "claude", "config": {"page": url}, "url": url,
                                                           "message": "Claude"})
    comp = companies.create("Maison", "https://maison.fr/offres")
    page = "<html><a href='/o/1'>Ingénieur data</a></html>"
    monkeypatch.setattr(collector, "make_client", lambda: client_for({
        ("GET", "robots.txt"): httpx.Response(404), ("GET", "maison.fr/offres"): httpx.Response(200, text=page)}))
    r = collector.run_companies([comp["id"]])          # sans accord : rien n'est lu
    assert r["new"] == 0 and companies.pending_claude()[0]["id"] == comp["id"]
    r = collector.run_companies([comp["id"]], allow_claude=True)
    assert r["new"] == 1 and companies.pending_claude() == []
    with db.get_conn() as conn:
        row = conn.execute("SELECT source, url FROM offers").fetchone()
    assert row["source"] == "site:Maison" and row["url"] == "https://maison.fr/o/1"
    companies.skip_claude([comp["id"]])
    assert companies.get(comp["id"])["last_status"] == "skipped"


def test_companies_api(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main, scheduler, tailor
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(tailor, "start_worker", lambda: None)
    monkeypatch.setattr(companies, "analyze", lambda url: {"kind": "greenhouse", "config": {"board": "x"}, "url": url,
                                                           "message": "Greenhouse détecté — 3 offres."})
    with TestClient(main.app) as c:
        assert c.post("/api/companies", json={"name": "", "url": "x"}).status_code == 400
        comp = c.post("/api/companies", json={"name": "Mirakl", "url": "https://job-boards.greenhouse.io/x"}).json()
        assert comp["kind_label"] == "Greenhouse"
        assert c.put(f"/api/companies/{comp['id']}", json={"enabled": False}).json()["enabled"] == 0
        assert c.get("/api/status").json()["claude_sites_pending"] == []
        c.delete(f"/api/companies/{comp['id']}")
        assert c.get("/api/companies").json() == []
