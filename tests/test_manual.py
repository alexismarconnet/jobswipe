from fastapi.testclient import TestClient

from app import db, manual, tailor, tracking


def client(monkeypatch, queued):
    from app import main, scheduler
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(tailor, "start_worker", lambda: None)
    monkeypatch.setattr(tailor, "_queue", type("Q", (), {"put": lambda self, x: queued.append(x)})())
    return TestClient(main.app)


OFFER = {"title": "Ingénieur Computer Vision H/F", "company": "Acme Robotics", "location": "Lyon",
         "contract": "CDI", "url": "www.acme.fr/jobs/42", "description": "Vision, Python", "origin": "LinkedIn"}


def test_add_to_retenues_generates_documents(monkeypatch):
    queued = []
    with client(monkeypatch, queued) as c:
        oid = c.post("/api/offers/manual", json={**OFFER, "destination": "liked", "generate": True}).json()["offer_id"]
        assert queued == [oid]
        liked = c.get("/api/applications").json()
        assert [x["id"] for x in liked] == [oid] and liked[0]["status"] == "pending"
        d = c.get(f"/api/applications/{oid}").json()
        assert d["offer"]["source"] == "manual" and d["offer"]["origin"] == "LinkedIn"
        assert d["offer"]["url"] == "https://www.acme.fr/jobs/42" and d["tracking"]["stage"] == "to_apply"
        assert d["tracking"]["events"][0]["text"] == "Offre ajoutée manuellement (LinkedIn)"


def test_add_without_generation(monkeypatch):
    queued = []
    with client(monkeypatch, queued) as c:
        oid = c.post("/api/offers/manual", json={**OFFER, "destination": "liked", "generate": False}).json()["offer_id"]
        assert queued == [] and c.get("/api/applications").json()[0]["status"] == "none"
        assert oid


def test_already_applied_goes_to_tracking(monkeypatch):
    queued = []
    with client(monkeypatch, queued) as c:
        r = c.post("/api/offers/manual", json={**OFFER, "destination": "sent", "generate": False,
                                               "sent_at": "2026-11-20", "channel": "linkedin", "contact_name": "M. Durand"})
        oid = r.json()["offer_id"]
        assert queued == [] and c.get("/api/applications").json() == []      # pas dans Retenues
        t = c.get(f"/api/applications/{oid}").json()["tracking"]
        assert t["stage"] == "sent" and t["sent_at"] == "2026-11-20" and t["channel"] == "linkedin"
        assert t["contact_name"] == "M. Durand"
        assert [x["id"] for x in tracking.list_tracked()] == [oid]
        csv_text = c.get("/api/tracking/export.csv").text
        assert "Acme Robotics" in csv_text and "Ajout manuel · LinkedIn" in csv_text


def test_duplicate_and_validation(monkeypatch):
    with client(monkeypatch, []) as c:
        oid = c.post("/api/offers/manual", json={**OFFER, "destination": "liked", "generate": False}).json()["offer_id"]
        dup = c.post("/api/offers/manual", json={**OFFER, "title": "ingénieur computer vision (F/H)",
                                                 "company": "ACME ROBOTICS", "destination": "liked"})
        assert dup.status_code == 409 and dup.json()["detail"]["offer_id"] == oid
        assert c.post("/api/offers/manual", json={"title": "", "company": "X"}).status_code == 400


def test_edit_only_manual_offers(monkeypatch):
    with client(monkeypatch, []) as c:
        oid = c.post("/api/offers/manual", json={**OFFER, "destination": "liked", "generate": False}).json()["offer_id"]
        assert c.put(f"/api/offers/{oid}/manual", json={**OFFER, "description": "Nouvelle description"}).status_code == 200
        assert c.get(f"/api/applications/{oid}").json()["offer"]["description"] == "Nouvelle description"
        with db.get_conn() as conn:
            other = conn.execute("INSERT INTO offers(fingerprint, source, source_id, title, collected_at, status) "
                                 "VALUES('zz', 'hellowork', '1', 'T', ?, 'liked')", (db.now(),)).lastrowid
        assert c.put(f"/api/offers/{other}/manual", json=OFFER).status_code == 403
        assert c.put("/api/offers/99999/manual", json=OFFER).status_code == 404


def test_purged_offer_can_be_added_again():
    oid = manual.create_manual_offer({**OFFER, "generate": False})
    tracking.remove([oid])
    tracking.purge([oid])
    new_id = manual.create_manual_offer({**OFFER, "generate": False})
    assert new_id != oid
