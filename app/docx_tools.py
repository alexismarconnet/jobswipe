"""Lecture et réécriture de paragraphes .docx en conservant la mise en page.

Tous les paragraphes du corps sont indexés, y compris ceux des tableaux et des zones de
texte (fréquents dans les modèles de CV). Les copies « Fallback » (compatibilité ancienne
version de Word) des zones de texte sont mises à jour en même temps que l'original.
"""
import copy
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
FALLBACK = f"{{{MC_NS}}}Fallback"
CHOICE = f"{{{MC_NS}}}Choice"
ALTERNATE = f"{{{MC_NS}}}AlternateContent"
W_P, W_R, W_T = qn("w:p"), qn("w:r"), qn("w:t")
TEXT_TAGS = {W_T, qn("w:tab"), qn("w:br"), qn("w:cr")}


def _ancestor(el, tag):
    p = el.getparent()
    while p is not None:
        if p.tag == tag:
            return p
        p = p.getparent()
    return None


def _all_paragraphs(doc) -> list:
    """Paragraphes « principaux » dans l'ordre du document (hors copies Fallback)."""
    return [p for p in doc.element.body.iter(W_P) if _ancestor(p, FALLBACK) is None]


def paragraph_text(p_el) -> str:
    return Paragraph(p_el, None).text


def read_paragraphs(path: str | Path) -> list[dict]:
    """Liste [{index, text}] des paragraphes non vides."""
    doc = Document(str(path))
    out = []
    for i, p in enumerate(_all_paragraphs(doc)):
        text = paragraph_text(p).strip()
        if text:
            out.append({"index": i, "text": text})
    return out


def plain_text(path: str | Path) -> str:
    return "\n".join(p["text"] for p in read_paragraphs(path))


def _text_runs(p_el) -> list:
    return [r for r in p_el.iter(W_R) if any(c.tag == W_T for c in r)]


def set_paragraph_text(p_el, new_text: str) -> None:
    """Remplace le texte d'un paragraphe.

    Les premiers runs dont le texte est un préfixe exact du nouveau texte sont conservés tels
    quels (ex. un libellé en gras « Compétences : »), le reste va dans le run suivant, dont la
    mise en forme est gardée ; les runs restants sont vidés.
    """
    new_text = " ".join(new_text.split("\n")).strip()
    runs = _text_runs(p_el)
    if not runs:
        r = p_el.makeelement(W_R, {})
        p_el.append(r)
        runs = [r]
    remaining, i = new_text, 0
    while i < len(runs) - 1:
        rt = "".join((t.text or "") if t.tag == W_T else "\t" for t in runs[i] if t.tag in (W_T, qn("w:tab")))
        if rt and remaining.startswith(rt):
            remaining = remaining[len(rt):]
            i += 1
        else:
            break
    target = runs[i]
    for child in list(target):
        if child.tag in TEXT_TAGS:
            target.remove(child)
    for k, chunk in enumerate(remaining.split("\t")):  # les tabulations restent de vraies tabulations
        if k:
            target.append(target.makeelement(qn("w:tab"), {}))
        t = target.makeelement(W_T, {})
        t.text = chunk
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        target.append(t)
    for r in runs[i + 1:]:
        for child in list(r):
            if child.tag in TEXT_TAGS:
                r.remove(child)


def _fallback_twin(p_el):
    """Paragraphe correspondant dans la branche Fallback d'une zone de texte, s'il existe."""
    choice = _ancestor(p_el, CHOICE)
    if choice is None:
        return None
    alt = choice.getparent()
    fallback = next((c for c in alt if c.tag == FALLBACK), None)
    if fallback is None:
        return None
    own = list(choice.iter(W_P))
    twin = list(fallback.iter(W_P))
    idx = own.index(p_el)
    return twin[idx] if idx < len(twin) else None


def apply_edits(src: str | Path, dst: str | Path, edits: list[dict]) -> int:
    """Applique [{index, text, insert_after?: [str]}] et enregistre dans dst.

    text == "" supprime le paragraphe. insert_after ajoute de nouveaux paragraphes avec la
    même mise en forme juste après. Renvoie le nombre de modifications appliquées.
    """
    doc = Document(str(src))
    paragraphs = _all_paragraphs(doc)
    applied = 0
    for edit in edits:
        idx = edit.get("index")
        if not isinstance(idx, int) or not 0 <= idx < len(paragraphs):
            continue
        p = paragraphs[idx]
        twin = _fallback_twin(p)
        template = copy.deepcopy(p)
        if "text" in edit and edit["text"] is not None:
            text = str(edit["text"])
            for el in [e for e in (p, twin) if e is not None]:
                parent = el.getparent()
                only_in_cell = parent.tag == qn("w:tc") and len(parent.findall(W_P)) == 1
                if text.strip() == "" and not only_in_cell:  # une cellule doit garder un paragraphe
                    parent.remove(el)
                else:
                    set_paragraph_text(el, text)
            applied += 1
        anchor = p if p.getparent() is not None else None
        for extra in edit.get("insert_after") or []:
            if anchor is None:
                break
            new_p = copy.deepcopy(template)
            set_paragraph_text(new_p, str(extra))
            anchor.addnext(new_p)
            anchor = new_p
            applied += 1
    doc.save(str(dst))
    return applied


# --- Import PDF -------------------------------------------------------------

W_BR, W_RPR, W_PPR, W_SPACING = qn("w:br"), qn("w:rPr"), qn("w:pPr"), qn("w:spacing")
VISUAL_TAGS = {qn("w:drawing"), qn("w:pict"), qn("w:object")}


def _is_line_break(el) -> bool:
    return el.tag == W_BR and el.get(qn("w:type")) in (None, "textWrapping")


def _has_content(elements) -> bool:
    for el in elements:
        for sub in el.iter():
            if (sub.tag == W_T and (sub.text or "").strip()) or sub.tag in VISUAL_TAGS:
                return True
    return False


def _set_spacing(p_el, before: bool, after: bool) -> None:
    ppr = p_el.find(W_PPR)
    if ppr is None:
        return
    sp = ppr.find(W_SPACING)
    if sp is None:
        return
    if not before:
        sp.set(qn("w:before"), "0")
    if not after:
        sp.set(qn("w:after"), "0")


def split_line_breaks(p_el) -> int:
    """Découpe un paragraphe contenant des sauts de ligne en plusieurs paragraphes.

    pdf2docx regroupe souvent plusieurs lignes (titre, poste, puces…) dans un seul paragraphe
    séparé par des <w:br/> ; découpées, chaque ligne garde ses propres runs et sa mise en forme.
    """
    if not any(_is_line_break(b) for b in p_el.iter(W_BR)):
        return 0
    ppr = p_el.find(W_PPR)
    segments: list[list] = [[]]
    for child in list(p_el):
        if child.tag == W_PPR:
            continue
        if child.tag == W_R and any(_is_line_break(c) for c in child):
            rpr = child.find(W_RPR)

            def new_run():
                r = child.makeelement(W_R, {})
                if rpr is not None:
                    r.append(copy.deepcopy(rpr))
                return r

            cur = new_run()
            for c in list(child):
                if c.tag == W_RPR:
                    continue
                if _is_line_break(c):
                    segments[-1].append(cur)
                    segments.append([])
                    cur = new_run()
                else:
                    cur.append(c)
            segments[-1].append(cur)
        else:
            segments[-1].append(child)
    segments = [s for s in segments if _has_content(s)]
    if len(segments) <= 1:
        return 0
    anchor = p_el
    for i, seg in enumerate(segments):
        new_p = p_el.makeelement(W_P, {})
        if ppr is not None:
            new_p.append(copy.deepcopy(ppr))
        for el in seg:
            if el.tag == W_R and all(c.tag == W_RPR for c in el):  # run vide laissé par le découpage
                continue
            new_p.append(el)
        _set_spacing(new_p, before=i == 0, after=i == len(segments) - 1)
        anchor.addnext(new_p)
        anchor = new_p
    p_el.getparent().remove(p_el)
    return len(segments)


def pdf_to_docx(src_pdf: str | Path, dst_docx: str | Path) -> None:
    """Convertit un PDF en .docx modifiable (mise en page approchée) puis découpe les lignes."""
    import logging

    from pdf2docx import Converter

    root_level = logging.getLogger().level  # pdf2docx écrit beaucoup sur le logger racine
    logging.getLogger().setLevel(logging.WARNING)
    try:
        conv = Converter(str(src_pdf))
        try:
            conv.convert(str(dst_docx))
        finally:
            conv.close()
    finally:
        logging.getLogger().setLevel(root_level)
    doc = Document(str(dst_docx))
    for p in list(doc.element.body.iter(W_P)):
        if p.getparent() is not None:
            split_line_breaks(p)
    doc.save(str(dst_docx))
