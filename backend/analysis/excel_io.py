"""Excel round-trip: read test cases / data sets in, write results back out."""
from __future__ import annotations

import copy
import datetime as dt
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ..models import CaseResult, TestCase, TestStep
from .requirements_parser import line_to_step, resolve_placeholders

# --- column aliases ---------------------------------------------------------
ID_COLS = {"id", "test id", "test case id", "tc id", "tcid", "case id"}
TITLE_COLS = {"title", "test case", "test name", "scenario", "name", "test scenario", "description"}
STEP_COLS = {"steps", "test steps", "step", "actions", "action", "procedure"}
EXPECTED_COLS = {"expected", "expected result", "expected results", "expected outcome", "acceptance criteria"}
PRIORITY_COLS = {"priority", "severity"}
SKIP_COLS = {"run", "execute", "enabled", "active"}
RESULT_COLS = ["Status", "Duration (s)", "Failed Step", "Error", "Screenshots", "Executed At"]

STATUS_FILL = {
    "passed": PatternFill("solid", fgColor="C6EFCE"),
    "failed": PatternFill("solid", fgColor="FFC7CE"),
    "skipped": PatternFill("solid", fgColor="FFEB9C"),
    "timedOut": PatternFill("solid", fgColor="FFC7CE"),
}
STATUS_FONT = {
    "passed": Font(color="006100", bold=True),
    "failed": Font(color="9C0006", bold=True),
    "skipped": Font(color="9C5700", bold=True),
    "timedOut": Font(color="9C0006", bold=True),
}
HEADER_FILL = PatternFill("solid", fgColor="1F2A44")
HEADER_FONT = Font(color="FFFFFF", bold=True)
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _norm(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().lower()


def _split_steps(cell: str) -> List[str]:
    text = str(cell or "")
    parts = re.split(r"[\r\n]+|(?<=[.;])\s*(?=\d+[.)]\s)|\s*;\s*|\s*\|\s*", text)
    return [p.strip() for p in parts if p and p.strip()]


class ExcelSheet:
    """A parsed spreadsheet: header row + data rows, with column classification."""

    def __init__(self, path: str | Path, sheet: Optional[str] = None) -> None:
        self.path = Path(path)
        self.wb = load_workbook(self.path)
        self.ws = self.wb[sheet] if sheet else self.wb[self.wb.sheetnames[0]]
        self.header_row, self.headers = self._find_header()
        self.index = {_norm(h): i for i, h in enumerate(self.headers) if str(h).strip()}

    # -- structure ---------------------------------------------------------
    def _find_header(self) -> Tuple[int, List[str]]:
        for row_idx, row in enumerate(self.ws.iter_rows(min_row=1, max_row=12, values_only=True), start=1):
            filled = [c for c in row if str(c or "").strip()]
            if len(filled) >= 2:
                return row_idx, ["" if c is None else str(c).strip() for c in row]
        return 1, []

    def _col(self, aliases: set) -> Optional[int]:
        for key, idx in self.index.items():
            if key in aliases:
                return idx
        return None

    @property
    def has_steps(self) -> bool:
        return self._col(STEP_COLS) is not None

    def data_columns(self) -> List[str]:
        reserved = ID_COLS | TITLE_COLS | STEP_COLS | EXPECTED_COLS | PRIORITY_COLS | SKIP_COLS
        reserved |= {r.lower() for r in RESULT_COLS}
        return [h for h in self.headers if h.strip() and _norm(h) not in reserved]

    def rows(self) -> List[Tuple[int, Dict[str, object]]]:
        out: List[Tuple[int, Dict[str, object]]] = []
        for r in range(self.header_row + 1, self.ws.max_row + 1):
            values = [self.ws.cell(row=r, column=c + 1).value for c in range(len(self.headers))]
            if not any(str(v or "").strip() for v in values):
                continue
            record = {self.headers[i]: values[i] for i in range(len(self.headers)) if self.headers[i].strip()}
            skip_col = self._col(SKIP_COLS)
            if skip_col is not None:
                flag = _norm(values[skip_col])
                if flag in {"n", "no", "false", "0", "skip"}:
                    continue
            out.append((r, record))
        return out

    # -- test case extraction ---------------------------------------------
    def to_cases(self) -> List[TestCase]:
        """Rows that already describe full test cases (a Steps column exists)."""
        i_id, i_title = self._col(ID_COLS), self._col(TITLE_COLS)
        i_steps, i_exp = self._col(STEP_COLS), self._col(EXPECTED_COLS)
        i_prio = self._col(PRIORITY_COLS)
        data_cols = self.data_columns()

        cases: List[TestCase] = []
        for n, (row_idx, record) in enumerate(self.rows(), start=1):
            vals = list(record.values())
            keys = list(record.keys())

            def cell(idx: Optional[int]) -> str:
                if idx is None:
                    return ""
                header = self.headers[idx]
                return "" if header not in record else str(record[header] or "").strip()

            steps: List[TestStep] = []
            for line in _split_steps(cell(i_steps)):
                s = line_to_step(line)
                if s:
                    steps.append(s)
            expected = cell(i_exp)
            if expected and not any(s.action.startswith("expect") for s in steps):
                steps.append(TestStep(action="expect_text", value=expected, description=f"Verify: {expected}"))
            if not steps:
                continue
            if not any(s.action == "goto" for s in steps):
                steps.insert(0, TestStep(action="goto", target="", description="Open the application"))

            data = {k: record.get(k) for k in data_cols if str(record.get(k) or "").strip()}
            prio = _norm(cell(i_prio))
            case = TestCase(
                id=cell(i_id) or f"XL-{n:03d}",
                title=cell(i_title) or f"Row {row_idx}",
                priority=prio if prio in {"low", "medium", "high", "critical"} else "medium",
                steps=steps,
                expected=expected,
                data=data,
                source="excel",
                excel_row=row_idx,
            )
            resolve_placeholders([case], {k: str(v) for k, v in data.items()})
            _inject_row_values(case, data)
            cases.append(case)
        return cases

    def expand(self, template_cases: List[TestCase]) -> List[TestCase]:
        """No Steps column: treat every row as a data set for the parsed cases."""
        data_cols = self.data_columns()
        out: List[TestCase] = []
        for row_idx, record in self.rows():
            data = {k: record.get(k) for k in data_cols if str(record.get(k) or "").strip()}
            if not data:
                continue
            for base in template_cases:
                case = copy.deepcopy(base)
                case.id = f"{base.id}-R{row_idx}"
                label = next(iter(data.values()), row_idx)
                case.title = f"{base.title} [{label}]"
                case.data = data
                case.source = "excel"
                case.excel_row = row_idx
                resolve_placeholders([case], {k: str(v) for k, v in data.items()})
                _inject_row_values(case, data)
                out.append(case)
        return out


def _inject_row_values(case: TestCase, data: Dict[str, object]) -> None:
    """Fill any empty `fill` step whose target matches a data column header."""
    lookup = {_norm(k): ("" if v is None else str(v)) for k, v in data.items()}
    for step in case.steps:
        if step.action == "fill" and not step.value:
            key = _norm(step.target)
            for col, val in lookup.items():
                if key and (key in col or col in key):
                    step.value = val
                    break


def load_cases(
    path: str | Path,
    template_cases: Optional[List[TestCase]] = None,
) -> Tuple[List[TestCase], List[str]]:
    """Returns (cases, data_column_names)."""
    sheet = ExcelSheet(path)
    cols = sheet.data_columns()
    if sheet.has_steps:
        return sheet.to_cases(), cols
    if template_cases:
        return sheet.expand(template_cases), cols
    return [], cols


# ---------------------------------------------------------------------------
# Write results back
# ---------------------------------------------------------------------------
def write_results(
    src_path: str | Path,
    out_path: str | Path,
    results: List[CaseResult],
    run_id: str = "",
) -> Path:
    """Copy the source workbook and stamp per-row execution results into it."""
    src_path, out_path = Path(src_path), Path(out_path)
    sheet = ExcelSheet(src_path)
    ws, wb = sheet.ws, sheet.wb

    by_row = {r.excel_row: r for r in results if r.excel_row}
    # several data-driven cases can map to one row -> failure wins
    for r in results:
        if r.excel_row and r.status in {"failed", "timedOut"}:
            by_row[r.excel_row] = r

    start = len(sheet.headers) + 1
    existing = {_norm(h): i + 1 for i, h in enumerate(sheet.headers) if str(h).strip()}
    col_of: Dict[str, int] = {}
    for i, name in enumerate(RESULT_COLS):
        col_of[name] = existing.get(_norm(name), start + i)

    for name, col in col_of.items():
        cell = ws.cell(row=sheet.header_row, column=col, value=name)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = 34 if name in {"Error", "Screenshots"} else 16

    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for row, result in sorted(by_row.items()):
        failed_step = next((s.title for s in result.steps if s.status == "failed"), "")
        shots = ", ".join(Path(s).name for s in result.screenshots)
        values = {
            "Status": result.status.upper(),
            "Duration (s)": round(result.duration_ms / 1000, 2),
            "Failed Step": failed_step,
            "Error": (result.error or "")[:600],
            "Screenshots": shots[:600],
            "Executed At": stamp,
        }
        for name, value in values.items():
            cell = ws.cell(row=row, column=col_of[name], value=value)
            cell.border = BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=name in {"Error", "Screenshots"})
            if name == "Status":
                cell.fill = STATUS_FILL.get(result.status, PatternFill())
                cell.font = STATUS_FONT.get(result.status, Font())
                cell.alignment = Alignment(horizontal="center")

    _add_summary_sheet(wb, results, run_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


def _add_summary_sheet(wb: Workbook, results: List[CaseResult], run_id: str) -> None:
    name = "Run Summary"
    if name in wb.sheetnames:
        del wb[name]
    ws = wb.create_sheet(name, 0)
    total = len(results)
    passed = sum(1 for r in results if r.status == "passed")
    failed = total - passed

    ws["A1"] = "Automated Test Run Summary"
    ws["A1"].font = Font(size=15, bold=True, color="1F2A44")
    rows = [
        ("Run ID", run_id),
        ("Generated", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("Total test cases", total),
        ("Passed", passed),
        ("Failed", failed),
        ("Pass rate", f"{(passed / total * 100 if total else 0):.1f}%"),
    ]
    for i, (k, v) in enumerate(rows, start=3):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        ws.cell(row=i, column=2, value=v)

    head = ["Test ID", "Title", "Priority", "Status", "Duration (s)", "Steps", "Error"]
    hrow = len(rows) + 5
    for c, h in enumerate(head, start=1):
        cell = ws.cell(row=hrow, column=c, value=h)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
    for i, r in enumerate(results, start=1):
        vals = [
            r.case_id, r.title, r.priority, r.status.upper(),
            round(r.duration_ms / 1000, 2), len(r.steps), (r.error or "")[:300],
        ]
        for c, v in enumerate(vals, start=1):
            cell = ws.cell(row=hrow + i, column=c, value=v)
            cell.border = BORDER
            if c == 4:
                cell.fill = STATUS_FILL.get(r.status, PatternFill())
                cell.font = STATUS_FONT.get(r.status, Font())
    for col, width in zip("ABCDEFG", (14, 46, 12, 12, 14, 10, 60)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = ws.cell(row=hrow + 1, column=1)


def results_to_workbook(out_path: str | Path, results: List[CaseResult], run_id: str = "") -> Path:
    """Build a results workbook from scratch (used when no sheet was uploaded)."""
    wb = Workbook()
    wb.remove(wb.active)
    _add_summary_sheet(wb, results, run_id)

    ws = wb.create_sheet("Step Detail")
    head = ["Test ID", "Step #", "Step", "Status", "Duration (s)", "Screenshot", "Error"]
    for c, h in enumerate(head, start=1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
    row = 2
    for r in results:
        for s in r.steps:
            vals = [
                r.case_id, s.index, s.title, s.status.upper(),
                round(s.duration_ms / 1000, 2), Path(s.screenshot).name if s.screenshot else "", (s.error or "")[:300],
            ]
            for c, v in enumerate(vals, start=1):
                cell = ws.cell(row=row, column=c, value=v)
                cell.border = BORDER
                if c == 4:
                    cell.fill = STATUS_FILL.get(s.status, PatternFill())
                    cell.font = STATUS_FONT.get(s.status, Font())
            row += 1
    for col, width in zip("ABCDEFG", (14, 8, 58, 12, 14, 34, 60)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path
