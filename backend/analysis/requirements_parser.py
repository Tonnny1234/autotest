"""Plain English / PRD  ->  structured TestCase objects.

Two engines:
  * LLMParser  - asks the configured model for structured JSON.
  * RuleParser - a keyword/grammar based fallback so the platform still works
                 with no model installed, offline, or when the model errors.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence

from ..llm import LLMError, LLMProvider
from ..models import TestCase, TestStep
from .prompts import PARSE_SYSTEM, PARSE_USER

# ---------------------------------------------------------------------------
# Rule based engine
# ---------------------------------------------------------------------------

_CASE_SPLIT = re.compile(
    r"^\s*(?:test\s*case|scenario|story|feature|tc)\s*[:#\-]?\s*(.*)$",
    re.I | re.M,
)
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")

_QUOTED = re.compile(r"[\"'“‘]([^\"'”’]+)[\"'”’]")
_URL = re.compile(r"https?://\S+")

# Metadata lines inside a scenario block - captured, but never executed as steps.
_META = re.compile(
    r"^\s*(priority|severity|tags?|labels?|precondition[s]?|pre-requisite[s]?|prerequisite[s]?|"
    r"description|objective|module|component|owner|author|test type|category|id|test id)\s*[:\-=]",
    re.I,
)

_ACTION_RULES: Sequence[tuple[re.Pattern, str]] = (
    (re.compile(r"\b(go to|navigate to|open|visit|launch|browse to)\b", re.I), "goto"),
    (re.compile(r"\b(enter|type|input|fill|key in|provide)\b", re.I), "fill"),
    (re.compile(r"\b(select|choose|pick)\b.*\b(from|in)\b.*\b(dropdown|list|menu)\b", re.I), "select"),
    (re.compile(r"\b(check|tick|enable)\b", re.I), "check"),
    (re.compile(r"\b(uncheck|untick|disable)\b", re.I), "uncheck"),
    (re.compile(r"\b(hover|mouse over)\b", re.I), "hover"),
    (re.compile(r"\b(press|hit)\b\s+(enter|tab|escape|esc|space)\b", re.I), "press"),
    (re.compile(r"\b(click|tap|push|submit|press the)\b", re.I), "click"),
    (re.compile(r"\bwait\b", re.I), "wait"),
    (re.compile(r"\b(url|address bar)\b.*\b(should|must|contains?|redirect)", re.I), "expect_url"),
    (re.compile(r"\btitle\b.*\b(should|must|contains?)\b", re.I), "expect_title"),
    (
        re.compile(
            r"\b(should not (?:see|be visible|display)|must not (?:see|display)|is hidden|is not (?:shown|displayed|visible))\b",
            re.I,
        ),
        "expect_hidden",
    ),
    (
        re.compile(
            r"\b(should see|should display|must see|verify|assert|confirm|expect|check that|validate|is displayed|is shown|appears)\b",
            re.I,
        ),
        "expect_text",
    ),
)

_CRED_HINTS = {
    "username": "{{username}}",
    "user name": "{{username}}",
    "user id": "{{username}}",
    "email": "{{username}}",
    "login id": "{{username}}",
    "password": "{{password}}",
    "passwd": "{{password}}",
}

_PRIORITY = re.compile(r"\b(critical|blocker|p0|high|p1|medium|p2|low|p3)\b", re.I)
_PRIORITY_MAP = {
    "critical": "critical", "blocker": "critical", "p0": "critical",
    "high": "high", "p1": "high",
    "medium": "medium", "p2": "medium",
    "low": "low", "p3": "low",
}


def _detect_action(line: str) -> str:
    for pattern, action in _ACTION_RULES:
        if pattern.search(line):
            return action
    return "click"


def _quoted(line: str) -> List[str]:
    return [m.strip() for m in _QUOTED.findall(line) if m.strip()]


def _strip_lead(line: str) -> str:
    line = _BULLET.sub("", line).strip()
    return re.sub(r"^(then|and|next|after that|finally|when|given|user|the user|i)\b[,:]?\s*", "", line, flags=re.I)


def _clean_target(text: str) -> str:
    text = text.strip().strip(".,;:")
    text = re.sub(
        r"\b(the|a|an|button|link|field|input|textbox|text box|box|icon|option|checkbox|tab|menu item)\b",
        " ",
        text,
        flags=re.I,
    )
    return re.sub(r"\s+", " ", text).strip()


def _credential_for(target: str) -> Optional[str]:
    low = target.lower()
    for hint, token in _CRED_HINTS.items():
        if hint in low:
            return token
    return None


def line_to_step(line: str) -> Optional[TestStep]:
    """Translate one plain-English instruction into a structured step."""
    if _META.match(line or ""):
        return None
    raw = _strip_lead(line)
    if not raw or len(raw) < 3:
        return None

    action = _detect_action(raw)
    quotes = _quoted(raw)
    step = TestStep(action=action, description=raw.rstrip(".").strip())

    if action == "goto":
        url = _URL.search(raw)
        if url:
            step.target = url.group(0)
        elif quotes:
            step.target = quotes[0]
        else:
            path = re.search(r"(/[\w\-/]+)", raw)
            step.target = path.group(1) if path else ""
        return step

    if action == "fill":
        # "enter <value> in the <field>"  |  "enter <field> as <value>"
        m = re.search(
            r"(?:enter|type|input|fill|key in|provide)\s+(?:in\s+)?(.*?)\s+(?:in|into|to|on)\s+(?:the\s+)?(.*)",
            raw,
            re.I,
        )
        if m:
            value, target = m.group(1), m.group(2)
        else:
            m2 = re.search(r"(?:enter|type|input|fill|provide)\s+(?:the\s+)?(.*?)\s+(?:as|=|with)\s+(.*)", raw, re.I)
            if m2:
                target, value = m2.group(1), m2.group(2)
            else:
                rest = re.sub(r"^(?:enter|type|input|fill|key in|provide)\s+", "", raw, flags=re.I)
                target, value = rest, quotes[0] if quotes else ""
        step.target = _clean_target(target)
        value = value.strip().strip("\"'").strip(".,;")
        cred = _credential_for(step.target)
        if cred and (not value or re.fullmatch(r"(valid|test|the|correct|his|her|their)?\s*(username|password|email|credentials?)", value, re.I)):
            value = cred
        step.value = value or (cred or "")
        return step

    if action in {"expect_text", "expect_hidden"}:
        m = re.search(
            r"(?:should (?:not )?(?:see|be shown|display|contain)|must (?:not )?(?:see|display)|verify(?: that)?|assert(?: that)?|confirm(?: that)?|expect(?: that)?|check that|validate(?: that)?)\s+(.*)",
            raw,
            re.I,
        )
        text = quotes[0] if quotes else _clean_target(m.group(1) if m else raw)
        step.value = text
        return step

    if action == "expect_url":
        m = _URL.search(raw) or re.search(r"(/[\w\-./]*[\w\-/])", raw)
        step.value = (quotes[0] if quotes else (m.group(0) if m else "")).strip()
        return step

    if action == "expect_title":
        step.value = quotes[0] if quotes else _clean_target(raw)
        return step

    if action == "press":
        m = re.search(r"\b(enter|tab|escape|esc|space|arrowdown|arrowup)\b", raw, re.I)
        key = (m.group(1) if m else "Enter").lower()
        step.value = {"esc": "Escape", "space": "Space"}.get(key, key.capitalize())
        return step

    if action == "select":
        m = re.search(r"(?:select|choose|pick)\s+(.*?)\s+(?:from|in)\s+(?:the\s+)?(.*)", raw, re.I)
        if m:
            step.value = m.group(1).strip().strip("\"'")
            step.target = _clean_target(m.group(2))
        else:
            step.target = _clean_target(raw)
        return step

    if action == "wait":
        m = re.search(r"(\d+)\s*(ms|milliseconds?|s|seconds?)", raw, re.I)
        if m:
            n = int(m.group(1))
            step.value = str(n if m.group(2).lower().startswith("m") else n * 1000)
        else:
            step.value = "load"
        return step

    # click / check / uncheck / hover
    m = re.search(
        r"(?:click(?:s)?(?: on)?|tap|push|select|submit|check|tick|enable|uncheck|untick|disable|hover(?: over)?|mouse over)\s+(?:the\s+)?(.*)",
        raw,
        re.I,
    )
    target = quotes[0] if quotes else _clean_target(m.group(1) if m else raw)
    step.target = target
    return step


def _slug_title(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip().rstrip(".")
    return (text[:80] + "...") if len(text) > 83 else text


def _blocks(requirements: str) -> List[tuple[str, List[str]]]:
    """Split a requirement document into (title, lines) blocks."""
    lines = [l.rstrip() for l in requirements.splitlines()]
    blocks: List[tuple[str, List[str]]] = []
    current_title = ""
    current: List[str] = []

    def flush() -> None:
        if current:
            blocks.append((current_title, list(current)))

    for line in lines:
        stripped = line.strip()
        header = _CASE_SPLIT.match(line)
        is_md_header = stripped.startswith("#")
        if header or is_md_header:
            flush()
            current_title = (header.group(1) if header else stripped.lstrip("#")).strip() or "Scenario"
            current = []
            continue
        if not stripped:
            if current and len(current) > 1:
                flush()
                current_title = ""
                current = []
            continue
        current.append(stripped)
    flush()

    if not blocks:
        body = [l.strip() for l in lines if l.strip()]
        if body:
            blocks = [("", body)]
    return blocks


class RuleParser:
    """Deterministic, offline requirement parser."""

    engine = "rule-based"

    def parse(self, requirements: str, base_url: str = "", data_columns: Optional[List[str]] = None) -> List[TestCase]:
        cases: List[TestCase] = []
        for i, (title, lines) in enumerate(_blocks(requirements), start=1):
            steps: List[TestStep] = []
            for line in lines:
                step = line_to_step(line)
                if step:
                    steps.append(step)
            if not steps:
                continue

            if not any(s.action == "goto" for s in steps):
                steps.insert(0, TestStep(action="goto", target="", description=f"Open {base_url or 'the application'}"))
            if not any(s.action.startswith("expect") for s in steps):
                steps.append(
                    TestStep(action="expect_visible", target="body", description="Page finished loading without errors")
                )

            case_title = title or _slug_title(lines[0])
            prio = _PRIORITY.search(" ".join(lines[:2]) + " " + case_title)
            expected = next((s.value for s in reversed(steps) if s.action.startswith("expect") and s.value), "")
            cases.append(
                TestCase(
                    id=f"TC-{i:03d}",
                    title=case_title,
                    priority=_PRIORITY_MAP.get(prio.group(1).lower(), "medium") if prio else "medium",
                    steps=steps,
                    expected=expected,
                )
            )
        return cases


class LLMParser:
    """Model-driven parser with automatic fallback to :class:`RuleParser`."""

    def __init__(self, provider: LLMProvider, fallback: bool = True) -> None:
        self.provider = provider
        self.fallback = fallback
        self.engine = provider.name

    def parse(self, requirements: str, base_url: str = "", data_columns: Optional[List[str]] = None) -> List[TestCase]:
        hint = ""
        if data_columns:
            hint = (
                "\nA data sheet is attached. Use these placeholders where a value comes "
                "from the sheet: " + ", ".join("{{%s}}" % c for c in data_columns) + "\n"
            )
        try:
            payload = self.provider.complete_json(
                PARSE_SYSTEM,
                PARSE_USER.format(base_url=base_url, requirements=requirements.strip(), data_hint=hint),
            )
            cases = _coerce_cases(payload)
            if cases:
                self.engine = self.provider.name
                return cases
            raise LLMError("model returned no usable test cases")
        except Exception:
            if not self.fallback:
                raise
            self.engine = "rule-based (fallback)"
            return RuleParser().parse(requirements, base_url, data_columns)


def _coerce_cases(payload) -> List[TestCase]:
    if isinstance(payload, dict):
        payload = payload.get("test_cases") or payload.get("testCases") or payload.get("cases") or [payload]
    if not isinstance(payload, list):
        return []
    out: List[TestCase] = []
    for i, item in enumerate(payload, start=1):
        if not isinstance(item, dict):
            continue
        steps: List[TestStep] = []
        for raw in item.get("steps", []) or []:
            if isinstance(raw, str):
                s = line_to_step(raw)
                if s:
                    steps.append(s)
                continue
            if not isinstance(raw, dict):
                continue
            action = str(raw.get("action", "click")).strip().lower().replace("-", "_")
            alias = {
                "navigate": "goto", "open": "goto", "visit": "goto",
                "type": "fill", "input": "fill", "enter": "fill",
                "assert_text": "expect_text", "verify_text": "expect_text",
                "assert_visible": "expect_visible", "verify_visible": "expect_visible",
                "assert_url": "expect_url", "verify_url": "expect_url",
                "tap": "click",
            }
            action = alias.get(action, action)
            if action not in TestStep.model_fields["action"].annotation.__args__:  # type: ignore[attr-defined]
                action = "click"
            steps.append(
                TestStep(
                    action=action,  # type: ignore[arg-type]
                    target=str(raw.get("target") or raw.get("selector") or ""),
                    value=str(raw.get("value") or raw.get("text") or ""),
                    description=str(raw.get("description") or raw.get("step") or ""),
                )
            )
        if not steps:
            continue
        prio = str(item.get("priority", "medium")).lower()
        out.append(
            TestCase(
                id=str(item.get("id") or f"TC-{i:03d}"),
                title=str(item.get("title") or item.get("name") or f"Test case {i}"),
                priority=prio if prio in {"low", "medium", "high", "critical"} else "medium",
                tags=[str(t) for t in (item.get("tags") or [])],
                steps=steps,
                expected=str(item.get("expected") or item.get("expected_result") or ""),
            )
        )
    return out


def build_parser(provider: LLMProvider, fallback: bool = True):
    if provider.available():
        return LLMParser(provider, fallback=fallback)
    return RuleParser()


def resolve_placeholders(cases: List[TestCase], values: Dict[str, str]) -> None:
    """Substitute {{col}} tokens in-place from a data row (credentials stay tokens)."""
    lookup = {k.strip().lower(): ("" if v is None else str(v)) for k, v in values.items()}

    def sub(text: str) -> str:
        def repl(m: re.Match) -> str:
            key = m.group(1).strip().lower()
            if key in {"username", "password", "base_url"}:
                return m.group(0)  # injected at runtime from the environment
            return lookup.get(key, m.group(0))

        return re.sub(r"\{\{\s*([\w .\-]+)\s*\}\}", repl, text or "")

    for case in cases:
        for step in case.steps:
            step.target = sub(step.target)
            step.value = sub(step.value)
            step.description = sub(step.description)
