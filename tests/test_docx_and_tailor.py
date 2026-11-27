import json
import stat
import sys

from docx import Document
from docx.shared import Pt

from app import db, docx_tools, profile, tailor
from app.settings import update_settings


def make_cv(path):
    doc = Document()
    doc.add_heading("Jean Dupont", 0)
    doc.add_paragraph("Développeur backend")
    p = doc.add_paragraph()
    r = p.add_run("Compétences : ")
    r.bold = True
    p.add_run("Python, SQL")
    doc.add_paragraph("Mission A", style="List Bullet")
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).paragraphs[0].add_run("Dans un tableau").font.size = Pt(9)
    doc.save(path)


def test_read_paragraphs_includes_tables(tmp_path):
    make_cv(tmp_path / "cv.docx")
    texts = [p["text"] for p in docx_tools.read_paragraphs(tmp_path / "cv.docx")]
    assert texts == ["Jean Dupont", "Développeur backend", "Compétences : Python, SQL", "Mission A", "Dans un tableau"]


def test_apply_edits_keeps_formatting(tmp_path):
    src, dst = tmp_path / "cv.docx", tmp_path / "out.docx"
    make_cv(src)
    idx = {p["text"]: p["index"] for p in docx_tools.read_paragraphs(src)}
    n = docx_tools.apply_edits(src, dst, [
        {"index": idx["Développeur backend"], "text": "Ingénieur data"},
        {"index": idx["Compétences : Python, SQL"], "text": "Compétences : Python, Spark, SQL"},
        {"index": idx["Mission A"], "text": "Mission A reformulée", "insert_after": ["Mission B"]},
        {"index": idx["Dans un tableau"], "text": ""},   # seul paragraphe de la cellule : vidé, pas supprimé
        {"index": 999, "text": "ignoré"},
    ])
    assert n == 5
    doc = Document(dst)
    paras = [p for p in doc.paragraphs]
    texts = [p.text for p in paras]
    assert "Ingénieur data" in texts and "Mission B" in texts
    comp = next(p for p in paras if p.text.startswith("Compétences"))
    assert comp.runs[0].bold and comp.runs[0].text == "Compétences : "     # libellé gras conservé
    assert comp.text == "Compétences : Python, Spark, SQL"
    bullets = [p for p in paras if p.text.startswith("Mission")]
    assert [p.style.name for p in bullets] == ["List Bullet", "List Bullet"]
    assert doc.tables[0].cell(0, 0).text == ""


def test_validate_filters_unknown_indices():
    cv = [{"index": 1, "text": "a"}]
    out = tailor.validate({"cv": [{"index": 1, "text": "b"}, {"index": 7, "text": "x"}, "junk"],
                           "letter": [{"index": 1, "text": "y"}], "notes": ["un", "deux"]}, cv, [])
    assert out["cv"] == [{"index": 1, "text": "b"}]
    assert out["letter"] == []
    assert out["notes"] == "• un\n• deux"


def _fake_claude(tmp_path, payload):
    """Faux exécutable `claude` qui renvoie toujours la même réponse JSON."""
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "import sys, json\nsys.stdin.read()\n"
        f"print(json.dumps({{'type': 'result', 'is_error': False, 'result': {payload!r}}}))\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return f"{sys.executable} {script}"


def test_full_tailoring_flow(tmp_path, data_dir):
    make_cv(tmp_path / "cv.docx")
    with open(tmp_path / "cv.docx", "rb") as f:
        profile.save_document("cv", "mon_cv.docx", f)
    profile.create_item("experiences", {"title": "Dev", "company": "Foo", "missions": "APIs"})
    answer = "Voici :\n```json\n" + json.dumps({"cv": [{"index": 1, "text": "Data engineer Python"}], "letter": [],
                                               "notes": "Bon profil"}) + "\n```"
    update_settings({"claude_command": _fake_claude(tmp_path, answer)})
    with db.get_conn() as conn:
        oid = conn.execute("INSERT INTO offers(fingerprint, source, source_id, title, company, collected_at, status) "
                           "VALUES('f', 's', '1', 'Data engineer', 'ACME', ?, 'liked')", (db.now(),)).lastrowid
    tailor.enqueue(oid)
    tailor.process(oid)
    with db.get_conn() as conn:
        app_row = dict(conn.execute("SELECT * FROM applications WHERE offer_id = ?", (oid,)).fetchone())
    assert app_row["status"] == "ready", app_row["error"]
    files = json.loads(app_row["files"])
    assert "Data engineer Python" in [p.text for p in Document(files["cv"]).paragraphs]
    assert app_row["notes"] == "Bon profil"
    prompt = tailor.build_prompt({"title": "T", "company": "C", "location": "", "contract": "", "salary": "",
                                  "description": "D"}, [{"index": 1, "text": "x"}], [])
    assert "Poste : Dev" in prompt and "[1] x" in prompt


def test_missing_claude_gives_install_hint(tmp_path):
    update_settings({"claude_command": "commande-inexistante-xyz"})
    from app import claude_cli
    from app.settings import get_settings
    try:
        claude_cli.run("hi", get_settings())
    except claude_cli.ClaudeError as e:
        assert "npm install" in str(e)
    else:
        raise AssertionError("ClaudeError attendue")
