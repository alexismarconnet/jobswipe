import io

from docx import Document
from fastapi.testclient import TestClient

from app import db, tailor


def client(monkeypatch):
    from app import main, scheduler
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(tailor, "start_worker", lambda: None)
    return TestClient(main.app)


def add_offer(fp="a", title="Dev Python"):
    with db.get_conn() as conn:
        return conn.execute("INSERT INTO offers(fingerprint, source, source_id, title, collected_at) VALUES(?, 's', ?, ?, ?)",
                            (fp, fp, title, db.now())).lastrowid


def test_swipe_and_undo(monkeypatch):
    queued = []
    monkeypatch.setattr(tailor, "_queue", type("Q", (), {"put": lambda self, x: queued.append(x)})())
    with client(monkeypatch) as c:
        a, b = add_offer("a"), add_offer("b")
        assert c.get("/api/offers/next").json()["remaining"] == 2
        assert c.post(f"/api/offers/{a}/swipe", json={"direction": "right"}).status_code == 200
        assert c.post(f"/api/offers/{b}/swipe", json={"direction": "left"}).status_code == 200
        assert queued == []                                          # rien n'est rédigé sans demande
        liked = c.get("/api/applications").json()
        assert [x["id"] for x in liked] == [a] and liked[0]["status"] == "none"
        assert c.post("/api/offers/undo").json()["offer_id"] == b
        assert c.get("/api/offers/next").json()["remaining"] == 1
        c.post("/api/offers/undo")                                   # annule le like : candidature supprimée
        assert c.get("/api/applications").json() == []
        assert c.post(f"/api/offers/{a}/swipe", json={"direction": "up"}).status_code == 400


def test_settings_profile_and_documents(monkeypatch):
    with client(monkeypatch) as c:
        s = c.put("/api/settings", json={"keywords": ["python"], "unknown": 1}).json()
        assert s["keywords"] == ["python"] and "unknown" not in s
        e = c.post("/api/profile/experiences", json={"title": "Dev"}).json()
        c.post("/api/profile/experiences", json={"title": "Lead"})
        c.put(f"/api/profile/experiences/{e['id']}", json={"company": "ACME"})
        items = c.get("/api/profile/experiences").json()
        assert [i["title"] for i in items] == ["Dev", "Lead"] and items[0]["company"] == "ACME"
        c.post("/api/profile/experiences/reorder", json=[items[1]["id"], items[0]["id"]])
        assert [i["title"] for i in c.get("/api/profile/experiences").json()] == ["Lead", "Dev"]

        buf = io.BytesIO()
        d = Document(); d.add_paragraph("Bonjour"); d.save(buf)
        r = c.post("/api/documents/letter", files={"file": ("lettre.docx", buf.getvalue())})
        assert r.status_code == 200 and r.json()["paragraphs"][0]["text"] == "Bonjour"
        assert c.post("/api/documents/cv", files={"file": ("cv.pdf", b"x")}).status_code == 400
        assert c.post("/api/documents/cv", files={"file": ("cv.docx", b"pas un docx")}).status_code == 400
        assert c.get("/").status_code == 200


def test_generation_only_on_demand(monkeypatch):
    queued = []
    monkeypatch.setattr(tailor, "_queue", type("Q", (), {"put": lambda self, x: queued.append(x)})())
    with client(monkeypatch) as c:
        a, b, other = add_offer("a"), add_offer("b"), add_offer("c")
        for oid in (a, b):
            c.post(f"/api/offers/{oid}/swipe", json={"direction": "right"})
        assert queued == []
        assert c.post("/api/applications/generate", json={"ids": [a, b, other]}).json()["queued"] == 2
        assert queued == [a, b]                                      # l'offre non retenue est ignorée
        assert c.post("/api/applications/generate", json={"ids": [a]}).json()["queued"] == 0   # déjà en attente
        assert c.post(f"/api/applications/{b}/cancel-generation").json()["cancelled"]
        status = {x["id"]: x["status"] for x in c.get("/api/applications").json()}
        assert status == {a: "pending", b: "none"}
    called = []
    monkeypatch.setattr(tailor, "_set", lambda *a, **k: called.append(a))
    tailor.process(b)                                                # annulée : Claude n'est pas appelé
    assert called == []
