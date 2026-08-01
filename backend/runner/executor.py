"""Executes generated Playwright specs headlessly and collects structured results."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from ..config import settings
from ..models import CaseResult, RunConfig, StepResult, TestCase

Logger = Callable[[str], None]
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class PlaywrightRunner:
    def __init__(self, runner_dir: Optional[Path] = None, log: Optional[Logger] = None) -> None:
        self.runner_dir = Path(runner_dir or settings.runner_dir)
        self.log: Logger = log or (lambda _msg: None)

    # -- environment -------------------------------------------------------
    def npm_available(self) -> bool:
        return shutil.which("npm") is not None or shutil.which("npx") is not None

    def deps_installed(self) -> bool:
        return (self.runner_dir / "node_modules" / "@playwright" / "test").exists()

    def browsers_installed(self) -> bool:
        candidates = [
            Path.home() / ".cache" / "ms-playwright",                       # linux
            Path.home() / "Library" / "Caches" / "ms-playwright",           # macOS
            Path(os.getenv("LOCALAPPDATA", "")) / "ms-playwright",          # windows
            Path(os.getenv("PLAYWRIGHT_BROWSERS_PATH", "/nonexistent")),
        ]
        for base in candidates:
            try:
                if base.exists() and any(base.iterdir()):
                    return True
            except OSError:
                continue
        return False

    def ensure_setup(self, install_browsers: bool = True) -> None:
        if not self.npm_available():
            raise RuntimeError("Node.js / npm not found on PATH - install Node 18+ to run tests")
        if not self.deps_installed():
            self.log("Installing Playwright npm dependencies (first run only)...")
            self._run(["npm", "install", "--no-audit", "--no-fund"], timeout=900)
        if install_browsers and not self.browsers_installed():
            self.log(f"Downloading the {settings.browser} browser binary (first run only)...")
            self._run(["npx", "playwright", "install", "--with-deps", settings.browser], timeout=1800)

    def _run(self, cmd: List[str], timeout: int = 600) -> int:
        proc = subprocess.Popen(
            cmd,
            cwd=self.runner_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            clean = ANSI.sub("", line.rstrip())
            if clean:
                self.log(clean)
        return proc.wait(timeout=timeout)

    # -- execution ---------------------------------------------------------
    def execute(
        self,
        spec_code: str,
        run_id: str,
        run_dir: Path,
        config: RunConfig,
        cases: List[TestCase],
        screenshots: str = "every-step",
    ) -> Tuple[List[CaseResult], int, str]:
        """Write the spec, run it, return (results, exit_code, spec_path)."""
        test_dir = self.runner_dir / "tests" / run_id
        test_dir.mkdir(parents=True, exist_ok=True)
        spec_path = test_dir / "generated.spec.ts"
        spec_path.write_text(spec_code, encoding="utf-8")

        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "screenshots").mkdir(exist_ok=True)
        steps_file = run_dir / "steps.jsonl"
        steps_file.write_text("", encoding="utf-8")
        json_report = run_dir / "results.json"

        env = os.environ.copy()
        env.update(
            {
                "BASE_URL": config.base_url,
                "TEST_USERNAME": config.username,
                "TEST_PASSWORD": config.password,
                "HEADLESS": "true" if config.headless else "false",
                "BROWSER": config.browser or settings.browser,
                "TEST_TIMEOUT_MS": str(settings.test_timeout_ms),
                "AUTOTEST_TEST_DIR": str(test_dir),
                "AUTOTEST_ARTIFACTS": str(run_dir),
                "AUTOTEST_JSON_REPORT": str(json_report),
                "AUTOTEST_OUTPUT_DIR": str(run_dir / "test-results"),
                "AUTOTEST_SCREENSHOTS": screenshots,
                "FORCE_COLOR": "0",
                "CI": "1",
            }
        )

        cmd = ["npx", "playwright", "test", "--config", str(self.runner_dir / "playwright.config.ts")]
        self.log(f"$ {' '.join(cmd)}")
        started = time.time()
        proc = subprocess.Popen(
            cmd,
            cwd=self.runner_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            clean = ANSI.sub("", line.rstrip())
            if clean:
                self.log(clean)
        code = proc.wait()
        self.log(f"Playwright finished in {time.time() - started:.1f}s (exit {code})")

        results = collect_results(json_report, steps_file, cases)
        return results, code, str(spec_path)


# ---------------------------------------------------------------------------
# Result collection
# ---------------------------------------------------------------------------
def _iter_specs(node: Dict) -> Iterable[Dict]:
    for spec in node.get("specs", []) or []:
        yield spec
    for suite in node.get("suites", []) or []:
        yield from _iter_specs(suite)


def _case_id_from(title: str, annotations: List[Dict]) -> str:
    for a in annotations or []:
        if a.get("type") == "caseId" and a.get("description"):
            return str(a["description"])
    m = re.match(r"\s*([A-Za-z]{1,6}[-_]?\d+[\w\-]*)\s*[-:]", title or "")
    return m.group(1) if m else (title or "unknown")


def read_steps(steps_file: Path) -> Dict[str, List[StepResult]]:
    grouped: Dict[str, List[StepResult]] = {}
    if not steps_file.exists():
        return grouped
    for line in steps_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        step = StepResult(
            case_id=str(raw.get("caseId", "")),
            index=int(raw.get("index", 0)),
            title=str(raw.get("title", "")),
            status=raw.get("status", "passed"),
            duration_ms=int(raw.get("durationMs", 0)),
            screenshot=str(raw.get("screenshot", "")),
            error=str(raw.get("error", "")),
        )
        grouped.setdefault(step.case_id, []).append(step)
    for steps in grouped.values():
        steps.sort(key=lambda s: s.index)
    return grouped


def collect_results(json_report: Path, steps_file: Path, cases: List[TestCase]) -> List[CaseResult]:
    by_id = {c.id: c for c in cases}
    steps_by_case = read_steps(steps_file)
    results: List[CaseResult] = []
    seen: set[str] = set()

    report: Dict = {}
    if json_report.exists():
        try:
            report = json.loads(json_report.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            report = {}

    for suite in report.get("suites", []) or []:
        for spec in _iter_specs(suite):
            title = spec.get("title", "")
            for t in spec.get("tests", []) or []:
                annotations = t.get("annotations", [])
                case_id = _case_id_from(title, annotations)
                run = (t.get("results") or [{}])[-1]
                status = run.get("status", t.get("status", "skipped"))
                if status == "unexpected":
                    status = "failed"
                if status not in {"passed", "failed", "skipped", "timedOut"}:
                    status = "failed" if status else "skipped"
                errors = run.get("errors") or ([run["error"]] if run.get("error") else [])
                message = "\n".join(
                    ANSI.sub("", str(e.get("message", ""))) for e in errors if isinstance(e, dict)
                ).strip()
                case = by_id.get(case_id)
                steps = steps_by_case.get(case_id, [])
                results.append(
                    CaseResult(
                        case_id=case_id,
                        title=(case.title if case else title),
                        status=status,
                        duration_ms=int(run.get("duration", 0)),
                        error=message[:4000],
                        steps=steps,
                        priority=(case.priority if case else "medium"),
                        excel_row=(case.excel_row if case else None),
                    )
                )
                seen.add(case_id)

    # Anything Playwright never reported (crash / compile error) is still listed.
    for case in cases:
        if case.id in seen:
            continue
        steps = steps_by_case.get(case.id, [])
        failed = [s for s in steps if s.status == "failed"]
        results.append(
            CaseResult(
                case_id=case.id,
                title=case.title,
                status="failed" if failed else "skipped",
                duration_ms=sum(s.duration_ms for s in steps),
                error=(failed[0].error if failed else "Test did not execute"),
                steps=steps,
                priority=case.priority,
                excel_row=case.excel_row,
            )
        )

    order = {c.id: i for i, c in enumerate(cases)}
    results.sort(key=lambda r: order.get(r.case_id, 10_000))
    return results
