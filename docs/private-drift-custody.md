# Private drift custody

Organization collection runs only from a private repository. Enforcement owns
the scanner and `.github/workflows/private-workflow-drift-audit.yml`. The private
caller owns approved pins, federation policy, evidence, exceptions and notification
routing. No private host names, target inventory or policy IDs belong in public
configuration. Missing, partial or failed collection is not clean.

## Keyless caller contract

Use the top-level caller path `.github/workflows/workflow-drift-audit.yml` on main,
manual `workflow_dispatch` only, with no arbitrary workflow inputs. Pass the
reviewed `engine_sha` and accepted numeric `caller_repository_id` /
`caller_owner_id` as literal private configuration. Supply `app_client_id` through
a repository-scoped nonsecret variable whose exact value is read back against
the existing App identity during setup.
Grant only `contents: read` and `id-token: write`; pass no secrets or PEM. The
reusable workflow rejects retries, other events, other caller paths/branches,
identity mismatches and public/internal/unverifiable callers before App auth.

Call the reusable workflow at a reviewed full SHA identical to `engine_sha`.
Both pins must be reachable from approved Enforcement main. `job_workflow_ref`
pins workflow YAML only; engine equality is a caller-review invariant, not a
provider guarantee. Verify both pins after every update. The private caller should also compare its own
accepted repository/owner IDs, main and manual event before entering the reusable
job. Caller-supplied IDs are consistency checks, not an independent authorization
grant: a caller can edit its own inputs. The App's provider-enforced policy below
is the boundary excluding unrelated callers. A source guard alone cannot do that.

The token action is pinned to upstream v3.5.0 commit
`acaece7d8da19e4b5d04e168913c70a76932682e`, whose OIDC mode requests audience
`https://github.com/login/oauth`. It uses client ID without `private-key`.
Explicit Contents-read/Metadata-read requests and default post-job revocation
remain; there is no alternate credential or automatic PEM fallback. Omitting a
repository subset deliberately preserves the existing installation-wide coverage.

## Provider trust and qualification

App federation is public preview for private organization-owned Apps. The owner
must confirm actual eligibility and configure one policy for the private caller:

| Claim | Exact expectation |
| --- | --- |
| `iss` | `https://token.actions.githubusercontent.com` |
| `aud` | `https://github.com/login/oauth` |
| `repository` | The one approved private host, not Enforcement |
| `repository_id`, `repository_owner_id` | Independently read numeric identities |
| `repository_visibility` | `private` |
| `ref` | `refs/heads/main` |
| `workflow_ref` | The private top-level caller path above, at main |
| `event_name` | `workflow_dispatch` only |
| `job_workflow_ref` | This reusable workflow at its exact approved commit |

GitHub matches the top-level caller even when it invokes a reusable workflow;
`job_workflow_ref` is an additional supported restriction, not a substitute.
Inspect the complete existing App policy set: matching any policy is sufficient,
so another broad policy could defeat this confinement. Do not create or silently
delete policies here. No public caller, wildcard or schedule is admitted. Consider the supported
`runner_environment: github-hosted` claim as additional hardening; if unavailable,
record that limitation without a new blocking gate. If the
provider cannot express an expected claim, stop for a concrete disposition before
trust setup; do not silently weaken it. The private policy/readback must not be
published in this repository.

A trusted workflow can request the App's full existing installation permissions;
the policy cannot force the narrower token request. App grant scope, caller
writers, trusted code and reviewed dependency pins therefore remain material.
Do not execute audited target code. Compromised owner/provider and later visibility
changes remain risks; no independent second human or per-run approval is required.
The official policy-creation guide also documents restrictions on App ownership
transfer and public-visibility changes while federation policies exist.

Qualification is one separately approved private manual run, not a schedule.
Check actual caller/job identities, successful auth, inventory/hydration/report,
private log/artifact access and token cleanup. Two inventories using the same
credential cannot independently prove whole-org enumeration; retain the separate
All-repositories selection evidence and label unavailable selection evidence.
Local fixtures prove guard and output-routing contracts, not live policy rejection
or runtime isolation. No live negative-caller test is implied.

All steps in this job have the OIDC request capability, including reviewed
setup, dependency and canonical-test code. Step-local token environment variables
do not isolate that capability. This bounded implementation accepts that risk for
the exact reviewed pins rather than adding a second job. Revisit if untrusted code
would enter the job. Record caller workflow/ref/SHA separately from engine identity;
the recorded declared reusable ref is expected configuration, not decoded claims.

The upstream action retries some network/5xx failures and warns if post-job
revocation fails. A green job or pre-post summary is not cleanup proof. Inspect
the post step; classify failed/uncertain auth or cleanup as unqualified, reconcile
before any new dispatch, and use actual issuance/expiry evidence where needed.
Do not add a fresh arbitrary waiting period or claim every possibly issued token
was observed. Preview failure leaves collection unavailable; PEM recovery is a
separate decision only if needed.

## Private evidence and cutover

Host-scoped `GITHUB_TOKEN` verifies privacy before App auth and again before
artifact upload. Later visibility/access changes can still expose retained
evidence. There is no public callback, report, comment, aggregate or status feed.
Public CI uses synthetic data only. Names, inventory, revisions, raw scanner
output, stderr and diagnostics stay in private run logs/artifacts with 14-day
retention; raw evidence must not enter Git or review requests. Credential material
is prohibited even in private evidence. Notification routing remains private
caller work, not an implicit new notifier.

This patch removes the public collector source but does not disable a live
workflow, remove a binding, create a private host or activate any collection.
Separately pause public collection, reconcile in-flight runs, establish a credible
replacement capability, then remove the exact public App-key binding and verify
repository/inherited/environment absence. Binding removal need not wait for this
source change to merge once those prerequisites and owner authority hold. Old workflow revisions must no longer
obtain the broad key. Public stewardship's caller-scoped reader is independent.
Binding deletion and token expiry do not prove that no external key copy exists.
Make retirement of the identifiable obsolete App key a named post-qualification
completion step under separate owner authority. GitHub documents that deleting the
last key requires a replacement: if necessary, retain one fresh key in approved
owner-only custody, never provisioned to Actions. This is provider key retirement,
not automatic PEM fallback. Do not infer that a key was compromised merely because
it was delivered to a public repository workflow.

After confinement, use the approved private creator and exact signed empty-repo
baseline, including separately authorized first push. An empty repository cannot
be hydrated and must not be silently excluded. Add the reviewed private caller
and exact provider trust only after the host identity is known. Qualify manually;
keep the public workflow disabled on failure. Record the coverage gap until
private qualification succeeds. Schedule requires a later explicit decision and
corresponding reviewed caller, reusable-workflow and policy changes.

Official sources: [federation runtime](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/workload-federation-in-github-apps),
[policy claims and reusable callers](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/creating-a-workload-federation-policy-for-a-github-app),
[pinned token action](https://github.com/actions/create-github-app-token/tree/acaece7d8da19e4b5d04e168913c70a76932682e),
[private artifact access](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts).
