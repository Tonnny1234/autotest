/**
 * Instrumentation used by every generated spec.
 *
 *  - `smartLocator`  resilient element lookup from a human description
 *  - `initCase`      per-test context (id, title, step counter)
 *  - `runStep`       wraps one action: timing + screenshot + JSONL step record
 *
 * The backend reads `steps.jsonl` to build the HTML report and the Excel
 * write-back, so the shape below is a contract - keep it stable.
 */
import { test, type Page, type Locator, type TestInfo } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';

const ARTIFACTS = process.env.AUTOTEST_ARTIFACTS || path.join(process.cwd(), 'artifacts');
const SHOTS_DIR = path.join(ARTIFACTS, 'screenshots');
const STEPS_FILE = path.join(ARTIFACTS, 'steps.jsonl');
const FULL_PAGE = process.env.AUTOTEST_FULL_PAGE === 'true';
const SHOT_ON = (process.env.AUTOTEST_SCREENSHOTS || 'every-step') as 'every-step' | 'on-failure' | 'off';

fs.mkdirSync(SHOTS_DIR, { recursive: true });

export interface CaseCtx {
  caseId: string;
  title: string;
  index: number;
  startedAt: number;
}

export function initCase(caseId: string, title: string, testInfo?: TestInfo): CaseCtx {
  if (testInfo) {
    testInfo.annotations.push({ type: 'caseId', description: caseId });
  }
  return { caseId, title, index: 0, startedAt: Date.now() };
}

function slug(text: string): string {
  return (text || 'step')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 48) || 'step';
}

function record(entry: Record<string, unknown>): void {
  try {
    fs.appendFileSync(STEPS_FILE, JSON.stringify(entry) + '\n', 'utf-8');
  } catch {
    /* never let bookkeeping fail a test */
  }
}

async function capture(page: Page, file: string): Promise<string> {
  try {
    if (page.isClosed()) return '';
    await page.screenshot({ path: path.join(SHOTS_DIR, file), fullPage: FULL_PAGE, timeout: 10000 });
    return file;
  } catch {
    return '';
  }
}

/**
 * Execute one instrumented step. Failures are recorded, screenshotted, then
 * re-thrown so Playwright still marks the test as failed.
 */
export async function runStep(
  page: Page,
  ctx: CaseCtx,
  description: string,
  fn: () => Promise<void>,
): Promise<void> {
  ctx.index += 1;
  const idx = ctx.index;
  const started = Date.now();
  let status: 'passed' | 'failed' = 'passed';
  let error = '';

  try {
    await test.step(`${String(idx).padStart(2, '0')}. ${description}`, fn);
  } catch (e: any) {
    status = 'failed';
    error = (e?.message || String(e)).split('\n').slice(0, 12).join('\n');
  }

  const duration = Date.now() - started;
  let screenshot = '';
  const wanted = SHOT_ON === 'every-step' || (SHOT_ON === 'on-failure' && status === 'failed');
  if (wanted) {
    screenshot = await capture(page, `${slug(ctx.caseId)}-${String(idx).padStart(2, '0')}-${slug(description)}.png`);
  }

  record({
    caseId: ctx.caseId,
    caseTitle: ctx.title,
    index: idx,
    title: description,
    status,
    durationMs: duration,
    screenshot,
    error,
    url: safeUrl(page),
    at: new Date().toISOString(),
  });

  if (status === 'failed') {
    throw new Error(`Step ${idx} failed: ${description}\n${error}`);
  }
}

function safeUrl(page: Page): string {
  try {
    return page.isClosed() ? '' : page.url();
  } catch {
    return '';
  }
}

function cssEscape(value: string): string {
  return value.replace(/["\\]/g, '\\$&');
}

/**
 * Resolve a human description ("Username", "Sign in") or an explicit selector
 * into a Locator, trying the strategies a human would, in order of reliability.
 *
 * Prefixes honoured: css= | xpath= | text= | role= | label= | placeholder= | testid=
 */
export function smartLocator(page: Page, target: string): Locator {
  const t = (target || '').trim();
  if (!t) return page.locator('body');

  if (t.startsWith('css=')) return page.locator(t.slice(4)).first();
  if (t.startsWith('xpath=')) return page.locator(t).first();
  if (t.startsWith('//') || t.startsWith('(//')) return page.locator(`xpath=${t}`).first();
  if (t.startsWith('text=')) return page.getByText(t.slice(5), { exact: false }).first();
  if (t.startsWith('testid=')) return page.getByTestId(t.slice(7)).first();
  if (t.startsWith('label=')) return page.getByLabel(t.slice(6), { exact: false }).first();
  if (t.startsWith('placeholder=')) return page.getByPlaceholder(t.slice(12), { exact: false }).first();
  if (t.startsWith('role=')) {
    const [role, name] = t.slice(5).split(/\s*[:\[]\s*/);
    const clean = (name || '').replace(/["'\]]/g, '').trim();
    return (clean
      ? page.getByRole(role.trim() as any, { name: clean, exact: false })
      : page.getByRole(role.trim() as any)
    ).first();
  }

  // Looks like a raw CSS selector already.
  const looksCss = /^[#.\[]/.test(t) || /^[a-z]+[#.\[][\w-]/i.test(t) || /[>~+]/.test(t);
  if (looksCss && !/\s{2,}/.test(t)) {
    try {
      return page.locator(t).first();
    } catch {
      /* fall through to the heuristic chain */
    }
  }

  const esc = cssEscape(t);
  const attrSelector = [
    `[data-testid="${esc}"]`,
    `[data-test="${esc}"]`,
    `[name="${esc}"]`,
    `[aria-label="${esc}"]`,
    `[id="${esc}"]`,
    `[placeholder="${esc}"]`,
    `[value="${esc}"]`,
  ].join(', ');

  return page
    .getByRole('button', { name: t, exact: false })
    .or(page.getByRole('link', { name: t, exact: false }))
    .or(page.getByLabel(t, { exact: false }))
    .or(page.getByPlaceholder(t, { exact: false }))
    .or(page.getByTestId(t))
    .or(page.locator(attrSelector))
    .or(page.getByRole('textbox', { name: t, exact: false }))
    .or(page.getByText(t, { exact: false }))
    .first();
}

/** Convenience for generated code that needs to wait for the app to settle. */
export async function settle(page: Page, ms = 250): Promise<void> {
  try {
    await page.waitForLoadState('domcontentloaded', { timeout: 10000 });
  } catch {
    /* ignore */
  }
  await page.waitForTimeout(ms);
}
