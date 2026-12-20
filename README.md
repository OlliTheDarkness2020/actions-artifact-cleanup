# actions-artifact-cleanup

Deletes old GitHub Actions workflow artifacts and workflow runs for all repositories of the account.

## Rule

**Artifacts** - for each repository the script keeps:

- the **3 newest** artifacts, and
- every artifact that is **younger than 7 days**.

**Runs** - for each repository the script keeps the **4 newest workflow runs**.
Older finished runs are deleted (this also removes their logs).

Safety rules:

- Runs that are queued or running are never deleted.
- A run that owns a kept artifact is never deleted, so kept artifacts do not disappear with their run.

The script prints a table per repo (artifacts deleted, freed, artifacts left, runs deleted, runs left) and writes it to the Actions run summary.

You can change the rule in `.github/workflows/cleanup-artifacts.yml` (`--keep-days`, `--keep-newest`, `--keep-runs`). `--keep-runs 0` turns off run cleanup.

## Automatic run

The workflow `.github/workflows/cleanup-artifacts.yml` runs **every Sunday at 04:00 UTC**. It does not need a running PC.

## Setup (one time)

The workflow needs a token that can see all repositories:

1. Create a **fine-grained personal access token** (Settings → Developer settings → Personal access tokens → Fine-grained tokens) for account `OlliTheDarkness2020`:
   - Repository access: **All repositories**
   - Permissions: **Actions: Read and write**, **Metadata: Read**
   - Alternatively use a **classic token** with scope **`repo`**.
2. Add the token in this repository: Settings → Secrets and variables → Actions → **New repository secret**.
   - Name: `CLEANUP_TOKEN`
   - Value: the token.

Without the secret the run stops with an error message and deletes nothing.

## Manual start

GitHub → this repository → **Actions** → **Clean old workflow artifacts** → **Run workflow**.

Tick "Only show what would be deleted" for a dry run.

## Local run

```bash
export ARTIFACT_CLEANUP_TOKEN=...
python3 scripts/cleanup_artifacts.py --owner OlliTheDarkness2020 --keep-days 7 --keep-newest 3 --keep-runs 4
# optional: --dry-run, --keep-runs 0 (no run cleanup), --repos "RepoA,RepoB"
```

Only Python 3 standard library is needed.
