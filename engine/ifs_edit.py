#!/usr/bin/env python3
"""
ifs_edit.py — High-level, IFS-aware editing API for auditXpress `.ifs` reports.

Wraps ifs_rehash.py.  Every save regenerates the three integrity hashes, so
the output always re-opens in auditXpress.  On top of that this module keeps
the report internally coherent (score value/label, counters, overall result
percentage) so edits look right and pass the software's sanity checks.

Typical use
-----------
    from ifs_edit import IFSReport

    r = IFSReport.load("report.ifs")

    # identity / metadata (stored as audit "questions")
    r.set_question_answer("companyEmail", "quality@newsite.fr")

    # a requirement grade + bilingual explanation
    uuid = "7ec916f6-88a4-49c8-9137-1827bc41790f"
    r.set_score(uuid, "C")
    r.set_explanation(uuid, english="Minor deviation ...", french="Écart mineur ...")

    r.recompute_coherence()          # counters + result % (called by save() too)
    r.save("report_edited.ifs")

What is and isn't recomputed
----------------------------
Recomputed reliably (no server data needed):
  * score.value and score.label from score.scoreId (IFS scale)
  * checklist counters: dCount, koCount, majorCount
  * result.overall.percent / levels[*].percent, and the passed/level classing
Left untouched (needs the server-side module definition we cannot see offline):
  * matrixResult per-chapter scoreCount / chapterLevelPercentage
    auditXpress recomputes these from resultScorings when the file is opened,
    so leaving them stale is safe; recompute_coherence() reports a warning.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ifs_rehash  # noqa: E402


# IFS Food v8 requirement scale: scoreId -> points value.
SCORE_SCALE = {"A": 20, "B": 15, "C": 5, "D": -20, "NA": 0}
# Grades that count as a scored (applicable) requirement for the percentage.
APPLICABLE_GRADES = {"A", "B", "C", "D"}

# Result level classification by percentage (IFS Food v8).
#   >= 95%  -> higher level
#   >= 75%  -> foundation level
#   <  75%  -> not passed
# `id` strings match the values auditXpress writes in result.overall.id.
LEVEL_HIGHER = ("basic", "passed_higher_level", True)
LEVEL_FOUNDATION = ("basic", "passed_foundation_level", True)
LEVEL_FAILED = ("basic", "not_passed", False)

# IFS Food v8 penalties applied to the overall percentage:
#   - each Major NC  -> -15 percentage points
#   - each failed KO -> -50 percentage points (KO requirement scored D)
# See ifs-scoring.md §"Pourcentage global".
MAJOR_PENALTY_PCT = 15.0
KO_PENALTY_PCT = 50.0


class IFSReport:
    def __init__(self, doc: dict, module_id: str | None = None):
        self.doc = doc
        modules = doc["data"]["modules"]
        if not modules:
            raise ValueError("No modules in this .ifs file.")
        self.module_id = module_id or next(iter(modules))
        self.module = modules[self.module_id]
        # the main checklist (there is normally exactly one)
        self.checklist_id = next(iter(self.module["checklists"]))
        self.checklist = self.module["checklists"][self.checklist_id]
        self.warnings: list[str] = []

    # -- construction -------------------------------------------------------
    @classmethod
    def load(cls, path: str, module_id: str | None = None) -> "IFSReport":
        return cls(ifs_rehash.load(path), module_id)

    # -- questions / identity ----------------------------------------------
    def questions(self) -> dict:
        return self.module["questions"]

    def get_question(self, key: str):
        q = self.module["questions"].get(key)
        return None if q is None else q.get("answer")

    def set_question_answer(self, key: str, answer) -> "IFSReport":
        """Set a question's answer, preserving its `revision` if it exists."""
        q = self.module["questions"].setdefault(key, {"revision": "v1"})
        q["answer"] = answer
        return self

    def set_identity(self, **fields) -> "IFSReport":
        """Convenience: set several `company*`/identity questions at once,
        e.g. set_identity(companyEmail="x@y.fr", companyCoid="C0000000")."""
        for k, v in fields.items():
            self.set_question_answer(k, v)
        return self

    # -- requirement scoring & comments ------------------------------------
    def scorings(self) -> dict:
        return self.checklist["resultScorings"]

    def get_scoring(self, requirement_uuid: str) -> dict | None:
        return self.checklist["resultScorings"].get(requirement_uuid)

    def set_score(self, requirement_uuid: str, score_id: str) -> "IFSReport":
        """Set a requirement's grade. `score_id` in A/B/C/D/NA. Keeps
        score.value and score.label consistent with the IFS scale."""
        score_id = score_id.upper()
        if score_id not in SCORE_SCALE:
            raise ValueError(
                "Unknown score '%s'. Use one of %s (Major/KO are set in-app)."
                % (score_id, ", ".join(SCORE_SCALE))
            )
        sc = self.checklist["resultScorings"].get(requirement_uuid)
        if sc is None:
            raise KeyError("No requirement %s in this checklist." % requirement_uuid)
        sc["score"] = {"value": SCORE_SCALE[score_id], "scoreId": score_id, "label": score_id}
        # a non-A/NA grade requires a correction in IFS
        sc["isCorrectionRequired"] = score_id in {"C", "D"}
        return self

    def set_explanation(
        self, requirement_uuid: str, english: str | None = None, french: str | None = None
    ) -> "IFSReport":
        """Set the auditor's explanation text. `french` -> explanationText,
        `english` -> englishExplanationText. Only provided languages change."""
        sc = self.checklist["resultScorings"].get(requirement_uuid)
        if sc is None:
            raise KeyError("No requirement %s in this checklist." % requirement_uuid)
        answers = sc.setdefault("answers", {})
        if english is not None:
            answers["englishExplanationText"] = english
        if french is not None:
            answers["explanationText"] = french
        return self

    def set_answer_field(self, requirement_uuid: str, field: str, value) -> "IFSReport":
        """Set an arbitrary field inside a requirement's `answers` object."""
        sc = self.checklist["resultScorings"].get(requirement_uuid)
        if sc is None:
            raise KeyError("No requirement %s in this checklist." % requirement_uuid)
        sc.setdefault("answers", {})[field] = value
        return self

    def set_corrective_action(self, requirement_uuid: str, fields: dict) -> "IFSReport":
        """Merge `fields` into the requirement's correctiveActions entry."""
        ca = self.checklist.setdefault("correctiveActions", {})
        entry = ca.setdefault(requirement_uuid, {"requirementUuid": requirement_uuid, "fields": {}})
        entry.setdefault("fields", {}).update(fields)
        return self

    # -- requirement numbering (UUID -> requirementNo) ----------------------
    def set_requirement_no(self, requirement_uuid: str, requirement_no: str) -> "IFSReport":
        """Attach an IFS requirement number (e.g. '4.18.1') to a scoring."""
        sc = self.checklist["resultScorings"].get(requirement_uuid)
        if sc is None:
            raise KeyError("No requirement %s in this checklist." % requirement_uuid)
        sc["requirementNo"] = requirement_no
        return self

    #: Ordered canonical IFS Food v8 requirement list (loaded lazily from
    #: scripts/ifs_v8_requirements.json — 232 entries in numeric order).
    _CANON = None

    @classmethod
    def canonical_requirements(cls) -> list:
        """Return the ordered list of dicts {no, ch} for IFS Food v8 (cached)."""
        if cls._CANON is None:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ifs_v8_requirements.json")
            with open(path, "r", encoding="utf-8") as f:
                cls._CANON = json.load(f)["requirements"]
        return cls._CANON

    def assign_requirement_numbers(self, order: list | None = None, verify: bool = True) -> dict:
        """Assign requirementNo to every scoring by CANONICAL ORDER.

        auditXpress regenerates requirementUuid per report, so numbers are
        recovered by POSITION: resultScorings are stored in the IFS canonical
        order (entry 0 == 1.1.1). `order` = ordered list of requirement numbers;
        if omitted, the embedded IFS Food v8 list (232 entries) is used.

        Safety: if len(order) != number of scorings, NOTHING is assigned (a
        length mismatch means the list does not describe this file and blind
        mapping would put WRONG numbers in a reviewer-facing report). When
        `verify` is on, the mapping is checked against the file's own
        `matrixResult`: the per-chapter score distribution implied by the
        mapping must reproduce matrixResult exactly, otherwise a warning is
        emitted. Returns {assigned, expected, anchor_ok, matrix_ok, ok, warnings}.
        """
        scorings = list(self.checklist["resultScorings"].items())
        n = len(scorings)
        warnings = []
        canon = order if order is not None else self.canonical_requirements()
        nums = [c["no"] if isinstance(c, dict) else c for c in canon]
        chaps = [c.get("ch") if isinstance(c, dict) else None for c in canon]
        if len(nums) != n:
            warnings.append(
                "Longueur incohérente : %d entrées dans le fichier vs %d dans la liste "
                "canonique. Aucun requirementNo assigné (module client différent ? "
                "fournir order=[...] adapté)." % (n, len(nums))
            )
            return {"assigned": 0, "expected": n, "anchor_ok": None, "matrix_ok": None,
                    "ok": False, "warnings": warnings}

        anchor_ok = nums[0] == "1.1.1"
        matrix_ok = None
        if verify:
            first_en = ((scorings[0][1].get("answers") or {}).get("englishExplanationText") or "").lower()
            if anchor_ok and first_en and "policy" not in first_en and "management" not in first_en:
                warnings.append("Ancre incertaine : 1ère entrée ≠ politique 1.1.1. Vérifier l'ordre.")
            # matrixResult cross-check (chapter distribution implied by the mapping)
            if chaps[0] is not None and "matrixResult" in self.module:
                implied = {}
                for (uuid, sc), ch in zip(scorings, chaps):
                    sid = _sid(sc)
                    if sid:
                        implied[(ch, sid)] = implied.get((ch, sid), 0) + 1
                file_counts = {
                    (x["chapterId"], x["scoreId"]): x["count"]
                    for x in self.module["matrixResult"] if x.get("type") == "scoreCount"
                }
                mism = sum(1 for k in set(implied) | set(file_counts)
                           if implied.get(k, 0) != file_counts.get(k, 0))
                matrix_ok = mism == 0
                if not matrix_ok:
                    warnings.append(
                        "Le mapping ne reproduit pas matrixResult (%d écarts par chapitre) : "
                        "l'ordre ne correspond peut-être pas à ce fichier." % mism
                    )

        for (uuid, sc), no in zip(scorings, nums):
            sc["requirementNo"] = no
        return {"assigned": n, "expected": n, "anchor_ok": anchor_ok,
                "matrix_ok": matrix_ok, "ok": True, "warnings": warnings}

    # -- FT-IFS-07 / FT-IFS-08 knowledge base (single source of truth) -------
    # Les 10 exigences KO d'IFS Food v8. VÉRIFIÉ contre le référentiel IFS Food
    # v8 (EN) ET le FT-IFS-07 (10/2025). 1.1.1 n'est PAS un KO.
    KO_REQUIREMENTS = {
        "1.2.1", "2.3.9.1", "3.2.2", "4.1.3", "4.2.1.3",
        "4.12.1", "4.18.1", "5.1.1", "5.9.1", "5.11.3",
    }
    # Exigences à champs obligatoires (résumés pré-complétés + champs obligatoires spécifiques)
    # Source : FT-IFS-07 §4.2.1 (49 exigences à résumés pré-complétés)
    PREFILLED_SUMMARY = {
        "1.1.1", "1.2.1", "1.2.3", "1.2.5", "1.3.1",
        "2.1.1.3", "2.1.2.2", "2.2.1.1", "2.2.1.2", "2.3.11.2",
        "3.2.1", "3.2.2", "3.2.8", "3.3.1", "3.3.2", "3.4.1", "3.4.5",
        "4.3.2", "4.3.3", "4.4.1", "4.4.3", "4.4.4", "4.6.1",
        "4.9.10.1", "4.10.1", "4.10.4", "4.10.5", "4.11.1",
        "4.14.1", "4.14.2", "4.14.5", "4.15.1", "4.16.1", "4.17.1",
        "4.18.2", "4.20.4", "4.21.2",
        "5.1.1", "5.2.1", "5.3.3", "5.4.1", "5.4.2", "5.6.3",
        "5.7.1", "5.8.1", "5.9.2", "5.10.1", "5.11.1", "5.11.3",
    }
    # Exigences qui ne peuvent PAS être NA (FT-IFS-08 §2)
    NA_FORBIDDEN = {
        "2.3.7.1", "4.3.1", "4.3.2", "4.7.2", "4.16.5",
        "4.19.1", "4.19.2", "4.20.1", "4.20.4",
    }
    # Exigences nécessitant des champs obligatoires spécifiques dans answers
    # (en plus du résumé FR/EN). Source : FT-IFS-07 §4.2.2
    MANDATORY_FIELDS = {
        "1.2.6", "2.3.8.1", "2.3.9.1", "4.1.3", "4.2.1.1", "4.2.1.3",
        "4.2.1.5", "4.3.2", "4.5.1", "4.8.2", "4.9.1.1", "4.9.9.1",
        "4.9.10.1", "4.12.1", "4.13.2", "4.18.1", "4.19.2", "4.20.2",
        "5.5.1", "5.6.1", "5.6.2", "5.8.2", "5.9.1",
    }

    # Champs structurés (fieldAnswers) qui doivent être NON VIDES pour les
    # exigences à champs obligatoires spécifiques (FT-IFS-07 §4.2.2).
    # Format : requirementNo -> [(field_key, label, gate|None)]
    #   gate = (gate_key, valeur) : champ requis seulement si gate_key == valeur.
    # Les clés sont celles du schéma auditXpress (identiques pour tous les .ifs).
    # La traduction FR des champs « <clé>_en » remplis est vérifiée
    # séparément et génériquement (voir validate_field_answers).
    FIELD_REQUIREMENTS = {
        "1.2.6":   [("competentAuthoritiesName", "nom des autorités compétentes", None),
                    ("competentAuthoritiesLastVisitDate", "date de la dernière visite des autorités", None)],
        "2.3.8.1": [("ccpInCompanyNumber", "nombre de CCP", None)],
        "4.2.1.1": [("finishedProductsSpecificationsReviewed", "exemples de spécifications produits finis", None)],
        "4.2.1.3": [("rawMaterialSpecificationsReviewed", "au moins 5 exemples de spécifications matières premières/emballages", None)],
        "5.6.1":   [("testingInteralAnalysis_en", "paramètres des analyses réalisées en interne", None),
                    ("testingExteralAnalysis_en", "paramètres des analyses réalisées en externe", None)],
        "5.6.2":   [("parametersEnvironmentalMonitoringProgramListText", "paramètres du programme de surveillance environnementale", None)],
        "5.8.2":   [("complaintsTotalAmount", "nombre total de réclamations sur 12 mois", None)],
        "5.9.1":   [("recallsAmount", "nombre de rappels", None),
                    ("withdrawalsAmount", "nombre de retraits", None)],
    }

    @staticmethod
    def _flatten_field_answers(obj, acc=None):
        """Aplati récursivement un fieldAnswers en {clé: réponse_scalaire}.
        Prend la 1ère occurrence de chaque clé (suffisant pour la complétude)."""
        if acc is None:
            acc = {}
        if isinstance(obj, dict):
            if "answer" in obj and not isinstance(obj["answer"], (list, dict)):
                return acc  # feuille sans nom de champ ici
            for k, v in obj.items():
                if isinstance(v, dict) and "answer" in v and not isinstance(v["answer"], (list, dict)):
                    acc.setdefault(k, v["answer"])
                else:
                    IFSReport._flatten_field_answers(v, acc)
        elif isinstance(obj, list):
            for it in obj:
                IFSReport._flatten_field_answers(it, acc)
        return acc

    def validate_field_answers(self) -> list[str]:
        """Complétude des CHAMPS STRUCTURÉS obligatoires (au-delà du résumé FR/EN)
        + cohérence note/contenu. Nécessite requirementNo (assign_requirement_numbers).
        Couvre : champs spécifiques vides (FIELD_REQUIREMENTS), traduction FR
        manquante des champs « _en » remplis, et note attribuée sur exigence
        obligatoire au résumé vide. Retourne une liste de warnings lisibles."""
        def empty(v):
            return v is None or (isinstance(v, str) and not v.strip()) or v == [] or v == {}

        by_no = {}
        for sc in self.checklist["resultScorings"].values():
            no = sc.get("requirementNo")
            if no:
                by_no.setdefault(no, []).append(sc)

        warns = []
        for no in sorted(self.MANDATORY_FIELDS):
            for sc in by_no.get(no, []):
                if _sid(sc) == "NA":
                    continue
                ans = sc.get("answers") if isinstance(sc.get("answers"), dict) else {}
                flat = self._flatten_field_answers(ans.get("fieldAnswers") or {})

                # 1) champs spécifiques requis non vides (avec gate conditionnel)
                for key, label, gate in self.FIELD_REQUIREMENTS.get(no, []):
                    if gate is not None and flat.get(gate[0]) != gate[1]:
                        continue
                    if empty(flat.get(key)):
                        warns.append("[%s] champ obligatoire vide : %s (%s)" % (no, label, key))

                # 2) traduction FR manquante des champs « _en » renseignés
                missing_fr = []
                for k, v in flat.items():
                    if k.endswith("_en") and not empty(v):
                        base = k[:-3]
                        if base in flat and empty(flat.get(base)):
                            missing_fr.append(base)
                if missing_fr:
                    warns.append("[%s] traduction FR manquante pour : %s"
                                 % (no, ", ".join(sorted(set(missing_fr)))))

        # 3) cohérence : exigence obligatoire NOTÉE (A/B/C/D) mais résumé vide
        for no in sorted(self.PREFILLED_SUMMARY | self.MANDATORY_FIELDS):
            for sc in by_no.get(no, []):
                if _sid(sc) in ("A", "B", "C", "D"):
                    ans = sc.get("answers") if isinstance(sc.get("answers"), dict) else {}
                    if empty(ans.get("explanationText")) and empty(ans.get("englishExplanationText")):
                        warns.append("[%s] noté %s mais résumé obligatoire vide (FR+EN) — "
                                     "incohérent : compléter le résumé ou laisser en blanc" % (no, _sid(sc)))
        return warns

    def validate_mandatory_fields(self) -> list[str]:
        """Check content completeness per FT-IFS-07 and NA coherence per
        FT-IFS-08. Returns a list of human-readable warnings."""
        warnings = []
        req_map = {}
        for k, v in self.doc.get("data", {}).get("modules", {}).items():
            for ck, cv in v.get("checklists", {}).items():
                for ruid, sc in cv.get("resultScorings", {}).items():
                    req_map[ruid] = sc
        req_by_no = {}
        for ruid, sc in req_map.items():
            req_no = sc.get("requirementNo") or sc.get("requirementUuid", "")[:8]
            req_by_no.setdefault(req_no, []).append(sc)

        for req_no in self.PREFILLED_SUMMARY | self.MANDATORY_FIELDS:
            scorings = req_by_no.get(req_no)
            if not scorings:
                continue
            for sc in scorings:
                sid = _sid(sc)
                if sid == "NA":
                    continue
                answers = sc.get("answers", {}) if isinstance(sc.get("answers"), dict) else {}
                if not answers.get("explanationText"):
                    warnings.append(f"[{req_no}] explanationText (FR) manquant")
                if not answers.get("englishExplanationText"):
                    warnings.append(f"[{req_no}] englishExplanationText (EN) manquant")

        for req_no in self.NA_FORBIDDEN:
            scorings = req_by_no.get(req_no)
            if not scorings:
                continue
            for sc in scorings:
                if _sid(sc) == "NA":
                    warnings.append(
                        f"[{req_no}] NOTÉ NA — ne peut pas être NA "
                        f"(FT-IFS-08 §2). Mettre A si conforme."
                    )

        for ruid, sc in req_map.items():
            if _sid(sc) == "NA":
                answers = sc.get("answers", {}) if isinstance(sc.get("answers"), dict) else {}
                if not answers.get("explanationText"):
                    req_no = sc.get("requirementNo", ruid[:8])
                    warnings.append(f"[{req_no}] NA sans justification dans explanationText")

        self.warnings.extend(warnings)
        return warnings

    # -- FT-IFS-07 §1-§4.1 : profil / données d'audit / scope (hors checklist)
    # Champs (questions) obligatoires — non vides.
    REQUIRED_QUESTIONS = [
        ("companyName", "Raison sociale"), ("companyCoid", "COID"),
        ("companyStreetNo", "Adresse"), ("companyZip", "Code postal"), ("companyCity", "Ville"),
        ("companyCountry", "Pays"),
        ("companyLegalRegistrationNumbers", "N° enregistrement légal (§1)"),
        ("numberOfEmployees", "Nombre d'employés (§2)"),
        ("productionAreaSize", "Superficie du site (§2)"),
        ("certificationBodyName", "Organisme de certification (§3)"),
        ("certificationBodyAccreditationNumber", "N° accréditation OC (§3)"),
        ("certificationBodyAddress", "Adresse OC (§3)"),
        ("productScopesAudit", "Secteurs produits (§4.1)"),
        ("techScopesAudit", "Secteurs technologiques (§4.1)"),
        ("processingStepsAudit", "Étapes de procédé (§4.1)"),
    ]
    # Champs descriptifs bilingues : EN obligatoire, FR requis pour clients francophones.
    BILINGUAL_QUESTIONS = [
        ("numberOfEmployeesDescription", "Description employés (§2)"),
        ("productsProducedProcessesRunning", "Produits/procédés vus (§3)"),
        ("scopeProductGroupsDescription", "Description groupes de produits / tech scopes (§4.1)"),
        ("scopeAuditScopeDescription", "Périmètre d'audit (§4.1)"),
        ("scopeCertificateScopeDescription", "Périmètre du certificat (§4.1)"),
    ]
    # (déclencheur, valeur, [champs dépendants requis], libellé)
    CONDITIONAL_QUESTIONS = [
        ("exclusions", "yes", ["exclusionsDescription_en", "companyProfileAdditionalInformation_en"], "Exclusions (§4.1) — description + justification"),
        ("fullyOutsourcedProducts", "yes", ["fullyOutsourcedProductsDescription_en", "fullyOutsourcedProductsCertificationStatus"], "Produits totalement sous-traités (§2)"),
        ("partlyOutsourcedProcesses", "yes", ["partlyOutsourcedProcessesDescription_en", "partlyOutsourcedProcessesCertificationStatus"], "Procédés partiellement sous-traités (§2)"),
        ("companyClaimUse", "yes", ["companyClaims"], "Allégations (§2)"),
        ("companyStructureDecentralised", "yes", ["companyProfileAdditionalInformation_en"], "Structure décentralisée (§1) — décrire"),
        ("companyStructureMultiLocationProduction", "yes", ["companyProfileAdditionalInformation_en"], "Multi-sites (§1) — décrire"),
    ]
    # Périmètre : termes qui NE doivent PAS apparaître (FT-IFS-07 §4.1).
    PERIMETER_KEYS = ["scopeAuditScopeDescription_en", "scopeCertificateScopeDescription_en"]
    PERIMETER_FORBIDDEN = ["storage", "transport", "distribution", "sales", "trading",
                           "research", "development", "stockage", "vente", "logistique"]

    def check_scope_profile(self) -> list:
        """FT-IFS-07 §1-§4.1 : complétude profil / données d'audit / scope.
        Retourne une liste d'avertissements (indépendant du requirementNo)."""
        q = self.module.get("questions", {})
        issues = []

        def ans(key):
            v = (q.get(key) or {}).get("answer")
            return v

        def empty(v):
            return v is None or v == "" or v == [] or v == {}

        for key, label in self.REQUIRED_QUESTIONS:
            src = self.module.get(key) if key in self.module else ans(key)
            if empty(src):
                issues.append("[profil] %s manquant (%s)" % (label, key))

        for base, label in self.BILINGUAL_QUESTIONS:
            en = ans(base + "_en")
            fr = ans(base)
            if empty(en) and empty(fr):
                issues.append("[scope] %s : vide (EN + FR)" % label)
            elif empty(en):
                issues.append("[scope] %s : EN manquant (traduction obligatoire)" % label)
            elif empty(fr):
                issues.append("[scope] %s : FR manquant (requis clients francophones)" % label)

        for trig, val, deps, label in self.CONDITIONAL_QUESTIONS:
            if ans(trig) == val:
                for dep in deps:
                    if empty(ans(dep)):
                        issues.append("[conditionnel] %s : '%s' manquant" % (label, dep))

        # Suivi N-1 (recertification)
        if not empty(ans("previousCertificationDate")):
            if empty(ans("followupSummary_en")) and empty(ans("followupSummary")):
                issues.append("[résumé] Suivi des actions correctives N-1 (followupSummary) manquant")

        # Périmètre : termes interdits + mention emballage
        for key in self.PERIMETER_KEYS:
            txt = (ans(key) or "")
            low = txt.lower()
            for term in self.PERIMETER_FORBIDDEN:
                if term in low:
                    issues.append("[périmètre] terme à retirer dans %s : « %s »" % (key, term))
            if txt and not any(t in low for t in ["pack", "emball", "sachet", "bag", "bottle",
                                                  "jar", "pouch", "map", "vacuum", "bulk", "vrac"]):
                issues.append("[périmètre] %s : vérifier la mention du type d'emballage" % key)

        # Horaires : max 10h/jour
        at = self.module.get("auditTimes", {})
        try:
            from datetime import date
            sd = [int(x) for x in at["startDate"].split("-")]
            ed = [int(x) for x in at["endDate"].split("-")]
            days = (date(*ed) - date(*sd)).days + 1
            if days > 0 and at.get("auditTimeInMinutes", 0) / days > 600:
                if empty(ans("auditTimeExceededDescription_en")) and empty(ans("auditTimeExceededDescription")):
                    issues.append("[durée] > 10h/jour en moyenne sans justification (auditTimeExceededDescription)")
        except Exception:
            pass

        return issues

    def check_compliance(self) -> dict:
        """Reviewer-oriented completeness check (FT-IFS-07 / FT-IFS-08 + KO).

        Runs every rule that can be checked and reports coverage. Couvre la
        checklist (champs obligatoires, KO, NA — nécessite requirementNo) ET le
        profil / données d'audit / scope (§1-§4.1, indépendant du mapping).
        Returns: {mapped, total, issues:[...], scope_issues:[...], summary:{...}}.
        """
        scorings = self.checklist["resultScorings"]
        total = len(scorings)
        by_no = {}
        for uuid, sc in scorings.items():
            no = sc.get("requirementNo")
            if no:
                by_no.setdefault(no, []).append(sc)
        mapped = sum(1 for sc in scorings.values() if sc.get("requirementNo"))
        issues = []

        # KO scored D → certification failure (must be flagged & justified)
        for no in self.KO_REQUIREMENTS:
            for sc in by_no.get(no, []):
                if _sid(sc) == "D":
                    issues.append("[KO %s] noté D → ÉCHEC de certification (KO). "
                                  "Vérifier la décision et la justification." % no)

        # FR/EN completeness on mandatory + prefilled requirements
        for no in self.PREFILLED_SUMMARY | self.MANDATORY_FIELDS:
            for sc in by_no.get(no, []):
                if _sid(sc) == "NA":
                    continue
                ans = sc.get("answers") if isinstance(sc.get("answers"), dict) else {}
                if not ans.get("explanationText"):
                    issues.append("[%s] explanationText (FR) manquant (champ obligatoire FT-IFS-07)" % no)
                if not ans.get("englishExplanationText"):
                    issues.append("[%s] englishExplanationText (EN) manquant (champ obligatoire FT-IFS-07)" % no)

        # NA on forbidden requirements
        for no in self.NA_FORBIDDEN:
            for sc in by_no.get(no, []):
                if _sid(sc) == "NA":
                    issues.append("[%s] noté NA — interdit (FT-IFS-08 §2). Mettre A si conforme." % no)

        # Any NA must be justified (works without requirementNo)
        for uuid, sc in scorings.items():
            if _sid(sc) == "NA":
                ans = sc.get("answers") if isinstance(sc.get("answers"), dict) else {}
                if not ans.get("explanationText"):
                    ref = sc.get("requirementNo", uuid[:8])
                    issues.append("[%s] NA sans justification (explanationText vide)" % ref)

        # Deviations (C/D) should carry an explanation and require correction
        for uuid, sc in scorings.items():
            if _sid(sc) in ("C", "D"):
                ans = sc.get("answers") if isinstance(sc.get("answers"), dict) else {}
                ref = sc.get("requirementNo", uuid[:8])
                if not ans.get("explanationText") and not ans.get("englishExplanationText"):
                    issues.append("[%s] déviation %s sans commentaire" % (ref, _sid(sc)))
                if not sc.get("isCorrectionRequired"):
                    issues.append("[%s] déviation %s mais isCorrectionRequired=false" % (ref, _sid(sc)))

        # Champs structurés obligatoires + cohérence note/contenu (besoin du mapping)
        if mapped:
            issues.extend(self.validate_field_answers())
        else:
            issues.append("[mapping] Aucun requirementNo attribué : appeler "
                          "assign_requirement_numbers() d'abord — sinon les contrôles "
                          "checklist (obligatoires, KO, NA) ne peuvent PAS s'exécuter.")

        # Généralité : signaler une couverture de mapping incomplète
        if mapped and mapped < total:
            issues.append("[mapping] %d/%d exigences sans requirementNo : contrôles "
                          "checklist partiels sur ce module." % (total - mapped, total))

        scope_issues = self.check_scope_profile()

        summary = {
            "koScoredD": sum(1 for no in self.KO_REQUIREMENTS
                             for sc in by_no.get(no, []) if _sid(sc) == "D"),
            "checklistIssues": len(issues),
            "scopeIssues": len(scope_issues),
            "issues": len(issues) + len(scope_issues),
        }
        return {"mapped": mapped, "total": total, "issues": issues,
                "scope_issues": scope_issues, "summary": summary}

    # -- coherence ----------------------------------------------------------
    def normalize_score_ids(self) -> int:
        """Uniformise la représentation des scores : garantit que chaque score
        NON vide porte un `scoreId` cohérent avec son `label`/`value`.

        auditXpress stocke nativement `{value, label}` sans `scoreId` (le champ
        est ajouté par `set_score()`). Un pré-rapport peut donc mélanger des
        scores normalisés (A posés via `set_score`) et des scores natifs hérités
        de N-1 (ex. NA « conservés »). Cette méthode réécrit `scoreId` = `label`
        (majuscule) et resynchronise `value` sur le barème, pour que TOUTE la
        couche de vérification (`recompute_coherence`, compteurs, `sanity_check`)
        voie un état homogène. Les scores vides (`{}`) sont laissés vides.

        Renvoie le nombre de scores modifiés. Ne change jamais le grade affiché
        (label/value) — n'ajoute/rétablit que la clé interne `scoreId`.
        """
        n = 0
        for sc in self.checklist["resultScorings"].values():
            s = sc.get("score")
            if not isinstance(s, dict) or not s:
                continue
            grade = s.get("scoreId") or s.get("label")
            if not isinstance(grade, str) or not grade:
                continue
            grade = grade.upper()
            changed = False
            if s.get("scoreId") != grade:
                s["scoreId"] = grade
                changed = True
            if grade in SCORE_SCALE:
                if s.get("label") != grade:
                    s["label"] = grade
                    changed = True
                if s.get("value") != SCORE_SCALE[grade]:
                    s["value"] = SCORE_SCALE[grade]
                    changed = True
            if changed:
                n += 1
        return n

    def recompute_coherence(self) -> list[str]:
        """Recompute counters and the overall result from resultScorings.
        Returns a list of human-readable warnings (also stored on .warnings)."""
        self.warnings = []
        scorings = self.checklist["resultScorings"]

        # 1) enforce value/label consistency with scoreId
        for uuid, sc in scorings.items():
            score = sc.get("score")
            if not isinstance(score, dict):
                continue
            sid = score.get("scoreId")
            if sid in SCORE_SCALE:
                score["value"] = SCORE_SCALE[sid]
                score["label"] = sid

        # 2) counters
        d_count = sum(1 for sc in scorings.values() if _sid(sc) == "D")
        ko_count = sum(1 for sc in scorings.values() if _sid(sc) == "KO")
        major_count = sum(1 for sc in scorings.values() if _sid(sc) in ("MAJOR", "Major"))
        self.checklist["dCount"] = d_count
        self.checklist["koCount"] = ko_count
        self.checklist["majorCount"] = major_count

        # A failed KO can be encoded two ways: scoreId == "KO", OR a requirement
        # listed in KO_REQUIREMENTS scored "D". Count both (dedup by uuid) so the
        # penalty and the pass/fail classing are correct regardless of encoding.
        ko_failed_uuids = set()
        for uuid, sc in scorings.items():
            sid = _sid(sc)
            if sid == "KO":
                ko_failed_uuids.add(uuid)
            elif sid == "D" and sc.get("requirementNo") in self.KO_REQUIREMENTS:
                ko_failed_uuids.add(uuid)
        ko_failed = len(ko_failed_uuids)

        # 3) overall percentage — IFS base formula then Major/KO penalties.
        applicable = [sc for sc in scorings.values() if _sid(sc) in APPLICABLE_GRADES]
        total_points = sum(_val(sc) for sc in applicable)
        max_points = 20 * len(applicable)
        base_percent = round(100.0 * total_points / max_points, 2) if max_points else 0.0

        # IFS: -15 pts per Major, -50 pts per failed KO (applied to the percentage).
        penalty = MAJOR_PENALTY_PCT * major_count + KO_PENALTY_PCT * ko_failed
        percent = round(base_percent - penalty, 2)
        if percent < 0:
            percent = 0.0
        if penalty:
            self.warnings.append(
                "Pénalité IFS appliquée : %g%% de base − %g%% (%d Major × %g + "
                "%d KO échoué × %g) = %g%%. CONFIRMER le pourcentage final dans "
                "auditXpress (le point de base exact peut dépendre du module)."
                % (base_percent, penalty, major_count, MAJOR_PENALTY_PCT,
                   ko_failed, KO_PENALTY_PCT, percent)
            )

        level, level_id, passed = self._classify(percent, ko_failed, major_count)
        overall = {"level": level, "percent": percent, "id": level_id, "passed": passed}
        self.module.setdefault("result", {})["overall"] = overall
        self.module["result"]["levels"] = [dict(overall)]

        # 4) matrixResult — recomputed per chapter IF requirementNo is known
        #    (chapterId = 1er composant du numéro), sinon laissé tel quel.
        if "matrixResult" in self.module:
            if self._recompute_matrix():
                pass  # recomputed
            else:
                self.warnings.append(
                    "matrixResult non recalculé (requirementNo absent). Lancer "
                    "assign_requirement_numbers() d'abord, ou laisser auditXpress "
                    "le recalculer à l'ouverture."
                )
        return self.warnings

    def _recompute_matrix(self) -> bool:
        """Recompute matrixResult scoreCount + chapterLevelPercentage per chapter
        from resultScorings, using requirementNo -> chapterId. Returns False if
        requirementNo is missing (nothing done)."""
        scorings = self.checklist["resultScorings"].values()
        if not any(sc.get("requirementNo") for sc in scorings):
            return False
        counts = {}   # (chapterId, scoreId) -> count
        pts = {}      # chapterId -> [sum_value, n_applicable]
        for sc in scorings:
            no = sc.get("requirementNo")
            if not no:
                continue
            ch = no.split(".")[0]
            sid = _sid(sc)
            if not sid:
                continue
            counts[(ch, sid)] = counts.get((ch, sid), 0) + 1
            if sid in APPLICABLE_GRADES:
                agg = pts.setdefault(ch, [0, 0])
                agg[0] += _val(sc)
                agg[1] += 1
        for row in self.module["matrixResult"]:
            if row.get("type") == "scoreCount":
                row["count"] = counts.get((row["chapterId"], row["scoreId"]), 0)
            elif row.get("type") == "chapterLevelPercentage":
                s, na = pts.get(row["chapterId"], [0, 0])
                row["percentage"] = round(100.0 * s / (20 * na), 2) if na else 0
        return True

    @staticmethod
    def _classify(percent, ko_failed, major_count):
        # IFS Food v8: any failed KO, or more than one Major, or < 75% => fail.
        # Exactly one Major requires a follow-up audit (certificate suspended):
        # it cannot reach "higher level"; it is capped at foundation here and the
        # recompute warning flags that the outcome must be confirmed.
        if ko_failed > 0 or major_count >= 2 or percent < 75:
            return LEVEL_FAILED
        if percent >= 95 and major_count == 0:
            return LEVEL_HIGHER
        return LEVEL_FOUNDATION

    # -- persistence --------------------------------------------------------
    def save(self, path: str, recompute: bool = True) -> dict:
        if recompute:
            self.recompute_coherence()
        ifs_rehash.save(self.doc, path)
        return {
            "hash": self.doc["hash"],
            "hashVersion2": self.doc["hashVersion2"],
            "hashVersion3": self.doc["hashVersion3"],
            "warnings": self.warnings,
        }


def _sid(sc: dict):
    """Grade effectif d'un scoring.

    auditXpress stocke nativement `{value, label}` SANS `scoreId` ; `set_score()`
    ajoute `scoreId`. Les deux encodages sont valides — on lit donc le grade via
    `scoreId` puis, à défaut, via `label` (la clé réelle d'auditXpress). Un score
    vide (`{}`) renvoie None."""
    s = sc.get("score")
    if not isinstance(s, dict) or not s:
        return None
    g = s.get("scoreId") or s.get("label")
    return g.upper() if isinstance(g, str) and g else None


def _val(sc: dict):
    s = sc.get("score")
    return s.get("value", 0) if isinstance(s, dict) else 0


if __name__ == "__main__":
    # Tiny demo / smoke test: load, print a summary, no write.
    if len(sys.argv) < 2:
        print("Usage: python ifs_edit.py report.ifs")
        raise SystemExit(2)
    r = IFSReport.load(sys.argv[1])
    r.recompute_coherence()
    print("module     :", r.module_id)
    print("checklist  :", r.checklist_id)
    print("questions  :", len(r.questions()))
    print("scorings   :", len(r.scorings()))
    print("dCount     :", r.checklist.get("dCount"))
    print("result     :", json.dumps(r.module["result"]["overall"], ensure_ascii=False))
    for w in r.warnings:
        print("warning    :", w)
