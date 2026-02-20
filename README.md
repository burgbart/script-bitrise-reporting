# Bitrise Workflow Report

Standalone tool that pulls build history from the Bitrise API for every app in your organization and produces two CSV reports:

| File | Contents |
|---|---|
| `bitrise_workflow_report_<timestamp>.csv` | One row per **app × workflow** combination |
| `bitrise_workflow_report_<timestamp>_summary.csv` | One row per **app** (all workflows aggregated) |

---

## Metrics collected

| Column | Description |
|---|---|
| `app_name` | Bitrise app title |
| `app_slug` | Bitrise internal app identifier |
| `workflow_name` | Exact workflow name as configured in Bitrise |
| `workflow_category` | Inferred category (see table below) |
| `total_runs` | Finished builds triggered by this workflow in the period |
| `successful_runs` | Builds that ended with status *success* or *aborted with success* |
| `failed_runs` | Builds that ended with status *error* or *aborted with failure* |
| `failure_rate_pct` | `failed_runs / total_runs × 100` |
| `avg_duration_seconds` | Mean wall-clock run time across all finished builds |
| `avg_duration_minutes` | Same value in minutes |
| `runs_per_week` | Average weekly run frequency over the selected period |
| `deployment_frequency_per_week` | Populated **only** for `deploy`-category workflows |
| `test_pass_rate_pct` | Populated **only** for `test`-category workflows (success rate) |

### Workflow categories

Workflows are categorised by matching keywords in the workflow name (first match wins):

| Category | Matched keywords |
|---|---|
| `deploy` | deploy, release, publish, distribution, dist, prod, staging |
| `test` | test, ui-test, unit-test, screenshot, detox, espresso |
| `build` | build, compile, assemble, bundle |
| `quality` | lint, sonar, quality, check, scan, analyze |
| `prepare` | setup, prepare, init, bootstrap |
| `other` | anything that does not match the above |

---

## Setup

### 1. Environment variables

Add the following to the project-root `.env` file (or export them in your shell):

```
BITRISE_TOKEN=<your Bitrise personal access token>
BITRISE_ORG_SLUG=<your organization slug>   # optional, defaults to the existing org slug
```

Your personal access token can be created at **Bitrise → Account settings → Security → Personal access tokens**.

### 2. Dependencies

All dependencies are already listed in the project `requirements.txt`. If you haven't installed them yet:

```bash
pip install -r requirements.txt
```

---

## Usage

Run from the project root or from inside the `bitrise-report/` directory:

```bash
# Default: last 30 days, all apps
python bitrise-report/bitrise_report.py

# Last 90 days
python bitrise-report/bitrise_report.py --days 90

# Increase parallelism for large organisations (default: 5)
python bitrise-report/bitrise_report.py --concurrency 10

# Custom output file name (saved to bitrise-report/output/)
python bitrise-report/bitrise_report.py --output q1_2026.csv

# Verbose logging (shows per-page API calls)
python bitrise-report/bitrise_report.py --verbose
```

### All options

```
--days INT          Days of build history to analyse (default: 30)
--concurrency INT   Parallel Bitrise API requests    (default: 5)
--output FILENAME   Output CSV file name             (default: bitrise_workflow_report_<timestamp>.csv)
--verbose           Enable debug-level logging
```

---

## Output location

Reports are written to:

```
bitrise-report/
└── output/
    ├── bitrise_workflow_report_20260220_143000.csv          ← per-workflow detail
    └── bitrise_workflow_report_20260220_143000_summary.csv  ← per-app summary
```

---

## How it works

1. **Fetch apps** – calls `GET /organizations/{org_slug}/apps` (paginated) to get every app in the org.
2. **Fetch builds** – concurrently calls `GET /apps/{app_slug}/builds?after=<date>` for each app, paginating until all builds within the period are retrieved.
3. **Aggregate** – groups builds by `(app, triggered_workflow)` and computes the metrics above.
4. **Write CSVs** – emits the detail report and the rolled-up summary.
# bitrise-reporting
