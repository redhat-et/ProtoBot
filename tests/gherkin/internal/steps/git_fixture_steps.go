// Git fixture helpers in this file support scratch-checkout scenario families
// (schema_steps.go, validator_tag_steps.go, and validator_comparison_steps.go)
// that each build a throwaway git checkout isolated from this repository's own
// git history and configuration. gitFixtureEnv, initGitFixtureRepo,
// runGitFixtureCommand, and commitGitFixture implement that shared pattern
// once, with explicit environment isolation, so no scenario silently
// depends on ambient git configuration (GIT_AUTHOR_*/GIT_COMMITTER_*
// environment variables, a user's global ~/.gitconfig, or a system-wide
// /etc/gitconfig).
package steps

import (
	"fmt"
	"os"
	"os/exec"
)

// gitFixtureEnv returns the process environment plus explicit git
// isolation flags so scratch fixture checkouts never read a system or
// global git configuration file and never prompt for credentials.
func gitFixtureEnv() []string {
	return append(os.Environ(),
		"GIT_CONFIG_NOSYSTEM=1",
		"GIT_CONFIG_GLOBAL="+os.DevNull,
		"GIT_CONFIG_SYSTEM="+os.DevNull,
		"GIT_TERMINAL_PROMPT=0",
	)
}

// runGitFixtureCommand runs git with args in dir, isolated from ambient
// git configuration by gitFixtureEnv, and fails if the command does not
// exit successfully.
func runGitFixtureCommand(dir string, args ...string) error {
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	cmd.Env = gitFixtureEnv()
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("steps: git %v failed: %w\n%s", args, err, out)
	}
	return nil
}

// initGitFixtureRepo initializes dir as a git repository with a local
// commit identity and gpg signing disabled, so a later commitGitFixture
// call succeeds even when no ambient GIT_AUTHOR_*/GIT_COMMITTER_*
// environment variables or global git configuration are present.
func initGitFixtureRepo(dir string) error {
	for _, args := range [][]string{
		{"init", "-q", "-b", "main"},
		{"config", "user.email", "protobot-gherkin@example.invalid"},
		{"config", "user.name", "ProtoBot Gherkin"},
		{"config", "commit.gpgsign", "false"},
	} {
		if err := runGitFixtureCommand(dir, args...); err != nil {
			return err
		}
	}
	return nil
}

// commitGitFixture stages every change in dir and commits it with message.
func commitGitFixture(dir, message string) error {
	if err := runGitFixtureCommand(dir, "add", "-A"); err != nil {
		return err
	}
	return runGitFixtureCommand(dir, "commit", "-q", "-m", message)
}
