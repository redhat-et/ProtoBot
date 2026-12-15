package steps

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/cucumber/godog"
)

func TestCleanupSchemaCheckoutRemovesDirectoryAndResetsState(t *testing.T) {
	t.Cleanup(func() {
		if schema.root != "" {
			_ = os.RemoveAll(schema.root)
			schema = schemaWorld{}
		}
	})

	if err := aScratchSpecificationCheckout(); err != nil {
		t.Fatalf("aScratchSpecificationCheckout failed: %v", err)
	}

	scratchDir := schema.root
	if scratchDir == "" {
		t.Fatal("expected schema.root to be set after aScratchSpecificationCheckout")
	}

	if _, err := os.Stat(scratchDir); err != nil {
		t.Fatalf("expected scratch checkout directory to exist at %s: %v", scratchDir, err)
	}

	simulatedErr := errors.New("simulated Given-step error")
	ctx, err := cleanupSchemaCheckout(context.Background(), nil, simulatedErr)
	if !errors.Is(err, simulatedErr) {
		t.Errorf("expected cleanupSchemaCheckout to return simulated error %v, got %v", simulatedErr, err)
	}
	if ctx == nil {
		t.Error("expected non-nil context returned from cleanupSchemaCheckout")
	}

	if schema != (schemaWorld{}) {
		t.Errorf("expected schema to be reset to zero value, got %+v", schema)
	}

	if _, err := os.Stat(scratchDir); !os.IsNotExist(err) {
		t.Errorf("expected scratch checkout directory %s to be removed, but stat returned %v", scratchDir, err)
	}
}

func TestCleanupSchemaCheckoutNoActiveCheckout(t *testing.T) {
	schema = schemaWorld{}

	ctx, err := cleanupSchemaCheckout(context.Background(), nil, nil)
	if err != nil {
		t.Errorf("expected nil error when no checkout is active, got %v", err)
	}
	if ctx == nil {
		t.Error("expected non-nil context")
	}
	if schema != (schemaWorld{}) {
		t.Errorf("expected schema to remain zero value, got %+v", schema)
	}
}

func TestCleanupSchemaCheckoutHookInvokedOnScenarioFailure(t *testing.T) {
	t.Cleanup(func() {
		if schema.root != "" {
			_ = os.RemoveAll(schema.root)
			schema = schemaWorld{}
		}
	})

	var observedDir string

	featureContent := `Feature: Scratch checkout cleanup regression
  Scenario: Scratch checkout is cleaned up when a step fails
    Given a scratch specification checkout
    Given a failing step
`
	dir := t.TempDir()
	featureFile := filepath.Join(dir, "cleanup.feature")
	if err := os.WriteFile(featureFile, []byte(featureContent), 0o644); err != nil {
		t.Fatalf("WriteFile failed: %v", err)
	}

	var out bytes.Buffer
	suite := godog.TestSuite{
		ScenarioInitializer: func(sctx *godog.ScenarioContext) {
			registerSchemaSteps(sctx)
			sctx.Given(`^a failing step$`, func() error {
				observedDir = schema.root
				return errors.New("simulated step failure")
			})
		},
		Options: &godog.Options{
			Format: "progress",
			Paths:  []string{featureFile},
			Output: &out,
			Strict: true,
		},
	}

	status := suite.Run()
	if status == 0 {
		t.Fatal("expected suite run to fail due to simulated step failure, but it passed")
	}

	if observedDir == "" {
		t.Fatal("expected observedDir to be set by the failing step")
	}

	if _, err := os.Stat(observedDir); !os.IsNotExist(err) {
		t.Errorf("expected scratch checkout directory %s to be removed after scenario failure, but stat returned %v", observedDir, err)
	}

	if schema != (schemaWorld{}) {
		t.Errorf("expected schema to be reset to zero value, got %+v", schema)
	}
}
