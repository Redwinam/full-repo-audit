import fnmatch

from .schema import CHECKS, QUALITY_DIMENSIONS, STATES, new_quality_review, now, unit
from .storage import atomic_json


def as_list(value):
    return [value] if isinstance(value, str) else list(value or [])


def apply_ops(ledger, findings, ops):
    """Record review progress from JSON operations; any invalid operation aborts the whole batch."""
    units = {u["id"]: u for u in ledger["units"]}
    records = {f["id"]: f for f in findings["findings"]}
    applied = {}

    def fail(index, message):
        raise ValueError(f"operation {index + 1}: {message}")

    def set_status(record, op, index):
        status = op.get("status", "reviewed")
        if status not in STATES:
            fail(index, f"invalid status {status}")
        record["status"] = status
        if "evidence" in op:
            record["evidence"] = as_list(op["evidence"])
        for key in ("reason", "impact", "unblock"):
            if key in op:
                record[key] = op[key]

    for index, op in enumerate(ops):
        kind = op.get("op")
        if kind == "unit":
            surface = op.get("surface")
            if surface not in CHECKS or not op.get("label"):
                fail(index, "unit needs a known surface and a label")
            record = units.get(op.get("id") or f"{surface}:{op['label']}")
            if record is None:
                record = unit(surface, op["label"], as_list(op.get("sources")))
                if op.get("id"):
                    record["id"] = op["id"]
                ledger["units"].append(record)
                units[record["id"]] = record
            elif "sources" in op:
                record["sources"] = as_list(op["sources"])
            for key in ("depends_on", "notes"):
                if key in op:
                    record[key] = op[key]
            for name in as_list(op.get("checks")):
                record["checks"].setdefault(name, {"status": "pending", "evidence": []})
        elif kind == "review":
            targets = as_list(op.get("units") or op.get("unit"))
            if not targets:
                fail(index, "review needs unit or units")
            for unit_id in targets:
                record = units.get(unit_id) or fail(index, f"unknown unit {unit_id}")
                names = list(record["checks"]) if op.get("checks", "all") == "all" else as_list(op["checks"])
                for name in names:
                    set_status(record["checks"].get(name) or fail(index, f"{unit_id} has no check {name}"), op, index)
                for key in ("batch_id", "finding_ids"):
                    if key in op:
                        record[key] = op[key]
        elif kind == "classify":
            patterns = as_list(op.get("pattern") or op.get("paths"))
            matched = [u for u in ledger["units"] if u["surface"] == "file"
                       and any(fnmatch.fnmatchcase(u["sources"][0], pattern) for pattern in patterns)]
            if not matched:
                fail(index, f"no file units match {patterns}")
            for record in matched:
                set_status(record["checks"]["classification"], op, index)
        elif kind == "surface":
            if op.get("surface") not in CHECKS:
                fail(index, "unknown surface")
            record = ledger["surfaces"][op["surface"]]
            if op.get("status", "complete") not in {"pending", "complete", "not_applicable", "unreviewable"}:
                fail(index, "invalid discovery status")
            record["status"] = op.get("status", "complete")
            for key in ("evidence", "reason", "impact", "unblock"):
                if key in op:
                    record[key] = as_list(op[key]) if key == "evidence" else op[key]
        elif kind == "finding":
            fields = {k: v for k, v in op.items() if k != "op"}
            if not fields.get("id"):
                fail(index, "finding needs an id")
            record = records.get(fields["id"])
            if record is None:
                record = {"depends_on": [], "history": [], "locations": []}
                findings["findings"].append(record)
                records[fields["id"]] = record
            record.update(fields)
        elif kind == "quality":
            dimension = op.get("dimension")
            if dimension not in QUALITY_DIMENSIONS:
                fail(index, "unknown quality dimension")
            record = ledger.setdefault("quality_review", new_quality_review())[dimension]
            if "status" in op:
                set_status(record, op, index)
            elif "evidence" in op:
                record["evidence"] = as_list(op["evidence"])
            for unit_id in as_list(op.get("add_unit_ids")):
                if unit_id not in units:
                    fail(index, f"unknown unit {unit_id}")
                if unit_id not in record["unit_ids"]:
                    record["unit_ids"].append(unit_id)
        elif kind == "resolve":
            record = records.get(op.get("finding")) or fail(index, f"unknown finding {op.get('finding')}")
            record["resolution"] = {k: v for k, v in op.items() if k not in {"op", "finding"}}
        else:
            fail(index, f"unknown op {kind!r}")
        applied[kind] = applied.get(kind, 0) + 1
    # Keep the quality matrix consistent with the catalog so agents never maintain both directions by hand.
    if ledger.get("quality_contract_version") == 1:
        for dimension, review in ledger["quality_review"].items():
            review["finding_ids"] = [f["id"] for f in findings["findings"] if f.get("status") == "confirmed"
                                     and dimension in (f.get("quality_dimensions") or [])]
            for f in findings["findings"]:
                if f["id"] in review["finding_ids"]:
                    review["unit_ids"].extend(u for u in f.get("unit_ids", []) if u not in review["unit_ids"])
    return applied


def close_audit(state, ledger, result):
    if ledger["config"].get("mode") != "audit-then-fix":
        raise ValueError("close-audit applies only to audit-then-fix mode")
    if result["status"] == "in_progress":
        return result
    ledger["audit_closed"] = {"at": now(), "status": result["status"], "head": ledger["snapshot"].get("head"),
                              "fingerprint": ledger["snapshot"].get("fingerprint")}
    atomic_json(state / "ledger.json", ledger)
    atomic_json(state / "coverage-audit.json", result)
    return {**result, "phase": "fix", "next_action": "Audit closed; fix confirmed findings and record each with resolve"}
