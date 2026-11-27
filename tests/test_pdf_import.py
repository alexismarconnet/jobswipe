import io

import pymupdf
from docx import Document
from fastapi.testclient import TestClient

from app import docx_tools, profile, tailor

HTML = """<h1>Jean Dupont</h1><p><b>Ingénieur logiciel Python</b> — Lyon</p>
<h2>Expérience</h2><p><b>Développeur backend</b>, ACME (2021 – aujourd'hui)</p>
<h2>Compétences</h2><p><b>Langages :</b> Python, SQL</p>"""


def make_pdf(html=HTML) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    if html:
        page.insert_htmlbox(pymupdf.Rect(50, 50, 545, 800), html)
    return doc.tobytes()


def test_pdf_upload_is_converted_to_editable_docx(tmp_path):
    info = profile.save_document("cv", "cv.pdf", io.BytesIO(make_pdf()))
    assert info["from_pdf"] and profile.original_pdf_path("cv").exists()
    texts = [p["text"] for p in info["paragraphs"]]
    # une ligne du PDF = un paragraphe éditable
    assert "Jean Dupont" in texts and "Expérience" in texts and "Langages : Python, SQL" in texts
    idx = next(p["index"] for p in info["paragraphs"] if p["text"].startswith("Langages"))
    out = tmp_path / "out.docx"
    docx_tools.apply_edits(profile.doc_path("cv"), out, [{"index": idx, "text": "Langages : Python, Spark, SQL"}])
    para = next(p for p in Document(out).paragraphs if p.text.startswith("Langages"))
    assert para.text == "Langages : Python, Spark, SQL"
    assert para.runs[0].bold                                   # libellé gras conservé
    # un .docx importé ensuite remplace le PDF
    buf = io.BytesIO(); d = Document(); d.add_paragraph("CV Word"); d.save(buf); buf.seek(0)
    assert not profile.save_document("cv", "cv.docx", buf)["from_pdf"]
    assert not profile.original_pdf_path("cv").exists()


def test_scanned_or_empty_pdf_is_rejected():
    try:
        profile.save_document("letter", "vide.pdf", io.BytesIO(make_pdf(html=None)))
    except ValueError as e:
        assert "Aucun texte" in str(e)
    else:
        raise AssertionError("ValueError attendue")
    assert not profile.doc_path("letter").exists()


def test_split_line_breaks_and_tabs(tmp_path):
    doc = Document()
    p = doc.add_paragraph()
    r = p.add_run("Titre"); r.bold = True
    r.add_break()
    p.add_run("Ligne 2\tsuite")
    doc.save(tmp_path / "a.docx")
    d = Document(tmp_path / "a.docx")
    assert docx_tools.split_line_breaks(d.paragraphs[0]._p) == 2
    assert [x.text for x in d.paragraphs] == ["Titre", "Ligne 2\tsuite"]
    assert d.paragraphs[0].runs[0].bold
    docx_tools.set_paragraph_text(d.paragraphs[1]._p, "A\tB")
    assert d.paragraphs[1].text == "A\tB"                      # vraie tabulation, pas un caractère


def test_api_accepts_pdf_and_serves_model(monkeypatch):
    from app import main, scheduler
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(tailor, "start_worker", lambda: None)
    with TestClient(main.app) as c:
        r = c.post("/api/documents/cv", files={"file": ("mon_cv.pdf", make_pdf())})
        assert r.status_code == 200 and r.json()["from_pdf"]
        m = c.get("/api/documents/cv/model.docx")
        assert m.status_code == 200 and m.content[:2] == b"PK"
        assert c.post("/api/documents/cv", files={"file": ("cv.odt", b"x")}).status_code == 400
