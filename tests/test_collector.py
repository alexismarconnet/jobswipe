from datetime import datetime

from app import collector, db
from app.settings import get_settings, update_settings
from app.sources.base import JobSource, Offer, SearchContext


def offer(**kw):
    base = dict(source="s1", source_id="1", title="Développeur Python H/F", company="ACME",
                description="Python, SQL", published_at="2026-11-26")
    base.update(kw)
    return Offer(**base)


def test_fingerprint_ignores_gender_and_case():
    a = offer(title="Développeur Python (H/F)", company="ACME SAS")
    b = offer(title="developpeur python - F/H", company="acme sas", source="s2", source_id="9")
    assert collector.fingerprint(a) == collector.fingerprint(b)
    assert collector.fingerprint(offer(company="")) != collector.fingerprint(offer(company="", source_id="2"))


def test_keep_offer_filters():
    s = {**get_settings(), "keywords": ["python"], "excluded": ["stage"], "contracts": ["CDI"], "max_age_days": 7}
    now = datetime(2026, 11, 27)
    assert collector.keep_offer(offer(contract="CDI"), s, now)
    assert not collector.keep_offer(offer(title="Stage développeur python"), s, now)
    assert not collector.keep_offer(offer(contract="CDD"), s, now)
    assert collector.keep_offer(offer(contract=""), s, now)               # contrat inconnu : gardée
    assert not collector.keep_offer(offer(published_at="2026-10-01"), s, now)
    # « java » ne doit pas correspondre à « javascript »
    assert not collector.keep_offer(offer(title="Dev", description="javascript"), {**s, "keywords": ["java"]}, now)


class FakeSource(JobSource):
    name = "fake"
    needs_details = True

    def __init__(self, offers):
        self.offers, self.detailed = offers, []

    def search(self, keyword, settings, ctx, client):
        return list(self.offers)

    def fetch_details(self, o, client):
        self.detailed.append(o.source_id)
        o.description = "Poste Python" if o.source_id == "1" else "Tenue de la comptabilité"
        return o


def test_process_source_dedups_and_stores():
    update_settings({"keywords": ["python"], "max_age_days": 3650})
    s = get_settings()
    today = datetime.now().date().isoformat()
    src = FakeSource([
        offer(source="fake", source_id="1", description="", published_at=today),
        offer(source="fake", source_id="2", title="Développeur Python (F/H)", published_at=today),  # doublon
        offer(source="fake", source_id="3", title="Comptable", company="X", description="", published_at=today),
    ])
    stats = collector.process_source(src, s, SearchContext(), client=None)
    assert stats["fetched"] == 3 and stats["new"] == 1   # "Comptable" filtré après détails
    assert src.detailed == ["1", "3"]
    # 2e passage : déjà en base, rien de nouveau, pas de détail re-téléchargé pour l'offre connue
    src2 = FakeSource([offer(source="other", source_id="9")])
    src2.name = "other"
    stats2 = collector.process_source(src2, s, SearchContext(), client=None)
    assert stats2["new"] == 0 and src2.detailed == []
    with db.get_conn() as conn:
        row = conn.execute("SELECT source, other_sources FROM offers").fetchone()
    assert row["source"] == "fake" and row["other_sources"] == "other"


def test_run_collection_without_keywords_records_error():
    res = collector.run_collection("test")
    assert res["status"] == "error"
    with db.get_conn() as conn:
        assert "mot-clé" in conn.execute("SELECT message FROM runs").fetchone()["message"]


def test_catch_up_logic():
    from app import scheduler
    assert scheduler.needs_catch_up()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO runs(trigger, started_at, finished_at) VALUES('t', ?, ?)", (db.now(), db.now()))
    assert not scheduler.needs_catch_up()
