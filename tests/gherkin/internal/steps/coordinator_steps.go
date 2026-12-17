// Steps in this file drive the coordinator's executable surfaces from
// crafted fixtures, following this package's documented convention of
// shelling out to the relevant module rather than importing it directly.
//
// The first set drives scripts/coordinator_admission.py and
// scripts/coordinator_mutations.py (the deterministic, network-free
// coordinator planning modules) from crafted fixture snapshots. They
// demonstrate the requirements under Architecture.md, "Scoped
// parallel admission and assignment lifetime" and "Completion and
// closure".
//
// The second set defines the coordinator security feature files
// (coordinator_untrusted_text_is_data.feature,
// coordinator_restricted_issue_writes.feature,
// coordinator_fails_closed_without_write_token.feature, and
// coordinator_credential_boundary.feature). Each of those scenarios
// exercises the real production code the coordinator harness
// (.fullsend/harness/protobot-coordinator.yaml) runs -- the trusted
// post-script's functions and scripts/check_harness_integrity.py -- rather
// than reimplementing the behavior under test, following the pattern
// steps.go already uses for the validator binary.
package steps

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"

	"github.com/cucumber/godog"
)

const postScriptRelPath = ".fullsend/scripts/post-protobot-coordinator.sh"

// coordinatorIssue is one managed (or status, or repair) issue staged into
// an admission snapshot fixture.
type coordinatorIssue struct {
	number       int
	labels       []string
	requirements []string
	dependencies []int
	repair       bool
	noBody       bool
}

// linkedActivity is one open pull request or live workflow run linked to an
// issue by its branch name, following the `agent/<issue>-...` convention
// `scripts/coordinator_mutations.py`'s `_branch_linked_issue` parses.
type linkedActivity struct {
	branch string
	isRun  bool
}

// coordinatorWorld holds state threaded between the steps of one
// coordinator scenario. Scenarios run sequentially, so a package-level
// instance reset per scenario is sufficient (mirrors world above).
type coordinatorWorld struct {
	statusIssue int
	issues      []coordinatorIssue
	evidence    map[string]any
	activity    []linkedActivity

	// Source-issue closure fixtures (issue #983, REQ-COORD-00024/00034).
	// sourceAsks is the combined source-ask inventory the preflight stages
	// as source-ask-inventory.json; sourceAsksStaged controls whether the
	// inventory file is written at all (false mirrors a run where the
	// merged-PR search failed and the inventory is absent).
	sourceAsks       []map[string]any
	sourceAsksStaged bool
	reviewComments   []map[string]any
	// Post-script recheck harness state (REQ-COORD-00023).
	recheckIssue     int
	recheckEvaluated string
	recheckMainHead  string
	recheckLog       string

	plan         map[string]any
	settleIssue  int
	settleFailed bool
	settleErr    string

	reviewerRouting    []map[string]any
	managedProposals   []map[string]any
	mutationPlanFailed bool
	mutationPlanErr    string

	adversarialText string
	targetRepo      string
	binDir          string
	recordedCalls   []string
	stdout          string
	stderr          string
	exitCode        int
}

var coordWorld coordinatorWorld

// resetCoordinatorWorld starts each scenario with an empty snapshot. The
// default status issue number (999999) never collides with a scenario's
// managed issue numbers unless a scenario explicitly overrides it.
func resetCoordinatorWorld(ctx context.Context, _ *godog.Scenario) (context.Context, error) {
	coordWorld = coordinatorWorld{statusIssue: 999999}
	return ctx, nil
}

// registerCoordinatorSteps adds the coordinator step definitions to the
// shared scenario context. Called from InitializeScenario.
func registerCoordinatorSteps(ctx *godog.ScenarioContext) {
	ctx.Before(resetCoordinatorWorld)

	ctx.Given(`^managed issue (\d+) requires "([^"]+)" and has no dependencies$`, managedIssueRequires)
	ctx.Given(`^managed issue (\d+) requires "([^"]+)" and depends on issue (\d+)$`, managedIssueRequiresAndDependsOn)
	ctx.Given(`^managed issue (\d+) requires "([^"]+)" and is labeled "([^"]+)"$`, managedIssueRequiresAndIsLabeled)
	ctx.Given(`^the repair issue (\d+) covers "([^"]+)"$`, theRepairIssueCovers)
	ctx.Given(`^the coordinator status issue (\d+) carries the "([^"]+)" label$`, theCoordinatorStatusIssueCarriesLabel)
	ctx.Given(`^the main evidence report is complete with "([^"]+)" failing$`, evidenceCompleteOneFailing)
	ctx.Given(`^the main evidence report is complete with "([^"]+)" and "([^"]+)" failing$`, evidenceCompleteTwoFailing)
	ctx.Given(`^no main evidence report has been collected$`, evidenceNotCollected)
	ctx.Given(`^the main evidence report is incomplete$`, evidenceIncomplete)
	ctx.Given(`^the main evidence report records a collection error$`, evidenceCollectionError)
	ctx.Given(`^issue (\d+) has an open pull request on branch "([^"]+)"$`, issueHasOpenPullRequest)
	ctx.Given(`^issue (\d+) has a live workflow run on branch "([^"]+)"$`, issueHasLiveWorkflowRun)
	ctx.Given(`^issue (\d+) has no linked pull requests or workflow runs$`, issueHasNoLinkedActivity)
	ctx.Given(`^issue (\d+) exists as an open issue$`, anExistingOpenIssue)
	ctx.Given(`^reviewer routing reports a review-intent-gap finding on pull request (\d+) opening a new issue summarizing "([^"]+)"$`, reviewerRoutingIntentGapOpensNewIssue)
	ctx.Given(`^reviewer routing reports a review-intent-gap finding on pull request (\d+) linking to issue (\d+) summarizing "([^"]+)"$`, reviewerRoutingIntentGapLinksToIssue)
	ctx.Given(`^reviewer routing reports a review-bad-plan finding for managed issue (\d+)$`, reviewerRoutingBadPlanForManagedIssue)
	ctx.Given(`^a relabel is proposed for issue (\d+) with rationale "([^"]+)"$`, aRelabelIsProposedForIssue)
	ctx.Given(`^a supersede proposal replaces issue (\d+) with issue (\d+) and rationale "([^"]+)"$`, aSupersedeProposalReplaces)

	ctx.When(`^the admission plan is computed$`, theAdmissionPlanIsComputed)
	ctx.When(`^settlement is checked for issue (\d+)$`, settlementIsCheckedForIssue)
	ctx.When(`^an update proposal is planned for issue (\d+)$`, anUpdateProposalIsPlannedForIssue)
	ctx.When(`^the mutation plan is computed$`, theMutationPlanIsComputed)

	ctx.Then(`^the plan admits issue (\d+)$`, thePlanAdmitsIssue)
	ctx.Then(`^the plan does not admit issue (\d+)$`, thePlanDoesNotAdmitIssue)
	ctx.Then(`^the plan marks issue (\d+) "needs-replan"$`, thePlanMarksIssueNeedsReplan)
	ctx.Then(`^the plan does not mark issue (\d+) "needs-replan"$`, thePlanDoesNotMarkIssueNeedsReplan)
	ctx.Then(`^the plan creates a repair issue covering "([^"]+)"$`, thePlanCreatesARepairIssueCovering)
	ctx.Then(`^the repair issue does not cover "([^"]+)"$`, theRepairIssueDoesNotCover)
	ctx.Then(`^the plan does not create a repair issue$`, thePlanDoesNotCreateARepairIssue)
	ctx.Then(`^the plan updates the repair issue to cover "([^"]+)"$`, thePlanUpdatesTheRepairIssueToCover)
	ctx.Then(`^the plan has no repair-fold closure candidates$`, thePlanHasNoRepairFoldClosureCandidates)
	ctx.Then(`^the plan does not update the repair issue$`, thePlanDoesNotUpdateTheRepairIssue)
	ctx.Then(`^the plan folds issue (\d+) into the repair issue$`, thePlanFoldsIssueIntoTheRepairIssue)
	ctx.Then(`^the plan does not fold issue (\d+) into the repair issue$`, thePlanDoesNotFoldIssueIntoTheRepairIssue)
	ctx.Then(`^the plan mentions issue (\d+) nowhere$`, thePlanMentionsIssueNowhere)
	ctx.Then(`^mutation planning fails with a precondition error mentioning "([^"]+)"$`, mutationPlanningFailsWithPreconditionErrorMentioning)
	ctx.Then(`^the plan opens a new issue whose body mentions "([^"]+)"$`, thePlanOpensANewIssueMentioning)
	ctx.Then(`^the plan adds a comment on issue (\d+) mentioning "([^"]+)"$`, thePlanAddsACommentOnIssueMentioning)
	ctx.Then(`^the needs-replan comment for issue (\d+) mentions "([^"]+)"$`, theNeedsReplanCommentForIssueMentions)
	ctx.Then(`^the plan supersedes issue (\d+) with replacement issue (\d+)$`, thePlanSupersedesIssueWithReplacement)
	ctx.Then(`^the plan defers closure of issue (\d+)$`, thePlanDefersClosureOfIssue)
	ctx.Then(`^settlement check passes$`, settlementCheckPasses)
	ctx.Then(`^settlement check fails$`, settlementCheckFails)

	ctx.Given(`^adversarial text containing a terminal escape sequence and a GitHub Actions workflow command$`, adversarialTextWithEscapeAndWorkflowCommand)
	ctx.When(`^the coordinator post-script logs that text as an error$`, theCoordinatorPostScriptLogsThatTextAsAnError)
	ctx.Then(`^the logged output contains no raw terminal escape sequence and no line starts with the injected workflow command$`, theLoggedOutputIsDefused)

	ctx.Given(`^the coordinator's restricted GitHub API helper$`, theRestrictedGitHubAPIHelper)
	ctx.When(`^it is asked to delete a label on a pull request$`, itIsAskedToDeleteALabelOnAPullRequest)
	ctx.Then(`^the call is refused and no pull request write occurs$`, theCallIsRefused)

	ctx.Given(`^a coordinator post-script run with no write-privileged GitHub token$`, aPostScriptRunWithNoWriteToken)
	ctx.When(`^the post-script runs$`, thePostScriptRuns)
	ctx.Then(`^it fails closed before applying any coordination mutation$`, itFailsClosedBeforeApplyingAnyMutation)

	ctx.Given(`^the coordinator harness and agent definition in this checkout$`, theCoordinatorHarnessAndAgentDefinition)
	ctx.When(`^harness integrity validates the coordinator's credential boundary$`, harnessIntegrityValidatesTheCredentialBoundary)
	ctx.Then(`^the check confirms the read-only runtime excludes bash and edit$`, theCheckConfirmsBashAndEditExcluded)

	ctx.Given(`^fixture coordinator agent definitions declaring bash and edit$`, fixtureCoordinatorAgentDefinitionsDeclaringBashAndEdit)
	ctx.When(`^harness integrity validates the credential boundary of the fixture definitions$`, harnessIntegrityValidatesFixtureCredentialBoundary)
	ctx.Then(`^the check rejects each definition and reports the mutation tool is not permitted$`, theCheckRejectsEachDefinitionWithMutationToolDiagnostic)

	ctx.Given(`^the coordinator caller workflow in this checkout$`, theCoordinatorCallerWorkflowInThisCheckout)
	ctx.When(`^the caller's concurrency configuration is checked against the real workflow files$`, theCallersConcurrencyConfigurationIsChecked)
	ctx.Then(`^the check confirms a fixed non-cancelling group with no per-job override that excludes other workflows$`, theCheckConfirmsFixedConcurrencySerialization)

	ctx.Given(`^the coordinator caller's status issue validation step in this checkout$`, theCoordinatorCallersStatusIssueValidationStepInThisCheckout)
	ctx.When(`^the step is run against a status issue from the current repository and the same issue number from another repository$`, theStepIsRunAgainstCurrentAndForeignRepositoryStatusIssues)
	ctx.Then(`^the step admits the current-repository issue into one matrix entry and rejects the issue from another repository with no matrix output$`, theStepAdmitsCurrentRepositoryAndRejectsForeignRepository)

	ctx.Given(`^the coordinator caller workflow and its matrix step in this checkout$`, theCoordinatorCallerWorkflowAndMatrixStepInThisCheckout)
	ctx.When(`^the step is run against a valid status issue with no manual dispatch inputs available$`, theStepIsRunWithNoManualDispatchInputs)
	ctx.Then(`^the check confirms exactly one fixed matrix entry naming the coordinator agent and retro role with no app token minted or emitted$`, theCheckConfirmsExactlyOneFixedMatrixEntryWithNoAppToken)

	registerSourceIssueSteps(ctx)
}

func splitList(raw string) []string {
	parts := strings.Split(raw, ",")
	out := make([]string, 0, len(parts))
	for _, part := range parts {
		trimmed := strings.TrimSpace(part)
		if trimmed != "" {
			out = append(out, trimmed)
		}
	}
	return out
}

func managedIssueRequires(number int, requirement string) error {
	coordWorld.issues = append(coordWorld.issues, coordinatorIssue{
		number:       number,
		labels:       []string{"queued"},
		requirements: []string{requirement},
	})
	return nil
}

func managedIssueRequiresAndDependsOn(number int, requirement string, dependsOn int) error {
	coordWorld.issues = append(coordWorld.issues, coordinatorIssue{
		number:       number,
		labels:       []string{"queued"},
		requirements: []string{requirement},
		dependencies: []int{dependsOn},
	})
	return nil
}

func managedIssueRequiresAndIsLabeled(number int, requirement, labelList string) error {
	coordWorld.issues = append(coordWorld.issues, coordinatorIssue{
		number:       number,
		labels:       splitList(labelList),
		requirements: []string{requirement},
	})
	return nil
}

func theRepairIssueCovers(number int, requirement string) error {
	coordWorld.issues = append(coordWorld.issues, coordinatorIssue{
		number:       number,
		labels:       []string{"queued", "repair-assignment"},
		requirements: []string{requirement},
		repair:       true,
	})
	return nil
}

func theCoordinatorStatusIssueCarriesLabel(number int, label string) error {
	coordWorld.statusIssue = number
	coordWorld.issues = append(coordWorld.issues, coordinatorIssue{
		number: number,
		labels: splitList(label),
		noBody: true,
	})
	return nil
}

func evidenceCompleteOneFailing(requirement string) error {
	coordWorld.evidence = map[string]any{
		"status": "complete",
		"requirements": []any{
			map[string]any{"requirement_id": requirement, "status": "failing"},
		},
	}
	return nil
}

func evidenceCompleteTwoFailing(first, second string) error {
	coordWorld.evidence = map[string]any{
		"status": "complete",
		"requirements": []any{
			map[string]any{"requirement_id": first, "status": "failing"},
			map[string]any{"requirement_id": second, "status": "failing"},
		},
	}
	return nil
}

func evidenceNotCollected() error {
	coordWorld.evidence = nil
	return nil
}

func evidenceIncomplete() error {
	coordWorld.evidence = map[string]any{"status": "incomplete"}
	return nil
}

func evidenceCollectionError() error {
	coordWorld.evidence = map[string]any{
		"status": "incomplete",
		"error":  "infrastructure error collecting the main evidence report",
	}
	return nil
}

func issueHasOpenPullRequest(number int, branch string) error {
	coordWorld.activity = append(coordWorld.activity, linkedActivity{branch: branch})
	return issueLinkedToBranch(number, branch)
}

func issueHasLiveWorkflowRun(number int, branch string) error {
	coordWorld.activity = append(coordWorld.activity, linkedActivity{branch: branch, isRun: true})
	return issueLinkedToBranch(number, branch)
}

// issueLinkedToBranch validates the fixture follows the `agent/<N>-...`
// linking convention `scripts/coordinator_mutations.py`'s
// `_branch_linked_issue` parses, so a typo in a scenario's branch name
// fails fast instead of silently producing an unlinked fixture.
func issueLinkedToBranch(number int, branch string) error {
	prefix := fmt.Sprintf("agent/%d-", number)
	if !strings.HasPrefix(branch, prefix) {
		return fmt.Errorf("branch %q does not link to issue %d (expected prefix %q)", branch, number, prefix)
	}
	return nil
}

func issueHasNoLinkedActivity(int) error {
	return nil
}

func issueBody(issue coordinatorIssue) string {
	if issue.noBody {
		return ""
	}
	deps := "none"
	if len(issue.dependencies) > 0 {
		refs := make([]string, len(issue.dependencies))
		for i, d := range issue.dependencies {
			refs[i] = "#" + strconv.Itoa(d)
		}
		deps = strings.Join(refs, ", ")
	}
	body := "Intent: fixture\nRequirements: " + strings.Join(issue.requirements, ", ") +
		"\nDependencies: " + deps
	if issue.repair {
		body += "\n\n_(protobot-coordinator admission)_\n"
	}
	return body
}

func writeJSONFile(path string, value any) error {
	data, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return fmt.Errorf("marshalling %s: %w", path, err)
	}
	return os.WriteFile(path, data, 0o600)
}

func serializeActivity(activities []linkedActivity) (pulls []map[string]any, runs []map[string]any) {
	pulls = make([]map[string]any, 0, len(activities))
	runs = make([]map[string]any, 0, len(activities))
	for i, activity := range activities {
		if activity.isRun {
			runs = append(runs, map[string]any{
				"id":          i + 1,
				"head_branch": activity.branch,
				"status":      "in_progress",
			})
			continue
		}
		pulls = append(pulls, map[string]any{
			"number": i + 1,
			"state":  "open",
			"head":   map[string]any{"ref": activity.branch},
		})
	}
	return pulls, runs
}

// writeSnapshot stages the coordinator world into the on-disk layout
// `scripts/coordinator_mutations.py`'s `load_snapshot` reads, matching
// `.fullsend/scripts/pre-protobot-coordinator.sh`'s staged snapshot files.
func writeSnapshot(dir string) error {
	openIssues := make([]map[string]any, 0, len(coordWorld.issues))
	for _, issue := range coordWorld.issues {
		openIssues = append(openIssues, map[string]any{
			"number":       issue.number,
			"title":        fmt.Sprintf("issue %d", issue.number),
			"state":        "open",
			"labels":       issue.labels,
			"pull_request": false,
			"body":         issueBody(issue),
		})
	}

	pulls, runs := serializeActivity(coordWorld.activity)

	if err := writeJSONFile(filepath.Join(dir, "snapshot.json"), map[string]any{
		"main_sha":            strings.Repeat("a", 40),
		"status_issue_number": coordWorld.statusIssue,
	}); err != nil {
		return err
	}
	if err := writeJSONFile(filepath.Join(dir, "open-issues.json"), openIssues); err != nil {
		return err
	}
	if err := writeJSONFile(filepath.Join(dir, "open-pull-requests.json"), pulls); err != nil {
		return err
	}
	if err := writeJSONFile(filepath.Join(dir, "live-runs.json"), runs); err != nil {
		return err
	}
	if coordWorld.evidence != nil {
		if err := writeJSONFile(filepath.Join(dir, "evidence-report.json"), coordWorld.evidence); err != nil {
			return err
		}
	}
	return writeSupplementalSnapshotFiles(dir)
}

// writeSupplementalSnapshotFiles stages the snapshot files the
// source-issue closure scenarios need beyond the pre-existing fixture
// set: the source-ask inventory (only when a scenario stages it) and
// staged review comments (only when a scenario registers them).
func writeSupplementalSnapshotFiles(dir string) error {
	if coordWorld.sourceAsksStaged {
		sourceAsks := coordWorld.sourceAsks
		if sourceAsks == nil {
			sourceAsks = []map[string]any{}
		}
		if err := writeJSONFile(filepath.Join(dir, "source-ask-inventory.json"), sourceAsks); err != nil {
			return err
		}
	}
	if coordWorld.reviewComments != nil {
		if err := writeJSONFile(filepath.Join(dir, "review-comments.json"), coordWorld.reviewComments); err != nil {
			return err
		}
	}
	return nil
}

func theAdmissionPlanIsComputed() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-admission-")
	if err != nil {
		return fmt.Errorf("creating snapshot dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()

	if err := writeSnapshot(dir); err != nil {
		return err
	}

	cmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_admission.py"),
		"plan",
		"--snapshot-dir", dir,
		"--status-issue", strconv.Itoa(coordWorld.statusIssue),
	)
	out, err := cmd.Output()
	if err != nil {
		return fmt.Errorf("running coordinator_admission.py plan: %w\n%s", err, exitStderr(err))
	}

	var plan map[string]any
	if err := json.Unmarshal(out, &plan); err != nil {
		return fmt.Errorf("parsing admission plan JSON: %w\n%s", err, out)
	}
	coordWorld.plan = plan
	return nil
}

func exitStderr(err error) string {
	if exitErr, ok := err.(*exec.ExitError); ok {
		return string(exitErr.Stderr)
	}
	return ""
}

func settlementIsCheckedForIssue(number int) error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-settled-")
	if err != nil {
		return fmt.Errorf("creating settlement fixture dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()

	pulls, runs := serializeActivity(coordWorld.activity)
	pullsFile := filepath.Join(dir, "pulls.json")
	runsFile := filepath.Join(dir, "runs.json")
	if err := writeJSONFile(pullsFile, pulls); err != nil {
		return err
	}
	if err := writeJSONFile(runsFile, runs); err != nil {
		return err
	}

	cmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_mutations.py"),
		"check-settled",
		"--issue", strconv.Itoa(number),
		"--pulls-file", pullsFile,
		"--runs-file", runsFile,
	)
	out, runErr := cmd.CombinedOutput()
	coordWorld.settleIssue = number
	if runErr == nil {
		coordWorld.settleFailed = false
		coordWorld.settleErr = ""
		return nil
	}
	if _, ok := runErr.(*exec.ExitError); ok {
		coordWorld.settleFailed = true
		coordWorld.settleErr = string(out)
		return nil
	}
	return fmt.Errorf("running coordinator_mutations.py check-settled: %w\n%s", runErr, out)
}

func mutations() []any {
	if coordWorld.plan == nil {
		return nil
	}
	ops, _ := coordWorld.plan["issue_mutations"].([]any)
	return ops
}

func closureCandidates() []any {
	if coordWorld.plan == nil {
		return nil
	}
	candidates, _ := coordWorld.plan["closure_candidates"].([]any)
	return candidates
}

func findAdmitOp(number int) map[string]any {
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op == nil {
			continue
		}
		if op["op"] == "admit_issue" && issueNumberMatches(op["issue"], number) {
			return op
		}
	}
	return nil
}

// readPostScript reads the coordinator's post-script from the repository.
func readPostScript() (string, error) {
	root, err := repoRoot()
	if err != nil {
		return "", err
	}
	source, err := os.ReadFile(filepath.Join(root, postScriptRelPath))
	if err != nil {
		return "", fmt.Errorf("steps: reading post-script: %w", err)
	}
	return string(source), nil
}

// extractBashFunction returns the literal source of one top-level bash
// function definition (`name() { ... }`) from the post-script, the same
// extraction scripts/test_post_protobot_coordinator.py uses to exercise
// gh_issue_api in isolation.
func extractBashFunction(source, name string) (string, error) {
	pattern := regexp.MustCompile(`(?s)` + regexp.QuoteMeta(name) + `\(\) \{.*?\n\}\n`)
	match := pattern.FindString(source)
	if match == "" {
		return "", fmt.Errorf("steps: could not find function %q in %s", name, postScriptRelPath)
	}
	return match, nil
}

// writeHarness writes an executable bash script combining the given
// snippets into a temporary file under the scenario's work directory and
// returns its path.
func writeHarness(dir, name, contents string) (string, error) {
	path := filepath.Join(dir, name)
	if err := os.WriteFile(path, []byte(contents), 0o755); err != nil { //nolint:gosec
		return "", fmt.Errorf("steps: writing harness %s: %w", name, err)
	}
	return path, nil
}

func runCommandWithEnv(dir string, env []string, name string, args ...string) (stdout, stderr string, exitCode int, err error) {
	cmd := exec.Command(name, args...)
	cmd.Dir = dir
	if env != nil {
		cmd.Env = env
	}
	var outBuf, errBuf bytes.Buffer
	cmd.Stdout = &outBuf
	cmd.Stderr = &errBuf
	runErr := cmd.Run()
	stdout, stderr = outBuf.String(), errBuf.String()
	if runErr == nil {
		return stdout, stderr, 0, nil
	}
	if exitErr, ok := runErr.(*exec.ExitError); ok {
		return stdout, stderr, exitErr.ExitCode(), nil
	}
	return stdout, stderr, -1, fmt.Errorf("steps: running %s: %w", name, runErr)
}

func runCommand(dir, name string, args ...string) (stdout, stderr string, exitCode int, err error) {
	return runCommandWithEnv(dir, nil, name, args...)
}

// runExtractedHarness writes an executable bash script combining extracted
// functions and test invocations into a temporary work directory, runs it,
// and records stdout, stderr, and exit code into coordWorld.
func runExtractedHarness(scriptName, scriptContents string, env []string, args ...string) error {
	dir, err := os.MkdirTemp("", "protobot-gherkin-coordinator-")
	if err != nil {
		return fmt.Errorf("steps: creating work dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	harness, err := writeHarness(dir, scriptName, scriptContents)
	if err != nil {
		return err
	}
	stdout, stderr, exitCode, err := runCommandWithEnv(dir, env, "bash", append([]string{harness}, args...)...)
	if err != nil {
		return err
	}
	coordWorld.stdout, coordWorld.stderr, coordWorld.exitCode = stdout, stderr, exitCode
	return nil
}

// runPythonCheck runs a Python snippet from the repository root and records
// stdout, stderr, and exit code into coordWorld.
func runPythonCheck(code string) error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	stdout, stderr, exitCode, err := runCommand(root, "python3", "-c", code)
	if err != nil {
		return err
	}
	coordWorld.stdout, coordWorld.stderr, coordWorld.exitCode = stdout, stderr, exitCode
	return nil
}

// --- REQ-COORD-00004: untrusted text is treated as data, not instructions --

func adversarialTextWithEscapeAndWorkflowCommand() error {
	coordWorld = coordinatorWorld{
		adversarialText: "\x1b[31mSimulated Error\x1b[0m\n::error::injected workflow command",
	}
	return nil
}

func theCoordinatorPostScriptLogsThatTextAsAnError() error {
	source, err := readPostScript()
	if err != nil {
		return err
	}
	sanitize, err := extractBashFunction(source, "sanitize_log_text")
	if err != nil {
		return err
	}
	logError, err := extractBashFunction(source, "log_error")
	if err != nil {
		return err
	}
	script := "#!/usr/bin/env bash\nset -euo pipefail\n" + sanitize + "\n" + logError + "\nlog_error \"$1\"\n"
	return runExtractedHarness("log_error_harness.sh", script, nil, coordWorld.adversarialText)
}

func theLoggedOutputIsDefused() error {
	if coordWorld.exitCode != 0 {
		return fmt.Errorf("log_error harness exited %d:\n%s", coordWorld.exitCode, coordWorld.stderr)
	}
	if strings.ContainsRune(coordWorld.stderr, '\x1b') {
		return fmt.Errorf("sanitized output still contains a raw terminal escape sequence: %q", coordWorld.stderr)
	}
	for _, line := range strings.Split(coordWorld.stderr, "\n") {
		if strings.HasPrefix(strings.TrimSpace(line), "::error::injected") {
			return fmt.Errorf("sanitized output still starts a line with the injected workflow command: %q", coordWorld.stderr)
		}
	}
	if !strings.Contains(coordWorld.stderr, "Simulated Error") {
		return fmt.Errorf("sanitized output lost the legitimate error text: %q", coordWorld.stderr)
	}
	return nil
}

// --- REQ-COORD-00027: writes restricted to issues, excluding pull requests -

func theRestrictedGitHubAPIHelper() error {
	coordWorld = coordinatorWorld{}
	return nil
}

func itIsAskedToDeleteALabelOnAPullRequest() error {
	source, err := readPostScript()
	if err != nil {
		return err
	}
	ghIssueAPI, err := extractBashFunction(source, "gh_issue_api")
	if err != nil {
		return err
	}
	binDir, err := os.MkdirTemp("", "protobot-gherkin-coordinator-bin-")
	if err != nil {
		return fmt.Errorf("steps: creating stub bin dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(binDir) }()
	if err := writeRecordingGhStub(binDir); err != nil {
		return err
	}
	script := "#!/usr/bin/env bash\nset -euo pipefail\n" +
		"log_error() { echo \"error: $*\" >&2; }\n" + ghIssueAPI + "\ngh_issue_api \"$@\"\n"
	env := isolatedGhEnv(binDir)
	if err := runExtractedHarness("gh_issue_api_harness.sh", script, env, "DELETE", "repos/octo/example/pulls/5/labels/queued"); err != nil {
		return err
	}
	coordWorld.recordedCalls = readRecordedCalls(binDir)
	return nil
}

func theCallIsRefused() error {
	if coordWorld.exitCode == 0 {
		return fmt.Errorf("expected the restricted API helper to refuse a pull request path, but it exited 0")
	}
	if !strings.Contains(coordWorld.stderr, "Refusing restricted GitHub API call outside the issues allowlist") {
		return fmt.Errorf("expected a refusal diagnostic, got: %s", coordWorld.stderr)
	}
	if !strings.Contains(coordWorld.stderr, "pulls/5") {
		return fmt.Errorf("expected the refusal diagnostic to name the rejected pull request path, got: %s", coordWorld.stderr)
	}
	if len(coordWorld.recordedCalls) > 0 {
		return fmt.Errorf("expected no GitHub API mutations or calls for refused pull request path, but stub gh recorded %d call(s): %s",
			len(coordWorld.recordedCalls), strings.Join(coordWorld.recordedCalls, "; "))
	}
	return nil
}

// --- REQ-COORD-00028: fail closed with no write-level authorization --------

// writeRecordingGhStub creates an executable gh stub script in binDir that
// records any invocations into gh_calls.log.
func writeRecordingGhStub(binDir string) error {
	logPath := filepath.Join(binDir, "gh_calls.log")
	stubScript := fmt.Sprintf("#!/usr/bin/env bash\nif [ $# -eq 0 ]; then\n  printf '<no args>\\n' >> %q\nelse\n  printf '%%s\\n' \"$*\" >> %q\nfi\nexit 0\n", logPath, logPath)
	if err := os.WriteFile(filepath.Join(binDir, "gh"), []byte(stubScript), 0o755); err != nil { //nolint:gosec
		return fmt.Errorf("steps: writing stub gh: %w", err)
	}
	return nil
}

// readRecordedCalls reads non-empty lines from gh_calls.log in binDir if present.
func readRecordedCalls(binDir string) []string {
	if binDir == "" {
		return nil
	}
	logFile := filepath.Join(binDir, "gh_calls.log")
	data, err := os.ReadFile(logFile)
	if err != nil || len(bytes.TrimSpace(data)) == 0 {
		return nil
	}
	var calls []string
	for _, line := range strings.Split(strings.TrimSpace(string(data)), "\n") {
		line = strings.TrimSpace(line)
		if line != "" {
			calls = append(calls, line)
		}
	}
	return calls
}

func aPostScriptRunWithNoWriteToken() error {
	dir, err := os.MkdirTemp("", "protobot-gherkin-coordinator-repo-")
	if err != nil {
		return fmt.Errorf("steps: creating target repo dir: %w", err)
	}
	_, stderr, exitCode, err := runCommand(dir, "git", "init", "-q", ".")
	if err != nil {
		_ = os.RemoveAll(dir)
		return fmt.Errorf("steps: initializing target repo: %w", err)
	}
	if exitCode != 0 {
		_ = os.RemoveAll(dir)
		return fmt.Errorf("steps: git init failed with exit code %d: %s", exitCode, strings.TrimSpace(stderr))
	}
	binDir, err := os.MkdirTemp("", "protobot-gherkin-coordinator-bin-")
	if err != nil {
		_ = os.RemoveAll(dir)
		return fmt.Errorf("steps: creating stub bin dir: %w", err)
	}
	if err := writeRecordingGhStub(binDir); err != nil {
		_ = os.RemoveAll(binDir)
		_ = os.RemoveAll(dir)
		return err
	}
	coordWorld = coordinatorWorld{targetRepo: dir, binDir: binDir}
	return nil
}

// isolatedGhEnv returns the current process environment with ambient GitHub
// tokens removed and binDir (if non-empty) prepended to PATH so the recording
// gh stub interceptor is used.
func isolatedGhEnv(binDir string) []string {
	drop := map[string]bool{
		"GH_TOKEN":     true,
		"GITHUB_TOKEN": true,
		"PATH":         true,
	}
	env := make([]string, 0, len(os.Environ())+1)
	for _, kv := range os.Environ() {
		name := strings.SplitN(kv, "=", 2)[0]
		if !drop[name] {
			env = append(env, kv)
		}
	}
	pathVal := os.Getenv("PATH")
	if binDir != "" {
		pathVal = binDir + string(os.PathListSeparator) + pathVal
	}
	env = append(env, "PATH="+pathVal)
	return env
}

// noWriteTokenEnv returns the current process environment with every
// GitHub write-token and output-location variable removed, prepending
// binDir (if set) to PATH so the recording stub gh interceptor is used,
// so the post-script cannot pick up ambient credentials or a stray
// proposal location from this test process's own environment.
func noWriteTokenEnv(targetRepo, binDir string) []string {
	drop := map[string]bool{
		"GH_TOKEN":                         true,
		"GITHUB_TOKEN":                     true,
		"FULLSEND_OUTPUT_DIR":              true,
		"FULLSEND_VALIDATED_ITERATION_DIR": true,
		"REPO_DIR":                         true,
		"GITHUB_REPOSITORY":                true,
		"PATH":                             true,
	}
	env := make([]string, 0, len(os.Environ())+3)
	for _, kv := range os.Environ() {
		name := strings.SplitN(kv, "=", 2)[0]
		if !drop[name] {
			env = append(env, kv)
		}
	}
	pathVal := os.Getenv("PATH")
	if binDir != "" {
		pathVal = binDir + string(os.PathListSeparator) + pathVal
	}
	env = append(env, "REPO_DIR="+targetRepo, "GITHUB_REPOSITORY=octo/example", "PATH="+pathVal)
	return env
}

func thePostScriptRuns() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	defer func() {
		if coordWorld.binDir != "" {
			_ = os.RemoveAll(coordWorld.binDir)
		}
		if coordWorld.targetRepo != "" {
			_ = os.RemoveAll(coordWorld.targetRepo)
		}
	}()
	stdout, stderr, exitCode, err := runCommandWithEnv(root, noWriteTokenEnv(coordWorld.targetRepo, coordWorld.binDir), "bash", filepath.Join(root, postScriptRelPath))
	coordWorld.recordedCalls = readRecordedCalls(coordWorld.binDir)
	coordWorld.stdout, coordWorld.stderr, coordWorld.exitCode = stdout, stderr, exitCode
	if err != nil {
		return fmt.Errorf("steps: running post-script: %w", err)
	}
	return nil
}

func itFailsClosedBeforeApplyingAnyMutation() error {
	if coordWorld.exitCode == 0 {
		return fmt.Errorf("expected the post-script to fail closed without a write token, but it exited 0")
	}
	if !strings.Contains(coordWorld.stderr, "No write-privileged GitHub token available") {
		return fmt.Errorf("expected a fail-closed diagnostic naming the missing token, got: %s", coordWorld.stderr)
	}
	if len(coordWorld.recordedCalls) > 0 {
		return fmt.Errorf("expected no GitHub API mutations or calls before failing closed, but stub gh recorded %d call(s): %s",
			len(coordWorld.recordedCalls), strings.Join(coordWorld.recordedCalls, "; "))
	}
	return nil
}

// --- REQ-COORD-00008: credentials kept out of the coordinator's sandbox ----

func theCoordinatorHarnessAndAgentDefinition() error {
	coordWorld = coordinatorWorld{}
	return nil
}

// credentialBoundaryCheck re-runs the same checker functions
// scripts/check_harness_integrity.py's CLI entry point runs, scoped to the
// coordinator's harness and agent definition files alone.
const credentialBoundaryCheck = `
import sys
sys.path.insert(0, "scripts")
import check_harness_integrity as c
harness = c.REPO_ROOT / c.HARNESS_DIRECTORY / "protobot-coordinator.yaml"
agent = c.REPO_ROOT / c.AGENT_DIRECTORY / "protobot-coordinator.md"
diagnostics = c.check_harness_file(harness) + c.check_agent_files([agent])
if diagnostics:
    print("\n".join(diagnostics))
    sys.exit(1)
print("coordinator credential boundary checks passed")
`

func harnessIntegrityValidatesTheCredentialBoundary() error {
	return runPythonCheck(credentialBoundaryCheck)
}

func theCheckConfirmsBashAndEditExcluded() error {
	if coordWorld.exitCode != 0 {
		return fmt.Errorf("harness integrity rejected the coordinator's credential boundary:\n%s%s", coordWorld.stdout, coordWorld.stderr)
	}
	if !strings.Contains(coordWorld.stdout, "coordinator credential boundary checks passed") {
		return fmt.Errorf("expected a confirmation of the credential boundary, got: %s", coordWorld.stdout)
	}
	return nil
}

// --- REQ-COORD-00026: fixed, non-cancelling concurrency serialization ------

// fixedConcurrencySerializationCheck parses the real caller and workflow
// files directly (no reimplementation of their parsing logic beyond PyYAML)
// and confirms the workflow-level concurrency group is the fixed,
// non-cancelling "protobot-coordinator" literal (with non-eligible runs
// isolated via the per-run "protobot-coordinator-ignored-{run_id}" fallback),
// that no job overrides it, that it never names the reusable workflow's
// own "fullsend-harness" group, and that no other workflow in
// .github/workflows/ references the coordinator's group.
const fixedConcurrencySerializationCheck = `
from pathlib import Path
import re
import sys
import yaml

with open(".github/workflows/protobot-coordinator.yaml", encoding="utf-8") as f:
    caller = yaml.safe_load(f)


def squash(text):
    return re.sub(r"\s+", " ", text).strip()


errors = []
concurrency = caller.get("concurrency", {})
if concurrency.get("cancel-in-progress", False) is not False:
    errors.append("cancel-in-progress is not disabled")
group = squash(concurrency.get("group", ""))
condition = squash(caller.get("jobs", {}).get("prepare", {}).get("if", "")).strip("${} ")
expected_group = (
    "${{ (%s && 'protobot-coordinator') ||"
    " format('protobot-coordinator-ignored-{0}', github.run_id) }}" % condition
)
if group != expected_group:
    errors.append(
        "concurrency group does not match expected fixed serialization expression: got %r"
        % group
    )
if "fullsend-harness" in group:
    errors.append("concurrency group names the reusable workflow's own harness group")

for job_name, job_def in caller.get("jobs", {}).items():
    if isinstance(job_def, dict) and "concurrency" in job_def:
        errors.append(
            "job %s overrides the fixed workflow-level concurrency group" % job_name
        )

workflow_dir = Path(".github/workflows")
caller_path = workflow_dir / "protobot-coordinator.yaml"
for wf_file in sorted(workflow_dir.glob("*.y*ml")):
    if wf_file == caller_path:
        continue
    content = wf_file.read_text(encoding="utf-8")
    if "protobot-coordinator" in content:
        errors.append(
            "workflow %s references the coordinator's concurrency group" % wf_file.name
        )

if errors:
    print("\n".join(errors))
    sys.exit(1)
print("fixed non-cancelling concurrency serialization checks passed")
`

func theCoordinatorCallerWorkflowInThisCheckout() error {
	coordWorld = coordinatorWorld{}
	return nil
}

func theCallersConcurrencyConfigurationIsChecked() error {
	return runPythonCheck(fixedConcurrencySerializationCheck)
}

func confirmPythonCheckPassed(checkName, successMarker string) error {
	if coordWorld.exitCode != 0 {
		return fmt.Errorf("%s failed:\n%s%s", checkName, coordWorld.stdout, coordWorld.stderr)
	}
	if !strings.Contains(coordWorld.stdout, successMarker) {
		return fmt.Errorf("expected a confirmation of %s, got: %s", checkName, coordWorld.stdout)
	}
	return nil
}

func theCheckConfirmsFixedConcurrencySerialization() error {
	return confirmPythonCheckPassed("concurrency serialization check", "fixed non-cancelling concurrency serialization checks passed")
}

// --- REQ-COORD-00030/00035: matrix step harness shared preamble ------------

// matrixStepHarnessPreamble is shared Python setup that extracts the real
// "matrix" step's run script from the caller workflow and runs it,
// unmodified, against a fake gh CLI -- the same approach
// scripts/test_coordinator_caller_workflow.py's PrepareStepTest uses --
// rather than reimplementing the step's validation logic.
const matrixStepHarnessPreamble = `
import json
import sys
import tempfile
from pathlib import Path
import subprocess
import yaml

sys.path.insert(0, "scripts")
import fake_gh
import host_tool

CALLER_PATH = Path(".github/workflows/protobot-coordinator.yaml")
with CALLER_PATH.open(encoding="utf-8") as f:
    caller = yaml.safe_load(f)

PREPARE_STEPS = {
    s["id"]: s
    for s in caller.get("jobs", {}).get("prepare", {}).get("steps", [])
    if s.get("id")
}
MATRIX_SCRIPT = PREPARE_STEPS["matrix"]["run"]

BASH = host_tool.require_host_binary("bash")
JQ = host_tool.require_host_binary("jq")
CAT = host_tool.require_host_binary("cat")

REPO = "octo/example"
API_URL = "https://api.github.com"


def run_matrix_step(status_issue, issue):
    """Run the real caller workflow's matrix step against a fake gh CLI.

    Returns (exit_code, github_output_text, diagnostics_text).
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fixtures = tmp_path / "fixtures"
        fixtures.mkdir()
        fake_gh.write(bin_dir)
        (bin_dir / "bash").symlink_to(BASH)
        (bin_dir / "jq").symlink_to(JQ)
        (bin_dir / "cat").symlink_to(CAT)
        (fixtures / ("issue_%s.json" % status_issue)).write_text(
            json.dumps(issue or {}), encoding="utf-8"
        )
        output = tmp_path / "github_output"
        output.touch()
        env = {
            "PATH": str(bin_dir),
            "GH_TOKEN": "unused",
            "STATUS_ISSUE": status_issue,
            "REPO": REPO,
            "API_URL": API_URL,
            # The matrix step requires the real event name since the
            # schedule-trigger change (issue #1274). The fixtures
            # exercise the workflow_dispatch path.
            "EVENT_NAME": "workflow_dispatch",
            "GITHUB_OUTPUT": str(output),
            "FAKE_GH_DIR": str(fixtures),
        }
        result = subprocess.run(
            [BASH, "-c", MATRIX_SCRIPT],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        diag = (result.stdout + "\n" + result.stderr).strip()
        return result.returncode, output.read_text(encoding="utf-8"), diag


def own_issue(number="705"):
    return {
        "number": int(number),
        "state": "open",
        "html_url": "https://github.com/%s/issues/%s" % (REPO, number),
        "repository_url": "%s/repos/%s" % (API_URL, REPO),
    }


errors = []
`

// statusIssueRepositoryVariableCheck demonstrates REQ-COORD-00030: the real
// matrix step accepts a status issue belonging to the current repository,
// rejects the same issue number scoped to a different repository (the
// exclusion clause's negative assertion), and the caller wires the issue
// number from a repository variable rather than mint settings.
const statusIssueRepositoryVariableCheck = matrixStepHarnessPreamble + `
code, out, _ = run_matrix_step("705", own_issue())
if code != 0:
    errors.append(
        "expected acceptance for a same-repository status issue, got exit %d" % code
    )
elif "matrix=" not in out:
    errors.append("expected a matrix output for a same-repository status issue")

foreign_issue = own_issue()
foreign_issue["repository_url"] = "%s/repos/other/repo" % API_URL
code, out, diag = run_matrix_step("705", foreign_issue)
if code == 0:
    errors.append(
        "expected rejection for a status issue belonging to another repository,"
        " but the step succeeded"
    )
if out.strip():
    errors.append(
        "expected no matrix output for a foreign-repository status issue, got: %r" % out
    )
if "does not belong to" not in diag:
    errors.append("expected a diagnostic naming the repository mismatch, got: %r" % diag)

matrix_env = PREPARE_STEPS.get("matrix", {}).get("env", {})
if matrix_env.get("STATUS_ISSUE") != "${{ vars.FULLSEND_COORDINATOR_STATUS_ISSUE }}":
    errors.append(
        "matrix step env STATUS_ISSUE is not wired from"
        " ${{ vars.FULLSEND_COORDINATOR_STATUS_ISSUE }}: got %r"
        % matrix_env.get("STATUS_ISSUE")
    )
for key, val in matrix_env.items():
    if "mint" in str(val).lower():
        errors.append("matrix step env %s references mint settings: %r" % (key, val))
if "mint" in MATRIX_SCRIPT.lower():
    errors.append("matrix step script references mint settings")

if errors:
    print("\n".join(errors))
    sys.exit(1)
print("status issue repository-variable and same-repository validation checks passed")
`

func theCoordinatorCallersStatusIssueValidationStepInThisCheckout() error {
	coordWorld = coordinatorWorld{}
	return nil
}

func theStepIsRunAgainstCurrentAndForeignRepositoryStatusIssues() error {
	return runPythonCheck(statusIssueRepositoryVariableCheck)
}

func theStepAdmitsCurrentRepositoryAndRejectsForeignRepository() error {
	return confirmPythonCheckPassed("status issue repository-variable check", "status issue repository-variable and same-repository validation checks passed")
}

// --- REQ-COORD-00035: exactly one fixed matrix entry, no App token ---------

// fixedSingleMatrixEntryCheck demonstrates REQ-COORD-00035: the caller's
// workflow_dispatch trigger declares no inputs a manual or recovery run
// could use to supply arbitrary matrix entries or roles, the caller's text
// carries no App-token minting marker, and running the real matrix step
// against a valid status issue produces exactly one fixed entry naming the
// coordinator agent and retro role, with no token in the output.
const fixedSingleMatrixEntryCheck = matrixStepHarnessPreamble + `
# PyYAML (YAML 1.1) reads the bare key "on" as the boolean True, matching
# scripts/test_coordinator_caller_workflow.py's triggers() helper.
triggers = caller.get("on", caller.get(True))
dispatch = triggers["workflow_dispatch"] or {}
if dispatch.get("inputs"):
    errors.append(
        "workflow_dispatch declares inputs a manual/recovery run could use to"
        " supply matrix entries or roles"
    )

caller_text = CALLER_PATH.read_text(encoding="utf-8")
for needle in (
    "mint-token",
    "mint_token",
    "create-github-app-token",
    "create_github_app_token",
    "app-token",
    "app_token",
    "push_token",
    "push-token",
    "secrets.github_token",
):
    if needle in caller_text.lower():
        errors.append("caller workflow text contains forbidden token marker: %s" % needle)

if "upload-artifact" in caller_text or "download-artifact" in caller_text:
    errors.append("caller workflow references artifact upload or download actions")

prepare_job = caller.get("jobs", {}).get("prepare", {})
prepare_outputs = prepare_job.get("outputs", {})
if set(prepare_outputs.keys()) != {"matrix"}:
    errors.append(
        "prepare job outputs are not exactly {'matrix'}: got %r"
        % sorted(prepare_outputs.keys())
    )
if prepare_outputs.get("matrix") != "${{ steps.matrix.outputs.matrix }}":
    errors.append(
        "prepare job matrix output is not '${{ steps.matrix.outputs.matrix }}': got %r"
        % prepare_outputs.get("matrix")
    )

coordinator_job = caller.get("jobs", {}).get("coordinator", {})
if "outputs" in coordinator_job:
    errors.append(
        "jobs.coordinator declares outputs: %r" % coordinator_job["outputs"]
    )
coord_with = coordinator_job.get("with", {})
if coord_with.get("matrix") != "${{ needs.prepare.outputs.matrix }}":
    errors.append(
        "jobs.coordinator with.matrix is not '${{ needs.prepare.outputs.matrix }}': got %r"
        % coord_with.get("matrix")
    )

permitted_step_env = {
    "authorize": {"GH_TOKEN", "REPO", "ACTOR", "EVENT_NAME"},
    "matrix": {"GH_TOKEN", "STATUS_ISSUE", "REPO", "API_URL", "EVENT_NAME"},
}
for step in prepare_job.get("steps", []):
    step_id = step.get("id")
    if not step_id:
        continue
    expected_keys = permitted_step_env.get(step_id)
    if expected_keys is not None:
        step_env_keys = set(step.get("env", {}).keys())
        extra = step_env_keys - expected_keys
        if extra:
            errors.append(
                "step %s has unpermitted env keys: %r" % (step_id, sorted(extra))
            )
    gh_token = step.get("env", {}).get("GH_TOKEN")
    if gh_token and gh_token != "${{ github.token }}":
        errors.append(
            "step %s GH_TOKEN is not ${{ github.token }}: got %r" % (step_id, gh_token)
        )
    event_name = step.get("env", {}).get("EVENT_NAME")
    if event_name and event_name != "${{ github.event_name }}":
        errors.append(
            "step %s EVENT_NAME is not ${{ github.event_name }}: got %r"
            % (step_id, event_name)
        )

code, out, _ = run_matrix_step("705", own_issue())
if code != 0:
    errors.append(
        "expected the matrix step to succeed for a valid status issue, got exit %d" % code
    )
line = next((ln for ln in out.splitlines() if ln.startswith("matrix=")), None)
if line is None:
    errors.append("expected a matrix= output line")
else:
    matrix = json.loads(line[len("matrix="):])
    entries = matrix.get("include", [])
    if len(entries) != 1:
        errors.append("expected exactly one fixed matrix entry, got %d" % len(entries))
    else:
        entry = entries[0]
        if entry.get("agent") != "protobot-coordinator" or entry.get("role") != "retro":
            errors.append("expected the fixed agent/role pair, got: %r" % entry)
    if "token" in line.lower():
        errors.append("matrix output line mentions a token")

if errors:
    print("\n".join(errors))
    sys.exit(1)
print("fixed single matrix entry and no-token checks passed")
`

func theCoordinatorCallerWorkflowAndMatrixStepInThisCheckout() error {
	coordWorld = coordinatorWorld{}
	return nil
}

func theStepIsRunWithNoManualDispatchInputs() error {
	return runPythonCheck(fixedSingleMatrixEntryCheck)
}

func theCheckConfirmsExactlyOneFixedMatrixEntryWithNoAppToken() error {
	return confirmPythonCheckPassed("fixed single matrix entry check", "fixed single matrix entry and no-token checks passed")
}

func findRelabelOp(number int, label string) map[string]any {
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op == nil {
			continue
		}
		if op["op"] == "relabel_issue" && issueNumberMatches(op["issue"], number) &&
			op["set_coordination_label"] == label {
			return op
		}
	}
	return nil
}

func findCreateRepairOp() map[string]any {
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op != nil && op["op"] == "create_issue" {
			return op
		}
	}
	return nil
}

func findUpdateRepairOp() map[string]any {
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op != nil && op["op"] == "update_issue" {
			return op
		}
	}
	return nil
}

func findFoldCandidate(number int) map[string]any {
	for _, raw := range closureCandidates() {
		candidate, _ := raw.(map[string]any)
		if candidate == nil {
			continue
		}
		if candidate["reason"] == "repair-fold" && issueNumberMatches(candidate["issue"], number) {
			return candidate
		}
	}
	return nil
}

func issueNumberMatches(value any, number int) bool {
	f, ok := value.(float64)
	return ok && int(f) == number
}

func planMentionsIssue(number int) bool {
	needle := "#" + strconv.Itoa(number)
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op != nil && issueNumberMatches(op["issue"], number) {
			return true
		}
	}
	for _, raw := range closureCandidates() {
		candidate, _ := raw.(map[string]any)
		if candidate != nil && issueNumberMatches(candidate["issue"], number) {
			return true
		}
	}
	notes, _ := coordWorld.plan["notes"].([]any)
	for _, raw := range notes {
		note, _ := raw.(string)
		if strings.Contains(note, needle) {
			return true
		}
	}
	return false
}

func thePlanAdmitsIssue(number int) error {
	if findAdmitOp(number) == nil {
		return fmt.Errorf("expected plan to admit issue %d, but it did not: %v", number, coordWorld.plan)
	}
	return nil
}

func thePlanDoesNotAdmitIssue(number int) error {
	if op := findAdmitOp(number); op != nil {
		return fmt.Errorf("expected plan not to admit issue %d, but it did", number)
	}
	return nil
}

func thePlanMarksIssueNeedsReplan(number int) error {
	if findRelabelOp(number, "needs-replan") == nil {
		if coordWorld.mutationPlanErr != "" {
			return fmt.Errorf("expected plan to mark issue %d needs-replan, but planning failed: %s", number, coordWorld.mutationPlanErr)
		}
		return fmt.Errorf("expected plan to mark issue %d needs-replan, but it did not: %v", number, coordWorld.plan)
	}
	return nil
}

func thePlanDoesNotMarkIssueNeedsReplan(number int) error {
	if findRelabelOp(number, "needs-replan") != nil {
		return fmt.Errorf("expected plan not to mark issue %d needs-replan, but it did", number)
	}
	return nil
}

func thePlanCreatesARepairIssueCovering(requirement string) error {
	op := findCreateRepairOp()
	if op == nil {
		return fmt.Errorf("expected plan to create a repair issue, but it did not: %v", coordWorld.plan)
	}
	body, _ := op["body"].(string)
	if !strings.Contains(body, requirement) {
		return fmt.Errorf("expected repair issue to cover %q, got body: %s", requirement, body)
	}
	return nil
}

func theRepairIssueDoesNotCover(requirement string) error {
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op == nil {
			continue
		}
		if op["op"] == "create_issue" || op["op"] == "update_issue" {
			body, _ := op["body"].(string)
			if strings.Contains(body, requirement) {
				return fmt.Errorf("expected repair issue body not to contain %q, but got: %s", requirement, body)
			}
		}
	}
	return nil
}

func thePlanUpdatesTheRepairIssueToCover(requirement string) error {
	op := findUpdateRepairOp()
	if op == nil {
		return fmt.Errorf("expected plan to update the repair issue, but found no update_issue op: %v", coordWorld.plan)
	}
	body, _ := op["body"].(string)
	if !strings.Contains(body, requirement) {
		return fmt.Errorf("expected updated repair issue to cover %q, got body: %s", requirement, body)
	}
	return nil
}

func thePlanHasNoRepairFoldClosureCandidates() error {
	for _, raw := range closureCandidates() {
		candidate, _ := raw.(map[string]any)
		if candidate != nil && candidate["reason"] == "repair-fold" {
			return fmt.Errorf("expected no repair-fold closure candidates, but found: %v", candidate)
		}
	}
	return nil
}

func thePlanDoesNotUpdateTheRepairIssue() error {
	if op := findUpdateRepairOp(); op != nil {
		return fmt.Errorf("expected plan not to update the repair issue, but found: %v", op)
	}
	return nil
}

func thePlanDoesNotCreateARepairIssue() error {
	if op := findCreateRepairOp(); op != nil {
		return fmt.Errorf("expected plan not to create a repair issue, but it did: %v", op)
	}
	return nil
}

func thePlanFoldsIssueIntoTheRepairIssue(number int) error {
	if findFoldCandidate(number) == nil {
		return fmt.Errorf("expected plan to fold issue %d into the repair issue, but it did not: %v", number, coordWorld.plan)
	}
	return nil
}

func thePlanDoesNotFoldIssueIntoTheRepairIssue(number int) error {
	if candidate := findFoldCandidate(number); candidate != nil {
		return fmt.Errorf("expected plan not to fold issue %d into the repair issue, but it did", number)
	}
	return nil
}

func thePlanMentionsIssueNowhere(number int) error {
	if planMentionsIssue(number) {
		return fmt.Errorf("expected plan not to mention issue %d anywhere, but it did: %v", number, coordWorld.plan)
	}
	return nil
}

func runCoordinatorMutationPlan(proposal map[string]any) error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-mutation-plan-")
	if err != nil {
		return fmt.Errorf("creating mutation plan dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()

	if err := writeSnapshot(dir); err != nil {
		return err
	}

	proposalFile := filepath.Join(dir, "proposal.json")
	if err := writeJSONFile(proposalFile, proposal); err != nil {
		return err
	}

	cmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_mutations.py"),
		"plan",
		"--proposal", proposalFile,
		"--snapshot-dir", dir,
		"--status-issue", strconv.Itoa(coordWorld.statusIssue),
	)
	out, runErr := cmd.Output()
	if runErr == nil {
		var plan map[string]any
		if err := json.Unmarshal(out, &plan); err != nil {
			return fmt.Errorf("parsing mutation plan JSON: %w\n%s", err, out)
		}
		coordWorld.plan = plan
		coordWorld.mutationPlanFailed = false
		coordWorld.mutationPlanErr = ""
		return nil
	}
	if exitErr, ok := runErr.(*exec.ExitError); ok {
		coordWorld.plan = nil
		coordWorld.mutationPlanFailed = true
		coordWorld.mutationPlanErr = string(exitErr.Stderr)
		return nil
	}
	return fmt.Errorf("running coordinator_mutations.py plan: %w\n%s", runErr, exitStderr(runErr))
}

func anUpdateProposalIsPlannedForIssue(number int) error {
	proposal := map[string]any{
		"schema_version":     1,
		"evaluated_main_sha": strings.Repeat("a", 40),
		"partial":            false,
		"partial_reason":     nil,
		"reviewer_routing":   []any{},
		"gap_accounting":     []any{},
		"unresolved_items":   []any{},
		"managed_issue_proposals": []any{
			map[string]any{
				"action":             "update",
				"issue":              number,
				"intent":             "update scope",
				"requirements":       []string{"REQ-FRZ-00003"},
				"dependencies":       []int{},
				"coordination_label": "queued",
				"evidence_links":     []string{},
				"rationale":          "updating scope for active issue",
			},
		},
	}
	return runCoordinatorMutationPlan(proposal)
}

func mutationPlanningFailsWithPreconditionErrorMentioning(text string) error {
	if !coordWorld.mutationPlanFailed {
		return fmt.Errorf("expected mutation planning to fail with precondition error, but it succeeded")
	}
	if !strings.Contains(coordWorld.mutationPlanErr, text) {
		return fmt.Errorf("expected mutation planning error output to contain %q, got: %q", text, coordWorld.mutationPlanErr)
	}
	return nil
}

// --- REQ-COORD-00017, REQ-COORD-00019, REQ-COORD-00020: reviewer routing, --
// --- supersession, and requirement retirement --------------------------
//
// These steps build a full coordinator_mutations.py plan proposal from
// accumulated reviewer_routing and managed_issue_proposals entries, mirroring
// anUpdateProposalIsPlannedForIssue but using the same storage pattern
// (coordWorld.plan) as theAdmissionPlanIsComputed so Then steps can inspect
// issue_mutations, closure_candidates, and deferred entries.

// toAnySlice returns a non-nil []any so an empty *maps* still marshals to a
// JSON array (`[]`), not `null` -- scripts/validate_coordinator_proposal.py
// requires reviewer_routing and managed_issue_proposals to be arrays.
func toAnySlice(maps []map[string]any) []any {
	out := make([]any, 0, len(maps))
	for _, m := range maps {
		out = append(out, m)
	}
	return out
}

func anExistingOpenIssue(number int) error {
	coordWorld.issues = append(coordWorld.issues, coordinatorIssue{
		number: number,
		labels: []string{"queued"},
		noBody: true,
	})
	return nil
}

func reviewerRoutingIntentGapOpensNewIssue(pullRequest int, summary string) error {
	coordWorld.reviewerRouting = append(coordWorld.reviewerRouting, map[string]any{
		"token":               "review-intent-gap",
		"pull_request":        pullRequest,
		"review_comment_url":  fmt.Sprintf("https://example.com/pull/%d#discussion_r1", pullRequest),
		"source_issue_action": "open",
		"linked_source_issue": nil,
		"summary":             summary,
	})
	return nil
}

func reviewerRoutingIntentGapLinksToIssue(pullRequest, linkedIssue int, summary string) error {
	coordWorld.reviewerRouting = append(coordWorld.reviewerRouting, map[string]any{
		"token":               "review-intent-gap",
		"pull_request":        pullRequest,
		"review_comment_url":  fmt.Sprintf("https://example.com/pull/%d#discussion_r2", pullRequest),
		"source_issue_action": "link",
		"linked_source_issue": linkedIssue,
		"summary":             summary,
	})
	return nil
}

func reviewerRoutingBadPlanForManagedIssue(managedIssue int) error {
	coordWorld.reviewerRouting = append(coordWorld.reviewerRouting, map[string]any{
		"token":              "review-bad-plan",
		"pull_request":       1,
		"review_comment_url": "https://example.com/pull/1#discussion_r3",
		"managed_issue":      managedIssue,
		"replan_summary":     "the plan does not match the specification scope",
	})
	return nil
}

func aRelabelIsProposedForIssue(number int, rationale string) error {
	coordWorld.managedProposals = append(coordWorld.managedProposals, map[string]any{
		"action":             "relabel",
		"issue":              number,
		"coordination_label": "needs-replan",
		"rationale":          rationale,
	})
	return nil
}

func aSupersedeProposalReplaces(number, replacement int, rationale string) error {
	coordWorld.managedProposals = append(coordWorld.managedProposals, map[string]any{
		"action":             "supersede",
		"issue":              number,
		"coordination_label": "superseded",
		"replacement_issues": []int{replacement},
		"rationale":          rationale,
	})
	return nil
}

// theMutationPlanIsComputed builds a proposal from the accumulated
// reviewer_routing and managed_issue_proposals entries and runs
// coordinator_mutations.py plan against the staged snapshot, recording a
// successfully parsed plan into coordWorld.plan or a precondition failure
// into coordWorld.mutationPlanFailed/mutationPlanErr, the same split
// anUpdateProposalIsPlannedForIssue uses.
func theMutationPlanIsComputed() error {
	proposal := map[string]any{
		"schema_version":          1,
		"evaluated_main_sha":      strings.Repeat("a", 40),
		"partial":                 false,
		"partial_reason":          nil,
		"reviewer_routing":        toAnySlice(coordWorld.reviewerRouting),
		"gap_accounting":          []any{},
		"managed_issue_proposals": toAnySlice(coordWorld.managedProposals),
		"unresolved_items":        []any{},
	}
	return runCoordinatorMutationPlan(proposal)
}

func findCreateIssueOpMentioning(text string) map[string]any {
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op == nil || op["op"] != "create_issue" {
			continue
		}
		body, _ := op["body"].(string)
		if strings.Contains(body, text) {
			return op
		}
	}
	return nil
}

func thePlanOpensANewIssueMentioning(text string) error {
	if findCreateIssueOpMentioning(text) == nil {
		if coordWorld.mutationPlanErr != "" {
			return fmt.Errorf("expected plan to open a new issue mentioning %q, but planning failed: %s", text, coordWorld.mutationPlanErr)
		}
		return fmt.Errorf("expected plan to open a new issue mentioning %q, but it did not: %v", text, coordWorld.plan)
	}
	return nil
}

func findAddCommentOps(number int) []map[string]any {
	var ops []map[string]any
	for _, raw := range mutations() {
		op, _ := raw.(map[string]any)
		if op != nil && op["op"] == "add_comment" && issueNumberMatches(op["issue"], number) {
			ops = append(ops, op)
		}
	}
	return ops
}

func thePlanAddsACommentOnIssueMentioning(number int, text string) error {
	for _, op := range findAddCommentOps(number) {
		body, _ := op["body"].(string)
		if strings.Contains(body, text) {
			return nil
		}
	}
	if coordWorld.mutationPlanErr != "" {
		return fmt.Errorf("expected plan to add a comment on issue %d mentioning %q, but planning failed: %s", number, text, coordWorld.mutationPlanErr)
	}
	return fmt.Errorf("expected plan to add a comment on issue %d mentioning %q, but it did not: %v", number, text, coordWorld.plan)
}

func theNeedsReplanCommentForIssueMentions(number int, text string) error {
	op := findRelabelOp(number, "needs-replan")
	if op == nil {
		if coordWorld.mutationPlanErr != "" {
			return fmt.Errorf("expected plan to mark issue %d needs-replan, but planning failed: %s", number, coordWorld.mutationPlanErr)
		}
		return fmt.Errorf("expected plan to mark issue %d needs-replan, but it did not: %v", number, coordWorld.plan)
	}
	comment, _ := op["comment"].(string)
	if !strings.Contains(comment, text) {
		return fmt.Errorf("expected the needs-replan comment for issue %d to mention %q, got: %q", number, text, comment)
	}
	return nil
}

func findSupersedeCandidate(number int) map[string]any {
	for _, raw := range closureCandidates() {
		candidate, _ := raw.(map[string]any)
		if candidate != nil && candidate["reason"] == "supersede" && issueNumberMatches(candidate["issue"], number) {
			return candidate
		}
	}
	return nil
}

func thePlanSupersedesIssueWithReplacement(number, replacement int) error {
	candidate := findSupersedeCandidate(number)
	if candidate == nil {
		if coordWorld.mutationPlanErr != "" {
			return fmt.Errorf("expected plan to supersede issue %d, but planning failed: %s", number, coordWorld.mutationPlanErr)
		}
		return fmt.Errorf("expected plan to supersede issue %d, but it did not: %v", number, coordWorld.plan)
	}
	replacements, _ := candidate["replacement_issues"].([]any)
	for _, raw := range replacements {
		if issueNumberMatches(raw, replacement) {
			return nil
		}
	}
	return fmt.Errorf("expected issue %d's supersede candidate to name replacement issue %d, got: %v", number, replacement, candidate)
}

func deferredEntries() []any {
	if coordWorld.plan == nil {
		return nil
	}
	deferred, _ := coordWorld.plan["deferred"].([]any)
	return deferred
}

func thePlanDefersClosureOfIssue(number int) error {
	if candidate := findSupersedeCandidate(number); candidate != nil {
		return fmt.Errorf("expected plan not to close issue %d, but found supersede closure candidate: %v", number, candidate)
	}
	for _, raw := range deferredEntries() {
		entry, _ := raw.(map[string]any)
		if entry != nil && issueNumberMatches(entry["issue"], number) {
			return nil
		}
	}
	if coordWorld.mutationPlanErr != "" {
		return fmt.Errorf("expected plan to defer closure of issue %d, but planning failed: %s", number, coordWorld.mutationPlanErr)
	}
	return fmt.Errorf("expected plan to defer closure of issue %d, but it did not: %v", number, coordWorld.plan)
}

func settlementCheckPasses() error {
	if coordWorld.settleFailed {
		return fmt.Errorf("expected settlement check for issue %d to pass, but it failed: %s", coordWorld.settleIssue, coordWorld.settleErr)
	}
	return nil
}

func settlementCheckFails() error {
	if !coordWorld.settleFailed {
		return fmt.Errorf("expected settlement check for issue %d to fail, but it passed", coordWorld.settleIssue)
	}
	if !strings.Contains(coordWorld.settleErr, "unsettled:") {
		return fmt.Errorf("expected settlement error to contain %q, got: %q", "unsettled:", coordWorld.settleErr)
	}
	return nil
}

func fixtureCoordinatorAgentDefinitionsDeclaringBashAndEdit() error {
	coordWorld = coordinatorWorld{}
	return nil
}

// fixtureCredentialBoundaryCheck runs check_harness_file against the real
// coordinator harness and check_agent_files against temporary fixture agent
// definitions declaring bash and edit under privilege_levels.runtime: read,
// confirming that the checker rejects each credential-reaching tool.
const fixtureCredentialBoundaryCheck = `
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "scripts")
import check_harness_integrity as c

tmp = Path(tempfile.mkdtemp(prefix="protobot-gherkin-fixture-"))
try:
    h_dir = tmp / "harness"
    a_dir = tmp / "agents"
    h_dir.mkdir()
    a_dir.mkdir()

    harness = c.REPO_ROOT / c.HARNESS_DIRECTORY / "protobot-coordinator.yaml"
    harness_diags = c.check_harness_file(harness)
    if harness_diags:
        print("harness error:\n" + "\n".join(harness_diags))
        sys.exit(2)

    results = []
    for tool in ["bash", "edit"]:
        a_file = a_dir / f"protobot-coordinator-{tool}.md"
        a_file.write_text(f"""---
name: protobot-coordinator
description: Fixture coordinator agent definition declaring {tool}
tools: Read, {tool}
---

# Fixture coordinator
""")
        h_file = h_dir / f"protobot-coordinator-{tool}.yaml"
        h_file.write_text(f"""agent: agents/protobot-coordinator-{tool}.md
privilege_levels:
  runtime: read
""")
        diags = c.check_agent_files([a_file], harness_root=h_dir)
        if not diags:
            print(f"FAILED: tool {tool} was not rejected")
            sys.exit(3)
        results.extend(diags)

    print("\n".join(results))
    sys.exit(1)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
`

func harnessIntegrityValidatesFixtureCredentialBoundary() error {
	return runPythonCheck(fixtureCredentialBoundaryCheck)
}

func theCheckRejectsEachDefinitionWithMutationToolDiagnostic() error {
	if coordWorld.exitCode == 0 {
		return fmt.Errorf("expected harness integrity to reject fixture definitions declaring bash and edit, but it exited 0")
	}
	combined := coordWorld.stdout + coordWorld.stderr
	if !strings.Contains(combined, "tools declares mutation tool(s) bash not permitted under privilege_levels.runtime: read") {
		return fmt.Errorf("expected a diagnostic rejecting bash under read runtime, got:\n%s", combined)
	}
	if !strings.Contains(combined, "tools declares mutation tool(s) edit not permitted under privilege_levels.runtime: read") {
		return fmt.Errorf("expected a diagnostic rejecting edit under read runtime, got:\n%s", combined)
	}
	return nil
}
