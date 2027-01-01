import asyncio
import json
import logging
import re

import pytest

from neeman.planning.engine import (
    PlanningEngine,
    PlanningError,
    _redacted_response_excerpt,
)


class StaticModel:
    def __init__(self, response: str) -> None:
        self.response = response

    async def generate(self, messages):
        return self.response


def _engine_records(caplog):
    return [
        record
        for record in caplog.records
        if record.name == "neeman.planning.engine"
        and record.levelno >= logging.WARNING
    ]


def test_invalid_json_logs_redacted_diagnostic(caplog):
    response = (
        '{"steps": [{"id": "step_1"}], '
        '"api_key": "api_key_SECRET_VALUE_123", '
        '"password": "password_SECRET_VALUE_456", '
        '"secret": "secret_SECRET_VALUE_789", '
        '"Authorization": "Bearer bearer_SECRET_TOKEN_abc.def", '
        '"extra": "sk-live-SECRETKEY1234567890", }'
    )
    engine = PlanningEngine(StaticModel(response))

    with caplog.at_level(logging.WARNING, logger="neeman.planning.engine"):
        with pytest.raises(
            PlanningError,
            match="invalid JSON for planning",
        ) as exc_info:
            asyncio.run(engine.create_plan("diagnose invalid json"))

    assert isinstance(exc_info.value.__cause__, json.JSONDecodeError)
    records = _engine_records(caplog)
    assert len(records) == 1
    message = records[0].getMessage()
    assert f"response_length={len(response)}" in message
    assert "line=1" in message
    column_match = re.search(r"column=(\d+)", message)
    assert column_match is not None and int(column_match.group(1)) > 0
    assert "[REDACTED]" in message
    for secret in (
        "api_key_SECRET_VALUE_123",
        "password_SECRET_VALUE_456",
        "secret_SECRET_VALUE_789",
        "bearer_SECRET_TOKEN_abc.def",
        "sk-live-SECRETKEY1234567890",
    ):
        assert secret not in message


def test_invalid_json_diagnostic_truncates_response(caplog):
    tail_marker = "TAIL_MARKER_MUST_NOT_APPEAR"
    response = '{"steps": [ "SHORT_PREFIX_MARKER", ' + ("x" * 600) + tail_marker
    engine = PlanningEngine(StaticModel(response))

    with caplog.at_level(logging.WARNING, logger="neeman.planning.engine"):
        with pytest.raises(PlanningError):
            asyncio.run(engine.create_plan("truncate diagnostic"))

    records = _engine_records(caplog)
    assert len(records) == 1
    message = records[0].getMessage()
    assert f"response_length={len(response)}" in message
    assert "SHORT_PREFIX_MARKER" in message
    assert tail_marker not in message

    excerpt = _redacted_response_excerpt(response)
    assert len(excerpt) == 500
    assert excerpt.startswith('{"steps": [ "SHORT_PREFIX_MARKER",')


@pytest.mark.parametrize(
    "response",
    [
        '{"steps": [{"id": "step_1", "description": "do it", "depends_on": []}]}',
        '```json\n'
        '{"steps": [{"id": "step_1", "description": "do it", "depends_on": []}]}'
        '\n```',
    ],
)
def test_valid_json_does_not_log_diagnostic(response, caplog):
    engine = PlanningEngine(StaticModel(response))

    with caplog.at_level(logging.WARNING, logger="neeman.planning.engine"):
        plan = asyncio.run(engine.create_plan("valid goal"))

    assert plan.steps[0].step_id == "step_1"
    assert _engine_records(caplog) == []


def test_fenced_invalid_json_still_logs_diagnostic(caplog):
    response = '```json\n{"steps": [oops]}\n```'
    engine = PlanningEngine(StaticModel(response))

    with caplog.at_level(logging.WARNING, logger="neeman.planning.engine"):
        with pytest.raises(PlanningError):
            asyncio.run(engine.create_plan("fenced invalid json"))

    records = _engine_records(caplog)
    assert len(records) == 1
    message = records[0].getMessage()
    assert f"response_length={len(response)}" in message
    assert "line=1" in message
    assert "column=" in message
