package taxonomy

import "testing"

func TestClassifySpecification(t *testing.T) {
	paths := []string{
		"Vision.md",
		"Architecture.md",
		"spec/requirements/req-001.yaml",
		"spec/interfaces/api.yaml",
		"spec/service..api.yaml",
		"spec",
	}
	for _, path := range paths {
		if got := Classify(path); got != ClassSpecification {
			t.Errorf("Classify(%q) = %s, want %s", path, got, ClassSpecification)
		}
	}
}

func TestClassifyProcess(t *testing.T) {
	paths := []string{
		"ci/tasks/classify.sh",
		".github/workflows/ci.yaml",
		"AGENTS.md",
		"CLAUDE.md",
		"opencode.json",
		".agents/skills/test.md",
		".claude/config.json",
		".opencode/rules.json",
		".fullsend/config.yaml",
		"docs/architecture/ProtoBotV2.md",
		"docs/vision.md",
		"docs/service..api.md",
		"docs",
	}
	for _, path := range paths {
		if got := Classify(path); got != ClassProcess {
			t.Errorf("Classify(%q) = %s, want %s", path, got, ClassProcess)
		}
	}
}

func TestClassifyImplementation(t *testing.T) {
	paths := []string{
		"src/main.go",
		"tests/e2e/test.feature",
		"scripts/lint.py",
		"README.md",
		"Makefile",
		"validator/internal/taxonomy/taxonomy.go",
	}
	for _, path := range paths {
		if got := Classify(path); got != ClassImplementation {
			t.Errorf("Classify(%q) = %s, want %s", path, got, ClassImplementation)
		}
	}
}

func TestClassifyRootExactMatchesDoNotMatchNestedPaths(t *testing.T) {
	// "Vision.md" and "Architecture.md" are root-only exact matches, not
	// prefixes; a same-named file elsewhere in the tree is not
	// Specification-class by virtue of its basename alone.
	paths := []string{"src/Vision.md", "docs/Architecture.md"}
	for _, path := range paths {
		if got := Classify(path); got == ClassSpecification {
			t.Errorf("Classify(%q) = %s, want not %s", path, got, ClassSpecification)
		}
	}
	// docs/Architecture.md still lands in Process-class via docs/**.
	if got := Classify("docs/Architecture.md"); got != ClassProcess {
		t.Errorf("Classify(%q) = %s, want %s", "docs/Architecture.md", got, ClassProcess)
	}
	// src/Vision.md is Implementation-class: not under spec/** or docs/**.
	if got := Classify("src/Vision.md"); got != ClassImplementation {
		t.Errorf("Classify(%q) = %s, want %s", "src/Vision.md", got, ClassImplementation)
	}
}

func TestClassifyProcessRootExactMatchesDoNotMatchNestedPaths(t *testing.T) {
	paths := []string{
		"sub/AGENTS.md",
		"sub/CLAUDE.md",
		"sub/opencode.json",
		"vendor/opencode.json",
	}
	for _, path := range paths {
		if got := Classify(path); got != ClassImplementation {
			t.Errorf("Classify(%q) = %s, want %s", path, got, ClassImplementation)
		}
	}
}

func TestClassifyNormalizationAndTraversal(t *testing.T) {
	tests := []struct {
		path string
		want Class
	}{
		// Path traversal: unnormalized paths with traversal segments or
		// escaping the root are rejected as Implementation-class
		{"spec/../src/app.go", ClassImplementation},
		{"docs/../Vision.md", ClassImplementation},
		{"spec/../AGENTS.md", ClassImplementation},
		{"../spec/requirements/req-001.yaml", ClassImplementation},
		{"..", ClassImplementation},
		{".", ClassImplementation},
		{"", ClassImplementation},
		{"sub/../spec/requirements/req-001.yaml", ClassImplementation},
		{"sub/../../spec/requirements/req-001.yaml", ClassImplementation},

		// Leading slash / absolute paths are rejected as Implementation-class
		{"/spec/requirements/req-001.yaml", ClassImplementation},
		{"/Vision.md", ClassImplementation},
		{"/AGENTS.md", ClassImplementation},

		// Duplicate slashes differ from cleaned form and are rejected as Implementation-class
		{"spec//requirements/req-001.yaml", ClassImplementation},
		{"ci//tasks/classify.sh", ClassImplementation},
		{"src//main.go", ClassImplementation},

		// Mixed-case variants of exact-match entries
		{"vision.md", ClassImplementation},
		{"VISION.MD", ClassImplementation},
		{"architecture.md", ClassImplementation},
		{"ARCHITECTURE.MD", ClassImplementation},
		{"agents.md", ClassImplementation},
		{"AGENTS.MD", ClassImplementation},
		{"claude.md", ClassImplementation},
		{"CLAUDE.MD", ClassImplementation},
		{"opencode.JSON", ClassImplementation},
		{"OPENCODE.JSON", ClassImplementation},
		{"SPEC/requirements/req-001.yaml", ClassImplementation},

		// Consecutive dots inside a filename or path segment are not traversal
		{"spec/service..api.yaml", ClassSpecification},
		{"docs/service..api.md", ClassProcess},
		{"ci/test..run.sh", ClassProcess},
		{"src/service..impl.go", ClassImplementation},
	}
	for _, tt := range tests {
		if got := Classify(tt.path); got != tt.want {
			t.Errorf("Classify(%q) = %s, want %s", tt.path, got, tt.want)
		}
	}
}

func TestEvaluateDetectsMixedSpecificationAndImplementation(t *testing.T) {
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
			paths: []string{"Vision.md", "src/main.go", "AGENTS.md"},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			eval := Evaluate(tt.paths)
			if !eval.Mixed {
				t.Fatalf("Evaluate(%v).Mixed = false, want true", tt.paths)
			}
		})
	}
}

func TestEvaluateAllowsSpecificationAndProcess(t *testing.T) {
	eval := Evaluate([]string{"spec/reqs.yaml", "AGENTS.md"})
	if eval.Mixed {
		t.Fatalf("Evaluate(spec/reqs.yaml, AGENTS.md).Mixed = true, want false")
	}
}

func TestEvaluateAllowsImplementationAndProcess(t *testing.T) {
	eval := Evaluate([]string{"src/main.go", "docs/overview.md"})
	if eval.Mixed {
		t.Fatalf("Evaluate(src/main.go, docs/overview.md).Mixed = true, want false")
	}
}

func TestEvaluateAllowsProcessOnly(t *testing.T) {
	eval := Evaluate([]string{".github/workflows/test.yaml", "AGENTS.md"})
	if eval.Mixed {
		t.Fatalf("Evaluate(process-only).Mixed = true, want false")
	}
	if len(eval.Paths[ClassSpecification]) != 0 || len(eval.Paths[ClassImplementation]) != 0 {
		t.Fatalf("Evaluate(process-only).Paths = %+v, want only Process entries", eval.Paths)
	}
}

func TestEvaluateClassifiesRenamedPathsOnBothSides(t *testing.T) {
	// A diff produced with rename detection disabled (git diff/diff-tree
	// --no-renames) lists the old and new path of a renamed file as
	// separate entries. A file renamed from a Specification-class path
	// to an Implementation-class path must be Mixed from either side.
	eval := Evaluate([]string{"Vision.md", "src/Vision.md"})
	if !eval.Mixed {
		t.Fatalf("Evaluate(Vision.md -> src/Vision.md rename).Mixed = false, want true")
	}
	if got := eval.Paths[ClassSpecification]; len(got) != 1 || got[0] != "Vision.md" {
		t.Errorf("Paths[Specification] = %v, want [Vision.md]", got)
	}
	if got := eval.Paths[ClassImplementation]; len(got) != 1 || got[0] != "src/Vision.md" {
		t.Errorf("Paths[Implementation] = %v, want [src/Vision.md]", got)
	}
}

func TestEvaluateGroupsPathsByClassInInputOrder(t *testing.T) {
	eval := Evaluate([]string{"src/a.go", "AGENTS.md", "src/b.go", "spec/reqs.yaml"})
	impl := eval.Paths[ClassImplementation]
	if len(impl) != 2 || impl[0] != "src/a.go" || impl[1] != "src/b.go" {
		t.Errorf("Paths[Implementation] = %v, want [src/a.go src/b.go]", impl)
	}
	if got := eval.Paths[ClassProcess]; len(got) != 1 || got[0] != "AGENTS.md" {
		t.Errorf("Paths[Process] = %v, want [AGENTS.md]", got)
	}
	if got := eval.Paths[ClassSpecification]; len(got) != 1 || got[0] != "spec/reqs.yaml" {
		t.Errorf("Paths[Specification] = %v, want [spec/reqs.yaml]", got)
	}
}

func TestEvaluateEmptyList(t *testing.T) {
	eval := Evaluate(nil)
	if eval.Mixed {
		t.Fatalf("Evaluate(nil).Mixed = true, want false")
	}
	if len(eval.Paths) != 0 {
		t.Fatalf("Evaluate(nil).Paths = %+v, want empty", eval.Paths)
	}
}
