"""Renders the visual HTML test report."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..config import settings
from ..models import RunSummary

TEMPLATE_DIR = Path(__file__).parent / "templates"

_env = Environment(
    loader=FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml", "j2"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_report(
    summary: RunSummary,
    out_path: str | Path,
    spec_code: Optional[str] = None,
    browser: Optional[str] = None,
) -> Path:
    template = _env.get_template("report.html.j2")
    html = template.render(
        summary=summary,
        total_steps=sum(len(c.steps) for c in summary.cases),
        spec_code=spec_code or "",
        browser=browser or settings.browser,
    )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path
