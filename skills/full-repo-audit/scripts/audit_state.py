#!/usr/bin/env python3
"""Seed audit state and verify coverage bookkeeping. Never review or edit source."""

import sys
from pathlib import Path

# Imported via runpy as well as executed directly from the installed Skill.
_scripts = str(Path(__file__).resolve().parent)
_added_path = _scripts not in sys.path
if _added_path:
    sys.path.insert(0, _scripts)
try:
    from audit_state_parts.cli import main
    from audit_state_parts.coverage import validate
    from audit_state_parts.inventory import git, snapshot
    from audit_state_parts.operations import apply_ops, as_list, close_audit
    from audit_state_parts.reports import (
        location_link, quality_catalog, quality_labels, render_quality, run_check,
    )
    from audit_state_parts.schema import (
        BATCH_REF, CHECKS, FINDING_KINDS, MODES, QUALITY_DIMENSIONS, QUALITY_LABELS,
        RESOLUTIONS, STATES, new_quality_review, now, relative_path,
        resolve_output_language, unit,
    )
    from audit_state_parts.storage import atomic_json, atomic_text, initialize, upgrade_quality
finally:
    if _added_path:
        sys.path.remove(_scripts)

if __name__ == "__main__":
    sys.exit(main())
