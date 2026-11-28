"""The size cap on a result: rows are cut from the end to stay under max_response_bytes."""

from __future__ import annotations

import json
from types import SimpleNamespace

from clickscope.config import ClusterConfig, Limits
from clickscope.connection import Connection, QueryResult, fit_rows
from clickscope.tools.query import _note_size_cut


def _size(rows: list[list[object]]) -> int:
    return len(json.dumps(rows, ensure_ascii=False).encode("utf-8"))


class TestFitRows:
    def test_keeps_everything_under_budget(self) -> None:
        rows = [[i, "x" * 10] for i in range(5)]
        kept, omitted = fit_rows(rows, 10_000)
        assert kept == rows
        assert omitted == 0

    def test_cuts_from_the_end_and_stays_under_budget(self) -> None:
        rows = [[i, "y" * 1_000] for i in range(100)]
        kept, omitted = fit_rows(rows, 20_000)
        assert 0 < len(kept) < 100
        assert kept == rows[: len(kept)]
        assert omitted == 100 - len(kept)
        assert _size(kept) <= 20_000

    def test_one_row_bigger_than_budget_yields_no_rows(self) -> None:
        kept, omitted = fit_rows([["z" * 5_000]], 1_000)
        assert kept == []
        assert omitted == 1

    def test_zero_budget_turns_the_cap_off(self) -> None:
        rows = [["z" * 5_000]]
        assert fit_rows(rows, 0) == (rows, 0)

    def test_measures_bytes_not_characters(self) -> None:
        # Each "é" is two bytes in UTF-8: 600 of them do not fit in 1,000 bytes.
        kept, omitted = fit_rows([["é" * 600]], 1_000)
        assert (kept, omitted) == ([], 1)


class TestLimits:
    def test_env_sets_the_cap(self, monkeypatch) -> None:
        monkeypatch.setenv("CLICKSCOPE_MAX_RESPONSE_BYTES", "1234")
        assert Limits.from_env().max_response_bytes == 1234

    def test_profiles_can_override_the_cap(self) -> None:
        assert Limits().merged({"max_response_bytes": 99}, "test").max_response_bytes == 99

    def test_describe_reports_the_cap(self) -> None:
        assert Limits().describe()["max_response_bytes"] == 4_000_000


class TestExecute:
    def test_execute_cuts_rows_and_says_how_many(self) -> None:
        config = ClusterConfig(
            name="t", host="h", port=8123, username="u", database="d", secure=False,
            verify=True, connect_timeout=5, send_receive_timeout=30,
            limits=Limits(max_response_bytes=5_000),
        )
        conn = Connection(config)
        fake = SimpleNamespace(
            column_names=["raw_log"],
            result_rows=[("r" * 1_000,) for _ in range(20)],
            summary={"read_rows": "20", "elapsed_ns": "1000000"},
        )
        conn._client = SimpleNamespace(query=lambda *a, **k: fake)  # type: ignore[assignment]

        result = conn.execute("SELECT raw_log FROM t")
        assert 0 < result.row_count < 20
        assert result.rows_omitted == 20 - result.row_count
        assert result.to_dict()["rows_omitted"] == result.rows_omitted

    def test_result_without_a_cut_has_no_rows_omitted_key(self) -> None:
        result = QueryResult(columns=["a"], rows=[[1]], row_count=1, elapsed_ms=0)
        assert "rows_omitted" not in result.to_dict()


class TestNote:
    def test_note_marks_truncated_and_explains(self) -> None:
        payload: dict[str, object] = {"policy_notes": ["earlier"]}
        _note_size_cut(payload, 7, 4_000_000)
        assert payload["truncated"] is True
        notes = payload["policy_notes"]
        assert isinstance(notes, list) and notes[0] == "earlier"
        assert "7 more row(s)" in notes[1] and "max_response_bytes" in notes[1]

    def test_no_note_when_nothing_was_cut(self) -> None:
        payload: dict[str, object] = {}
        _note_size_cut(payload, 0, 4_000_000)
        assert payload == {}
