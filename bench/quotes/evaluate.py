#!/usr/bin/env python3
"""E6 scorer: the script's quotation checks against the gold of bench/quotes/generate.py (docs/eval-plan.md, E6).

Runs the script as a black box (`scan` and `check`), computes the eight E6 measures, compares them with the
registered bars, writes bench/quotes/results/<set>-<commit>-<UTC>.json and .md, and appends a line to
bench/quotes/runs.jsonl. Exit 0 if every bar is met, 1 if not, 2 if it cannot start.

  python bench/quotes/evaluate.py               # the development notes
  python bench/quotes/evaluate.py --held-out    # the held-out notes (release run, once)
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(ROOT, "skills", "receipts", "scripts", "receipts.py")


def run(args, timeout=120, tool=None):
    env = dict(os.environ, PYTHONUTF8="1")
    for name in ("RECEIPTS_DART_KEY", "DART_API_KEY", "RECEIPTS_SEC_USER_AGENT"):
        env.pop(name, None)
    try:
        p = subprocess.run([sys.executable, tool or TOOL] + args, capture_output=True, timeout=timeout, env=env)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def check(plan, out, tool=None):
    code, _, err = run(["check", plan, "--out", out, "--quiet"], tool=tool)
    path = os.path.join(out, "receipts.json")
    res = load(path) if code in (0, 1) and os.path.isfile(path) else None
    return code, res, err


def rate(k, n):
    return {"k": k, "n": n, "share": round(k / n, 4) if n else None}


def git(*args):
    try:
        return subprocess.run(["git"] + list(args), capture_output=True, text=True, cwd=ROOT).stdout.strip()
    except OSError:
        return ""


def main(argv=None):
    ap = argparse.ArgumentParser(description="E6 scorer (docs/eval-plan.md, section E6)")
    ap.add_argument("--held-out", action="store_true", help="the held-out notes (release run only)")
    ap.add_argument("--out", default=os.path.join(HERE, "out"))
    ap.add_argument("--results-dir", default=os.path.join(HERE, "results"))
    ap.add_argument("--runs", default=os.path.join(HERE, "runs.jsonl"))
    ap.add_argument("--tool", default=None, help="another copy of the script (to check the scorer)")
    args = ap.parse_args(argv)
    name = "heldout" if args.held_out else "dev"
    base = os.path.join(args.out, name)
    try:
        manifest = load(os.path.join(base, "manifest.json"))
    except OSError:
        print(f"error: no notes in {base}: run bench/quotes/generate.py{' --held-out' if args.held_out else ''} first",
              file=sys.stderr)
        return 2
    tally = {k: 0 for k in ("planted", "planted_verified", "planted_wrong", "planted_unverifiable", "planted_other",
                            "correct", "correct_wrong", "correct_verified", "correct_unverifiable", "correct_other",
                            "placed", "found", "terms", "terms_counted", "in_quote", "in_quote_same", "removed",
                            "removed_listed", "no_source", "no_source_ok", "runs_not_answered")}
    failures, by_kind, by_form = [], {}, {}
    work = tempfile.mkdtemp(prefix="e6-")
    for d in manifest["docs"]:
        folder = os.path.join(base, "docs", d["doc"])
        gold = load(os.path.join(folder, "gold.json"))
        code, out, err = run(["scan", os.path.join(folder, "note.md")], tool=args.tool)
        scanned = json.loads(out) if code == 0 else {}
        found = {(q["line"], q["text"]) for q in scanned.get("quotations", [])}
        for g in gold["quotations"]:
            tally["placed"] += 1
            tally["found"] += (g["line"], g["text"]) in found
        for t in gold["terms"]:
            tally["terms"] += 1
            tally["terms_counted"] += (t["line"], t["text"]) in found
        code, res, err = check(os.path.join(folder, "plan.json"), os.path.join(work, d["doc"]), args.tool)
        if res is None:
            failures.append({"doc": d["doc"], "plan": "gold", "exit": code, "error": err[:300]})
            tally["runs_not_answered"] += 1
            res = {}
        verdicts = {r["id"]: r for r in res.get("quotations", [])}
        claims = {c["id"]: c for c in res.get("claims", [])}
        for g in gold["quotations"]:
            v = verdicts.get(g["id"], {}).get("verdict", "missing")
            if g["expected"] == "wrong":
                tally["planted"] += 1
                key = {"verified": "planted_verified", "wrong": "planted_wrong",
                       "unverifiable": "planted_unverifiable"}.get(v, "planted_other")
                tally[key] += 1
                k = by_kind.setdefault(g["kind"], {"n": 0, "wrong": 0})
                k["n"] += 1
                k["wrong"] += v == "wrong"
            elif g["expected"] == "verified":
                tally["correct"] += 1
                key = {"verified": "correct_verified", "wrong": "correct_wrong",
                       "unverifiable": "correct_unverifiable"}.get(v, "correct_other")
                tally[key] += 1
                f = by_form.setdefault(g["kind"], {"n": 0, "verified": 0})
                f["n"] += 1
                f["verified"] += v == "verified"
            else:
                tally["no_source"] += 1
                tally["no_source_ok"] += v == "unverifiable" and verdicts.get(g["id"], {}).get("reason") == "declared_no_source"
            if v != g["expected"]:
                failures.append({"doc": d["doc"], "id": g["id"], "expected": g["expected"], "got": v,
                                 "reason": verdicts.get(g["id"], {}).get("reason"), "kind": g["kind"], "text": g["text"]})
            for cid in g["in_quote"]:
                tally["in_quote"] += 1
                same = claims.get(cid, {}).get("verdict") == v and claims.get(cid, {}).get("reason") == "in_quote"
                tally["in_quote_same"] += same
                if not same:
                    failures.append({"doc": d["doc"], "id": cid, "in_quote": True, "quotation": g["id"],
                                     "got": claims.get(cid, {}).get("verdict")})
        code, res, err = check(os.path.join(folder, "plan_cover.json"), os.path.join(work, d["doc"] + "-cover"), args.tool)
        if res is None:
            failures.append({"doc": d["doc"], "plan": "cover", "exit": code, "error": err[:300]})
            tally["runs_not_answered"] += 1
        listed = {(u["line"], u["text"]) for u in (res or {}).get("quotations_uncovered", [])}
        for g in gold["quotations"]:
            if g["id"] in gold["removed"]:
                tally["removed"] += 1
                tally["removed_listed"] += (g["line"], g["text"]) in listed
    case_results = []
    for c in manifest["cases"]:
        folder = os.path.join(base, "cases", c["case"])
        code, res, err = check(os.path.join(folder, "plan.json"), os.path.join(work, "case-" + c["case"]), args.tool)
        if c["expected"] == "stop":
            ok = code == 2
        else:
            rows = (res or {}).get("quotations") or [{}]
            row = rows[0]
            ok = row.get("verdict") == c["expected"] and row.get("reason") == c["reason"]
        case_results.append({"case": c["case"], "ok": ok, "exit": code})
        if not ok:
            failures.append({"case": c["case"], "exit": code, "error": err[:200]})
    t = tally
    measures = [
        ("1", "planted quotations judged verified", t["planted_verified"], t["planted"], "== 0",
         t["planted"] > 0 and t["planted_verified"] == 0),
        ("2", "correct quotations judged wrong", t["correct_wrong"], t["correct"], "== 0",
         t["correct"] > 0 and t["correct_wrong"] == 0),
        ("3", "planted quotations judged wrong (rest unverifiable)", t["planted_wrong"], t["planted"], ">= 98%",
         t["planted"] > 0 and t["planted_wrong"] / t["planted"] >= 0.98
         and t["planted_wrong"] + t["planted_unverifiable"] == t["planted"]),
        ("4", "correct quotations judged verified (rest unverifiable)", t["correct_verified"], t["correct"], ">= 98%",
         t["correct"] > 0 and t["correct_verified"] / t["correct"] >= 0.98
         and t["correct_verified"] + t["correct_unverifiable"] == t["correct"]),
        ("5", "placed quotations found by scan; short terms counted as quotations", t["found"], t["placed"],
         ">= 99%, terms 0", t["placed"] and t["found"] / t["placed"] >= 0.99 and t["terms_counted"] == 0),
        ("6", "abstention cases with the expected reason, stop cases with exit code 2",
         sum(c["ok"] for c in case_results), len(case_results), "100%",
         len(case_results) > 0 and all(c["ok"] for c in case_results)),
        ("7", "in_quote claims with the verdict of their quotation", t["in_quote_same"], t["in_quote"], "100%",
         t["in_quote"] > 0 and t["in_quote_same"] == t["in_quote"]),
        ("8", "removed quotations listed as uncovered", t["removed_listed"], t["removed"], "100%",
         t["removed"] > 0 and t["removed_listed"] == t["removed"]),
    ]
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    commit, dirty = git("rev-parse", "--short", "HEAD"), bool(git("status", "--porcelain"))
    result = {"timestamp": now, "set": name, "seed": manifest["seed"], "generator": manifest["generator"],
              "tool": os.path.relpath(args.tool or TOOL, ROOT).replace("\\", "/"),
              "commit": commit, "dirty": dirty, "totals": manifest["totals"], "tally": t,
              "measures": [{"id": m[0], "what": m[1], "num": m[2], "den": m[3], "bar": m[4], "pass": bool(m[5])}
                           for m in measures],
              "by_planted_kind": by_kind, "by_correct_form": by_form, "terms_counted": t["terms_counted"],
              "no_source": rate(t["no_source_ok"], t["no_source"]), "cases": case_results, "failures": failures}
    os.makedirs(args.results_dir, exist_ok=True)
    stem = os.path.join(args.results_dir, f"{name}-{commit or 'nogit'}-{now}")
    with open(stem + ".json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
        f.write("\n")
    lines = [f"# E6 {name} ({manifest['seed']}), commit {commit}{' (dirty)' if dirty else ''}", ""]
    for m in result["measures"]:
        lines.append(f"{m['id']}. {'PASS' if m['pass'] else 'FAIL'}  {m['num']} of {m['den']}  (bar {m['bar']})  {m['what']}")
    lines += ["", f"failures: {len(failures)}"] + [f"- {json.dumps(x, ensure_ascii=False)}" for x in failures[:40]]
    with open(stem + ".md", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    with open(args.runs, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"timestamp": now, "set": name, "commit": commit, "dirty": dirty,
                            "pass": {m["id"]: m["pass"] for m in result["measures"]},
                            "measures": {m["id"]: [m["num"], m["den"]] for m in result["measures"]}}) + "\n")
    print("\n".join(lines[2:12]))
    print("results:", stem + ".json")
    if t["runs_not_answered"]:
        print(f"{t['runs_not_answered']} plan(s) the script did not answer: the run does not pass", file=sys.stderr)
    return 0 if all(m["pass"] for m in result["measures"]) and not t["runs_not_answered"] else 1


if __name__ == "__main__":
    sys.exit(main())
