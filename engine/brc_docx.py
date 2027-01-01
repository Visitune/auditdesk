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
    items: list[str] = []
    for ddl in sdt.iter(q("dropDownList")):
        for item in ddl.findall(q("dropDownItem")):
            val = item.get(q("val")) or item.get(q("displayText")) or ""
            if val:
                items.append(val)
    return items


def inventory(docx_bytes: bytes) -> list[dict]:
    """Liste tous les content controls de word/document.xml, dans l'ordre."""
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as z:
        root = etree.fromstring(z.read("word/document.xml"))
    out: list[dict] = []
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
