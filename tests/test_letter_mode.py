import json
import stat
import sys

from docx import Document

from app import db, profile, tailor
from app.settings import update_settings

LETTER = [
    "Jean Dupont",
    "Le 6 novembre 2026,",
    "Objet : Candidature au poste d'Ingénieur R&D chez Ancienne Entreprise",
    "Madame, Monsieur,",
    "Diplômé d'une école d'ingénieurs en intelligence artificielle, je vous adresse ma candidature avec enthousiasme.",
    "Mon parcours en vision par ordinateur et en optimisation de modèles m'a permis de livrer des projets concrets.",
    "Je me tiens à votre disposition pour un entretien.",
    "Je vous prie d'agréer, Madame, Monsieur, l'expression de mes salutations distinguées.",
]


def pars():
    return [{"index": i, "text": t} for i, t in enumerate(LETTER)]


def test_prompt_contains_rules_of_chosen_mode():
    offer = {"title": "Data engineer", "company": "ACME", "location": "", "contract": "", "salary": "", "description": "d"}
    assert "NIVEAU MINIMUM" in tailor.build_prompt(offer, [], pars(), "minimal")
    p = tailor.build_prompt(offer, [], pars(), "targeted")
    assert "RETOUCHES CIBLÉES" in p and "réécris-la entièrement" not in p
    assert "RÉÉCRITURE LIBRE" in tailor.build_prompt(offer, [], pars(), "free")


def test_validate_caps_letter_inserts():
    data = {"letter": [{"index": 3, "text": "Madame, Monsieur,", "insert_after": ["a", "b"]},
                       {"index": 5, "insert_after": ["c"]}]}
    minimal = tailor.validate(data, [], pars(), "minimal")["letter"]
    assert all("insert_after" not in e for e in minimal)
    targeted = tailor.validate(data, [], pars(), "targeted")["letter"]
    assert sum(len(e.get("insert_after", [])) for e in targeted) == 1
    assert sum(len(e.get("insert_after", [])) for e in tailor.validate(data, [], pars(), "free")["letter"]) == 3


def test_kept_ratio():
    assert tailor.letter_kept_ratio(pars(), []) == 1.0
    small = [{"index": 1, "text": "Le 27 novembre 2026,"},
             {"index": 2, "text": "Objet : Candidature au poste de Data engineer chez ACME"}]
    assert tailor.letter_kept_ratio(pars(), small) > 0.85
    rewrite = [{"index": p["index"], "text": "Texte totalement différent sur un autre sujet."} for p in pars()]
    assert tailor.letter_kept_ratio(pars(), rewrite) < 0.4


def _scripted_claude(tmp_path, answers):
    """Faux `claude` qui renvoie les réponses dans l'ordre (une par appel) et compte les appels."""
    (tmp_path / "answers.json").write_text(json.dumps(answers))
    script = tmp_path / "claude_seq.py"
    script.write_text(
        "import sys, json, pathlib\nsys.stdin.read()\n"
        f"d = pathlib.Path({str(tmp_path)!r})\n"
        "n = int((d / 'count').read_text()) if (d / 'count').exists() else 0\n"
        "(d / 'count').write_text(str(n + 1))\n"
        "answers = json.loads((d / 'answers.json').read_text())\n"
        "print(json.dumps({'is_error': False, 'result': answers[min(n, len(answers) - 1)]}))\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return f"{sys.executable} {script}"


def _setup(tmp_path, answers, mode="targeted"):
    doc = Document()
    for t in LETTER:
        doc.add_paragraph(t)
    doc.save(tmp_path / "lettre.docx")
    with open(tmp_path / "lettre.docx", "rb") as f:
        profile.save_document("letter", "lettre.docx", f)
    update_settings({"claude_command": _scripted_claude(tmp_path, answers), "letter_mode": mode})
    with db.get_conn() as conn:
        oid = conn.execute("INSERT INTO offers(fingerprint, source, source_id, title, company, collected_at, status) "
                           "VALUES('f', 's', '1', 'Data engineer', 'ACME', ?, 'liked')", (db.now(),)).lastrowid
    tailor.enqueue(oid)
    tailor.process(oid)
    with db.get_conn() as conn:
        return dict(conn.execute("SELECT * FROM applications WHERE offer_id = ?", (oid,)).fetchone())


SMALL = json.dumps({"cv": [], "letter": [{"index": 1, "text": "Le 27 novembre 2026,"},
                                         {"index": 2, "text": "Objet : Candidature au poste de Data engineer chez ACME"}],
                    "notes": "ok"})
REWRITE = json.dumps({"cv": [], "letter": [{"index": i, "text": "Une toute nouvelle lettre sans rapport avec l'originale."}
                                           for i in range(len(LETTER))], "notes": "ok"})


def test_light_edit_passes_first_time(tmp_path):
    row = _setup(tmp_path, [SMALL])
    assert row["status"] == "ready" and row["notes"] == "ok"
    assert (tmp_path / "count").read_text() == "1"
    texts = [p.text for p in Document(json.loads(row["files"])["letter"]).paragraphs]
    assert "Objet : Candidature au poste de Data engineer chez ACME" in texts and LETTER[4] in texts


def test_full_rewrite_is_retried_then_accepted_if_fixed(tmp_path):
    row = _setup(tmp_path, [REWRITE, SMALL])
    assert (tmp_path / "count").read_text() == "2"
    assert row["status"] == "ready" and not row["notes"].startswith("⚠")


def test_full_rewrite_twice_is_flagged(tmp_path):
    row = _setup(tmp_path, [REWRITE, REWRITE])
    assert row["status"] == "ready" and row["notes"].startswith("⚠ Lettre plus modifiée")


def test_free_mode_has_no_guard(tmp_path):
    row = _setup(tmp_path, [REWRITE], mode="free")
    assert (tmp_path / "count").read_text() == "1" and not row["notes"].startswith("⚠")
