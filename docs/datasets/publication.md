# Publish a reviewed monthly release

Publication does not replace evidence review. The monthly Codex task reviews all 500 relationships and produces the five release files. The scheduled candidate-export workflow remains a review aid only.

## One-time access

GitHub CLI uses Charles's existing login. In Codex on macOS, run authenticated `gh` commands with approved host/keychain access outside the sandbox: a sandbox-only `gh auth status` can incorrectly report that the keyring token is invalid.

Create a fine-grained Hugging Face token restricted to write access for `usedby/enterprise-ai-adoption-sample`, including pull request creation and merge. Store it as the GitHub repository Actions secret **HF_TOKEN**. Never paste the token into chat, commit it, or put it in an automation prompt. No new Python dependency is needed.

## Monthly publication

Clone the current GitHub repository. After semantic review, place the five validated files in one release directory:

- `data.jsonl`
- `manifest.json`
- `README.md`
- `CITATION.cff`
- `source-checks.json`

Run from the latest repository checkout:

```sh
python3 scripts/datasets/publish_release.py validate --release-dir /path/to/validated-release
python3 scripts/datasets/publish_release.py github --release-dir /path/to/validated-release
```

The publisher checks exactly 500 unique confirmed pairs, dated evidence decisions, audit correspondence and manifest hashes. It creates a deterministic branch and PR, waits for CI and merges through the PR. It refuses to overwrite a changed main branch or proceed past an unrelated open PR without inspection. It stages only the five release files and checks them against the remote PR before merging. Existing matching branches and PRs are reused.

A trusted-main GitHub Actions workflow then publishes the same five files through a Hugging Face PR. `HF_TOKEN` is available only to that workflow's publication step, never to pull request tests. All writes are confined to the fixed repository IDs in the script. It compares all five files, including audit-only changes, and verifies both main branches after merge.

## Verify and recover

```sh
python3 scripts/datasets/publish_release.py verify --release-dir /path/to/validated-release
gh run list --repo ckrzento/usedby-ai-adoption-sample --workflow mirror-reviewed-release.yml --limit 5
```

If Hugging Face fails, GitHub retains the exact reviewed release. Fix the access or transient failure and dispatch the mirror again on main:

```sh
gh workflow run mirror-reviewed-release.yml --repo ckrzento/usedby-ai-adoption-sample --ref main
```

Wait for the dispatched run and repeat `verify`. Do not produce a new monthly release until the partial publication is reconciled. The mirror reuses a matching open Hugging Face PR after an interrupted request, checks its contents, and makes no write if already synchronized. A failed or ambiguous write is never blindly repeated within the same attempt. An obsolete workflow checkout cannot replace a newer GitHub release. Success means all five main-branch files are byte-identical to the reviewed local files, not merely that the workflow finished.

The normal no-op path can run without `HF_TOKEN`; it does not prove that write authentication works. Check secret presence and test the authenticated path during setup.
