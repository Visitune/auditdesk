"""Construction d'un rapport IFS Food v8 VIERGE (creation de zero).

Aucune donnee d'exemple : seuls des constants de format generiques sont
utilises (versions logicielles du format .ifs decrites dans le skill
ifs-report-editor, UUID canoniques du module food_8 issus de la definition
officielle embarquee dans auditXpress, liste des 232 exigences).
Le fichier produit est un brouillon : c'est auditXpress, a l'ouverture,
qui doit completer l'identite/scope par ses modules serveur le cas
echeant ; les hashes sont calcules comme pour tout export.
"""
from __future__ import annotations

import json
import os
import uuid as uuidlib

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name: str):
    with open(os.path.join(_HERE, name), encoding="utf-8") as f:
        return json.load(f)


def canonical() -> list[dict]:
    """232 exigences ordonnees : [{no, ch, uuid, isKO, isTemplate}]."""
    reqs = _load("ifs_v8_requirements.json")["requirements"]
    official = _load("ifs_official_structure.json")["requirements"]
    out = []
    for r in reqs:
        o = official.get(r["no"], {})
        out.append(
            {
                "no": r["no"],
                "ch": r["ch"],
                "uuid": o.get("uuId") or str(uuidlib.uuid4()),
                "isKO": bool(o.get("isKo")),
                "isTemplate": bool(o.get("template_english_optional")),
            }
        )
    return out


# Questions d'identite/deroulement exposees au demarrage (cles publiques du
# format .ifs, cf. reference ifs-datamodel du skill ifs-report-editor).
DEFAULT_QUESTIONS = {
    "companyName": "",
    "companyCoid": "",
    "companyStreetNo": "",
    "companyZip": "",
    "companyCity": "",
    "companyCountry": ["FR"],
    "companyTelephone": "",
    "companyEmail": "",
    "companyWebpage": "",
    "companyFax": "",
    "companyYearConstruction": "",
    "companyEmergencyContactName": "",
    "companyEmergencyContactEmail": "",
    "companyEmergencyContactTelephone": "",
    "certificationBodyName": "",
    "certificationBodyAccreditationNumber": "",
    "certificationBodyAddress": "",
    "auditAnnouncedOption": "announced",
    "executionMode": "on-site",
    "workingLanguage": ["fr"],
    "auditLanguage": ["fr"],
    "numberOfEmployees": "",
    "numberOfEmployeesDescription": "",
    "productionAreaSize": "",
    "numberOfProductionLines": "",
    "numberOfBuildings": "",
    "scopeAuditScopeDescription": "",
    "scopeAuditScopeDescription_en": "",
    "scopeCertificateScopeDescription": "",
    "scopeCertificateScopeDescription_en": "",
    "scopeProductGroupsDescription": "",
    "companyProfileAdditionalInformation": "",
    "companyProfileAdditionalInformation_en": "",
    "customerBrandedProducts": "no",
    "companyClaims": [],
    "exclusions": "no",
    "exclusionsDescription": "",
    "auditCanceled": "no",
    "certificateIsIssued": "no",
    "seasonalProduction": "no",
    "fullyOutsourcedProducts": "no",
    "tradedProductsBrokerActivity": "no",
    "partlyOutsourcedProcesses": "no",
    "companyStructureDecentralised": "no",
    "companyStructureMultiLocationProduction": "no",
    "companyStructureMultiLegalEntity": "no",
    "previousCertificationStandardVersion": ["food_8"],
    "otherStandardsCertification": "no",
    "geoIndication": "no",
    "fsma": "no",
    "logoRequirementsFulfilled": "yes",
}


def _matrix(canon: list[dict]) -> list[dict]:
    chapters = sorted({c["ch"] for c in canon}, key=lambda x: int(x))
    rows: list[dict] = []
    for ch in chapters:
        for sid in ("A", "B", "C", "D", "MAJOR", "KO", "NA"):
            rows.append({"type": "scoreCount", "levelId": "basic",
                         "chapterId": ch, "scoreId": sid, "count": 0})
    for ch in chapters:
        rows.append({"type": "chapterLevelPercentage", "levelId": "basic",
                     "chapterId": ch, "percentage": 0})
    return rows


def blank_report(company_name: str = "", company_coid: str = "") -> dict:
    canon = canonical()
    questions = {}
    vals = dict(DEFAULT_QUESTIONS)
    if company_name:
        vals["companyName"] = company_name
    if company_coid:
        vals["companyCoid"] = company_coid
    for k, v in vals.items():
        questions[k] = {"revision": "v1", "answer": v}
    scorings = {}
    for c in canon:
        scorings[c["uuid"]] = {
            "requirementUuid": c["uuid"],
            "requirementNo": c["no"],
            "isCorrectionRequired": False,
            "score": {},
            "answers": {
                "explanationText": "",
                "englishExplanationText": "",
                "note": "",
                "fieldAnswers": {},
            },
        }
    module = {
        "id": "food_8",
        "type": "recertification-audit",
        "isComplete": False,
        "isCanceled": False,
        "iterationType": "recertification-audit",
        "revision": "v2",
        "result": {
            "overall": {"level": "basic", "percent": 0, "id": "not_passed", "passed": False},
            "levels": [{"level": "basic", "percent": 0, "id": "not_passed", "passed": False}],
        },
        "matrixResult": _matrix(canon),
        "checklists": {
            "checklistFood8": {
                "id": "checklistFood8",
                "language": "fr",
                "koCount": 0,
                "majorCount": 0,
                "dCount": 0,
                "resultScorings": scorings,
                "previousScorings": {},
                "correctiveActions": {},
            }
        },
        "questions": questions,
        "auditors": {},
        "preAssessment": {},
        "participants": {},
        "productScopesAudit": [],
        "productScopesCertificate": [],
        "techScopesAudit": [],
        "techScopesCertificate": [],
        "processingStepsAudit": [],
        "processingStepsCertificate": [],
        "auditTimes": {"startDate": "", "endDate": "", "auditTimeInMinutes": 0},
        "certificate": {"certificateIsAllowed": False},
        "minimumAuditTimeInMinutes": 0,
        "maximumAuditTimeInMinutes": 0,
        "productScopesAuditForTimeCalculation": [],
        "processingStepsForTimeCalculation": [],
        "userHadLicence": False,
        "axpxSettings": {"reportLanguage": "fr", "certificateLanguage": "fr"},
    }
    return {
        "hash": "",
        "hashVersion2": "",
        "hashVersion3": "",
        "schemaVersion": "v1",
        "axpxVersion": "1.20.3",
        "moduleDefinitionVersion": "v1.9.42-axpx",
        "data": {
            "language": "fr",
            "autoSave": True,
            "axpxAuditType": "main-audit",
            "previousModules": {},
            "modules": {"food_8": module},
        },
    }
