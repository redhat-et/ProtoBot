// Steps in this file demonstrate the validator's base-relative comparison
// checks -- deletion (REQ-VALIDATOR-00011), identifier reuse
// (REQ-VALIDATOR-00012), parsed-text immutability
// (REQ-VALIDATOR-00013), and a newly introduced supersedes relationship
// whose predecessor was not retired in the same change
// (REQ-VALIDATOR-00017) -- against the real validator binary built by
// validatorPath in steps.go, following this package's existing convention
// of shelling out to the relevant module instead of importing its internal
// packages. Each scenario builds a throwaway Git checkout distinct from
// the repository this test suite runs in, commits a comparison-base
// requirement record, and mutates the working tree to break the
// scenario's target invariant while leaving every independently
// avoidable field (for example, parsed text) unchanged, before asserting
// the validator's exit status and diagnostic output. Where breaking the
// target invariant structurally forces a companion diagnostic -- see
// theTargetReusesRequirementIdentifierForADifferentRecordAt below --
// that companion is unavoidable and is not treated as an isolation
// defect.
package steps

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/cucumber/godog"
)

// requirementsDir is the checkout-relative directory the validator reads
// requirement records from (spec/requirements, per the V2 layout
// documented in docs/architecture/ProtoBotV2.md). This module does not
// import the validator's internal layout package, so the path is
// duplicated here as a literal, matching this package's documented
// convention of shelling out instead of importing.
const requirementsDir = "spec/requirements"

// comparisonWorld holds state threaded between the steps of one
// base-relative comparison scenario. Scenarios run sequentially, so a
// package-level instance reset per scenario is sufficient (mirrors world
// and coordinatorWorld above).
type comparisonWorld struct {
	repoDir  string
	exitCode int
	output   string
}

var comparisonScenario comparisonWorld

// cleanupComparisonWorld removes any scratch directory created by comparison
// scenarios and resets scenario state. Called by resetComparisonWorld and
// steps.go's Cleanup.
func cleanupComparisonWorld() {
	if comparisonScenario.repoDir != "" {
		_ = os.RemoveAll(comparisonScenario.repoDir)
		comparisonScenario.repoDir = ""
	}
	comparisonScenario = comparisonWorld{}
}

// resetComparisonWorld starts each scenario with no checkout and removes
// the previous scenario's scratch directory, if any.
func resetComparisonWorld(ctx context.Context, _ *godog.Scenario) (context.Context, error) {
	cleanupComparisonWorld()
	return ctx, nil
}

// registerComparisonSteps adds the base-relative comparison step
// definitions to the shared scenario context. Called from
// InitializeScenario.
func registerComparisonSteps(ctx *godog.ScenarioContext) {
	ctx.Before(resetComparisonWorld)
	ctx.Given(`^a specification checkout whose comparison base declares requirement "([^"]+)"$`, aComparisonBaseDeclaresRequirement)
	ctx.Given(`^a specification checkout whose comparison base declares retired requirement "([^"]+)"$`, aComparisonBaseDeclaresARetiredRequirement)
	ctx.When(`^the target checkout deletes the requirement record for "([^"]+)"$`, theTargetDeletesTheRequirementRecordFor)
	ctx.When(`^the target checkout reuses requirement identifier "([^"]+)" for a different record at "([^"]+)"$`, theTargetReusesRequirementIdentifierForADifferentRecordAt)
	ctx.When(`^the target checkout changes the parsed text of requirement "([^"]+)"$`, theTargetChangesTheParsedTextOfRequirement)
	ctx.When(`^the target checkout adds requirement "([^"]+)" with a supersedes relationship targeting "([^"]+)"$`, theTargetCheckoutAddsRequirementWithSupersedesRelationshipTargeting)
	ctx.When(`^a contributor invokes the validator command line against the comparison base$`, aContributorInvokesTheValidatorCommandLineAgainstTheComparisonBase)
	ctx.Then(`^the validator exits with a failure against the comparison base$`, theValidatorExitsWithAFailure)
	ctx.Then(`^the validator reports "([^"]+)" for "([^"]+)"$`, theValidatorReportsCodeForID)
	ctx.Then(`^the validator does not report "([^"]+)"$`, theValidatorDoesNotReport)
	ctx.Then(`^the validator does not report "([^"]+)" for "([^"]+)"$`, theValidatorDoesNotReportCodeForID)
}

// newComparisonBaseFixture creates a scratch Git checkout, writes one
// requirement record for id with the given parsed text and status, and commits
// it as the comparison base for later comparison steps.
func newComparisonBaseFixture(id, text, status string) error {
	dir, err := os.MkdirTemp("", "protobot-gherkin-comparison-")
	if err != nil {
		return fmt.Errorf("steps: creating scratch checkout: %w", err)
	}
	comparisonScenario = comparisonWorld{repoDir: dir}

	if err := initGitFixtureRepo(dir); err != nil {
		return err
	}
	if err := writeRequirementRecordWithStatus(dir, canonicalRequirementPath(id), id, text, status); err != nil {
		return err
	}
	return commitGitFixture(dir, "comparison base")
}

// aComparisonBaseDeclaresRequirement creates a scratch Git checkout, writes
// one requirement record for id, and commits it. The committed commit is
// the comparison base the later "against the comparison base" step
// compares the (subsequently mutated) working tree against.
func aComparisonBaseDeclaresRequirement(id string) error {
	return newComparisonBaseFixture(id, "The validator demonstration fixture shall remain unchanged.", "active")
}

// aComparisonBaseDeclaresARetiredRequirement creates a scratch Git checkout,
// writes one already-retired requirement record for id, and commits it.
// Because id is retired in the committed comparison base itself, a later
// supersedes relationship targeting id is not "retired in this change" --
// the predecessor's retirement predates the change under test, which is
// the condition REQ-VALIDATOR-00017 demonstrates.
func aComparisonBaseDeclaresARetiredRequirement(id string) error {
	return newComparisonBaseFixture(id, "The validator demonstration fixture shall remain retired.", "retired")
}

// theTargetCheckoutAddsRequirementWithSupersedesRelationshipTargeting writes
// a new, active requirement record carrying newID with a single supersedes
// relationship targeting predecessorID, without committing the change. The
// new record did not exist in the comparison base committed by
// aComparisonBaseDeclaresARetiredRequirement, so the supersedes edge is
// newly introduced in this (uncommitted) change.
func theTargetCheckoutAddsRequirementWithSupersedesRelationshipTargeting(newID, predecessorID string) error {
	if comparisonScenario.repoDir == "" {
		return fmt.Errorf("steps: no comparison scratch checkout is active; call a comparison base Given step first")
	}
	return writeRequirementRecordWithSupersedes(
		comparisonScenario.repoDir,
		canonicalRequirementPath(newID),
		newID,
		"The validator demonstration fixture shall supersede its predecessor.",
		predecessorID,
	)
}

// theTargetDeletesTheRequirementRecordFor removes id's canonical record
// from the working tree without committing, leaving the comparison base
// commit as the only place it still exists.
func theTargetDeletesTheRequirementRecordFor(id string) error {
	target := filepath.Join(comparisonScenario.repoDir, filepath.FromSlash(canonicalRequirementPath(id)))
	if err := os.Remove(target); err != nil {
		return fmt.Errorf("steps: deleting requirement record for %s: %w", id, err)
	}
	return nil
}

// theTargetReusesRequirementIdentifierForADifferentRecordAt removes id's
// canonical record and writes a new, unrelated record carrying the same
// identifier at relPath, without committing either change. The new
// record preserves the removed record's parsed text, so the mutation
// isolates requirement.reused_id from the incidental
// requirement.text_immutable diagnostic a changed text value would also
// trigger. A requirement.id_basename_mismatch diagnostic still
// accompanies requirement.reused_id: relPath's basename can equal id
// only at the canonical path this step just vacated, and reusing that
// exact path would not demonstrate reuse for a different record --
// validateReuse in validator/internal/specvalidation/identifiers.go
// treats an id reappearing only at its own canonical path as a
// basename correction, not a reuse. relPath must therefore use a
// validly formatted (so requirement.invalid_basename does not also
// fire) but different basename, which necessarily mismatches id.
func theTargetReusesRequirementIdentifierForADifferentRecordAt(id, relPath string) error {
	original := filepath.Join(comparisonScenario.repoDir, filepath.FromSlash(canonicalRequirementPath(id)))
	text, err := readRequirementText(original)
	if err != nil {
		return err
	}
	if err := os.Remove(original); err != nil {
		return fmt.Errorf("steps: removing original record for %s: %w", id, err)
	}
	return writeRequirementRecord(comparisonScenario.repoDir, relPath, id, text)
}

// theTargetChangesTheParsedTextOfRequirement rewrites id's canonical
// record in the working tree with different parsed text, without
// committing the change.
func theTargetChangesTheParsedTextOfRequirement(id string) error {
	return writeRequirementRecord(comparisonScenario.repoDir, canonicalRequirementPath(id), id, "The validator demonstration fixture shall now read differently.")
}

// aContributorInvokesTheValidatorCommandLineAgainstTheComparisonBase runs
// the validator binary against the scratch checkout's working tree,
// compared against its own HEAD commit (the comparison base committed by
// aComparisonBaseDeclaresRequirement). --allow-self-comparison is required
// because the scratch checkout's HEAD commit is the comparison base: no
// second commit is ever made, only uncommitted working-tree mutations.
func aContributorInvokesTheValidatorCommandLineAgainstTheComparisonBase() error {
	binary, err := validatorPath()
	if err != nil {
		return err
	}
	cmd := exec.Command(binary, "--target="+comparisonScenario.repoDir, "--base=HEAD", "--allow-self-comparison")
	cmd.Dir = comparisonScenario.repoDir
	out, runErr := cmd.CombinedOutput()
	comparisonScenario.output = string(out)
	if runErr != nil {
		if exitErr, ok := runErr.(*exec.ExitError); ok {
			comparisonScenario.exitCode = exitErr.ExitCode()
			return nil
		}
		return fmt.Errorf("steps: running validator: %w", runErr)
	}
	comparisonScenario.exitCode = 0
	return nil
}

func theValidatorExitsWithAFailure() error {
	if comparisonScenario.exitCode == 0 {
		return fmt.Errorf("validator exited 0, want a failure:\n%s", comparisonScenario.output)
	}
	return nil
}

func theValidatorReportsCodeForID(code, id string) error {
	diagPrefix := "validator: " + code + ":"
	for _, line := range strings.Split(comparisonScenario.output, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, diagPrefix) && strings.Contains(trimmed[len(diagPrefix):], id) {
			return nil
		}
	}
	return fmt.Errorf("validator output omitted diagnostic line for code %q and requirement %q:\n%s", code, id, comparisonScenario.output)
}

// theValidatorDoesNotReport confirms that no diagnostic line in the
// validator output starts with "validator: <code>:".
func theValidatorDoesNotReport(code string) error {
	diagPrefix := "validator: " + code + ":"
	for _, line := range strings.Split(comparisonScenario.output, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, diagPrefix) {
			return fmt.Errorf("validator output unexpectedly reported diagnostic line for code %q:\n%s", code, comparisonScenario.output)
		}
	}
	return nil
}

// theValidatorDoesNotReportCodeForID confirms that no diagnostic line
// starting with "validator: <code>:" contains id.
func theValidatorDoesNotReportCodeForID(code, id string) error {
	diagPrefix := "validator: " + code + ":"
	for _, line := range strings.Split(comparisonScenario.output, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, diagPrefix) && strings.Contains(trimmed[len(diagPrefix):], id) {
			return fmt.Errorf("validator output unexpectedly reported diagnostic line for code %q and requirement %q:\n%s", code, id, comparisonScenario.output)
		}
	}
	return nil
}

// canonicalRequirementPath returns the checkout-relative path a
// requirement record with the given id would occupy under the V2 layout
// convention: spec/requirements/<id>.yaml.
func canonicalRequirementPath(id string) string {
	return requirementsDir + "/" + id + ".yaml"
}

// readRequirementText extracts the value of the single-line "text: "
// field from the requirement record at path, matching the format
// writeRequirementRecord produces. Used to preserve the comparison
// base's parsed text when a step writes a record that intentionally
// reuses a requirement identifier elsewhere, so that reuse is isolated
// from an incidental parsed-text change.
func readRequirementText(path string) (string, error) {
	content, err := os.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("steps: reading %s: %w", path, err)
	}
	const prefix = "text: "
	for _, line := range strings.Split(string(content), "\n") {
		if strings.HasPrefix(line, prefix) {
			return strings.TrimPrefix(line, prefix), nil
		}
	}
	return "", fmt.Errorf("steps: %s: no %q field found", path, strings.TrimSuffix(prefix, " "))
}

// writeRequirementRecord writes a minimal, schema-valid V2 requirement
// record (ubiquitous EARS shape, one applicable scope, no relationships)
// carrying id and text to relPath under repoDir.
func writeRequirementRecord(repoDir, relPath, id, text string) error {
	return writeRequirementRecordWithStatus(repoDir, relPath, id, text, "active")
}

// writeRequirementRecordWithRelationshipsAndStatus writes a minimal,
// schema-valid V2 requirement record (ubiquitous EARS shape, one applicable
// scope) carrying id, text, a relationships YAML fragment, and status to
// relPath under repoDir.
func writeRequirementRecordWithRelationshipsAndStatus(repoDir, relPath, id, text, relationshipsFragment, status string) error {
	content := fmt.Sprintf(`id: %s
type: ubiquitous
text: %s
applies_to:
  interfaces: []
  scopes:
    - demo
relationships:%s
status: %s
`, id, text, relationshipsFragment, status)
	return writeScratchComparisonFile(repoDir, relPath, content)
}

// writeRequirementRecordWithStatus writes a minimal, schema-valid V2
// requirement record (ubiquitous EARS shape, one applicable scope, no
// relationships) carrying id, text, and status to relPath under repoDir.
func writeRequirementRecordWithStatus(repoDir, relPath, id, text, status string) error {
	return writeRequirementRecordWithRelationshipsAndStatus(repoDir, relPath, id, text, " []", status)
}

// writeRequirementRecordWithSupersedes writes a minimal, schema-valid,
// active V2 requirement record carrying id and text to relPath under
// repoDir, with a single supersedes relationship targeting predecessorID.
func writeRequirementRecordWithSupersedes(repoDir, relPath, id, text, predecessorID string) error {
	fragment := fmt.Sprintf("\n  - type: supersedes\n    target: %s", predecessorID)
	return writeRequirementRecordWithRelationshipsAndStatus(repoDir, relPath, id, text, fragment, "active")
}

// writeScratchComparisonFile writes content to relPath under repoDir,
// creating any missing parent directories. Shared by the requirement
// record writers so all apply the same directory-creation and file-mode
// conventions.
func writeScratchComparisonFile(repoDir, relPath, content string) error {
	if repoDir == "" {
		return fmt.Errorf("steps: no comparison scratch checkout is active; call a comparison base Given step first")
	}
	target := filepath.Join(repoDir, filepath.FromSlash(relPath))
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		return fmt.Errorf("steps: creating directory for %s: %w", relPath, err)
	}
	if err := os.WriteFile(target, []byte(content), 0o600); err != nil {
		return fmt.Errorf("steps: writing %s: %w", relPath, err)
	}
	return nil
}
