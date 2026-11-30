package main

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
)

func TestRunFeaturesExitsNonzeroForUndefinedStep(t *testing.T) {
	dir := t.TempDir()
	featureFile := filepath.Join(dir, "undefined.feature")
	content := `Feature: Undefined step test
  Scenario: Has undefined step
    Given a non-existent step that has never been defined
`
	if err := os.WriteFile(featureFile, []byte(content), 0o644); err != nil {
		t.Fatalf("WriteFile: %s", err)
	}

	var stdout, stderr bytes.Buffer
	status := run([]string{"--features=" + featureFile}, &stdout, &stderr)
	if status == 0 {
		t.Fatalf("run returned 0 for undefined step; expected non-zero exit code (strict mode)")
	}
}
