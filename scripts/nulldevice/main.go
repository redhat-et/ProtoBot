// Command nulldevice fails if a non-test Go source file hardcodes the Unix
// null device.
//
// Used as the check-portable-null-device CI-only pre-commit hook. The literal
// path "/dev/null" is not portable: Windows exposes the null device as NUL.
// Go provides os.DevNull for platform-independent null-device redirection, so
// a non-test Go file that uses the literal as an actual OS path (an
// environment variable value, a git config flag, or a command argument) must
// use os.DevNull instead.
//
// Exempt, because they match /dev/null as a cross-platform text convention
// rather than use it as an OS path: ==/!= comparisons against the literal and
// switch case values. Text-matching calls such as strings.HasSuffix are not
// exempt; suppress them with a "portability:allow-null-device" comment on the
// violating line or the line immediately preceding it.
//
// Comments and *_test.go files are never checked. The check inspects the Go
// AST, so raw strings, multi-line expressions, and select sends need no
// special handling.
package main

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

const (
	nullDevice = "/dev/null" // portability:allow-null-device
	pragma     = "portability:allow-null-device"
)

// pragmaPattern requires the pragma to start the comment, so prose that only
// mentions it does not suppress anything.
var pragmaPattern = regexp.MustCompile(`^(?://|/\*)\s*` + regexp.QuoteMeta(pragma))

type violation struct {
	line int
	text string
}

func isPathByte(c byte) bool {
	return c == '_' || c == '.' || c == '/' || c == '-' || isWordByte(c)
}

func isWordByte(c byte) bool {
	return c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

// precededByPath reports whether the bytes before idx continue a longer
// path. A flag-attached argument such as -o/dev/null does not count.
func precededByPath(s string, idx int) bool {
	if idx == 0 || !isPathByte(s[idx-1]) {
		return false
	}
	start := idx - 1
	for start > 0 && isPathByte(s[start-1]) {
		start--
	}
	return s[start] != '-' || strings.Contains(s[start:idx], "/")
}

// followedByWord reports whether an identifier byte follows the match.
func followedByWord(s string, end int) bool {
	return end < len(s) && (s[end] == '_' || isWordByte(s[end]))
}

// atBoundary reports whether /dev/null at idx in s is a standalone path, not
// a suffix of a longer path (/tmp/dev/null) or an identifier continuation.
func atBoundary(s string, idx int) bool {
	return !precededByPath(s, idx) && !followedByWord(s, idx+len(nullDevice))
}

// nullDeviceIndex returns the byte offset of the first standalone /dev/null
// in value, or -1.
func nullDeviceIndex(value string) int {
	for pos := 0; ; {
		i := strings.Index(value[pos:], nullDevice)
		if i < 0 {
			return -1
		}
		if atBoundary(value, pos+i) {
			return pos + i
		}
		pos += i + len(nullDevice)
	}
}

func unparen(e ast.Expr) ast.Expr {
	for {
		p, ok := e.(*ast.ParenExpr)
		if !ok {
			return e
		}
		e = p.X
	}
}

func stringLit(e ast.Expr) *ast.BasicLit {
	if lit, ok := unparen(e).(*ast.BasicLit); ok && lit.Kind == token.STRING {
		return lit
	}
	return nil
}

// position resolves pos ignoring //line directives, so reported lines and
// suppression always refer to physical lines of the file.
func position(fset *token.FileSet, pos token.Pos) token.Position {
	return fset.PositionFor(pos, false)
}

// suppressedLines returns the physical lines a pragma comment covers: its own
// lines and the line immediately after.
func suppressedLines(fset *token.FileSet, file *ast.File) map[int]bool {
	suppressed := map[int]bool{}
	for _, group := range file.Comments {
		for _, c := range group.List {
			if !pragmaPattern.MatchString(c.Text) {
				continue
			}
			start, end := position(fset, c.Pos()).Line, position(fset, c.End()).Line
			for l := start; l <= end+1; l++ {
				suppressed[l] = true
			}
		}
	}
	return suppressed
}

// exemptLiterals returns the string literals used only in ==/!= comparisons
// or switch case values.
func exemptLiterals(file *ast.File) map[*ast.BasicLit]bool {
	exempt := map[*ast.BasicLit]bool{}
	mark := func(e ast.Expr) {
		if lit := stringLit(e); lit != nil {
			exempt[lit] = true
		}
	}
	ast.Inspect(file, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.BinaryExpr:
			if n.Op == token.EQL || n.Op == token.NEQ {
				mark(n.X)
				mark(n.Y)
			}
		case *ast.CaseClause:
			for _, e := range n.List {
				mark(e)
			}
		}
		return true
	})
	return exempt
}

// literalViolation returns the physical line of the first standalone
// /dev/null in lit, and whether a pragma covers any line the literal spans.
func literalViolation(fset *token.FileSet, lit *ast.BasicLit, suppressed map[int]bool) (line int, ok bool) {
	value, err := strconv.Unquote(lit.Value)
	if err != nil {
		return 0, false
	}
	idx := nullDeviceIndex(value)
	if idx < 0 {
		return 0, false
	}
	first, last := position(fset, lit.Pos()).Line, position(fset, lit.End()).Line
	for l := first; l <= last; l++ {
		if suppressed[l] {
			return 0, false
		}
	}
	if lit.Value[0] != '`' {
		// An interpreted string cannot span lines; escapes such as \n
		// do not move the literal's physical line.
		return first, true
	}
	return first + strings.Count(value[:idx], "\n"), true
}

// findViolations returns the non-portable /dev/null uses in src.
func findViolations(filename string, src []byte) ([]violation, error) {
	fset := token.NewFileSet()
	file, err := parser.ParseFile(fset, filename, src, parser.ParseComments)
	if err != nil {
		return nil, err
	}
	suppressed := suppressedLines(fset, file)
	exempt := exemptLiterals(file)
	lines := strings.Split(string(src), "\n")

	seen := map[int]bool{}
	var found []violation
	ast.Inspect(file, func(n ast.Node) bool {
		lit, ok := n.(*ast.BasicLit)
		if !ok || lit.Kind != token.STRING || exempt[lit] {
			return true
		}
		line, bad := literalViolation(fset, lit, suppressed)
		if !bad || seen[line] {
			return true
		}
		seen[line] = true
		text := ""
		if line >= 1 && line <= len(lines) {
			text = strings.TrimSpace(lines[line-1])
		}
		found = append(found, violation{line, text})
		return true
	})
	sort.Slice(found, func(i, j int) bool { return found[i].line < found[j].line })
	return found, nil
}

// check reports violations for each file to stdout and read or parse errors
// to stderr, returning the process exit code.
func check(stdout, stderr io.Writer, files []string) int {
	failed := false
	for _, path := range files {
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			continue
		}
		src, err := os.ReadFile(path)
		if err != nil {
			_, _ = fmt.Fprintf(stderr, "ERROR: cannot read %s: %v\n", path, err)
			failed = true
			continue
		}
		found, err := findViolations(path, src)
		if err != nil {
			_, _ = fmt.Fprintf(stderr, "ERROR: cannot parse %s: %v\n", path, err)
			failed = true
			continue
		}
		for _, v := range found {
			_, _ = fmt.Fprintf(stdout, "%s:%d: hardcoded %q is not portable "+
				"(Windows uses %q); use os.DevNull instead: %s\n",
				path, v.line, nullDevice, "NUL", v.text)
			failed = true
		}
	}
	if failed {
		return 1
	}
	return 0
}

func main() {
	os.Exit(check(os.Stdout, os.Stderr, os.Args[1:]))
}
