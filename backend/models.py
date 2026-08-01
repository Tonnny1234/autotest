"""Shared data structures for the whole pipeline."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

Action = Literal[
    "goto",
    "fill",
    "click",
    "press",
    "select",
    "check",
    "uncheck",
    "hover",
    "upload",
    "wait",
    "expect_text",
    "expect_visible",
    "expect_hidden",
    "expect_url",
    "expect_title",
    "screenshot",
]


class TestStep(BaseModel):
    action: Action = "click"
    target: str = ""          # selector, label, placeholder, role name or visible text
    value: str = ""           # text to type / expected text / url fragment
    description: str = ""     # human readable, shown in the report

    def label(self) -> str:
        if self.description:
            return self.description
        bits = [self.action.replace("_", " ")]
        if self.target:
            bits.append(f'"{self.target}"')
        if self.value:
            bits.append(f'-> "{self.value}"')
        return " ".join(bits)


class TestCase(BaseModel):
    id: str
    title: str
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    tags: List[str] = Field(default_factory=list)
    steps: List[TestStep] = Field(default_factory=list)
    expected: str = ""
    data: Dict[str, Any] = Field(default_factory=dict)   # data-driven row values
    source: Literal["requirements", "excel"] = "requirements"
    excel_row: Optional[int] = None


class StepResult(BaseModel):
    case_id: str
    index: int
    title: str
    status: Literal["passed", "failed", "skipped"] = "passed"
    duration_ms: int = 0
    screenshot: str = ""
    error: str = ""


class CaseResult(BaseModel):
    case_id: str
    title: str
    status: Literal["passed", "failed", "skipped", "timedOut"] = "passed"
    duration_ms: int = 0
    error: str = ""
    steps: List[StepResult] = Field(default_factory=list)
    priority: str = "medium"
    excel_row: Optional[int] = None

    @property
    def screenshots(self) -> List[str]:
        return [s.screenshot for s in self.steps if s.screenshot]


class RunConfig(BaseModel):
    base_url: str
    username: str = ""
    password: str = ""
    requirements: str = ""
    excel_path: Optional[str] = None
    headless: bool = True
    browser: str = "chromium"


class RunSummary(BaseModel):
    run_id: str
    status: Literal["queued", "running", "passed", "failed", "skipped", "error"] = "queued"
    base_url: str = ""
    started_at: str = ""
    finished_at: str = ""
    duration_ms: int = 0
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    provider: str = ""
    model: str = ""
    generated_by: str = ""     # "llm" | "rule-based"
    report_path: str = ""
    excel_path: str = ""
    error: str = ""
    cases: List[CaseResult] = Field(default_factory=list)
