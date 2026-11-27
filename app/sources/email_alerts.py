"""Alertes e-mail : lit une boîte (IMAP, en lecture seule) et extrait les offres avec Claude.

Couvre les sites qui ne se lisent pas automatiquement (LinkedIn, Indeed, APEC, Welcome to the
Jungle, Cadremploi…) : il suffit d'y créer des alertes qui arrivent dans cette boîte, ou d'y
rediriger les alertes reçues ailleurs.
"""
import email
import hashlib
import imaplib
import re
from datetime import datetime, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

import httpx
from bs4 import BeautifulSoup

from .. import claude_cli, db
from .base import JobSource, Offer, SearchContext, SourceError, html_to_text, normalize_contract

MAX_EMAILS_PER_RUN = 30
JOB_HINTS = re.compile(r"(?i)offre|emploi|job|alerte|alert|poste|recrut|candidat|mission|cdi|cdd|freelance|hiring|career|carri")

PROMPT = """Voici un e-mail reçu dans une boîte dédiée à la recherche d'emploi.
Expéditeur : {sender}
Objet : {subject}

Texte de l'e-mail (les liens sont notés [L<n>]) :
<email>
{body}
</email>

Liste des liens :
{links}

Extrais TOUTES les offres d'emploi présentes dans cet e-mail. Réponds UNIQUEMENT avec un JSON :
{{"site": "nom du site d'origine (LinkedIn, Indeed, APEC...)",
  "offers": [{{"title": "", "company": "", "location": "", "contract": "", "salary": "",
              "summary": "résumé ou extrait présent dans l'e-mail", "link": <n du lien vers l'offre ou null>}}]}}
Règles : n'invente rien, laisse "" si l'information est absente. Si l'e-mail ne contient aucune
offre (publicité, confirmation, newsletter sans offre...), réponds {{"site": "", "offers": []}}.
"""


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _body(msg: email.message.Message) -> tuple[str, list[str]]:
    """Texte lisible + liste des liens (numérotés dans le texte)."""
    html, text = None, None
    for part in msg.walk():
        ctype = part.get_content_type()
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        content = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if ctype == "text/html" and html is None:
            html = content
        elif ctype == "text/plain" and text is None:
            text = content
    links: list[str] = []
    if html:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["style", "script", "head"]):
            tag.decompose()
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href.startswith("http"):
                continue
            if href not in links:
                links.append(href)
            a.replace_with(f"{a.get_text(' ', strip=True)} [L{links.index(href)}]")
        body = html_to_text(str(soup))
    else:
        body = text or ""
        for url in re.findall(r"https?://\S+", body):
            if url not in links:
                links.append(url)
            body = body.replace(url, f"[L{links.index(url)}]")
    body = re.sub(r"[ \t\xa0‌͏]+", " ", body)
    body = re.sub(r"\s*\n\s*", "\n", body).strip()
    return body[:15000], links


class EmailAlerts(JobSource):
    name = "email"
    label = "Alertes e-mail"
    keyword_based = False        # une seule lecture de la boîte, pas une recherche par mot-clé
    filter_keywords = False      # les critères ont déjà été choisis lors de la création des alertes

    def is_configured(self, settings: dict) -> bool:
        return bool(settings.get("imap_user") and settings.get("imap_password") and settings.get("imap_host"))

    def search(self, keyword: str, settings: dict, ctx: SearchContext, client: httpx.Client) -> list[Offer]:
        try:
            box = imaplib.IMAP4_SSL(settings["imap_host"], timeout=60)
        except OSError as e:
            raise SourceError(f"Connexion au serveur mail impossible : {e}")
        try:
            try:
                box.login(settings["imap_user"], settings["imap_password"])
            except imaplib.IMAP4.error:
                raise SourceError("Connexion refusée par la boîte mail. Pour Gmail, utilise un « mot de passe "
                                  "d'application » (pas ton mot de passe habituel).")
            folder = settings.get("imap_folder") or "INBOX"
            status, _ = box.select(f'"{folder}"', readonly=True)   # lecture seule : rien n'est modifié
            if status != "OK":
                raise SourceError(f"Dossier « {folder} » introuvable dans la boîte mail.")
            since = (datetime.now() - timedelta(days=int(settings.get("email_days") or 7))).strftime("%d-%b-%Y")
            status, data = box.search(None, "SINCE", since)
            ids = data[0].split() if status == "OK" and data and data[0] else []
            return self._process(box, list(reversed(ids)), settings)
        finally:
            try:
                box.logout()
            except Exception:
                pass

    def _process(self, box, ids: list[bytes], settings: dict) -> list[Offer]:
        offers, handled, errors = [], 0, []
        for num in ids:
            if handled >= MAX_EMAILS_PER_RUN:
                break
            status, data = box.fetch(num, "(BODY.PEEK[])")
            if status != "OK" or not data or not isinstance(data[0], tuple):
                continue
            msg = email.message_from_bytes(data[0][1])
            msg_id = (msg.get("Message-ID") or "").strip() or hashlib.sha1(data[0][1][:4000]).hexdigest()
            if _already_seen(msg_id):
                continue
            subject, sender = _decode(msg.get("Subject")), _decode(msg.get("From"))
            if not JOB_HINTS.search(f"{subject} {sender}"):
                _mark_seen(msg_id, subject, 0)
                continue
            handled += 1
            try:
                found = extract_offers(msg, settings)
            except Exception as e:   # Claude indisponible : on réessaiera à la prochaine collecte
                errors.append(f"« {subject[:60]} » : {e}")
                continue
            offers += found
            _mark_seen(msg_id, subject, len(found))
        if errors and not offers:
            raise SourceError(" | ".join(errors)[:800])
        return offers


def extract_offers(msg: email.message.Message, settings: dict) -> list[Offer]:
    subject, sender = _decode(msg.get("Subject")), _decode(msg.get("From"))
    body, links = _body(msg)
    try:
        received = parsedate_to_datetime(msg.get("Date")).isoformat()
    except Exception:
        received = datetime.now().isoformat(timespec="seconds")
    prompt = PROMPT.format(sender=sender, subject=subject, body=body,
                           links="\n".join(f"[L{i}] {u[:300]}" for i, u in enumerate(links)) or "(aucun)")
    data = claude_cli.parse_json(claude_cli.run(prompt, settings, timeout=180))
    site = (data.get("site") or parseaddr(sender)[1].split("@")[-1]).strip()
    result = []
    for i, o in enumerate(data.get("offers") or []):
        if not isinstance(o, dict) or not (o.get("title") or "").strip():
            continue
        link = o.get("link")
        if isinstance(link, str):
            link = int(re.sub(r"\D", "", link) or -1)
        url = links[link] if isinstance(link, int) and 0 <= link < len(links) else ""
        summary = (o.get("summary") or "").strip()
        result.append(Offer(
            source="email",
            source_id=hashlib.sha1(f"{msg.get('Message-ID')}|{i}|{o['title']}".encode()).hexdigest()[:16],
            title=o["title"].strip(),
            company=(o.get("company") or "").strip(),
            location=(o.get("location") or "").strip(),
            contract=normalize_contract(o.get("contract") or ""),
            salary=(o.get("salary") or "").strip(),
            description=f"Offre reçue par alerte e-mail ({site}). Ouvre le lien pour la description complète."
                        + (f"\n\n{summary}" if summary else ""),
            url=url,
            published_at=received,
        ))
    return result


def _already_seen(msg_id: str) -> bool:
    with db.get_conn() as conn:
        return conn.execute("SELECT 1 FROM email_seen WHERE message_id = ?", (msg_id,)).fetchone() is not None


def _mark_seen(msg_id: str, subject: str, n: int) -> None:
    with db.get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO email_seen(message_id, subject, offers, processed_at) VALUES(?,?,?,?)",
                     (msg_id, subject[:300], n, db.now()))
