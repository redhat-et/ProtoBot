// Steps in this file drive scripts/coordinator_redispatch.py (issue
// #1267), the deterministic run-outcome classification, retry marker
// persistence, and bounded re-dispatch/escalation decision module
// Architecture.md's "Re-dispatch and escalation" section describes
// (REQ-COORD-00037 through REQ-COORD-00043, REQ-COORD-00046). Scenarios
// shell out to the module's `evaluate` CLI subcommand with a crafted
// input file, following this package's documented convention of
// exercising the real production code rather than reimplementing it.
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

// redispatchWorld holds the state threaded between the steps of one
// coordinator_redispatch.py scenario. Reset per scenario (see
// resetRedispatchWorld); evidence reports reuse coordWorld.evidence (the
// Given steps already registered by coordinator_steps.go) so a scenario
// that needs "the main evidence report is complete with ... failing" or
// "no main evidence report has been collected" composes with the steps
// already defined there instead of a near-duplicate.
type redispatchWorld struct {
	conclusion                   string
	linkedPullRequest            bool
	scopedRequirementIDs         []string
	labels                       []string
	markerComments               []map[string]any
	runIsLive                    bool
	openPullRequestLinked        bool
	dependenciesSatisfied        bool
	minutesSincePreviousDispatch *float64

	result         map[string]any
	markerResult   map[string]any
	renderedMarker string
	resetResult    map[string]any
}

var redispatchWorldState redispatchWorld

func resetRedispatchWorld(ctx context.Context, _ *godog.Scenario) (context.Context, error) {
	redispatchWorldState = redispatchWorld{dependenciesSatisfied: true}
	return ctx, nil
}

func registerRedispatchSteps(ctx *godog.ScenarioContext) {
	ctx.Before(resetRedispatchWorld)

	ctx.Given(`^the dispatched coder run concluded "([^"]+)"$`, theDispatchedCoderRunConcluded)
	ctx.Given(`^the run has a linked pull request$`, theRunHasALinkedPullRequest)
	ctx.Given(`^the run has no linked pull request$`, theRunHasNoLinkedPullRequest)
	ctx.Given(`^the issue scopes still-active requirement "([^"]+)"$`, theIssueScopesStillActiveRequirement)
	ctx.Given(`^the main evidence report is complete with "([^"]+)" untested$`, theMainEvidenceReportIsCompleteWithUntested)
	ctx.Given(`^the main evidence report is complete with no failing requirements$`, theMainEvidenceReportIsCompleteWithNoFailingRequirements)
	ctx.Given(`^the managed issue under evaluation is labeled "([^"]+)"$`, theManagedIssueUnderEvaluationIsLabeled)
	ctx.Given(`^no coder run is live for the issue$`, noCoderRunIsLiveForTheIssue)
	ctx.Given(`^a coder run is live for the issue$`, aCoderRunIsLiveForTheIssue)
	ctx.Given(`^no pull request is linked to the issue$`, noPullRequestIsLinkedToTheIssue)
	ctx.Given(`^an open pull request is linked to the issue$`, anOpenPullRequestIsLinkedToTheIssue)
	ctx.Given(`^the issue's dependencies are satisfied$`, theIssuesDependenciesAreSatisfied)
	ctx.Given(`^the issue's dependencies are not satisfied$`, theIssuesDependenciesAreNotSatisfied)
	ctx.Given(`^(\d+) minutes have elapsed since the issue's previous dispatch$`, minutesHaveElapsedSincePreviousDispatch)
	ctx.Given(`^the issue has no retry marker comment$`, theIssueHasNoRetryMarkerComment)
	ctx.Given(`^the issue has a retry marker from the coordinator recording (\d+) preflight and (\d+) no-PR retries$`, theIssueHasATrustedRetryMarker)
	ctx.Given(`^the issue has a malformed retry marker comment from the coordinator$`, theIssueHasAMalformedRetryMarker)
	ctx.Given(`^the issue has a retry marker comment posted by "([^"]+)" recording (\d+) preflight and (\d+) no-PR retries$`, theIssueHasAnUntrustedRetryMarker)

	ctx.When(`^the coordinator evaluates the run$`, theCoordinatorEvaluatesTheRun)
	ctx.When(`^the coordinator initializes the retry marker with (\d+) preflight and (\d+) no-PR retries and last run "([^"]+)"$`, theCoordinatorInitializesTheRetryMarker)
	ctx.When(`^a human posts "/fs-code" on the issue$`, aHumanPostsFsCodeOnTheIssue)
	ctx.When(`^a human adds or removes a coordination label on the issue$`, aHumanEditsACoordinationLabel)
	ctx.When(`^a pull request linked to the issue by the coordinator opens or closes$`, aLinkedPullRequestOpensOrCloses)

	ctx.Then(`^the run outcome is classified as "([^"]+)"$`, theRunOutcomeIsClassifiedAs)
	ctx.Then(`^the coordinator re-dispatches the coder$`, theCoordinatorRedispatchesTheCoder)
	ctx.Then(`^the coordinator does not re-dispatch the coder$`, theCoordinatorDoesNotRedispatchTheCoder)
	ctx.Then(`^the re-dispatch comment names requirement "([^"]+)"$`, theRedispatchCommentNamesRequirement)
	ctx.Then(`^the re-dispatch comment mentions the "@req:" convention$`, theRedispatchCommentMentionsTheReqConvention)
	ctx.Then(`^the coordinator escalates to "needs-human"$`, theCoordinatorEscalatesToNeedsHuman)
	ctx.Then(`^the coordinator does not escalate$`, theCoordinatorDoesNotEscalate)
	ctx.Then(`^the escalation removes the "([^"]+)" label$`, theEscalationRemovesTheLabel)
	ctx.Then(`^the escalation comment mentions "([^"]+)"$`, theEscalationCommentMentions)
	ctx.Then(`^the retry marker is unreadable with reason "([^"]+)"$`, theRetryMarkerIsUnreadableWithReason)
	ctx.Then(`^the rendered marker reports (\d+) preflight and (\d+) no-PR retries and last run "([^"]+)"$`, theRenderedMarkerReports)
	ctx.Then(`^the retry marker is reset to (\d+) preflight and (\d+) no-PR retries$`, theRetryMarkerIsResetTo)
}

func theDispatchedCoderRunConcluded(conclusion string) error {
	redispatchWorldState.conclusion = conclusion
	return nil
}

func theRunHasALinkedPullRequest() error {
	redispatchWorldState.linkedPullRequest = true
	return nil
}

func theRunHasNoLinkedPullRequest() error {
	redispatchWorldState.linkedPullRequest = false
	return nil
}

func theIssueScopesStillActiveRequirement(requirement string) error {
	redispatchWorldState.scopedRequirementIDs = append(redispatchWorldState.scopedRequirementIDs, requirement)
	return nil
}

func theMainEvidenceReportIsCompleteWithUntested(requirement string) error {
	coordWorld.evidence = map[string]any{
		"status": "complete",
		"requirements": []any{
			map[string]any{"requirement_id": requirement, "status": "untested"},
		},
	}
	return nil
}

func theMainEvidenceReportIsCompleteWithNoFailingRequirements() error {
	coordWorld.evidence = map[string]any{
		"status":       "complete",
		"requirements": []any{},
	}
	return nil
}

func theManagedIssueUnderEvaluationIsLabeled(labelList string) error {
	redispatchWorldState.labels = splitList(labelList)
	return nil
}

func noCoderRunIsLiveForTheIssue() error {
	redispatchWorldState.runIsLive = false
	return nil
}

func aCoderRunIsLiveForTheIssue() error {
	redispatchWorldState.runIsLive = true
	return nil
}

func noPullRequestIsLinkedToTheIssue() error {
	redispatchWorldState.openPullRequestLinked = false
	return nil
}

func anOpenPullRequestIsLinkedToTheIssue() error {
	redispatchWorldState.openPullRequestLinked = true
	return nil
}

func theIssuesDependenciesAreSatisfied() error {
	redispatchWorldState.dependenciesSatisfied = true
	return nil
}

func theIssuesDependenciesAreNotSatisfied() error {
	redispatchWorldState.dependenciesSatisfied = false
	return nil
}

func minutesHaveElapsedSincePreviousDispatch(minutes int) error {
	value := float64(minutes)
	redispatchWorldState.minutesSincePreviousDispatch = &value
	return nil
}

func theIssueHasNoRetryMarkerComment() error {
	redispatchWorldState.markerComments = nil
	return nil
}

const trustedCoordinatorLogin = "fullsend-ai-coder[bot]"

func renderMarkerBody(preflight, noPR int, lastRunID string) (string, error) {
	root, err := repoRoot()
	if err != nil {
		return "", err
	}
	cmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_redispatch.py"),
		"render-marker",
		"--preflight-retry-count", strconv.Itoa(preflight),
		"--no-pr-retry-count", strconv.Itoa(noPR),
		"--last-run-id", lastRunID,
	)
	out, err := cmd.Output()
	if err != nil {
		return "", fmt.Errorf("running coordinator_redispatch.py render-marker: %w\n%s", err, exitStderr(err))
	}
	return string(out), nil
}

func theIssueHasATrustedRetryMarker(preflight, noPR int) error {
	body, err := renderMarkerBody(preflight, noPR, "run-1")
	if err != nil {
		return err
	}
	redispatchWorldState.markerComments = []map[string]any{
		{"user": map[string]any{"login": trustedCoordinatorLogin}, "body": body},
	}
	return nil
}

func theIssueHasAMalformedRetryMarker() error {
	redispatchWorldState.markerComments = []map[string]any{
		{
			"user": map[string]any{"login": trustedCoordinatorLogin},
			"body": "<!-- protobot-coordinator:retry-marker:{not valid json --> malformed",
		},
	}
	return nil
}

func theIssueHasAnUntrustedRetryMarker(author string, preflight, noPR int) error {
	body, err := renderMarkerBody(preflight, noPR, "run-1")
	if err != nil {
		return err
	}
	redispatchWorldState.markerComments = []map[string]any{
		{"user": map[string]any{"login": author}, "body": body},
	}
	return nil
}

func theCoordinatorEvaluatesTheRun() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-redispatch-")
	if err != nil {
		return fmt.Errorf("creating redispatch fixture dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()

	markerComments := redispatchWorldState.markerComments
	if markerComments == nil {
		markerComments = []map[string]any{}
	}
	labels := redispatchWorldState.labels
	if labels == nil {
		labels = []string{}
	}
	scoped := redispatchWorldState.scopedRequirementIDs
	if scoped == nil {
		scoped = []string{}
	}

	input := map[string]any{
		"conclusion":               redispatchWorldState.conclusion,
		"linked_pull_request":      redispatchWorldState.linkedPullRequest,
		"evidence_report":          coordWorld.evidence,
		"scoped_requirement_ids":   scoped,
		"labels":                   labels,
		"marker_comments":          markerComments,
		"run_is_live":              redispatchWorldState.runIsLive,
		"open_pull_request_linked": redispatchWorldState.openPullRequestLinked,
		"dependencies_satisfied":   redispatchWorldState.dependenciesSatisfied,
	}
	if redispatchWorldState.minutesSincePreviousDispatch != nil {
		input["minutes_since_previous_dispatch"] = *redispatchWorldState.minutesSincePreviousDispatch
	}

	inputFile := filepath.Join(dir, "input.json")
	if err := writeJSONFile(inputFile, input); err != nil {
		return err
	}

	cmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_redispatch.py"),
		"evaluate", "--input", inputFile,
	)
	out, err := cmd.Output()
	if err != nil {
		return fmt.Errorf("running coordinator_redispatch.py evaluate: %w\n%s", err, exitStderr(err))
	}
	var result map[string]any
	if err := json.Unmarshal(out, &result); err != nil {
		return fmt.Errorf("parsing evaluate JSON: %w\n%s", err, out)
	}
	redispatchWorldState.result = result
	return nil
}

func theCoordinatorInitializesTheRetryMarker(preflight, noPR int, lastRunID string) error {
	body, err := renderMarkerBody(preflight, noPR, lastRunID)
	if err != nil {
		return err
	}
	redispatchWorldState.renderedMarker = body
	return nil
}

// resetRetryMarkerFromFixture reads the scenario's staged marker comments
// (via the production read-marker command) to recover the last dispatched
// run identifier, then calls reset-marker with it -- tying the reset
// command actually executed to the fixture a scenario staged, rather than
// a value hardcoded independent of it.
func resetRetryMarkerFromFixture() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-reset-")
	if err != nil {
		return fmt.Errorf("creating reset fixture dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()

	comments := redispatchWorldState.markerComments
	if comments == nil {
		comments = []map[string]any{}
	}
	commentsFile := filepath.Join(dir, "comments.json")
	if err := writeJSONFile(commentsFile, comments); err != nil {
		return err
	}
	readCmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_redispatch.py"),
		"read-marker", "--comments-file", commentsFile,
	)
	readOut, err := readCmd.Output()
	if err != nil {
		return fmt.Errorf("running coordinator_redispatch.py read-marker: %w\n%s", err, exitStderr(err))
	}
	var before map[string]any
	if err := json.Unmarshal(readOut, &before); err != nil {
		return fmt.Errorf("parsing read-marker JSON: %w\n%s", err, readOut)
	}
	lastRunID, _ := before["last_run_id"].(string)
	if lastRunID == "" {
		lastRunID = "run-1"
	}

	resetCmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_redispatch.py"),
		"reset-marker", "--last-run-id", lastRunID,
	)
	out, err := resetCmd.Output()
	if err != nil {
		return fmt.Errorf("running coordinator_redispatch.py reset-marker: %w\n%s", err, exitStderr(err))
	}
	var result map[string]any
	if err := json.Unmarshal(out, &result); err != nil {
		return fmt.Errorf("parsing reset-marker JSON: %w\n%s", err, out)
	}
	redispatchWorldState.resetResult = result
	return nil
}

func aHumanPostsFsCodeOnTheIssue() error {
	return resetRetryMarkerFromFixture()
}

func aHumanEditsACoordinationLabel() error {
	return resetRetryMarkerFromFixture()
}

func aLinkedPullRequestOpensOrCloses() error {
	return resetRetryMarkerFromFixture()
}

func theRunOutcomeIsClassifiedAs(outcome string) error {
	got, _ := redispatchWorldState.result["outcome"].(string)
	if got != outcome {
		return fmt.Errorf("run outcome classified as %q, want %q", got, outcome)
	}
	return nil
}

func redispatchDecision() (map[string]any, error) {
	decision, ok := redispatchWorldState.result["redispatch"].(map[string]any)
	if !ok {
		return nil, fmt.Errorf("evaluate result has no redispatch decision: %v", redispatchWorldState.result)
	}
	return decision, nil
}

func theCoordinatorRedispatchesTheCoder() error {
	decision, err := redispatchDecision()
	if err != nil {
		return err
	}
	if eligible, _ := decision["eligible"].(bool); !eligible {
		return fmt.Errorf("expected re-dispatch eligible, got ineligible: reason=%v", decision["reason"])
	}
	return nil
}

func theCoordinatorDoesNotRedispatchTheCoder() error {
	decision, err := redispatchDecision()
	if err != nil {
		return err
	}
	if eligible, _ := decision["eligible"].(bool); eligible {
		return fmt.Errorf("expected re-dispatch ineligible, got eligible")
	}
	return nil
}

func theRedispatchCommentNamesRequirement(requirement string) error {
	decision, err := redispatchDecision()
	if err != nil {
		return err
	}
	comment, _ := decision["comment"].(string)
	if comment == "" {
		return fmt.Errorf("expected a non-empty re-dispatch comment")
	}
	if !containsString(comment, requirement) {
		return fmt.Errorf("re-dispatch comment %q does not mention %q", comment, requirement)
	}
	return nil
}

func theRedispatchCommentMentionsTheReqConvention() error {
	decision, err := redispatchDecision()
	if err != nil {
		return err
	}
	comment, _ := decision["comment"].(string)
	if !containsString(comment, "@req:") {
		return fmt.Errorf("re-dispatch comment %q does not mention the @req: convention", comment)
	}
	return nil
}

func escalationDecision() (map[string]any, error) {
	decision, ok := redispatchWorldState.result["escalation"].(map[string]any)
	if !ok {
		return nil, fmt.Errorf("evaluate result has no escalation decision: %v", redispatchWorldState.result)
	}
	return decision, nil
}

func theCoordinatorEscalatesToNeedsHuman() error {
	decision, err := escalationDecision()
	if err != nil {
		return err
	}
	if escalate, _ := decision["escalate"].(bool); !escalate {
		return fmt.Errorf("expected escalation, got none: reason=%v", decision["reason"])
	}
	if applyLabel, _ := decision["apply_label"].(string); applyLabel != "needs-human" {
		return fmt.Errorf("expected apply_label needs-human, got %v", decision["apply_label"])
	}
	return nil
}

func theCoordinatorDoesNotEscalate() error {
	decision, err := escalationDecision()
	if err != nil {
		return err
	}
	if escalate, _ := decision["escalate"].(bool); escalate {
		return fmt.Errorf("expected no escalation, got one: reason=%v", decision["reason"])
	}
	return nil
}

func theEscalationRemovesTheLabel(label string) error {
	decision, err := escalationDecision()
	if err != nil {
		return err
	}
	removed, _ := decision["remove_label"].(string)
	if removed != label {
		return fmt.Errorf("escalation removes label %q, want %q", removed, label)
	}
	return nil
}

func theEscalationCommentMentions(text string) error {
	decision, err := escalationDecision()
	if err != nil {
		return err
	}
	comment, _ := decision["comment"].(string)
	if !containsString(comment, text) {
		return fmt.Errorf("escalation comment %q does not mention %q", comment, text)
	}
	return nil
}

func theRetryMarkerIsUnreadableWithReason(reason string) error {
	marker, ok := redispatchWorldState.result["marker"].(map[string]any)
	if !ok {
		return fmt.Errorf("evaluate result has no marker: %v", redispatchWorldState.result)
	}
	if ok, _ := marker["ok"].(bool); ok {
		return fmt.Errorf("expected an unreadable marker, got ok=true")
	}
	got, _ := marker["reason"].(string)
	if got != reason {
		return fmt.Errorf("marker unreadable reason %q, want %q", got, reason)
	}
	return nil
}

func theRenderedMarkerReports(preflight, noPR int, lastRunID string) error {
	comment := map[string]any{
		"user": map[string]any{"login": trustedCoordinatorLogin},
		"body": redispatchWorldState.renderedMarker,
	}
	root, err := repoRoot()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-marker-")
	if err != nil {
		return fmt.Errorf("creating marker fixture dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	commentsFile := filepath.Join(dir, "comments.json")
	if err := writeJSONFile(commentsFile, []map[string]any{comment}); err != nil {
		return err
	}
	cmd := exec.Command(
		"python3", filepath.Join(root, "scripts", "coordinator_redispatch.py"),
		"read-marker", "--comments-file", commentsFile,
	)
	out, err := cmd.Output()
	if err != nil {
		return fmt.Errorf("running coordinator_redispatch.py read-marker: %w\n%s", err, exitStderr(err))
	}
	var parsed map[string]any
	if err := json.Unmarshal(out, &parsed); err != nil {
		return fmt.Errorf("parsing read-marker JSON: %w\n%s", err, out)
	}
	if ok, _ := parsed["ok"].(bool); !ok {
		return fmt.Errorf("rendered marker did not read back cleanly: %v", parsed)
	}
	gotPreflight, _ := parsed["preflight_retry_count"].(float64)
	gotNoPR, _ := parsed["no_pr_retry_count"].(float64)
	gotLastRun, _ := parsed["last_run_id"].(string)
	if int(gotPreflight) != preflight || int(gotNoPR) != noPR || gotLastRun != lastRunID {
		return fmt.Errorf(
			"rendered marker reports preflight=%v no_pr=%v last_run=%v, want preflight=%d no_pr=%d last_run=%s",
			gotPreflight, gotNoPR, gotLastRun, preflight, noPR, lastRunID,
		)
	}
	return nil
}

func theRetryMarkerIsResetTo(preflight, noPR int) error {
	gotPreflight, _ := redispatchWorldState.resetResult["preflight_retry_count"].(float64)
	gotNoPR, _ := redispatchWorldState.resetResult["no_pr_retry_count"].(float64)
	if int(gotPreflight) != preflight || int(gotNoPR) != noPR {
		return fmt.Errorf(
			"reset marker reports preflight=%v no_pr=%v, want preflight=%d no_pr=%d",
			gotPreflight, gotNoPR, preflight, noPR,
		)
	}
	return nil
}

func containsString(haystack, needle string) bool {
	return strings.Contains(haystack, needle)
}
