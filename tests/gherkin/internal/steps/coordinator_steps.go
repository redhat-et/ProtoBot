// Steps in this file drive scripts/coordinator_admission.py and
// scripts/coordinator_mutations.py (the deterministic, network-free
// coordinator planning modules) from crafted fixture snapshots, following
// this package's documented convention of shelling out to the relevant
// module rather than importing it directly. They demonstrate the
// requirements under docs/architecture.md, "Scoped parallel admission and
// assignment lifetime" and "Completion and closure".
package steps

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/cucumber/godog"
)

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

type coordinatorWorld struct {
	statusIssue int
	issues      []coordinatorIssue
	evidence    map[string]any
	activity    []linkedActivity

	plan         map[string]any
	settleIssue  int
	settleFailed bool
	settleErr    string

	mutationPlanFailed bool
	mutationPlanErr    string
}

var coordWorld coordinatorWorld

// resetCoordinatorWorld starts each scenario with an empty snapshot. The
// default status issue number (999999) never collides with a scenario's
// managed issue numbers unless a scenario explicitly overrides it.
func resetCoordinatorWorld(ctx context.Context, _ *godog.Scenario) (context.Context, error) {
	coordWorld = coordinatorWorld{statusIssue: 999999}
	return ctx, nil
}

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

	ctx.When(`^the admission plan is computed$`, theAdmissionPlanIsComputed)
	ctx.When(`^settlement is checked for issue (\d+)$`, settlementIsCheckedForIssue)
	ctx.When(`^an update proposal is planned for issue (\d+)$`, anUpdateProposalIsPlannedForIssue)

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
	ctx.Then(`^mutation planning fails with a precondition error$`, mutationPlanningFailsWithPreconditionError)
	ctx.Then(`^settlement check passes$`, settlementCheckPasses)
	ctx.Then(`^settlement check fails$`, settlementCheckFails)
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

func anUpdateProposalIsPlannedForIssue(number int) error {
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
	out, runErr := cmd.CombinedOutput()
	if runErr == nil {
		coordWorld.mutationPlanFailed = false
		coordWorld.mutationPlanErr = ""
		return nil
	}
	if _, ok := runErr.(*exec.ExitError); ok {
		coordWorld.mutationPlanFailed = true
		coordWorld.mutationPlanErr = string(out)
		return nil
	}
	return fmt.Errorf("running coordinator_mutations.py plan: %w\n%s", runErr, out)
}

func mutationPlanningFailsWithPreconditionError() error {
	if !coordWorld.mutationPlanFailed {
		return fmt.Errorf("expected mutation planning to fail with precondition error, but it succeeded")
	}
	if !strings.Contains(coordWorld.mutationPlanErr, "error:") {
		return fmt.Errorf("expected mutation planning error output to contain %q, got: %q", "error:", coordWorld.mutationPlanErr)
	}
	return nil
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
