# Testing locally, then putting it on the web

Part 1 gets it running on your machine. Part 2 puts it on a server your team can reach, behind
HTTPS and a password.

---

# Part 1 · Test it locally

## Step 1 — Install

```bash
cd autotest-platform
./setup.sh
```

That creates a virtualenv, installs the Python deps, `npm install`s Playwright, downloads Chromium
(~150 MB, once), copies `.env.example` to `.env`, and generates the sample spreadsheets.

On Linux the browser also needs system libraries. If the download step complains:

```bash
sudo npx playwright install-deps      # run from the runner/ folder
```

Prerequisites: **Python 3.10+** and **Node 18+**. Check with `python3 -V` and `node -v`.

## Step 2 — Prove the plumbing works, with no browser

```bash
source .venv/bin/activate
python tests/test_pipeline.py
```

Seven checks covering step translation, the rule parser, code generation, the Excel round-trip,
result collection, report rendering and JSON extraction. All should pass in under a second. If this
fails, nothing else will work — fix it here.

## Step 3 — Start the demo app

The repo ships a tiny shop so you can test the full loop without pointing at anything real.
In a **second terminal**:

```bash
cd autotest-platform
python -m http.server 8899 --directory samples/demo-app
```

Valid logins are `demo_user` / `demo_pass`. `locked_user` and any wrong password produce real error
messages, so failing tests fail for genuine reasons.

## Step 4 — Run one from the command line

The CLI is the same pipeline as the web UI, and it prints everything, which makes it the better
place to start:

```bash
python cli.py --url http://127.0.0.1:8899 \
              --user demo_user --password demo_pass \
              --requirements samples/login_requirements.txt
```

Watch it walk the seven stages. At the end you get paths to `report.html`, `results.xlsx` and
`generated.spec.ts`. Open the report:

```bash
open runs/*/report.html          # macOS   (xdg-open on Linux)
```

Useful flags while you are getting a feel for it:

| Flag | Why |
| --- | --- |
| `--dry-run` | Generate the spec but never launch a browser. Fast way to check the AI understood you. |
| `--headed` | Watch the browser drive itself. The single most useful debugging tool here. |
| `--browser firefox` | Cross-browser check. |
| `--screenshots on-failure` | Faster runs once you trust a suite. |

## Step 5 — Start the web UI

```bash
uvicorn backend.main:app --reload --port 8000
```

Open <http://127.0.0.1:8000>. The chips along the top tell you what the backend can see: LLM
provider, Node, Playwright, browser. Amber is fine — it means "will install on first run" or "no
model, using the rule engine".

Fill in `http://127.0.0.1:8899`, `demo_user` / `demo_pass`, paste the requirements from the README,
and hit **Run tests**. The log streams live; the report appears inline when it finishes.

## Step 6 — Try the spreadsheet paths

```bash
python samples/make_samples.py
```

Upload `samples/test_data.xlsx` **together with** requirements text → 4 data rows × your test cases,
each run separately. Upload `samples/test_cases.xlsx` **on its own** → its `Steps` column means each
row is a whole test case, and the requirements box can stay empty.

Download the result and look at the new columns and the `Run Summary` sheet.

## Step 7 — Turn on the AI

Everything so far used the rule engine. For fully local AI:

```bash
brew install ollama          # or https://ollama.com/download
ollama serve
ollama pull qwen2.5-coder:7b
```

`.env` already points at it (`LLM_PROVIDER=ollama`). Restart the server — the top-left chip turns
green. Or use a cloud model instead:

```dotenv
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
```

Now write requirements the way you would to a colleague — vague, unnumbered, a pasted PRD — and see
how the generated `cases.json` differs from what the rule engine produced.

## Step 8 — Point it at something real

Use a **staging** environment and a **dedicated test account**. See the safety note at the end
before you run this against anything that matters.

---

# Part 2 · Deploy to the web

Target: a small VPS running Docker, with Caddy terminating HTTPS and a shared password in front.
Roughly 20 minutes.

**Why a VPS and not a serverless host:** each run launches a real browser. You need ~2 GB RAM, a
writable disk for screenshots, and long-lived connections for the live log. Most function platforms
give you none of the three.

## Step 1 — Get a server

Any provider works. Minimum sensible spec:

| | |
| --- | --- |
| CPU | 2 vCPU |
| RAM | **4 GB** (2 GB works for one run at a time; Chromium is hungry) |
| Disk | 40 GB (screenshots accumulate) |
| OS | Ubuntu 24.04 LTS |

Hetzner CX22 (~€4/mo), DigitalOcean 2 GB/2 vCPU (~$18/mo) or an AWS `t3.small` all do the job.
Add Docker:

```bash
ssh root@YOUR_SERVER_IP
curl -fsSL https://get.docker.com | sh
```

Basic hardening before anything else:

```bash
adduser deploy && usermod -aG docker,sudo deploy
ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw enable
# then log back in as deploy, and disable root SSH login
```

## Step 2 — Point a domain at it

Create an **A record** for `tests.yourcompany.com` → your server's IP. Caddy needs this to work
*before* it starts, because it fetches the certificate on boot. Confirm:

```bash
dig +short tests.yourcompany.com     # must print your server IP
```

## Step 3 — Get the code onto the server

```bash
git clone <your-repo> autotest-platform && cd autotest-platform
cp .env.example .env
```

## Step 4 — Generate the password hash

```bash
docker run --rm caddy:2-alpine caddy hash-password --plaintext 'a-long-shared-password'
# $2a$14$Xy...
```

## Step 5 — Fill in `.env`

```dotenv
SITE_ADDRESS=tests.yourcompany.com
ACME_EMAIL=you@yourcompany.com
BASIC_AUTH_USER=qa
BASIC_AUTH_HASH=$2a$14$Xy...        # paste the hash from step 4

LLM_PROVIDER=anthropic              # or ollama, see step 8
ANTHROPIC_API_KEY=sk-ant-...

HEADLESS=true
BROWSER=chromium
RUNS_DIR=/data/runs
PLAYWRIGHT_VERSION=1.62.1           # must match runner/package.json
```

Then `chmod 600 .env` — it holds an API key.

> **Dollar signs.** bcrypt hashes contain `$`, and Compose treats `$` as a variable. Either escape
> them (`$$2a$$14$$...`) or keep the hash in `.env` as shown here, which Compose reads literally.

## Step 6 — Launch

```bash
docker compose up -d --build          # first build ~5 minutes
docker compose logs -f app
```

Open `https://tests.yourcompany.com`. The browser asks for the username and password from step 5,
then you get the UI. The certificate is already valid — Caddy handled it.

## Step 7 — Check it end to end

```bash
curl -u qa:a-long-shared-password https://tests.yourcompany.com/api/health
```

Expect `"node": true`, `"playwright_deps": true`, `"browsers": true`. Then run a real test from the
UI against a public staging URL and confirm screenshots appear in the report.

## Step 8 — (Optional) local AI on the server

Keeps requirement text and credentials entirely on your own hardware:

```bash
docker compose --profile ollama up -d
docker compose exec ollama ollama pull qwen2.5-coder:7b
```

Set `LLM_PROVIDER=ollama` in `.env` and `docker compose restart app`. Compose already points the app
at `http://ollama:11434`. Budget ~8 GB RAM for a 7B model — bump the server first.

---

## Running it

**Update to a new version**

```bash
git pull && docker compose up -d --build
```

**Back up the runs**

```bash
docker run --rm -v autotest-platform_runs:/data -v $PWD:/backup alpine \
  tar czf /backup/runs-$(date +%F).tar.gz -C /data .
```

**Stop the disk filling up** — screenshots are the bulk. Keep 30 days:

```bash
# crontab -e
0 3 * * * docker compose -f /home/deploy/autotest-platform/docker-compose.yml \
  exec -T app find /data/runs -maxdepth 1 -type d -mtime +30 -exec rm -rf {} +
```

**Logs**

```bash
docker compose logs -f app          # pipeline + Playwright output
docker compose logs -f caddy        # HTTP + TLS
```

---

## Things that will bite you

| Symptom | Cause and fix |
| --- | --- |
| Live log arrives all at once at the end | A proxy is buffering SSE. The bundled Caddyfile sets `flush_interval -1`; if you swap in nginx you need `proxy_buffering off;` on `/api/runs/*/events`. |
| Run starts, then "Unknown run" | More than one worker. Run state is in memory — keep `--workers 1`. |
| Chromium crashes mid-run | Shared memory. Compose sets `shm_size: 1gb` and `ipc: host`; keep both. |
| `Executable doesn't exist at /ms-playwright/...` | `PLAYWRIGHT_VERSION` and `runner/package.json` disagree. Make them match and rebuild. |
| Caddy will not get a certificate | DNS not pointing at the box yet, or 80/443 blocked. Fix DNS, `ufw allow 80,443`, then `docker compose restart caddy`. |
| Everything times out against your staging site | The server's IP is not allowlisted. Add it, or run the platform inside the same network. |
| Memory climbs over a long day | Runs are sequential but browsers leak. The container has a 3 GB limit and restarts; `docker compose restart app` if you need it sooner. |

---

## Before you point it at production

This platform types credentials into a website and clicks whatever the requirements say. Treat that
seriously:

- **Staging only, with a dedicated test account.** Never a real user's credentials, never an admin
  account. A generated step that says "click Delete" will click Delete.
- **The password wall is the whole security model.** The app has no user accounts, no authorization,
  no audit log. Anyone who gets past basic auth can make your server browse anywhere and can read
  every past run's screenshots — which may contain customer data.
- **Screenshots are records.** If your test data includes real personal data, the run folder is now a
  personal-data store. That is what the retention cron above is for.
- **Restrict it further if you can.** Bind to a VPN or private network, or add `remote_ip` filtering
  in the Caddyfile, so it is not reachable from the open internet at all.
- **Rotate the shared password** when someone leaves; regenerate the hash and
  `docker compose restart caddy`.

If it ever becomes more than an internal tool, the next steps are real user accounts, an allowlist of
testable domains, and per-run audit records.
