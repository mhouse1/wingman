# Wingman Security Requirements

**UID**: DOC-SEC \
**Prefix**: SEC-

Security properties of MetalStorm Wingman. The repository is public on
GitHub, and the machines that run wingman hold game logins in their Wine
prefixes. Each requirement states the property only; the evidence and the
test that pins it are named in its rationale.

## No Wine registry copy is tracked in git

**UID**: SEC-001 \
**Status**: Draft

**Statement**: The only Wine or Windows registry file tracked in the repository shall be
the filtered keybindings export, scripts/metalstorm-keybindings.reg, and
that file shall hold no identity entry: no login token, account id, device
id, e-mail pin request, error-report address, chat history or session id.
No other tracked file shall carry a registry header or a registry entry for
an identity key. .gitignore shall cover whole registry copies (user.reg,
system.reg, userdef.reg and *.reg.bak) anywhere in the tree.

**Rationale**: A full copy of the main prefix's user.reg was committed as
scripts/metalstorm-user.reg.bak in 3d4496f (2026-06-15) and deleted in
27b376f (2026-07-03). Deleting it did not take it out of the public history:
it carried a filled-in auth_token, selectedAccountId,
generatedDeviceIdentifier and outbound_email_pin_request. The game has since
replaced the token (checked by hash on 2026-12-03), but whether the server
still accepts the old one is not known. .gitignore alone does not hold this
line, because `git add -f` overrides it and it has no effect on a path that
is already tracked. The identity keys are the ones
scripts/sync-metalstorm-settings.py refuses to copy (_IDENTITY_MARKERS), so
the export and this check share one list. Pinned by
tests/test_no_registry_files_tracked.py, which runs in `make test` and in the
opt-in pre-push hook (`make hooks`).
