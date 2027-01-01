#!/usr/bin/env python3
"""AuditDesk — prototype local (mono-utilisateur, Linux).

Moteur de fichiers au service d'une interface HTML : import/edition/export
de rapports IFS Food v8 (.ifs auditXpress, hashes regeneres) et BRCGS F908
(.docx, content controls preserves). Aucun appel LLM dans ce prototype :
la couche IA est prevue (cles API Gemini/Groq saisies cote utilisateur,
jamais dans le code) mais inactive par defaut.

Lancement :  python3 app.py            -> http://127.0.0.1:8765
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "engine"))

import ifs_rehash          # noqa: E402
from ifs_edit import IFSReport, SCORE_SCALE  # noqa: E402
import brc_docx            # noqa: E402
import ifs_scaffold        # noqa: E402

EXPORTS = ROOT / "exports"
EXPORTS.mkdir(exist_ok=True)
SESSIONS_DIR = ROOT / "sessions"
SESSIONS_DIR.mkdir(exist_ok=True)
STATIC = ROOT / "static"
SESSIONS: dict[str, dict] = {}

# Questions IFS exposees en formulaire structure (cles publiques du format
# .ifs, decrites dans le skill ifs-report-editor du repo myskills).
IFS_IDENTITY_FIELDS = [
    ("companyName", "Raison sociale"),
    ("companyCoid", "n° COID"),
    ("companyStreetNo", "Adresse"),
    ("companyZip", "Code postal"),
    ("companyCity", "Ville"),
    ("companyCountry", "Pays", "list"),
    ("companyTelephone", "Téléphone"),
    ("companyEmail", "Email"),
    ("companyWebpage", "Site web"),
    ("certificationBodyName", "Organisme de certification"),
    ("auditAnnouncedOption", "Programme d'audit", "choice:announced,unannounced"),
    ("auditStartDate", "Date de début d'audit", "date"),
    ("auditEndDate", "Dernier jour d'audit", "date"),
    ("executionMode", "Mode d'exécution", "choice:on-site,remote,split"),
    ("numberOfEmployees", "Nombre d'employés"),
    ("productionAreaSize", "Surface de production (m²)"),
    ("scopeAuditScopeDescription", "Scope d'audit (FR)", "area"),
    ("scopeAuditScopeDescription_en", "Scope d'audit (EN)", "area"),
    ("companyProfileAdditionalInformation", "Profil entreprise (FR)", "area"),
    ("companyProfileAdditionalInformation_en", "Profil entreprise (EN)", "area"),
]

KO_LIST = sorted(IFSReport.KO_REQUIREMENTS)
try:
    _BRCREF = json.loads((ROOT / "engine" / "brcgs_reference.json").read_text(encoding="utf-8"))["sections"]
except Exception:  # noqa: BLE001
    _BRCREF = []
_BRC_BY_NO = {int(x["no"]): x for x in _BRCREF}
STARTER_FR = ("L'exigence est mise en œuvre sur la base des éléments examinés lors de "
              "l'évaluation. Les enregistrements vérifiés sont conformes aux dispositions prévues.")
STARTER_EN = ("The requirement is implemented based on the evidence reviewed during the "
              "evaluation. The records checked comply with the planned arrangements.")

# Repères courts par exigence (titres publics du référentiel/FT-IFS-07 —
# jamais le texte officiel integral, qui reste dans auditXpress).
_HINTS = {
    "1.1.1": "Politique d'entreprise : modifier la 1re phrase VF (sécurité, qualité, légalité, authenticité, food safety culture, durabilité).",
    "1.2.1": "KO — Responsabilités de la direction.",
    "2.3.9.1": "KO — Surveillance des CCP.",
    "3.2.2": "KO — Hygiène du personnel / tenues.",
    "4.1.3": "KO — Accords avec les clients.",
    "4.2.1.3": "KO — Spécifications matières premières (au moins 5 exemples).",
    "4.12.1": "KO — Détection des corps étrangers.",
    "4.18.1": "KO — Système de traçabilité.",
    "5.1.1": "KO — Audits internes.",
    "5.9.1": "KO — Retrait / rappel de produits.",
    "5.11.3": "KO — Efficacité des actions correctives.",
    "4.3.2": "Commentaire à adapter obligatoirement (vrac le cas échéant).",
    "4.9.10.1": "Commentaire à adapter obligatoirement (air comprimé / gaz).",
    "4.20.4": "Commentaire à adapter obligatoirement.",
}
try:
    _OFFICIAL = ifs_scaffold._load("ifs_official_structure.json")["requirements"]
except Exception:  # noqa: BLE001
    _OFFICIAL = {}
_BY_NO = {c["no"]: c for c in ifs_scaffold.canonical()}
try:
    _REQTEXTS = json.loads((ROOT / "engine" / "ifs_requirement_texts.json").read_text(encoding="utf-8"))["texts"]
except Exception:  # noqa: BLE001
    _REQTEXTS = {}
try:
    _OFFTEXTS = json.loads((ROOT / "engine" / "ifs_official_texts_fr.json").read_text(encoding="utf-8"))["texts"]
except Exception:  # noqa: BLE001
    _OFFTEXTS = {}


def _hint(no: str, sc: dict) -> str:
    parts = []
    if no in _HINTS:
        parts.append(_HINTS[no])
    for key, label, _gate in IFSReport.FIELD_REQUIREMENTS.get(no, []):
        parts.append("Champ obligatoire : " + label)
    return " ".join(parts)


def _score_preview(scorings: list[dict]) -> float:
    scale = {"A": 20, "B": 15, "C": 5, "D": -20}
    pts = n = major = ko_failed = 0
    for s in scorings:
        sid = s.get("scoreId")
        if sid in scale:
            pts += scale[sid]; n += 1
        if sid == "MAJOR":
            major += 1
        if sid == "KO" or (sid == "D" and s.get("isKO")):
            ko_failed += 1
    if not n:
        return 0.0
    pct = round(100.0 * pts / (20 * n), 2) - 15.0 * major - 50.0 * ko_failed
    return max(0.0, pct)


def _sid(sc: dict) -> str:
    s = sc.get("score") or {}
    return (s.get("scoreId") or s.get("label") or "").upper()


def ifs_overview(sess: dict) -> dict:
    r: IFSReport = sess["report"]
    r.assign_requirement_numbers(verify=False)
    scorings = []
    issues: list[dict] = []
    for uid, sc in r.scorings().items():
        no = sc.get("requirementNo") or "?"
        ans = sc.get("answers") or {}
        sid = _sid(sc)
        ch = no.split(".")[0] if no != "?" else "?"
        is_ko = no in IFSReport.KO_REQUIREMENTS
        is_template = bool(_BY_NO.get(no, {}).get("isTemplate"))
        is_mandatory = no in IFSReport.PREFILLED_SUMMARY or no in IFSReport.MANDATORY_FIELDS
        scorings.append(
            {
                "uuid": uid,
                "no": no,
                "chapter": ch,
                "isKO": is_ko,
                "isTemplate": is_template,
                "isMandatory": is_mandatory,
                "hint": _hint(no, sc),
                "reqText": (_OFFTEXTS.get(no) or {}).get("texte") or _REQTEXTS.get(no, ""),
                "reqSource": "officiel" if (_OFFTEXTS.get(no) or {}).get("texte") else "résumé",
                "reqSection": (_OFFTEXTS.get(no) or {}).get("sousSection", ""),
                "onglets": (_OFFTEXTS.get(no) or {}).get("onglets") or {},
                "fieldReq": [{"key": k, "label": lab} for k, lab, _g in IFSReport.FIELD_REQUIREMENTS.get(no, [])],
                "scoreId": sid or None,
                "fr": ans.get("explanationText") or "",
                "en": ans.get("englishExplanationText") or "",
                "note": ans.get("note") or "",
                "correctionRequired": bool(sc.get("isCorrectionRequired")),
                "corrective": (r.checklist.get("correctiveActions") or {}).get(uid, {}).get("fields") or {},
                "fieldAnswers": ans.get("fieldAnswers") or {},
            }
        )
        if sid == "NA" and not (ans.get("explanationText") or "").strip() and not (ans.get("englishExplanationText") or "").strip():
            issues.append({"level": "error", "uuid": uid, "no": no,
                           "msg": "NA sans justification (règle FT-IFS-08)"})
        if sid in ("C", "D", "B") and not (ans.get("explanationText") or "").strip():
            issues.append({"level": "warning", "uuid": uid, "no": no,
                           "msg": "Écart noté sans commentaire FR"})
        if sid == "D" and is_ko:
            issues.append({"level": "error", "uuid": uid, "no": no,
                           "msg": "Exigence KO notée D = échec de certification"})
        if not sid:
            issues.append({"level": "warning", "uuid": uid, "no": no, "msg": "Sans note"})
        # FT-IFS-07 : resume obligatoire FR+EN pour les exigences a resume
        # precomplete / champs obligatoires (exception NA).
        if is_mandatory and sid != "NA":
            if sid and not (ans.get("explanationText") or "").strip():
                issues.append({"level": "error", "uuid": uid, "no": no,
                               "msg": "Elément obligatoire FT-IFS-07 : résumé FR manquant"})
            if sid and not (ans.get("englishExplanationText") or "").strip():
                issues.append({"level": "error", "uuid": uid, "no": no,
                               "msg": "Elément obligatoire FT-IFS-07 : résumé EN manquant"})
        if sid == "NA" and no in IFSReport.NA_FORBIDDEN:
            issues.append({"level": "error", "uuid": uid, "no": no,
                           "msg": "NA interdit sur cette exigence (FT-IFS-08)"})
        for fkey, flabel, _gate in IFSReport.FIELD_REQUIREMENTS.get(no, []):
            flat = IFSReport._flatten_field_answers(ans.get("fieldAnswers") or {})
            v = flat.get(fkey)
            if v is None or (isinstance(v, str) and not v.strip()):
                issues.append({"level": "error", "uuid": uid, "no": no,
                               "msg": "Champ obligatoire manquant : " + flabel})
    identity = []
    for spec in IFS_IDENTITY_FIELDS:
        key, label = spec[0], spec[1]
        kind = spec[2] if len(spec) > 2 else "text"
        if key == "auditStartDate":
            val = (r.module.get("auditTimes") or {}).get("startDate", "")
        elif key == "auditEndDate":
            val = (r.module.get("auditTimes") or {}).get("endDate", "")
        else:
            val = r.get_question(key)
        if isinstance(val, list):
            val = ", ".join(str(v) for v in val)
        identity.append({"key": key, "label": label, "kind": kind, "value": "" if val is None else str(val)})
    _iss = {}
    for _it in issues:
        _iss.setdefault(_it["uuid"], set()).add(_it["level"])
    for x in scorings:
        if x["scoreId"] in ("B", "C", "D", "KO", "MAJOR"):
            x["priority"], x["status"] = 1, "deviation"
        elif "error" in _iss.get(x["uuid"], set()):
            x["priority"], x["status"] = 1, "mandatory_missing"
        elif (x.get("note") or "").startswith("NC année précédente"):
            x["priority"], x["status"] = 1, "nc_to_verify"
        elif x["isMandatory"] and not x["scoreId"]:
            x["priority"], x["status"] = 1, "mandatory_todo"
        elif not x["scoreId"]:
            x["priority"], x["status"] = 2, "todo"
        elif x["scoreId"] == "NA":
            x["priority"], x["status"] = 3, "na"
        else:
            x["priority"], x["status"] = 4, "done"
    mandatory_done = sum(1 for x in scorings if x["isMandatory"] and x["scoreId"]
                         and x["fr"].strip() and (x["en"].strip() or x["scoreId"] == "NA"))
    mandatory_total = sum(1 for x in scorings if x["isMandatory"])
    completion = {
        "total": len(scorings),
        "noted": sum(1 for x in scorings if x["scoreId"]),
        "withText": sum(1 for x in scorings if x["fr"].strip()),
        "deviations": sum(1 for x in scorings if x["scoreId"] in ("B", "C", "D", "KO", "MAJOR")),
        "mandatoryDone": mandatory_done,
        "mandatoryTotal": mandatory_total,
        "scorePreview": _score_preview(scorings),
    }
    res = (r.module.get("result") or {}).get("overall") or {}
    counts: dict[str, int] = {}
    for s in scorings:
        counts[s["scoreId"] or "NON_NOTÉ"] = counts.get(s["scoreId"] or "NON_NOTÉ", 0) + 1
    return {
        "kind": "ifs",
        "filename": sess["filename"],
        "chapters": sorted({s["chapter"] for s in scorings}),
        "result": res,
        "counts": counts,
        "completion": completion,
        "identity": identity,
        "scorings": scorings,
        "issues": issues,
        # L'assignation des requirementNo (interne, pour l'affichage) rend le
        # document "sale" au sens hash des l'import : on affiche donc l'etat
        # d'origine tant que l'auditeur n'a rien modifie, puis un etat
        # "modifie" (les hashes seront regeneres a l'export, comme toujours).
        "hashValid": bool(sess.get("hashInit")) and not sess.get("dirty"),
        "dirty": bool(sess.get("dirty")),
    }


def ifs_export(sess: dict) -> Path:
    r: IFSReport = sess["report"]
    r.assign_requirement_numbers(verify=False)
    r.normalize_score_ids()
    r.recompute_coherence()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = Path(sess["filename"]).stem or "rapport"
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in base)[:60]
    out = EXPORTS / f"{safe}__export-{stamp}.ifs"
    ifs_rehash.save(r.doc, str(out))
    sess["last_export"] = str(out)
    sess["dirty"] = False
    sess["hashInit"] = True
    _save_session_by_obj(sess)
    return out


def start_new_year(sess: dict) -> None:
    """Transforme le rapport charge (N-1) en pre-rapport nouvelle annee.

    Simplification deterministe du skill prerapport-ifs : NC N-1 videes de
    leur note (constat + action corrective reportes dans le champ note,
    a re-verifier sur site), NA reconduits a confirmer, KO et elements
    obligatoires sans note (a mettre a jour), le reste stable en A.
    Les evenements de l'ancien audit (dates, participants, auditeurs,
    produits vus) sont reinitialises ; les infos precedent sont reportees
    dans les questions previousCertification*.
    """
    r: IFSReport = sess["report"]
    r.assign_requirement_numbers(verify=False)
    r.normalize_score_ids()
    mod = r.module
    old_end = (mod.get("auditTimes") or {}).get("endDate") or r.get_question("auditLastDay") or ""
    lead = None
    for a in (mod.get("auditors") or {}).values():
        d = a.get("auditorData") or {}
        if d.get("role") == "lead_auditor":
            lead = f"{d.get('firstName','')} {d.get('lastName','')}".strip()
    was_unannounced = "yes" if r.get_question("auditAnnouncedOption") == "unannounced" else "no"
    ca_all = r.checklist.get("correctiveActions") or {}
    for uid, sc in list(r.scorings().items()):
        no = sc.get("requirementNo") or "?"
        sid = _sid(sc)
        ans = sc.setdefault("answers", {})
        fr, en = ans.get("explanationText") or "", ans.get("englishExplanationText") or ""
        is_nc = sid in ("B", "C", "D", "KO", "MAJOR") or bool(sc.get("isCorrectionRequired"))
        if is_nc:
            ca_txt = ""
            fields = (ca_all.get(uid) or {}).get("fields") or {}
            vals = [str(v) for v in fields.values() if v]
            if vals:
                ca_txt = " ".join(vals)
            note = ("NC année précédente (note %s) : %s%s\n\nAction corrective N-1 déclarée "
                    "réalisée : %s\nVérifier l'efficacité sur site (nouvelle année)."
                    % (sid or "?", (fr or en)[:600], "" if (fr or en) else "(constat dans le rapport N-1)",
                       ca_txt or "(voir plan d'actions N-1)"))
            sc["score"] = {}
            sc["isCorrectionRequired"] = False
            ans["explanationText"] = ""
            ans["englishExplanationText"] = ""
            ans["note"] = note
        elif sid == "NA":
            r.set_score(uid, "NA")
            ans["note"] = "CONFIRMER NA (nouvelle année)"
        elif no in IFSReport.KO_REQUIREMENTS:
            sc["score"] = {}
            sc["isCorrectionRequired"] = False
            ans["note"] = "À VÉRIFIER sur site — KO IFS"
        elif no in IFSReport.PREFILLED_SUMMARY or no in IFSReport.MANDATORY_FIELDS:
            sc["score"] = {}
            sc["isCorrectionRequired"] = False
            ans["note"] = "À VÉRIFIER — mettre à jour avec les données de la nouvelle année"
        else:
            r.set_score(uid, "A")
    r.checklist["correctiveActions"] = {}
    r.set_question_answer("previousCertificationDate", old_end)
    if lead:
        r.set_question_answer("previousCertificationAuditor", lead)
    cb = r.get_question("certificationBodyName")
    if cb:
        r.set_question_answer("previousCertificationCertificationBody", cb)
    r.set_question_answer("previousAuditWasUnannounced", was_unannounced)
    if old_end:
        r.set_question_answer("previousAuditUnannouncedDate", old_end)
    for k in ("auditLastDay", "certificateIssueDate", "certificateExpirationDate",
              "productsProducedProcessesRunning", "productsProducedProcessesRunning_en"):
        if k in mod.get("questions", {}):
            r.set_question_answer(k, "")
    mod["auditTimes"] = {"startDate": "", "endDate": "", "auditTimeInMinutes": 0}
    mod["participants"] = {}
    mod["auditors"] = {}
    r.recompute_coherence()
    ifs_rehash.apply_hashes(r.doc)
    sess["dirty"] = False
    sess["hashInit"] = True


def _brc_status(text: str) -> str:
    v = (text or "").strip().lower()
    if not v or v in ("click or tap here to enter text.", "select a date"):
        return "todo"
    return "done"


def brc_overview(sess: dict) -> dict:
    # Les champs F<chapitre>... du modele SONT les paragraphes narratifs de
    # la Section 3 (memes textes que les blocs des chapitres) : on ne les
    # expose pas dans "Tableaux du rapport" pour eviter le doublon.
    # Ils restent editables via les blocs narratifs des chapitres.
    fields = [f for f in sess["fields"]
              if not (len(f.get("tag") or "") >= 2 and f["tag"][0] == "F" and f["tag"][1].isdigit())]
    issues = []
    for f in fields:
        v = (f["value"] or "").strip()
        if v.lower() in ("select a date", "choose a module", "choose an item", "",
                         "click or tap here to enter text."):
            if f["items"] or f["tag"].isupper():
                issues.append({"level": "warning", "kind": "sdt", "index": f["index"],
                               "alias": f["alias"], "msg": "Champ du modèle vide ou placeholder"})
    narratives = []
    for b in sess.get("narratives") or []:
        sec = _BRC_BY_NO.get(b["chapter"], {})
        tno = b["titleNo"]
        clauses = [c for c in sec.get("clauses", [])
                   if c["id"] == tno or c["id"].startswith(tno + ".")]
        status = _brc_status(b["text"])
        narratives.append({
            **b,
            "status": status,
            "clausesRef": clauses,
            "groupIntro": (sec.get("groups") or {}).get(tno, {}),
            "sectionTitle": sec.get("title", ""),
            "sectionIntent": sec.get("statement_of_intent", ""),
            "sectionInterp": sec.get("section_intro_interp", ""),
        })
        if status == "todo":
            issues.append({"level": "warning", "kind": "narr", "id": b["id"],
                           "alias": b["titleNo"] + " " + b["title"],
                           "msg": "Paragraphe narratif vide ou placeholder"})
    return {"kind": "brc", "filename": sess["filename"], "sdt": fields,
            "narratives": narratives, "issues": issues}


def _save_session_by_obj(sess: dict) -> None:
    for sid, obj in SESSIONS.items():
        if obj is sess:
            _save_session(sid)
            return


def _save_session(sid: str) -> None:
    """Persiste la copie de travail d'une session sur disque (JSON).

    Permet de retrouver le brouillon apres un rechargement de page ou un
    redemarrage du serveur local. Aucune donnee d'exemple n'est en jeu :
    seuls les rapports importes/crees par l'auditeur sont ecrits ici,
    dans un dossier ignore par git.
    """
    sess = SESSIONS.get(sid)
    if not sess:
        return
    try:
        if sess["kind"] == "ifs":
            data = {"kind": "ifs", "filename": sess["filename"], "dirty": bool(sess.get("dirty")),
                    "hashInit": bool(sess.get("hashInit")), "last_export": sess.get("last_export"),
                    "doc": sess["report"].doc}
        else:
            data = {"kind": "brc", "filename": sess["filename"],
                    "data_b64": base64.b64encode(sess["data"]).decode("ascii"),
                    "edits": {str(k): v for k, v in (sess.get("edits") or {}).items()},
                    "narr_edits": sess.get("narr_edits") or {},
                    "last_export": sess.get("last_export")}
        data["saved_at"] = time.time()
        sess["_saved_at"] = data["saved_at"]
        (SESSIONS_DIR / f"{sid}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001 - la persistance ne doit jamais casser l'edition
        pass


def _load_sessions() -> int:
    n = 0
    for f in sorted(SESSIONS_DIR.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            sid = f.stem
            if data.get("kind") == "ifs":
                r = IFSReport(data["doc"])
                r.assign_requirement_numbers(verify=False)
                SESSIONS[sid] = {"kind": "ifs", "report": r, "filename": data.get("filename", "rapport.ifs"),
                                 "hashInit": data.get("hashInit", True), "dirty": data.get("dirty", False),
                                 "_saved_at": data.get("saved_at"),
                                 "last_export": data.get("last_export")}
            elif data.get("kind") == "brc":
                raw = base64.b64decode(data["data_b64"])
                fields = brc_docx.inventory(raw)
                edits = {int(k): v for k, v in (data.get("edits") or {}).items()}
                for flds in fields:
                    if flds["index"] in edits:
                        flds["value"] = edits[flds["index"]]
                narr = brc_docx.parse_narratives(raw)
                narr_edits = data.get("narr_edits") or {}
                for b in narr:
                    if b["id"] in narr_edits:
                        b["text"] = narr_edits[b["id"]]
                SESSIONS[sid] = {"kind": "brc", "data": raw, "fields": fields, "edits": edits,
                                 "narr_edits": narr_edits, "narratives": narr,
                                 "filename": data.get("filename", "rapport.docx"),
                                 "_saved_at": data.get("saved_at"),
                                 "last_export": data.get("last_export")}
            else:
                continue
            n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


def _read_import(payload: dict) -> tuple[str, bytes]:
    if payload.get("content_b64"):
        data = base64.b64decode(payload["content_b64"])
        name = payload.get("filename") or "fichier"
        return name, data
    path = Path(payload.get("path") or "")
    if not path.is_file():
        raise ValueError("Fichier introuvable côté serveur : %s" % path)
    return path.name, path.read_bytes()


def with_session(sid: str, kind: str) -> dict:
    sess = SESSIONS.get(sid)
    if sess is None or sess["kind"] != kind:
        raise KeyError("Session %s/%s introuvable" % (kind, sid))
    return sess


class Handler(BaseHTTPRequestHandler):
    server_version = "AuditDesk/0.1"

    def log_message(self, fmt, *args):  # silencieux
        pass

    # -- helpers -----------------------------------------------------------
    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def _file(self, path: Path, ctype: str):
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # -- routes ------------------------------------------------------------
    def do_GET(self):
        u = urlparse(self.path)
        parts = [p for p in u.path.split("/") if p]
        try:
            if u.path == "/" or u.path == "/index.html":
                data = (STATIC / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if parts[:1] == ["api"] and len(parts) >= 2:
                if parts[1] == "health":
                    return self._json({"ok": True, "version": "0.1-prototype"})
                if parts[1] == "examples":
                    files = sorted(
                        p.name for p in ROOT.iterdir()
                        if p.suffix.lower() in (".ifs", ".docx") and p.is_file()
                    )
                    return self._json({"files": files, "dir": str(ROOT)})
                if parts[1] == "sessions":
                    lst = [{"id": sid, "kind": x["kind"], "filename": x["filename"],
                            "saved_at": x.get("_saved_at"), "dirty": bool(x.get("dirty"))}
                           for sid, x in SESSIONS.items()]
                    lst.sort(key=lambda z: z["saved_at"] or 0, reverse=True)
                    return self._json({"sessions": lst})
                if parts[1] in ("ifs", "brc") and len(parts) == 4 and parts[3] == "download":
                    sess = with_session(parts[2], parts[1])
                    out = sess.get("last_export")
                    if not out:
                        if parts[1] == "ifs":
                            out = str(ifs_export(sess))
                        else:
                            out = str(brc_export(sess))
                    ctype = "application/json" if parts[1] == "ifs" else \
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    return self._file(Path(out), ctype)
                if parts[1] in ("ifs", "brc") and len(parts) == 3:
                    sess = with_session(parts[2], parts[1])
                    ov = ifs_overview(sess) if parts[1] == "ifs" else brc_overview(sess)
                    return self._json(ov)
            self._json({"error": "Route inconnue"}, 404)
        except Exception as e:  # noqa: BLE001 - prototype: erreur explicite a l'UI
            self._json({"error": str(e)}, 400)

    def do_DELETE(self):
        u = urlparse(self.path)
        parts = [p_ for p_ in u.path.split("/") if p_]
        try:
            if parts[:2] == ["api", "sessions"] and len(parts) == 3:
                sid = parts[2]
                SESSIONS.pop(sid, None)
                f = SESSIONS_DIR / f"{sid}.json"
                if f.exists():
                    f.unlink()
                return self._json({"ok": True})
            self._json({"error": "Route inconnue"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 400)

    def do_POST(self):
        u = urlparse(self.path)
        parts = [p for p in u.path.split("/") if p]
        try:
            payload = self._body()
            if parts[:2] == ["api", "sessions"] and len(parts) == 3 and parts[2] == "clear":
                for sid in list(SESSIONS):
                    SESSIONS.pop(sid, None)
                for f in SESSIONS_DIR.glob("*.json"):
                    f.unlink()
                return self._json({"ok": True})
            if parts[:2] == ["api", "ifs"] and len(parts) == 3 and parts[2] == "new":
                doc = ifs_scaffold.blank_report(payload.get("companyName", ""), payload.get("companyCoid", ""))
                ifs_rehash.apply_hashes(doc)
                r = IFSReport(doc)
                r.assign_requirement_numbers(verify=False)
                if payload.get("noteAllA"):
                    for _uid, _sc in r.scorings().items():
                        r.set_score(_uid, "A")
                        if _BY_NO.get(_sc.get("requirementNo") or "", {}).get("isTemplate"):
                            _a = _sc.setdefault("answers", {})
                            if not (_a.get("explanationText") or "").strip():
                                _a["explanationText"] = STARTER_FR
                            if not (_a.get("englishExplanationText") or "").strip():
                                _a["englishExplanationText"] = STARTER_EN
                    r.recompute_coherence()
                    ifs_rehash.apply_hashes(r.doc)
                sid = uuid.uuid4().hex[:12]
                SESSIONS[sid] = {"kind": "ifs", "report": r,
                                 "filename": "nouveau-rapport-ifs.ifs",
                                 "hashInit": True, "dirty": False}
                _save_session(sid)
                return self._json({"session": sid, **ifs_overview(SESSIONS[sid])})
            if parts[:2] == ["api", "brc"] and len(parts) == 3 and parts[2] == "new":
                data = (ROOT / "assets" / "F908_template_vierge.docx").read_bytes()
                fields = brc_docx.inventory(data)
                sid = uuid.uuid4().hex[:12]
                SESSIONS[sid] = {"kind": "brc", "data": data, "fields": fields,
                                 "edits": {}, "narr_edits": {},
                                 "narratives": brc_docx.parse_narratives(data),
                                 "filename": "nouveau-rapport-brcgs.docx"}
                _save_session(sid)
                return self._json({"session": sid, **brc_overview(SESSIONS[sid])})
            if parts[:2] == ["api", "ifs"] and len(parts) == 3 and parts[2] == "import":
                name, data = _read_import(payload)
                doc = json.loads(data.decode("utf-8"))
                hash_init = ifs_rehash.validate(doc)
                r = IFSReport(doc)
                r.assign_requirement_numbers(verify=False)
                sid = uuid.uuid4().hex[:12]
                SESSIONS[sid] = {"kind": "ifs", "report": r, "filename": name,
                                 "hashInit": hash_init, "dirty": False}
                _save_session(sid)
                return self._json({"session": sid, **ifs_overview(SESSIONS[sid])})
            if parts[:2] == ["api", "brc"] and len(parts) == 3 and parts[2] == "import":
                name, data = _read_import(payload)
                fields = brc_docx.inventory(data)
                sid = uuid.uuid4().hex[:12]
                SESSIONS[sid] = {"kind": "brc", "data": data, "fields": fields,
                                 "edits": {}, "narr_edits": {},
                                 "narratives": brc_docx.parse_narratives(data),
                                 "filename": name}
                _save_session(sid)
                return self._json({"session": sid, **brc_overview(SESSIONS[sid])})
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "ifs":
                sess = with_session(parts[2], "ifs")
                r: IFSReport = sess["report"]
                if parts[3] == "scoring":
                    sc = r.scorings()[payload["uuid"]]
                    if "scoreId" in payload:
                        if payload["scoreId"]:
                            r.set_score(payload["uuid"], payload["scoreId"])
                        else:
                            sc["score"] = {}
                            sc["isCorrectionRequired"] = False
                    ans = sc.setdefault("answers", {})
                    if "fr" in payload:
                        ans["explanationText"] = payload["fr"]
                    if "en" in payload:
                        ans["englishExplanationText"] = payload["en"]
                    if "note" in payload:
                        ans["note"] = payload["note"]
                    if isinstance(payload.get("fieldAnswers"), dict):
                        fa = ans.setdefault("fieldAnswers", {})
                        for fk, fv in payload["fieldAnswers"].items():
                            fa[fk] = {"answer": fv, "revision": "v1"}
                    if "correctionRequired" in payload:
                        sc["isCorrectionRequired"] = bool(payload["correctionRequired"])
                    sess["dirty"] = True
                    if isinstance(payload.get("corrective"), dict):
                        ca = r.checklist.setdefault("correctiveActions", {})
                        entry = ca.setdefault(payload["uuid"],
                                              {"requirementUuid": payload["uuid"], "fields": {}})
                        if payload["corrective"]:
                            entry.setdefault("fields", {}).update(payload["corrective"])
                    _save_session(parts[2])
                    return self._json({"ok": True})
                if parts[3] == "question":
                    if payload["key"] in ("auditStartDate", "auditEndDate"):
                        at = r.module.setdefault("auditTimes", {})
                        at["startDate" if payload["key"] == "auditStartDate" else "endDate"] = payload.get("value", "")
                        sess["dirty"] = True
                        _save_session(parts[2])
                        return self._json({"ok": True})
                    val = payload.get("value", "")
                    if payload.get("asList"):
                        val = [v for v in (x.strip() for x in str(val).split(",")) if v]
                    r.set_question_answer(payload["key"], val)
                    sess["dirty"] = True
                    _save_session(parts[2])
                    return self._json({"ok": True})
                if parts[3] == "newyear":
                    start_new_year(sess)
                    _save_session(parts[2])
                    return self._json({"ok": True, **ifs_overview(sess)})
                if parts[3] == "export":
                    out = ifs_export(sess)
                    return self._json({"ok": True, "file": out.name,
                                       "hashValid": ifs_rehash.validate(json.loads(Path(out).read_text(encoding="utf-8")))})
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "brc":
                sess = with_session(parts[2], "brc")
                if parts[3] == "field":
                    idx = int(payload["index"])
                    sess["edits"][idx] = str(payload.get("value", ""))
                    for f in sess["fields"]:
                        if f["index"] == idx:
                            f["value"] = str(payload.get("value", ""))
                    _save_session(parts[2])
                    return self._json({"ok": True})
                if parts[3] == "clause":
                    bid = str(payload.get("blockId", ""))
                    sess.setdefault("narr_edits", {})[bid] = str(payload.get("text", ""))
                    for b in sess.get("narratives") or []:
                        if b["id"] == bid:
                            b["text"] = str(payload.get("text", ""))
                    _save_session(parts[2])
                    return self._json({"ok": True})
                if parts[3] == "export":
                    out = brc_export(sess)
                    # controle: le docx reexporte se relit et les tags sont toujours presents
                    inv = brc_docx.inventory(Path(out).read_bytes())
                    return self._json({"ok": True, "file": Path(out).name,
                                       "sdtCount": len(inv), "sdtBefore": len(sess["fields"])})
            self._json({"error": "Route inconnue"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 400)


def brc_export(sess: dict) -> Path:
    data = brc_docx.apply_edits(sess["data"], sess["edits"])
    if sess.get("narr_edits"):
        data = brc_docx.apply_narrative_edits(data, sess["narr_edits"])
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = Path(sess["filename"]).stem or "rapport"
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in base)[:60]
    out = EXPORTS / f"{safe}__export-{stamp}.docx"
    out.write_bytes(data)
    sess["last_export"] = str(out)
    _save_session_by_obj(sess)
    return out


def main():
    _n = _load_sessions()
    if _n:
        print(f"{_n} session(s) restauree(s) depuis le disque.")
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")  # 0.0.0.0 seulement derriere un conteneur/un proxy
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"AuditDesk prototype -> http://127.0.0.1:{port}  (Ctrl+C pour arreter)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
