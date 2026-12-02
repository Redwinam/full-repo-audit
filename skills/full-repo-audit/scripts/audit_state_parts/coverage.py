from .schema import (BATCH_REF, CHECKS, FINDING_KINDS, MODES, QUALITY_DIMENSIONS,
                     RESOLUTIONS, STATES, now, relative_path)


def validate(ledger, findings, current, state=None):
    errors, gaps, runtime_gaps, exclusions, warnings = [], [], [], [], []
    batch_texts = {}

    def require(condition, message):
        if not condition:
            errors.append(message)

    def filled(value):
        return isinstance(value, str) and bool(value.strip())

    def strings(value):
        return isinstance(value, list) and bool(value) and all(filled(x) for x in value)

    def batch_text(name):
        if name not in batch_texts:
            path = state / name
            batch_texts[name] = path.read_text(encoding="utf-8") if path.is_file() else None
        return batch_texts[name]

    def evidence(record, label):
        items = record.get("evidence")
        require(strings(items), f"{label}: specific evidence required")
        if state is None or not strings(items):
            return
        bare = [item for item in items if item.strip() in BATCH_REF.findall(item) and "#" not in item]
        require(len(bare) < len(items),
                f"{label}: a bare batch file is not evidence; cite a section anchor or state the observation")
        for item in items:
            for ref in BATCH_REF.findall(item):
                name, _, anchor = ref.partition("#")
                text = batch_text(name)
                require(text is not None, f"{label}: cited batch file does not exist: {name}")
                require(text is None or not anchor or anchor.lower() in text.lower(),
                        f"{label}: cited anchor not found in {name}: #{anchor}")

    def limitation(record, label, target):
        evidence(record, label)
        for key in ("reason", "impact", "unblock"):
            require(filled(record.get(key)), f"{label}: {key} required")
        target.append({"id": label, **{k: record.get(k) for k in ("reason", "impact", "unblock")}})

    require(ledger.get("schema_version") == 1, "Unsupported ledger schema_version")
    config = ledger.get("config", {})
    mode = config.get("mode")
    require(mode in MODES, f"mode must be one of {', '.join(MODES)}")
    require(config.get("runtime_audit") in {"off", "auto", "on"}, "Invalid runtime_audit")
    # Only runtime=on makes runtime gaps part of the headline result.
    runtime_target = gaps if config.get("runtime_audit") == "on" else runtime_gaps
    require(filled(config.get("output_language")), "output_language required")
    if config.get("output_language") == "auto":
        require(filled(config.get("resolved_output_language")) and config.get("resolved_output_language") != "auto",
                "Auto language requires a concrete resolved_output_language")
    elif "resolved_output_language" in config:
        require(config["resolved_output_language"] == config.get("output_language"),
                "Explicit output_language must match resolved_output_language")
    closed = ledger.get("audit_closed")
    require(closed is None or (mode == "audit-then-fix" and isinstance(closed, dict)),
            "audit_closed is only recorded by close-audit in audit-then-fix mode")
    saved = ledger["snapshot"]
    drift = saved.get("fingerprint") != current["fingerprint"] or saved.get("head") != current["head"]
    changed_paths = sorted(p for p in set(saved["files"]) | set(current["files"])
                           if saved["files"].get(p) != current["files"].get(p))
    if not closed:
        # After close-audit, source changes are the fix phase, not audit drift.
        require(not drift, "Snapshot changed: reconcile changed units/consumers before accepting a new snapshot")
        require(saved.get("files") == current["files"], "Saved manifest differs from current files")
    surfaces = ledger.get("surfaces", {})
    require(set(surfaces) == set(CHECKS), "All fixed discovery surfaces must be present exactly once")
    units = ledger.get("units", [])
    require(isinstance(units, list), "units must be an array")
    require(bool(units), "Inventory has no units; full-repository completion cannot be established")
    ids = [u["id"] for u in units]
    require(all(filled(x) for x in ids) and len(ids) == len(set(ids)), "Unit IDs must be nonempty and unique")
    id_set = set(ids)
    reviewed_units = set()
    by_surface = {s: [] for s in CHECKS}
    mapped_files = set()
    semantic_evidence = {}
    counts = {s: {x: 0 for x in STATES} for s in CHECKS}
    for u in units:
        label, surface = u["id"], u.get("surface")
        require(surface in CHECKS, f"{label}: invalid surface")
        if surface not in CHECKS:
            continue
        by_surface[surface].append(u)
        require(filled(u.get("label")), f"{label}: label required")
        sources = u.get("sources", [])
        require(isinstance(sources, list), f"{label}: sources must be an array")
        for path in sources:
            require(relative_path(path) and path in saved["files"], f"{label}: source absent from manifest: {path}")
        if surface == "file":
            require(len(sources) == 1, f"{label}: file unit must name exactly one source")
            require(not mapped_files.intersection(sources), f"{label}: duplicate file classification")
            mapped_files.update(sources)
        dependencies = u.get("depends_on", [])
        require(isinstance(dependencies, list) and all(d in id_set and d != label for d in dependencies),
                f"{label}: unknown/self dependency")
        checks = u.get("checks", {})
        require(set(CHECKS[surface]).issubset(checks), f"{label}: missing required checks")
        target = runtime_target if surface == "runtime" else gaps
        for name, check in checks.items():
            ref, status = f"{label}/{name}", check.get("status")
            require(status in STATES, f"{ref}: invalid status")
            if status not in STATES:
                continue
            counts[surface][status] += 1
            if status in {"pending", "in_progress", "stale"}:
                errors.append(f"{ref}: unfinished ({status})")
            elif status == "unreviewable":
                limitation(check, ref, target)
            elif status == "not_applicable":
                evidence(check, ref)
                require(filled(check.get("reason")), f"{ref}: not_applicable reason required")
                exclusions.append({"id": ref, "reason": check.get("reason"), "evidence": check.get("evidence")})
            else:
                reviewed_units.add(label)
                evidence(check, ref)
                if surface != "file" and strings(check.get("evidence")):
                    shared = semantic_evidence.setdefault(tuple(check["evidence"]), {"units": set(), "checks": []})
                    shared["units"].add(label)
                    shared["checks"].append(ref)
    require(mapped_files == set(saved["files"]), "Every manifest file needs exactly one classification unit")
    coverage = {}
    for surface in CHECKS:
        record = surfaces.get(surface, {})
        discovery = record.get("status", "pending")
        require(discovery in {"pending", "complete", "not_applicable", "unreviewable"}, f"{surface}: invalid discovery status")
        if discovery == "pending":
            errors.append(f"{surface}: discovery not reconciled")
        elif discovery == "unreviewable":
            limitation(record, f"discovery:{surface}", runtime_target if surface == "runtime" else gaps)
        else:
            evidence(record, f"discovery:{surface}")
        if discovery == "complete":
            require(bool(by_surface[surface]), f"{surface}: complete discovery needs units; justify absence instead")
        if discovery == "not_applicable":
            require(filled(record.get("reason")), f"{surface}: absence reason required")
            require(not by_surface[surface], f"{surface}: absent surface cannot have units")
            exclusions.append({"id": f"discovery:{surface}", "reason": record.get("reason"), "evidence": record.get("evidence")})
        if surface == "runtime":
            require(not (config.get("runtime_audit") == "on" and discovery == "not_applicable"),
                    "runtime=on cannot be silently excluded")
            require(not (config.get("runtime_audit") == "off" and by_surface[surface]),
                    "runtime=off conflicts with runtime units")
        c = counts[surface]
        applicable = sum(c.values()) - c["not_applicable"]
        def pct(n):
            if not applicable:
                return None
            # Never display 100% when a large denominator hides a small gap.
            return 100.0 if n == applicable else min(99.99, round(100 * n / applicable, 2))
        known = pct(c["reviewed"])
        coverage[surface] = {"discovery": discovery, "units": len(by_surface[surface]),
                             "counts": c, "applicable_checks": applicable,
                             "reviewed_coverage": "unknown" if discovery in {"pending", "unreviewable"} else known,
                             "known_reviewed_coverage": known,
                             "accounted_coverage": "unknown" if discovery in {"pending", "unreviewable"}
                             else pct(c["reviewed"] + c["unreviewable"]),
                             "known_accounted_coverage": pct(c["reviewed"] + c["unreviewable"])}
    semantic_units = any(by_surface[s] for s in CHECKS if s not in {"file", "runtime", "cross_reference"})
    require(not semantic_units or bool(by_surface["cross_reference"]),
            "Semantic review requires explicit cross_reference units, including any unavailable boundaries")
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
    if quality['status'] == 'legacy_not_assessed':
        warnings.append("Legacy contract: this result does not certify the expanded code-quality review; run upgrade before resuming")
    groups = {}
    for gap in gaps + runtime_gaps:
        key = tuple(gap.get(k) or "" for k in ("reason", "impact", "unblock"))
        groups.setdefault(key, []).append(gap["id"])
    result = {"schema_version": 1, "generated_at": now(), "audit_id": ledger.get("audit_id"),
              "mode": mode, "phase": "fix" if closed else "audit",
              "status": "in_progress" if errors else ("complete_with_limitations" if gaps else "complete"),
              "quality_approval": "not_implied", "snapshot_changed": drift, "changed_paths": changed_paths,
              "source_snapshot": {"root": ledger["root"], "head": saved.get("head"), "fingerprint": saved.get("fingerprint")},
              "surfaces": coverage, "limitations": gaps,
              "runtime": {"runtime_audit": config.get("runtime_audit"),
                          "counts_toward_status": config.get("runtime_audit") == "on",
                          "limitations": runtime_gaps},
              "limitation_groups": [{"reason": k[0], "impact": k[1], "unblock": k[2], "count": len(v), "ids": v}
                                    for k, v in sorted(groups.items(), key=lambda item: -len(item[1]))],
              "exclusions": exclusions, "errors": errors,
              "quality_review": quality, "warnings": warnings,
              "evidence_reuse": sorted(
                  [{"unit_count": len(group["units"]), "check_count": len(group["checks"]),
                    "evidence": list(evidence_key), "sample_checks": group["checks"][:8]}
                   for evidence_key, group in semantic_evidence.items() if len(group["units"]) > 1],
                  key=lambda group: (-group["check_count"], group["sample_checks"][0])),
              "finding_counts": {s: sum(f.get("status") == s for f in records)
                                 for s in ("confirmed", "candidate", "rejected")}}
    if mode == "audit-then-fix":
        result["remediation"] = {"audit_closed": closed, "counts": remediation,
                                 "status": "not_started" if not closed else
                                 ("complete" if not remediation["unresolved"] else "in_progress")}
    return result
