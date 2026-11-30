package splitgate

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/redhat-et/protobot/validator/internal/gitcmd"
)

func TestDecideFailsGateOnMixedPaths(t *testing.T) {
	tests := []struct {
		name  string
		paths []string
	}{
		{
			name:  "specification and implementation",
			paths: []string{"Vision.md", "src/main.go"},
		},
		{
			name:  "specification, implementation, and process",
			paths: []string{"spec/requirements/req.yaml", "src/main.go", "AGENTS.md"},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			decision := Decide(tt.paths)
			if !decision.Mixed {
				t.Fatalf("Decide(%v).Mixed = false, want true", tt.paths)
			}
			if decision.Profile != "" {
				t.Fatalf("Decide(%v).Profile = %q, want zero value on a Mixed decision", tt.paths, decision.Profile)
			}
		})
	}
}

func TestDecideSelectsSpecificationProfile(t *testing.T) {
	tests := []struct {
		name  string
		paths []string
	}{
		{name: "specification only", paths: []string{"Vision.md"}},
		{name: "specification and process", paths: []string{"spec/requirements/req.yaml", "AGENTS.md"}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			decision := Decide(tt.paths)
			if decision.Mixed {
				t.Fatalf("Decide(%v).Mixed = true, want false", tt.paths)
			}
			if decision.Profile != ProfileSpecification {
				t.Fatalf("Decide(%v).Profile = %q, want %q", tt.paths, decision.Profile, ProfileSpecification)
			}
		})
	}
}

func TestDecideSelectsImplementationProfile(t *testing.T) {
	tests := []struct {
		name  string
		paths []string
	}{
		{name: "implementation only", paths: []string{"src/main.go"}},
		{name: "process only, including docs", paths: []string{"AGENTS.md", "docs/overview.md"}},
		{name: "process and implementation", paths: []string{"AGENTS.md", "src/main.go"}},
		{name: "empty diff", paths: nil},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			decision := Decide(tt.paths)
			if decision.Mixed {
				t.Fatalf("Decide(%v).Mixed = true, want false", tt.paths)
			}
			if decision.Profile != ProfileImplementation {
				t.Fatalf("Decide(%v).Profile = %q, want %q", tt.paths, decision.Profile, ProfileImplementation)
			}
		})
	}
}

func TestDecideDeterministic(t *testing.T) {
	paths := []string{"src/main.go", "AGENTS.md", "spec/requirements/req.yaml"}
	first := Decide(paths)
	for i := 0; i < 10; i++ {
		if got := Decide(paths); got != first {
			t.Fatalf("Decide(%v) is not deterministic: run 0 = %+v, run %d = %+v", paths, first, i+1, got)
		}
	}
}

func TestChangedPathsDiffsAgainstMergeBase(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutputSHA(t, root, "HEAD")

	writeFile(t, root, "src/main.go", "package main\n")
	writeFile(t, root, "docs/overview.md", "notes\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "add implementation and docs")

	paths, err := ChangedPaths(root, base)
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if !containsAll(paths, "src/main.go", "docs/overview.md") {
		t.Fatalf("ChangedPaths = %v, want src/main.go and docs/overview.md", paths)
	}
	if containsAny(paths, "spec/requirements/req.yaml", "README.md") {
		t.Fatalf("ChangedPaths = %v, should not include unchanged base paths", paths)
	}
}

func TestChangedPathsDisablesRenameDetection(t *testing.T) {
	root := gitRepo(t)
	// Content large and distinctive enough that Git's default similarity
	// heuristic would otherwise pair the old and new path as one rename.
	content := strings.Repeat("the quick brown fox jumps over the lazy dog\n", 200)
	writeFile(t, root, "Vision.md", content)
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutputSHA(t, root, "HEAD")

	mustMkdirAll(t, root, "src")
	git(t, root, "mv", "Vision.md", "src/Vision.md")
	git(t, root, "commit", "-m", "move vision doc into src")

	paths, err := ChangedPaths(root, base)
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if !containsAll(paths, "Vision.md", "src/Vision.md") {
		t.Fatalf("ChangedPaths = %v, want both Vision.md and src/Vision.md reported separately (no rename pairing)", paths)
	}
}

func TestChangedPathsUnknownBase(t *testing.T) {
	root := gitRepo(t)
	if _, err := ChangedPaths(root, "not-a-ref"); err == nil {
		t.Fatal("expected error for unknown base ref")
	}
}

func TestChangedPathsEmptyBase(t *testing.T) {
	root := gitRepo(t)
	if _, err := ChangedPaths(root, "   "); err == nil {
		t.Fatal("expected error for blank base ref")
	}
}

func TestChangedPathsNonGitTarget(t *testing.T) {
	if _, err := ChangedPaths(t.TempDir(), "HEAD"); err == nil {
		t.Fatal("expected error for non-git target")
	}
}

func TestChangedPathsNoChanges(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutputSHA(t, root, "HEAD")

	paths, err := ChangedPaths(root, base)
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if len(paths) != 0 {
		t.Fatalf("ChangedPaths = %v, want no changes", paths)
	}
}

func TestEvaluateFailsGateEndToEnd(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutputSHA(t, root, "HEAD")

	writeFile(t, root, "Vision.md", "# Vision\n")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "mix specification and implementation")

	decision, err := Evaluate(root, base)
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if !decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = false, want true for a mixed diff")
	}
}

func TestEvaluateDetectsMixedAcrossRenameBoundary(t *testing.T) {
	root := gitRepo(t)
	content := strings.Repeat("the quick brown fox jumps over the lazy dog\n", 200)
	writeFile(t, root, "Vision.md", content)
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutputSHA(t, root, "HEAD")

	mustMkdirAll(t, root, "src")
	git(t, root, "mv", "Vision.md", "src/Vision.md")
	git(t, root, "commit", "-m", "move vision doc into src")

	decision, err := Evaluate(root, base)
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if !decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = false, want true for a rename across the Specification/Implementation boundary")
	}
	if decision.Profile != "" {
		t.Fatalf("Evaluate(...).Profile = %q, want zero value on a Mixed decision", decision.Profile)
	}
}

func TestEvaluateSelectsSpecificationProfileEndToEnd(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutputSHA(t, root, "HEAD")

	writeFile(t, root, "Vision.md", "# Vision\n")
	writeFile(t, root, "AGENTS.md", "# Agents\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "specification plus process")

	decision, err := Evaluate(root, base)
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = true, want false")
	}
	if decision.Profile != ProfileSpecification {
		t.Fatalf("Evaluate(...).Profile = %q, want %q", decision.Profile, ProfileSpecification)
	}
}

func TestEvaluateSelectsImplementationProfileEndToEnd(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitOutputSHA(t, root, "HEAD")

	writeFile(t, root, "docs/overview.md", "notes\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "process-only (docs) diff")

	decision, err := Evaluate(root, base)
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = true, want false")
	}
	if decision.Profile != ProfileImplementation {
		t.Fatalf("Evaluate(...).Profile = %q, want %q", decision.Profile, ProfileImplementation)
	}
}

func containsAll(haystack []string, wants ...string) bool {
	for _, want := range wants {
		if !containsAny(haystack, want) {
			return false
		}
	}
	return true
}

func containsAny(haystack []string, wants ...string) bool {
	for _, item := range haystack {
		for _, want := range wants {
			if item == want {
				return true
			}
		}
	}
	return false
}

func gitOutputSHA(t *testing.T, root string, ref string) string {
	t.Helper()
	command := gitcmd.Command("-C", root, "rev-parse", ref)
	output, err := command.Output()
	if err != nil {
		t.Fatalf("rev-parse %s failed: %v", ref, err)
	}
	return strings.TrimSpace(string(output))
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

func git(t *testing.T, root string, args ...string) {
	t.Helper()
	command := gitcmd.Command(append([]string{"-C", root}, args...)...)
	command.Env = append(command.Env, "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null", "GIT_TERMINAL_PROMPT=0")
	if output, err := command.CombinedOutput(); err != nil {
		t.Fatalf("git %v failed: %v\n%s", args, err, output)
	}
}

func mustMkdirAll(t *testing.T, root, rel string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Join(root, filepath.FromSlash(rel)), 0o755); err != nil {
		t.Fatal(err)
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
