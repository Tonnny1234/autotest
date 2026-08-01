# AI Test Automation Platform

Anyone on the team can automate a UI test from a browser tab — no code, no Playwright knowledge.

1. Enter a **URL**, a test **username** and **password**.
2. Type the test requirements in **plain English** (or paste a PRD).
3. *(Optional)* Upload an **Excel sheet** of test cases or data sets.

Hit **Run**. The platform parses the requirements, writes Playwright TypeScript, executes it
headlessly, screenshots every step, writes the results back into the spreadsheet, and renders a
visual HTML report.

```
Web UI ──► requirement parser ──► code generator ──► Playwright runner ──► results
             (LLM or rules)         (LLM or rules)      (headless browser)     │
                                                                               ├─► screenshots/
                                                                               ├─► results.xlsx
                                                                               └─► report.html
```

**Docs:** [ARCHITECTURE.md](ARCHITECTURE.md) — how a run flows through the system, module by module ·
[DEPLOY.md](DEPLOY.md) — testing locally, then deploying behind HTTPS and a password.

---

## Quick start

```bash
git clone <this repo> && cd autotest-platform
./setup.sh                       # python deps + playwright + chromium + sample data
source .venv/bin/activate
uvicorn backend.main:app --port 8000
```

Open <http://127.0.0.1:8000>.

**Try it with no external site** — a small demo shop is bundled:

```bash
python -m http.server 8899 --directory samples/demo-app   # in another terminal
```

Then in the UI: URL `http://127.0.0.1:8899`, username `demo_user`, password `demo_pass`, and paste:

```
Test case: Successful login
1. Go to the login page
2. Enter {{username}} in the Username field
3. Enter {{password}} in the Password field
4. Click the Login button
5. Verify that "Products" is displayed

Test case: Wrong password is rejected
1. Go to the login page
2. Enter {{username}} in the Username field
3. Enter "nope" in the Password field
4. Click Login
5. Should see "Username and password do not match"
```

Or with Docker, which needs nothing installed but Docker itself:

```bash
docker compose -f docker/compose.local.yml up --build
```

Same thing from the terminal:

```bash
python cli.py --url http://127.0.0.1:8899 \
              --user demo_user --password demo_pass \
              --requirements samples/login_requirements.txt \
              --excel samples/test_data.xlsx
```

---

## The AI layer is pluggable

Set one variable in `.env`:

| `LLM_PROVIDER` | What happens | Needs |
| --- | --- | --- |
| `ollama` *(default)* | Fully local, nothing leaves the machine | `ollama pull qwen2.5-coder:7b` |
| `anthropic` | Cloud, best script quality | `ANTHROPIC_API_KEY` |
| `openai` | Cloud, or any OpenAI-compatible server (vLLM, LM Studio, LiteLLM) | `OPENAI_API_KEY` / `OPENAI_BASE_URL` |
| `none` | Deterministic rule-based engine only | nothing |

**There is always a fallback.** If the model is unreachable, returns malformed JSON, or emits a spec
that fails validation, the platform silently falls back to a built-in deterministic parser and code
generator. A run never dies because the model misbehaved — the report tells you which engine produced it.

Two knobs control how much the model does:

- `LLM_WRITE_CODE=true` — the model writes the raw TypeScript (validated before it runs).
- `LLM_WRITE_CODE=false` — the model only extracts structured steps; the deterministic generator
  emits the code. Slower to hallucinate, easier to audit.

---

## Excel: two shapes, both supported

**A. Data sets** — no `Steps` column. Every row is a data set, applied to every parsed requirement.
Column headers become `{{placeholders}}`.

| Case | Username | Password | Expected Message |
| --- | --- | --- | --- |
| valid user | standard_user | secret_sauce | Products |
| locked out | locked_out_user | secret_sauce | Sorry, this user has been locked out |

→ 2 requirements × 4 rows = 8 executed tests.

**B. Full test cases** — a `Steps` column (newline separated). Each row is a complete test.

| Test ID | Title | Priority | Steps | Expected Result |
| --- | --- | --- | --- | --- |
| TC-101 | Login with valid credentials | critical | `Go to /`<br>`Enter {{username}} in the Username field`<br>`Click Login` | Products |

Recognised headers (case-insensitive): `Test ID`, `Title`/`Scenario`, `Steps`, `Expected Result`,
`Priority`, `Run`(`N` skips the row). Everything else becomes test data.

**Write-back.** A copy of your workbook comes back with `Status`, `Duration (s)`, `Failed Step`,
`Error`, `Screenshots` and `Executed At` filled in, colour-coded, plus a new **Run Summary** sheet.
Your original file is never modified.

Generate the two example sheets with `python samples/make_samples.py`.

---

## What a run produces

```
runs/20260731-184128-2c0215/
├── cases.json           structured test cases the AI derived
├── generated.spec.ts    the Playwright spec that was executed
├── steps.jsonl          per-step status, timing, screenshot, error
├── results.json         raw Playwright JSON report
├── screenshots/         one PNG per step
├── results.xlsx         your sheet, with results written back
├── report.html          the visual report
└── summary.json         machine-readable run summary
```

The report has pass-rate donut, filter buttons, per-step tables, inline screenshot lightbox, error
excerpts, and the generated source — a single self-contained file you can email or attach to a ticket.

---

## How the requirement engine reads English

The deterministic parser (also the fallback for the LLM path) understands the vocabulary QA teams
actually write:

| You write | It emits |
| --- | --- |
| `Go to /login` · `Navigate to https://…` | `goto` |
| `Enter {{username}} in the Username field` | `fill` |
| `Click the Login button` · `Tap Submit` | `click` |
| `Select "Large" from the Size dropdown` | `select` |
| `Press Enter` | `press` |
| `Verify that "Products" is displayed` · `Should see …` | `expect_text` |
| `Should not see the error banner` | `expect_hidden` |
| `The url should contain /inventory.html` | `expect_url` |
| `Wait 2 seconds` | `wait` |

`Priority: high`, `Tags: smoke`, `Precondition: …` lines are read as metadata, not executed.
Blocks are split on `Test case:` / `Scenario:` / markdown headings / blank lines.

Element targets are resolved at runtime by `smartLocator()`, which tries — in order — button role,
link role, label, placeholder, test id, `name`/`aria-label`/`id` attributes, then visible text. So
"Username" works whether the app uses a label, a placeholder, or `name="username"`. Explicit
selectors are honoured with a prefix: `css=`, `xpath=`, `text=`, `role=`, `testid=`, `label=`.

---

## Security notes

- Credentials are passed to the browser process as **environment variables**. They are never written
  into the generated spec, the JSON artifacts, the spreadsheet, or the report.
- Step labels mask credential placeholders (`<password>`).
- LLM-written code is statically validated before execution: required imports and helpers present,
  balanced brackets, and no `require(`, `child_process`, `process.exit` or filesystem calls.
- With `LLM_PROVIDER=ollama` or `none`, no requirement text or credential ever leaves the machine.
- The platform is designed for a trusted internal network. It has no authentication of its own —
  put it behind your SSO proxy before exposing it beyond localhost.

---

## Layout

```
backend/
  config.py                settings from .env
  models.py                TestCase / TestStep / CaseResult / RunSummary
  llm/providers.py         ollama · anthropic · openai · null, one interface
  analysis/
    prompts.py             parsing + codegen + self-heal prompts
    requirements_parser.py English -> structured steps (LLM + rule engine)
    excel_io.py            read cases/data sets, write results back
  generator/codegen.py     structured steps -> Playwright TypeScript
  runner/executor.py       runs playwright, collects results
  reporting/               Jinja2 HTML report
  pipeline.py              the 7-stage orchestrator
  main.py                  FastAPI: REST + SSE live log + static UI
frontend/                  single-page UI (no build step)
runner/
  helpers/steps.ts         smartLocator + runStep instrumentation
  playwright.config.ts     driven entirely by env vars
samples/                   demo shop, example requirements, example sheets
tests/test_pipeline.py     browser-free tests for every layer
Dockerfile                 Playwright base image + Python runtime
docker-compose.yml         app + Caddy (HTTPS, password) + optional Ollama
docker/Caddyfile           reverse proxy, SSE-safe
docker/compose.local.yml   no TLS, no password, just localhost:8000
```

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | provider, model, Node/Playwright/browser readiness |
| `POST` | `/api/runs` | multipart: `base_url`, `username`, `password`, `requirements`, `excel`, `dry_run` |
| `GET` | `/api/runs/{id}/events` | Server-Sent Events: live stage + log stream |
| `GET` | `/api/runs/{id}` | run summary JSON |
| `GET` | `/api/runs/{id}/report` · `/excel` · `/spec` | artifacts |
| `GET` | `/api/runs` | run history |

Everything the UI does is available headlessly, so CI can `POST /api/runs` and poll the summary.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `Node.js / npm not found` | Install Node 18+; the runner needs it. |
| `Host system is missing dependencies to run browsers` | `sudo npx playwright install-deps` (Linux). |
| Chip says the provider is unreachable | Start Ollama (`ollama serve`) or set an API key; runs still work rule-based. |
| Steps fail with "element not found" | Name what a user sees ("the Sign in button"), or pass a selector: `css=#login-btn`. |
| Model writes broken code | It is caught by validation and falls back automatically; set `LLM_WRITE_CODE=false` for stricter output. |

Run the layer tests any time — they need no browser:

```bash
python tests/test_pipeline.py
```

## Roadmap ideas

- Self-healing retry: feed the failure + page snapshot back to the model (`HEAL_SYSTEM` prompt is
  already written) and re-run once.
- Parallel workers (`AUTOTEST_WORKERS`), sharding, and a scheduled/cron mode.
- Auth state reuse (`storageState`) so every test does not re-login.
- Trace viewer links and video capture (`AUTOTEST_VIDEO=true` already records on failure).
