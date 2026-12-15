// Package steps holds godog step definitions shared by the feature files
// under tests/gherkin/features. Steps that exercise ProtoBot commands
// shell out to a binary built from the relevant module (the same pattern
// scripts/check_spec_validator.py uses for the validator) so this module
// never imports another module's internal packages.
package steps

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sync"

	"github.com/cucumber/godog"
)

// world holds state threaded between the steps of one scenario. Scenarios
// in this suite run sequentially (the default godog concurrency of 1), so
// a package-level instance reset per scenario is sufficient.
type world struct {
	repoRoot string
	exitCode int
	output   string
}

var current world

var (
	validatorOnce     sync.Once
	validatorBinary   string
	validatorBuildErr error
	validatorTempDir  string
)

// InitializeTestSuite registers suite-level hooks with godog.
func InitializeTestSuite(ctx *godog.TestSuiteContext) {
	ctx.AfterSuite(Cleanup)
}

// Cleanup removes any temporary build artifacts created by validatorPath.
func Cleanup() {
	if validatorTempDir != "" {
		_ = os.RemoveAll(validatorTempDir)
		validatorTempDir = ""
	}
}

// InitializeScenario registers every step definition used by the feature
// files in this module with godog.
func InitializeScenario(ctx *godog.ScenarioContext) {
	ctx.Given(`^a specification checkout with no base-relative drift$`, aSpecificationCheckoutWithNoBaseRelativeDrift)
	ctx.When(`^a contributor invokes the validator command line$`, aContributorInvokesTheValidatorCommandLine)
	ctx.Then(`^the validator exits successfully$`, theValidatorExitsSuccessfully)

	registerCoordinatorSteps(ctx)
	registerValidatorTagSteps(ctx)
}

func aSpecificationCheckoutWithNoBaseRelativeDrift() error {
	root, err := repoRoot()
	if err != nil {
		return err
	}
	current = world{repoRoot: root}
	return nil
}

func aContributorInvokesTheValidatorCommandLine() error {
	binary, err := validatorPath()
	if err != nil {
		return err
	}
	cmd := exec.Command(binary, "--target="+current.repoRoot, "--base=HEAD", "--allow-self-comparison")
	cmd.Dir = current.repoRoot
	out, runErr := cmd.CombinedOutput()
	current.output = string(out)
	if runErr != nil {
		if exitErr, ok := runErr.(*exec.ExitError); ok {
			current.exitCode = exitErr.ExitCode()
			return nil
		}
		return fmt.Errorf("running validator: %w", runErr)
	}
	current.exitCode = 0
	return nil
}

func theValidatorExitsSuccessfully() error {
	if current.exitCode != 0 {
		return fmt.Errorf("validator exited %d:\n%s", current.exitCode, current.output)
	}
	return nil
}

// repoRoot resolves the repository root from this source file's location
// (tests/gherkin/internal/steps/steps.go is four directories below it),
// so the step works regardless of the test runner's working directory.
func repoRoot() (string, error) {
	_, file, _, ok := runtime.Caller(0)
	if !ok {
		return "", fmt.Errorf("steps: cannot resolve caller for repo root lookup")
	}
	root := filepath.Join(filepath.Dir(file), "..", "..", "..", "..")
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return "", fmt.Errorf("steps: cannot resolve repo root: %w", err)
	}
	if _, statErr := os.Stat(filepath.Join(absRoot, "go.work")); statErr != nil {
		return "", fmt.Errorf("steps: %s does not look like the repository root: %w", absRoot, statErr)
	}
	return absRoot, nil
}

// validatorPath builds the validator binary once per process, offline,
// mirroring scripts/check_spec_validator.py's build_validator.
func validatorPath() (string, error) {
	validatorOnce.Do(func() {
		root, err := repoRoot()
		if err != nil {
			validatorBuildErr = err
			return
		}
		module := filepath.Join(root, "validator")
		dir, err := os.MkdirTemp("", "protobot-gherkin-validator-")
		if err != nil {
			validatorBuildErr = fmt.Errorf("steps: cannot create build dir: %w", err)
			return
		}
		validatorTempDir = dir
		output := filepath.Join(dir, "validator")
		cmd := exec.Command("go", "build", "-o", output, "./cmd/validator")
		cmd.Dir = module
		env := os.Environ()
		env = append(env, "GOWORK=off")
		if _, statErr := os.Stat(filepath.Join(module, "vendor")); statErr == nil {
			env = append(env, "GOFLAGS=-mod=vendor")
		}
		cmd.Env = env
		out, buildErr := cmd.CombinedOutput()
		if buildErr != nil {
			validatorBuildErr = fmt.Errorf("steps: building validator failed: %w\n%s", buildErr, out)
			return
		}
		validatorBinary = output
	})
	return validatorBinary, validatorBuildErr
}
