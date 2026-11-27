import json
from email.message import EmailMessage

from app.sources import email_alerts, freework, service_public
from app.sources.base import SearchContext, department_of, in_department
from app.settings import update_settings, get_settings
from conftest import FIXTURES
from test_docx_and_tailor import _fake_claude


def test_freework_parse():
    o = freework.parse_offer(json.loads((FIXTURES / "freework.json").read_text())[0])
    assert o.title == "IT Quant Python" and o.company == "TL Consulting" and o.contract == "CDI"
    assert o.url == "https://www.free-work.com/fr/tech-it/job-mission/developpeur-python/it-quant-python"
    assert "Contexte" in o.description and o.published_at.startswith("2026-")


def test_service_public_parse():
    offers = service_public.parse_search((FIXTURES / "service_public_search.html").read_text())
    assert len(offers) == 2
    o = offers[0]
    assert o.title and o.company and "(" in o.location and o.published_at.startswith("20")
    assert o.contract == ""                       # le type de fonction publique n'est pas un contrat
    service_public.apply_details(o, (FIXTURES / "service_public_detail.html").read_text())
    assert len(o.description) > 100 and o.description.startswith("Fonction publique")


def test_department_filter():
    assert department_of("Hérault (34)") == "34"
    assert department_of("69003 Lyon") == "69"
    assert department_of("Lyon 3e - 69") == "69"
    ctx = SearchContext(department="69")
    assert in_department("Rhône (69)", ctx) and not in_department("Hérault (34)", ctx)
    assert in_department("France entière", ctx)       # lieu inconnu : gardée
    assert in_department("Hérault (34)", SearchContext())


def make_alert():
    msg = EmailMessage()
    msg["From"] = "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>"
    msg["Subject"] = "Développeur Python : 2 nouvelles offres"
    msg["Message-ID"] = "<abc@linkedin.com>"
    msg["Date"] = "Thu, 26 Nov 2026 08:00:00 +0100"
    msg.set_content("texte")
    msg.add_alternative('<p><a href="https://www.linkedin.com/jobs/view/111">Développeur Python</a> ACME · Lyon</p>'
                        '<p><a href="https://www.linkedin.com/jobs/view/222">Data engineer</a> Foo · Paris</p>', subtype="html")
    return msg


def test_email_body_numbers_links():
    body, links = email_alerts._body(make_alert())
    assert links == ["https://www.linkedin.com/jobs/view/111", "https://www.linkedin.com/jobs/view/222"]
    assert "Développeur Python [L0]" in body


def test_email_extraction_with_claude(tmp_path):
    answer = json.dumps({"site": "LinkedIn", "offers": [
        {"title": "Développeur Python", "company": "ACME", "location": "Lyon", "contract": "CDI", "link": 0},
        {"title": "Data engineer", "company": "Foo", "location": "Paris", "link": "L1"},
        {"title": "", "link": 5}]})
    update_settings({"claude_command": _fake_claude(tmp_path, answer)})
    offers = email_alerts.extract_offers(make_alert(), get_settings())
    assert [o.title for o in offers] == ["Développeur Python", "Data engineer"]
    assert offers[0].url.endswith("/111") and offers[1].url.endswith("/222")
    assert offers[0].contract == "CDI" and "LinkedIn" in offers[0].description


class FakeBox:
    def __init__(self, messages):
        self.messages = messages

    def fetch(self, num, what):
        return "OK", [(b"1", self.messages[int(num)].as_bytes())]


def test_email_processing_skips_seen_and_unrelated(tmp_path):
    answer = json.dumps({"site": "LinkedIn", "offers": [{"title": "Développeur Python", "company": "ACME", "link": 0}]})
    update_settings({"claude_command": _fake_claude(tmp_path, answer)})
    perso = EmailMessage()
    perso["From"] = "Maman <m@example.com>"; perso["Subject"] = "Dimanche"; perso["Message-ID"] = "<p@x>"
    perso.set_content("Bisous")
    box = FakeBox([make_alert(), perso])
    src = email_alerts.EmailAlerts()
    assert len(src._process(box, [b"0", b"1"], get_settings())) == 1
    assert src._process(box, [b"0", b"1"], get_settings()) == []      # déjà traités


def test_freework_area_filter():
    ctx = SearchContext(department="69", department_name="Rhône", region_name="Auvergne-Rhône-Alpes")
    fr = lambda **loc: {"location": {"countryCode": "FR", **loc}, "remoteMode": "partial"}  # noqa: E731
    assert freework.matches_area(fr(postalCode="69003"), ctx)
    assert not freework.matches_area(fr(postalCode="75001"), ctx)
    assert freework.matches_area(fr(adminLevel2="Rhône", locality="Lyon"), ctx)
    assert not freework.matches_area(fr(adminLevel2="Nord", locality="Lille"), ctx)
    assert freework.matches_area(fr(), ctx)                                           # lieu non précisé
    assert not freework.matches_area(fr(adminLevel1="Île-de-France"), ctx)
    assert freework.matches_area(fr(adminLevel1="Auvergne-Rhône-Alpes"), ctx)
    assert not freework.matches_area({"location": {"countryCode": "GB"}}, ctx)
    assert freework.matches_area({"location": {"countryCode": "FR", "adminLevel2": "Nord"}, "remoteMode": "full"}, ctx)
