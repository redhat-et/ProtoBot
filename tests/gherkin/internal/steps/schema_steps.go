// Steps in this file demonstrate the V2 validator's record schema, EARS
// pattern, and requirement identifier obligations (REQ-VALIDATOR-00001
// through REQ-VALIDATOR-00010) by writing crafted requirement and
// interface records into an isolated, git-initialized scratch checkout
// and running the real validator binary against it with
// --base=HEAD --allow-self-comparison, following this package's
// documented convention of shelling out to the validator binary
// (steps.go's validatorPath) rather than importing its internal
// packages directly.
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

// schemaWorld holds state threaded between the steps of one scratch
// specification checkout scenario.
type schemaWorld struct {
	root     string
	exitCode int
	output   string
}

var schema schemaWorld

func registerSchemaSteps(ctx *godog.ScenarioContext) {
	ctx.After(cleanupSchemaCheckout)

	ctx.Given(`^a scratch specification checkout$`, aScratchSpecificationCheckout)
	ctx.Given(`^requirement record "([^"]+)" contains:$`, requirementRecordContains)
	ctx.Given(`^interface record "([^"]+)" contains:$`, interfaceRecordContains)
	ctx.When(`^a contributor invokes the validator command line against the scratch checkout$`, aContributorInvokesTheValidatorCommandLineAgainstTheScratchCheckout)
	ctx.Then(`^the validator exits with a failure$`, theValidatorExitsWithFailure)
	ctx.Then(`^the validator exits successfully against the scratch checkout$`, theValidatorExitsSuccessfullyAgainstTheScratchCheckout)
	ctx.Then(`^the validator output mentions '(.+)'$`, theValidatorOutputMentions)
}

// aScratchSpecificationCheckout creates an empty, git-initialized checkout
// isolated from the real repository so a scenario can stage deliberately
// invalid requirement or interface records without touching this
// repository's own spec/ tree.
func aScratchSpecificationCheckout() error {
	dir, err := os.MkdirTemp("", "protobot-gherkin-schema-")
	if err != nil {
		return fmt.Errorf("schema: creating scratch checkout: %w", err)
	}
	if err := initGitFixtureRepo(dir); err != nil {
		_ = os.RemoveAll(dir)
		return err
	}
	schema = schemaWorld{root: dir}
	return nil
}

// cleanupSchemaCheckout removes the active scratch checkout, if any, and
// resets schema state. Registered as an After hook so the checkout is
// removed even when a scenario fails in a Given step (such as
// requirementRecordContains or interfaceRecordContains) before the When
// step's validator invocation runs.
func cleanupSchemaCheckout(ctx context.Context, _ *godog.Scenario, err error) (context.Context, error) {
	if schema.root != "" {
		_ = os.RemoveAll(schema.root)
		schema = schemaWorld{}
	}
	return ctx, err
}

// requirementRecordContains writes content to spec/requirements/name in
// the active scratch checkout.
func requirementRecordContains(name string, content *godog.DocString) error {
	return writeScratchRecord(filepath.Join("spec", "requirements", name), content.Content)
}

// interfaceRecordContains writes content to spec/interfaces/name in the
// active scratch checkout.
func interfaceRecordContains(name string, content *godog.DocString) error {
	return writeScratchRecord(filepath.Join("spec", "interfaces", name), content.Content)
}

func writeScratchRecord(relPath, content string) error {
	if schema.root == "" {
		return fmt.Errorf("schema: no scratch checkout is active; call \"a scratch specification checkout\" first")
	}
	target := filepath.Join(schema.root, relPath)
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		return fmt.Errorf("schema: creating directory for %s: %w", relPath, err)
	}
	body := content
	if !strings.HasSuffix(body, "\n") {
		body += "\n"
	}
	if err := os.WriteFile(target, []byte(body), 0o644); err != nil {
		return fmt.Errorf("schema: writing %s: %w", relPath, err)
	}
	return nil
}

// aContributorInvokesTheValidatorCommandLineAgainstTheScratchCheckout
// commits the staged records (so --base=HEAD --allow-self-comparison
// compares the checkout against itself, isolating the schema, EARS, and
// identifier checks this scenario demonstrates from base-relative
// drift checks) and then runs the validator binary against the scratch
// checkout, recording its exit code and combined output.
func aContributorInvokesTheValidatorCommandLineAgainstTheScratchCheckout() error {
	if schema.root == "" {
		return fmt.Errorf("schema: no scratch checkout is active; call \"a scratch specification checkout\" first")
	}
	root := schema.root
	if err := commitGitFixture(root, "fixture"); err != nil {
		return err
	}

	binary, err := validatorPath()
	if err != nil {
		return err
	}
	cmd := exec.Command(binary, "--target="+root, "--base=HEAD", "--allow-self-comparison")
	cmd.Dir = root
	out, runErr := cmd.CombinedOutput()
	schema.output = string(out)
	if runErr != nil {
		if exitErr, ok := runErr.(*exec.ExitError); ok {
			schema.exitCode = exitErr.ExitCode()
			return nil
		}
		return fmt.Errorf("schema: running validator: %w", runErr)
	}
	schema.exitCode = 0
	return nil
}

func theValidatorExitsWithFailure() error {
	if schema.exitCode == 0 {
		return fmt.Errorf("schema: validator unexpectedly exited 0:\n%s", schema.output)
	}
	return nil
}

// theValidatorExitsSuccessfullyAgainstTheScratchCheckout confirms that the
// most recent scratch-checkout validator invocation exited 0, demonstrating
// a record that the validator permits rather than rejects.
func theValidatorExitsSuccessfullyAgainstTheScratchCheckout() error {
	if schema.exitCode != 0 {
		return fmt.Errorf("schema: validator unexpectedly exited %d:\n%s", schema.exitCode, schema.output)
	}
	return nil
}

func theValidatorOutputMentions(substring string) error {
	if !strings.Contains(schema.output, substring) {
		return fmt.Errorf("schema: validator output does not mention %q:\n%s", substring, schema.output)
	}
	return nil
}
