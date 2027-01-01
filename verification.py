"""Disposable, read-only verification of approved assertions on pinned source.

This deliberately does not execute repository or model-generated code.
"""
import hashlib
import json
from pathlib import Path
import tempfile

from .review import tracked_excerpt
from .selector import exact_commit


def verify_once(directory, base, head, plan):
    """Run a single source predicate with an explicit, pinned rule citation."""
    directory = Path(directory).resolve()
    base, head = exact_commit(directory, base), exact_commit(directory, head)
    if not isinstance(plan, dict) or set(plan) != {'rule', 'rule_text', 'source', 'predicate', 'value'}:
        raise ValueError('Expected one explicit rule citation and source predicate')
    if any(not isinstance(v, str) or not v.strip() for v in plan.values()):
        raise ValueError('Expected nonempty text in verification plan')
    if plan['predicate'] not in ('contains', 'absent'):
        raise ValueError('Only read-only literal source predicates are supported')
    rule, _ = tracked_excerpt(directory, base, plan['rule'])
    if plan['rule_text'] not in rule:
        raise ValueError('The cited rule is not in the pinned approved source')
    source, _ = tracked_excerpt(directory, head, plan['source'])
    # Temporary input is discarded; the result records exact identities, not source bodies.
    with tempfile.TemporaryDirectory(prefix='taikun-verification-') as tmp:
        artifact = Path(tmp) / 'source.txt'
        artifact.write_text(source)
        present = plan['value'] in artifact.read_text()
    return {
        'base': base, 'head': head, 'method': 'literal_source_predicate',
        'rule': plan['rule'], 'rule_sha256': hashlib.sha256(rule.encode()).hexdigest(),
        'source': plan['source'], 'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
        'predicate': plan['predicate'], 'value_sha256': hashlib.sha256(plan['value'].encode()).hexdigest(),
        'observed_present': present, 'condition_satisfied': present if plan['predicate'] == 'contains' else not present,
        'runtime_behavior_verified': False, 'runner_jobs_started': 0,
    }
