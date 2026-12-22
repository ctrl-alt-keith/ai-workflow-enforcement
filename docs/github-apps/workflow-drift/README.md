# Workflow-drift GitHub App policy audit

This directory and `policy/github-apps/workflow-drift/` define reviewed,
non-secret bootstrap intent for the existing dedicated workflow-drift GitHub
App. They do not create, configure, install, or reconcile the App.

Run the advisory audit with a non-secret receipt and, when available, a
non-secret App/JWT capture:

```sh
python3 -m enforcement.github_app_policy_audit --receipt receipt.json --live-state live-state.json
```

`--fetch-installation-repositories` makes the sole direct provider read:
`GET /installation/repositories`, using the current installation token. It
records the installation-visible repository-set hash. That read can verify a
scope snapshot, but cannot prove the organization chose **All repositories**;
the same visible set can result from a selected-repository installation.
For complete organization coverage, operators must install the App on the
`ctrl-alt-keith` organization with **All repositories** selected.

The audit reports every field as `match`, `drift`, or `unable-to-verify`.
App registration fields (URLs and webhook settings), App identity, installation
selection, effective permissions, and events require an App JWT capture path
that this implementation deliberately does not create or operate. They are
therefore never reported clean merely because the manifest or receipt agrees.

The receipt schema permits identifiers, selection/scope hash, effective
permissions/events, a key fingerprint, secret-manager reference/version,
approval metadata, and representative validation evidence. It rejects common
secret-bearing keys. Never record PEM/private-key material, webhook secrets,
or installation tokens. The manifest and receipt are desired-state and
historical evidence, not authoritative live state.

## Private keyless collection

The reusable collector uses the [private custody contract](../../private-drift-custody.md).
It authenticates through GitHub App workload federation; no PEM is passed to the
caller or reusable workflow. Existing App Contents-read/Metadata-read permissions
and All-repositories coverage are preserved. Source changes do not create a
federation policy or qualify live access.

The schema-1 receipt and advisory App-policy audit above describe legacy PEM
bootstrap evidence. They do not verify OIDC trust policies and still require key
metadata when a schema-1 receipt is supplied. Do not invent a fingerprint to fit
an OIDC deployment into that schema. Record the actual private caller/policy and
qualification in private custody; OIDC policy audit automation is outside this
change. The permission policy's Actions section now declares the keyless runtime
intent, without changing the scanner's supported evidence claims.

## Legacy key custody and recovery

The prior public collector used `WORKFLOW_DRIFT_APP_PRIVATE_KEY` directly as the
pinned token action's input. Remove public delivery, including any inheritance,
and reconcile already-minted tokens before private onboarding. Deleting the
Actions binding does not revoke the App key. Never export its value, copy it to
a shell, or publish a private target in a public exception.

If federation proves unavailable, stop and obtain a separate approved conventional
PEM recovery plan. The keyless workflow has no automatic credential fallback.
That plan must reconcile GitHub's owner-device PEM download with secure transient
handling, approved private custody and direct private Actions provisioning;
it must not send the key through chat, source, logs or evidence artifacts.
Authorize replacement generation and exact obsolete-key retirement separately.
There is no need to provision a fallback key merely to try the supported OIDC
route. Unknown key identity is not permission to revoke arbitrary App keys.

See [GitHub key management](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps)
and the private custody contract for the staged cutover. No provider mutation,
credential provisioning, workflow activation or schedule is authorized by this
repository change.
