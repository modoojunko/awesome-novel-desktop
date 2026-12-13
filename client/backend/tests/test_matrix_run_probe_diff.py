"""matrix_run_probe._diff 对拍判定钉（c-wkwebview-sse-sink-probe review P1）。

判据必须逐条比内容而不只比数量：「中途缺行」（客户端漏中间某条但后续全到，
长度相等）若误判干净＝吞流调查最核心形态被漏报。四场景钉死：
全等／纯截尾／中途缺行（同数量不同内容）／客户端多出。
"""

from scripts.matrix_run_probe import _diff


def _srv(run: str, types: list[str]) -> list[dict]:
    return [
        {"n": str(i + 1), "type": t, "run": run, "bytes": "10"}
        for i, t in enumerate(types)
    ]


def _cli(run: str, types: list[str]) -> list[dict]:
    return [{"kind": "event", "detail": t, "run": run, "bytes": 10} for t in types]


def test_clean_when_sequences_identical():
    seq = ["run_start", "permission_required", "gate_result", "run_end"]
    report = _diff(_srv("r1", seq), _cli("r1", seq))
    d = report["runs"]["r1"]
    assert d["clean"] is True
    assert d["first_mismatch"] is None
    assert d["missing_tail"] == []
    assert report["server_total"] == report["client_total"] == 4


def test_tail_loss_reported():
    report = _diff(
        _srv("r1", ["run_start", "narration", "narration_delta", "run_end"]),
        _cli("r1", ["run_start", "narration"]),
    )
    d = report["runs"]["r1"]
    assert d["clean"] is False
    assert d["first_mismatch"] is None
    assert d["missing_tail"] == ["narration_delta", "run_end"]


def test_midstream_loss_same_count_not_clean():
    """同数量不同内容＝中途缺行——数量判据会放过的形态，逐条判据必须抓出。"""
    report = _diff(
        _srv("r1", ["run_start", "permission_required", "gate_result", "run_end"]),
        _cli("r1", ["run_start", "gate_result", "narration_delta", "run_end"]),
    )
    d = report["runs"]["r1"]
    assert d["clean"] is False
    assert d["first_mismatch"] == 1  # 第 2 条起错位
    assert d["missing_tail"] == []
    assert d["server_n"] == d["client_n"]  # 数量相等也会被判脏


def test_client_extra_not_clean():
    report = _diff(
        _srv("r1", ["run_start", "run_end"]),
        _cli("r1", ["run_start", "run_end", "narration"]),
    )
    d = report["runs"]["r1"]
    assert d["clean"] is False
    assert d["first_mismatch"] is None  # 公共前缀全等
    assert d["missing_tail"] == []  # 客户端反而多


def test_run_less_events_bucket_ordered():
    """run=- 桶（无 runId 事件）按到达序归并，错位同样可抓。"""
    server = _srv("-", ["permission_required", "gate_result", "narration_delta"])
    client = _cli("-", ["permission_required", "narration_delta", "gate_result"])
    d = _diff(server, client)["runs"]["-"]
    assert d["clean"] is False
    assert d["first_mismatch"] == 1
