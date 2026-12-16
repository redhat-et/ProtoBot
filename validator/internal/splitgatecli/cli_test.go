package splitgatecli

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func runCLI(t *testing.T, args ...string) (int, string, string) {
	t.Helper()
	var stdout, stderr bytes.Buffer
	code := Run(args, &stdout, &stderr)
	return code, stdout.String(), stderr.String()
}

func decodeClassification(t *testing.T, output string) classification {
	t.Helper()
	var document classification
	if err := json.Unmarshal([]byte(output), &document); err != nil {
		t.Fatalf("stdout %q is not one JSON object: %v", output, err)
	}
	return document
}

func TestRunClassifiesPaths(t *testing.T) {
	tests := []struct {
		name               string
		paths              []string
		wantProfile        string
		wantMixed          bool
		wantSpec           []string
		wantProcess        []string
		wantImplementation []string
		wantExit           int
	}{
		{
			name:               "specification only",
			paths:              []string{"spec/requirements/REQ-API-00001.yaml"},
			wantProfile:        "specification",
			wantSpec:           []string{"spec/requirements/REQ-API-00001.yaml"},
			wantProcess:        []string{},
			wantImplementation: []string{},
			wantExit:           exitOK,
		},
		{
			name:               "specification and process",
			paths:              []string{"spec/requirements/REQ-API-00001.yaml", "AGENTS.md"},
			wantProfile:        "specification",
			wantSpec:           []string{"spec/requirements/REQ-API-00001.yaml"},
			wantProcess:        []string{"AGENTS.md"},
			wantImplementation: []string{},
			wantExit:           exitOK,
		},
		{
			name:               "implementation only",
			paths:              []string{"src/main.go"},
			wantProfile:        "implementation",
			wantSpec:           []string{},
			wantProcess:        []string{},
			wantImplementation: []string{"src/main.go"},
			wantExit:           exitOK,
		},
		{
			name:               "process only",
			paths:              []string{"ci/run.py", "docs/overview.md"},
			wantProfile:        "implementation",
			wantSpec:           []string{},
			wantProcess:        []string{"ci/run.py", "docs/overview.md"},
			wantImplementation: []string{},
			wantExit:           exitOK,
		},
		{
			name:               "mixed",
			paths:              []string{"Vision.md", "src/main.go"},
			wantProfile:        "",
			wantMixed:          true,
			wantSpec:           []string{"Vision.md"},
			wantProcess:        []string{},
			wantImplementation: []string{"src/main.go"},
			wantExit:           exitFailure,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			args := make([]string, 0, len(tt.paths)*2)
			for _, path := range tt.paths {
				args = append(args, "--paths", path)
			}
			code, stdout, stderr := runCLI(t, args...)
			if code != tt.wantExit {
				t.Fatalf("exit=%d, want %d; stderr=%q", code, tt.wantExit, stderr)
			}
			document := decodeClassification(t, stdout)
			if document.Mixed != tt.wantMixed {
				t.Errorf("mixed=%v, want %v", document.Mixed, tt.wantMixed)
			}
			if document.Profile != tt.wantProfile {
				t.Errorf("profile=%q, want %q", document.Profile, tt.wantProfile)
			}
			if !equalStrings(document.Paths.Specification, tt.wantSpec) {
				t.Errorf("specification=%v, want %v", document.Paths.Specification, tt.wantSpec)
			}
			if !equalStrings(document.Paths.Process, tt.wantProcess) {
				t.Errorf("process=%v, want %v", document.Paths.Process, tt.wantProcess)
			}
			if !equalStrings(document.Paths.Implementation, tt.wantImplementation) {
				t.Errorf("implementation=%v, want %v", document.Paths.Implementation, tt.wantImplementation)
			}
			if tt.wantMixed {
				if lines := strings.Count(strings.TrimSpace(stderr), "\n") + 1; lines != 1 {
					t.Errorf("stderr=%q, want one diagnostic line", stderr)
				}
			}
		})
	}
}

func TestRunEmitsEmptyClassArrays(t *testing.T) {
	code, stdout, stderr := runCLI(t, "--paths", "src/main.go")
	if code != exitOK {
		t.Fatalf("exit=%d, stderr=%q", code, stderr)
	}
	for _, class := range []string{"specification", "process"} {
		withSubtest(t, class, func(t *testing.T) {
			if !strings.Contains(stdout, `"`+class+`":[]`) {
				t.Errorf("stdout %q does not contain an empty %s array", stdout, class)
			}
		})
	}
}

func TestRunTargetAndBase(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutput(t, root, "rev-parse", "HEAD")

	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "add implementation")

	code, stdout, stderr := runCLI(t, "--target", root, "--base", base)
	if code != exitOK {
		t.Fatalf("exit=%d, stderr=%q", code, stderr)
	}
	document := decodeClassification(t, stdout)
	if document.Mixed {
		t.Fatalf("mixed=true, want false")
	}
	if document.Profile != "implementation" {
		t.Errorf("profile=%q, want implementation", document.Profile)
	}
	if !equalStrings(document.Paths.Implementation, []string{"src/main.go"}) {
		t.Errorf("implementation=%v, want [src/main.go]", document.Paths.Implementation)
	}
}

func TestRunPullRequestIsolation(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	forkPoint := gitOutput(t, root, "rev-parse", "HEAD")

	// The pull request branch changes only Specification-class paths.
	git(t, root, "checkout", "-b", "feature-spec")
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\ntext: more\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "specification change")

	// The base branch advances with an Implementation-class change.
	git(t, root, "checkout", "main")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "implementation change on main")

	// A synthetic pull request merge commit: first parent is the base
	// branch tip, second parent is the pull request head.
	git(t, root, "merge", "--no-edit", "feature-spec")

	code, stdout, stderr := runCLI(t, "--target", root, "--base", forkPoint, "--pull-request")
	if code != exitOK {
		t.Fatalf("exit=%d, stderr=%q", code, stderr)
	}
	document := decodeClassification(t, stdout)
	if document.Mixed {
		t.Fatalf("mixed=true, want false")
	}
	if document.Profile != "specification" {
		t.Errorf("profile=%q, want specification", document.Profile)
	}
	if !equalStrings(document.Paths.Specification, []string{"spec/requirements/req.yaml"}) {
		t.Errorf("specification=%v, want [spec/requirements/req.yaml]", document.Paths.Specification)
	}
	if len(document.Paths.Implementation) != 0 {
		t.Errorf("implementation=%v, want empty", document.Paths.Implementation)
	}

	code, stdout, stderr = runCLI(t, "--target", root, "--base", forkPoint)
	if code != exitFailure {
		t.Fatalf("exit=%d, want %d; stderr=%q", code, exitFailure, stderr)
	}
	document = decodeClassification(t, stdout)
	if !document.Mixed {
		t.Fatalf("mixed=false, want true without --pull-request")
	}
}

func TestRunBatchUnionsCleanMultiPRPush(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutput(t, root, "rev-parse", "HEAD")

	git(t, root, "checkout", "-b", "pr-spec")
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "pr 1: specification only")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-spec")

	git(t, root, "checkout", "-b", "pr-impl")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "pr 2: implementation only")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-impl")

	code, stdout, stderr := runCLI(t, "--target", root, "--base", base, "--batch")
	if code != exitOK {
		t.Fatalf("exit=%d, stderr=%q", code, stderr)
	}
	document := decodeClassification(t, stdout)
	if document.Mixed {
		t.Fatalf("mixed=true, want false for two individually clean pull requests")
	}
	if document.Profile != "implementation" {
		t.Errorf("profile=%q, want implementation", document.Profile)
	}
	if !equalStrings(document.Paths.Specification, []string{"spec/requirements/req.yaml"}) {
		t.Errorf("specification=%v, want [spec/requirements/req.yaml]", document.Paths.Specification)
	}
	if !equalStrings(document.Paths.Implementation, []string{"src/main.go"}) {
		t.Errorf("implementation=%v, want [src/main.go]", document.Paths.Implementation)
	}
	if document.Commit != "" {
		t.Errorf("commit=%q, want empty on a successful batch", document.Commit)
	}

	// Without --batch the same range is one monolithic diff and is
	// falsely reported as Mixed.
	code, _, _ = runCLI(t, "--target", root, "--base", base)
	if code != exitFailure {
		t.Fatalf("exit=%d, want %d (same range without --batch should be Mixed)", code, exitFailure)
	}
}

func TestRunBatchFailsOnMixedCommitAndIdentifiesIt(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutput(t, root, "rev-parse", "HEAD")

	git(t, root, "checkout", "-b", "pr-clean")
	writeFile(t, root, "src/clean.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "clean pull request")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-clean")

	git(t, root, "checkout", "-b", "pr-mixed")
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00002\n")
	writeFile(t, root, "src/mixed.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "mixed pull request")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-mixed")
	wantOffending := gitOutput(t, root, "rev-parse", "HEAD")

	code, stdout, stderr := runCLI(t, "--target", root, "--base", base, "--batch")
	if code != exitFailure {
		t.Fatalf("exit=%d, want %d; stderr=%q", code, exitFailure, stderr)
	}
	document := decodeClassification(t, stdout)
	if !document.Mixed {
		t.Fatalf("mixed=false, want true for a batch containing a mixed commit")
	}
	if document.Commit != wantOffending {
		t.Errorf("commit=%q, want %q", document.Commit, wantOffending)
	}
	if !strings.Contains(stderr, wantOffending) {
		t.Errorf("stderr=%q, want it to name the offending commit %s", stderr, wantOffending)
	}
}

func TestRunBatchUsageErrors(t *testing.T) {
	tests := []struct {
		name string
		args []string
		want string
	}{
		{name: "paths with batch", args: []string{"--paths", "src/main.go", "--batch"}, want: "cannot be combined"},
		{name: "batch with pull-request", args: []string{"--target", ".", "--base", "main", "--batch", "--pull-request"}, want: "cannot be combined"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			code, stdout, stderr := runCLI(t, tt.args...)
			if code != exitUsage {
				t.Fatalf("exit=%d, want %d; stderr=%q", code, exitUsage, stderr)
			}
			if stdout != "" {
				t.Errorf("stdout=%q, want empty", stdout)
			}
			if !strings.Contains(stderr, tt.want) {
				t.Errorf("stderr=%q does not contain %q", stderr, tt.want)
			}
		})
	}
}

func TestRunTargetAndBaseSelfComparisonRequiresOptIn(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	code, _, stderr := runCLI(t, "--target", root, "--base", "HEAD")
	if code != exitUsage {
		t.Fatalf("exit=%d, want %d; stderr=%q", code, exitUsage, stderr)
	}
	if !strings.Contains(stderr, "self_comparison") {
		t.Errorf("stderr %q does not name self_comparison", stderr)
	}
}

func TestRunUsageErrors(t *testing.T) {
	tests := []struct {
		name string
		args []string
		want string
	}{
		{name: "missing target", args: []string{"--base", "main"}, want: "--target is required"},
		{name: "missing base", args: []string{"--target", "."}, want: "--base is required"},
		{name: "paths with target", args: []string{"--paths", "src/main.go", "--target", "."}, want: "cannot be combined"},
		{name: "paths with pull-request", args: []string{"--paths", "src/main.go", "--pull-request"}, want: "cannot be combined"},
		{name: "unexpected argument", args: []string{"extra"}, want: "unexpected argument"},
		{name: "unknown flag", args: []string{"--unknown"}, want: "flag provided but not defined"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			code, stdout, stderr := runCLI(t, tt.args...)
			if code != exitUsage {
				t.Fatalf("exit=%d, want %d; stderr=%q", code, exitUsage, stderr)
			}
			if stdout != "" {
				t.Errorf("stdout=%q, want empty", stdout)
			}
			if !strings.Contains(stderr, tt.want) {
				t.Errorf("stderr=%q does not contain %q", stderr, tt.want)
			}
		})
	}
}

func TestRunHelp(t *testing.T) {
	for _, flag := range []string{"--help", "-h"} {
		withSubtest(t, flag, func(t *testing.T) {
			code, stdout, stderr := runCLI(t, flag)
			if code != exitOK {
				t.Fatalf("exit=%d, stderr=%q", code, stderr)
			}
			if !strings.Contains(stdout, "split-gate --target PATH --base REF") {
				t.Errorf("stdout %q does not hold the usage", stdout)
			}
		})
	}
}

func withSubtest(t *testing.T, name string, fn func(t *testing.T)) {
	t.Helper()
	t.Run(name, fn)
}

func equalStrings(got, want []string) bool {
	if len(got) != len(want) {
		return false
	}
	for index := range got {
		if got[index] != want[index] {
			return false
		}
	}
	return true
}

func gitRepo(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	git(t, root, "init", "-b", "main")
	git(t, root, "config", "user.email", "test@example.invalid")
	git(t, root, "config", "user.name", "Test User")
	git(t, root, "config", "commit.gpgsign", "false")
	git(t, root, "commit", "--allow-empty", "-m", "init")
	return root
}

func gitOutput(t *testing.T, root string, args ...string) string {
	t.Helper()
	command := exec.Command("git", append([]string{"-C", root}, args...)...)
	command.Env = append(command.Env,
		"GIT_CONFIG_NOSYSTEM=1",
		"GIT_CONFIG_GLOBAL="+os.DevNull,
		"GIT_CONFIG_SYSTEM="+os.DevNull,
		"GIT_TERMINAL_PROMPT=0",
	)
	output, err := command.Output()
	if err != nil {
		t.Fatalf("git %v failed: %v", args, err)
	}
	return strings.TrimSpace(string(output))
}

func git(t *testing.T, root string, args ...string) {
	t.Helper()
	command := exec.Command("git", append([]string{"-C", root}, args...)...)
	command.Env = append(command.Env,
		"GIT_CONFIG_NOSYSTEM=1",
		"GIT_CONFIG_GLOBAL="+os.DevNull,
		"GIT_CONFIG_SYSTEM="+os.DevNull,
		"GIT_TERMINAL_PROMPT=0",
	)
	if output, err := command.CombinedOutput(); err != nil {
		t.Fatalf("git %v failed: %v\n%s", args, err, output)
	}
}

func writeFile(t *testing.T, root, rel, content string) {
	t.Helper()
	path := filepath.Join(root, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}
