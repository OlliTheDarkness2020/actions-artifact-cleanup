#!/usr/bin/env python3
"""Delete old GitHub Actions workflow artifacts and workflow runs for all repos
of one account.

Artifacts: keep the newest N artifacts of each repo and everything younger
than D days. Delete every other artifact.

Runs: keep the newest R runs of each repo. Delete older finished runs.
Runs that are still queued or running are never deleted, and runs that own a
kept artifact are protected so that kept artifacts do not disappear with
their run.

Needs a token with access to the repos that must be cleaned:
  * classic PAT with scope "repo" (full control of private repositories), or
  * fine-grained PAT with "Actions: read and write" + "Metadata: read"
    for every repo that must be cleaned.
The token is read from $ARTIFACT_CLEANUP_TOKEN (fallback: $GITHUB_TOKEN).
"""

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"


def api(method, url, token):
    req = urllib.request.Request(
        url,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "artifact-cleanup",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as err:
        body = err.read()
        try:
            data = json.loads(body)
        except ValueError:
            data = {"message": body.decode(errors="replace")}
        return err.code, data
    except urllib.error.URLError as err:
        return 0, {"message": str(err)}


def list_repos(token, owner):
    repos, page = [], 1
    while True:
        status, data = api(
            "GET",
            f"{API}/user/repos?affiliation=owner&per_page=100&page={page}",
            token,
        )
        if status != 200:
            raise SystemExit(f"Cannot list repos (HTTP {status}): {data}")
        if not data:
            break
        repos.extend(data)
        if len(data) < 100:
            break
        page += 1
    return [r for r in repos if r["owner"]["login"].lower() == owner.lower()]


def list_artifacts(token, full_name):
    artifacts, page = [], 1
    while True:
        status, data = api(
            "GET",
            f"{API}/repos/{full_name}/actions/artifacts?per_page=100&page={page}",
            token,
        )
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"HTTP {status}: {data}")
        batch = (data or {}).get("artifacts", [])
        artifacts.extend(batch)
        total = (data or {}).get("total_count", 0)
        if len(artifacts) >= total or not batch:
            break
        page += 1
    return artifacts


def list_runs(token, full_name):
    runs, page = [], 1
    while True:
        status, data = api(
            "GET",
            f"{API}/repos/{full_name}/actions/runs?per_page=100&page={page}",
            token,
        )
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"HTTP {status}: {data}")
        batch = (data or {}).get("workflow_runs", [])
        runs.extend(batch)
        total = (data or {}).get("total_count", 0)
        if len(runs) >= total or not batch:
            break
        page += 1
    return runs


def parse_time(text):
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=dt.timezone.utc
    )


def human(size):
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024.0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", default=os.environ.get("GITHUB_REPOSITORY_OWNER", ""))
    parser.add_argument("--keep-days", type=int, default=7)
    parser.add_argument("--keep-newest", type=int, default=3)
    parser.add_argument("--keep-runs", type=int, default=4, help="Newest runs to keep per repo (0 disables run cleanup)")
    parser.add_argument("--repos", default="", help="Comma separated repo names (optional)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    token = os.environ.get("ARTIFACT_CLEANUP_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise SystemExit("Missing token: set ARTIFACT_CLEANUP_TOKEN.")
    if not args.owner:
        raise SystemExit("Missing --owner.")

    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=args.keep_days)
    only = {r.strip().lower() for r in args.repos.split(",") if r.strip()}

    repos = list_repos(token, args.owner)
    if only:
        repos = [r for r in repos if r["name"].lower() in only]

    rows, notes = [], []
    total_deleted = total_bytes = total_left = 0
    total_runs_deleted = total_runs_left = 0

    for repo in sorted(repos, key=lambda r: r["full_name"].lower()):
        full_name = repo["full_name"]
        try:
            artifacts = list_artifacts(token, full_name)
        except RuntimeError as err:
            notes.append(f"{full_name}: cannot list artifacts ({err})")
            rows.append((full_name, "n/a", "0 B", "n/a", "n/a", "n/a"))
            continue

        deleted = freed = left = 0
        protected_runs = set()

        # --- artifacts ---
        if artifacts:
            artifacts.sort(key=lambda a: parse_time(a["created_at"]), reverse=True)
            for idx, art in enumerate(artifacts):
                keep = idx < args.keep_newest or parse_time(art["created_at"]) >= cutoff
                if keep:
                    left += 1
                    run_id = (art.get("workflow_run") or {}).get("id")
                    if run_id:
                        protected_runs.add(run_id)
                    continue
                size = int(art.get("size_in_bytes") or 0)
                if args.dry_run:
                    print(f"[dry-run] would delete artifact {full_name} #{art['id']} {art['name']} ({human(size)})")
                    deleted += 1
                    freed += size
                    continue
                status, data = api(
                    "DELETE",
                    f"{API}/repos/{full_name}/actions/artifacts/{art['id']}",
                    token,
                )
                if status in (200, 204):
                    deleted += 1
                    freed += size
                else:
                    left += 1
                    notes.append(f"{full_name}: delete artifact #{art['id']} failed (HTTP {status}: {data.get('message', '')})")

        # --- workflow runs ---
        runs_deleted = runs_left = 0
        if args.keep_runs > 0:
            try:
                runs = list_runs(token, full_name)
            except RuntimeError as err:
                notes.append(f"{full_name}: cannot list runs ({err})")
                runs = None
            if runs is not None:
                runs.sort(key=lambda r: (parse_time(r["created_at"]), r["id"]), reverse=True)
                for idx, run in enumerate(runs):
                    keep = idx < args.keep_runs or run["id"] in protected_runs
                    if keep:
                        runs_left += 1
                        continue
                    if run.get("status") != "completed":
                        # Never delete queued or running runs.
                        runs_left += 1
                        continue
                    if args.dry_run:
                        print(
                            f"[dry-run] would delete run {full_name} #{run['id']} "
                            f"{run.get('name', '')} ({run.get('created_at', '')})"
                        )
                        runs_deleted += 1
                        continue
                    status, data = api(
                        "DELETE",
                        f"{API}/repos/{full_name}/actions/runs/{run['id']}",
                        token,
                    )
                    if status in (200, 204):
                        runs_deleted += 1
                    else:
                        runs_left += 1
                        notes.append(f"{full_name}: delete run #{run['id']} failed (HTTP {status}: {data.get('message', '')})")

        rows.append((full_name, deleted, human(freed), left, runs_deleted, runs_left))
        total_deleted += deleted
        total_bytes += freed
        total_left += left
        total_runs_deleted += runs_deleted
        total_runs_left += runs_left

    lines = [
        "| Repo | Artifacts deleted | Freed | Artifacts left | Runs deleted | Runs left |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    lines += [
        f"| {name} | {d} | {f} | {l} | {rd} | {rl} |"
        for name, d, f, l, rd, rl in rows
        if d or l or rd or rl
    ]
    lines += [
        "",
        (
            f"Total: {total_deleted} artifacts deleted, {human(total_bytes)} freed, "
            f"{total_left} artifacts kept; {total_runs_deleted} runs deleted, "
            f"{total_runs_left} runs kept."
        ),
    ]
    if args.dry_run:
        lines.insert(0, "**Dry run - nothing was deleted.**")
    if notes:
        lines += ["", "Notes:"] + [f"- {n}" for n in notes]

    report = "\n".join(lines)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")


if __name__ == "__main__":
    main()
