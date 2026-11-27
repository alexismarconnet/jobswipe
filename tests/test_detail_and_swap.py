import io
import json

from docx import Document
from fastapi.testclient import TestClient

from app import db, docx_tools, profile, tailor


def docx_bytes(*paras):
    buf = io.BytesIO()
    d = Document()
    for t in paras:
        d.add_paragraph(t)
    d.save(buf)
    buf.seek(0)
    return buf


LETTER = ("Jean Dupont", "Objet : candidature", "Madame, Monsieur,", "Je vous prie d'agréer mes salutations.")
CV = ("JEAN DUPONT INGÉNIEUR IA", "Expériences professionnelles", "Formation", "Compétences", "Langues")


def test_guess_kind_by_name_and_content():
    assert profile.guess_kind("LM_Dupont_Entreprise.pdf", []) == "letter"
    assert profile.guess_kind("CV_Dupont.pdf", []) == "cv"
    paras = lambda t: [{"index": i, "text": x} for i, x in enumerate(t)]  # noqa: E731
    assert profile.guess_kind("document.pdf", paras(LETTER)) == "letter"
    assert profile.guess_kind("document.pdf", paras(CV)) == "cv"
    assert profile.guess_kind("document.pdf", paras(("Bonjour",))) == ""


def test_warning_and_swap():
    profile.save_document("cv", "LM_Dupont.docx", docx_bytes(*LETTER))
    profile.save_document("letter", "CV_Dupont.docx", docx_bytes(*CV))
    assert "lettre" in profile.document_info("cv")["warning"]
    assert "CV" in profile.document_info("letter")["warning"]
    profile.swap_documents()
    cv, letter = profile.document_info("cv"), profile.document_info("letter")
    assert cv["filename"] == "CV_Dupont.docx" and cv["paragraphs"][0]["text"] == "JEAN DUPONT INGÉNIEUR IA"
    assert letter["filename"] == "LM_Dupont.docx" and not cv["warning"] and not letter["warning"]


def test_application_detail_marks_changed_paragraphs(tmp_path, monkeypatch):
    from app import main, scheduler
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(tailor, "start_worker", lambda: None)
    profile.save_document("cv", "CV.docx", docx_bytes(*CV))
    out = tmp_path / "CV_out.docx"
    docx_tools.apply_edits(profile.doc_path("cv"), out, [{"index": 0, "text": "JEAN DUPONT — DATA ENGINEER"}])
    with db.get_conn() as conn:
        oid = conn.execute("INSERT INTO offers(fingerprint, source, source_id, title, description, collected_at, status) "
                           "VALUES('f', 'hellowork', '1', 'Data engineer', 'Desc complète', ?, 'liked')", (db.now(),)).lastrowid
        conn.execute("INSERT INTO applications(offer_id, status, notes, files, created_at, updated_at) VALUES(?, 'ready', 'n', ?, ?, ?)",
                     (oid, json.dumps({"cv": str(out)}), db.now(), db.now()))
    with TestClient(main.app) as c:
        d = c.get(f"/api/applications/{oid}").json()
        assert d["offer"]["description"] == "Desc complète"
        assert d["application"]["files"] == ["cv"] and "letter" not in d["documents"]
        changed = [p["text"] for p in d["documents"]["cv"] if p["changed"]]
        assert changed == ["JEAN DUPONT — DATA ENGINEER"]
        assert c.get("/api/applications/99999").status_code == 404
        assert c.post("/api/documents/swap").status_code == 200
