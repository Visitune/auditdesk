#!/usr/bin/env python3
"""
ifs_rehash.py — Recompute the integrity hashes of an auditXpress `.ifs` report.

An `.ifs` file is UTF-8 JSON with this top-level shape:

    { "hash", "hashVersion2", "hashVersion3",
      "schemaVersion", "axpxVersion", "moduleDefinitionVersion",
      "data": { "language", "autoSave", "axpxAuditType",
                "previousModules", "modules": { ... } } }

auditXpress refuses to open a file whose hashes do not match `data.modules`.
The three hashes are produced by the npm library `object-hash` (SHA-1) with the
options {respectType: false, respectFunctionProperties: false}:

    hash          = objectHash( modules )                                  # V2
    hashVersion2  = objectHash({ modules: JSON.stringify(modules),         # V4
                                 axpxVersion })
    hashVersion3  = objectHash({ modules: modules, axpxVersion })          # V5

This module re-implements the exact `object-hash` serialization (verified
byte-for-byte against real reports) so no npm dependency is required.

Validation logic auditXpress applies on open (reproduced from its bundle):

    ok = ( hash == V2(modules) or V3(modules) or V1(modules) )
         and ( hashVersion3 present ? hashVersion3 == V5(modules, axpxVersion)
             : hashVersion2 present ? (hashVersion2 == V5 or == V4)
             : True )

So after ANY change to `data.modules` you MUST regenerate all three hashes
(call generate_file_hashes / rehash_file) or the file becomes unreadable.

CLI:
    python ifs_rehash.py report.ifs                 # rewrite in place
    python ifs_rehash.py report.ifs out.ifs         # write to out.ifs
    python ifs_rehash.py --check report.ifs         # verify only, no write
"""
from __future__ import annotations

import hashlib
import json
import sys


# --------------------------------------------------------------------------
# object-hash re-implementation
# --------------------------------------------------------------------------
# Faithful port of object-hash's typeHasher for JSON-safe values with the
# options used by auditXpress: respectType=False, respectFunctionProperties=False.
# Relevant defaults of object-hash that MUST be honored:
#   * unorderedObjects = True  -> object keys are SORTED before hashing
#   * unorderedArrays  = False -> arrays kept in order
#   * algorithm        = sha1, encoding = hex
# Writer formats (note: number/bool have NO trailing colon):
#   object -> "object:<N>:" then for each key: <key> ":" <value> ","
#   array  -> "array:<N>:" then each element
#   string -> "string:<utf16 length>:" then the raw string
#   number -> "number:<n>"          (n via JS Number.toString semantics)
#   bool   -> "bool:true" / "bool:false"
#   null   -> "Null"


def _utf16_len(s: str) -> int:
    """JS String.length counts UTF-16 code units (astral chars count as 2)."""
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def _js_number(n) -> str:
    """Mimic JavaScript Number.prototype.toString for the numeric values that
    occur in `.ifs` files (integers and simple decimals)."""
    if isinstance(n, bool):  # guard: bool is a subclass of int in Python
        raise TypeError("bool is not a number here")
    if isinstance(n, int):
        return str(n)
    # float: integers-as-float render without a decimal part in JS
    if n == int(n) and abs(n) < 1e21:
        return str(int(n))
    return repr(n)


class _Hasher:
    def __init__(self) -> None:
        self._parts: list[str] = []
        self._ctx: list = []  # for circular-reference detection (identity based)

    def _w(self, s: str) -> None:
        self._parts.append(s)

    def dispatch(self, v) -> None:
        if v is None:
            self._w("Null")
        elif isinstance(v, bool):
            self._w("bool:true" if v else "bool:false")
        elif isinstance(v, str):
            self._w("string:%d:" % _utf16_len(v))
            self._w(v)
        elif isinstance(v, (int, float)):
            self._w("number:" + _js_number(v))
        elif isinstance(v, list):
            self._w("array:%d:" % len(v))
            for e in v:
                self.dispatch(e)
        elif isinstance(v, dict):
            for i, o in enumerate(self._ctx):
                if o is v:
                    self.dispatch("[CIRCULAR:%d]" % i)
                    return
            self._ctx.append(v)
            keys = sorted(v.keys())  # unorderedObjects=True
            self._w("object:%d:" % len(keys))
            for k in keys:
                self.dispatch(k)
                self._w(":")
                self.dispatch(v[k])
                self._w(",")
        else:
            raise TypeError("Unhashable JSON type: %r" % type(v))

    def hexdigest(self) -> str:
        return hashlib.sha1("".join(self._parts).encode("utf-8")).hexdigest()


def object_hash(value) -> str:
    """SHA-1 object-hash of a JSON-safe value, matching auditXpress options."""
    h = _Hasher()
    h.dispatch(value)
    return h.hexdigest()


# --------------------------------------------------------------------------
# .ifs hash generation / validation
# --------------------------------------------------------------------------
def _compact_json(value) -> str:
    """Equivalent of JS JSON.stringify(value) with default (compact) separators."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def hash_v2(modules) -> str:
    return object_hash(modules)


def hash_v4(modules, axpx_version) -> str:
    return object_hash({"modules": _compact_json(modules), "axpxVersion": axpx_version})


def hash_v5(modules, axpx_version) -> str:
    return object_hash({"modules": modules, "axpxVersion": axpx_version})


def generate_file_hashes(doc: dict) -> dict:
    """Return the three hash strings that must sit at the top of `doc`.

    Mirrors auditXpress's generateFileHashes(). `doc` must have keys
    'data' (with 'modules') and 'axpxVersion'."""
    modules = doc["data"]["modules"]
    axpx = doc["axpxVersion"]
    return {
        "hash": hash_v2(modules),
        "hashVersion2": hash_v4(modules, axpx),
        "hashVersion3": hash_v5(modules, axpx),
    }


def apply_hashes(doc: dict) -> dict:
    """Recompute and write the three hashes into `doc` in place; return `doc`."""
    doc.update(generate_file_hashes(doc))
    return doc


def validate(doc: dict) -> bool:
    """Reproduce auditXpress's open-time integrity check."""
    modules = doc["data"]["modules"]
    axpx = doc["axpxVersion"]
    v2 = hash_v2(modules)
    main_ok = doc.get("hash") in (v2, object_hash(_compact_json(modules)))
    if doc.get("hashVersion3"):
        return main_ok and doc["hashVersion3"] == hash_v5(modules, axpx)
    if doc.get("hashVersion2"):
        return main_ok and doc["hashVersion2"] in (
            hash_v5(modules, axpx),
            hash_v4(modules, axpx),
        )
    return main_ok


# --------------------------------------------------------------------------
# File helpers
# --------------------------------------------------------------------------
def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save(doc: dict, path: str) -> None:
    """Write `doc` as an auditXpress-compatible `.ifs` (compact UTF-8 JSON).

    Always regenerates the hashes first so the output is guaranteed valid."""
    apply_hashes(doc)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"), ensure_ascii=False)


def rehash_file(in_path: str, out_path: str | None = None) -> dict:
    doc = load(in_path)
    save(doc, out_path or in_path)
    return {"hash": doc["hash"], "hashVersion2": doc["hashVersion2"], "hashVersion3": doc["hashVersion3"]}


def _main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    flags = {a for a in argv if a.startswith("--")}
    if not args:
        print(__doc__)
        return 2
    if "--check" in flags:
        doc = load(args[0])
        ok = validate(doc)
        print("VALID" if ok else "INVALID", args[0])
        return 0 if ok else 1
    in_path = args[0]
    out_path = args[1] if len(args) > 1 else None
    res = rehash_file(in_path, out_path)
    print("Rehashed ->", out_path or in_path)
    for k, v in res.items():
        print("  %-13s %s" % (k, v))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
