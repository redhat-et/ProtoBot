// This file demonstrates REQ-COORD-00036 by extracting the real `if:`
// condition on the `prepare` job in
// `.github/workflows/protobot-coordinator.yaml` and evaluating it against
// fixture GitHub Actions event contexts, using the expression evaluator
// scripts/test_coordinator_caller_workflow.py already defines and uses for
// this exact purpose (that module's own `test_gate_workflow_run_cases` /
// `test_gate_issue_cases` / `test_gate_dispatch_and_disabled_cases`). The
// production artifact under test is the literal condition string read from
// the real workflow file; GitHub's own expression runtime has no local
// substitute, so -- per tests/gherkin/README.md's note that a requirement
// enforced in a workflow file may need a static or fixture-based scenario
// -- this reuses the repository's one established evaluator rather than
// writing a second one.
package steps

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"strings"

	"github.com/cucumber/godog"
)

type triggerScreenWorldState struct {
	event  map[string]any
	result string
}

var triggerScreenWorld triggerScreenWorldState

func resetTriggerScreenWorld(ctx context.Context, _ *godog.Scenario) (context.Context, error) {
	triggerScreenWorld = triggerScreenWorldState{}
	return ctx, nil
}

func registerCoordinatorTriggerScreenSteps(ctx *godog.ScenarioContext) {
	ctx.Before(resetTriggerScreenWorld)

	ctx.Given(`^the triggering event is "([^"]+)"$`, theTriggeringEventIs)
	ctx.When(`^trusted preflight's triggering-event screen evaluates it$`, theTriggeringEventScreenEvaluatesIt)
	ctx.Then(`^the screen allows the run to continue before inference$`, theScreenAllowsTheRun)
	ctx.Then(`^the screen stops the run before inference$`, theScreenStopsTheRun)
}

const workflowRunRepositoryID = 4242

func workflowRunEvent(name, event, conclusion, headBranch string) map[string]any {
	workflowRun := map[string]any{
		"name":            name,
		"event":           event,
		"conclusion":      conclusion,
		"head_repository": map[string]any{"id": workflowRunRepositoryID},
	}
	if headBranch != "" {
		workflowRun["head_branch"] = headBranch
	}
	return map[string]any{
		"event_name":    "workflow_run",
		"run_id":        1,
		"repository_id": workflowRunRepositoryID,
		"event":         map[string]any{"workflow_run": workflowRun},
	}
}

func issueEvent(action string, number int, label string) map[string]any {
	event := map[string]any{"action": action, "issue": map[string]any{"number": number}}
	if label != "" {
		event["label"] = map[string]any{"name": label}
	}
	return map[string]any{
		"event_name":    "issues",
		"run_id":        1,
		"repository_id": workflowRunRepositoryID,
		"event":         event,
	}
}

func theTriggeringEventIs(description string) error {
	switch description {
	case "a completed main CI Workflow push run":
		triggerScreenWorld.event = workflowRunEvent("CI Workflow", "push", "success", "main")
	case "a completed main CI Workflow push run with failing tests":
		triggerScreenWorld.event = workflowRunEvent("CI Workflow", "push", "failure", "main")
	case "a completed fullsend run for a dispatched coder run or issue/pull request state change":
		triggerScreenWorld.event = workflowRunEvent("fullsend", "issues", "success", "")
	case "an issue closed event relevant to a live assignment":
		triggerScreenWorld.event = issueEvent("closed", 12, "")
	case "a manual workflow dispatch on main":
		triggerScreenWorld.event = map[string]any{"event_name": "workflow_dispatch", "ref": "refs/heads/main", "run_id": 1}
	case "a completed run of an unrelated workflow":
		triggerScreenWorld.event = workflowRunEvent("lint", "push", "success", "main")
	case "a pull_request event":
		triggerScreenWorld.event = map[string]any{"event_name": "pull_request", "run_id": 1}
	default:
		return fmt.Errorf("steps: unknown triggering event fixture: %q", description)
	}
	return nil
}

const triggerGateEvalScript = `
import sys, json
sys.path.insert(0, "scripts")
from test_coordinator_caller_workflow import evaluate, inner_expression, load, CALLER, ENABLED
github = json.loads(sys.stdin.read())
caller = load(CALLER)
condition = inner_expression(caller["jobs"]["prepare"]["if"])
result = evaluate(condition, github, ENABLED)
print("true" if result else "false")
`

func theTriggeringEventScreenEvaluatesIt() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	eventJSON, err := json.Marshal(triggerScreenWorld.event)
	if err != nil {
		return fmt.Errorf("steps: marshaling triggering event fixture: %w", err)
	}
	cmd := exec.Command("python3", "-c", triggerGateEvalScript)
	cmd.Dir = root
	cmd.Stdin = bytes.NewReader(eventJSON)
	var outBuf, errBuf bytes.Buffer
	cmd.Stdout = &outBuf
	cmd.Stderr = &errBuf
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("steps: evaluating the prepare job's trigger condition: %w: %s", err, errBuf.String())
	}
	triggerScreenWorld.result = strings.TrimSpace(outBuf.String())
	return nil
}

func theScreenAllowsTheRun() error {
	if triggerScreenWorld.result != "true" {
		return fmt.Errorf("expected the trigger screen to allow this event, but it evaluated to %q", triggerScreenWorld.result)
	}
	return nil
}

func theScreenStopsTheRun() error {
	if triggerScreenWorld.result != "false" {
		return fmt.Errorf("expected the trigger screen to stop this event before inference, but it evaluated to %q", triggerScreenWorld.result)
	}
	return nil
}
