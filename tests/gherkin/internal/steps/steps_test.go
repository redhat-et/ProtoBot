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
// collectStepPatterns also returns one diagnostic string for every
// registration call whose first argument could not be resolved as a
// string literal, so a constant, variable, or helper-call pattern is
// never silently dropped instead of checked.
func collectStepPatterns(dir string) ([]stepRegistration, []string, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, nil, fmt.Errorf("read dir %s: %w", dir, err)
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
	var diagnostics []string
	fset := token.NewFileSet()
	for _, name := range files {
		path := filepath.Join(dir, name)
		src, err := os.ReadFile(path)
		if err != nil {
			return nil, nil, fmt.Errorf("read %s: %w", path, err)
		}
		file, err := parser.ParseFile(fset, path, src, 0)
		if err != nil {
			return nil, nil, fmt.Errorf("parse %s: %w", path, err)
		}
		regs, diags := findStepRegistrations(fset, file, name)
		registrations = append(registrations, regs...)
		diagnostics = append(diagnostics, diags...)
	}
	return registrations, diagnostics, nil
}

// findStepRegistrations walks file's AST looking for calls of the form
// ctx.Given(pattern, ...), ctx.When(pattern, ...), ctx.Then(pattern, ...),
// or ctx.Step(pattern, ...). When the first argument is a string
// literal, it returns the pattern it registers. When the first argument
// is anything else (an identifier, constant, or function call), it
// fails closed: it records a diagnostic naming the file, line,
// registration method, and argument type instead of silently skipping
// the registration. A skipped registration would never be checked for
// valid regex compilation or ^...$ anchoring, and would be excluded
// from the uniqueness map, letting a duplicate step pattern hidden
// behind a constant or helper function bypass this guard and surface
// only at runtime as godog.ErrAmbiguous in the merge queue (issue
// #1220).
func findStepRegistrations(fset *token.FileSet, file *ast.File, name string) ([]stepRegistration, []string) {
	var found []stepRegistration
	var diagnostics []string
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
			diagnostics = append(diagnostics, fmt.Sprintf(
				"%s:%d: %s() step pattern must be a string literal, got %T",
				name, fset.Position(call.Args[0].Pos()).Line, sel.Sel.Name, call.Args[0]))
			return true
		}
		pattern, err := strconv.Unquote(lit.Value)
		if err != nil {
			diagnostics = append(diagnostics, fmt.Sprintf(
				"%s:%d: %s() step pattern literal could not be unquoted: %s",
				name, fset.Position(lit.Pos()).Line, sel.Sel.Name, err))
			return true
		}
		pos := fset.Position(lit.Pos())
		found = append(found, stepRegistration{pattern: pattern, file: name, line: pos.Line})
		return true
	})
	return found, diagnostics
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
	registrations, diagnostics, err := collectStepPatterns(".")
	if err != nil {
		t.Fatalf("collectStepPatterns: %s", err)
	}
	for _, diagnostic := range diagnostics {
		t.Error(diagnostic)
	}
	if len(registrations) == 0 {
		t.Fatalf("collectStepPatterns found no registered step patterns")
	}
	for _, problem := range validateStepPatterns(registrations) {
		t.Error(problem)
	}
}

// featureStepKeywords are the Gherkin keywords that prefix a scenario
// step line. parseFeatureStepLines strips them, leaving the step's text
// so it can be tested against a registered step pattern's regex.
var featureStepKeywords = []string{"Given ", "When ", "Then ", "And ", "But "}

// extractFeatureStepLines reads every .feature file in dir and returns
// the text of every Gherkin scenario step line found, with its leading
// keyword stripped.
func extractFeatureStepLines(dir string) ([]string, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("read dir %s: %w", dir, err)
	}

	var lines []string
	for _, entry := range entries {
		name := entry.Name()
		if entry.IsDir() || !strings.HasSuffix(name, ".feature") {
			continue
		}
		path := filepath.Join(dir, name)
		content, err := os.ReadFile(path)
		if err != nil {
			return nil, fmt.Errorf("read %s: %w", path, err)
		}
		lines = append(lines, parseFeatureStepLines(string(content))...)
	}
	return lines, nil
}

// stripStepKeyword returns the step text without its leading Gherkin
// keyword if trimmed begins with one, or ("", false) otherwise.
func stripStepKeyword(trimmed string) (string, bool) {
	for _, kw := range featureStepKeywords {
		if strings.HasPrefix(trimmed, kw) {
			return strings.TrimPrefix(trimmed, kw), true
		}
	}
	return "", false
}

// isScenarioOutlineStart reports whether line begins a Scenario Outline
// or Scenario Template block.
func isScenarioOutlineStart(line string) bool {
	return strings.HasPrefix(line, "Scenario Outline:") ||
		strings.HasPrefix(line, "Scenario Template:")
}

// isNonOutlineBlockStart reports whether line begins a non-outline Gherkin
// section that closes any preceding Scenario Outline.
func isNonOutlineBlockStart(line string) bool {
	return strings.HasPrefix(line, "Scenario:") ||
		strings.HasPrefix(line, "Example:") ||
		strings.HasPrefix(line, "Background:") ||
		strings.HasPrefix(line, "Rule:") ||
		strings.HasPrefix(line, "Feature:")
}

// isExamplesStart reports whether line begins an Examples or Scenarios table.
func isExamplesStart(line string) bool {
	return strings.HasPrefix(line, "Examples:") ||
		strings.HasPrefix(line, "Scenarios:")
}

// parseTableRow parses a pipe-delimited Gherkin table row into trimmed cell values.
func parseTableRow(line string) []string {
	if !strings.HasPrefix(line, "|") || !strings.HasSuffix(line, "|") {
		return nil
	}
	parts := strings.Split(line, "|")
	if len(parts) < 2 {
		return nil
	}
	var cells []string
	for _, p := range parts[1 : len(parts)-1] {
		cells = append(cells, strings.TrimSpace(p))
	}
	return cells
}

// substituteParams replaces each <header> in step with the corresponding row cell value.
func substituteParams(step string, headers []string, values []string) string {
	result := step
	for i, h := range headers {
		if i < len(values) {
			result = strings.ReplaceAll(result, "<"+h+">", values[i])
		}
	}
	return result
}

type outlineState struct {
	active            bool
	inExamples        bool
	steps             []string
	headers           []string
	examplesProcessed int
}

func (o *outlineState) reset(active bool) {
	o.active = active
	o.inExamples = false
	o.steps = nil
	o.headers = nil
	o.examplesProcessed = 0
}

func (o *outlineState) handleExamplesRow(cells []string) []string {
	if o.headers == nil {
		o.headers = cells
		return nil
	}
	o.examplesProcessed++
	var expanded []string
	for _, template := range o.steps {
		expanded = append(expanded, substituteParams(template, o.headers, cells))
	}
	return expanded
}

func (o *outlineState) flush(steps *[]string) {
	if o.active && o.examplesProcessed == 0 {
		*steps = append(*steps, o.steps...)
	}
}

func (o *outlineState) handleBlockStart(trimmed string, steps *[]string) bool {
	if isScenarioOutlineStart(trimmed) {
		o.flush(steps)
		o.reset(true)
		return true
	}
	if isNonOutlineBlockStart(trimmed) {
		o.flush(steps)
		o.reset(false)
		return true
	}
	if isExamplesStart(trimmed) {
		if o.active {
			o.inExamples = true
			o.headers = nil
		}
		return true
	}
	return false
}

func (o *outlineState) handleExamples(trimmed string, steps *[]string) bool {
	if !o.active || !o.inExamples {
		return false
	}
	if cells := parseTableRow(trimmed); cells != nil {
		*steps = append(*steps, o.handleExamplesRow(cells)...)
		return true
	}
	o.inExamples = false
	return false
}

func (o *outlineState) recordStep(trimmed string, steps *[]string) {
	stepText, ok := stripStepKeyword(trimmed)
	if !ok {
		return
	}
	if o.active {
		o.steps = append(o.steps, stepText)
	} else {
		*steps = append(*steps, stepText)
	}
}

func shouldSkipFeatureLine(trimmed string, inDocString *bool) bool {
	if trimmed == `"""` {
		*inDocString = !*inDocString
		return true
	}
	return *inDocString || trimmed == "" || strings.HasPrefix(trimmed, "#")
}

// parseFeatureStepLines returns the text of every Gherkin scenario step
// line in content, with its leading Given/When/Then/And/But keyword
// stripped. Lines inside a """ doc string block are skipped: they are
// step argument content (for example, a requirement record body), not
// step text, and would otherwise be matched against step patterns they
// were never meant to satisfy. For Scenario Outlines, each step line is
// expanded by substituting each Examples row into its <param> placeholders.
func parseFeatureStepLines(content string) []string {
	var steps []string
	var outline outlineState
	inDocString := false

	for _, rawLine := range strings.Split(content, "\n") {
		trimmed := strings.TrimSpace(rawLine)
		if shouldSkipFeatureLine(trimmed, &inDocString) {
			continue
		}
		if outline.handleBlockStart(trimmed, &steps) {
			continue
		}
		if outline.handleExamples(trimmed, &steps) {
			continue
		}
		outline.recordStep(trimmed, &steps)
	}

	outline.flush(&steps)
	return steps
}

// unreferencedStepProblems reports one diagnostic for every registration
// whose compiled pattern matches none of the given feature step lines.
// A registered pattern that cannot compile is skipped here; checkPattern
// already reports that problem, and a pattern that does not compile
// cannot be meaningfully tested for feature-file references.
func unreferencedStepProblems(registrations []stepRegistration, featureLines []string) []string {
	var problems []string
	for _, r := range registrations {
		re, err := regexp.Compile(r.pattern)
		if err != nil {
			continue
		}
		matched := false
		for _, line := range featureLines {
			if re.MatchString(line) {
				matched = true
				break
			}
		}
		if !matched {
			problems = append(problems, fmt.Sprintf(
				"%s:%d: step pattern %q matches no feature scenario steps",
				r.file, r.line, r.pattern))
		}
	}
	return problems
}

// TestRegisteredStepPatternsAreReferencedByFeatureFiles checks that
// every step pattern registered in this package's non-test .go files
// matches at least one scenario step line in
// tests/gherkin/features/*.feature. A registered pattern matching zero
// feature steps is dead step code: authored (often speculatively to
// mirror a sibling step) but never wired into a scenario, so it is never
// exercised by the test suite that nominally covers it. This is the
// regression guard for `theValidatorDoesNotReportCodeForID`, registered
// in validator_comparison_steps.go by PR #1206 but never invoked by any
// feature file (issue #1222).
func TestRegisteredStepPatternsAreReferencedByFeatureFiles(t *testing.T) {
	registrations, diagnostics, err := collectStepPatterns(".")
	if err != nil {
		t.Fatalf("collectStepPatterns: %s", err)
	}
	for _, diagnostic := range diagnostics {
		t.Error(diagnostic)
	}

	featureLines, err := extractFeatureStepLines("../../features")
	if err != nil {
		t.Fatalf("extractFeatureStepLines: %s", err)
	}
	if len(featureLines) == 0 {
		t.Fatalf("extractFeatureStepLines found no feature scenario step lines")
	}

	for _, problem := range unreferencedStepProblems(registrations, featureLines) {
		t.Error(problem)
	}
}

// TestUnreferencedStepProblemsFlagsOrphanedRegistration is a
// mutation/negative-control test: it feeds unreferencedStepProblems a
// synthetic registration list containing one pattern matched by a
// feature step line and one unreferenced pattern, and checks that only
// the unreferenced registration is flagged.
func TestUnreferencedStepProblemsFlagsOrphanedRegistration(t *testing.T) {
	registrations := []stepRegistration{
		{pattern: `^a referenced step$`, file: "a.go", line: 1},
		{pattern: `^an orphaned step$`, file: "a.go", line: 2},
	}
	featureLines := []string{"a referenced step"}

	problems := unreferencedStepProblems(registrations, featureLines)

	if len(problems) != 1 {
		t.Fatalf("expected 1 problem, got %d: %v", len(problems), problems)
	}
	if !strings.Contains(problems[0], `a.go:2: step pattern "^an orphaned step$" matches no feature scenario steps`) {
		t.Errorf("unexpected problem message: %q", problems[0])
	}
}

// TestParseFeatureStepLinesExpandsScenarioOutlines verifies that
// parseFeatureStepLines expands Scenario Outline step templates across
// their Examples table rows, substituting <param> placeholders while
// leaving regular scenario steps and non-parameterized outline steps
// intact.
func TestParseFeatureStepLinesExpandsScenarioOutlines(t *testing.T) {
	content := `
Feature: Outline demonstration

  Scenario: A regular scenario
    Given a regular step
    When something happens:
      """
      doc string line
      """
    Then the regular check passes

  Scenario Outline: An outline with <count> items
    Given the inventory has <count> <item>
    When <action>
    Then the remaining count is <remaining>

    Examples:
      | count | item   | action             | remaining |
      | 5     | apples | a customer buys 2  | 3         |
      | 10    | pears  | a customer buys 10 | 0         |
`

	steps := parseFeatureStepLines(content)

	expected := []string{
		"a regular step",
		"something happens:",
		"the regular check passes",
		"the inventory has 5 apples",
		"a customer buys 2",
		"the remaining count is 3",
		"the inventory has 10 pears",
		"a customer buys 10",
		"the remaining count is 0",
	}

	if len(steps) != len(expected) {
		t.Fatalf("expected %d step lines, got %d:\n%v", len(expected), len(steps), steps)
	}
	for i, exp := range expected {
		if steps[i] != exp {
			t.Errorf("step[%d] = %q; want %q", i, steps[i], exp)
		}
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

	registrations, diagnostics, err := collectStepPatterns(dir)
	if err != nil {
		t.Fatalf("collectStepPatterns: %s", err)
	}
	if len(diagnostics) != 0 {
		t.Errorf("collectStepPatterns reported unexpected diagnostics for all-literal fixtures: %v", diagnostics)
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

// TestCollectStepPatternsFlagsNonLiteralStepPatterns is a negative-control
// test: it writes a fixture step file that registers patterns via a
// package-level constant and via a helper function call instead of a
// string literal, and checks that collectStepPatterns reports a
// diagnostic identifying the file, line, registration method, and
// non-literal argument type for each, while a valid string literal
// registration in the same file is still collected without a
// diagnostic. This guards the AST walker in findStepRegistrations
// against failing open on non-literal arguments (issue #1220): a
// skipped registration would never be checked for regex validity or
// ^...$ anchoring, and a duplicate hidden behind a constant or helper
// function would bypass TestStepPatternsAreValidAnchoredAndUnique and
// surface only at runtime as godog.ErrAmbiguous in the merge queue.
func TestCollectStepPatternsFlagsNonLiteralStepPatterns(t *testing.T) {
	dir := t.TempDir()
	writeStepFixtureFile(t, dir, "fixture_dynamic_steps.go", `package steps

import "github.com/cucumber/godog"

const dynamicStep = "^a constant step$"

func getFixtureStepPattern() string {
	return "^a helper step$"
}

func registerDynamicFixtureSteps(ctx *godog.ScenarioContext) {
	ctx.Given(dynamicStep, noopFixtureStep)
	ctx.When(getFixtureStepPattern(), noopFixtureStep)
	ctx.Then(`+"`^a fixture literal step$`"+`, noopFixtureStep)
}

func noopFixtureStep() error { return nil }
`)

	registrations, diagnostics, err := collectStepPatterns(dir)
	if err != nil {
		t.Fatalf("collectStepPatterns: %s", err)
	}

	if len(diagnostics) != 2 {
		t.Fatalf("expected 2 diagnostics for non-literal patterns, got %d: %v", len(diagnostics), diagnostics)
	}

	assertDiagnosticContains := func(substr string) {
		t.Helper()
		for _, d := range diagnostics {
			if strings.Contains(d, substr) {
				return
			}
		}
		t.Errorf("expected a diagnostic containing %q, got: %v", substr, diagnostics)
	}
	assertDiagnosticContains("fixture_dynamic_steps.go:12: Given() step pattern must be a string literal, got *ast.Ident")
	assertDiagnosticContains("fixture_dynamic_steps.go:13: When() step pattern must be a string literal, got *ast.CallExpr")

	got := make(map[string]bool, len(registrations))
	for _, r := range registrations {
		got[r.pattern] = true
	}
	if !got["^a fixture literal step$"] {
		t.Errorf("collectStepPatterns missed valid literal pattern amid non-literal registrations: %v", registrations)
	}
}

// mutateASTLiteral finds the first string BasicLit in file whose Value equals
// target and replaces its Value with replacement. It reports whether a
// matching literal was found and mutated.
func mutateASTLiteral(file *ast.File, target, replacement string) bool {
	mutated := false
	ast.Inspect(file, func(n ast.Node) bool {
		lit, ok := n.(*ast.BasicLit)
		if ok && lit.Kind == token.STRING && lit.Value == target {
			lit.Value = replacement
			mutated = true
		}
		return true
	})
	return mutated
}

// TestFindStepRegistrationsFlagsMalformedStringLiterals is a
// negative-control test for the strconv.Unquote error path in
// findStepRegistrations. go/parser validates string-literal escape
// sequences at least as strictly as strconv.Unquote (it rejects, for
// example, \x not followed by two hex digits, and \u/\U surrogate or
// out-of-range code points), so a source file containing a malformed
// escape sequence fails parser.ParseFile before an *ast.BasicLit for
// it ever exists; collectStepPatterns then reports the parse error,
// not an unquote diagnostic. The only way to exercise
// findStepRegistrations' strconv.Unquote(lit.Value) branch is to hand
// it an *ast.BasicLit whose Value a parser would never have produced,
// so this test parses a valid fixture, mutates one literal's Value to
// a string strconv.Unquote rejects, and calls findStepRegistrations
// directly. It asserts that the malformed literal yields a diagnostic
// naming the file, line, registration method, and unquoting error
// instead of silently skipping the registration, while a valid
// literal registration in the same file is still collected.
func TestFindStepRegistrationsFlagsMalformedStringLiterals(t *testing.T) {
	const malformedLiteral = `"^a malformed literal step$"`
	src := `package steps

import "github.com/cucumber/godog"

func registerMalformedLiteralFixtureSteps(ctx *godog.ScenarioContext) {
	ctx.Given(` + malformedLiteral + `, noopFixtureStep)
	ctx.Then(` + "`^a valid literal step$`" + `, noopFixtureStep)
}

func noopFixtureStep() error { return nil }
`

	fset := token.NewFileSet()
	file, err := parser.ParseFile(fset, "fixture_malformed_literal_steps.go", src, 0)
	if err != nil {
		t.Fatalf("ParseFile: %s", err)
	}

	// Overwrite with a value no parser would ever have produced
	// (\x requires two hex digits) but that is otherwise a
	// syntactically ordinary BasicLit, simulating what
	// findStepRegistrations must defend against.
	if !mutateASTLiteral(file, malformedLiteral, `"\x"`) {
		t.Fatal("test setup: did not find the literal to mutate")
	}

	registrations, diagnostics := findStepRegistrations(fset, file, "fixture_malformed_literal_steps.go")

	if len(diagnostics) != 1 {
		t.Fatalf("expected 1 diagnostic for malformed string literal, got %d: %v", len(diagnostics), diagnostics)
	}
	wantDiagnosticSubstrings := []string{
		"fixture_malformed_literal_steps.go:6:",
		"Given() step pattern literal could not be unquoted:",
		"invalid syntax",
	}
	for _, substr := range wantDiagnosticSubstrings {
		if !strings.Contains(diagnostics[0], substr) {
			t.Errorf("diagnostic %q missing expected substring %q", diagnostics[0], substr)
		}
	}

	wantRegistration := stepRegistration{
		pattern: "^a valid literal step$",
		file:    "fixture_malformed_literal_steps.go",
		line:    7,
	}
	if len(registrations) != 1 {
		t.Fatalf("expected 1 registration for valid literal, got %d: %v", len(registrations), registrations)
	}
	if registrations[0].pattern != wantRegistration.pattern ||
		registrations[0].file != wantRegistration.file ||
		registrations[0].line != wantRegistration.line {
		t.Errorf("expected registration %+v, got: %+v", wantRegistration, registrations[0])
	}
}
