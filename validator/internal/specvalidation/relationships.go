package specvalidation

import (
	"fmt"
	"sort"
	"strings"

	"github.com/redhat-et/protobot/validator/internal/layout"
	"github.com/redhat-et/protobot/validator/internal/records"
)

// Diagnostic codes for requirement relationship checks.
const (
	CodeInvalidType                       = "relationship.invalid_type"
	CodeCycle                             = "relationship.cycle"
	CodeActiveRequirementRetiredInterface = "relationship.active_requirement_retired_interface"
)

var allowedRelationshipTypes = map[string]bool{
	records.RelDependsOn:  true,
	records.RelSupersedes: true,
	records.RelRelatedTo:  true,
}

func validateRelationshipTypes(requirements []layout.Document[records.Requirement]) []Diagnostic {
	var diagnostics []Diagnostic
	for _, document := range requirements {
		for index, relationship := range document.Record.Relationships {
			if allowedRelationshipTypes[relationship.Type] {
				continue
			}
			field := fmt.Sprintf("relationships[%d].type", index)
			diagnostics = append(diagnostics, Diagnostic{
				Code:  CodeInvalidType,
				Path:  document.Path,
				Field: field,
				Message: fmt.Sprintf(
					"Unsupported relationship type %q at %s. Use depends-on, supersedes, or related-to.",
					relationship.Type,
					field,
				),
			})
		}
	}
	return diagnostics
}

// validateActiveRequirementRetiredInterfaces reports an active requirement
// that names a retired interface in applies_to.interfaces. A retired
// requirement may still name a retired interface, preserving history. An
// interface name that resolves to zero or more than one declared record is
// left to reference.not_found and reference.ambiguous.
func validateActiveRequirementRetiredInterfaces(snapshot layout.Snapshot) []Diagnostic {
	statuses := uniqueInterfaceStatuses(snapshot.Interfaces)
	var diagnostics []Diagnostic
	for _, document := range orderedRequirements(snapshot.Requirements) {
		if document.Record.Status != records.StatusActive {
			continue
		}
		for index, name := range document.Record.AppliesTo.Interfaces {
			if strings.TrimSpace(name) == "" {
				continue
			}
			status, ok := statuses[name]
			if !ok || status != records.StatusRetired {
				continue
			}
			field := fmt.Sprintf("applies_to.interfaces[%d]", index)
			diagnostics = append(diagnostics, Diagnostic{
				Code:  CodeActiveRequirementRetiredInterface,
				Path:  document.Path,
				Field: field,
				Message: fmt.Sprintf(
					"Active requirement must not reference retired interface %q at %s.",
					name,
					field,
				),
			})
		}
	}
	return diagnostics
}

// uniqueInterfaceStatuses maps each unambiguously declared interface name to
// its effective status. A name declared by more than one interface record is
// omitted; reference.ambiguous already reports that condition, and this
// check must not guess which declaration governs.
func uniqueInterfaceStatuses(interfaces []layout.Document[records.InterfaceRecord]) map[string]string {
	counts := make(map[string]int, len(interfaces))
	firstStatus := make(map[string]string, len(interfaces))
	for _, document := range interfaces {
		name := document.Record.Name
		if name == "" {
			continue
		}
		counts[name]++
		if counts[name] == 1 {
			firstStatus[name] = effectiveInterfaceStatus(document.Record.Status)
		}
	}
	unique := make(map[string]string, len(firstStatus))
	for name, status := range firstStatus {
		if counts[name] == 1 {
			unique[name] = status
		}
	}
	return unique
}

// effectiveInterfaceStatus returns status, defaulting a blank status to
// active so interface records predating the status field remain active.
func effectiveInterfaceStatus(status string) string {
	if strings.TrimSpace(status) == "" {
		return records.StatusActive
	}
	return status
}

func validateRelationshipAcyclicity(requirements []layout.Document[records.Requirement]) []Diagnostic {
	ordered := orderedRequirements(requirements)

	paths := make(map[string]string, len(ordered))
	graphs := map[string]map[string][]string{
		records.RelDependsOn:  make(map[string][]string),
		records.RelSupersedes: make(map[string][]string),
	}

	for _, document := range ordered {
		id := document.Record.ID
		if id == "" {
			continue
		}
		if _, exists := paths[id]; !exists {
			paths[id] = document.Path
		}
		for _, relationship := range document.Record.Relationships {
			switch relationship.Type {
			case records.RelDependsOn, records.RelSupersedes:
				if relationship.Target == "" {
					continue
				}
				graphs[relationship.Type][id] = append(graphs[relationship.Type][id], relationship.Target)
			}
		}
	}

	var diagnostics []Diagnostic
	for _, relationType := range []string{records.RelDependsOn, records.RelSupersedes} {
		diagnostics = append(diagnostics, validateAcyclicGraph(relationType, graphs[relationType], paths)...)
	}
	return diagnostics
}

func validateAcyclicGraph(relationType string, graph map[string][]string, paths map[string]string) []Diagnostic {
	validator := graphValidator{
		relationType: relationType,
		graph:        graph,
		paths:        paths,
	}
	validator.run()
	return validator.diagnostics
}

type graphValidator struct {
	relationType string
	graph        map[string][]string
	paths        map[string]string
	diagnostics  []Diagnostic
}

func (v *graphValidator) run() {
	for _, component := range stronglyConnectedComponents(v.graph, v.prepareVertices()) {
		if !v.componentHasCycle(component) {
			continue
		}
		v.reportCycle(component)
	}
}

// prepareVertices sorts adjacency slices, registers missing leaf targets as
// nil entries in v.graph, and returns sorted vertex keys.
func (v *graphValidator) prepareVertices() []string {
	for _, targets := range v.graph {
		sort.Strings(targets)
	}

	missingTargets := make(map[string]bool)
	vertices := make([]string, 0, len(v.graph))
	for source := range v.graph {
		vertices = append(vertices, source)
		for _, target := range v.graph[source] {
			if _, exists := v.graph[target]; !exists {
				missingTargets[target] = true
			}
		}
	}
	for target := range missingTargets {
		v.graph[target] = nil
		vertices = append(vertices, target)
	}
	sort.Strings(vertices)
	return vertices
}

func (v *graphValidator) componentHasCycle(component []string) bool {
	if len(component) > 1 {
		return true
	}
	if len(component) == 0 {
		return false
	}
	vertex := component[0]
	for _, target := range v.graph[vertex] {
		if target == vertex {
			return true
		}
	}
	return false
}

func (v *graphValidator) reportCycle(component []string) {
	members := append([]string(nil), component...)
	sort.Strings(members)
	path := ""
	for _, id := range members {
		if candidate := v.paths[id]; candidate != "" {
			path = candidate
			break
		}
	}
	cycle := strings.Join(members, ", ")
	if len(members) == 1 {
		// A singleton cyclic SCC is a self-loop; name the edge so the
		// diagnostic is not a truncated one-ID list.
		cycle = fmt.Sprintf("%s->%s", members[0], members[0])
	}
	v.diagnostics = append(v.diagnostics, Diagnostic{
		Code:    CodeCycle,
		Path:    path,
		Field:   "relationships",
		Message: fmt.Sprintf("The %s relationship graph contains a cycle: %s.", v.relationType, cycle),
	})
}

func stronglyConnectedComponents(graph map[string][]string, vertices []string) [][]string {
	indexOf := make(map[string]int, len(vertices))
	lowlink := make(map[string]int, len(vertices))
	onStack := make(map[string]bool, len(vertices))
	var stack []string
	var components [][]string
	index := 0

	var visit func(string)
	visit = func(vertex string) {
		indexOf[vertex] = index
		lowlink[vertex] = index
		index++
		stack = append(stack, vertex)
		onStack[vertex] = true

		for _, target := range graph[vertex] {
			if _, seen := indexOf[target]; !seen {
				visit(target)
				if lowlink[target] < lowlink[vertex] {
					lowlink[vertex] = lowlink[target]
				}
				continue
			}
			if onStack[target] && indexOf[target] < lowlink[vertex] {
				lowlink[vertex] = indexOf[target]
			}
		}

		if lowlink[vertex] != indexOf[vertex] {
			return
		}
		start := len(stack) - 1
		for start >= 0 && stack[start] != vertex {
			start--
		}
		// vertex was pushed onto stack at the start of this visit and
		// remains there until its SCC is popped. Missing it means the
		// stack invariant is broken; fail rather than treat the whole
		// stack as one component.
		if start < 0 {
			panic(fmt.Sprintf("stronglyConnectedComponents: vertex %q missing from stack", vertex))
		}
		component := append([]string(nil), stack[start:]...)
		stack = stack[:start]
		for _, item := range component {
			onStack[item] = false
		}
		sort.Strings(component)
		components = append(components, component)
	}

	for _, vertex := range vertices {
		if _, seen := indexOf[vertex]; !seen {
			visit(vertex)
		}
	}
	sort.Slice(components, func(i, j int) bool {
		return components[i][0] < components[j][0]
	})
	return components
}
