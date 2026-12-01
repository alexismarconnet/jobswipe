import json
import sqlite3
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app import claude_cli, config, db, tailor, tracking
from app.settings import get_settings, update_settings


def add_liked(fp="a", title="Data engineer", company="ACME"):
    with db.get_conn() as conn:
        oid = conn.execute("INSERT INTO offers(fingerprint, source, source_id, title, company, collected_at, status, swiped_at) "
                           "VALUES(?, 'hellowork', ?, ?, ?, ?, 'liked', ?)", (fp, fp, title, company, db.now(), db.now())).lastrowid
        conn.execute("INSERT INTO applications(offer_id, status, created_at, updated_at) VALUES(?, 'ready', ?, ?)",
                     (oid, db.now(), db.now()))
    return oid


def client(monkeypatch):
    from app import main, scheduler
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(tailor, "start_worker", lambda: None)
    return TestClient(main.app)


def test_migration_from_old_schema(tmp_path, monkeypatch):
    path = tmp_path / "old"
    path.mkdir()
    monkeypatch.setenv("JOBSWIPE_DATA", str(path))
    conn = sqlite3.connect(path / "jobs.db")   # base créée par l'ancienne version (sans colonnes de suivi)
    conn.executescript("""
        CREATE TABLE offers (id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT UNIQUE, source TEXT, source_id TEXT,
          other_sources TEXT DEFAULT '', title TEXT, company TEXT DEFAULT '', location TEXT DEFAULT '', contract TEXT DEFAULT '',
          salary TEXT DEFAULT '', description TEXT DEFAULT '', url TEXT DEFAULT '', published_at TEXT DEFAULT '',
          collected_at TEXT, status TEXT DEFAULT 'new', swiped_at TEXT);
        CREATE TABLE applications (offer_id INTEGER PRIMARY KEY, status TEXT DEFAULT 'pending', notes TEXT DEFAULT '',
          error TEXT DEFAULT '', output_dir TEXT DEFAULT '', files TEXT DEFAULT '{}', sent INTEGER DEFAULT 0,
          created_at TEXT, updated_at TEXT);
        INSERT INTO offers(fingerprint, source, source_id, title, collected_at, status) VALUES('f', 's', '1', 'T', '2026-11-01', 'liked');
        INSERT INTO applications(offer_id, status, sent, created_at, updated_at) VALUES(1, 'ready', 1, '2026-11-02T10:00:00', '2026-11-03T10:00:00');
    """)
    conn.commit()
    conn.close()
    db.init_db()
    with db.get_conn() as c:
        row = c.execute("SELECT stage, sent_at FROM applications WHERE offer_id = 1").fetchone()
    assert row["stage"] == "sent" and row["sent_at"] == "2026-11-03"


def test_stage_changes_are_logged():
    oid = add_liked()
    tracking.set_stage(oid, "sent", "2026-11-20")
    tracking.set_stage(oid, "rejected", note="mail de refus")
    t = tracking.tracking_detail(oid)
    assert t["stage"] == "rejected" and t["sent_at"] == "2026-11-20"
    texts = [e["text"] for e in t["events"]]
    assert texts[0] == "Étape : Refusée — mail de refus" and "Étape : Envoyée" in texts
    try:
        tracking.set_stage(oid, "nimporte")
    except ValueError:
        pass
    else:
        raise AssertionError


def test_remove_restore_purge(monkeypatch):
    with client(monkeypatch) as c:
        a, b = add_liked("a"), add_liked("b", company="Foo")
        folder = config.output_dir() / "2026-11-30_ACME_x_1"
        folder.mkdir(parents=True)
        (folder / "CV.docx").write_text("x")
        with db.get_conn() as conn:
            conn.execute("UPDATE applications SET output_dir = ? WHERE offer_id = ?", (str(folder), a))
        assert c.post("/api/applications/remove", json={"ids": [a, b]}).json()["removed"] == 2
        assert c.get("/api/applications").json() == []
        assert {x["id"] for x in c.get("/api/applications?trash=true").json()} == {a, b}
        c.post("/api/applications/restore", json={"ids": [b]})
        assert [x["id"] for x in c.get("/api/applications").json()] == [b]
        c.post("/api/applications/purge", json={"ids": [a, b]})   # b n'est pas dans la corbeille : ignorée
        assert not folder.exists()
        with db.get_conn() as conn:
            assert conn.execute("SELECT status FROM offers WHERE id = ?", (a,)).fetchone()[0] == "purged"
            assert conn.execute("SELECT status FROM offers WHERE id = ?", (b,)).fetchone()[0] == "liked"


def test_removed_offer_is_not_generated():
    oid = add_liked()
    with db.get_conn() as conn:
        conn.execute("UPDATE applications SET status = 'pending' WHERE offer_id = ?", (oid,))
    tracking.remove([oid])
    assert not tailor._still_wanted(oid)
    with db.get_conn() as conn:
        assert conn.execute("SELECT status FROM applications WHERE offer_id = ?", (oid,)).fetchone()[0] == "none"


def test_reminders():
    s = {**get_settings(), "followup_days": 10, "no_response_days": 30}
    now = datetime(2026, 12, 20)
    app = lambda sent, changed, stage="sent": {"stage": stage, "sent_at": sent, "stage_changed_at": changed}  # noqa: E731
    assert not tracking.reminder(app("2026-12-15", "2026-12-15T09:00:00"), s, now)["followup_due"]
    assert tracking.reminder(app("2026-12-05", "2026-12-05T09:00:00"), s, now)["followup_due"]
    r = tracking.reminder(app("2026-11-10", "2026-12-15T09:00:00", "followed_up"), s, now)
    assert r["suggest_no_response"] and not r["followup_due"]
    assert not tracking.reminder(app("2026-11-01", "2026-11-01T09:00:00", "interview"), s, now)["suggest_no_response"]


def test_interview_moves_stage_and_shows_in_agenda(monkeypatch):
    oid = add_liked()
    start = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT14:00")
    it = tracking.create_interview({"offer_id": oid, "start": start, "kind": "visio", "people": "Mme RH"})
    assert it["offer_company"] == "ACME"
    t = tracking.tracking_detail(oid)
    assert t["stage"] == "interview" and t["sent_at"]
    assert tracking.agenda_summary()["next"]["id"] == it["id"]
    past = tracking.create_interview({"title": "Appel découverte", "start": "2026-01-05T10:00"})
    assert [x["id"] for x in tracking.agenda_summary()["to_complete"]] == [past["id"]]
    tracking.update_interview(past["id"], {"outcome": "positive"})
    assert tracking.agenda_summary()["to_complete"] == []
    try:
        tracking.create_interview({"start": "pas une date"})
    except ValueError:
        pass
    else:
        raise AssertionError
    with client(monkeypatch) as c:
        month = c.get(f"/api/interviews?start={start[:7]}-01&end=2099-01-01").json()["items"]
        assert it["id"] in [x["id"] for x in month]


def test_stats_and_export():
    a, b, c_ = add_liked("a"), add_liked("b", company="Foo"), add_liked("c", company="Bar")
    today = datetime.now().date().isoformat()
    tracking.set_stage(a, "sent", today)
    tracking.set_stage(b, "sent", today)
    tracking.set_stage(b, "rejected")
    st = tracking.stats()
    assert st["total"] == 2 and st["this_week"] == 2 and st["response_rate"] == 50
    assert st["by_stage"]["rejected"] == 1 and st["avg_response_days"] == 0
    csv_text = tracking.export_csv()
    assert csv_text.startswith("﻿Date d'envoi;Entreprise")
    assert "ACME" in csv_text and "Foo" in csv_text and "Bar" not in csv_text   # c n'est pas envoyée


def test_claude_texts_are_saved(tmp_path):
    from test_docx_and_tailor import _fake_claude
    update_settings({"claude_command": _fake_claude(tmp_path, "Objet : Relance\nBonjour…")})
    oid = add_liked()
    tracking.set_stage(oid, "sent", "2026-11-01")
    assert tracking.draft_followup(oid).startswith("Objet : Relance")
    it = tracking.create_interview({"offer_id": oid, "start": "2026-12-10T10:00"})
    tracking.draft_prep(it["id"])
    tracking.draft_thanks(it["id"])
    with db.get_conn() as conn:
        row = conn.execute("SELECT prep_text, thanks_text FROM interviews WHERE id = ?", (it["id"],)).fetchone()
        assert row["prep_text"] and row["thanks_text"]
        assert conn.execute("SELECT followup_text FROM applications WHERE offer_id = ?", (oid,)).fetchone()[0]


def test_limit_error_is_readable_and_pauses_queue(tmp_path):
    from test_docx_and_tailor import _fake_claude
    err = claude_cli.describe_error(json.dumps({"terminal_reason": "api_error", "subtype": "error_during_execution"}))
    assert isinstance(err, claude_cli.ClaudeLimitError) and "30 minutes" in str(err)
    assert not isinstance(claude_cli.describe_error("Invalid model name"), claude_cli.ClaudeLimitError)
    # la CLI renvoie un résultat en erreur -> l'offre reste en attente et la file se met en pause
    script = tmp_path / "fail.py"
    script.write_text("import sys, json\nsys.stdin.read()\nprint(json.dumps({'is_error': True, 'terminal_reason': 'api_error', 'result': ''}))\n")
    import sys
    update_settings({"claude_command": f"{sys.executable} {script}"})
    from docx import Document
    d = Document(); d.add_paragraph("CV"); d.save(tmp_path / "cv.docx")
    from app import profile
    with open(tmp_path / "cv.docx", "rb") as f:
        profile.save_document("cv", "cv.docx", f)
    oid = add_liked()
    tailor.enqueue(oid)
    tailor.process(oid)
    with db.get_conn() as conn:
        row = conn.execute("SELECT status, error FROM applications WHERE offer_id = ?", (oid,)).fetchone()
    assert row["status"] == "pending" and "limite" in row["error"]
    assert tailor.paused_until() > 0
    tailor._pause_until = 0.0


def test_reject_and_restore_from_list(monkeypatch):
    oid = add_liked()
    tracking.set_stage(oid, "sent", "2026-10-01")
    with client(monkeypatch) as c:
        it = c.get("/api/tracking").json()["items"][0]
        assert it["followup_due"] or it["suggest_no_response"]
        assert c.post(f"/api/tracking/{oid}/stage", json={"stage": "rejected"}).status_code == 200
        data = c.get("/api/tracking").json()
        assert data["stats"]["by_stage"]["rejected"] == 1 and data["stats"]["total"] == 1
        assert not data["items"][0]["followup_due"] and not data["items"][0]["suggest_no_response"]
        assert c.post(f"/api/tracking/{oid}/stage", json={"stage": "sent"}).status_code == 200
        assert c.get("/api/tracking").json()["items"][0]["stage"] == "sent"
    assert [e["text"] for e in tracking.events(oid)][:2] == ["Étape : Envoyée", "Étape : Refusée"]
