import json
import stat
from decimal import Decimal

from investbot.audit import AuditLog


def test_record_appends_one_json_object_per_line(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record("proposal", symbol="VTI", side="BUY")
    log.record("placed", symbol="VTI", order_id=123)
    lines = (tmp_path / "audit.jsonl").read_text().strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["event"] == "proposal"
    assert json.loads(lines[1])["order_id"] == 123


def test_every_record_carries_run_id_and_timestamp(tmp_path):
    record = AuditLog(tmp_path / "audit.jsonl").record("proposal", symbol="VTI")
    assert record["run_id"]
    assert record["at"].endswith("+00:00")


def test_run_id_is_stable_within_one_log_and_differs_between_logs(tmp_path):
    first, second = AuditLog(tmp_path / "a.jsonl"), AuditLog(tmp_path / "b.jsonl")
    assert first.record("x")["run_id"] == first.record("y")["run_id"]
    assert first.record("z")["run_id"] != second.record("x")["run_id"]


def test_account_numbers_are_redacted_before_they_reach_disk(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record("placed", account="123456789", account_hash="ABCDEF0123456789")
    text = (tmp_path / "audit.jsonl").read_text()
    assert "123456789" not in text
    assert "ABCDEF0123456789" not in text
    assert "****6789" in text


def test_file_is_created_mode_0600(tmp_path):
    path = tmp_path / "audit.jsonl"
    AuditLog(path).record("x")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_parent_directory_is_created(tmp_path):
    AuditLog(tmp_path / "nested" / "deep" / "audit.jsonl").record("x")
    assert (tmp_path / "nested" / "deep" / "audit.jsonl").exists()


def test_existing_log_is_appended_not_truncated(tmp_path):
    path = tmp_path / "audit.jsonl"
    AuditLog(path).record("first")
    AuditLog(path).record("second")
    assert len(path.read_text().strip().splitlines()) == 2


def test_decimal_values_serialize(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record("proposal", quantity=Decimal("10.5"), price=Decimal("250.25"))
    assert log.read()[0]["quantity"] == "10.5"


def test_read_returns_records_in_order(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for i in range(3):
        log.record("step", index=i)
    assert [r["index"] for r in log.read()] == [0, 1, 2]


def test_read_of_a_missing_file_is_empty(tmp_path):
    assert AuditLog(tmp_path / "nope.jsonl").read() == []
