#!/usr/bin/env python3
"""
Bitrise Workflow Report Generator

Fetches build history from the Bitrise API for every app in an organization
and produces a CSV report with per-workflow metrics:

  - total_runs              Total finished builds triggered by this workflow
  - successful_runs         Builds that completed successfully
  - failed_runs             Builds that ended in failure or were aborted with failure
  - failure_rate_pct        failed_runs / total_runs * 100
  - avg_duration_seconds    Mean run time (wall-clock) across all finished builds
  - avg_duration_minutes    Same value expressed in minutes
  - runs_per_week           Average frequency at which this workflow ran
  - deployment_frequency_per_week  Populated only for deploy-category workflows
  - test_pass_rate_pct      Populated only for test-category workflows (success rate)

Workflow categories are inferred from the workflow name:
  deploy  – names containing: deploy, release, publish, distribution, dist, prod, staging
  test    – names containing: test, ui-test, unit-test, screenshot, detox, espresso
  build   – names containing: build, compile, assemble, bundle
  quality – names containing: lint, sonar, quality, check, scan, analyze
  prepare – names containing: setup, prepare, init, bootstrap
  other   – anything that does not match the above

Usage:
    python bitrise_report.py                        # last 30 days, all apps
    python bitrise_report.py --days 90              # last 90 days
    python bitrise_report.py --concurrency 8        # 8 parallel app requests
    python bitrise_report.py --output my_file.csv   # custom output file name
    python bitrise_report.py --verbose              # detailed logging

Environment variables (or .env file in project root):
    BITRISE_TOKEN     – required, personal access token
    BITRISE_ORG_SLUG  – optional, defaults to the hardcoded org slug
"""

import os
import csv
import asyncio
import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import time

import aiohttp

# ---------------------------------------------------------------------------
# Load .env from project root (one level up from this script)
# ---------------------------------------------------------------------------
try:
    from dotenv import load_dotenv
    _env_path = Path(__file__).parent.parent / ".env"
    if _env_path.exists():
        load_dotenv(_env_path)
except ImportError:
    pass  # dotenv is optional; fall back to system environment

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
BITRISE_API_URL = "https://api.bitrise.io/v0.1"
BITRISE_ORG_SLUG = os.environ.get("BITRISE_ORG_SLUG", "faaf890156b85228")
BITRISE_TOKEN = os.environ.get("BITRISE_TOKEN")

OUTPUT_DIR = Path(__file__).parent / "output"

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Workflow categorisation
# ---------------------------------------------------------------------------
# Checked in order; first match wins.
_CATEGORY_KEYWORDS: List[Tuple[str, List[str]]] = [
    ("deploy",  ["deploy", "release", "publish", "distribution", "dist", "prod", "staging"]),
    ("test",    ["test", "ui-test", "unit-test", "screenshot", "detox", "espresso"]),
    ("build",   ["build", "compile", "assemble", "bundle"]),
    ("quality", ["lint", "sonar", "quality", "check", "scan", "analyze"]),
    ("prepare", ["setup", "prepare", "init", "bootstrap"]),
]


def categorize_workflow(name: str) -> str:
    """Return the category label that best describes a workflow name."""
    lower = name.lower()
    for category, keywords in _CATEGORY_KEYWORDS:
        if any(kw in lower for kw in keywords):
            return category
    return "other"


# ---------------------------------------------------------------------------
# Build-status helpers
# ---------------------------------------------------------------------------
# Bitrise status codes: 0=not finished, 1=success, 2=error, 3=aborted w/ failure, 4=aborted w/ success
def _is_finished(status: int) -> bool:
    return status != 0


def _is_successful(status: int) -> bool:
    return status in (1, 4)


def _is_failed(status: int) -> bool:
    return status in (2, 3)


def _duration_seconds(build: Dict) -> Optional[float]:
    """Calculate wall-clock duration from build timestamps."""
    start_raw = build.get("started_on_worker_at") or build.get("triggered_at")
    end_raw = build.get("finished_at")
    if not start_raw or not end_raw:
        return None
    try:
        start = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
        end = datetime.fromisoformat(end_raw.replace("Z", "+00:00"))
        seconds = (end - start).total_seconds()
        return max(0.0, seconds)
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Per-workflow metric accumulator
# ---------------------------------------------------------------------------
class WorkflowMetrics:
    """Accumulates build data for a single (app, workflow) combination."""

    def __init__(self, app_name: str, app_slug: str, workflow_name: str) -> None:
        self.app_name = app_name
        self.app_slug = app_slug
        self.workflow_name = workflow_name
        self.workflow_category = categorize_workflow(workflow_name)

        self.total_runs = 0
        self.successful_runs = 0
        self.failed_runs = 0
        self._durations: List[float] = []

    def record(self, build: Dict) -> None:
        """Incorporate a single build record into the accumulated metrics."""
        status = build.get("status", 0)
        if not _is_finished(status):
            return

        self.total_runs += 1

        if _is_successful(status):
            self.successful_runs += 1
        elif _is_failed(status):
            self.failed_runs += 1

        duration = _duration_seconds(build)
        if duration is not None:
            self._durations.append(duration)

    def to_row(self, period_days: int) -> Dict:
        """Return a flat dict suitable for writing to CSV."""
        failure_rate = (
            round(self.failed_runs / self.total_runs * 100, 2)
            if self.total_runs > 0
            else 0.0
        )

        avg_s: Optional[float] = None
        avg_m: Optional[float] = None
        if self._durations:
            avg_s = round(sum(self._durations) / len(self._durations), 1)
            avg_m = round(avg_s / 60, 2)

        runs_per_week = round(self.total_runs / period_days * 7, 2) if period_days > 0 else 0.0

        deploy_freq = (
            runs_per_week if self.workflow_category == "deploy" else ""
        )
        test_pass = (
            round(self.successful_runs / self.total_runs * 100, 2)
            if self.workflow_category == "test" and self.total_runs > 0
            else ""
        )

        return {
            "app_name":                     self.app_name,
            "app_slug":                     self.app_slug,
            "workflow_name":                self.workflow_name,
            "workflow_category":            self.workflow_category,
            "total_runs":                   self.total_runs,
            "successful_runs":              self.successful_runs,
            "failed_runs":                  self.failed_runs,
            "failure_rate_pct":             failure_rate,
            "avg_duration_seconds":         avg_s if avg_s is not None else "",
            "avg_duration_minutes":         avg_m if avg_m is not None else "",
            "runs_per_week":                runs_per_week,
            "deployment_frequency_per_week": deploy_freq,
            "test_pass_rate_pct":           test_pass,
        }


# ---------------------------------------------------------------------------
# Bitrise API helpers
# ---------------------------------------------------------------------------
def _auth_headers() -> Dict[str, str]:
    return {
        "Authorization": BITRISE_TOKEN or "",
        "Accept": "application/json",
    }


async def _fetch_all_apps(session: aiohttp.ClientSession) -> List[Dict]:
    """Return all Bitrise apps in the configured organization (handles pagination)."""
    apps: List[Dict] = []
    next_cursor: Optional[str] = None
    page = 0

    while True:
        page += 1
        params: Dict = {}
        if next_cursor:
            params["next"] = next_cursor

        url = f"{BITRISE_API_URL}/organizations/{BITRISE_ORG_SLUG}/apps"
        async with session.get(url, headers=_auth_headers(), params=params) as resp:
            resp.raise_for_status()
            data = await resp.json()

        page_apps = data.get("data", [])
        apps.extend(page_apps)
        logger.debug(f"Apps page {page}: {len(page_apps)} apps (total so far: {len(apps)})")

        next_cursor = data.get("paging", {}).get("next")
        if not next_cursor:
            break

    return apps


async def _fetch_builds_for_app(
    session: aiohttp.ClientSession,
    app_slug: str,
    after_unix: int,
    semaphore: asyncio.Semaphore,
) -> List[Dict]:
    """
    Return all finished builds for a given app triggered after `after_unix` (Unix timestamp).
    Uses the semaphore to cap the number of concurrent in-flight requests.
    """
    builds: List[Dict] = []
    next_cursor: Optional[str] = None
    url = f"{BITRISE_API_URL}/apps/{app_slug}/builds"

    async with semaphore:
        while True:
            params: Dict = {
                "limit": 50,  # Bitrise API max is 50
                "after": after_unix,
            }
            if next_cursor:
                params["next"] = next_cursor

            try:
                async with session.get(url, headers=_auth_headers(), params=params) as resp:
                    if resp.status in (403, 404):
                        logger.debug(f"Skipping app {app_slug}: HTTP {resp.status}")
                        return builds
                    resp.raise_for_status()
                    data = await resp.json()
            except aiohttp.ClientResponseError as exc:
                logger.warning(f"HTTP error fetching builds for {app_slug}: {exc}")
                return builds
            except Exception as exc:
                logger.warning(f"Unexpected error fetching builds for {app_slug}: {exc}")
                return builds

            page_data = data.get("data", [])
            builds.extend(page_data)

            next_cursor = data.get("paging", {}).get("next")
            if not next_cursor:
                break

    return builds


# ---------------------------------------------------------------------------
# Core report logic
# ---------------------------------------------------------------------------
async def collect_metrics(
    days: int,
    concurrency: int,
) -> List[WorkflowMetrics]:
    """
    Fetch all build data and return a flat list of WorkflowMetrics objects,
    one per (app, workflow) combination that had at least one finished build.
    """
    after_unix = int(time.time()) - (days * 86400)
    after_label = datetime.now(timezone.utc) - timedelta(days=days)

    semaphore = asyncio.Semaphore(concurrency)
    connector = aiohttp.TCPConnector(limit=concurrency * 2)

    async with aiohttp.ClientSession(connector=connector) as session:
        # Step 1 – fetch all apps
        logger.info(f"Fetching apps from organization {BITRISE_ORG_SLUG}...")
        apps = await _fetch_all_apps(session)
        logger.info(f"Found {len(apps)} apps")

        # Step 2 – concurrently fetch builds for every app
        logger.info(
            f"Fetching builds from the last {days} days "
            f"(after {after_label.strftime('%Y-%m-%d')}) with concurrency={concurrency}..."
        )

        tasks = [
            _fetch_builds_for_app(session, app["slug"], after_unix, semaphore)
            for app in apps
        ]

        completed = 0
        all_builds_by_app: Dict[str, List[Dict]] = {}

        for app, coro in zip(apps, asyncio.as_completed(tasks)):
            builds = await coro
            all_builds_by_app[app["slug"]] = builds
            completed += 1
            if completed % 10 == 0 or completed == len(apps):
                logger.info(f"  Fetched builds: {completed}/{len(apps)} apps processed")

    # Step 3 – aggregate metrics per (app, workflow)
    logger.info("Aggregating metrics per workflow...")
    metrics: Dict[Tuple[str, str], WorkflowMetrics] = {}

    for app in apps:
        slug = app["slug"]
        name = app.get("title", slug)
        builds = all_builds_by_app.get(slug, [])

        for build in builds:
            workflow = build.get("triggered_workflow") or "unknown"
            key = (slug, workflow)
            if key not in metrics:
                metrics[key] = WorkflowMetrics(name, slug, workflow)
            metrics[key].record(build)

    # Return only entries that have at least one finished run
    return [m for m in metrics.values() if m.total_runs > 0]


def write_csv(rows: List[Dict], output_path: Path) -> None:
    """Write a list of row dicts to a CSV file."""
    if not rows:
        logger.warning("No data to write – CSV will not be created.")
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "app_name",
        "app_slug",
        "workflow_name",
        "workflow_category",
        "total_runs",
        "successful_runs",
        "failed_runs",
        "failure_rate_pct",
        "avg_duration_seconds",
        "avg_duration_minutes",
        "runs_per_week",
        "deployment_frequency_per_week",
        "test_pass_rate_pct",
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    logger.info(f"CSV written: {output_path}  ({len(rows)} rows)")


def write_summary_csv(metrics: List[WorkflowMetrics], period_days: int, output_path: Path) -> None:
    """
    Write an additional per-app summary CSV that rolls up all workflows
    for each app into a single row with aggregate figures.
    """
    from collections import defaultdict

    app_buckets: Dict[str, List[WorkflowMetrics]] = defaultdict(list)
    for m in metrics:
        app_buckets[m.app_slug].append(m)

    rows = []
    for app_slug, wf_list in sorted(app_buckets.items(), key=lambda x: x[1][0].app_name.lower()):
        app_name = wf_list[0].app_name
        total_runs = sum(m.total_runs for m in wf_list)
        successful = sum(m.successful_runs for m in wf_list)
        failed = sum(m.failed_runs for m in wf_list)
        failure_rate = round(failed / total_runs * 100, 2) if total_runs > 0 else 0.0

        all_durations = [d for m in wf_list for d in m._durations]
        avg_s = round(sum(all_durations) / len(all_durations), 1) if all_durations else ""
        avg_m = round(float(avg_s) / 60, 2) if avg_s != "" else ""

        unique_workflows = len(wf_list)
        deploy_wf = [m for m in wf_list if m.workflow_category == "deploy"]
        deploy_runs = sum(m.total_runs for m in deploy_wf)
        deploy_freq = round(deploy_runs / period_days * 7, 2) if deploy_runs > 0 else 0.0

        test_wf = [m for m in wf_list if m.workflow_category == "test"]
        test_total = sum(m.total_runs for m in test_wf)
        test_pass = (
            round(sum(m.successful_runs for m in test_wf) / test_total * 100, 2)
            if test_total > 0
            else ""
        )

        rows.append({
            "app_name":                     app_name,
            "app_slug":                     app_slug,
            "unique_workflows":             unique_workflows,
            "total_runs":                   total_runs,
            "successful_runs":              successful,
            "failed_runs":                  failed,
            "failure_rate_pct":             failure_rate,
            "avg_duration_seconds":         avg_s,
            "avg_duration_minutes":         avg_m,
            "deployment_frequency_per_week": deploy_freq,
            "test_pass_rate_pct":           test_pass,
        })

    if not rows:
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys())
    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    logger.info(f"Summary CSV written: {output_path}  ({len(rows)} apps)")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a Bitrise workflow metrics report as CSV.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Number of days of build history to analyse (default: 30)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=5,
        help="Number of parallel Bitrise API requests (default: 5)",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Override the output CSV file name (placed in bitrise-report/output/)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug-level logging",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )

    if not BITRISE_TOKEN:
        logger.error(
            "BITRISE_TOKEN is not set. "
            "Add it to the project .env file or export it as an environment variable."
        )
        sys.exit(1)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    detail_name = args.output or f"bitrise_workflow_report_{timestamp}.csv"
    summary_name = detail_name.replace(".csv", "_summary.csv")

    detail_path = OUTPUT_DIR / detail_name
    summary_path = OUTPUT_DIR / summary_name

    logger.info("=" * 60)
    logger.info("  Bitrise Workflow Report Generator")
    logger.info("=" * 60)
    logger.info(f"  Period    : last {args.days} days")
    logger.info(f"  Org slug  : {BITRISE_ORG_SLUG}")
    logger.info(f"  Detail    : {detail_path}")
    logger.info(f"  Summary   : {summary_path}")
    logger.info("=" * 60)

    metrics = await collect_metrics(days=args.days, concurrency=args.concurrency)

    if not metrics:
        logger.warning("No build data found for the specified period.")
        sys.exit(0)

    logger.info(
        f"Collected metrics for {len(metrics)} (app, workflow) combinations "
        f"across {len({m.app_slug for m in metrics})} apps."
    )

    # Detail CSV – one row per (app, workflow)
    detail_rows = sorted(
        [m.to_row(args.days) for m in metrics],
        key=lambda r: (r["app_name"].lower(), r["workflow_name"].lower()),
    )
    write_csv(detail_rows, detail_path)

    # Summary CSV – one row per app
    write_summary_csv(metrics, args.days, summary_path)

    logger.info("Done.")


if __name__ == "__main__":
    asyncio.run(main())
