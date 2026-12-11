package gitcmd

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
)

func TestGitEnvironScrubsRedirectsAndDisablesReplaceRefs(t *testing.T) {
	env := Environ([]string{
		"PATH=/usr/bin",
		"GIT_DIR=/other",
		"GIT_WORK_TREE=/other",
		"GIT_NO_REPLACE_OBJECTS=0",
		"GIT_SSH=/custom/ssh",
		"GIT_SSH_COMMAND=ssh -i id_rsa",
		"LC_ALL=en_US.UTF-8",
		"GIT_CONFIG=/custom/gitconfig",
		"GIT_CONFIG_GLOBAL=/custom/global",
		"GIT_CONFIG_SYSTEM=/custom/system",
		"GIT_CONFIG_COUNT=1",
		"GIT_CONFIG_KEY_0=core.hooksPath",
		"GIT_CONFIG_VALUE_0=/tmp/hooks",
		"GIT_SSH=/usr/bin/ssh",
		"GIT_SSH_COMMAND=ssh -v",
		"GIT_PROXY_COMMAND=none",
		"GIT_ALLOW_PROTOCOL=http",
		"GIT_ASKPASS=/usr/bin/askpass",
	})
	if !slices.Contains(env, "PATH=/usr/bin") {
		t.Fatalf("PATH was stripped: %q", env)
	}
	for _, banned := range []string{
		"GIT_DIR=/other",
		"GIT_WORK_TREE=/other",
		"GIT_NO_REPLACE_OBJECTS=0",
		"GIT_SSH=/custom/ssh",
		"GIT_SSH_COMMAND=ssh -i id_rsa",
		"LC_ALL=en_US.UTF-8",
		"GIT_CONFIG=/custom/gitconfig",
		"GIT_CONFIG_GLOBAL=/custom/global",
		"GIT_CONFIG_SYSTEM=/custom/system",
		"GIT_CONFIG_COUNT=1",
		"GIT_CONFIG_KEY_0=core.hooksPath",
		"GIT_CONFIG_VALUE_0=/tmp/hooks",
		"GIT_SSH=/usr/bin/ssh",
		"GIT_SSH_COMMAND=ssh -v",
		"GIT_PROXY_COMMAND=none",
		"GIT_ALLOW_PROTOCOL=http",
		"GIT_ASKPASS=/usr/bin/askpass",
	} {
		if slices.Contains(env, banned) {
			t.Fatalf("env still has %s: %q", banned, env)
		}
	}
	for _, fixed := range []string{
		"LC_ALL=C",
		"LANGUAGE=",
		"GIT_OPTIONAL_LOCKS=0",
		"GIT_NO_REPLACE_OBJECTS=1",
		"GIT_NO_LAZY_FETCH=1",
		"GIT_TERMINAL_PROMPT=0",
		"SSH_ASKPASS_REQUIRE=never",
		"GIT_CONFIG_NOSYSTEM=1",
		"GIT_CONFIG_GLOBAL=" + os.DevNull,
	} {
		if !slices.Contains(env, fixed) {
			t.Fatalf("env missing %s: %q", fixed, env)
		}
	}
}

func TestEnvironStripsGitConfigAndSetsNoSystem(t *testing.T) {
	input := []string{
		"PATH=/usr/bin",
		"GIT_CONFIG=/custom/gitconfig",
		"GIT_CONFIG_GLOBAL=/custom/global",
		"GIT_CONFIG_SYSTEM=/custom/system",
	}
	env := Environ(input)
	for _, entry := range env {
		if strings.HasPrefix(entry, "GIT_CONFIG=") ||
			strings.HasPrefix(entry, "GIT_CONFIG_SYSTEM=") {
			t.Errorf("expected %q to be stripped from environment", entry)
		}
		if entry == "GIT_CONFIG_GLOBAL=/custom/global" {
			t.Errorf("expected parent GIT_CONFIG_GLOBAL to be stripped from environment")
		}
	}
	if !slices.Contains(env, "GIT_CONFIG_NOSYSTEM=1") {
		t.Errorf("expected GIT_CONFIG_NOSYSTEM=1 to be present in environment")
	}
	if !slices.Contains(env, "GIT_CONFIG_GLOBAL="+os.DevNull) {
		t.Errorf("expected GIT_CONFIG_GLOBAL=%s to be present in environment", os.DevNull)
	}
}

func TestGitCommandIgnoresHostileParentGitConfigGlobal(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)

	baselineRevParse := runTestGit(t, root, "rev-parse", "HEAD")
	baselineLsTree := runTestGit(t, root, "ls-tree", "HEAD")

	configDir := t.TempDir()
	includedConfig := filepath.Join(configDir, "included.gitconfig")
	if err := os.WriteFile(includedConfig, []byte("[alias]\n\tincluded-alias = rev-parse HEAD\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	hostileConfig := filepath.Join(configDir, "hostile.gitconfig")
	hostileContent := fmt.Sprintf("[alias]\n\thostile-alias = rev-parse HEAD\n[include]\n\tpath = %s\n", includedConfig)
	if err := os.WriteFile(hostileConfig, []byte(hostileContent), 0o600); err != nil {
		t.Fatal(err)
	}

	fakeHome := filepath.Join(configDir, "home")
	if err := os.MkdirAll(fakeHome, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(fakeHome, ".gitconfig"), []byte("[alias]\n\thome-alias = rev-parse HEAD\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	t.Setenv("GIT_CONFIG_GLOBAL", hostileConfig)
	t.Setenv("HOME", fakeHome)

	gotRevParse := runTestGit(t, root, "rev-parse", "HEAD")
	if gotRevParse != baselineRevParse {
		t.Fatalf("rev-parse output changed with hostile GIT_CONFIG_GLOBAL: got %q, want %q", gotRevParse, baselineRevParse)
	}
	gotLsTree := runTestGit(t, root, "ls-tree", "HEAD")
	if gotLsTree != baselineLsTree {
		t.Fatalf("ls-tree output changed with hostile GIT_CONFIG_GLOBAL: got %q, want %q", gotLsTree, baselineLsTree)
	}

	for _, alias := range []string{"hostile-alias", "included-alias", "home-alias"} {
		cmd := Command("-C", root, alias)
		out, err := cmd.CombinedOutput()
		if err == nil {
			t.Fatalf("expected git %s to fail due to global config isolation, but it succeeded: %s", alias, out)
		}
	}
}

func initTestGitRepo(t *testing.T, root string) {
	t.Helper()
	runTestGit(t, root, "init", "-b", "main")
	runTestGit(t, root, "config", "user.email", "test@example.invalid")
	runTestGit(t, root, "config", "user.name", "Test User")
	runTestGit(t, root, "config", "commit.gpgsign", "false")
	runTestGit(t, root, "commit", "--allow-empty", "-m", "init")
}

func runTestGit(t *testing.T, root string, args ...string) string {
	t.Helper()
	cmd := Command(append([]string{"-C", root}, args...)...)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v failed: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func TestOutputAndResolveCommit(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)

	out, err := Output(root, "rev-parse", "HEAD")
	if err != nil {
		t.Fatalf("Output failed: %v", err)
	}
	headSHA := strings.TrimSpace(string(out))
	if len(headSHA) == 0 {
		t.Fatal("empty SHA from Output")
	}

	commit, err := ResolveCommit(root, "HEAD")
	if err != nil {
		t.Fatalf("ResolveCommit(HEAD) failed: %v", err)
	}
	if commit != headSHA {
		t.Fatalf("ResolveCommit = %q, want %q", commit, headSHA)
	}

	if _, err := ResolveCommit(root, "nonexistent-ref"); err == nil {
		t.Fatal("expected error resolving nonexistent ref")
	}

	if _, err := Output(root, "not-a-git-command"); err == nil {
		t.Fatal("expected error running invalid git command")
	}
}

func TestGitOutputRejectsUnknownRef(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)
	if _, err := ResolveCommit(root, strings.Repeat("a", 40)); err == nil {
		t.Fatal("expected unknown SHA to fail")
	}
}

func TestGitOutputCapturesStderrOnFailure(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)
	_, err := Output(root, "ls-tree", strings.Repeat("a", 40), "spec")
	if err == nil {
		t.Fatal("expected error from Output on invalid commit")
	}
	if !strings.Contains(err.Error(), "fatal:") {
		t.Fatalf("expected error to contain Git stderr diagnostics, got: %v", err)
	}
}

func TestResolveCommitUnknownRefIncludesGitStderr(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)
	_, err := ResolveCommit(root, "not-a-ref")
	if err == nil {
		t.Fatal("expected error for unknown ref")
	}
	if !strings.Contains(err.Error(), "Needed a single revision") {
		t.Fatalf("err=%v, want Git stderr diagnostic text", err)
	}
}

func TestParentHashesRootCommitReturnsEmptySlice(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)

	parents, err := ParentHashes(root, "HEAD")
	if err != nil {
		t.Fatalf("ParentHashes(HEAD) failed: %v", err)
	}
	if len(parents) != 0 {
		t.Fatalf("ParentHashes(root commit) = %v, want empty slice", parents)
	}
}

func TestParentHashesPlainCommitReturnsOneParent(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)
	firstCommit := runTestGit(t, root, "rev-parse", "HEAD")
	runTestGit(t, root, "commit", "--allow-empty", "-m", "second")
	secondCommit := runTestGit(t, root, "rev-parse", "HEAD")

	parents, err := ParentHashes(root, secondCommit)
	if err != nil {
		t.Fatalf("ParentHashes(%s) failed: %v", secondCommit, err)
	}
	if len(parents) != 1 || parents[0] != firstCommit {
		t.Fatalf("ParentHashes(plain commit) = %v, want [%s]", parents, firstCommit)
	}
}

func TestParentHashesMergeCommitReturnsBothParents(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)
	mainCommit := runTestGit(t, root, "rev-parse", "HEAD")

	runTestGit(t, root, "checkout", "-b", "feature")
	runTestGit(t, root, "commit", "--allow-empty", "-m", "feature work")
	featureCommit := runTestGit(t, root, "rev-parse", "HEAD")

	runTestGit(t, root, "checkout", "main")
	runTestGit(t, root, "merge", "--no-ff", "-m", "merge feature", "feature")
	mergeCommit := runTestGit(t, root, "rev-parse", "HEAD")

	parents, err := ParentHashes(root, mergeCommit)
	if err != nil {
		t.Fatalf("ParentHashes(%s) failed: %v", mergeCommit, err)
	}
	if len(parents) != 2 || parents[0] != mainCommit || parents[1] != featureCommit {
		t.Fatalf("ParentHashes(merge commit) = %v, want [%s %s]", parents, mainCommit, featureCommit)
	}
}

func TestParentHashesUnresolvableCommitErrors(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)

	if _, err := ParentHashes(root, strings.Repeat("a", 40)); err == nil {
		t.Fatal("ParentHashes(unresolvable commit): expected error, got nil")
	}
}

func TestRequireCheckoutRoot(t *testing.T) {
	root := t.TempDir()
	initTestGitRepo(t, root)

	if err := RequireCheckoutRoot(root); err != nil {
		t.Fatalf("RequireCheckoutRoot(root) failed: %v", err)
	}

	sub := filepath.Join(root, "subdir")
	if err := os.MkdirAll(sub, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := RequireCheckoutRoot(sub); err == nil {
		t.Fatal("expected error for subdirectory of git checkout")
	} else if !strings.Contains(err.Error(), "not the root of a git checkout") {
		t.Fatalf("unexpected error message: %v", err)
	}

	nonGit := t.TempDir()
	if err := RequireCheckoutRoot(nonGit); err == nil {
		t.Fatal("expected error for non-git directory")
	} else if !strings.Contains(err.Error(), "not a git checkout") {
		t.Fatalf("unexpected error message: %v", err)
	}
}

func TestGitCommandPrependsIsolationArgs(t *testing.T) {
	cmd := Command("-C", "/repo", "status")
	want := []string{
		"git",
		"--no-replace-objects",
		"-c", "core.hooksPath=" + os.DevNull,
		"-c", "core.fsmonitor=false",
		"-c", "submodule.recurse=false",
		"-c", "protocol.file.allow=never",
		"-C", "/repo",
		"status",
	}
	if !slices.Equal(cmd.Args, want) {
		t.Fatalf("Args = %q, want %q", cmd.Args, want)
	}
	if !slices.Contains(cmd.Env, "GIT_NO_REPLACE_OBJECTS=1") {
		t.Fatalf("Env missing GIT_NO_REPLACE_OBJECTS=1: %q", cmd.Env)
	}
}

func TestGitInvocationsUseManagedRunner(t *testing.T) {
	_, file, _, ok := runtime.Caller(0)
	if !ok {
		t.Fatal("runtime.Caller failed")
	}
	assertNoUnmanagedGitCommands(t, filepath.Clean(filepath.Join(filepath.Dir(file), "..", "..")))
}

func assertNoUnmanagedGitCommands(t *testing.T, root string) {
	t.Helper()
	fset := token.NewFileSet()
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			switch d.Name() {
			case "testdata", "vendor", ".git":
				return fs.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		rel, err := filepath.Rel(root, path)
		if err != nil {
			return err
		}
		if hasPathSegment(rel, "testing") {
			return nil
		}
		base := filepath.Base(path)
		if base == "git.go" || base == "gitx.go" {
			return nil
		}
		file, err := parser.ParseFile(fset, path, nil, 0)
		if err != nil {
			return err
		}
		ast.Inspect(file, func(node ast.Node) bool {
			call, ok := node.(*ast.CallExpr)
			if !ok {
				return true
			}
			sel, ok := call.Fun.(*ast.SelectorExpr)
			if !ok {
				return true
			}
			pkg, ok := sel.X.(*ast.Ident)
			if !ok || pkg.Name != "exec" || (sel.Sel.Name != "Command" && sel.Sel.Name != "CommandContext") {
				return true
			}
			if len(call.Args) == 0 {
				return true
			}
			lit, ok := call.Args[0].(*ast.BasicLit)
			if !ok || lit.Kind != token.STRING || lit.Value != `"git"` {
				return true
			}
			t.Errorf("%s: unmanaged exec.%s(\"git\")", fset.Position(call.Pos()), sel.Sel.Name)
			return true
		})
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

func hasPathSegment(rel, name string) bool {
	for _, segment := range strings.Split(rel, string(filepath.Separator)) {
		if segment == name {
			return true
		}
	}
	return false
}
