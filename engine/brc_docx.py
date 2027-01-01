"""BRCGS F908 .docx : inventaire et edition tag-safe des content controls (w:sdt).

Principe (repris du skill brcgs-f908-report-generator du repo myskills) :
on modifie le texte des <w:t> EXISTANTS a l'interieur des <w:sdtContent>,
sans jamais creer ni detruire de <w:sdt>, sans toucher aux autres parties
du zip. Les entrees du zip sont re-ecrites a l'identique, seul
word/document.xml change.
"""
from __future__ import annotations

import io
import zipfile

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def q(tag: str) -> str:
    return f"{{{W}}}{tag}"


def _sdt_text(sdt) -> str:
    return "".join(t.text or "" for t in sdt.iter(q("t")))


def _dropdown_items(sdt) -> list[str]:
    """Choix d'une liste deroulante du template.

    OOXML reel du F908 : <w:dropDownList><w:listItem w:displayText="..."
    w:value="..."/></w:dropDownList> (displayText parfois different de
    value, ex. 'Unannounced - Voluntary' affiche pour la valeur
    'Unannounced'). On expose le texte affiche, qui est celui ecrit
    dans le document lorsque l'auditeur selectionne le choix.
    Les items d'attente ('Please select', 'Choose a module'...) sont retires.
    """
    items: list[str] = []
    pr = sdt.find(q("sdtPr"))
    if pr is None:
        return items
    for item in pr.iter(q("listItem")):
        val = item.get(q("displayText")) or item.get(q("value")) or ""
        if val and val not in ("Please select", "Choose a module", "Choose an item"):
            items.append(val)
    return items


def inventory(docx_bytes: bytes) -> list[dict]:
    """Liste tous les content controls de word/document.xml, dans l'ordre."""
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as z:
        root = etree.fromstring(z.read("word/document.xml"))
    out: list[dict] = []
    parents = {c: par for par in root.iter() for c in par}

    def _ancestor_table_title(el) -> str:
        cur = el
        while cur in parents:
            cur = parents[cur]
            if cur.tag == q("tbl"):
                rows = cur.findall(q("tr"))
                if rows:
                    tcs = rows[0].findall(q("tc"))
                    if tcs:
                        return "".join(t.text or "" for t in tcs[0].iter(q("t"))).strip()[:70]
                return ""
        return ""

    for idx, sdt in enumerate(root.iter(q("sdt"))):
        pr = sdt.find(q("sdtPr"))
        tag = alias = ""
        if pr is not None:
            t = pr.find(q("tag"))
            if t is not None:
                tag = t.get(q("val")) or ""
            a = pr.find(q("alias"))
            if a is not None:
                alias = a.get(q("val")) or ""
        out.append(
            {
                "index": idx,
                "tag": tag,
                "alias": alias or tag,
                "value": _sdt_text(sdt),
                "items": _dropdown_items(sdt),
                "tableau": _ancestor_table_title(sdt),
            }
        )
    return out


def _set_sdt_text(sdt, new_text: str) -> bool:
    content = sdt.find(q("sdtContent"))
    if content is None:
        return False
    tnodes = list(content.iter(q("t")))
    if tnodes:
        tnodes[0].text = new_text
        tnodes[0].set(XML_SPACE, "preserve")
        for extra in tnodes[1:]:
            extra.text = ""
        return True
    # Cellule sans aucun <w:t> : inserer un run dans le premier <w:p> existant.
    p = content.find(".//" + q("p"))
    if p is None:
        return False
    r = etree.SubElement(p, q("r"))
    t = etree.SubElement(r, q("t"))
    t.set(XML_SPACE, "preserve")
    t.text = new_text
    return True


def apply_edits(docx_bytes: bytes, edits: dict[int, str]) -> bytes:
    """Reecrit le docx en appliquant {index_sdt: nouveau_texte}. Tag-safe."""
    zin = zipfile.ZipFile(io.BytesIO(docx_bytes))
    root = etree.fromstring(zin.read("word/document.xml"))
    sdts = list(root.iter(q("sdt")))
    for idx, new_text in (edits or {}).items():
        i = int(idx)
        if 0 <= i < len(sdts):
            _set_sdt_text(sdts[i], str(new_text))
    new_xml = etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = new_xml if item.filename == "word/document.xml" else zin.read(item.filename)
            zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
            zi.compress_type = item.compress_type
            zi.external_attr = item.external_attr
            zout.writestr(zi, data)
    zin.close()
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Blocs narratifs de la Section 3 du F908
# ---------------------------------------------------------------------------
import re as _re

_TITLE_RE = _re.compile(r"^(\d+(?:\.\d+)*)\.?\s+\S")
_CHAPTER_RE = _re.compile(r"^([1-9])\.\s+\S")


def _cell_text(cell) -> str:
    paras = []
    for par in cell.iter(q("p")):
        t = "".join(x.text or "" for x in par.iter(q("t")))
        paras.append(t)
    return "\n\n".join(paras).strip()


def _deep_cells(tr):
    """Cellules d'une ligne, y compris enveloppees dans un <w:sdt> de ligne
    (motif frequent du F908, cf. docx_safe.cells_deep du skill generateur)."""
    out = []
    for ch in tr:
        if ch.tag == q("tc"):
            out.append(ch)
        elif ch.tag == q("sdt"):
            content = ch.find(q("sdtContent"))
            if content is not None:
                out.extend(content.findall(q("tc")))
    return out


def _chapter_tables(root):
    """Tables de chapitres de la Section 3 : premiere ligne = titre de
    chapitre (ex. '4. Site standards'), lignes a une cellule ensuite."""
    out = []
    for ti, tbl in enumerate(root.iter(q("tbl"))):
        rows = tbl.findall(q("tr"))
        if len(rows) < 2:
            continue
        first_cells = _deep_cells(rows[0]) if rows else []
        if not first_cells:
            continue
        m = _CHAPTER_RE.match(_cell_text(first_cells[0]))
        if m:
            out.append((ti, int(m.group(1)), _cell_text(first_cells[0])))
    return out


def parse_narratives(docx_bytes: bytes) -> list[dict]:
    """Blocs narratifs : titre de sous-section + paragraphe de description.

    Dans le F908, chaque chapitre est un tableau alternant lignes-titres
    ('3.5.1 Management of suppliers...') et lignes de narration. Les
    chapitres 1 et 2 ont un seul bloc narratif pour tout le chapitre.
    """
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as z:
        root = etree.fromstring(z.read("word/document.xml"))
    tables = list(root.iter(q("tbl")))
    blocks: list[dict] = []
    for ti, chapter, chap_title in _chapter_tables(root):
        rows = tables[ti].findall(q("tr"))
        cells_text = []
        for r in rows:
            tcs = _deep_cells(r)
            cells_text.append(_cell_text(tcs[0]) if tcs else "")
        found_title = False
        for ri, text in enumerate(cells_text):
            if ri == 0:
                continue
            m = _TITLE_RE.match(text)
            if not m:
                continue
            found_title = True
            narr_text = ""
            has_narr = False
            if ri + 1 < len(cells_text) and not _TITLE_RE.match(cells_text[ri + 1]):
                narr_text = cells_text[ri + 1]
                has_narr = True
            blocks.append({
                "id": f"t{ti}r{ri}",
                "chapter": chapter,
                "titleNo": m.group(1),
                "title": text,
                "text": narr_text,
                "hasNarrativeRow": has_narr,
            })
        if not found_title and len(cells_text) > 1:
            blocks.append({
                "id": f"t{ti}r0",
                "chapter": chapter,
                "titleNo": str(chapter),
                "title": chap_title,
                "text": cells_text[1],
                "hasNarrativeRow": True,
            })
    return blocks


def _set_cell_text(cell, new_text: str) -> bool:
    """Ecrit le texte dans la premiere paragraphe de la cellule, en
    preservant la mise en forme du premier run (autres paragraphes retires,
    sauts de ligne via <w:br/>). Ne touche pas aux autres cellules."""
    parent_map = {c: p for p in cell.iter() for c in p}
    paras = [ch for ch in cell.iter() if ch.tag == q("p")]
    if not paras:
        return False
    first = paras[0]
    for extra in paras[1:]:
        par = parent_map.get(extra)
        if par is not None:
            par.remove(extra)
    runs = [ch for ch in first if ch.tag == q("r")]
    if not runs:
        r = etree.SubElement(first, q("r"))
        t = etree.SubElement(r, q("t"))
        t.set(XML_SPACE, "preserve")
        runs = [r]
    keep = runs[0]
    for extra in runs[1:]:
        first.remove(extra)
    # retirer les <w:t>/<w:br> existants du run conserve, copier sa rPr
    rpr = keep.find(q("rPr"))
    for ch in list(keep):
        if ch.tag in (q("t"), q("br")):
            keep.remove(ch)
    lines = str(new_text).split("\n")
    for i, line in enumerate(lines):
        if i > 0:
            etree.SubElement(keep, q("br"))
        t = etree.SubElement(keep, q("t"))
        t.set(XML_SPACE, "preserve")
        t.text = line
    return True


def apply_narrative_edits(docx_bytes: bytes, edits: dict) -> bytes:
    """Applique {block_id: texte} aux paragraphes narratifs vises."""
    zin = zipfile.ZipFile(io.BytesIO(docx_bytes))
    root = etree.fromstring(zin.read("word/document.xml"))
    tables = list(root.iter(q("tbl")))
    blocks = {(b["id"]): b for b in parse_narratives(docx_bytes)}
    for block_id, new_text in (edits or {}).items():
        b = blocks.get(str(block_id))
        if not b or not b["hasNarrativeRow"]:
            continue
        m = _re.match(r"t(\d+)r(\d+)$", str(block_id))
        if not m:
            continue
        ti, ri = int(m.group(1)), int(m.group(2))
        rows = tables[ti].findall(q("tr"))
        if ri + 1 >= len(rows):
            continue
        tcs = _deep_cells(rows[ri + 1])
        if tcs:
            _set_cell_text(tcs[0], str(new_text))
    new_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = new_xml if item.filename == "word/document.xml" else zin.read(item.filename)
            zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
            zi.compress_type = item.compress_type
            zi.external_attr = item.external_attr
            zout.writestr(zi, data)
    zin.close()
    return buf.getvalue()
