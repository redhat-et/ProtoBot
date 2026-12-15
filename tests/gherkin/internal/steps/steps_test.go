package steps

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"testing"
)

// stepRegistration records one step pattern registered via
// ctx.Given/When/Then/Step and the file and line that registered it.
type stepRegistration struct {
	pattern string
	file    string
	line    int
}

// registrationMethods lists the godog.ScenarioContext methods that
// register a step pattern as their first argument.
var registrationMethods = map[string]bool{
	"Given": true,
	"When":  true,
	"Then":  true,
	"Step":  true,
}

// collectStepPatterns parses every non-test Go source file in dir and
// returns the step pattern registered by each ctx.Given/When/Then/Step
// call it finds, in file-then-position order. It does not inspect
// _test.go files, so this file's own fixtures are never collected.
func collectStepPatterns(dir string) ([]stepRegistration, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("read dir %s: %w", dir, err)
	}

	var files []string
	for _, entry := range entries {
		name := entry.Name()
		if entry.IsDir() || !strings.HasSuffix(name, ".go") || strings.HasSuffix(name, "_test.go") {
			continue
		}
		files = append(files, name)
	}
	sort.Strings(files)

	var registrations []stepRegistration
	fset := token.NewFileSet()
	for _, name := range files {
		path := filepath.Join(dir, name)
		src, err := os.ReadFile(path)
		if err != nil {
			return nil, fmt.Errorf("read %s: %w", path, err)
		}
		file, err := parser.ParseFile(fset, path, src, 0)
		if err != nil {
			return nil, fmt.Errorf("parse %s: %w", path, err)
		}
		registrations = append(registrations, findStepRegistrations(fset, file, name)...)
	}
	return registrations, nil
}

// findStepRegistrations walks file's AST looking for calls of the form
// ctx.Given(pattern, ...), ctx.When(pattern, ...), ctx.Then(pattern, ...),
// or ctx.Step(pattern, ...) whose first argument is a string literal, and
// returns the pattern each one registers.
func findStepRegistrations(fset *token.FileSet, file *ast.File, name string) []stepRegistration {
	var found []stepRegistration
	ast.Inspect(file, func(n ast.Node) bool {
		call, ok := n.(*ast.CallExpr)
		if !ok {
			return true
		}
		sel, ok := call.Fun.(*ast.SelectorExpr)
		if !ok || !registrationMethods[sel.Sel.Name] || len(call.Args) == 0 {
			return true
		}
		lit, ok := call.Args[0].(*ast.BasicLit)
		if !ok || lit.Kind != token.STRING {
			return true
		}
		pattern, err := strconv.Unquote(lit.Value)
		if err != nil {
			return true
		}
		pos := fset.Position(lit.Pos())
		found = append(found, stepRegistration{pattern: pattern, file: name, line: pos.Line})
		return true
	})
	return found
}

// validateStepPatterns checks that every registered pattern compiles as a
// regular expression, is anchored with ^ and $, and is registered only
// once across the collected files. It returns one diagnostic string per
// problem found, naming the offending pattern and its registration
// location(s).
func validateStepPatterns(registrations []stepRegistration) []string {
	var problems []string
	byPattern := make(map[string][]stepRegistration)

	for _, r := range registrations {
		byPattern[r.pattern] = append(byPattern[r.pattern], r)
		problems = append(problems, checkPattern(r)...)
	}

	problems = append(problems, duplicateProblems(byPattern)...)
	return problems
}

// checkPattern reports regex-compilation and anchoring problems for a
// single registration.
func checkPattern(r stepRegistration) []string {
	var problems []string
	if _, err := regexp.Compile(r.pattern); err != nil {
		problems = append(problems, fmt.Sprintf(
			"%s:%d: pattern %q does not compile as a regular expression: %s",
			r.file, r.line, r.pattern, err))
	}
	if !strings.HasPrefix(r.pattern, "^") || !strings.HasSuffix(r.pattern, "$") {
		problems = append(problems, fmt.Sprintf(
			"%s:%d: pattern %q is not anchored with ^ and $",
			r.file, r.line, r.pattern))
	}
	return problems
}

// duplicateProblems reports every pattern registered more than once,
// naming all of its registration locations.
func duplicateProblems(byPattern map[string][]stepRegistration) []string {
	patterns := make([]string, 0, len(byPattern))
	for p := range byPattern {
		patterns = append(patterns, p)
	}
	sort.Strings(patterns)

	var problems []string
	for _, p := range patterns {
		locs := byPattern[p]
		if len(locs) < 2 {
			continue
		}
		where := make([]string, len(locs))
		for i, loc := range locs {
			where[i] = fmt.Sprintf("%s:%d", loc.file, loc.line)
		}
		problems = append(problems, fmt.Sprintf(
			"duplicate step pattern %q registered in: %s", p, strings.Join(where, ", ")))
	}
	return problems
}

// TestStepPatternsAreValidAnchoredAndUnique inspects every step
// definition file in this package and fails if any registered pattern
// does not compile as a regular expression, is missing its ^ or $
// anchors, or collides with another pattern registered elsewhere in the
// package. This is the regression guard for the duplicate
// `^the validator exits with a failure$` registration across
// validator_comparison_steps.go and schema_steps.go (issue #1197).
func TestStepPatternsAreValidAnchoredAndUnique(t *testing.T) {
	registrations, err := collectStepPatterns(".")
	if err != nil {
		t.Fatalf("collectStepPatterns: %s", err)
	}
	if len(registrations) == 0 {
		t.Fatalf("collectStepPatterns found no registered step patterns")
	}
	for _, problem := range validateStepPatterns(registrations) {
		t.Error(problem)
	}
}

// TestValidateStepPatternsDetectsDuplicatesAndUnanchoredPatterns is a
// mutation/negative-control test: it feeds validateStepPatterns a
// synthetic set of registrations containing a duplicate pattern, an
// unanchored pattern, and an invalid regular expression, and checks that
// each is flagged while a valid, unique, anchored pattern is not.
func TestValidateStepPatternsDetectsDuplicatesAndUnanchoredPatterns(t *testing.T) {
	registrations := []stepRegistration{
		{pattern: `^a valid step$`, file: "a.go", line: 1},
		{pattern: `^a duplicated step$`, file: "a.go", line: 2},
		{pattern: `^a duplicated step$`, file: "b.go", line: 5},
		{pattern: `an unanchored step$`, file: "a.go", line: 3},
		{pattern: `^an invalid regex ([$`, file: "a.go", line: 4},
	}

	problems := validateStepPatterns(registrations)

	assertContains := func(substr string) {
		t.Helper()
		for _, p := range problems {
			if strings.Contains(p, substr) {
				return
			}
		}
		t.Errorf("expected a problem containing %q, got: %v", substr, problems)
	}

	assertContains(`duplicate step pattern "^a duplicated step$" registered in: a.go:2, b.go:5`)
	assertContains(`"an unanchored step$" is not anchored`)
	assertContains(`does not compile as a regular expression`)

	for _, p := range problems {
		if strings.Contains(p, `"^a valid step$"`) {
			t.Errorf("valid, unique, anchored pattern incorrectly flagged: %s", p)
		}
	}
}

// TestCollectStepPatternsFindsAllRegistrationMethodsAndIgnoresTestFiles
// writes a fixture step file and a fixture _test.go file into a temporary
// directory and checks that collectStepPatterns extracts the pattern
// registered by each of ctx.Given, ctx.When, ctx.Then, and ctx.Step, and
// does not inspect _test.go files.
func TestCollectStepPatternsFindsAllRegistrationMethodsAndIgnoresTestFiles(t *testing.T) {
	dir := t.TempDir()
	writeStepFixtureFile(t, dir, "fixture_steps.go", `package steps

import "github.com/cucumber/godog"

func registerFixtureSteps(ctx *godog.ScenarioContext) {
	ctx.Given(`+"`^a fixture given$`"+`, noopFixtureStep)
	ctx.When(`+"`^a fixture when$`"+`, noopFixtureStep)
	ctx.Then(`+"`^a fixture then$`"+`, noopFixtureStep)
	ctx.Step(`+"`^a fixture step$`"+`, noopFixtureStep)
}

func noopFixtureStep() error { return nil }
`)
	writeStepFixtureFile(t, dir, "fixture_steps_test.go", `package steps

func unusedFixtureHelper() {}
`)

	registrations, err := collectStepPatterns(dir)
	if err != nil {
		t.Fatalf("collectStepPatterns: %s", err)
	}

	got := make(map[string]bool, len(registrations))
	for _, r := range registrations {
		got[r.pattern] = true
		if r.file != "fixture_steps.go" {
			t.Errorf("pattern %q attributed to unexpected file %q, want fixture_steps.go", r.pattern, r.file)
		}
	}
	for _, want := range []string{
		`^a fixture given$`, `^a fixture when$`, `^a fixture then$`, `^a fixture step$`,
	} {
		if !got[want] {
			t.Errorf("collectStepPatterns missed pattern %q", want)
		}
	}
	if len(registrations) != 4 {
		t.Errorf("collectStepPatterns returned %d registrations (likely inspected fixture_steps_test.go): %v",
			len(registrations), registrations)
	}
}

func writeStepFixtureFile(t *testing.T, dir, name, content string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644); err != nil {
		t.Fatalf("write %s: %s", name, err)
	}
}
