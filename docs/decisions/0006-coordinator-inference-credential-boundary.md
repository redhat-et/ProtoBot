# ADR-0006: Coordinator Inference Credential Boundary and Mint Trust

> Status: **Accepted** — December 2026

Accepted on 2026-12-04. The maintainer accepted the two recorded risks. Adoption
remains gated on the implementation and smoke-test items in
[Adoption gates](#adoption-gates). Live IAM and mint checks are follow-ups.

**Contents:**

- [Context](#context)
  - [Terminology](#terminology)
- [Decision](#decision)
  - [Inference credential mechanism](#inference-credential-mechanism)
  - [Sandbox credential exclusions](#sandbox-credential-exclusions)
  - [Mint trust and caller authorization](#mint-trust-and-caller-authorization)
- [Verification](#verification)
  - [Verification results](#verification-results)
  - [Maintainer verification procedure](#maintainer-verification-procedure)
- [Consequences](#consequences)
  - [Accepted risks](#accepted-risks)
  - [Adoption gates](#adoption-gates)
- [Related Documents](#related-documents)

## Context

[Issue #373][issue-373] requires selecting one inference credential mechanism
and verifying hosted mint trust before coordinator adoption. The repository
pins Fullsend v0.58.0 at commit `c34159a7bda2872758778b456b6fb9b9e211bd62` in
[`.github/workflows/fullsend.yaml`](../../.github/workflows/fullsend.yaml).

Appendix C ([ProtoBotV2.md][v2-appendix-c] and
[architecture.md][arch-appendix-c]) still names the v0.45.0 commit
`3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74` for the coordinator caller. This
record inspects v0.58.0, which the repository currently pins. Before adoption,
the maintainer must align the coordinator caller pin with the inspected commit
or inspect the pinned version.

[`.fullsend/config.yaml`](../../.fullsend/config.yaml) configures inference
for this repository:

```yaml
inference:
    project: it-gcp-octo-fullsend
    wif_provider: projects/554959098399/locations/global/workloadIdentityPools/fullsend-inference/providers/gh-redhat-et-protobot
```

The V2 design's "Repository-owned coordinator and Fullsend integration"
section ([ProtoBotV2.md][v2-coord-integration] and
[architecture.md][arch-coord-integration]) states:

> "No changes to mint configuration, hosting, roles, App permissions, or
> Fullsend version are needed."

The repository configuration routes existing agents through this Workload
Identity Federation (WIF) provider. Live checks on 2026-12-04 verified the
provider and the project-level `roles/aiplatform.user` binding (shared with
the Hermes principal set). The coordinator adds no new principal. Any
disposition on the repository inference route affects all agents that use it.

Under the threat model, staged issue, pull request, run, and evidence text is
untrusted data. Any repository writer can add or edit a branch workflow. Do not
treat repository write access as equivalent to the coordinator's write GitHub
App token.

### Terminology

- **Workload Identity Federation (WIF).** Google Cloud authentication that
  exchanges an external OIDC token for Google Cloud credentials.
- **Scoped WIF.** Fullsend's repository-bound WIF credential route
  ([Fullsend ADR 0025][fullsend-adr-0025] tier 4, host files), in which
  Fullsend delivers credential files into the agent sandbox.
- **Inference gateway.** Fullsend's `inference.gateway` route
  ([Fullsend ADR 0137][fullsend-adr-0137]), which routes model calls through
  a separately operated gateway host. Appendix C previously called this option
  "the proxied mechanism" and "the trusted-host proxy", and issue #373 calls
  it "the trusted-host proxied inference call". This record uses "the
  inference gateway" throughout.
- **Vertex AI API.** The `aiplatform` API surface. Google's IAM role
  reference lists this product as Agent Platform. This record uses "Vertex AI
  API" for the API surface.

## Decision

### Inference credential mechanism

1. **Select scoped WIF under the no-hosting-change constraint.** Fullsend
   v0.58.0 supports a Vertex upstream through the `inference.gateway` route
   ([Fullsend ADR 0137][fullsend-adr-0137] and the [Fullsend inference gateway
   operator guide][fullsend-gateway-guide]). The inference gateway keeps the
   provider credential on the gateway host and places only a placeholder in
   the sandbox. It would satisfy the strict issue #373 criterion ("no
   authority beyond invoking Google Vertex AI model endpoints") if the gateway
   exposes only Vertex AI model endpoints and adds no other authority.
   However, it requires a separately operated gateway host and changes the
   model route to `gateway/<model>`. A gateway host is a hosting change, which
   conflicts with the V2 design constraint quoted above. Because the WIF
   provider is already configured, this adoption selects scoped WIF under
   that constraint. If the maintainer authorizes a hosting change, the
   inference gateway is the preferred security option. This record does not
   authorize that change, and adopting an inference gateway requires a new
   ADR. The inference gateway does not fix the mint caller-binding blocker,
   because the GitHub App mint is separate from inference.

2. **Record WIF binding and authority from source inspection and live
   checks.** At the pinned Fullsend commit,
   `internal/dispatch/gcf/provisioner.go` sets the provider attribute condition
   from `p.cfg.Repo` ([lines 1556-1570][provisioner-cond]), which binds
   `assertion.repository == 'redhat-et/ProtoBot'` for this repository. The
   repository provisioning path adds `roles/aiplatform.user` on project
   `it-gcp-octo-fullsend` for the repository `principalSet` ([lines
   1410-1416][provisioner-grant]). Because `SetProjectIAMBinding` is additive,
   source inspection shows only the role that this provisioning path adds. On
   2026-12-04, live `gcloud` queries confirmed the `gh-redhat-et-protobot`
   condition, attribute mapping (`google.subject`, `attribute.repository`,
   `attribute.repository_owner`, and `attribute.actor`), and audiences
   (`fullsend-mint` and the IAM provider audience), alongside
   `gh-redhat-et-hermes` (bound to `redhat-et/hermes`) in
   `fullsend-inference`. Live `gcloud` also confirmed one unconditional
   project-level `roles/aiplatform.user` binding for the ProtoBot principal
   set, shared with the Hermes principal set. Inherited, folder, organization,
   resource-level, and public bindings remain unverified because the Cloud
   Asset API is disabled in `it-gcp-octo-fullsend`.

3. **Record role breadth and the unmet strict criterion.** The official Google
   Cloud IAM reference ([Agent Platform roles][gcp-aiplatform-roles]) and the
   live `gcloud iam roles describe` output from 2026-12-04 show that
   `roles/aiplatform.user` grants 467 `aiplatform.*` permissions. It grants no
   GitHub authority. Its only permissions outside the Vertex AI API are the
   read-only `resourcemanager.projects.get` and
   `resourcemanager.projects.list`. Within the Vertex AI API, the role includes
   `aiplatform.customJobs.create`, `aiplatform.batchPredictionJobs.create`,
   `aiplatform.datasets.create`, `aiplatform.models.upload`,
   `aiplatform.notebookExecutionJobs.create`, `aiplatform.pipelineJobs.create`,
   and `aiplatform.tuningJobs.create`. Google documents
   `aiplatform.customJobs.create` as highly privileged and warns on the
   [Agent Platform access-control page][gcp-agent-platform-ac] that custom
   training jobs can grant effective editor-level access to other activated
   services. Therefore, the credential covers only the Vertex AI API plus
   read-only project metadata, but it is broader than model invocation. The
   strict issue #373 criterion ("no authority beyond invoking Google Vertex AI
   model endpoints") is **not met**. On 2026-12-04, the maintainer accepted this
   risk in [Accepted risks](#accepted-risks).

### Sandbox credential exclusions

1. **Record sandbox WIF delivery and its caveat.** Under scoped WIF, Fullsend
   delivers the external-account credentials file and a short-lived OIDC token
   file into the sandbox through `host_files`
   ([`render.go`][render-hostfiles]). The OIDC token is a GitHub-issued
   identity assertion for the GCP WIF provider audience. It is not a GitHub
   provider token. Runner-only OIDC URL and auth-file variables stay on the
   runner ([`run.go`][run-oidc-deny]). Under
   [Fullsend ADR 0025][fullsend-adr-0025] tier 4, the security boundary is the
   network policy rather than credential isolation, because the sandbox can
   copy the credential files and use them until the OIDC token expires.

2. **Exclude GitHub credentials from the sandbox.** Raw `GH_TOKEN` stays in
   `env.runner`. Prohibited tokens (`GH_TOKEN`, `GITHUB_TOKEN`,
   `GH_ENTERPRISE_TOKEN`, `GITHUB_ENTERPRISE_TOKEN`, `PUSH_TOKEN`, and
   `REVIEW_TOKEN`) must not appear in any `env.sandbox` key or value
   ([`render.go`][render-env]). Because `env.sandbox` values are expanded, a
   different key that expands a prohibited token is also prohibited. The
   allowed GCP credential file must have `type: external_account`, a
   `credential_source.file`, and no `service_account_impersonation_url`. The
   coordinator harness must declare no provider or `api_servers` entry that
   authenticates to GitHub (not only `github`, `github-ro`, and
   `github-proxy`). The trusted pre-script specified by
   [issue #367][issue-367] will strip host credentials before sandbox upload.

### Mint trust and caller authorization

1. **Record the mint caller-binding gap.** At the pinned Fullsend commit,
   `internal/mintcore/claims.go` parses only `iss`, `aud`, `iat`, `exp`,
   `repository`, `repository_owner`, and `job_workflow_ref` (`Claims` at
   [lines 11-17][claims-struct]). `AuthorizeToken` ([lines
   86-94][claims-auth]) and `ValidateWorkflowRef` ([lines
   108-154][claims-validate]) require an enrolled repository, a non-empty
   owner, and a matching `job_workflow_ref` host and basename. The mint does
   not read caller `workflow_ref`, `workflow_sha`, `event_name`, `ref`, or
   `job_workflow_sha`. The reusable workflow
   ([`reusable-dispatch.yml`][reusable-dispatch]) accepts a caller-supplied
   `matrix`, [skips `harness-dispatch`][reusable-skip] when `inputs.matrix`
   is present, [checks out the caller repository][reusable-checkout] at the
   event's checkout ref, and runs [`mint-token`][mint-token-action] (sending
   [the token request body][mint-token-body] with default
   [`level: write`][mint-token-level]) to [mint `matrix.role`][reusable-mint].
   A same-repository branch workflow can therefore mint the `retro` write role
   or any other enrolled role allowed by the mint's role allowlist. The live
   role allowlist is unverified and is tracked in [issue #735][issue-735]. The
   `retro` write role has `actions: read`, `contents: read`,
   `pull_requests: write`, `issues: write`, and `metadata: read`. The attacker
   can use the token directly, so the trusted post-script restriction does not
   apply. Caller-side pre-mint caller-ref validation cannot prevent this
   because the attacker controls the caller. This is an **accepted risk**
   recorded in [Accepted risks](#accepted-risks). The known safe options are a
   server-side caller allowlist in the hosted mint, a caller-ref check inside
   the pinned reusable workflow, a protected environment with branch
   restrictions, repository rulesets, a different mint path, or explicit
   maintainer risk acceptance. A server-side caller allowlist remains a
   recommended follow-up, and live mint verification remains a follow-up.

2. **Record the mint configuration surface and access boundary.** Source
   inspection of the pinned commit shows the mint configuration surface
   (`PER_REPO_WIF_REPOS`, `WORKFLOW_HOST_REPOS`, `ALLOWED_WORKFLOW_FILES`,
   `ROLE_APP_IDS`, `ALLOWED_ROLES`, `CUSTOM_ROLE_PERMISSIONS`, and
   `MINT_GITHUB_API_URL`) exposes no caller workflow-ref binding. The live
   configuration remains unverified and is tracked in
   [issue #735][issue-735]. Full configuration is readable only by mint
   operators with GCP viewer access on the mint project. The `/v1/status`
   endpoint reports roles, workflow host repositories, version, and commit to
   any workflow that passes the mint's own OIDC policy.

## Verification

Live GCP checks ran on 2026-12-04 for the provider, the project-level IAM
binding, and the role permissions. The Asset Inventory, Cloud Run, and live
mint checks are blocked by disabled APIs or by the mint project. No live mint
policy check ran.

### Verification results

| Requirement | Method | Evidence | Status |
| --- | --- | --- | --- |
| WIF provider binds this repository | Source inspection and live `gcloud` describe | `gh-redhat-et-protobot` binds `assertion.repository == 'redhat-et/ProtoBot'`, maps `google.subject`, `attribute.repository`, `attribute.repository_owner`, and `attribute.actor`, and accepts `fullsend-mint` and IAM provider audiences. Pool also holds `gh-redhat-et-hermes` (`redhat-et/hermes`). | Verified live on 2026-12-04. |
| Inference authority limited to the Vertex AI API plus project metadata | Source inspection, IAM reference, and live `gcloud` queries | Project-level query confirmed one unconditional `roles/aiplatform.user` binding shared with Hermes. `roles/aiplatform.user` has 467 `aiplatform.*` permissions plus `resourcemanager.projects.get` and `.list`. Asset API is disabled. | Project-level binding verified live on 2026-12-04. Inherited, resource-level, and public grants are pending. |
| Inference authority limited to model invocation | Source inspection, IAM reference, and live `gcloud iam roles describe` | `roles/aiplatform.user` includes `customJobs.create`, `batchPredictionJobs.create`, `datasets.create`, `models.upload`, `notebookExecutionJobs.create`, `pipelineJobs.create`, and `tuningJobs.create`. | Not met. Accepted risk on 2026-12-04. |
| Sandbox receives the WIF credential files | Source inspection | External-account credentials file and OIDC token file delivered via `host_files` in [render.go][render-hostfiles]. Runner OIDC variables blocked in [run.go][run-oidc-deny]. | Code path only, harness pending. |
| No raw GitHub token in `env.sandbox` | Source inspection plus harness review | `GH_TOKEN` stays in `env.runner` in [render.go][render-env]. Harness and #367 pre-script review pending. | Code path only, harness pending. |
| No GitHub provider or authenticated GitHub proxy | Harness review | Coordinator harness (#365) and pre-script (#367) not yet merged. | Pending #365. |
| Mint caller binding | Source inspection | Source inspection shows the mint requires an enrolled repository, a non-empty owner, and a matching `job_workflow_ref` host and basename in [claims.go][claims-validate]. Same-repository branch caller controls `matrix` and ref. | Not met by inspected source. Live policy pending. Accepted risk on 2026-12-04. |
| Live IAM policy, WIF provider condition, and mint status | Maintainer queries | Provider, project-level binding, and role verified. `cloudasset.googleapis.com` and `run.googleapis.com` disabled in `it-gcp-octo-fullsend`. `fullsend 0.58.0` reported `Mint discovery failed` (Cloud Functions API disabled; mint is likely in a different project). | Partial. Provider, project-level binding, and role verified. Asset Inventory, Cloud Run, and mint status blocked. |

### Maintainer verification procedure

1. **Query live IAM policy and WIF provider configuration.** This step requires
   `roles/iam.workloadIdentityPoolViewer`, `roles/browser`,
   `roles/cloudasset.viewer`, and project IAM read access on
   `it-gcp-octo-fullsend`. List every WIF provider in the
   `fullsend-inference` pool and check each `attributeCondition` and
   `attributeMapping`, not only `gh-redhat-et-protobot`. Run:

   ```bash
   gcloud auth login
   gcloud projects get-iam-policy it-gcp-octo-fullsend \
     --flatten="bindings[].members" \
     --filter="bindings.members:principalSet://iam.googleapis.com/projects/554959098399/locations/global/workloadIdentityPools/fullsend-inference/attribute.repository/redhat-et/ProtoBot" \
     --format="yaml(bindings)"
   gcloud asset search-all-iam-policies \
     --scope=projects/it-gcp-octo-fullsend \
     --query='policy:"principalSet://iam.googleapis.com/projects/554959098399/locations/global/workloadIdentityPools/fullsend-inference"' \
     --format="yaml"
   gcloud asset search-all-iam-policies \
     --scope=projects/it-gcp-octo-fullsend \
     --query='policy:"principal://iam.googleapis.com/projects/554959098399/locations/global/workloadIdentityPools/fullsend-inference"' \
     --format="yaml"
   gcloud asset search-all-iam-policies \
     --scope=projects/it-gcp-octo-fullsend \
     --query="policy:allUsers" \
     --format="yaml"
   gcloud asset search-all-iam-policies \
     --scope=projects/it-gcp-octo-fullsend \
     --query="policy:allAuthenticatedUsers" \
     --format="yaml"
   ```

   Repeat the `principalSet`, `principal://`, and public-grant searches
   (keeping the quoted phrase form for `principalSet` and `principal://`) at
   each organization and folder scope that contains the project, with
   `--scope=organizations/<ORG_ID>` or `--scope=folders/<FOLDER_ID>`, when
   the operator has `roles/cloudasset.viewer` there. The Asset API search
   covers searchable asset types. Record the asset types checked and state the
   coverage limit. Record each organization, folder, and project scope
   searched. The authority result covers only those scopes. Authority held on
   any other resource is unverified. Do not record the authority criterion as
   met for a resource outside the searched scopes unless another control bounds
   it. Record the provider `attributeMapping` so the operator can identify
   which `principal://` subjects a repository workflow can obtain. Then run:

   ```bash
   gcloud asset analyze-iam-policy \
     --project=it-gcp-octo-fullsend \
     --identity="principalSet://iam.googleapis.com/projects/554959098399/locations/global/workloadIdentityPools/fullsend-inference/attribute.repository/redhat-et/ProtoBot" \
     --format="yaml"
   gcloud iam workload-identity-pools providers list \
     --project=it-gcp-octo-fullsend \
     --location=global \
     --workload-identity-pool=fullsend-inference \
     --format="yaml(name,attributeCondition,attributeMapping,oidc.allowedAudiences)"
   gcloud iam workload-identity-pools providers describe gh-redhat-et-protobot \
     --project=it-gcp-octo-fullsend \
     --location=global \
     --workload-identity-pool=fullsend-inference \
     --format="yaml(attributeCondition,attributeMapping,oidc.allowedAudiences)"
   ```

   Expected results:

   - If the maintainer keeps `roles/aiplatform.user`, the repository
     `principalSet` has only that role. If the maintainer adopts a narrower
     role, the `principalSet` has only that narrower role.
   - No `principal://` grant in the `fullsend-inference` pool adds authority
     beyond the assessed role. Assess both `principalSet` and `principal://`
     grants against the provider's `attributeMapping` and the subjects that
     repository workflows can obtain.
   - No inherited, folder, organization, resource-level, pool-scoped, or
     provider-scoped binding adds authority.
   - No applicable public grant (`allUsers` or `allAuthenticatedUsers`) adds
     authority to the WIF identity or to the Vertex AI resources it can reach.
     A negative test against a different resource does not rule out a public
     grant on an applicable resource. Record every public grant found.
   - The attribute condition equals
     `assertion.repository == 'redhat-et/ProtoBot'`.
   - Every provider in `fullsend-inference` has a checked `attributeCondition`
     and `attributeMapping`.
   - `oidc.allowedAudiences` includes `fullsend-mint`.
   - A failed or incomplete query is not a pass. A successful empty
     public-grant or `principal://` search means no matching grants and is a
     valid result. An empty role result is not a pass. Record all IAM
     conditions.

2. **Query `roles/aiplatform.user` permissions.** Run:

   ```bash
   gcloud iam roles describe roles/aiplatform.user \
     --format="yaml(includedPermissions)"
   ```

   Record the permission list. Confirm the `aiplatform.customJobs.create` risk
   and inspect which service account custom jobs use and whether the principal
   can select one.

3. **Query mint status and configuration.** From an operator session with
   `roles/cloudfunctions.viewer` and `roles/secretmanager.viewer`, run:

   ```bash
   fullsend mint status --project it-gcp-octo-fullsend --region us-central1
   ```

   Alternatively, from a GitHub Actions job in an enrolled repository with
   `id-token: write`, run:

   ```bash
   fullsend mint status --mint-url "$FULLSEND_MINT_URL"
   ```

   The `--mint-url` variant reports roles, workflow host repositories,
   version, and commit only. Record per-repo WIF repositories from the
   `--project` mode output or the Cloud Run revision environment below.

   Read the authoritative Cloud Run revision environment directly (requires
   `roles/run.viewer`) and record the serving revision name:

   ```bash
   gcloud run revisions describe <serving-revision> \
     --project=it-gcp-octo-fullsend \
     --region=us-central1 \
     --format="yaml(spec.containers[0].env)"
   ```

   Record the roles, per-repo WIF repositories, workflow host repositories,
   version, and commit. Confirm whether the live commit equals the inspected
   commit `c34159a7bda2872758778b456b6fb9b9e211bd62`, or re-inspect the live
   version. A `"degraded"` status or a value of
   `(default: fullsend-ai/fullsend)` is not a pass. Record
   `ALLOWED_WORKFLOW_FILES`, `ALLOWED_ROLES`, `CUSTOM_ROLE_PERMISSIONS`,
   `PER_REPO_WIF_REPOS`, and `WORKFLOW_HOST_REPOS` from that environment. Status
   output alone cannot prove the absence of a caller binding. Confirm whether a
   configuration key binds the caller workflow ref. If a server-side control
   exists, verify both outcomes: the control accepts the coordinator caller and
   it denies an unauthorized same-repository branch caller. Record both results.
   If none exists, record that the current unbound mint requires the fallback
   controls. If the maintainer accepts the risk instead of adding a control,
   record that decision.

4. **Inspect the sandbox configuration after issues #365 and #367 land.**
   Inspect `env.sandbox`, expanded `host_files` contents, `providers`,
   `api_servers`, and the run's resolved `forge write:` line:
   - Allowed: the Vertex WIF external-account file (must have
     `type: external_account`, a `credential_source.file`, and no
     `service_account_impersonation_url`) and the OIDC token file. If a
     `service_account_impersonation_url` is present, reject the file or repeat
     the IAM queries with the impersonated service account and record the
     result.
   - Prohibited: `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN`,
     `GITHUB_ENTERPRISE_TOKEN`, `PUSH_TOKEN`, or `REVIEW_TOKEN` in any
     `env.sandbox` key or value (including a different key that expands a
     prohibited token), any host file that contains a GitHub token, and any
     provider or `api_servers` entry that authenticates to GitHub (not only
     `github`, `github-ro`, and `github-proxy`).
   - `env.runner` is allowed and does not reach the sandbox.

5. **Run a live API boundary test.** With the WIF credential, confirm that
   `aiplatform.endpoints.predict` succeeds. If the chosen role grants
   `resourcemanager.projects.list`, confirm that it succeeds and record it as
   an allowed exception. If the chosen role does not grant it, record the
   denial as the expected result. Confirm that a non-Vertex service such as
   Cloud Storage is denied.

6. **Record verification results.** Record all results in a dated amendment
   block in this ADR using `**[Amended Month Year]**`, and in
   [issue #373][issue-373]. Do not rewrite existing lines.

## Consequences

- **Risk acceptance and remaining gates.** On 2026-12-04, the maintainer
  accepted the recorded risks for coordinator adoption. Adoption remains gated
  on the implementation and smoke-test items in
  [Adoption gates](#adoption-gates).
- **Inference gateway tradeoff.** The inference gateway remains the preferred
  security option if a hosting change is authorized, but it does not fix the
  mint caller-binding gap.
- **Mechanism changes.** Any future change to the inference credential
  mechanism requires a new ADR.
- **Follow-up issues.** Open follow-up work for a server-side caller
  allowlist in the hosted mint and for the blocked Asset Inventory, Cloud Run,
  and mint status checks.

### Accepted risks

On 2026-12-04, the maintainer accepted these risks for the coordinator
adoption:

- **Broad inference role.** The repository principal set has
  `roles/aiplatform.user`. The role grants the Vertex AI API plus read-only
  project metadata, including `aiplatform.customJobs.create` and other
  capabilities beyond model invocation. The strict issue #373 criterion is not
  met. The grant is pre-existing and shared with existing agents (and the
  project-level binding is shared with Hermes). The coordinator adds no new
  principal.
- **Mint caller binding.** Source inspection of the pinned commit shows the
  hosted mint does not bind the caller workflow. Any repository writer can add
  a branch workflow that mints an enrolled role, including the `retro` write
  role with `pull_requests: write` and `issues: write`. The gap is pre-existing
  and shared. The coordinator adds no new role or mint path. The `retro` token
  cannot push code.

**Residual uncertainty.** Inherited, folder, organization, resource-level,
public, and individual-principal IAM grants, and the live mint configuration,
remain unverified. The live checks are tracked in [issue #735][issue-735].
This uncertainty is not a separate accepted risk. The maintainer's acceptance
covers the two risks above.

The same repository inference route and hosted mint are shared with existing
agents. This acceptance covers the coordinator adoption. It does not re-decide
the risk disposition for existing agents.

### Adoption gates

1. Align the coordinator caller pin in Appendix C with the inspected v0.58.0
   commit, or inspect the pinned version.
2. [Issue #365][issue-365] and [issue #367][issue-367] implement the WIF
   delivery and GitHub exclusions.
3. The Step 4 sandbox inspection confirms the allowed WIF credential files and
   no GitHub token, token-bearing host file, GitHub-authenticating provider, or
   authenticated GitHub proxy.
4. The [issue #374][issue-374] smoke test completes, followed by
   [issue #375][issue-375].

Live IAM and mint checks are follow-ups, not blocking after the 2026-12-04 risk
acceptance.

## Related Documents

- [ProtoBot V2 Design, Appendix C][v2-appendix-c]
- [Architecture, Appendix C][arch-appendix-c]
- [ADR-0004: Adopt ProtoBot V2][adr-0004]
- [Fullsend ADR 0025: Provider Credential Delivery for Sandboxed
  Agents][fullsend-adr-0025]
- [Fullsend ADR 0137: Inference Gateway Credential Route][fullsend-adr-0137]
- [Fullsend Inference Gateway Operator Guide][fullsend-gateway-guide]
- [Google Cloud IAM: Agent Platform Roles][gcp-aiplatform-roles]
- [Google Cloud Agent Platform: Access Control][gcp-agent-platform-ac]
- [Issue #365][issue-365]
- [Issue #367][issue-367]
- [Issue #371][issue-371]
- [Issue #373][issue-373]
- [Issue #374][issue-374]
- [Issue #375][issue-375]

Note: The remaining Appendix C link definitions in
[ProtoBotV2.md][v2-appendix-c] and [architecture.md][arch-appendix-c] still
point to v0.45.0 (`3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74`). Adoption gate 1
requires aligning them with v0.58.0 or re-inspecting the pinned version.

[adr-0004]: 0004-adopt-protobot-v2.md
[v2-coord-integration]: ../architecture/ProtoBotV2.md#repository-owned-coordinator-and-fullsend-integration
[arch-coord-integration]: ../architecture.md#repository-owned-coordinator-and-fullsend-integration
[v2-appendix-c]: ../architecture/ProtoBotV2.md#appendix-c-coordinator-execution-contract
[arch-appendix-c]: ../architecture.md#appendix-c-coordinator-execution-contract
[fullsend-adr-0025]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/docs/ADRs/0025-provider-credential-delivery-for-sandboxed-agents.md
[fullsend-adr-0137]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/docs/ADRs/0137-inference-gateway-credential-route.md
[fullsend-gateway-guide]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/docs/guides/infrastructure/inference-gateway-operator.md
[provisioner-grant]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/dispatch/gcf/provisioner.go#L1410-L1416
[provisioner-cond]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/dispatch/gcf/provisioner.go#L1556-L1570
[render-env]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/agentnew/render.go#L161-L165
[render-hostfiles]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/agentnew/render.go#L189-L196
[run-oidc-deny]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/cli/run.go#L3669-L3678
[claims-struct]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/mintcore/claims.go#L11-L17
[claims-auth]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/mintcore/claims.go#L86-L94
[claims-validate]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/mintcore/claims.go#L108-L154
[mint-token-action]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/actions/mint-token/action.yml
[mint-token-level]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/actions/mint-token/action.yml#L13-L19
[mint-token-body]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/actions/mint-token/action.yml#L59-L61
[reusable-dispatch]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/workflows/reusable-dispatch.yml
[reusable-skip]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/workflows/reusable-dispatch.yml#L2947
[reusable-checkout]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/workflows/reusable-dispatch.yml#L3180-L3185
[reusable-mint]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/workflows/reusable-dispatch.yml#L3235-L3241
[gcp-aiplatform-roles]: https://docs.cloud.google.com/iam/docs/roles-permissions/aiplatform
[gcp-agent-platform-ac]: https://docs.cloud.google.com/gemini-enterprise-agent-platform/machine-learning/general/access-control
[issue-365]: https://github.com/redhat-et/ProtoBot/issues/365
[issue-367]: https://github.com/redhat-et/ProtoBot/issues/367
[issue-371]: https://github.com/redhat-et/ProtoBot/issues/371
[issue-373]: https://github.com/redhat-et/ProtoBot/issues/373
[issue-374]: https://github.com/redhat-et/ProtoBot/issues/374
[issue-375]: https://github.com/redhat-et/ProtoBot/issues/375
[issue-735]: https://github.com/redhat-et/ProtoBot/issues/735

**[Amended December 2026, #373]**

On 2026-12-04 the maintainer directed that issue #373 close with PR #716. The
remaining adoption scope is owned as follows:

- Caller-pin alignment: [issue #371][issue-371] and
  [issue #513](https://github.com/redhat-et/ProtoBot/issues/513).
- Sandbox inspection: [issue #367][issue-367] and [issue #374][issue-374].
- Smoke tests: [issue #374][issue-374] and [issue #375][issue-375].
- Live IAM and mint verification, and the server-side caller allowlist
  recommendation:
  [issue #735](https://github.com/redhat-et/ProtoBot/issues/735).

The live checks and the allowlist are follow-ups. They do not block adoption.
The risk acceptance in [Accepted risks](#accepted-risks) remains in force.

**[Amended December 2026, #735]**

The maintainer decided on 2026-12-07 to close
[issue #735](https://github.com/redhat-et/ProtoBot/issues/735) as
**Not Planned**. Issue #735 will not run these checks. This amendment
supersedes every earlier statement that these checks are follow-ups or are
tracked in issue #735, including the header, Mint trust and caller
authorization, items 1 and 2, Consequences, Adoption gates, Accepted risks,
and the #373 amendment. The status labels in
[Verification results](#verification-results) are adoption-time records. The
current disposition follows in this block.

- Rationale: ProtoBot code makes no direct cloud API call and holds no cloud
  credentials. Inference runs inside the Fullsend sandbox with a short-lived
  scoped WIF credential that Fullsend delivers. The coordinator reuses the
  existing repository principal set (condition
  `assertion.repository == 'redhat-et/ProtoBot'`, mapped to
  `attribute.repository`) and the `retro` role. This repository needs no
  server-side role, mint, or IAM change. Remaining verification needs external
  operator and hosting-team access. Operators need GCP project access with
  Cloud Asset, Cloud Run, and Cloud Functions APIs enabled, plus mint-project
  access. A hosted-mint caller allowlist requires action from the Fullsend
  hosting team.
- Caller-allowlist recommendation: The server-side caller allowlist
  recommendation in [Mint trust and caller
  authorization](#mint-trust-and-caller-authorization), item 1, remains open
  and has no tracker in this repository. The #373 amendment tracked it in
  issue #735. This amendment supersedes that tracking statement.
- Residual uncertainty: Inherited, folder, organization, resource-level,
  public, and individual-principal IAM grants remain unverified. The live mint
  role allowlist (`ALLOWED_ROLES`), per-repo WIF repositories
  (`PER_REPO_WIF_REPOS`), workflow host repositories (`WORKFLOW_HOST_REPOS`),
  and allowed workflow files (`ALLOWED_WORKFLOW_FILES`) remain unverified. The
  live hosted-mint commit remains unknown.
- Accepted risks: The maintainer's 2026-12-04 acceptance in
  [Accepted risks](#accepted-risks) remains in force. The broad
  `roles/aiplatform.user` grant stays accepted (Broad inference role in
  [Accepted risks](#accepted-risks) and
  [Inference credential mechanism](#inference-credential-mechanism), item 3).
  The missing mint caller-workflow binding stays accepted (Mint caller binding
  in [Accepted risks](#accepted-risks) and
  [Mint trust and caller authorization](#mint-trust-and-caller-authorization),
  item 1).
- Owner and revisit triggers: The maintainer owns this disposition. Any change
  to the inference credential mechanism requires a new ADR per the
  mechanism-change rule in [Consequences](#consequences), which covers
  inference only. A change to the mint mechanism also requires a new ADR.
  Verification reopens if the set of repository workflows that request
  `id-token: write` changes, or if a workflow other than `fullsend.yaml` and
  `prioritize.yml` requests it. Verification also reopens if a new repository
  or principal set is added.
- Separate repository-side blockers: Closing
  [issue #735](https://github.com/redhat-et/ProtoBot/issues/735) does not
  cover or close separate repository-side blockers.
  [Issue #369](https://github.com/redhat-et/ProtoBot/issues/369) tracks the
  missing `post_script`.
  [Issue #371](https://github.com/redhat-et/ProtoBot/issues/371) tracks the
  missing caller workflow.
- Open checks: The checks below remain `unverified` or `blocked`, and no check
  is `pending` today:
  - [Inference credential mechanism](#inference-credential-mechanism), item 2:
    inherited, folder, organization, resource-level, and public bindings
    remain `unverified`.
  - [Mint trust and caller authorization](#mint-trust-and-caller-authorization),
    items 1 and 2: the live role allowlist and live configuration remain
    `unverified`.
  - [Verification results](#verification-results): inherited, resource-level,
    and public grants, and the live mint policy, remain `unverified`. Asset
    Inventory, Cloud Run, and mint status remain `blocked`.
    [Issue #365](https://github.com/redhat-et/ProtoBot/issues/365) closed when
    [PR #708](https://github.com/redhat-et/ProtoBot/pull/708) merged the
    coordinator harness (`.fullsend/harness/protobot-coordinator.yaml`, merge
    commit `3d654a2`, 2026-12-04).
    [Issue #367](https://github.com/redhat-et/ProtoBot/issues/367) closed when
    [PR #729](https://github.com/redhat-et/ProtoBot/pull/729) merged the
    pre-script (`.fullsend/scripts/pre-protobot-coordinator.sh`, merge commit
    `f84b782`, 2026-12-04). This amendment supersedes the `not yet merged`
    cell in [Verification results](#verification-results). Current status: the
    implementation merged. The runtime sandbox inspection remains adoption
    gate 3.
  - [Accepted risks](#accepted-risks), Residual uncertainty: inherited,
    folder, organization, resource-level, public, and individual-principal IAM
    grants and the live mint configuration remain `unverified`.

This amendment updates
[Architecture, Appendix
C](../architecture.md#appendix-c-coordinator-execution-contract) (with
[Environmental Constraints](../architecture.md#environmental-constraints) and
[Repository-owned coordinator and Fullsend
integration](../architecture.md#repository-owned-coordinator-and-fullsend-integration))
and its mirror in
[ProtoBot V2 Design, Appendix
C](../architecture/ProtoBotV2.md#appendix-c-coordinator-execution-contract).

**[Amended December 2026, #371]**

[PR #821](https://github.com/redhat-et/ProtoBot/pull/821) aligned the
Appendix C coordinator caller pin and all Appendix C link definitions in
`docs/architecture.md` and `docs/architecture/ProtoBotV2.md` with the
inspected v0.58.0 commit (`c34159a7bda2872758778b456b6fb9b9e211bd62`). This
satisfies [Adoption gates](#adoption-gates), item 1. The Context paragraph and
the Note above record the pre-alignment state, and this amendment supersedes
their statements that Appendix C still names v0.45.0. The repository-side
blocker for the missing caller workflow in the #735 amendment is resolved by
the same pull request.

The same pull request also moved the `fullsend-runner` link definition in
[Repository-owned coordinator and Fullsend
integration](../architecture.md#repository-owned-coordinator-and-fullsend-integration)
to the same v0.58.0 commit, with its line range re-derived for that commit, in
both architecture documents. That definition sits outside Appendix C, so the
sentence above about Appendix C link definitions does not cover it.

The new caller `.github/workflows/protobot-coordinator.yaml` requests
`id-token: write` on its `coordinator` job, which calls the pinned
`reusable-dispatch.yml` and keeps the permission envelope of the installed
shim `fullsend.yaml`. Before the pull request, only `fullsend.yaml` and
`prioritize.yml` requested it. A third workflow now does, which crosses the
revisit trigger in the Owner and revisit triggers bullet of the #735
amendment: verification reopens if a workflow other than `fullsend.yaml` and
`prioritize.yml` requests `id-token: write`. No native job in the caller mints
or receives an App token; the OIDC token serves Fullsend's own mint inside the
reusable workflow. The maintainer owns the disposition and has not recorded
one. The options are to reopen verification, or to record that the accepted
Mint caller binding in [Accepted risks](#accepted-risks) covers the caller.
Until the maintainer decides, this amendment adds and rewords no accepted risk
and leaves [Accepted risks](#accepted-risks) unchanged.

This amendment changes only this record.
