---
name: "rebase-pr"
description: >
  Use when asked to rebase a pull request. Checks out its branch into a local
  worktree, verifies the upstream remote, records the remote head and verifies
  the local branch contains it, rebases onto the pull request's base branch,
  verifies ancestry, runs pre-commit and tests, pushes with the recorded SHA
  in a ref-specific `--force-with-lease`, monitors CI, and cleans up the
  worktree. Stops on a wrong upstream URL, unavailable base branch, failed
  fetch, stale local branch, failed ancestry check, failed lease, or conflict
  that needs resolution.
---

# Rebasing a Pull Request

When asked to "rebase a PR", follow this structured process:

## Prepare

- Check out the branch associated with the pull request into a local worktree
- Read the pull request's base branch and persist it under the Git directory.
  Use the pull request's actual base. Do not assume `main`:
  ```bash
  base=$(gh pr view <n> --json baseRefName --jq .baseRefName) &&
  test -n "${base}" &&
  printf '%s\n' "${base}" > "$(git rev-parse --absolute-git-dir)/rebase-pr-base"
  ```
- Ensure the `upstream` remote names `redhat-et/ProtoBot`. If it is missing,
  add it with
  `git remote add upstream https://github.com/redhat-et/ProtoBot.git`. Run
  `git remote get-url upstream`; if it returns any URL other than
  `https://github.com/redhat-et/ProtoBot.git`, stop and report the mismatch.
- Before rebasing, fetch the PR branch and record its remote head SHA:
  ```bash
  git fetch origin <branch> &&
  git rev-parse FETCH_HEAD > "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head"
  ```

## Rebase

- Fetch `upstream`, rebase the branch on `upstream/${base}`, and verify the
  result is current:
  ```bash
  base=$(cat "$(git rev-parse --absolute-git-dir)/rebase-pr-base") &&
  test -n "${base}" &&
  git fetch origin <branch> &&
  git rev-parse FETCH_HEAD > "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head" &&
  expected_remote_head=$(cat "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head") &&
  git merge-base --is-ancestor "$expected_remote_head" HEAD &&
  git fetch upstream &&
  git rebase "upstream/${base}" &&
  git merge-base --is-ancestor "upstream/${base}" HEAD
  ```
  If the recorded remote head is not an ancestor of the local branch, stop and
  reconcile the local branch with the remote before rebasing so the push cannot
  drop commits already published.
  If the fetch fails, stop and report the error instead of continuing on a
  stale `upstream/${base}`.
- Resolve any merge conflicts that arise during the rebase process
- Ensure all pre-commit checks pass before creating any commit for conflict
  resolution, and ensure all tests pass locally after the rebase

## Push and verify

- Push the rebased branch back to the remote repository with the recorded SHA
  in an explicit ref-specific lease:
  ```bash
  expected_remote_head=$(cat "$(git rev-parse --absolute-git-dir)/rebase-pr-expected-head") &&
  git push \
    --force-with-lease="refs/heads/<branch>:${expected_remote_head}" \
    origin HEAD:refs/heads/<branch>
  ```
  The recorded SHA is written under the Git directory so it survives across
  separate shell invocations; each block can run as its own command.
  The push fails if the remote branch changed after the SHA was recorded; stop
  if the lease check fails and do not fall back to an unqualified force push.
- Monitor CI checks and address any issues that arise after pushing the
  rebased branch
- Clean up the local worktree after the rebase process is complete
