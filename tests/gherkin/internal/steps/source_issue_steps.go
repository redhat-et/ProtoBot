// Steps in this file demonstrate the source-issue closure requirements
// (REQ-COORD-00024, REQ-COORD-00034) and the closure recheck requirement
// (REQ-COORD-00023), following this package's
// documented convention of shelling out to the production modules and
// scripts rather than reimplementing their behavior.
//
// The source-issue scenarios stage a crafted `source-ask-inventory.json`
// (the file `.fullsend/scripts/pre-protobot-coordinator.sh` stages from the
// combined open and merged pull request lists) and drive
// `scripts/coordinator_admission.py`'s source-issue closure pass through the
// real `coordinator_admission.py plan` command, the same convention the
// REQ-COORD-00033 steps follow when they drive `coordinator_mutations.py
// check-settled`. Plain, unmanaged open issues stand in for source issues.
//
// The REQ-COORD-00023 scenarios extract `apply_closure_candidate` from
// `.fullsend/scripts/post-protobot-coordinator.sh` with the same
// extractBashFunction helper the other post-script scenarios use, and
// run it against a stubbed `gh` that serves a canned main HEAD and
// records every invocation (and the content of any `-F key=@file`
// payload) to a log, mirroring scripts/test_post_protobot_coordinator.py's
// fake `gh`.
package steps

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/cucumber/godog"
)

// registerSourceIssueSteps adds the source-issue closure step definitions
// to the shared scenario context. Called from registerCoordinatorSteps.
func registerSourceIssueSteps(ctx *godog.ScenarioContext) {
	ctx.Given(`^plain issue (\d+) is open and unmanaged$`, plainIssueOpenAndUnmanaged)
	ctx.Given(`^the main evidence report is complete with "([^"]+)" passing$`, evidenceCompletePassing)
	ctx.Given(`^the source-ask inventory records ask "([^"]+)" of issue (\d+) mapped to requirements "([^"]+)" as (verified|unverified)$`, sourceAskInventoryRecordsRequirementsAsk)
	ctx.Given(`^the source-ask inventory records exclusion ask "([^"]+)" of issue (\d+) as (verified|unverified)$`, sourceAskInventoryRecordsExclusionAsk)
	ctx.Given(`^the source-ask inventory is not staged$`, sourceAskInventoryIsNotStaged)
	ctx.Given(`^the staged review comments include a comment on pull request (\d+) mentioning issue (\d+) with url "([^"]+)"$`, stagedReviewCommentMentioningIssue)

	ctx.Then(`^the plan emits a source-completion closure candidate for issue (\d+)$`, planEmitsSourceCompletionCandidate)
	ctx.Then(`^the plan emits no closure candidate for issue (\d+)$`, planEmitsNoClosureCandidate)
	ctx.Then(`^the plan keeps source issue (\d+) open$`, planKeepsSourceIssueOpen)
	ctx.Then(`^the plan closure rationale for issue (\d+) mentions "([^"]+)"$`, planClosureRationaleMentions)
	ctx.Then(`^the closure candidate for issue (\d+) carries a reviewer link to "([^"]+)"$`, closureCandidateCarriesReviewerLink)

	ctx.Given(`^a closure candidate for issue (\d+) evaluated at main SHA "([^"]+)"$`, closureCandidateEvaluatedAtMainSHA)
	ctx.Given(`^the GitHub API reports main HEAD as "([^"]+)"$`, gitHubAPIReportsMainHEAD)
	ctx.When(`^the closure candidate is applied$`, theClosureCandidateIsApplied)
	ctx.Then(`^the closure comment names the evaluated SHA "([^"]+)"$`, theClosureCommentNamesTheSHA)
	ctx.Then(`^the issue is closed as completed$`, theIssueIsClosedAsCompleted)
	ctx.Then(`^no issue was closed$`, noIssueWasClosed)
	ctx.Then(`^no closure comment was posted$`, noClosureCommentWasPosted)
}

// evidenceCompletePassing stages a complete evidence report in which every
// comma-separated requirement ID has status passing, mirroring the staged
// `evidence-report.json` the preflight produces on a green main.
func evidenceCompletePassing(requirements string) error {
	entries := []any{}
	for _, requirement := range splitList(requirements) {
		entries = append(entries, map[string]any{
			"requirement_id": requirement,
			"status":         "passing",
		})
	}
	coordWorld.evidence = map[string]any{
		"status":       "complete",
		"requirements": entries,
	}
	return nil
}

func plainIssueOpenAndUnmanaged(number int) error {
	coordWorld.issues = append(coordWorld.issues, coordinatorIssue{
		number: number,
		labels: []string{},
	})
	return nil
}

func sourceAskInventoryRecordsRequirementsAsk(askID string, issue int, requirements string, verdict string) error {
	verified := verdict == "verified"
	entry := map[string]any{
		"kind":         "requirements",
		"source_issue": issue,
		"pull_request": 34,
		"ask_id":       askID,
		"ask_text":     "fixture ask",
		"requirements": splitList(requirements),
		"verified":     verified,
		"reason":       "",
	}
	if !verified {
		entry["reason"] = "requirement(s) not passing in the latest-main evidence report: " + requirements
	}
	coordWorld.sourceAsks = append(coordWorld.sourceAsks, entry)
	coordWorld.sourceAsksStaged = true
	return nil
}

func sourceAskInventoryRecordsExclusionAsk(askID string, issue int, verdict string) error {
	verified := verdict == "verified"
	entry := map[string]any{
		"kind":         "exclusion",
		"source_issue": issue,
		"pull_request": 34,
		"ask_id":       askID,
		"ask_text":     "fixture ask",
		"link":         "https://github.com/example/repo/pull/34#issuecomment-1",
		"verified":     verified,
		"reason":       "",
	}
	if !verified {
		entry["reason"] = "linked review or comment could not be fetched"
	}
	coordWorld.sourceAsks = append(coordWorld.sourceAsks, entry)
	coordWorld.sourceAsksStaged = true
	return nil
}

func sourceAskInventoryIsNotStaged() error {
	coordWorld.sourceAsksStaged = false
	coordWorld.sourceAsks = nil
	return nil
}

func stagedReviewCommentMentioningIssue(pullRequest int, issue int, url string) error {
	coordWorld.reviewComments = append(coordWorld.reviewComments, map[string]any{
		"id":                  len(coordWorld.reviewComments) + 1,
		"pull_request_number": pullRequest,
		"html_url":            url,
		"author":              "reviewer",
		"body":                fmt.Sprintf("Verified issue #%d and its approved asks on main.", issue),
	})
	return nil
}

// --- closure candidates ----------------------------------------------

func findSourceCompletionCandidate(number int) map[string]any {
	for _, raw := range closureCandidates() {
		candidate, _ := raw.(map[string]any)
		if candidate == nil {
			continue
		}
		if candidate["reason"] == "source-completion" && issueNumberMatches(candidate["issue"], number) {
			return candidate
		}
	}
	return nil
}

func planEmitsSourceCompletionCandidate(number int) error {
	if findSourceCompletionCandidate(number) == nil {
		return fmt.Errorf("expected a source-completion closure candidate for issue %d, but found: %v", number, coordWorld.plan["closure_candidates"])
	}
	return nil
}

func planEmitsNoClosureCandidate(number int) error {
	for _, raw := range closureCandidates() {
		candidate, _ := raw.(map[string]any)
		if candidate == nil {
			continue
		}
		if issueNumberMatches(candidate["issue"], number) {
			return fmt.Errorf("expected no closure candidate for issue %d, but found: %v", number, candidate)
		}
	}
	return nil
}

func planKeepsSourceIssueOpen(number int) error {
	keepLine := fmt.Sprintf("source issue #%d", number)
	notes, _ := coordWorld.plan["notes"].([]any)
	for _, raw := range notes {
		note, _ := raw.(string)
		if strings.Contains(note, keepLine) && strings.Contains(note, "keeping open") {
			return nil
		}
	}
	return fmt.Errorf("expected a plan note keeping source issue %d open, notes: %v", number, notes)
}

func planClosureRationaleMentions(number int, needle string) error {
	candidate := findSourceCompletionCandidate(number)
	if candidate == nil {
		return fmt.Errorf("expected a source-completion closure candidate for issue %d, but found: %v", number, coordWorld.plan["closure_candidates"])
	}
	rationale, _ := candidate["rationale"].(string)
	if !strings.Contains(rationale, needle) {
		return fmt.Errorf("expected the closure rationale for issue %d to mention %q, got: %q", number, needle, rationale)
	}
	return nil
}

func closureCandidateCarriesReviewerLink(number int, url string) error {
	candidate := findSourceCompletionCandidate(number)
	if candidate == nil {
		return fmt.Errorf("expected a source-completion closure candidate for issue %d, but found: %v", number, coordWorld.plan["closure_candidates"])
	}
	links, _ := candidate["reviewer_links"].([]any)
	for _, raw := range links {
		if link, _ := raw.(string); link == url {
			return nil
		}
	}
	return fmt.Errorf("expected the closure candidate for issue %d to carry reviewer link %q, got: %v", number, url, links)
}

// --- REQ-COORD-00023: closure rechecks main HEAD and records the SHA ---

func closureCandidateEvaluatedAtMainSHA(number int, sha string) error {
	coordWorld.recheckIssue = number
	coordWorld.recheckEvaluated = sha
	if coordWorld.recheckMainHead == "" {
		// Default the reported main HEAD to the evaluated SHA only when
		// the API step has not already set one, so an explicit
		// "the GitHub API reports main HEAD as ..." Given keeps its
		// value regardless of step order.
		coordWorld.recheckMainHead = sha
	}
	return nil
}

func gitHubAPIReportsMainHEAD(sha string) error {
	coordWorld.recheckMainHead = sha
	return nil
}

// writeClosureGhStub creates a stub `gh` that records every invocation to
// gh_calls.log (including the content of any `-F key=@file` payload) and
// serves canned responses for the paths `apply_closure_candidate` uses:
// commits/main, the open pull request list, the in-flight workflow runs,
// and issue comments/labels.
func writeClosureGhStub(binDir, mainShaFile string) error {
	stubScript := fmt.Sprintf(`#!/usr/bin/env bash
if [ -n "${FAKE_GH_LOG:-}" ]; then
  {
    printf '%%s\n' "$*"
    prev=""
    for arg in "$@"; do
      case "${prev}" in
        -F|--field)
          case "${arg}" in
            *=@*)
              file="${arg#*=@}"
              echo "--- file: ${file} ---"
              cat "${file}" || true
              echo "--- end file ---"
              ;;
          esac
          ;;
      esac
      prev="${arg}"
    done
  } >> "${FAKE_GH_LOG}"
fi
if [ "${1:-}" != "api" ]; then
  echo "fake gh: unsupported subcommand: ${1:-}" >&2
  exit 1
fi
shift
path=""
while [ $# -gt 0 ]; do
  case "$1" in
    --method)
      shift 2
      ;;
    -f|-F|--raw-field|--field|--jq|-H|--header)
      shift 2
      ;;
    --paginate|--slurp)
      shift
      ;;
    --*)
      shift
      ;;
    *)
      path="$1"
      break
      ;;
  esac
done
case "${path}" in
  repos/*/commits/main)
    cat %q
    ;;
  repos/*/pulls*)
    printf '[]\n'
    ;;
  repos/*/actions/runs*)
    printf '{"workflow_runs": []}\n'
    ;;
  repos/*/issues/*/comments|repos/*/issues/*/labels*|repos/*/issues/*)
    printf '{}\n'
    ;;
  *)
    echo "fake gh: unhandled path: ${path}" >&2
    exit 1
    ;;
esac
exit 0
`, mainShaFile)
	return os.WriteFile(filepath.Join(binDir, "gh"), []byte(stubScript), 0o755) //nolint:gosec
}

// buildClosureRecheckHarness extracts `apply_closure_candidate` and the
// helpers it calls from the post-script and writes a harness that applies
// a `completion` closure candidate for *number* at *evaluatedSHA*.
func buildClosureRecheckHarness(root, dir, source string) (string, error) {
	names := []string{
		"sanitize_log_text",
		"log_error",
		"log_info",
		"gh_issue_api",
		"clear_coordination_labels",
		"set_coordination_label",
		"apply_closure_candidate",
	}
	var harness strings.Builder
	harness.WriteString("#!/usr/bin/env bash\nset -euo pipefail\napi_errors=()\n")
	for _, name := range names {
		fn, err := extractBashFunction(source, name)
		if err != nil {
			return "", err
		}
		harness.WriteString(fn)
		harness.WriteString("\n")
	}
	fmt.Fprintf(&harness, "repo=octo/example\ntarget_repo=%q\nwork_dir=\"$(mktemp -d)\"\n", root)
	harness.WriteString("applied_file=\"${work_dir}/applied.ndjson\"\n: >\"${applied_file}\"\n")
	fmt.Fprintf(&harness, "apply_closure_candidate \"$1\" \"$2\"\n")
	return writeHarness(dir, "closure_recheck_harness.sh", harness.String())
}

func theClosureCandidateIsApplied() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	source, err := readPostScript()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-closure-recheck-")
	if err != nil {
		return fmt.Errorf("steps: creating work dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()

	binDir, logPath, harnessPath, cleanup, err := writeClosureRecheckFixtures(root, dir, source)
	if err != nil {
		return err
	}
	defer cleanup()
	candidate := fmt.Sprintf(
		`{"issue": %d, "reason": "completion", "replacement_issues": [], "rationale": "Every scoped requirement passes in the latest main evidence report.", "reviewer_links": []}`,
		coordWorld.recheckIssue,
	)
	env := append(isolatedGhEnv(binDir), "FAKE_GH_LOG="+logPath)
	stdout, stderr, exitCode, err := runCommandWithEnv(dir, env, "bash", harnessPath, candidate, coordWorld.recheckEvaluated)
	if err != nil {
		return err
	}
	coordWorld.stdout, coordWorld.stderr, coordWorld.exitCode = stdout, stderr, exitCode
	logData, readErr := os.ReadFile(logPath)
	if readErr != nil && !os.IsNotExist(readErr) {
		return fmt.Errorf("steps: reading stub gh log: %w", readErr)
	}
	coordWorld.recheckLog = string(logData)
	return nil
}

// writeClosureRecheckFixtures stages the stub gh binary and its fixtures
// (main SHA the stub should report, the extracted apply_closure_candidate
// harness) and returns the stub's bin directory, its call log path, the
// harness path, and a cleanup hook that removes the bin directory.
func writeClosureRecheckFixtures(root, dir, source string) (string, string, string, func(), error) {
	mainShaFile := filepath.Join(dir, "main_sha")
	if err := os.WriteFile(mainShaFile, []byte(coordWorld.recheckMainHead+"\n"), 0o600); err != nil {
		return "", "", "", nil, fmt.Errorf("steps: writing main SHA fixture: %w", err)
	}
	binDir, err := os.MkdirTemp("", "protobot-gherkin-closure-recheck-bin-")
	if err != nil {
		return "", "", "", nil, fmt.Errorf("steps: creating stub bin dir: %w", err)
	}
	cleanup := func() { _ = os.RemoveAll(binDir) }
	if err := writeClosureGhStub(binDir, mainShaFile); err != nil {
		cleanup()
		return "", "", "", nil, err
	}
	harnessPath, err := buildClosureRecheckHarness(root, dir, source)
	if err != nil {
		cleanup()
		return "", "", "", nil, err
	}
	return binDir, filepath.Join(binDir, "gh_calls.log"), harnessPath, cleanup, nil
}

// recheckLogLines returns the stub gh log's invocation lines (skipping
// recorded file contents).
func recheckLogInvocations() []string {
	var lines []string
	inFile := false
	for _, line := range strings.Split(coordWorld.recheckLog, "\n") {
		switch {
		case strings.HasPrefix(line, "--- file: "):
			inFile = true
			continue
		case line == "--- end file ---":
			inFile = false
			continue
		case !inFile && strings.TrimSpace(line) != "":
			lines = append(lines, line)
		}
	}
	return lines
}

// closureCommentBody returns the recorded body of the POST to the issue's
// comments endpoint, or "".
func closureCommentBody(issue int) string {
	commentCall := fmt.Sprintf("issues/%d/comments", issue)
	lines := strings.Split(coordWorld.recheckLog, "\n")
	for i, line := range lines {
		if !strings.Contains(line, "--method POST") || !strings.Contains(line, commentCall) {
			continue
		}
		var body strings.Builder
		for j := i + 1; j < len(lines); j++ {
			if strings.HasPrefix(lines[j], "--- file: ") {
				continue
			}
			if lines[j] == "--- end file ---" {
				break
			}
			body.WriteString(lines[j])
			body.WriteString("\n")
		}
		return body.String()
	}
	return ""
}

func theClosureCommentNamesTheSHA(sha string) error {
	if err := requireExitZero(); err != nil {
		return err
	}
	body := closureCommentBody(coordWorld.recheckIssue)
	if body == "" {
		return fmt.Errorf("expected a closure comment for issue %d, but the stub gh recorded no POST to its comments endpoint:\n%s", coordWorld.recheckIssue, coordWorld.recheckLog)
	}
	if !strings.Contains(body, sha) {
		return fmt.Errorf("expected the closure comment to name evaluated SHA %q, got:\n%s", sha, body)
	}
	return nil
}

func patchStateClosedPattern(issue int) *regexp.Regexp {
	return regexp.MustCompile(fmt.Sprintf(`--method PATCH [^\n]*issues/%d(\s|$)`, issue))
}

// requireExitZero fails the step when the closure harness exited non-zero,
// so a failed run cannot masquerade as a completed closure.
func requireExitZero() error {
	if coordWorld.exitCode != 0 {
		return fmt.Errorf("expected the closure harness to exit 0, but it exited %d:\n%s", coordWorld.exitCode, coordWorld.stderr)
	}
	return nil
}

func theIssueIsClosedAsCompleted() error {
	if err := requireExitZero(); err != nil {
		return err
	}
	pattern := patchStateClosedPattern(coordWorld.recheckIssue)
	for _, line := range recheckLogInvocations() {
		if pattern.MatchString(line) && strings.Contains(line, "state=closed") && strings.Contains(line, "state_reason=completed") {
			return nil
		}
	}
	return fmt.Errorf("expected a PATCH state=closed state_reason=completed for issue %d, stub gh log:\n%s", coordWorld.recheckIssue, coordWorld.recheckLog)
}

// requireRecheckRan proves the closure path reached the main-HEAD recheck
// before any negative assertion is accepted: the stub gh log must show the
// commits/main query, and the harness must have exited zero. A harness
// that aborts before the recheck cannot masquerade as a deferred closure.
func requireRecheckRan() error {
	if err := requireExitZero(); err != nil {
		return err
	}
	for _, line := range recheckLogInvocations() {
		if strings.Contains(line, "commits/main") {
			return nil
		}
	}
	return fmt.Errorf("expected the closure harness to query commits/main (the main-HEAD recheck), but the stub gh log shows:\n%s", coordWorld.recheckLog)
}

func noIssueWasClosed() error {
	if err := requireRecheckRan(); err != nil {
		return err
	}
	for _, line := range recheckLogInvocations() {
		if strings.Contains(line, "--method PATCH") && strings.Contains(line, "state=closed") {
			return fmt.Errorf("expected no issue to be closed, but the stub gh recorded: %s", line)
		}
	}
	return nil
}

func noClosureCommentWasPosted() error {
	if err := requireRecheckRan(); err != nil {
		return err
	}
	pattern := regexp.MustCompile(`--method POST [^\n]*issues/[0-9]+/comments`)
	for _, line := range recheckLogInvocations() {
		if pattern.MatchString(line) {
			return fmt.Errorf("expected no closure comment to be posted, but the stub gh recorded: %s", line)
		}
	}
	return nil
}
