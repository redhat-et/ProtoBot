// Package records holds the ProtoBot V2 requirement and interface
// structures parsed from spec/requirements and spec/interfaces.
//
// These types omit V1 metadata (verification, provenance, created).
// The layout reader does not require those fields.
package records

import (
	"errors"
	"fmt"
	"regexp"
	"strings"
)

// EARS type values from the V2 requirement record.
const (
	TypeUbiquitous       = "ubiquitous"
	TypeEventDriven      = "event-driven"
	TypeStateDriven      = "state-driven"
	TypeUnwantedBehavior = "unwanted-behavior"
	TypeOptionalFeature  = "optional-feature"
	TypeComplex          = "complex"
)

// Requirement lifecycle values.
const (
	StatusActive  = "active"
	StatusRetired = "retired"
)

// Allowed requirement relationship types.
const (
	RelDependsOn  = "depends-on"
	RelSupersedes = "supersedes"
	RelRelatedTo  = "related-to"
)

// Requirement is one V2 requirement record.
type Requirement struct {
	ID            string         `yaml:"id"`
	Type          string         `yaml:"type"`
	Text          string         `yaml:"text"`
	AppliesTo     Applicability  `yaml:"applies_to"`
	Relationships []Relationship `yaml:"relationships"`
	Status        string         `yaml:"status"`
}

// Applicability names the interfaces and scopes a requirement applies to.
type Applicability struct {
	Interfaces []string `yaml:"interfaces"`
	Scopes     []string `yaml:"scopes"`
}

// Relationship is a typed link from one requirement to another.
type Relationship struct {
	Type   string `yaml:"type"`
	Target string `yaml:"target"`
}

// InterfaceRecord is one V2 named external interface record.
type InterfaceRecord struct {
	Name        string `yaml:"name"`
	Kind        string `yaml:"kind"`
	Description string `yaml:"description"`
	Status      string `yaml:"status,omitempty"`
}

// requirementIDPattern is REQ-<SCOPE>-<NNNNN>: a scope tag whose
// first segment begins with an uppercase letter and whose segments
// are uppercase alphanumeric, separated by single hyphens, followed by a
// five-digit sequence. Consecutive, leading, or trailing hyphens in
// the scope are rejected. ADR-0002 and the V2 requirement record
// define the REQ-<SCOPE>-<NNNNN> format; this pattern additionally
// enforces the single-hyphen scope segmentation rule and the
// letter-start requirement for the initial segment.
var requirementIDPattern = regexp.MustCompile(`^REQ-[A-Z][A-Z0-9]*(-[A-Z0-9]+)*-[0-9]{5}$`)

// ValidateRequirementID returns an error if id does not match REQ-<SCOPE>-<NNNNN>.
func ValidateRequirementID(id string) error {
	if !requirementIDPattern.MatchString(id) {
		return fmt.Errorf("invalid requirement id %q", id)
	}
	return nil
}

// ErrInvalidInterfaceName indicates that an interface name is not a well-formed
// single path segment.
var ErrInvalidInterfaceName = errors.New("invalid interface name")

// ValidateInterfaceName returns an error if name is not a well-formed
// single path segment: non-empty, free of path separators ("/" or
// "\"), and without a leading or trailing dot. This rejects the
// degenerate segments "." and ".." (both start with a dot) along with
// hidden-file-style and trailing-dot names, while still permitting
// interior dots such as "service..api" or "api.v1".
func ValidateInterfaceName(name string) error {
	if name == "" || strings.ContainsAny(name, `/\`) || strings.HasPrefix(name, ".") || strings.HasSuffix(name, ".") {
		return ErrInvalidInterfaceName
	}
	return nil
}
