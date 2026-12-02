from .schema import FINDING_KINDS, QUALITY_DIMENSIONS, RESOLUTIONS, STATES


def validate_findings(ledger, findings, units, saved, id_set, reviewed_units, closed, errors, gaps, warnings, require, filled, strings, evidence, limitation):
    require(findings.get("schema_version") == 1, "Unsupported findings schema_version")
    records = findings.get("findings", [])
    finding_ids = [f["id"] for f in records]
    require(len(finding_ids) == len(set(finding_ids)), "Duplicate finding IDs")
    confirmed_text = ("trigger", "impact", "root_cause", "counterevidence", "recommendation")
    remediation = {r: 0 for r in (*RESOLUTIONS, "unresolved")}
    for f in records:
        ref, status = f["id"], f.get("status")
        require(filled(ref) and filled(f.get("title")), f"{ref}: id and title required")
        require(status in {"candidate", "confirmed", "rejected"}, f"{ref}: invalid finding status")
        require(status != "candidate", f"{ref}: unresolved candidate")
        evidence(f, ref)
        require(strings(f.get("unit_ids")) and all(x in id_set for x in f.get("unit_ids", [])), f"{ref}: valid unit_ids required")
        require(all(x in finding_ids and x != ref for x in f.get("depends_on", [])), f"{ref}: invalid finding dependency")
        require(isinstance(f.get("locations", []), list), f"{ref}: locations must be an array")
        for loc in f.get("locations", []):
            require(loc.get("path") in saved["files"], f"{ref}: location path absent from manifest")
            start, end = loc.get("start_line"), loc.get("end_line")
            if start is not None or end is not None:
                require(isinstance(start, int) and not isinstance(start, bool) and isinstance(end, int)
                        and not isinstance(end, bool) and 1 <= start <= end, f"{ref}: invalid line range")
        if status == "rejected":
            require(filled(f.get("rejection_reason")), f"{ref}: rejection_reason required")
            require("resolution" not in f, f"{ref}: a rejected candidate cannot carry a fix resolution")
        if status != "confirmed":
            continue
        for key in confirmed_text:
            require(filled(f.get(key)), f"{ref}: {key} required")
        require(f.get("priority") in {"P0", "P1", "P2", "P3"}, f"{ref}: invalid priority")
        require(f.get("confidence") in {"high", "medium", "low"}, f"{ref}: invalid confidence")
        require(filled(f.get("category")), f"{ref}: category required")
        for key in ("acceptance_checks", "fix_scope"):
            require(strings(f.get(key)), f"{ref}: {key} required")
        verification = f.get("verification", {})
        require(verification.get("method") in {"static", "test", "runtime", "history", "mixed"}
                and filled(verification.get("result")) and filled(verification.get("details")), f"{ref}: verification required")
        require(bool(reviewed_units.intersection(f.get("unit_ids", []))),
                f"{ref}: a confirmed finding needs at least one reviewed check on its units")
        resolution = f.get("resolution")
        if resolution is None:
            remediation["unresolved"] += 1
            continue
        require(bool(closed), f"{ref}: record resolutions only after close-audit in audit-then-fix mode")
        require(isinstance(resolution, dict) and resolution.get("status") in RESOLUTIONS
                and filled(resolution.get("details")), f"{ref}: resolution needs status ({'/'.join(RESOLUTIONS)}) and details")
        if isinstance(resolution, dict) and resolution.get("status") in RESOLUTIONS:
            remediation[resolution["status"]] += 1
            if resolution["status"] == "fixed":
                require(filled(resolution.get("verification")), f"{ref}: a fixed resolution needs verification")
    # Identical narrative across findings usually means a template, not a per-finding observation.
    for key in ("counterevidence",):
        values = {}
        for f in records:
            if f.get("status") == "confirmed" and filled(f.get(key)):
                values.setdefault(f[key].strip(), []).append(f["id"])
        warnings.extend(f"{len(v)} findings share identical {key}; state what was checked for each: {', '.join(v[:6])}"
                        for v in values.values() if len(v) > 2)
    for u in units:
        require(all(x in finding_ids for x in u.get("finding_ids", [])), f"{u['id']}: unknown finding_ids")
    quality = {"status": "legacy_not_assessed", "contract_version": None}
    contract = ledger.get("quality_contract_version")
    require(contract is None or (type(contract) is int and contract == 1), "Unsupported quality_contract_version")
    if ledger.get("quality_contract_version") == 1:
        before_errors, before_gaps = len(errors), len(gaps)
        dimensions = ledger.get("quality_review", {})
        require(set(dimensions) == set(QUALITY_DIMENSIONS), "All seven quality dimensions must be present")
        record_map = {f["id"]: f for f in records}
        represented = set()
        for dimension in QUALITY_DIMENSIONS:
            review = dimensions.get(dimension, {})
            ref, status = f"quality:{dimension}", review.get("status")
            require(status in STATES, f"{ref}: invalid status")
            scoped_units = review.get("unit_ids", [])
            linked = review.get("finding_ids")
            require(isinstance(scoped_units, list) and all(x in id_set for x in scoped_units), f"{ref}: invalid unit_ids")
            require(isinstance(linked, list), f"{ref}: explicit finding_ids array required (empty when none)")
            for finding_id in linked or []:
                finding = record_map.get(finding_id, {})
                require(finding.get("status") == "confirmed" and dimension in finding.get("quality_dimensions", []),
                        f"{ref}: finding {finding_id} must be confirmed and mapped back to this dimension")
            if status in {"pending", "in_progress", "stale"}:
                errors.append(f"{ref}: unfinished ({status})")
            elif status == "unreviewable":
                limitation(review, ref, gaps)
                represented.update(scoped_units)
            elif status == "not_applicable":
                evidence(review, ref)
                require(filled(review.get("reason")) and not linked, f"{ref}: absence reason and no findings required")
            elif status == "reviewed":
                evidence(review, ref)
                require(bool(scoped_units), f"{ref}: reviewed dimension needs explicit scope")
                represented.update(scoped_units)
        required_units = {u['id'] for u in units if 'maintainability' in u.get('checks', {})
                          and u['checks']['maintainability'].get('status') != 'not_applicable'}
        require(required_units <= represented, "Quality dimensions omit units with applicable maintainability checks: "
                + ", ".join(sorted(required_units - represented)))
        for finding in records:
            ref, kind = finding["id"], finding.get("kind")
            require(finding.get('status') != 'candidate', f"{ref}: unresolved catalog candidate")
            require(kind in FINDING_KINDS, f"{ref}: kind must classify defect, debt or opportunity")
            dims = finding.get("quality_dimensions")
            require(isinstance(dims, list) and all(d in QUALITY_DIMENSIONS for d in dims), f"{ref}: invalid quality_dimensions")
            if finding.get("status") != "confirmed":
                continue
            if kind in {"maintainability_debt", "improvement_opportunity"}:
                require(bool(dims), f"{ref}: debt/opportunity needs a quality dimension")
                require(finding.get('priority') in {'P2', 'P3'}, f"{ref}: a P0/P1 behavioral risk belongs in defect")
                require(filled(finding.get("tradeoffs")), f"{ref}: tradeoffs required")
                require(strings(finding.get("behavior_to_preserve")), f"{ref}: behavior_to_preserve required")
            for dimension in dims or []:
                review = dimensions.get(dimension, {})
                require(ref in review.get("finding_ids", []), f"{ref}: missing from quality:{dimension} finding_ids")
                require(set(finding.get("unit_ids", [])) <= set(review.get("unit_ids", [])),
                        f"{ref}: affected units missing from quality:{dimension} scope")
        quality = {"contract_version": 1,
                   "status": "in_progress" if len(errors) > before_errors else
                   ("complete_with_limitations" if len(gaps) > before_gaps else "complete"),
                   "dimension_counts": {s: sum(d.get("status") == s for d in dimensions.values()) for s in sorted(STATES)},
                   "finding_counts": {kind: sum(f.get("kind") == kind and f.get("status") == "confirmed" for f in records)
                                      for kind in FINDING_KINDS}}
    return records, remediation, quality
