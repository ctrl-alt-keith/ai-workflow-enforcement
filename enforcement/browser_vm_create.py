"""Compatibility entrypoint for the fixed browser-vm creation contract."""

from enforcement import private_repository_create as core

TARGET = "ctrl-alt-keith/browser-vm"
BODY = core.body(TARGET)
ORG = core.ORG
CreateError = core.CreateError
CreateUncertain = core.CreateUncertain
NoRedirect = core.NoRedirect
# Preserve the transport testing seam used by the fixed-target contract.
urllib = core.urllib


def _allowed(method, path, payload):
    try:
        core._allowed(TARGET, method, path, payload)
    except CreateError:
        raise CreateError("GitHub request outside fixed create allowlist") from None


def api(method, path, bearer, payload=None):
    return core.api(TARGET, method, path, bearer, payload)


def create(jwt, *, transport=api, allow_create=None):
    # The legacy private host owns its pre-key gate. Preserve its optional
    # pre-POST callback and exact transport order, without widening the target.
    return core.create(jwt, requested_target=TARGET, authorized_target=TARGET,
                       authorize=lambda: True,
                       allow_create=(lambda: True) if allow_create is None else allow_create,
                       transport=transport)
