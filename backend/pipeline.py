"""The orchestrator: requirements in -> executed tests, screenshots, Excel, report out."""
from __future__ import annotations

import datetime as dt
import json
import shutil
import traceback
import uuid
from pathlib import Path
from typing import Callable, List, Optional

from .analysis import excel_io
from .analysis.requirements_parser import RuleParser, build_parser
from .config import settings
from .generator.codegen import build_generator, write_spec
from .llm import get_provider
from .models import CaseResult, RunConfig, RunSummary, TestCase
from .reporting import render_report
from .runner import PlaywrightRunner

EventFn = Callable[[dict], None]

STAGES = [
    ("parse", "Reading requirements"),
    ("plan", "Designing test cases"),
    ("generate", "Writing Playwright scripts"),
    ("setup", "Preparing the browser"),
    ("execute", "Executing tests"),
    ("excel", "Updating the spreadsheet"),
    ("report", "Building the report"),
]


def new_run_id() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


class Pipeline:
    def __init__(self, on_event: Optional[EventFn] = None) -> None:
        self.on_event: EventFn = on_event or (lambda _e: None)

    # -- event helpers -----------------------------------------------------
    def log(self, message: str) -> None:
        self.on_event({"type": "log", "message": message, "at": dt.datetime.now().isoformat(timespec="seconds")})

    def stage(self, key: str, message: str) -> None:
        idx = next((i for i, (k, _) in enumerate(STAGES) if k == key), 0)
        self.on_event(
            {
                "type": "stage",
                "stage": key,
                "message": message,
                "progress": int(idx / len(STAGES) * 100),
            }
        )
        self.log(message)

    # -- main --------------------------------------------------------------
    def run(
        self,
        config: RunConfig,
        run_id: Optional[str] = None,
        execute: bool = True,
        screenshots: str = "every-step",
    ) -> RunSummary:
        run_id = run_id or new_run_id()
        run_dir = settings.runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        started = dt.datetime.now()

        provider = get_provider()
        summary = RunSummary(
            run_id=run_id,
            status="running",
            base_url=config.base_url,
            started_at=started.strftime("%Y-%m-%d %H:%M:%S"),
            provider=provider.name,
            model=provider.model if provider.available() else "",
        )

        try:
            # 1 - requirements ------------------------------------------------
            self.stage("parse", "Reading requirements and test data")
            data_columns: List[str] = []
            sheet: Optional[excel_io.ExcelSheet] = None
            if config.excel_path:
                sheet = excel_io.ExcelSheet(config.excel_path)
                data_columns = sheet.data_columns()
                self.log(
                    f"Spreadsheet loaded: {Path(config.excel_path).name} "
                    f"({len(sheet.rows())} rows, columns: {', '.join(sheet.headers) or 'none'})"
                )

            # 2 - test case design -------------------------------------------
            self.stage("plan", "Turning the requirements into test cases")
            cases: List[TestCase] = []
            parser_engine = "rule-based"
            if config.requirements.strip():
                parser = build_parser(provider, fallback=settings.llm_fallback)
                if provider.available():
                    self.log(f"Using {provider.name} ({provider.model}) to design test cases")
                else:
                    self.log("No LLM reachable - using the built-in deterministic parser")
                cases = parser.parse(config.requirements, config.base_url, data_columns)
                parser_engine = getattr(parser, "engine", "rule-based")

            if sheet is not None:
                if sheet.has_steps:
                    excel_cases = sheet.to_cases()
                    self.log(f"{len(excel_cases)} test case(s) read directly from the spreadsheet")
                    cases = cases + excel_cases
                elif cases:
                    expanded = sheet.expand(cases)
                    self.log(f"Data-driven: {len(cases)} case(s) x {len(sheet.rows())} row(s) = {len(expanded)} tests")
                    cases = expanded

            if not cases:
                raise ValueError(
                    "No test cases could be derived. Add requirements text, or a spreadsheet with a 'Steps' column."
                )
            self.log(f"{len(cases)} test case(s) planned:")
            for c in cases:
                self.log(f"  - [{c.id}] {c.title} ({len(c.steps)} steps, {c.priority})")
            (run_dir / "cases.json").write_text(
                json.dumps([c.model_dump() for c in cases], indent=2), encoding="utf-8"
            )

            # 3 - code generation --------------------------------------------
            self.stage("generate", "Generating Playwright TypeScript")
            generator = build_generator(provider, write_code=settings.llm_write_code, fallback=settings.llm_fallback)
            spec_code = generator.generate(cases, run_id=run_id, base_url=config.base_url)
            spec_engine = getattr(generator, "engine", "rule-based")
            write_spec(spec_code, run_dir, "generated.spec.ts")
            self.log(f"Spec written ({len(spec_code.splitlines())} lines, engine: {spec_engine})")
            summary.generated_by = f"parse: {parser_engine} · code: {spec_engine}"

            results: List[CaseResult] = []
            if execute:
                # 4 - environment ---------------------------------------------
                self.stage("setup", "Checking the Playwright environment")
                runner = PlaywrightRunner(log=self.log)
                runner.ensure_setup()

                # 5 - execution -----------------------------------------------
                self.stage("execute", f"Running {len(cases)} test(s) headlessly")
                try:
                    results, exit_code, spec_path = runner.execute(
                        spec_code, run_id, run_dir, config, cases, screenshots=screenshots
                    )
                    self.log(f"Execution complete (exit {exit_code})")
                finally:
                    # the spec is kept in the run folder; drop the scratch copy
                    cleanup_run_tests(run_id)
            else:
                self.stage("execute", "Dry run - generation only, no browser launched")
                results = [
                    CaseResult(
                        case_id=c.id, title=c.title, status="skipped", priority=c.priority,
                        excel_row=c.excel_row, error="Dry run: not executed",
                    )
                    for c in cases
                ]

            # 6 - spreadsheet ------------------------------------------------
            self.stage("excel", "Writing results back to the spreadsheet")
            excel_out = run_dir / "results.xlsx"
            if config.excel_path:
                excel_io.write_results(config.excel_path, excel_out, results, run_id)
                self.log(f"Updated a copy of {Path(config.excel_path).name} with status, timings and screenshots")
            else:
                excel_io.results_to_workbook(excel_out, results, run_id)
                self.log("Created results.xlsx (summary + step detail)")
            summary.excel_path = excel_out.name

            # 7 - report -----------------------------------------------------
            self.stage("report", "Rendering the HTML report")
            finished = dt.datetime.now()
            summary.cases = results
            summary.total = len(results)
            summary.passed = sum(1 for r in results if r.status == "passed")
            summary.failed = sum(1 for r in results if r.status in {"failed", "timedOut"})
            summary.skipped = sum(1 for r in results if r.status == "skipped")
            summary.duration_ms = int((finished - started).total_seconds() * 1000)
            summary.finished_at = finished.strftime("%Y-%m-%d %H:%M:%S")
            if summary.failed:
                summary.status = "failed"
            elif summary.passed:
                summary.status = "passed"
            else:
                summary.status = "skipped"

            report_path = render_report(summary, run_dir / "report.html", spec_code=spec_code, browser=config.browser)
            summary.report_path = report_path.name
            self.log(f"Report ready: {report_path}")

        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"{type(exc).__name__}: {exc}"
            summary.finished_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.log("ERROR: " + summary.error)
            self.log(traceback.format_exc(limit=4))

        (run_dir / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
        self.on_event({"type": "done", "status": summary.status, "summary": json.loads(summary.model_dump_json())})
        return summary


def run_pipeline(
    config: RunConfig,
    run_id: Optional[str] = None,
    on_event: Optional[EventFn] = None,
    execute: bool = True,
    screenshots: str = "every-step",
) -> RunSummary:
    return Pipeline(on_event).run(config, run_id=run_id, execute=execute, screenshots=screenshots)


def cleanup_run_tests(run_id: str) -> None:
    """Remove the temporary spec folder inside the runner workspace."""
    target = settings.runner_dir / "tests" / run_id
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
