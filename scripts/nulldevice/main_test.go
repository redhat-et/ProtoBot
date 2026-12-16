package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestFindViolations(t *testing.T) {
	const pkg = "package main\n"
	tests := []struct {
		name string
		src  string
		want []int // violating line numbers
	}{
		{"env assignment", pkg + "var _ = append(env, \"GIT_CONFIG_GLOBAL=" + nullDevice + "\")\n", []int{2}},
		{"bare argument", pkg + "var _ = []string{\"--\", \"" + nullDevice + "\"}\n", []int{2}},
		{"hooks path flag", pkg + "var _ = \"core.hooksPath=" + nullDevice + "\"\n", []int{2}},
		{"os.DevNull concatenation", pkg + "var _ = \"GIT_CONFIG_GLOBAL=\" + os.DevNull\n", nil},
		{"raw string", pkg + "var _ = `GIT_CONFIG_GLOBAL=" + nullDevice + "`\n", []int{2}},
		{"bare raw string", pkg + "var _ = `" + nullDevice + "`\n", []int{2}},
		{"== rhs", pkg + "var _ = p == \"" + nullDevice + "\"\n", nil},
		{"!= rhs", pkg + "var _ = p != \"" + nullDevice + "\"\n", nil},
		{"== lhs", pkg + "var _ = \"" + nullDevice + "\" == p\n", nil},
		{"!= lhs", pkg + "var _ = \"" + nullDevice + "\" != p\n", nil},
		{"raw comparison", pkg + "var _ = p == `" + nullDevice + "`\n", nil},
		{"parenthesized comparison", pkg + "var _ = (\"" + nullDevice + "\") == p\n", nil},
		{"multiline ==", pkg + "var _ = p ==\n\t\"" + nullDevice + "\"\n", nil},
		{"multiline lhs ==", pkg + "var _ = \"" + nullDevice + "\" ==\n\tp\n", nil},
		{"line comment", pkg + "// use \"" + nullDevice + "\" here\n", nil},
		{"block comment", pkg + "/*\n \"" + nullDevice + "\"\n*/\n", nil},
		{"switch case", pkg + "func f(p string) { switch p {\ncase \"" + nullDevice + "\":\n} }\n", nil},
		{"switch case multiple", pkg + "func f(p string) { switch p {\ncase \"a:b\", \"" + nullDevice + "\":\n} }\n", nil},
		{"switch case multiline", pkg + "func f(p string) { switch p {\ncase\n\t\"" + nullDevice + "\":\n} }\n", nil},
		{"select send", pkg + "func f(ch chan string) { select {\ncase ch <- \"" + nullDevice + "\":\n} }\n", []int{3}},
		{"larger path", pkg + "var _ = \"/tmp" + nullDevice + "\"\n", nil},
		{"larger raw path", pkg + "var _ = `/tmp" + nullDevice + "`\n", nil},
		{"trailing slash", pkg + "var _ = \"" + nullDevice + "/x\"\n", []int{2}},
		{"trailing dash", pkg + "var _ = \"" + nullDevice + "-2\"\n", []int{2}},
		{"identifier continuation", pkg + "var _ = \"" + nullDevice + "able\"\n", nil},
		{"flag attached", pkg + "var _ = []string{\"-o" + nullDevice + "\"}\n", []int{2}},
		{"text matching call", pkg + "var _ = strings.HasSuffix(p, \"" + nullDevice + "\")\n", []int{2}},
		{"pragma same line", pkg + "var _ = \"a=" + nullDevice + "\" // portability:allow-null-device\n", nil},
		{"pragma preceding line", pkg + "// portability:allow-null-device\nvar _ = \"a=" + nullDevice + "\"\n", nil},
		{"pragma does not leak", pkg + "// portability:allow-null-device\n\nvar _ = \"a=" + nullDevice + "\"\n", []int{4}},
		{"comparison plus violation", pkg + "var _ = p == \"" + nullDevice + "\"\nvar _ = \"a=" + nullDevice + "\"\n", []int{3}},
		{"multiline raw string reports matching line", pkg + "var _ = `first\n" + nullDevice + "`\n", []int{3}},
		{"multiline raw pragma on matching line", pkg + "var _ = `first\n" + nullDevice + "` // portability:allow-null-device\n", nil},
		{"multiline raw pragma preceding", pkg + "// portability:allow-null-device\nvar _ = `first\n" + nullDevice + "`\n", nil},
		{"line directive in range", pkg + "//line gen.go:1\nvar _ = \"" + nullDevice + "\"\n", []int{3}},
		{"line directive out of range", pkg + "//line gen.go:9999\nvar _ = \"" + nullDevice + "\"\n", []int{3}},
		{"line directive pragma collision", pkg + "//line gen.go:1\n// portability:allow-null-device\nvar ok = 1\n//line gen.go:1\nvar bad = \"" + nullDevice + "\"\n", []int{6}},
		{"prose mention does not suppress", pkg + "// The portability:allow-null-device pragma suppresses calls.\nvar _ = \"a=" + nullDevice + "\"\n", []int{3}},
		{"block pragma suppresses", pkg + "/* portability:allow-null-device */\nvar _ = \"a=" + nullDevice + "\"\n", nil},
		{"escaped newline keeps line", pkg + "var _ = \"first\\n" + nullDevice + "\"\n", []int{2}},
		{"escaped hex newline keeps line", pkg + "var _ = \"first\\x0a" + nullDevice + "\"\n", []int{2}},
		{"escaped unicode newline keeps line", pkg + "var _ = \"first\\u000a" + nullDevice + "\"\n", []int{2}},
		{"no literal", pkg + "var _ = \"hello\"\n", nil},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got, err := findViolations("x.go", []byte(tc.src))
			if err != nil {
				t.Fatal(err)
			}
			var lines []int
			for _, v := range got {
				lines = append(lines, v.line)
			}
			if len(lines) != len(tc.want) {
				t.Fatalf("got lines %v, want %v", lines, tc.want)
			}
			for i := range lines {
				if lines[i] != tc.want[i] {
					t.Fatalf("got lines %v, want %v", lines, tc.want)
				}
			}
		})
	}
}

func TestCheck(t *testing.T) {
	dir := t.TempDir()
	write := func(name, content string) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	bad := "package main\nvar _ = \"a=" + nullDevice + "\"\n"
	badPath := write("b.go", bad)
	missingPath := filepath.Join(dir, "missing.go")
	parsePath := write("d.go", "not go")
	tests := []struct {
		name       string
		files      []string
		want       int
		wantStdout []string // substrings the diagnostic stream must contain
		wantStderr []string // substrings the error stream must contain
	}{
		{"no files", nil, 0, nil, nil},
		{"non-go ignored", []string{write("n.txt", bad)}, 0, nil, nil},
		{
			"test file not exempt", []string{write("a_test.go", bad)}, 1,
			[]string{"a_test.go:2:", "os.DevNull", `"NUL"`}, nil,
		},
		{
			"violation fails with diagnostic", []string{badPath}, 1,
			[]string{badPath + ":2:", "os.DevNull", `"NUL"`}, nil,
		},
		{"conforming passes", []string{write("c.go", "package main\nvar _ = os.DevNull\n")}, 0, nil, nil},
		{
			"missing file fails", []string{missingPath}, 1,
			nil, []string{"ERROR: cannot read", missingPath},
		},
		{
			"parse error fails", []string{parsePath}, 1,
			nil, []string{"ERROR: cannot parse", parsePath},
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			if got := check(&stdout, &stderr, tc.files); got != tc.want {
				t.Fatalf("check() = %d, want %d", got, tc.want)
			}
			assertContains(t, "stdout", stdout.String(), tc.wantStdout)
			assertContains(t, "stderr", stderr.String(), tc.wantStderr)
			if len(tc.wantStdout) == 0 && stdout.Len() != 0 {
				t.Fatalf("unexpected stdout: %q", stdout.String())
			}
			if len(tc.wantStderr) == 0 && stderr.Len() != 0 {
				t.Fatalf("unexpected stderr: %q", stderr.String())
			}
		})
	}
}

func assertContains(t *testing.T, stream, got string, want []string) {
	t.Helper()
	for _, sub := range want {
		if !strings.Contains(got, sub) {
			t.Fatalf("%s %q does not contain %q", stream, got, sub)
		}
	}
}

func TestFindViolationsText(t *testing.T) {
	src := "package main\nvar a = \"first\\n" + nullDevice + "\"\nvar b = \"x=" + nullDevice + "\"\n"
	got, err := findViolations("x.go", []byte(src))
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 {
		t.Fatalf("got %v, want two violations", got)
	}
	for i, want := range []string{`var a = "first\n` + nullDevice + `"`, `var b = "x=` + nullDevice + `"`} {
		if got[i].line != i+2 || got[i].text != want {
			t.Fatalf("violation %d = %+v, want line %d text %q", i, got[i], i+2, want)
		}
	}
}

func TestNullDeviceConstant(t *testing.T) {
	if nullDevice != "/dev/null" {
		t.Fatalf("nullDevice constant drift: got %q", nullDevice)
	}
}

func TestCheckSelf(t *testing.T) {
	var stdout, stderr bytes.Buffer
	if got := check(&stdout, &stderr, []string{"main.go", "main_test.go"}); got != 0 {
		t.Fatalf("check(self) = %d, want 0\nstdout: %s\nstderr: %s", got, stdout.String(), stderr.String())
	}
	if stdout.Len() != 0 || stderr.Len() != 0 {
		t.Fatalf("unexpected output: stdout=%q, stderr=%q", stdout.String(), stderr.String())
	}
}
