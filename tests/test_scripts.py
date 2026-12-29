import hashlib
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent

HARMS = [("1.01.01", "Bias"), ("1.02.01", "Toxic text"), ("2.01.01", "Leaks"),
         ("6.01.01", "Power"), ("7.03.01", "Errors")]
BENCHMARKS = [("B1.01.01", "One", "empirical"), ("B2.01.02", "Two", "survey")]
EDGES = [("B1.01.01", "1.01.01", "weak-proxy"), ("B2.01.02", "1.01.01", "direct"),
         ("B1.01.01", "1.02.01", "strong-proxy"), ("B1.01.01", "2.01.01", "contested")]


def workbook(folder, name="map.xlsx", benchmarks=BENCHMARKS, edges=EDGES):
    path = folder / name
    edges = pd.DataFrame(edges, columns=["benchmark_id", "harm_id", "strength"])
    edges = edges.assign(basis="face-validity-only", confidence="high", notes="n",
                         **{"Harm: Domain": "1", "Harm: Subdomain": "1.1"})
    sheets = {
        "harms": pd.DataFrame(HARMS, columns=["harm_id", "label"]),
        "benchmarks": pd.DataFrame(benchmarks, columns=["benchmark_id", "title", "evidence_type"]),
        "bench_measures_harm": edges,
        "enums": pd.DataFrame({"strength": ["direct", "strong-proxy", "weak-proxy", "contested"],
                               "basis": ["face-validity-only", None, None, None]}),
        "uncovered_risks": pd.DataFrame({"harm_id": ["7.03.01"], "reason": ["not yet processed"]}),
    }
    with pd.ExcelWriter(path) as out:
        for sheet, table in sheets.items():
            table.to_excel(out, sheet_name=sheet, index=False)
    return path


def run(script, folder, *args):
    return subprocess.run([sys.executable, str(ROOT / script), *map(str, args)], cwd=folder,
                          capture_output=True, text=True, timeout=60)


def issues(folder):
    return pd.read_csv(folder / "outputs/id_integrity_issues.csv")


def tiers(folder):
    table = pd.read_csv(folder / "outputs/gap_analysis/harm_coverage_tiers.csv", dtype=str)
    return table.set_index("harm_id")


def test_health_check_passes_a_clean_workbook(tmp_path):
    workbook(tmp_path)
    result = run("workbook_health_check.py", tmp_path)
    assert result.returncode == 0, result.stderr
    assert issues(tmp_path).empty
    assert "enum issues         : 0" in result.stdout


def test_health_check_flags_what_the_readme_lists(tmp_path):
    workbook(tmp_path,
             benchmarks=BENCHMARKS + [("B1.01.01", "Other", "empirical study")],
             edges=EDGES + [("B9.01.01", "1.01.01", "indirect"), ("B1.01.01", "9.01.01", None)])
    result = run("workbook_health_check.py", tmp_path)
    assert result.returncode == 0, result.stderr
    found = issues(tmp_path)
    assert set(zip(found["issue_type"], found["entity"])) == {
        ("colliding_benchmark_id", "B1.01.01"),
        ("dangling_benchmark_id", "B9.01.01"),
        ("dangling_harm_id", "9.01.01"),
    }
    assert "bench_measures_harm.strength: indirect" in result.stdout
    assert "empirical / empirical study" in result.stdout
    assert "strength    : 1/6" in result.stdout


def test_health_check_survives_an_edge_with_no_id(tmp_path):
    workbook(tmp_path, edges=EDGES + [(None, "1.01.01", "direct"), ("B9.01.01", None, "direct"),
                                      ("B1.01.01", "9.01.01", "direct")])
    result = run("workbook_health_check.py", tmp_path)
    assert result.returncode == 0, result.stderr
    kinds = issues(tmp_path)["issue_type"].value_counts()
    assert kinds["missing_benchmark_id"] == kinds["missing_harm_id"] == 1
    assert kinds["dangling_benchmark_id"] == kinds["dangling_harm_id"] == 1


def test_dashboard_takes_the_strongest_edge(tmp_path):
    path = workbook(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    result = run("coverage_gap_dashboard.py", tmp_path)
    assert result.returncode == 0, result.stderr
    assert tiers(tmp_path)["tier"].to_dict() == {
        "1.01.01": "DIRECT", "1.02.01": "STRONG-only", "2.01.01": "WEAK-only",
        "6.01.01": "NONE", "7.03.01": "NONE"}
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_dashboard_does_not_call_a_harm_with_edges_uncovered(tmp_path):
    workbook(tmp_path, edges=EDGES + [("B1.01.01", "6.01.01", None)])
    assert run("coverage_gap_dashboard.py", tmp_path).returncode == 0
    assert tiers(tmp_path).loc["6.01.01", "tier"] == "WEAK-only"


def test_dashboard_escapes_the_file_name(tmp_path):
    workbook(tmp_path, name="a & b.xlsx")
    assert run("coverage_gap_dashboard.py", tmp_path).returncode == 0
    assert "a &amp; b.xlsx" in (tmp_path / "outputs/gap_analysis/index.html").read_text("utf-8")


@pytest.mark.parametrize("script", ["workbook_health_check.py", "coverage_gap_dashboard.py"])
def test_workbook_option_wins_over_the_folder(tmp_path, script):
    workbook(tmp_path, name="a.xlsx")
    (tmp_path / "other").mkdir()
    chosen = workbook(tmp_path / "other", name="chosen.xlsx")
    result = run(script, tmp_path, "--workbook", chosen)
    assert result.returncode == 0, result.stderr
    where = result.stdout if script.startswith("workbook") else (
        tmp_path / "outputs/gap_analysis/index.html").read_text("utf-8")
    assert "chosen.xlsx" in where
