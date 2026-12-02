from .schema import now


def coverage_result(ledger, config, mode, closed, saved, drift, changed_paths, coverage, gaps, runtime_gaps, exclusions, errors, quality, warnings, semantic_evidence, records, remediation):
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
