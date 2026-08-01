"""Browser-free tests for the parsing / generation / reporting layers.

    python -m pytest tests -q      (or)      python tests/test_pipeline.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.analysis import excel_io  # noqa: E402
from backend.analysis.requirements_parser import RuleParser, line_to_step  # noqa: E402
from backend.generator.codegen import DeterministicGenerator, validate_spec  # noqa: E402
from backend.llm.providers import extract_json  # noqa: E402
from backend.models import CaseResult, RunSummary, StepResult  # noqa: E402
from backend.reporting import render_report  # noqa: E402
from backend.runner.executor import collect_results  # noqa: E402

REQUIREMENTS = """Test case: Successful login
Priority: critical
1. Go to the login page
2. Enter {{username}} in the Username field
3. Enter {{password}} in the Password field
4. Click the Login button
5. The url should contain /inventory.html
6. Verify that "Products" is displayed

Test case: Wrong password is rejected
1. Go to the login page
2. Enter {{username}} in the Username field
3. Enter "wrong_password" in the Password field
4. Click Login
5. Should see "Username and password do not match"
"""


def test_step_translation():
    s = line_to_step("2. Enter {{username}} in the Username field")
    assert s.action == "fill" and s.target.lower() == "username" and s.value == "{{username}}"

    s = line_to_step("Click the Login button")
    assert s.action == "click" and s.target == "Login"

    s = line_to_step('Should see "Password is required"')
    assert s.action == "expect_text" and s.value == "Password is required"

    s = line_to_step("The url should contain /inventory.html")
    assert s.action == "expect_url" and s.value == "/inventory.html"

    assert line_to_step("Priority: critical") is None, "metadata must not become a step"
    print("✓ step translation")


def test_rule_parser():
    cases = RuleParser().parse(REQUIREMENTS, "https://example.com")
    assert len(cases) == 2, cases
    first = cases[0]
    assert first.priority == "critical"
    assert first.steps[0].action == "goto"
    assert any(s.action.startswith("expect") for s in first.steps)
    assert all(s.action != "click" or s.target for s in first.steps)
    print(f"✓ rule parser -> {len(cases)} cases, {sum(len(c.steps) for c in cases)} steps")
    return cases


def test_codegen(cases):
    code = DeterministicGenerator().generate(cases, run_id="unit", base_url="https://example.com")
    problems = validate_spec(code, cases)
    assert not problems, problems
    assert "process.env.TEST_PASSWORD" in code
    assert "wrong_password" in code
    assert "{{password}}" not in code, "credential placeholders must be replaced by env vars"
    for case in cases:
        assert f'initCase("{case.id}"' in code
    print(f"✓ codegen -> {len(code.splitlines())} lines, no static problems")
    return code


def test_excel_roundtrip(tmp: Path):
    sys.path.insert(0, str(ROOT / "samples"))
    from make_samples import data_sets, full_cases  # noqa: E402

    data_path, cases_path = data_sets(), full_cases()

    # sheet with a Steps column -> full test cases
    sheet_cases, cols = excel_io.load_cases(cases_path)
    assert len(sheet_cases) == 3, sheet_cases
    assert sheet_cases[0].id == "TC-101" and sheet_cases[0].excel_row == 2
    assert any(s.action == "fill" for s in sheet_cases[0].steps)

    # sheet without steps -> data sets multiplied across the parsed cases
    template = RuleParser().parse(REQUIREMENTS, "https://example.com")
    expanded, cols = excel_io.load_cases(data_path, template_cases=template)
    assert len(expanded) == len(template) * 4, len(expanded)
    assert "Username" in cols
    # placeholders resolved from the row
    assert expanded[0].data.get("Username") == "standard_user"

    # write results back
    results = [
        CaseResult(
            case_id=c.id, title=c.title, status="passed" if i % 3 else "failed",
            duration_ms=1200 + i * 30, excel_row=c.excel_row, priority=c.priority,
            error="" if i % 3 else "Timed out waiting for locator",
            steps=[StepResult(case_id=c.id, index=1, title="Open the app", screenshot=f"{c.id}-01.png")],
        )
        for i, c in enumerate(sheet_cases)
    ]
    out = excel_io.write_results(cases_path, tmp / "results.xlsx", results, run_id="unit")
    wb = excel_io.load_workbook(out) if hasattr(excel_io, "load_workbook") else None
    from openpyxl import load_workbook

    wb = load_workbook(out)
    assert "Run Summary" in wb.sheetnames
    ws = wb["Test Cases"]
    headers = [c.value for c in ws[1]]
    assert "Status" in headers and "Screenshots" in headers
    status_col = headers.index("Status") + 1
    assert ws.cell(row=2, column=status_col).value in {"PASSED", "FAILED"}

    scratch = excel_io.results_to_workbook(tmp / "fresh.xlsx", results, run_id="unit")
    assert scratch.exists()
    print("✓ excel round-trip (read cases, expand data sets, write results)")


def test_result_collection(tmp: Path):
    cases = RuleParser().parse(REQUIREMENTS, "https://example.com")
    steps_file = tmp / "steps.jsonl"
    lines = []
    for case in cases:
        for i, step in enumerate(case.steps, start=1):
            failed = case.id == "TC-002" and i == len(case.steps)
            lines.append(json.dumps({
                "caseId": case.id, "caseTitle": case.title, "index": i, "title": step.label(),
                "status": "failed" if failed else "passed", "durationMs": 120 + i * 10,
                "screenshot": f"{case.id.lower()}-{i:02d}.png",
                "error": "expected 'Username and password do not match'" if failed else "",
            }))
    steps_file.write_text("\n".join(lines), encoding="utf-8")

    report = {
        "suites": [{
            "specs": [
                {"title": f"{c.id} - {c.title}", "tests": [{
                    "annotations": [{"type": "caseId", "description": c.id}],
                    "results": [{"status": "passed" if c.id == "TC-001" else "failed",
                                 "duration": 2400,
                                 "errors": [] if c.id == "TC-001" else [{"message": "assertion failed"}]}],
                }]} for c in cases
            ]
        }]
    }
    json_report = tmp / "results.json"
    json_report.write_text(json.dumps(report), encoding="utf-8")

    results = collect_results(json_report, steps_file, cases)
    assert len(results) == 2
    assert results[0].status == "passed" and results[1].status == "failed"
    assert len(results[0].steps) == len(cases[0].steps)
    assert results[1].steps[-1].status == "failed"
    print(f"✓ result collection -> {sum(len(r.steps) for r in results)} steps mapped to {len(results)} cases")
    return results


def test_report(tmp: Path, results, spec_code: str):
    summary = RunSummary(
        run_id="unit-test", status="failed", base_url="https://example.com",
        started_at="2026-07-31 10:00:00", finished_at="2026-07-31 10:00:09", duration_ms=9000,
        total=len(results), passed=sum(1 for r in results if r.status == "passed"),
        failed=sum(1 for r in results if r.status == "failed"),
        provider="ollama", model="qwen2.5-coder:7b", generated_by="parse: rule-based · code: rule-based",
        excel_path="results.xlsx", cases=results,
    )
    path = render_report(summary, tmp / "report.html", spec_code=spec_code, browser="chromium")
    html = path.read_text(encoding="utf-8")
    assert "Automated Test Report" in html
    assert 'src="screenshots/' in html
    assert "TC-002" in html
    assert "<script>" in html
    thumbs = html.count('class="shot"')
    print(f"✓ html report -> {len(html) // 1024} KB, {thumbs} screenshot thumbnails")
    return path


def test_json_extraction():
    assert extract_json('```json\n[{"a": 1},]\n```') == [{"a": 1}]
    assert extract_json('Sure! Here you go: {"b": 2}') == {"b": 2}
    print("✓ tolerant JSON extraction")


def main() -> int:
    tmp = ROOT / "runs" / "_unit"
    tmp.mkdir(parents=True, exist_ok=True)
    test_step_translation()
    cases = test_rule_parser()
    code = test_codegen(cases)
    test_excel_roundtrip(tmp)
    results = test_result_collection(tmp)
    report = test_report(tmp, results, code)
    test_json_extraction()
    print(f"\nAll checks passed. Sample report: {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
