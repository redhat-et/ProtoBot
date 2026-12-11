// Package gitcmd runs Git as a child process with argument lists, never
// through a shell. Isolation environment and global options keep the
// command inside the intended checkout.
package gitcmd

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
)

// removedEnv are variables that would point Git at another repository,
// index, attribute source, or set of programs than the working tree that
// the command resolved.
var removedEnv = []string{
	"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
	"GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
	"GIT_PREFIX", "GIT_QUARANTINE_PATH", "GIT_REFLOG_ACTION",
	"GIT_ATTR_SOURCE", "GIT_EXEC_PATH", "GIT_CONFIG", "GIT_CONFIG_SYSTEM",
	"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
	"GIT_ICASE_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_LITERAL_PATHSPECS",
	"GIT_SSH", "GIT_SSH_COMMAND", "GIT_PROXY_COMMAND", "GIT_ALLOW_PROTOCOL", "GIT_ASKPASS",
}

var removedEnvPrefixes = []string{"GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"}

var fixedEnv = []string{
	"LC_ALL=C",
	"LANGUAGE=",
	"GIT_OPTIONAL_LOCKS=0",
	"GIT_NO_REPLACE_OBJECTS=1",
	"GIT_NO_LAZY_FETCH=1",
	"GIT_TERMINAL_PROMPT=0",
	"SSH_ASKPASS_REQUIRE=never",
	"GIT_CONFIG_NOSYSTEM=1",
	"GIT_CONFIG_GLOBAL=" + os.DevNull,
}

func isolationArgs() []string {
	return []string{
		"--no-replace-objects",
		"-c", "core.hooksPath=" + os.DevNull,
		"-c", "core.fsmonitor=false",
		"-c", "submodule.recurse=false",
		"-c", "protocol.file.allow=never",
	}
}

// Command builds a Git child process with the isolated environment and
// global options. Every Git command of the validator runs through it.
func Command(args ...string) *exec.Cmd {
	command := exec.Command("git", append(isolationArgs(), args...)...)
	command.Env = Environ(os.Environ())
	return command
}

// Output runs Git with args in dir and returns stdout, or an error with
// stderr if Git exited nonzero.
func Output(dir string, args ...string) ([]byte, error) {
	cmd := Command(append([]string{"-C", dir}, args...)...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		if msg := strings.TrimSpace(stderr.String()); msg != "" {
			return nil, fmt.Errorf("%w: %s", err, msg)
		}
		return nil, err
	}
	return out, nil
}

// ResolveCommit resolves ref in dir to a full commit SHA.
func ResolveCommit(dir, ref string) (string, error) {
	out, err := Output(dir, "rev-parse", "--verify", "--end-of-options", ref+"^{commit}")
	if err != nil {
		return "", err
	}
	commit := strings.TrimSpace(string(out))
	if commit == "" {
		return "", fmt.Errorf("not a commit")
	}
	return commit, nil
}

// ParentHashes returns commit's parent commit hashes, in the order Git
// records them (first parent first), by running the plumbing command
// git rev-list --parents -n 1. The returned slice is empty for a
// parentless (root) commit, has one element for a plain commit, and two
// or more elements for a merge commit. commit must already resolve to a
// commit in dir; ParentHashes returns an error, rather than an empty
// slice, when the underlying Git command fails for any reason -- an
// unresolvable commit, a corrupt repository, or any other execution
// failure -- so a caller can fail closed instead of mistaking an
// execution error for a parentless or plain commit.
func ParentHashes(dir, commit string) ([]string, error) {
	out, err := Output(dir, "rev-list", "--parents", "-n", "1", commit)
	if err != nil {
		return nil, err
	}
	fields := strings.Fields(string(out))
	if len(fields) == 0 {
		return nil, fmt.Errorf("gitcmd: no output resolving parents of %s", commit)
	}
	return fields[1:], nil
}

// RequireCheckoutRoot returns an error if dir is not the root of a Git
// checkout.
func RequireCheckoutRoot(dir string) error {
	inside, err := Output(dir, "rev-parse", "--is-inside-work-tree")
	if err != nil || strings.TrimSpace(string(inside)) != "true" {
		return fmt.Errorf("target is not a git checkout")
	}
	toplevel, err := Output(dir, "rev-parse", "--show-toplevel")
	if err != nil {
		return fmt.Errorf("target is not a git checkout")
	}
	root := strings.TrimSpace(string(toplevel))
	if !samePath(dir, root) {
		return fmt.Errorf("target is not the root of a git checkout")
	}
	return nil
}

func samePath(a, b string) bool {
	as, errA := os.Stat(a)
	bs, errB := os.Stat(b)
	if errA != nil || errB != nil {
		return filepath.Clean(a) == filepath.Clean(b)
	}
	return os.SameFile(as, bs)
}

// Environ returns env without the variables that redirect Git, plus the
// fixed isolation variables.
func Environ(env []string) []string {
	result := make([]string, 0, len(env)+len(fixedEnv))
	for _, entry := range env {
		name, _, _ := strings.Cut(entry, "=")
		if slices.Contains(removedEnv, name) || slices.ContainsFunc(removedEnvPrefixes, func(prefix string) bool {
			return strings.HasPrefix(name, prefix)
		}) || slices.ContainsFunc(fixedEnv, func(fixed string) bool {
			return strings.HasPrefix(fixed, name+"=")
		}) {
			continue
		}
		result = append(result, entry)
	}
	return append(result, fixedEnv...)
}
