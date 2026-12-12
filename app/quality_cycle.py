"""Local evaluation ledger. Scores are anchored reviews, never provider usage counters."""
import hashlib
import json
import re
from pathlib import Path

# Full credit only for directly inspected, matching evidence. Visual grades use
# 0..4 (absent, major errors, approximation, minor errors, matched). Other
# checks are binary. None preserves an explicit evidence gap.
VISUAL = ("massing", "openings", "entry_circulation", "terrace_roof", "material_detail")
CATEGORIES = {
    "model": VISUAL + ("opening_geometry", "assembly_contacts", "circulation_seam", "editable_hierarchy"),
    "stability": ("local_edit", "keep", "interruption_recovery", "no_duplicate_commit"),
    "delivery": ("native_reopen", "actual_download"),
    "novice": ("first_setup", "unaided_iteration"),
}
RUBRIC = {name: 8 if name in VISUAL else 5 for items in CATEGORIES.values() for name in items}
SHA = re.compile(r"[0-9a-f]{64}")


def _evidence(folder, entry):
    path = entry.get("file")
    if not isinstance(path, str) or not path or Path(path).is_absolute() or ":" in path or ".." in Path(path).parts:
        raise ValueError("Expected a relative evidence file")
    f = folder / path
    if (not f.resolve().is_relative_to(folder) or f.is_symlink() or not f.is_file() or not f.stat().st_size
            or hashlib.sha256(f.read_bytes()).hexdigest() != entry.get("sha256")):
        raise ValueError("Missing or changed evidence: " + path)


def score(record, folder):
    """Points actually demonstrated, plus untested weight. Never renormalize."""
    folder = Path(folder).resolve()
    rows = record["criteria"]
    if set(rows) != set(RUBRIC):
        raise ValueError("Record every criterion, including untested ones")
    evidence = record.get("evidence", {})
    for entry in evidence.values():
        _evidence(folder, entry)
    references = {v["sha256"] for v in evidence.values() if v.get("role") == "reference"}
    captures = {v["sha256"] for v in evidence.values() if v.get("role") == "model_view"}
    if references & captures:
        raise ValueError("The reference cannot double as a native model capture")
    if references and record.get("source_sha256") not in references:
        raise ValueError("Case source must be bound to its actual reference file")
    grades = {}
    unresolved, failures, deductions = [], [], []
    for key, maximum in RUBRIC.items():
        row = rows[key]
        if not isinstance(row.get("note"), str) or not row["note"].strip() or "grade" not in row:
            raise ValueError("Missing observation for " + key)
        grade = row["grade"]
        if grade is None:
            grades[key] = None
            unresolved.append(key)
            continue
        refs = row.get("proof")
        if not isinstance(refs, list) or not refs or any(r not in evidence for r in refs):
            raise ValueError("Missing proof for " + key)
        if type(grade) is not int or not 0 <= grade <= (4 if key in VISUAL else 1):
            raise ValueError("Invalid grade for " + key)
        if key in VISUAL and not {"reference", "model_view"}.issubset({evidence[r].get("role") for r in refs}):
            raise ValueError("Visual grades need a reference and an actual model view")
        points = grade * 2 if key in VISUAL else grade * 5
        grades[key] = points
        if points == 0:
            failures.append(key)
        if points < maximum:
            deductions.append((maximum-points, key))
    totals = {}
    for category, keys in CATEGORIES.items():
        totals[category] = {
            "earned": sum(grades[k] or 0 for k in keys),
            "weight": sum(RUBRIC[k] for k in keys),
            "unseen": sum(RUBRIC[k] for k in keys if grades[k] is None),
        }
    earned = sum(v["earned"] for v in totals.values())
    unseen = sum(v["unseen"] for v in totals.values())
    blockers = []
    if record.get("mode") != "first_use" or record.get("held_out") is not True:
        blockers.append("calibration_only")
    if record.get("independent_review") is not True:
        blockers.append("needs_independent_review")
    if record.get("assisted") is not False:
        blockers.append("not_unaided")
    for key in ("blind_review", "client_trace", "provider_receipt"):
        if not any(e.get("role") == key for e in evidence.values()):
            blockers.append("missing_" + key)
    if failures:
        blockers.append("failed_checks")
    if unseen:
        blockers.append("unknown_checks")
    if totals["model"]["earned"] < 50 or earned < 85 or any(
            grades[k] is not None and grades[k] < 4 for k in VISUAL):
        blockers.append("below_target")
    verdict = "FAIL" if failures or (not unseen and "below_target" in blockers) else "PARTIAL" if blockers else "PASS"
    return dict(verdict=verdict, demonstrated=earned, unseen=unseen, categories=totals,
                points=grades, failed=failures, untested=unresolved, blockers=blockers,
                ranked_gaps=[k for _, k in sorted(deductions, reverse=True)])


def cohort(runs):
    """One frozen candidate, five independent newcomers, two distinct unseen tasks each.
    Supplied runs are all attempts from the preregistered batch, never a best-of sample.
    """
    blocked, users, sources, receipts, seen, views = [], {}, set(), set(), set(), set()
    build_route = None
    for row, folder in runs:
        result = score(row, folder)
        if result["verdict"] != "PASS":
            blocked.append("incomplete_or_failed_trial")
        for name in ("build_sha256","source_sha256","session_sha256"):
            if not SHA.fullmatch(str(row.get(name,""))):
                raise ValueError("Missing trial identity: " + name)
        identity = (row["build_sha256"],row.get("route"))
        if build_route is None:
            build_route = identity
        if identity != build_route or not identity[1]:
            blocked.append("mixed_build_or_route")
        user = row.get("tester")
        tasks = users.setdefault(user, [])
        if not user or row["source_sha256"] in tasks or row["session_sha256"] in seen:
            blocked.append("repeated_trial")
        seen.add(row["session_sha256"])
        captures = {e["sha256"] for e in row["evidence"].values() if e.get("role")=="model_view"}
        if captures & views:
            blocked.append("reused_model_view")
        views.update(captures)
        for role in ("client_trace","provider_receipt"):
            ids = {e["sha256"] for e in row["evidence"].values() if e.get("role")==role}
            if ids & receipts:
                blocked.append("reused_receipt")
            receipts.update(ids)
        tasks.append(row["source_sha256"])
        sources.add(row["source_sha256"])
    if len(users) < 5 or len(sources) < 3 or any(len(set(t)) < 2 for t in users.values()):
        blocked.append("insufficient_first_use_coverage")
    return {"verdict":"HOLD" if blocked else "READY_FOR_LOCAL_REVIEW", "trials":len(runs),
            "testers":len(users), "sources":len(sources), "blockers":sorted(set(blocked))}


def main():
    import sys
    files = [Path(p).resolve() for p in sys.argv[1:]]
    if not files:
        raise SystemExit("Provide one case.json or all consecutive trials in a batch")
    data = [(json.loads(p.read_text(encoding="utf-8")),p.parent) for p in files]
    print(json.dumps(score(*data[0]) if len(data)==1 else cohort(data),ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
