---
name: "rebase-pr"
description: >
  Use when asked to rebase a pull request. Checks out its branch, verifies the
  upstream remote, records the remote head, rebases onto `upstream/main`,
  verifies ancestry, runs pre-commit and tests, pushes with a ref-specific
  `--force-with-lease`, and monitors CI. Stops on a wrong upstream URL, failed
  fetch, failed lease, or conflict that needs resolution.
---

# Rebasing a Pull Request

When asked to "rebase a PR", follow this structured process:

## Prepare

- Check out the branch associated with the pull request into a local worktree
- Ensure the `upstream` remote names `redhat-et/ProtoBot`. If it is missing,
  add it with
  `git remote add upstream https://github.com/redhat-et/ProtoBot.git`. Run
  `git remote get-url upstream`; if it returns any URL other than
  `https://github.com/redhat-et/ProtoBot.git`, stop and report the mismatch.
- Before rebasing, fetch the PR branch and record its remote head SHA:
  ```bash
  git fetch origin <branch> &&
  expected_remote_head=$(git rev-parse FETCH_HEAD)
  ```

## Rebase

- Fetch `upstream`, rebase the branch on `upstream/main`, and verify the result
  is current:
  ```bash
  git fetch upstream &&
  git rebase upstream/main &&
  git merge-base --is-ancestor upstream/main HEAD
  ```
  If the fetch fails, stop and report the error instead of continuing on a
  stale `upstream/main`.
- Resolve any merge conflicts that arise during the rebase process
- Ensure all pre-commit checks pass before creating any commit for conflict
  resolution, and ensure all tests pass locally after the rebase

## Push and verify

- Push the rebased branch back to the remote repository with the recorded SHA
  in an explicit ref-specific lease:
  ```bash
  git push \
    --force-with-lease="refs/heads/<branch>:${expected_remote_head}" \
    origin HEAD:refs/heads/<branch>
  ```
  The push fails if the remote branch changed after the SHA was recorded; stop
  if the lease check fails and do not fall back to an unqualified force push.
- Monitor CI checks and address any issues that arise after pushing the
  rebased branch
- Clean up the local worktree after the rebase process is complete
