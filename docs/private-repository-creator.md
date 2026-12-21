# Private repository creation primitive

`enforcement.private_repository_create` owns the existing Automation App's narrow
create-once mechanics. It accepts one exact requested and admitted target in the
existing organization, mandatory pre-transport and pre-POST callbacks, and no CLI.
Matching arguments do not establish authority. A trusted private host must
independently admit the exact owner-authorized request before accessing the App key.
Keep admission records, actual private targets and detailed receipts out of this
public repository, public jobs, logs and review packets.

The primitive preserves the existing App identity, installation selection and grant
contract; reduced creation-only token; private, non-auto-initialized POST; separate
same-ID/private readback; and token revocation. It never retries uncertain creation,
overwrites an existing repository, deletes a repository, signs, pushes or grants
access. An uncertain mint/create/readback/revocation stops for private reconciliation.
The creating App may gain access to the new repository; token revocation does not
remove that installation access. Current provider grants remain a host qualification.

`browser_vm_create` remains the fixed compatibility entrypoint and retains its
existing private host/gate contract. No existing workflow, authorization or pin is
changed by this extraction. `make check` covers both paths with synthetic transports.
The generic primitive is not independently usable creation authority.
