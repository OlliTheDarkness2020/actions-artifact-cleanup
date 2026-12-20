#!/usr/bin/env python3
"""Delete old GitHub Actions workflow artifacts for all repos of one account.

Rule: keep the newest N artifacts of each repo and everything younger than
D days. Delete every other artifact.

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

    for repo in sorted(repos, key=lambda r: r["full_name"].lower()):
        full_name = repo["full_name"]
        try:
            artifacts = list_artifacts(token, full_name)
        except RuntimeError as err:
            notes.append(f"{full_name}: cannot list artifacts ({err})")
            rows.append((full_name, "n/a", "0 B", "n/a"))
            continue
        if not artifacts:
            rows.append((full_name, 0, "0 B", 0))
            continue

        artifacts.sort(key=lambda a: parse_time(a["created_at"]), reverse=True)
        deleted = freed = left = failed = 0
        for idx, art in enumerate(artifacts):
            keep = idx < args.keep_newest or parse_time(art["created_at"]) >= cutoff
            if keep:
                left += 1
                continue
            size = int(art.get("size_in_bytes") or 0)
            if args.dry_run:
                print(f"[dry-run] would delete {full_name} #{art['id']} {art['name']} ({human(size)})")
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
                failed += 1
                left += 1
                notes.append(f"{full_name}: delete #{art['id']} failed (HTTP {status}: {data.get('message', '')})")

        rows.append((full_name, deleted, human(freed), left))
        total_deleted += deleted
        total_bytes += freed
        total_left += left

    lines = [
        "| Repo | Deleted | Freed | Left |",
        "|---|---:|---:|---:|",
    ]
    lines += [f"| {name} | {d} | {f} | {l} |" for name, d, f, l in rows if d or l]
    lines += [
        "",
        f"Total: {total_deleted} artifacts deleted, {human(total_bytes)} freed, {total_left} kept.",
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
