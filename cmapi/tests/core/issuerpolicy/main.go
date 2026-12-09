// issuerpolicy runs the validations of examples/baseline/cmapi-issuer-rbac.yaml's ValidatingAdmissionPolicy in the API server's
// own admission CEL code (k8s.io/apiserver plugin/cel, as kube-apiserver 1.35 compiles and evaluates a policy), on TokenRequests
// decoded from JSON bodies as the API server decodes them, for test_issuer_scope_24.py (#895's review).
//
// Usage: issuerpolicy <policy file> < cases.json, where each case is {"namespace", "account", "annotation", "body"}: the request's
// namespace and ServiceAccount (request.namespace, request.name), the Namespace's cmapi.net/token-serviceaccounts, and the
// TokenRequest's JSON. Prints a JSON list of booleans, whether each request passes every validation. Exits 1 on any error.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"

	"github.com/google/cel-go/cel"
	admissionregistrationv1 "k8s.io/api/admissionregistration/v1"
	authenticationv1 "k8s.io/api/authentication/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	utilyaml "k8s.io/apimachinery/pkg/util/yaml"
	"k8s.io/apiserver/pkg/admission"
	plugincel "k8s.io/apiserver/pkg/admission/plugin/cel"
	celconfig "k8s.io/apiserver/pkg/apis/cel"
	"k8s.io/apiserver/pkg/authentication/user"
	"k8s.io/apiserver/pkg/cel/environment"
)

type variable struct{ name, expression string }

func (v *variable) GetExpression() string    { return v.expression }
func (v *variable) ReturnTypes() []*cel.Type { return []*cel.Type{cel.AnyType} }
func (v *variable) GetName() string          { return v.name }

type validation struct{ expression string }

func (v *validation) GetExpression() string    { return v.expression }
func (v *validation) ReturnTypes() []*cel.Type { return []*cel.Type{cel.BoolType} }

type request struct {
	Namespace  string          `json:"namespace"`
	Account    string          `json:"account"`
	Annotation string          `json:"annotation"`
	Body       json.RawMessage `json:"body"`
}

func fail(format string, args ...any) {
	fmt.Fprintf(os.Stderr, format+"\n", args...)
	os.Exit(1)
}

// policy is the file's ValidatingAdmissionPolicy.
func policy(path string) admissionregistrationv1.ValidatingAdmissionPolicy {
	f, err := os.Open(path)
	if err != nil {
		fail("%v", err)
	}
	defer f.Close()
	decoder := utilyaml.NewYAMLOrJSONDecoder(f, 4096)
	for {
		var p admissionregistrationv1.ValidatingAdmissionPolicy
		if err := decoder.Decode(&p); err != nil {
			fail("no ValidatingAdmissionPolicy in %s: %v", path, err)
		}
		if p.Kind == "ValidatingAdmissionPolicy" {
			return p
		}
	}
}

func main() {
	if len(os.Args) != 2 {
		fail("usage: issuerpolicy <policy file> < cases.json")
	}
	p := policy(os.Args[1])
	compiler, err := plugincel.NewCompositedCompiler(environment.MustBaseEnvSet(environment.DefaultCompatibilityVersion()))
	if err != nil {
		fail("%v", err)
	}
	options := plugincel.OptionalVariableDeclarations{HasParams: false, HasAuthorizer: false}
	var variables []plugincel.NamedExpressionAccessor
	for _, v := range p.Spec.Variables {
		variables = append(variables, &variable{v.Name, v.Expression})
	}
	compiler.CompileAndStoreVariables(variables, options, environment.StoredExpressions)
	var validations []plugincel.ExpressionAccessor
	for _, v := range p.Spec.Validations {
		validations = append(validations, &validation{v.Expression})
	}
	evaluator := compiler.CompileCondition(validations, options, environment.StoredExpressions)

	var requests []request
	if err := json.NewDecoder(os.Stdin).Decode(&requests); err != nil {
		fail("cases: %v", err)
	}
	gvk := schema.GroupVersionKind{Group: "authentication.k8s.io", Version: "v1", Kind: "TokenRequest"}
	gvr := schema.GroupVersionResource{Version: "v1", Resource: "serviceaccounts"}
	issuer := &user.DefaultInfo{Name: "system:serviceaccount:cmapi-system:cmapi-issuer"}
	admitted := make([]bool, 0, len(requests))
	for i, r := range requests {
		var token authenticationv1.TokenRequest
		if err := json.Unmarshal(r.Body, &token); err != nil {
			fail("case %d: %v", i, err)
		}
		attributes := admission.NewAttributesRecord(&token, nil, gvk, r.Namespace, r.Account, gvr, "token", admission.Create,
			&metav1.CreateOptions{}, false, issuer)
		versioned := &admission.VersionedAttributes{Attributes: attributes, VersionedKind: gvk, VersionedObject: &token}
		admissionRequest := plugincel.CreateAdmissionRequest(attributes, metav1.GroupVersionResource(gvr), metav1.GroupVersionKind(gvk))
		namespace := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: r.Namespace,
			Annotations: map[string]string{"cmapi.net/token-serviceaccounts": r.Annotation}}}
		results, _, err := evaluator.ForInput(context.Background(), versioned, admissionRequest, plugincel.OptionalVariableBindings{},
			namespace, celconfig.RuntimeCELCostBudget)
		if err != nil {
			fail("case %d: %v", i, err)
		}
		passes := true
		for _, result := range results {
			if result.Error != nil {
				fail("case %d: %v", i, result.Error)
			}
			passes = passes && result.EvalResult.Value() == true
		}
		admitted = append(admitted, passes)
	}
	if err := json.NewEncoder(os.Stdout).Encode(admitted); err != nil {
		fail("%v", err)
	}
}
