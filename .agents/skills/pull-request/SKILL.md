---
name: "pull-request"
description: >
  Use when asked to create or finalize a pull request. Verifies the upstream
  remote, rebases existing work or creates a no-track branch from
  `upstream/main`, verifies the local branch contains the recorded remote head,
  checks ancestry, records the published remote head, pushes rebase results
  with the recorded SHA in a ref-specific `--force-with-lease`, monitors CI,
  CodeRabbit, and `fullsend-ai-review[bot]` feedback, and enables auto-merge.
  Stops on a wrong upstream URL, failed fetch, stale local branch, failed
  ancestry check, or failed lease.
---

# Creating a Pull Request

When asked to "make a PR" or "create a pull request", follow this structured
process:

## Start from upstream

- Ensure the `upstream` remote names `redhat-et/ProtoBot`. If it is missing,
  add it with
  `git remote add upstream https://github.com/redhat-et/ProtoBot.git`. Run
  `git remote get-url upstream`; if it returns any URL other than
  `https://github.com/redhat-et/ProtoBot.git`, stop and report the mismatch.
- If the requested work is already committed on a feature branch, keep that
  branch and rebase it; do not create a new branch, which would omit the
  existing commits. If the branch is already published, record its remote head
  SHA before the rebase and use the explicit ref-specific
  `git push --force-with-lease` procedure in the `rebase-pr` skill.
  ```bash
  git fetch origin <branch> &&
  git rev-parse FETCH_HEAD > "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head" &&
  expected_remote_head=$(cat "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head") &&
  git switch <branch> &&
  git merge-base --is-ancestor "$expected_remote_head" HEAD &&
  git fetch upstream &&
  git rebase upstream/main &&
  git merge-base --is-ancestor upstream/main HEAD
  ```
  If the recorded remote head is not an ancestor of the local branch, stop and
  reconcile the local branch with the remote before rebasing so the push cannot
  drop commits already published.
- For new work, create a no-track branch from `upstream/main`; never branch
  from local `main`, `origin/main`, or an existing feature branch. Syncing a
  fork does not move branches created from it.
  ```bash
  git fetch upstream &&
  git switch --no-track -c agent/<issue>-<topic> upstream/main &&
  git merge-base --is-ancestor upstream/main HEAD
  ```
  Publish the new branch with
  `git push --set-upstream origin agent/<issue>-<topic>` after committing.
- If any fetch fails, stop and report the error instead of continuing on a
  stale `upstream/main`.
- Rebase your branch on the latest `upstream/main` before every push to ensure
  it is up to date. After the branch is published, rebasing rewrites its
  published commits; only the follow-up push updates the remote branch. Record
  its remote head SHA before each rebase and use that recorded SHA in the
  explicit ref-specific `git push --force-with-lease` procedure in the
  `rebase-pr` skill; never use an unqualified force push.
- Ensure all tests pass and the code is ready for review

## Open and monitor

- Create the Pull Request on GitHub
- Monitor CI checks and address any issues
- Await coderabbit's review and thoughtfully address any feedback. You can
  look at the CodeRabbit status check to see if the review is complete.
  - For each CodeRabbit comment, decide whether to address it or not based on
    the intended behavior of the change.
  - Whether or not you implement a change, respond to the comment with a clear
    explanation of your decision. Start your response with "(AI generated)".
- Also address feedback from `fullsend-ai-review[bot]` if applicable, and
  respond to their comments in the same manner.

## Finalize

- Once all checks and reviews are passed, record the PR branch's remote head
  SHA, perform a final rebase on `upstream/main`, and verify ancestry:
  ```bash
  git fetch origin <branch> &&
  git rev-parse FETCH_HEAD > "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head" &&
  expected_remote_head=$(cat "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head") &&
  git merge-base --is-ancestor "$expected_remote_head" HEAD &&
  git fetch upstream &&
  git rebase upstream/main &&
  git merge-base --is-ancestor upstream/main HEAD
  ```
  If the recorded remote head is not an ancestor of the local branch, stop and
  reconcile the local branch with the remote before rebasing so the push cannot
  drop commits already published.
- Push the rebased branch before waiting for CI or review checks. When the
  rebase rewrote published commits, use the recorded SHA in the explicit
  ref-specific `git push --force-with-lease` procedure in the `rebase-pr`
  skill.
- Ensure CI checks pass after pushing the rebased branch
- Wait for the post-rebase CodeRabbit and `fullsend-ai-review[bot]` checks,
  addressing and responding to any feedback as described above.
- Enable auto-merge: `gh pr merge <id> --auto --merge`
- STOP. You have completed the pull request process.
