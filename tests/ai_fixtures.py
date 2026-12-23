"""Synthetic, deterministic data for AI contract tests. Nothing here was measured."""

import json

BASE = "a" * 40
TARGET = "b" * 40


def legacy_report() -> dict:
    """A small report in the shape the existing worker produces. Fresh each call."""
    return dict(
        id="analysis1",
        repository_id="demostore",
        base_commit=BASE,
        target_commit=TARGET,
        files=[dict(status="M", old_path="payment.py", new_path="payment.py")],
        changed=["payment.py"],
        nodes=[
            dict(id="payment.py", depth=0, path=["payment.py"], refs=[], commit=TARGET),
            dict(
                id="order.py",
                depth=1,
                path=["payment.py", "order.py"],
                refs=["E1"],
                commit=TARGET,
            ),
        ],
        edges=[
            dict(
                source="payment.py",
                target="order.py",
                kind="import",
                eid="E1",
                commit=TARGET,
            )
        ],
        evidence=[
            dict(
                id="E1",
                commit=TARGET,
                path="order.py",
                line=1,
                snippet="from payment import pay",
            )
        ],
        eligible=4,
        parse_complete=True,
        tests=[],
        test_count=0,
        limitations=["File-level candidates only."],
        risk=dict(
            dependency=25.0,
            compatibility=90,
            testing_gap=None,
            score=None,
            level="unknown",
        ),
    )


# Mocked model responses, as raw text in the existing agents' output schemas.
CODE_RESPONSE = json.dumps(
    dict(summary="Payment renames a response field.", compatibility="possible")
)
FINDINGS_RESPONSE = json.dumps(
    dict(findings=[dict(file="order.py", reason="Reads amount.", refs=["E1"])])
)
ADVICE_RESPONSE = json.dumps(
    dict(
        recommendations=["Keep a compatibility alias."],
        proposed_tests=["payment/order contract test"],
    )
)
MALFORMED_RESPONSES = (
    "",
    "not json",
    "[]",
    '{"summary": "cut off',
    '```json\n{"summary": "fenced", "compatibility": "possible"}\n```',
    '{"summary": "missing compatibility"}',
    '{"summary": "bad enum", "compatibility": "certain"}',
)
