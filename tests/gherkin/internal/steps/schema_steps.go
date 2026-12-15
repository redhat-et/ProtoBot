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
	ctx.Given(`^a scratch specification checkout$`, aScratchSpecificationCheckout)
	ctx.Given(`^requirement record "([^"]+)" contains:$`, requirementRecordContains)
	ctx.Given(`^interface record "([^"]+)" contains:$`, interfaceRecordContains)
	ctx.When(`^a contributor invokes the validator command line against the scratch checkout$`, aContributorInvokesTheValidatorCommandLineAgainstTheScratchCheckout)
	ctx.Then(`^the validator exits with a failure$`, theValidatorExitsWithFailure)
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
	if err := initScratchRepo(dir); err != nil {
		_ = os.RemoveAll(dir)
		return err
	}
	schema = schemaWorld{root: dir}
	return nil
}

func initScratchRepo(dir string) error {
	commands := [][]string{
		{"init", "-q", "."},
		{"config", "user.email", "test@example.invalid"},
		{"config", "user.name", "Test User"},
		{"config", "commit.gpgsign", "false"},
	}
	for _, cmd := range commands {
		if err := runGitInDir(dir, cmd...); err != nil {
			return err
		}
	}
	return nil
}

func runGitInDir(dir string, args ...string) error {
	_, stderr, exitCode, err := runCommand(dir, "git", args...)
	if err != nil {
		return fmt.Errorf("schema: git %s: %w", args[0], err)
	}
	if exitCode != 0 {
		return fmt.Errorf("schema: git %s failed with exit code %d: %s", args[0], exitCode, strings.TrimSpace(stderr))
	}
	return nil
}

func commitScratchFixture(root string) error {
	if err := runGitInDir(root, "add", "-A"); err != nil {
		return err
	}
	return runGitInDir(root, "commit", "-q", "-m", "fixture")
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
	defer func() {
		_ = os.RemoveAll(root)
		schema.root = ""
	}()
	if err := commitScratchFixture(root); err != nil {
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

func theValidatorOutputMentions(substring string) error {
	if !strings.Contains(schema.output, substring) {
		return fmt.Errorf("schema: validator output does not mention %q:\n%s", substring, schema.output)
	}
	return nil
}
