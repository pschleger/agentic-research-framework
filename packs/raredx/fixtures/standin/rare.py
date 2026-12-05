#!/usr/bin/env python3
"""Stand-in for the site's script, tools/rare.sh, for the pack's fixtures: its
`check <unit> <file>`, run from the top of the clone, which sends nothing.

It answers as the real check does where the checker depends on it: exit 1
`no such unit here` when the clone holds no state file for the unit; exit 2
`REFUSED: the saved unit ...` when the saved unit cannot be read back (its
passage does not hash to the sha256 the desk gave); exit 1 `REFUSED: <why>.
Nothing was sent; ...` for an answer it refuses; exit 0 `the answer is well
formed for a <kind> unit`. Its rules are a smaller copy of the real one's:
one strict JSON document (no key twice, no NaN); each kind's fields and
lists; every span's quote the passage's bytes at its offsets; a LINK id of a
prefix the mention's kind takes; a direction only on a gene's causes claim;
a REVIEW slot on a claim result A or B makes; a VERIFY quote inside the
sentence it names; a READ quote inside the paper's text. It reads no id
table, and unlike the real one writes no `.sent.json`: a fixture's files stay
as they are.
"""
import hashlib
import json
import os
import re
import subprocess
import sys

IDS = {"CHEMBL": r"CHEMBL[0-9]{1,9}", "UNII": r"[A-Z0-9]{10}", "RXCUI": r"[0-9]{1,8}",
       "HGNC": r"[0-9]{1,6}", "UNIPROT": r"[A-Z][0-9][A-Z0-9]{3}[0-9]", "MONDO": r"[0-9]{7}",
       "ORPHA": r"[0-9]{1,7}", "HP": r"[0-9]{7}", "ENSEMBL": r"ENS[GTP][0-9]{11}",
       "REACTOME": r"R-HSA-[0-9]{1,8}", "GO": r"[0-9]{7}"}
EXPECT = {"disease": ["MONDO", "ORPHA"], "drug": ["CHEMBL", "UNII", "RXCUI"],
          "target": ["UNIPROT"], "pathway": [], "phenotype": ["HP"]}
GENE = ["HGNC", "UNIPROT", "ENSEMBL"]
CLAIM = {"subject", "relation", "object", "effect", "organism", "study", "spans", "n_subjects",
         "potency", "direction", "study_id"}
RELATIONS = ["inhibits", "activates", "binds", "modulates", "treats", "associated_with", "causes"]
EFFECTS = ["positive", "negative", "null", "unclear"]
VF = ["increases_activity", "increases_amount", "decreases", "binds_no_direction", "mixed",
      "no_effect", "not_stated"]
EVIDENCE = ["human_patients", "human_cells", "animal", "computational", "review_restating"]
RD = ["type", "subject", "object", "effect", "evidence", "section", "quotes"]


class No(Exception):
    pass


def isid(v, prefixes=None):
    m = re.fullmatch(r"([A-Z]+):(.+)", v) if isinstance(v, str) else None
    return bool(m) and m.group(1) in IDS and re.fullmatch(IDS[m.group(1)], m.group(2)) \
        is not None and (prefixes is None or m.group(1) in prefixes)


def strict(raw):
    def pairs(kv):
        o = {}
        for k, x in kv:
            if k in o:
                raise No("the key %s is there twice" % k)
            o[k] = x
        return o

    def const(c):
        raise No("the answer is not strict JSON (%s)" % c)
    if not raw or len(raw) > 131072:
        raise No("the answer is one JSON document of 1 to 32768 bytes")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=const)
    except No:
        raise
    except (UnicodeDecodeError, ValueError) as e:
        raise No("the answer is not strict JSON (%s)" % str(e)[:80])


def span(s, b, at):
    if not (isinstance(s, dict) and set(s) == {"start", "end", "quote"}
            and type(s["start"]) is int and type(s["end"]) is int and isinstance(s["quote"], str)):
        raise No(at + " must be {start, end, quote}")
    if not 0 <= s["start"] < s["end"] <= len(b):
        raise No(at + " is outside the unit's passage")
    if s["quote"].encode("utf-8") != b[s["start"]:s["end"]]:
        raise No(at + ".quote is not the passage's bytes at start..end (tools/rare.sh span "
                 "finds them)")


def link(v, b, g):
    if not isinstance(v, dict) or set(v) != {"id"}:
        raise No("$ must be {id}")
    if not isid(v["id"]):
        raise No("$.id takes an id PREFIX:local")
    if v["id"].split(":")[0] not in EXPECT[g["expect"]]:
        raise No("a %s takes an id of %s" % (g["expect"], ", ".join(EXPECT[g["expect"]])))


def extract(v, b, g):
    if not isinstance(v, dict) or set(v) != {"claims"} or not isinstance(v["claims"], list) \
            or len(v["claims"]) > 12:
        raise No("$ must be {claims}, at most 12")
    for i, c in enumerate(v["claims"]):
        at = "$.claims[%d]" % i
        if not isinstance(c, dict) or not set(c) <= CLAIM or not {
                "subject", "relation", "object", "effect", "organism", "study", "spans"} <= set(c):
            raise No(at + " has a missing field or a field that is not listed")
        if not isid(c["subject"]) or not isid(c["object"]):
            raise No(at + ".subject and .object take ids")
        if c["relation"] not in RELATIONS or c["effect"] not in EFFECTS:
            raise No(at + ".relation or .effect is not one of the list")
        if not isinstance(c["spans"], list) or not 1 <= len(c["spans"]) <= 4:
            raise No(at + ".spans takes 1 to 4 items")
        for j, s in enumerate(c["spans"]):
            span(s, b, "%s.spans[%d]" % (at, j))
        d = c.get("direction")
        if d is not None:
            if c["relation"] != "causes" or c["subject"].split(":")[0] not in GENE:
                raise No("claims[%d].direction is only for a causes claim whose subject is a gene "
                         "or protein id" % i)
            if d.get("value") != "unclear":
                if "span" not in d:
                    raise No("claims[%d].direction.span is missing" % i)
                span(d["span"], b, "%s.direction.span" % at)
            elif "span" in d:
                raise No("claims[%d].direction: unclear takes no span" % i)


def review(v, b, g):
    if not isinstance(v, dict) or set(v) != {"verdicts"} or not isinstance(v["verdicts"], list) \
            or not 1 <= len(v["verdicts"]) <= 64:
        raise No("$ must be {verdicts}, 1 to 64")
    pairs = {"%s|%s" % (c["subject"], c["object"]) for x in ("a", "b")
             for c in g["results"][x]["claims"]}
    for i, x in enumerate(v["verdicts"]):
        at = "$.verdicts[%d]" % i
        if not isinstance(x, dict) or not {"slot", "choice"} <= set(x) \
                or not set(x) <= {"slot", "choice", "spans"}:
            raise No(at + " must be {slot, choice, spans}")
        m = re.fullmatch(r"claims\[(.+)\]\.(present|relation|effect|organism|study|n_subjects|"
                         r"study_id|potency|direction)", str(x["slot"]))
        if not m:
            raise No(at + ".slot must match claims[<subject>|<object>].<field>")
        if m.group(1) not in pairs:
            raise No("%s names a claim neither result makes" % x["slot"])
        if x["choice"] not in ("a", "b", "none"):
            raise No(at + ".choice must be one of a, b, none")
        spans = x.get("spans", [])
        if not isinstance(spans, list) or len(spans) > 4:
            raise No(at + ".spans takes 0 to 4 items")
        for j, s in enumerate(spans):
            span(s, b, "%s.spans[%d]" % (at, j))


def verify(v, b, g):
    if not isinstance(v, dict) or any(k not in ("relation", "evidence", "quotes", "population")
                                      for k in v):
        raise No("the answer is {relation, evidence, quotes, population}, and no other field")
    if v.get("relation") not in VF:
        raise No("relation must be one of " + ", ".join(VF))
    qs = v.get("quotes") or []
    if v["relation"] == "not_stated":
        if qs or "evidence" in v:
            raise No("not_stated takes no quotes and no evidence")
        return
    if v.get("evidence") not in EVIDENCE or not isinstance(qs, list) or not 1 <= len(qs) <= 3:
        raise No("evidence must be one of the list, and quotes 1 to 3")
    lines = b.decode("utf-8").split("\n")
    for i, q in enumerate(qs):
        if not isinstance(q, dict) or set(q) != {"sid", "quote"} or not isinstance(q["quote"], str):
            raise No("quotes[%d] must be {sid, quote}" % i)
        if not 8 <= len(q["quote"]) <= 400:
            raise No("quotes[%d].quote must be 8 to 400 characters" % i)
        head = "[%s] " % q["sid"]
        line = next((x for x in lines if x.startswith(head)), None)
        if line is None:
            raise No("quotes[%d].sid names no sentence of this unit" % i)
        if q["quote"] not in line[len(head):]:
            raise No("quotes[%d].quote is not word for word in sentence %s" % (i, q["sid"]))


def collapse(x):
    return re.sub(r"\s+", " ", x).strip()


def read(v, b, g, paper):
    if not isinstance(v, dict) or list(v) != ["claims"] or not isinstance(v["claims"], list) \
            or len(v["claims"]) > 30:
        raise No('the answer is {"claims": [...]}, at most 30, and no other field')
    for i, c in enumerate(v["claims"]):
        if not isinstance(c, dict) or set(c) != set(RD):
            raise No("claims[%d] must be exactly %s" % (i, ", ".join(RD)))
        if not isid(c["subject"]) or not isid(c["object"]):
            raise No("claims[%d].subject and .object take ids" % i)
        if not isinstance(c["quotes"], list) or not 1 <= len(c["quotes"]) <= 3:
            raise No("claims[%d].quotes must be a list of 1 to 3 strings" % i)
        for j, q in enumerate(c["quotes"]):
            if not isinstance(q, str) or not 20 <= len(q) <= 400:
                raise No("claims[%d].quotes[%d] must be 20 to 400 characters" % (i, j))
    if paper is None:
        raise No("fetch the paper first: tools/rare.sh paper %s" % g["id"])
    for i, c in enumerate(v["claims"]):
        for j, q in enumerate(c["quotes"]):
            if collapse(q) not in collapse(paper):
                raise No("claims[%d].quotes[%d] is not word for word in the paper" % (i, j))


def stop(msg, code=1):
    print(msg, file=sys.stderr)
    sys.exit(code)


def main(args):
    if len(args) != 3 or args[0] != "check":
        stop("the stand-in script knows check <unit> <file>")
    uid, src = args[1], args[2]
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                          text=True).stdout.strip()
    state = os.path.join(root, ".pnp", "raredx")
    if not re.fullmatch(r"U-[0-9a-f]{16}", uid) or not os.path.isfile(
            os.path.join(state, uid + ".json")):
        stop("no such unit here: %s (run: tools/rare.sh next)" % uid)
    try:
        d = json.load(open(os.path.join(state, uid + ".json"), encoding="utf-8"))
        g = d["gap"]
        b = b"" if g["kind"] == "read" else open(os.path.join(state, uid + ".passage.txt"),
                                                  "rb").read()
        want = (g["texts"][0]["passage_sha256"] if g["kind"] == "verify"
                else None if g["kind"] == "read" else g["passage_sha256"])
    except Exception:
        stop("REFUSED: the saved unit %s cannot be read back. Give it back: tools/rare.sh "
             "release %s other" % (uid, uid), 2)
    if want is not None and hashlib.sha256(b).hexdigest() != want:
        stop("REFUSED: the saved unit %s is not well formed (the passage is not the text its "
             "sha256 names). Give it back: tools/rare.sh release %s other" % (uid, uid), 2)
    try:
        raw = open(src, "rb").read()
    except OSError:
        stop("REFUSED: cannot read %s. Nothing was sent." % src)
    try:
        v = strict(raw)
        kind = g["kind"]
        if kind == "read":
            p = os.path.join(state, uid + ".paper.txt")
            read(v, b, g, open(p, encoding="utf-8").read() if os.path.isfile(p) else None)
        else:
            {"link": link, "extract": extract, "review": review, "verify": verify}[kind](v, b, g)
    except No as e:
        stop("REFUSED: %s. Nothing was sent; the lease is still yours: fix the answer and run "
             "this again." % e)
    print("the answer is well formed for a %s unit" % g["kind"])


if __name__ == "__main__":
    main(sys.argv[1:])
