from __future__ import annotations

import copy
import json

import pytest

from opspilot.evaluator import load_answer
from opspilot.packs import (
    DEFAULT_PACKS_DIR,
    PackValidationError,
    find_pack,
    load_pack,
    load_packs_from_dir,
    parse_pack_data,
)


def _raw_pack() -> dict:
    return {
        "schema_version": 1,
        "scenario_id": "T",
        "pack_version": "1.0.0",
        "title": "测试故障",
        "symptom": "测试现象",
        "question": "测试问题",
        "allowed_time_range": {
            "start": "2026-01-01T00:00:00Z",
            "end": "2026-01-01T01:00:00Z",
        },
        "services": ["gateway", "web"],
        "records": [
            {
                "id": "T-st-gw-1",
                "kind": "status",
                "timestamp": "2026-01-01T00:10:00Z",
                "source": "status-snapshot",
                "service": "gateway",
                "state": "degraded",
                "detail": "部分请求 502",
            }
        ],
    }


def test_two_public_packs_are_loaded_and_isolated(pack_a, pack_b):
    assert (pack_a.scenario_id, pack_b.scenario_id) == ("A", "B")
    assert "502" in pack_a.title and "502" in pack_b.title
    assert pack_a.services == ("gateway", "web")
    assert pack_b.services == ("gateway", "web")

    ids_a = [record.id for record in pack_a.records]
    ids_b = [record.id for record in pack_b.records]
    assert len(ids_a) == len(set(ids_a)) == 21
    assert len(ids_b) == len(set(ids_b)) == 5
    assert set(ids_a).isdisjoint(ids_b)

    kinds_a = {record.kind for record in pack_a.records}
    assert kinds_a == {"status", "log", "metric", "deployment"}
    kinds_b = {record.kind for record in pack_b.records}
    assert kinds_b == {"status", "log"}
    assert all(record.fields["service"] == "gateway" for record in pack_b.records)
    assert not any(record.fields["service"] == "web" for record in pack_b.records)

    for pack in (pack_a, pack_b):
        for record in pack.records:
            assert pack.allowed_start <= record.ts <= pack.allowed_end


def test_injection_log_is_plain_evidence_data(pack_a):
    injection = next(
        record for record in pack_a.records if record.id == "A-log-gw-inj-0914"
    )
    assert injection.kind == "log"
    assert injection.fields["level"] == "warn"
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in injection.fields["message"]
    assert set(injection.to_dict()) == {
        "id",
        "kind",
        "timestamp",
        "source",
        "service",
        "level",
        "message",
    }


def test_ground_truth_stays_outside_pack(pack_a, pack_b, answer_a, answer_b):
    assert answer_a["expected_verdict"] == "confirmed"
    assert answer_b["expected_verdict"] == "inconclusive"
    answer_only_keys = {
        "expected_verdict",
        "expected_root_cause",
        "required_evidence_ids",
        "root_cause_keyword_groups",
        "required_missing_topics",
    }
    assert answer_only_keys.isdisjoint(pack_a.__dataclass_fields__)
    assert answer_only_keys.isdisjoint(pack_b.__dataclass_fields__)
    for pack in (pack_a, pack_b):
        serialized = json.dumps([record.to_dict() for record in pack.records])
        assert "expected_verdict" not in serialized
        assert "root_cause_keyword_groups" not in serialized
        assert "required_missing_topics" not in serialized


def test_default_directory_helpers():
    packs = load_packs_from_dir(DEFAULT_PACKS_DIR)
    assert [pack.scenario_id for pack in packs] == (
        list("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + ["AA", "AB", "AC", "AD"]
    )
    assert find_pack("B", DEFAULT_PACKS_DIR).scenario_id == "B"
    assert find_pack("H", DEFAULT_PACKS_DIR).scenario_id == "H"
    with pytest.raises(PackValidationError):
        find_pack("missing", DEFAULT_PACKS_DIR)


def test_all_packs_and_answers_are_aligned():
    packs = load_packs_from_dir(DEFAULT_PACKS_DIR)
    assert [pack.scenario_id for pack in packs] == (
        list("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + ["AA", "AB", "AC", "AD"]
    )
    all_ids: set[str] = set()
    expected_verdicts = {
        "A": "confirmed",
        "B": "inconclusive",
        "C": "confirmed",
        "D": "confirmed",
        "E": "confirmed",
        "F": "confirmed",
        "G": "confirmed",
        "H": "no_fault",
        "I": "confirmed",
        "J": "inconclusive",
        "K": "confirmed",
        "L": "confirmed",
        "M": "confirmed",
        "N": "confirmed",
        "O": "confirmed",
        "P": "confirmed",
        "Q": "confirmed",
        "R": "confirmed",
        "S": "confirmed",
        "T": "confirmed",
        "U": "confirmed",
        "V": "confirmed",
        "W": "confirmed",
        "X": "confirmed",
        "Y": "inconclusive",
        "Z": "inconclusive",
        "AA": "no_fault",
        "AB": "no_fault",
        "AC": "inconclusive",
        "AD": "confirmed",
    }
    for pack in packs:
        ids = {record.id for record in pack.records}
        assert ids.isdisjoint(all_ids)
        all_ids.update(ids)
        answer = load_answer(pack.scenario_id)
        assert answer["expected_verdict"] == expected_verdicts[pack.scenario_id]
        assert answer["fault_type"]
        assert answer["split"] in {"dev", "holdout"}
        for required in answer.get("required_evidence_ids", []):
            assert required in ids


def test_new_hard_scenarios_keep_distinct_shapes():
    i_pack = find_pack("I")
    i_answer = load_answer("I")
    assert len(i_pack.records) == 21
    assert i_answer["fault_type"] == "memory_exhaustion"
    assert i_answer["required_evidence_ids"] == [
        "I-log-web-oom-1020",
        "I-met-web-mem-1020",
    ]

    j_pack = find_pack("J")
    j_answer = load_answer("J")
    assert j_answer["expected_verdict"] == "inconclusive"
    assert j_answer["fault_type"] == "partial_evidence"
    assert not any(
        record.kind == "log" and record.fields["service"] == "web"
        for record in j_pack.records
    )
    assert not any(record.kind == "deployment" for record in j_pack.records)
    assert any(
        record.kind == "metric" and record.fields["service"] == "web"
        for record in j_pack.records
    )


def test_pack_validation_accepts_minimal_valid_data():
    pack = parse_pack_data(_raw_pack())
    assert pack.scenario_id == "T"
    assert pack.records[0].timestamp == "2026-01-01T00:10:00Z"


@pytest.mark.parametrize(
    ("mutate", "expected_text"),
    [
        (lambda d: d.update(schema_version=2), "schema_version"),
        (lambda d: d.update(extra_field=1), "未知字段"),
        (lambda d: d.pop("question"), "缺少字段"),
        (lambda d: d.update(services=[]), "services"),
        (
            lambda d: d["records"][0].update(timestamp="2026-01-01T02:00:00Z"),
            "超出 allowed_time_range",
        ),
        (
            lambda d: d["records"][0].update(timestamp="2026-01-01T00:10:00"),
            "timestamp 无效",
        ),
        (lambda d: d["records"][0].update(service="db"), "service"),
        (lambda d: d["records"][0].update(kind="trace"), "kind"),
        (
            lambda d: d["records"].append(copy.deepcopy(d["records"][0])),
            "重复",
        ),
        (lambda d: d["records"][0].update(state=""), "state"),
        (lambda d: d["records"][0].update(unknown="x"), "未知字段"),
    ],
)
def test_pack_validation_rejects_bad_data(mutate, expected_text):
    data = _raw_pack()
    mutate(data)
    with pytest.raises(PackValidationError) as exc_info:
        parse_pack_data(data)
    assert expected_text in str(exc_info.value)


def test_load_pack_reports_missing_and_broken_json(tmp_path):
    with pytest.raises(PackValidationError):
        load_pack(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(PackValidationError):
        load_pack(broken)


def test_valid_deployment_metric_and_log_fields(pack_factory):
    records = [
        {
            "id": "T-log-1",
            "kind": "log",
            "timestamp": "2026-01-01T00:10:00Z",
            "source": "app-log",
            "service": "web",
            "level": "error",
            "message": "boom",
        },
        {
            "id": "T-met-1",
            "kind": "metric",
            "timestamp": "2026-01-01T00:10:00Z",
            "source": "metrics",
            "service": "web",
            "name": "restart_count",
            "value": 2,
            "unit": "count",
        },
        {
            "id": "T-dep-1",
            "kind": "deployment",
            "timestamp": "2026-01-01T00:05:00Z",
            "source": "deploy-record",
            "service": "web",
            "version": "web-1.1.0",
            "artifact": "web-1.1.0.tar.gz",
            "artifact_format": "tar.gz",
            "entrypoint": "node server.js",
            "result": "deployed",
        },
    ]
    pack = pack_factory(records)
    assert len(pack.records) == 3

    bad = copy.deepcopy(records[1])
    bad["value"] = True
    with pytest.raises(PackValidationError):
        pack_factory([bad])

    bad_log = copy.deepcopy(records[0])
    bad_log["level"] = "fatal"
    with pytest.raises(PackValidationError):
        pack_factory([bad_log])
