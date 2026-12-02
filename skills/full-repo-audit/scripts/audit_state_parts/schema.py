import re
from datetime import datetime, timezone
from pathlib import Path


CHECKS = {
    "file": ["classification"],
    "page": ["behavior", "states", "access", "ux_accessibility", "contracts", "maintainability"],
    "route": ["registration", "access", "navigation"],
    "api": ["authn_authz", "validation", "contracts", "side_effects", "resilience"],
    "database": ["integrity", "access", "lifecycle", "performance"],
    "permission": ["allow_deny", "tenant_boundary", "bypass"],
    "job": ["registration", "idempotency", "failure_recovery", "concurrency", "privilege"],
    "component": ["behavior", "accessibility", "maintainability"],
    "module": ["contracts", "maintainability", "failure_modes"],
    "integration": ["contracts", "resilience", "trust"],
    "test": ["risk_coverage", "reliability"],
    "delivery": ["build_config", "security_config", "operations"],
    "runtime": ["observations", "negative_cases", "console_network"],
    "cross_reference": ["end_to_end", "consistency"],
}
STATES = {"pending", "in_progress", "stale", "reviewed", "unreviewable", "not_applicable"}
MODES = ("report-only", "audit-then-fix")
RESOLUTIONS = ("fixed", "deferred", "wont_fix")
# A batch reference in evidence must resolve to an existing file and, when anchored, to text in it.
BATCH_REF = re.compile(r"batches/[\w.-]+\.md(?:#[^\s;,，；)）]+)?")
QUALITY_DIMENSIONS = ("structure", "ownership", "duplication", "state_flow",
                      "type_contracts", "failure_orchestration", "clarity_dead_code")
FINDING_KINDS = ("defect", "maintainability_debt", "improvement_opportunity")
QUALITY_LABELS = {
    "en": {
        "title": "Code quality review", "defect": "Confirmed defects",
        "maintainability_debt": "Maintainability debt",
        "improvement_opportunity": "Optional structural improvements (non-blocking)",
        "matrix": "Review dimensions", "pending": "Unresolved candidates / classification",
        "rejected": "Rejected candidates", "limitations": "Limitations",
        "empty": "No items recorded in this section; consult scope and limitations.",
        "notice": "Review coverage is not a quality score. All confirmed records are included without a top-N limit. Narrative fields come from findings.json; schema field names stay in English."
    },
    "zh-CN": {
        "title": "代码质量逐项报告", "defect": "确认缺陷",
        "maintainability_debt": "可维护性债务",
        "improvement_opportunity": "可选结构优化（不阻断发布）",
        "matrix": "质量维度审查", "pending": "未决候选／待分类问题",
        "rejected": "已排除候选", "limitations": "审查限制",
        "empty": "本节没有记录条目；请结合审查范围与限制阅读。",
        "notice": "审查覆盖率不是质量分数。完整列出所有确认条目，不设数量上限。解释内容来自 findings.json；固定协议字段保留英文。"
    }
}


def now():
    return datetime.now(timezone.utc).isoformat()


def new_quality_review():
    return {dimension: {"status": "pending", "unit_ids": [], "finding_ids": [], "evidence": []}
            for dimension in QUALITY_DIMENSIONS}


def relative_path(value):
    return (isinstance(value, str) and bool(value) and not Path(value).is_absolute()
            and ".." not in Path(value).parts and ".git" not in Path(value).parts
            and value != ".")


def unit(surface, label, sources):
    return {"id": f"{surface}:{label}", "surface": surface, "label": label,
            "sources": sources, "depends_on": [],
            "checks": {name: {"status": "pending", "evidence": []} for name in CHECKS[surface]}}


def resolve_output_language(policy, resolved_hint=None):
    """The agent supplies conversational context; standalone CLI calls fall back to English."""
    policy = policy.strip()
    if not policy:
        raise ValueError("output_language must not be empty")
    resolved = policy if policy != "auto" else (resolved_hint if resolved_hint is not None else "en").strip()
    if not resolved or resolved == "auto":
        raise ValueError("resolved_output_language must be a concrete language tag")
    return policy, resolved
