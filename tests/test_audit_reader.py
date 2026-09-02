"""The audit log is written on every run and, until now, never read. The
reader turns it into runs, and finds the `placing` with no `placed` --
the ambiguous-outcome case the whole abort discipline exists for."""
import datetime as dt

from investbot.audit import RunSummary, dangling_placings, summarise

T0 = "2026-09-02T17:04:00+00:00"


def rec(run_id, event, at=T0, **fields):
    return {"at": at, "run_id": run_id, "event": event, **fields}


CLEAN = [
    rec("aaa", "run_start", armed=True, proposals=2),
    rec("aaa", "refused", symbol="GLDM", side="BUY", detail="spread"),
    rec("aaa", "placing", symbol="TIP", side="BUY", shares=3, limit_price="106.83"),
    rec("aaa", "placed", symbol="TIP", side="BUY", order_id=1007, shares=3),
    rec("aaa", "run_end", placed=1),
]
ABORTED = [
    rec("bbb", "run_start", at="2026-09-03T14:00:00+00:00", armed=True, proposals=1),
    rec("bbb", "placing", at="2026-09-03T14:00:01+00:00", symbol="VSGX", side="BUY",
        shares=108, limit_price="82.85"),
    rec("bbb", "aborted", at="2026-09-03T14:00:31+00:00", reason="POST returned 503"),
]


def test_summarise_groups_by_run_newest_first():
    runs = summarise(CLEAN + ABORTED)
    assert [r.run_id for r in runs] == ["bbb", "aaa"]
    assert runs[1] == RunSummary(
        run_id="aaa", started=dt.datetime.fromisoformat(T0), armed=True,
        placed=1, refused=1, aborted=False, abort_reason=None, dangling=0,
    )


def test_an_aborted_run_reports_its_reason_and_the_dangling_placing():
    (bbb, _) = summarise(CLEAN + ABORTED)
    assert bbb.aborted and bbb.abort_reason == "POST returned 503"
    assert bbb.placed == 0 and bbb.dangling == 1


def test_dangling_placings_are_the_ones_with_no_placed():
    (d,) = dangling_placings(CLEAN + ABORTED)
    assert d["run_id"] == "bbb" and d["symbol"] == "VSGX"


def test_a_placed_after_a_placing_for_the_same_symbol_and_side_clears_it():
    assert dangling_placings(CLEAN) == []


def test_two_placings_of_one_symbol_need_two_placeds():
    """A retry across runs is two records; the second must be accounted for."""
    twice = [
        rec("ccc", "placing", symbol="TIP", side="BUY"),
        rec("ccc", "placed", symbol="TIP", side="BUY", order_id=1),
        rec("ccc", "placing", symbol="TIP", side="BUY"),
    ]
    assert len(dangling_placings(twice)) == 1


def test_an_empty_log_has_no_runs():
    assert summarise([]) == [] and dangling_placings([]) == []
