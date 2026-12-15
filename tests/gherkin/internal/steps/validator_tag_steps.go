// Steps in this file exercise the validator binary's test-association tag
// resolution, diagnostic determinism, and offline-execution guarantees
// (REQ-VALIDATOR-00021 through REQ-VALIDATOR-00024). They build a crafted
// fixture checkout and drive it through the same validator binary steps.go
// already builds, following this package's documented convention of
// shelling out to the relevant module rather than importing its internal
// packages.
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

// fixtureCheckoutDir is the temporary git checkout built by the most recent
// "fixture checkout" Given step. Scenarios in this suite run sequentially
// (see world's doc comment), so a single package-level path cleaned up
// after each scenario is sufficient.
var fixtureCheckoutDir string

// registerValidatorTagSteps adds the fixture-checkout step definitions used
// to demonstrate tag resolution, diagnostic determinism, and offline
// execution. Called from InitializeScenario.
func registerValidatorTagSteps(ctx *godog.ScenarioContext) {
	ctx.After(cleanupFixtureCheckout)

	ctx.Given(`^a fixture checkout with an active requirement "([^"]+)" tagged by a feature file$`, aFixtureCheckoutWithAnActiveRequirementTagged)
	ctx.Given(`^a fixture checkout with a retired requirement "([^"]+)" tagged by a feature file$`, aFixtureCheckoutWithARetiredRequirementTagged)
	ctx.Given(`^a fixture checkout with a feature file tagged "@req:([^"]+)" that resolves to no requirement$`, aFixtureCheckoutWithAnUnresolvedTag)

	ctx.Then(`^the validator fails with diagnostic code "([^"]+)" naming "([^"]+)"$`, theValidatorFailsWithDiagnosticCodeNaming)
	ctx.Then(`^running the validator again against the same checkout and base produces identical diagnostics$`, runningTheValidatorAgainProducesIdenticalDiagnostics)
	ctx.Then(`^the validator binary does not depend on any network package$`, theValidatorBinaryDoesNotDependOnAnyNetworkPackage)
}

func cleanupFixtureCheckout(ctx context.Context, _ *godog.Scenario, err error) (context.Context, error) {
	if fixtureCheckoutDir != "" {
		_ = os.RemoveAll(fixtureCheckoutDir)
		fixtureCheckoutDir = ""
	}
	return ctx, err
}

func aFixtureCheckoutWithAnActiveRequirementTagged(id string) error {
	return buildTaggedFixtureCheckout(id, "active", id)
}

func aFixtureCheckoutWithARetiredRequirementTagged(id string) error {
	return buildTaggedFixtureCheckout(id, "retired", id)
}

func aFixtureCheckoutWithAnUnresolvedTag(tagID string) error {
	return buildTaggedFixtureCheckout("", "", tagID)
}

// buildTaggedFixtureCheckout creates a temporary git checkout with, when
// requirementID is non-empty, a single requirement record of the given
// status, and a tests/ feature file whose Feature-level tag is
// "@req:<tagID>". An empty requirementID omits the requirement record
// entirely, so tagID resolves to nothing. The checkout is committed once so
// --base=HEAD (with --allow-self-comparison) resolves against itself, and
// the shared world's repoRoot points at it for the "a contributor invokes
// the validator command line" step.
func buildTaggedFixtureCheckout(requirementID, status, tagID string) error {
	root, err := os.MkdirTemp("", "protobot-gherkin-tagfixture-")
	if err != nil {
		return fmt.Errorf("steps: creating fixture checkout: %w", err)
	}
	fixtureCheckoutDir = root

	if err := initFixtureGitRepo(root); err != nil {
		return err
	}
	if requirementID != "" {
		if err := writeFixtureFile(root, fmt.Sprintf("spec/requirements/%s.yaml", requirementID), fixtureRequirementYAML(requirementID, status)); err != nil {
			return err
		}
	}
	if err := writeFixtureFile(root, "tests/fixture.feature", fixtureFeatureFile(tagID)); err != nil {
		return err
	}
	if err := commitFixtureCheckout(root, "fixture: tagged checkout"); err != nil {
		return err
	}

	current = world{repoRoot: root}
	return nil
}

func fixtureRequirementYAML(id, status string) string {
	return fmt.Sprintf(`---
id: %s
type: ubiquitous
text: >-
  The fixture system shall respond deterministically.
applies_to:
  scopes:
    - validator
relationships: []
status: %s
`, id, status)
}

func fixtureFeatureFile(tagID string) string {
	return fmt.Sprintf(`@req:%s
Feature: Fixture feature for validator tag resolution checks

  Scenario: Fixture scenario
    Given a fixture precondition
    Then a fixture outcome
`, tagID)
}

func initFixtureGitRepo(root string) error {
	for _, args := range [][]string{
		{"init", "-q", "-b", "main"},
		{"config", "user.email", "fixture@example.invalid"},
		{"config", "user.name", "Fixture User"},
		{"config", "commit.gpgsign", "false"},
	} {
		if err := runFixtureGitCommand(root, args...); err != nil {
			return err
		}
	}
	return nil
}

func commitFixtureCheckout(root, message string) error {
	if err := runFixtureGitCommand(root, "add", "-A"); err != nil {
		return err
	}
	return runFixtureGitCommand(root, "commit", "-q", "-m", message)
}

func runFixtureGitCommand(root string, args ...string) error {
	cmd := exec.Command("git", append([]string{"-C", root}, args...)...)
	cmd.Env = append(os.Environ(),
		"GIT_CONFIG_NOSYSTEM=1",
		"GIT_CONFIG_GLOBAL="+os.DevNull,
		"GIT_CONFIG_SYSTEM="+os.DevNull,
		"GIT_TERMINAL_PROMPT=0",
	)
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("steps: git %v failed: %w\n%s", args, err, out)
	}
	return nil
}

func writeFixtureFile(root, rel, content string) error {
	full := filepath.Join(root, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
		return err
	}
	return os.WriteFile(full, []byte(content), 0o600)
}

func theValidatorFailsWithDiagnosticCodeNaming(code, name string) error {
	if current.exitCode == 0 {
		return fmt.Errorf("validator exited 0, want failure with diagnostic %q:\n%s", code, current.output)
	}
	if !strings.Contains(current.output, code) {
		return fmt.Errorf("validator output %q missing diagnostic code %q", current.output, code)
	}
	if !strings.Contains(current.output, name) {
		return fmt.Errorf("validator output %q missing identifier %q", current.output, name)
	}
	return nil
}

// runningTheValidatorAgainProducesIdenticalDiagnostics re-invokes the
// validator against the same fixture checkout and base used by the prior
// "a contributor invokes the validator command line" step and requires the
// exit code and combined output to match byte-for-byte.
func runningTheValidatorAgainProducesIdenticalDiagnostics() error {
	binary, err := validatorPath()
	if err != nil {
		return err
	}
	cmd := exec.Command(binary, "--target="+current.repoRoot, "--base=HEAD", "--allow-self-comparison")
	cmd.Dir = current.repoRoot
	out, runErr := cmd.CombinedOutput()
	exitCode := 0
	if runErr != nil {
		exitErr, ok := runErr.(*exec.ExitError)
		if !ok {
			return fmt.Errorf("steps: re-running validator: %w", runErr)
		}
		exitCode = exitErr.ExitCode()
	}
	if exitCode != current.exitCode {
		return fmt.Errorf("second validator run exited %d, first run exited %d", exitCode, current.exitCode)
	}
	if string(out) != current.output {
		return fmt.Errorf("second validator run diagnostics differ from the first:\nfirst:\n%s\nsecond:\n%s", current.output, out)
	}
	return nil
}

// theValidatorBinaryDoesNotDependOnAnyNetworkPackage checks, the same way
// validator/internal/cli's TestModuleDoesNotDependOnNetworkPackages does,
// that the validator module's full dependency graph contains no "net" or
// "net/*" package, so the binary has no code path capable of contacting a
// network service.
func theValidatorBinaryDoesNotDependOnAnyNetworkPackage() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	module := filepath.Join(root, "validator")
	cmd := exec.Command("go", "list", "-deps", "./...")
	cmd.Dir = module
	env := os.Environ()
	env = append(env, "GOWORK=off")
	if _, statErr := os.Stat(filepath.Join(module, "vendor")); statErr == nil {
		env = append(env, "GOFLAGS=-mod=vendor")
	}
	cmd.Env = env
	out, err := cmd.Output()
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			return fmt.Errorf("steps: go list -deps failed: %w\n%s", err, exitErr.Stderr)
		}
		return fmt.Errorf("steps: go list -deps failed: %w", err)
	}
	for _, pkg := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		pkg = strings.TrimSpace(pkg)
		if pkg == "net" || strings.HasPrefix(pkg, "net/") {
			return fmt.Errorf("validator depends on network package %s", pkg)
		}
	}
	return nil
}
