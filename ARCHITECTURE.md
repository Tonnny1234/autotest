# How it works, step by step

One trip through the system, following the data. Every heading is a real file you can open.

```
browser form ─► FastAPI ─► Pipeline ─┬─► parser ──► [TestCase]
                                     ├─► codegen ─► generated.spec.ts
                                     ├─► runner ──► steps.jsonl + results.json
                                     ├─► excel ───► results.xlsx
                                     └─► report ──► report.html
```

---

## 0 · The request  (`frontend/app.js` → `backend/main.py`)

The UI is one HTML file, no build step. Submitting the form POSTs multipart form data to
`POST /api/runs`: `base_url`, `username`, `password`, `requirements`, an optional `excel` file, plus
options. `main.py` validates it, saves the upload, builds a `RunConfig`, and — this is the important
part — **returns immediately** with a `run_id`:

```json
{ "run_id": "20260731-184128-2c0215", "stream": "/api/runs/.../events" }
```

The actual work happens on a background thread. The browser then opens an `EventSource` on
`/api/runs/{id}/events`, a Server-Sent Events stream. Each pipeline stage pushes an event onto a
`queue.Queue`; the SSE endpoint drains that queue and forwards it. That is why the log in the UI
scrolls live instead of freezing for two minutes.

Two details that matter later:

- **Replay.** The handle keeps every event in a list, so a client that connects late (or reloads)
  still sees the whole log from the beginning.
- **One process.** The registry and queues live in memory. Run the app with **one worker**, or a
  second worker will not know the run exists.

---

## 1 · Read the inputs  (`backend/pipeline.py`, stage `parse`)

If a spreadsheet was uploaded, `ExcelSheet` opens it and works out its shape: where the header row
is, which columns are meaningful (`Test ID`, `Title`, `Steps`, `Expected Result`, `Priority`,
`Run`), and which are just data. That classification decides everything downstream.

---

## 2 · Turn English into structure  (`backend/analysis/requirements_parser.py`, stage `plan`)

The output of this stage is a list of `TestCase` objects — the spine of the whole system:

```python
TestCase(
  id="TC-001", title="Successful login", priority="critical",
  steps=[
    TestStep(action="goto",        target="",         value=""),
    TestStep(action="fill",        target="Username", value="{{username}}"),
    TestStep(action="fill",        target="Password", value="{{password}}"),
    TestStep(action="click",       target="Login",    value=""),
    TestStep(action="expect_url",  target="",         value="/inventory.html"),
    TestStep(action="expect_text", target="",         value="Products"),
  ],
)
```

Two engines produce it, and they are interchangeable because they return the same type:

**The LLM engine** sends `PARSE_SYSTEM` (`analysis/prompts.py`) — which lists the 15 allowed actions
and the locator rules — plus your requirements, and asks for JSON. Model output is never trusted:
`extract_json()` strips markdown fences, finds the outermost array, repairs trailing commas;
`_coerce_cases()` then maps loose action names (`navigate`→`goto`, `type`→`fill`) and drops anything
unrecognisable.

**The rule engine** matches verbs against an ordered regex table. `"Enter {{username}} in the Username
field"` → the `fill` rule pulls value and target apart; `"The url should contain /inventory.html"` →
`expect_url`. Lines like `Priority: high` are recognised as metadata and never become steps.

If the model is unreachable or returns junk, `LLMParser` catches it and calls `RuleParser` instead.
The run continues; the report records which engine was used.

### Where the spreadsheet joins in

| Sheet has… | What happens |
| --- | --- |
| a `Steps` column | Each row is a complete test case on its own; parsed with the same rule engine. |
| no `Steps` column | Each row is a **data set**. Every parsed requirement is cloned per row, `{{Column Name}}` placeholders are filled from that row, and the case id becomes `TC-001-R3`. |

Credentials are the exception: `{{username}}` and `{{password}}` are deliberately *not* substituted
here. They stay as tokens so they can be injected as environment variables at the last moment.

---

## 3 · Write the Playwright code  (`backend/generator/codegen.py`, stage `generate`)

`DeterministicGenerator` maps each action to a line of TypeScript, wraps it in `runStep(...)`, and
emits one `test()` per case:

```ts
test("TC-001 - Successful login", async ({ page }, testInfo) => {
  const ctx = initCase("TC-001", "Successful login", testInfo);
  await runStep(page, ctx, "Enter <username> in the Username field", async () => {
    await smartLocator(page, "Username").fill(USERNAME);
  });
  ...
});
```

`USERNAME` and `PASSWORD` are `process.env` reads — the secrets never appear in the file.
Step labels are masked (`<password>`) so they are safe to print in the report.

`LLMGenerator` asks the model to write the file instead, then runs `validate_spec()` on it: required
imports present, `initCase`/`runStep` actually used, brackets balanced, no `require(`,
`child_process`, `process.exit` or filesystem calls, and at least one of the requested test ids
present. Any failure → fall back to the deterministic output. Bad model output can slow you down; it
cannot execute.

### The two helpers everything leans on  (`runner/helpers/steps.ts`)

**`smartLocator(page, "Username")`** is why plain English works. It tries, in order: button role,
link role, label, placeholder, test id, `name`/`aria-label`/`id`/`placeholder` attributes, then
visible text — combined with Playwright's `.or()` so the first match wins. So "Username" finds the
field whether the app labels it, uses a placeholder, or only sets `name="username"`. Explicit
selectors still work with a prefix: `css=`, `xpath=`, `text=`, `role=`, `testid=`, `label=`.

**`runStep(page, ctx, label, fn)`** is the instrumentation. Around every action it:

1. runs the body inside `test.step()` so it shows up in Playwright's own tooling,
2. times it,
3. screenshots the page afterwards into `screenshots/tc-001-03-click-login.png`,
4. appends one JSON line to `steps.jsonl`,
5. re-throws on failure so Playwright still fails the test.

`steps.jsonl` is the contract between Node and Python. Screenshots are captured on failures too —
that is the frame that shows you *why* it broke.

---

## 4 · Run it  (`backend/runner/executor.py`, stages `setup` + `execute`)

`ensure_setup()` checks Node, `npm install`s Playwright on first run, and downloads the browser if
it is missing — so a fresh machine self-heals rather than erroring.

Then the spec is written to `runner/tests/<run_id>/generated.spec.ts` and Playwright is invoked as a
subprocess. **All configuration travels as environment variables** — `playwright.config.ts` reads
every one of them:

```
BASE_URL, TEST_USERNAME, TEST_PASSWORD      the app and its credentials
AUTOTEST_TEST_DIR                            which folder to run
AUTOTEST_ARTIFACTS                           where screenshots + steps.jsonl go
AUTOTEST_JSON_REPORT                         where the JSON report goes
AUTOTEST_SCREENSHOTS                         every-step | on-failure | off
HEADLESS, BROWSER, TEST_TIMEOUT_MS
```

stdout is streamed line by line into the SSE queue, which is why you watch Playwright's output live
in the browser. Afterwards the scratch spec folder is deleted; the copy in the run folder stays.

`collect_results()` then merges two sources: Playwright's `results.json` (authoritative pass/fail,
duration, error text — read via the `caseId` annotation) and `steps.jsonl` (the step-by-step detail).
Cases Playwright never reported — a compile error, a crash — are still listed, marked failed or
skipped, so nothing silently disappears.

---

## 5 · Update the spreadsheet  (`backend/analysis/excel_io.py`, stage `excel`)

Your workbook is **copied**, never modified. Into the copy go `Status`, `Duration (s)`,
`Failed Step`, `Error`, `Screenshots`, `Executed At` — appended as new columns, or overwritten in
place if those columns already exist, so re-running keeps the sheet stable. Status cells are
colour-coded, and a `Run Summary` sheet is inserted at the front.

If you uploaded nothing, you still get a `results.xlsx` built from scratch, with a summary sheet and
a step-by-step detail sheet.

---

## 6 · Render the report  (`backend/reporting/`, stage `report`)

A Jinja2 template produces one self-contained `report.html`: pass-rate donut, six summary cards,
status filter buttons, a per-step table with inline screenshot thumbnails and a click-to-zoom
lightbox, error excerpts, and the generated spec in a collapsible block. Screenshots are referenced
relatively (`screenshots/…`), so the whole run folder zips up and travels as one unit.

`summary.json` is written alongside it — the same data, machine-readable, for CI.

---

## What a run leaves behind

```
runs/20260731-184128-2c0215/
├── cases.json          what the AI understood       ← check this when tests are wrong
├── generated.spec.ts   what was executed            ← check this when the code is wrong
├── steps.jsonl         per-step timing + status
├── results.json        raw Playwright report
├── screenshots/        one PNG per step
├── results.xlsx        your sheet + results
├── report.html         the visual report
└── summary.json        machine-readable summary
```

When something misbehaves, that order is the debugging order: did it *understand* the requirement
(`cases.json`), did it *write* the right code (`generated.spec.ts`), or did the *app* actually break
(screenshots)?

---

## Design decisions worth knowing

**Every AI stage has a deterministic twin.** Parsing and code generation each have a rule-based
implementation with an identical interface. The model is an accelerator, not a dependency — pull the
plug (`LLM_PROVIDER=none`) and the platform still works.

**Structured steps are the interchange format, not code.** The model emits JSON, which is validated
and typed before any code is produced. Free-form code straight from a model would be unreviewable;
`TestCase` objects are inspectable, diffable and testable.

**Credentials only ever exist as environment variables.** Not in the generated code, the JSON, the
spreadsheet, or the report — where they would otherwise be committed to a repo or pasted into a ticket.

**Locators are resolved at runtime, not generation time.** The model never has to guess a CSS
selector for a page it cannot see; `smartLocator` resolves the human description against the real DOM.

**The runner is a subprocess, not a library.** Playwright's Node runner gets used exactly as
designed — traces, retries, parallelism, the HTML reporter — instead of being reimplemented in Python.
