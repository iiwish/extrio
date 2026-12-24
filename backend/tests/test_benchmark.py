import argparse
import importlib.util
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("extrio_benchmark_test", Path(__file__).resolve().parents[2] / "scripts/benchmark.py")
benchmark = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = benchmark
SPEC.loader.exec_module(benchmark)


def sample(run_index=1):
    return benchmark.RunSample(
        collector_index=1,
        run_index=run_index,
        run_id=f"run_{run_index}",
        status="succeeded",
        stop_reason="no_next_page",
        pages=7,
        list_pages=3,
        detail_pages=4,
        accepted=4,
        rejected=0,
        new_items=4 if run_index == 1 else 0,
        updated_items=0,
        unchanged_items=0 if run_index == 1 else 4,
        duration_seconds=0.01,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"accepted": 0, "detail_pages": 0, "new_items": 0},
        {"detail_pages": 0},
        {"accepted": 3},
        {"rejected": 1},
        {"new_items": 0, "unchanged_items": 4},
        {"updated_items": 1},
        {"status": "failed"},
    ],
)
async def test_benchmark_fails_on_missing_extraction_or_entity_work(monkeypatch, change, capsys):
    monkeypatch.setattr(benchmark, "setup_collectors", lambda *args: ["collector_test"])

    async def execute(*args):
        return [replace(sample(), **change)]

    monkeypatch.setattr(benchmark, "execute_runs", execute)
    assert await benchmark.run_benchmark(argparse.Namespace(collectors=1, pages=1), 12345) == 1
    assert "FAILED" in capsys.readouterr().err


async def test_benchmark_checks_repeat_observations_and_all_requested_runs(monkeypatch):
    monkeypatch.setattr(benchmark, "setup_collectors", lambda *args: ["collector_test"])

    async def execute(*args):
        return [sample(), sample(2)]

    monkeypatch.setattr(benchmark, "execute_runs", execute)
    args = argparse.Namespace(collectors=1, pages=2)
    assert await benchmark.run_benchmark(args, 12345) == 0

    async def incorrect_repeat(*args):
        return [sample(), replace(sample(2), new_items=4, unchanged_items=0)]

    monkeypatch.setattr(benchmark, "execute_runs", incorrect_repeat)
    assert await benchmark.run_benchmark(args, 12345) == 1

    async def missing_run(*args):
        return [sample()]

    monkeypatch.setattr(benchmark, "execute_runs", missing_run)
    assert await benchmark.run_benchmark(args, 12345) == 1


@pytest.mark.parametrize("year", [2026, 2040])
def test_benchmark_fixture_dates_stay_in_the_default_collection_window(monkeypatch, year):
    from extrio import demo

    monkeypatch.setattr(demo, "NOTICES", list(demo.NOTICES))
    now = datetime(year, 10, 6, tzinfo=UTC)
    assert benchmark.prepare_demo_fixture(now) == 4
    for notice in demo.NOTICES:
        published = datetime.fromisoformat(notice[4])
        assert 0 < (now - published).total_seconds() < 30 * 86400
        assert notice[4] in demo.tender_detail(notice[0])
        assert notice[4] in demo.advisory_detail(notice[0])


def test_advisory_demo_source_uses_neutral_fields_and_warnings():
    from extrio import demo
    from extrio.config import get_settings
    from extrio.contracts import ContractBundle
    from extrio.harvest import build_candidate

    contracts = ContractBundle(get_settings().contracts_path)
    collector = {
        "id": "collector_demo_advisories",
        "collectionId": "collection_release_advisories",
        "collectionVersion": "1.0",
        "sourceUrl": "http://127.0.0.1:8000/demo/advisories",
        "sourceHost": "127.0.0.1",
        "name": "发布日志与安全通告演示源",
        "intent": "采集公开软件发布日志与安全通告，提取标题、发布方、组件、发布日期、详情链接和正文。",
    }
    candidate = build_candidate(
        collector,
        contracts,
        demo.advisory_list(),
        [("http://127.0.0.1:8000/demo/advisories/4f82", demo.advisory_detail("4f82"))],
    )
    fields_by_key = {field["key"]: field for field in candidate["fields"]}
    labels = {field["label"] for field in candidate["fields"]}
    warnings = [field["warning"] for field in candidate["fields"] if field["warning"]]

    assert "采购单位" not in labels
    assert "预算金额" not in labels
    assert all("预算" not in warning for warning in warnings)
    assert fields_by_key["publisher"]["label"] == "发布方"
    assert fields_by_key["publisher"]["sample"] == "Python Security Response Team"
    assert fields_by_key["severity"]["label"] == "CVSS 评分"
    assert fields_by_key["severity"]["sample"] == "9.8"
    assert "CVSS" in (fields_by_key["severity"]["warning"] or "")


def test_benchmark_gather_spec_supports_advisories_and_legacy_tenders():
    from extrio import demo
    from extrio.harvest import contract_field_values, discover_from_spec

    advisory_url = "http://127.0.0.1:8000/demo/advisories"
    advisory_spec = benchmark.build_gather_spec("col_adv", advisory_url, "127.0.0.1")
    adv_links, _ = discover_from_spec(demo.advisory_list(), advisory_url, advisory_spec["collect"]["list"])
    assert len(adv_links) == 2
    adv_values = contract_field_values(
        demo.advisory_detail("4f82"),
        adv_links[0],
        advisory_spec["collect"]["detail"]["fields"],
    )
    assert adv_values["title"] == demo.NOTICES[0][1]
    assert adv_values["publisher"] == "Python Security Response Team"
    assert adv_values["component"] == "CPython"
    assert adv_values["cvssScore"] == 9.8

    tender_url = "http://127.0.0.1:8000/demo/tenders?benchmarkCollector=1"
    tender_spec = benchmark.build_gather_spec("col_tender", tender_url, "127.0.0.1")
    tender_links, _ = discover_from_spec(demo.tender_list(), tender_url, tender_spec["collect"]["list"])
    assert len(tender_links) == 2
    tender_values = contract_field_values(
        demo.tender_detail("4f82"),
        tender_links[0],
        tender_spec["collect"]["detail"]["fields"],
    )
    assert tender_values["title"] == demo.NOTICES[0][1]
    assert tender_values["buyer"] == "Python Security Response Team"
    assert tender_values["region"] == "CPython"
    assert tender_values["budgetAmount"] == 9.8
