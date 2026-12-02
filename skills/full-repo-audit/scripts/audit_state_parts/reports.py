import json
from pathlib import Path

from .coverage import validate
from .schema import FINDING_KINDS, QUALITY_LABELS
from .storage import atomic_json, atomic_text


def quality_labels(state, config):
    language = config.get("resolved_output_language", config.get("output_language", "en"))
    built_in = "en" if language.startswith("en") else "zh-CN" if language in {"zh", "zh-CN", "zh-Hans"} else None
    if built_in:
        return QUALITY_LABELS[built_in], None
    path = state / "quality-labels.json"
    if path.is_file():
        custom = json.loads(path.read_text(encoding="utf-8"))
        if (custom.get("language") == language and isinstance(custom.get("labels"), dict)
                and set(custom["labels"]) == set(QUALITY_LABELS["en"])
                and all(isinstance(v, str) and v.strip() for v in custom["labels"].values())):
            return custom["labels"], None
    return QUALITY_LABELS["en"], (f"Localized report labels required for {language}: provide quality-labels.json; "
                                  "the generated English headings are a draft, not a final localized report")


def quality_catalog(ledger, findings, result):
    records = findings["findings"]
    return {"schema_version": 1, "audit_id": ledger['audit_id'], "status": result['status'],
            "source_snapshot": result['source_snapshot'], "quality_approval": "not_implied",
            "language": ledger['config'].get('resolved_output_language', ledger['config']['output_language']),
            "review_scope": {key: ledger['config'][key] for key in ('mode', 'runtime_audit')},
            "dimensions": ledger.get('quality_review', {}), "limitations": result['limitations'],
            "runtime_limitations": result['runtime']['limitations'],
            "exclusions": result['exclusions'],
            "groups": {kind: sorted([f for f in records if f.get('status') == 'confirmed' and f.get('kind') == kind],
                                     key=lambda f: (f['priority'], f['id'])) for kind in FINDING_KINDS},
            "pending": [f for f in records if f.get('status') == 'candidate' or f.get('kind') not in FINDING_KINDS],
            "rejected": [f for f in records if f.get('status') == 'rejected' and f.get('kind') in FINDING_KINDS]}


def location_link(catalog, loc):
    suffix = f":{loc['start_line']}" if loc.get('start_line') else ""
    return f"- [{loc['path']}{suffix}](<{Path(catalog['source_snapshot']['root']) / loc['path']}{suffix}>)"


def render_quality(catalog, labels):
    def text_value(value):
        if isinstance(value, str):
            return value
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return "\n".join("- " + item.replace("\n", "\n  ") for item in value) if value else "[]"
        return "```json\n" + json.dumps(value, ensure_ascii=False, indent=2) + "\n```"

    lines = [f"# {labels['title']}", "", labels['notice'], "",
             f"audit_id: `{catalog['audit_id']}` · status: `{catalog['status']}`", "",
             f"root: `{catalog['source_snapshot']['root']}` · HEAD: `{catalog['source_snapshot']['head']}`", "",
             f"mode: `{catalog['review_scope']['mode']}` · runtime_audit: `{catalog['review_scope']['runtime_audit']}`", "",
             f"snapshot: `{catalog['source_snapshot']['fingerprint']}`", ""]
    lines.extend(['| kind | count |', '|---|---:|'])
    lines.extend(f"| {labels[kind]} | {len(catalog['groups'][kind])} |" for kind in FINDING_KINDS)
    lines.append('')
    # Every field is retained, including extra domain-specific evidence and tradeoffs.
    for key in (*FINDING_KINDS, 'pending', 'rejected'):
        entries = catalog['groups'][key] if key in FINDING_KINDS else catalog[key]
        lines.extend([f"## {labels[key]}", ""])
        if not entries:
            lines.extend([labels['empty'], ""])
        for finding in entries:
            lines.extend([f"### {finding['id']} · {finding.get('priority', '')} · {finding.get('title', '')}", ""])
            for field, value in finding.items():
                if field not in {'id', 'title', 'priority'}:
                    if field == 'locations' and value:
                        rendered = "\n\n".join(location_link(catalog, loc)
                            + "\n\n" + text_value({key: item for key, item in loc.items() if key not in {'path', 'start_line'}})
                            for loc in value)
                    else:
                        rendered = text_value(value)
                    lines.extend([f"**{field}**", "", rendered, ""])
    lines.extend([f"## {labels['matrix']}", ""])
    for dimension, record in catalog['dimensions'].items():
        lines.extend([f"### {dimension}", "", text_value(record), ""])
    scope_notes = {'unreviewable': catalog['limitations'],
                   'runtime_unreviewable': catalog['runtime_limitations'],
                   'exclusions': [entry for entry in catalog['exclusions'] if not entry['id'].startswith('file:')],
                   'file_exclusions_count': sum(entry['id'].startswith('file:') for entry in catalog['exclusions']),
                   'full_exclusions': 'coverage.json'}
    lines.extend([f"## {labels['limitations']}", "", text_value(scope_notes), ""])
    return "\n".join(lines)


def run_check(state, ledger, findings, current):
    result = validate(ledger, findings, current, state)
    if ledger.get('quality_contract_version') == 1:
        labels, localization_error = quality_labels(state, ledger['config'])
        if localization_error:
            result['errors'].append(localization_error)
            result['status'] = 'in_progress'
        catalog = quality_catalog(ledger, findings, result)
        atomic_json(state / 'code-quality.json', catalog)
        atomic_text(state / 'code-quality.md', render_quality(catalog, labels))
    atomic_json(state / "coverage.json", result)
    return result
