# Exact-tree PR publisher

`enforcement.pr_publisher` copies the tested tree of an open staging PR into a
separate App-authored draft PR in the same `ctrl-alt-keith` repository. The
commit uses the pinned bot signer. Identical requests return the existing PR;
updates use a branch lease. Uncertain writes stop for remote inspection.

The request binds repository name and ID, current base SHA, staging PR and
head/tree, complete changed-file manifest, and one successful first-attempt
`pull_request` test run for that exact source. The caller chooses adequate
tests. The privileged process reads staged files as data and never executes
them. It accepts up to 128 regular-file paths and 8 MiB of new bytes;
`.github/workflows/` changes are excluded.

`enforcement.hosted_publisher` validates the request before broker access,
checks a reviewed Enforcement checkout, reads the App key and (for publish) the
signer key on the private runner, and mints a token for only the destination
repository.
Both operations use Contents and Pull requests write, and Actions and Checks
read, scoped to the target repository. Finalize checks the exact
output and draft state, requires every observed check run to succeed, and
requires every caller-named check to be present. The GO verdict, review digest,
and check names are caller attestations, not fetched review evidence or
discovered repository policy. Neither operation merges or enables auto-merge.

Dispatch `pr-publisher.yml` on the private host's reviewed `main` with
`approved_sha` equal to that host SHA, `publisher_lane` set to
`<repository_id>-<source_pr>`, and `mode` set to `hosted-publish` or
`hosted-finalize`. Set `publisher_request_json` to `{"publication": ...}`
using `pr_publisher.Request` fields; for finalize add `"finalize": ...` using
`hosted_publisher.Finalize` fields. Request `return_run_details: true` at the
workflow-dispatch API top level and use its run ID for readback.

The thin private workflow in `secrets-lifecycle` supplies the protected runner,
exact host and Enforcement revisions, per-source serialization, and 1Password
binding. Its repository environment must be restricted to reviewed `main`.
Only the reviewed, pinned workflow may receive the broker secret. Qualify the
new host before retiring the Incubator route; keep one active publisher route
during cutover. Human approval remains required for merge.

## Partial publication recovery proposal

If the first push lands before draft creation, an ordinary retry stops when it
finds the branch without a PR. The publisher verifies the pinned SSH signer
before the push. A later GitHub commit read supplies GitHub's verification
result and author and committer metadata. The signed payload covers the tree,
parent, and staging PR number. The full request, approved publisher run,
destination repository, and ref update are outside that binding. An uncertain
outcome diagnostic can help locate the commit. The current publisher lacks a
trusted recovery record covering the write and the draft attempt.

Keep those cases report-only under the current contract. A future recovery
mode would open at most one draft after all of the following are established:

1. Before the first push, the trusted publisher records the exact request in
   durable storage protected from dispatch inputs. The record binds staging PR
   head, tree, manifest and test run to approved host and engine revisions,
   run and attempt, repository name and ID, base ref and SHA, derived
   destination ref, expected absent prior ref, signed commit SHA, and pinned
   signer. Retrieve this record from its owner. Independently verify that the
   expected publisher App created that ref at that commit, and verify the
   fetched commit, tree, sole parent and actual signing key. A supplied SHA or
   copied log is insufficient provenance. Earlier runs without this evidence
   stay report-only.
2. The operator approves one draft creation against that exact evidence. At
   execution, refresh the repository, current base, staging PR and test run,
   destination ref and all-state PR listing for the head. A missing read,
   mismatch, or existing PR in any state stops recovery. Use a write scope
   limited to PR creation and the necessary reads. Verify with the public key.
3. Qualify how the head, base and PR state are kept stable through creation.
   GitHub creates PRs using ref names without an expected head or base SHA.
   Per-source runner serialization alone cannot exclude other writers, and
   post-create readback can detect a race only after the write. Keep recovery
   report-only until this precondition can be enforced. See the [GitHub PR
   creation API](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request).
4. Claim and record the draft attempt durably before sending the create request.
   Read back the App author, source marker, open draft state, exact base and
   head, and absence of auto-merge on success. If the response or readback is
   ambiguous, inspect the ref and all-state PR listing. An exact existing
   draft can be reported as observed. If the result
   remains unknown, retain the stop even when a listing returns empty. The
   single draft attempt is the entire write scope.

The outstanding contract decisions are who writes and verifies durable push
and draft-attempt evidence, and what enforces ref and PR stability through
creation. Before a separate host rollout, qualify those decisions with
synthetic cases for missing or mismatched evidence, a moved ref or existing PR,
and a lost create response both with and without an observable draft. Assert
zero writes for failed preconditions and at most one create request across an
ambiguous outcome.

## Fixed CAK-424 browser-vm creator

`browser_vm_create_gate` binds one reviewed, fixed comment source, reviewed
publisher workflow bytes, and first publisher attempt before key access. The
runtime rechecks that inventory immediately before the create POST. The source
and publisher digests are a signed-code decision binding; the owner must still
approve the exact merged heads and one marker separately. `browser_vm_create`
pins the Automation
App and organization installation, requires all-repository selection, mints
only Repository creation write with optional Metadata read, and issues at most
one explicit private `browser-vm` create request. It validates the response
and a separate exact repository readback, then revokes the token. Unknown
creation or revocation outcomes stop without retry. No signing, initial push,
PR creation, or general repository-create parameter is in this mode. The
host's fixed bridge and approval/cleanup procedure live in Secrets Lifecycle's
`docs/pr-publisher-runner.md`.
