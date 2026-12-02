from .schema import (BATCH_REF, CHECKS, FINDING_KINDS, MODES, QUALITY_DIMENSIONS,
                     RESOLUTIONS, STATES, now, relative_path)
from .coverage_findings import validate_findings
from .coverage_result import coverage_result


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
            try:
                if path.is_symlink() or path.parent.is_symlink():
                    batch_texts[name] = None
                else:
                    batch_texts[name] = path.read_text(encoding="utf-8") if path.is_file() else None
            except (UnicodeError, OSError):
                batch_texts[name] = None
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
    records, remediation, quality = validate_findings(
        ledger, findings, units, saved, id_set, reviewed_units, closed, errors, gaps, warnings,
        require, filled, strings, evidence, limitation)
    if quality['status'] == 'legacy_not_assessed':
        warnings.append("Legacy contract: this result does not certify the expanded code-quality review; run upgrade before resuming")
    return coverage_result(ledger, config, mode, closed, saved, drift, changed_paths, coverage,
                           gaps, runtime_gaps, exclusions, errors, quality, warnings,
                           semantic_evidence, records, remediation)
