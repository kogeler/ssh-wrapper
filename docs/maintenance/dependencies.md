# Dependencies

## Ownership

`uv.lock` is the only committed Python dependency lock. It is one universal
resolution for CPython 3.13 and 3.14 that pins every maintainer tool to an
exact version and its published artifact hashes. Only uv, through `make lock`
or `make refresh-dependencies`, or Dependabot's native `uv` integration may
change it; never edit it by hand.

Root `pyproject.toml` owns empty runtime metadata and the requirements the
lock satisfies. Maintainer tools live in standard dependency groups, each with
a lower bound only:

| Group | Environment | Purpose |
| --- | --- | --- |
| `dev` | `dev` | Ruff, mypy, Bandit, and dependency audit |
| `test` | `test` | pytest, asyncio support, and branch coverage |
| `package` | `package` | standard wheel and sdist construction only |
| `docs` | `docs` | strict MkDocs site build |

Direct dependencies do not overlap between groups. No group is installed by
default, no group is published as a package extra, and no environment installs
this checkout. Installed PEP 561 smoke uses mypy from the `dev` environment;
the packaging environment therefore contains no type checker or standalone
executable builder. The build-system setuptools range describes backend
capability; the exact backend used by project builds is the setuptools version
that `uv.lock` resolves for the `package` group, and distribution verification
reads the wheel generator version from there.

Make installs exactly one uv, hash-pinned in `tools/uv/requirements.txt`, into
the machine-scoped `uv` environment with `--require-hashes
--only-binary=:all: --no-deps`. Every other environment is created with
`uv sync --locked --no-build --only-group <group>` for exactly the selected
`PY`: a stale lock fails instead of being rewritten, third-party packages must
be published wheels, and uv neither downloads nor prefers its own
interpreters. CI's distribution job combines only the packaging tools needed
to construct archives with the `dev` group's mypy for an installed-package
typing check; publication downloads the already gated archives and installs no
build tools.

There is no third-party product-license inventory because the runtime
dependency set is empty and none of the maintainer dependency groups is
redistributed in the wheel or sdist. Distribution verification instead checks
that the project's MIT license is present and exact. Adding any runtime or
redistributed third-party dependency also requires adding an owned license
inventory before release.

The test-only SSH server image is separate from Python dependency groups and is
never published or included in the wheel or sdist. Its owning
`tests_acceptance/server/Containerfile` pins the base image by digest and Debian
packages through a dated signed archive snapshot. Update those pins deliberately
and run `make test-acceptance` and `make ci`; do not install or version-match an
SSH server on the client host. `make acceptance-image` rebuilds from that narrow
context and keeps its image ID under the selected machine's environment root.
This includes the image-owned `tini` init process; engine injection of a host
`catatonit` or `docker-init` binary is disabled, not added as a host prerequisite.
For live tests, Podman runs rootless with its host `pasta` helper from the `passt`
OS package, using a direct per-container network rather than a shared bridge.
Docker remains supported through its native network stack. This host engine
prerequisite adds no dependency to the library or its Python lock.

## Updates

1. Change a lower bound in the appropriate dependency group only when a newer
   minimum is required. Run `make lock` after editing `pyproject.toml`.
2. Use `make refresh-dependencies` for a deliberate whole-graph upgrade within
   the declared bounds.
3. Review every changed version in the `uv.lock` diff.
4. Run `make lock-check`, `make audit`, and the affected gates; review
   `make audit-raw` and `make outdated`.

`make lock-check` runs `uv lock --check`. A newly published upstream release
alone never invalidates a committed compatible lock, and no repository code
defines a second notion of lock equivalence. `make dependency-validate`
enforces only the ownership shape that uv does not: empty runtime metadata,
four disjoint lower-bounded groups, a lock containing only hashed PyPI wheels,
and one exact uv pin. Both lock-writing targets finish with that validation.
Do not bypass Make or hand-edit the lock to perform an update.

Dependabot is configured so that its pull requests never block each other:

- The `uv` ecosystem updates the complete graph, direct and transitive, in one
  grouped version update. `increase-if-necessary` keeps in-range releases to a
  lock-only change and raises a lower bound in the same pull request only when
  a release falls outside it.
- Every ecosystem allows at most one open version update and rebases it
  automatically, so no two Dependabot branches rewrite the same lock.
- All security fixes for an ecosystem arrive in one grouped security update, so
  fixing one advisory never fails on another still-open advisory.
- A seven-day cooldown delays version updates, but not security updates, until
  a release has been public for a week.
- The `pip` ecosystem for `/tools/uv` updates the hash-pinned uv; GitHub
  Actions updates are grouped the same way.

GitHub reads `uv.lock` natively for the dependency graph, Dependabot alerts,
and Dependency Review; the repository submits no separate snapshot.

## Vulnerability audit

`make audit` exports every locked group with `uv export` and audits the export
and the hash-pinned uv strictly with pip-audit. Every finding must match an
exact package, version, and advisory exception with a review reason in
`.github/dependency-audit-exceptions.json`. With `AUDIT_BASE_REF=<commit>` the
same audit also exports and audits that commit's lock and uv pin and fails only
for advisories the change introduces. An advisory already affecting the same
package in the base is reported as a warning: the change neither caused it nor
is expected to fix it, and the grouped security update does. A base without a
comparable lock is audited strictly. Stale exceptions are warnings in both
modes, so an update that removes a vulnerable package is never blocked by a
file only a human can edit; remove them in the next change.

Pull-request CI uses the pull-request base; a release run and a manual run audit
the complete graph strictly, so a release never publishes a known unreviewed
vulnerability. The [dependency contract](../contracts/dependencies.md) contains
the evidence mapping.
