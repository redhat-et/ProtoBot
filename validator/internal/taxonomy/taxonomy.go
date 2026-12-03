// Package taxonomy classifies checkout-relative paths into the shared
// Specification, Process, and Implementation classes defined by Appendix A
// of ProtoBotV2.md, as extended by ADR-0004 (docs/** is Process-class).
// The taxonomy is defined once here and shared by every V2 check that
// depends on it: split gating, profile selection, and auto-merge
// protections.
package taxonomy

import (
	"path"
	"strings"
)

// Class identifies one of the three path-taxonomy classes.
type Class string

// The three taxonomy classes. Specification-class and Implementation-class
// paths must never mix in one diff; Process-class paths may accompany
// either.
const (
	ClassSpecification  Class = "specification"
	ClassProcess        Class = "process"
	ClassImplementation Class = "implementation"
)

// Note: scripts/check_harness_integrity.py extracts paths directly from
// specificationExact, specificationPrefixes, processExact, and processPrefixes.
// Maintain each as an individual top-level var declaration with opening brace
// (var <name> = ...{) so the gate checker can validate harness coverage without
// requiring the Go toolchain.

// specificationExact lists Specification-class paths matched exactly,
// root-only.
var specificationExact = map[string]bool{
	"Vision.md":       true,
	"Architecture.md": true,
}

// specificationPrefixes lists Specification-class directory trees.
var specificationPrefixes = []string{"spec/"}

// processExact lists Process-class paths matched exactly, root-only.
var processExact = map[string]bool{
	"AGENTS.md":     true,
	"CLAUDE.md":     true,
	"opencode.json": true,
}

// processPrefixes lists Process-class directory trees. docs/** is
// Process-class per the ADR-0004 extension to Appendix A.
var processPrefixes = []string{
	"ci/",
	".github/",
	".agents/",
	".claude/",
	".opencode/",
	".fullsend/",
	"docs/",
}

// Classify returns the taxonomy class of a checkout-relative path. Paths
// use forward-slash separators, as produced by Git. Paths must be in clean,
// normalized form; any path that is empty, absolute, contains a traversal
// segment (".."), or differs from its path.Clean form is rejected as
// Implementation-class. Paths matching neither the Specification nor the
// Process rules are Implementation-class, which includes everything else
// such as src/** and tests/**.
func Classify(rawPath string) Class {
	p := path.Clean(rawPath)
	if rawPath == "" || rawPath != p || p == "." || hasTraversalSegment(p) || path.IsAbs(p) {
		return ClassImplementation
	}
	if specificationExact[p] || hasAnyPrefix(p, specificationPrefixes) {
		return ClassSpecification
	}
	if processExact[p] || hasAnyPrefix(p, processPrefixes) {
		return ClassProcess
	}
	return ClassImplementation
}

func hasTraversalSegment(p string) bool {
	return p == ".." || strings.HasPrefix(p, "../") || strings.Contains(p, "/../") || strings.HasSuffix(p, "/..")
}

func hasAnyPrefix(path string, prefixes []string) bool {
	for _, prefix := range prefixes {
		if path == strings.TrimSuffix(prefix, "/") || strings.HasPrefix(path, prefix) {
			return true
		}
	}
	return false
}

// Evaluation summarizes the taxonomy classes present across a list of
// changed paths.
type Evaluation struct {
	// Paths groups the input paths by taxonomy class, in input order.
	Paths map[Class][]string
	// Mixed is true when the list contains both Specification-class and
	// Implementation-class paths — the combination the split rule
	// forbids. Process-class paths may accompany either class and never
	// make a list Mixed.
	Mixed bool
}

// Evaluate classifies every path in paths and reports which classes are
// present, including whether the list is Mixed.
//
// Pass paths read with rename detection disabled (for example, git diff
// or diff-tree with --no-renames), covering both sides of the comparison.
// With rename detection off, a renamed file appears as its separate old
// (source) and new (destination) paths rather than one renamed pair;
// Evaluate classifies each path independently, so a file renamed from a
// Specification-class path to an Implementation-class path (or the
// reverse) is correctly detected as Mixed from either side.
func Evaluate(paths []string) Evaluation {
	result := Evaluation{Paths: make(map[Class][]string)}
	for _, path := range paths {
		class := Classify(path)
		result.Paths[class] = append(result.Paths[class], path)
	}
	result.Mixed = len(result.Paths[ClassSpecification]) > 0 && len(result.Paths[ClassImplementation]) > 0
	return result
}
