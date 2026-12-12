# Dependency Contract

## Assertions

### `DEP-001` - Dependency groups own direct tool dependencies

**Contract:** Runtime dependencies MUST remain empty. Root `pyproject.toml`
MUST declare exactly the standard `dev`, `test`, `package`, and `docs`
dependency groups, each a non-empty list of lower-bounded requirements without
exact pins, upper bounds, markers, includes, or duplicates. Direct group
dependencies MUST be disjoint. No group MAY be installed by default or published
as a package extra, and no `requirements*.in` or `requirements*.txt` file MAY
exist. The build-system requirement MUST express backend capability, with the
exact build backend resolved in the package group. The packaging group MUST
contain only the tools needed to create a standard wheel and sdist;
installed-package type smoke MUST reuse the quality group's type checker.

**Evidence:**

- [`test_dependency_groups_are_lower_bounded_disjoint_and_scoped`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_dependency_groups_are_lower_bounded_disjoint_and_scoped`
- [`test_dependency_policy_rejects_invalid_group_ownership`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_dependency_policy_rejects_invalid_group_ownership`
- [`test_runtime_imports_only_standard_library_or_local_modules`](../../tests/test_project_boundary.py) - `tests/test_project_boundary.py::test_runtime_imports_only_standard_library_or_local_modules`
- [`test_repository_automation_configuration_is_project_local`](../../tests/test_project_policy.py) - `tests/test_project_policy.py::test_repository_automation_configuration_is_project_local`

### `DEP-002` - One universal hash lock exists

**Contract:** `uv.lock` MUST be the only committed Python lock and MUST be
generated only by uv or Dependabot's native `uv` integration. It MUST cover the
declared `requires-python` range, resolve every third-party package from PyPI
to one exact version with at least one published wheel, attach a SHA-256 hash
to every artifact, and record this checkout without a duplicated version.

**Evidence:**

- [`test_universal_lock_pins_hashed_pypi_wheels`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_universal_lock_pins_hashed_pypi_wheels`
- [`test_lock_validation_rejects_unhashed_or_foreign_entries`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_lock_validation_rejects_unhashed_or_foreign_entries`
- [`test_lock_validation_rejects_sdist_only_and_forked_versions`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_lock_validation_rejects_sdist_only_and_forked_versions`

### `DEP-003` - Group installation is locked, hash-verified, and wheel-only

**Contract:** `tools/uv/requirements.txt` MUST be the only owner of one exact,
hash-pinned uv, installed with `--require-hashes --only-binary=:all: --no-deps`.
Every other development environment MUST be created with
`uv sync --locked --no-build --only-group <group>` for exactly the selected `PY`
interpreter, without uv-managed interpreter downloads, so a stale lock fails
instead of being rewritten and third-party packages come only from hashed
published wheels. No environment MAY install this checkout.

**Evidence:**

- [`test_make_installs_every_environment_from_the_locked_graph`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_make_installs_every_environment_from_the_locked_graph`
- [`test_uv_pin_is_one_exact_hashed_requirement`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_uv_pin_is_one_exact_hashed_requirement`
- [`test_make_exposes_every_governance_boundary`](../../tests/test_project_policy.py) - `tests/test_project_policy.py::test_make_exposes_every_governance_boundary`

### `DEP-004` - Jobs install only meaningful dependency groups

**Contract:** Linux quality and audit MUST use the `dev` group; compatibility
and acceptance MUST use the `test` group; distribution construction MUST use
the `package` group plus the `dev` group's mypy for installed typing smoke;
and Pages MUST use the `docs` group. No job MAY restore a pip cache.
Publication jobs MUST reuse the distribution artifact and MUST NOT install a
build group or rebuild it.

**Evidence:**

- [`test_ci_preserves_quality_python_package_and_openssh_gates`](../../tests/test_ci_policy.py) - `tests/test_ci_policy.py::test_ci_preserves_quality_python_package_and_openssh_gates`

### `DEP-005` - Lock drift is blocking and updates are explicit

**Contract:** `make lock-check` MUST run `uv lock --check` and belong to
`make policy`; a newly published upstream release alone MUST NOT invalidate a
committed compatible lock, and no repository code MAY define a second notion
of lock equivalence. Only `make lock` and `make refresh-dependencies` MAY
rewrite `uv.lock`, and both MUST finish by validating group ownership, lock
coverage, and the uv pin.

**Evidence:**

- [`test_lock_targets_rewrite_only_on_request_and_validate_ownership`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_lock_targets_rewrite_only_on_request_and_validate_ownership`
- [`test_make_exposes_every_governance_boundary`](../../tests/test_project_policy.py) - `tests/test_project_policy.py::test_make_exposes_every_governance_boundary`

### `DEP-006` - Vulnerability audit blames only the change

**Contract:** `make audit` MUST export every locked group with `uv export`,
audit that export and the hash-pinned uv strictly with pip-audit, and accept
only exact package, version, and advisory exceptions with a review reason.
Without a base it MUST fail on every unreviewed finding. With
`AUDIT_BASE_REF=<commit>` it MUST audit that commit's lock and uv pin the same
way and fail only for advisories the change introduces; an advisory already
affecting the same package in the base MUST be reported as a warning. A base
without a comparable lock MUST fall back to the strict audit. Malformed or
duplicate exceptions MUST fail; stale exceptions MUST be warnings. A fatal
pip-audit error MUST fail closed with its own diagnostic.

**Evidence:**

- [`test_audit_accepts_only_the_exact_reviewed_set`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_audit_accepts_only_the_exact_reviewed_set`
- [`test_base_relative_audit_reports_inherited_findings_as_warnings`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_base_relative_audit_reports_inherited_findings_as_warnings`
- [`test_base_relative_audit_rejects_introduced_vulnerability`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_base_relative_audit_rejects_introduced_vulnerability`
- [`test_live_audit_exports_the_universal_lock_and_uv_pin`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_live_audit_exports_the_universal_lock_and_uv_pin`
- [`test_live_audit_is_strict_without_a_usable_base`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_live_audit_is_strict_without_a_usable_base`
- [`test_live_audit_reports_fatal_pip_audit_diagnostics`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_live_audit_reports_fatal_pip_audit_diagnostics`

### `DEP-007` - The dependency graph is read natively from the lock

**Contract:** GitHub's dependency graph, Dependabot alerts, and Dependency
Review MUST read the root `uv.lock` natively. The repository MUST NOT contain a
custom dependency snapshot helper, Make target, or submission workflow.

**Evidence:**

- [`test_dependency_graph_is_read_natively_from_the_lock`](../../tests/test_dependency_governance.py) - `tests/test_dependency_governance.py::test_dependency_graph_is_read_natively_from_the_lock`
- [`test_dependency_graph_uses_the_native_lock_without_submission`](../../tests/test_ci_policy.py) - `tests/test_ci_policy.py::test_dependency_graph_uses_the_native_lock_without_submission`

### `DEP-008` - Checkout environments are machine, user, and interpreter scoped

**Contract:** All five persistent Make environments, the four dependency
groups and uv, MUST live beneath `.venvs/<machine-user-key>/<interpreter>/`.
The standard-library selector MUST derive an application-specific hash from a
valid nonzero OS machine ID and local UID, without exposing the raw identity.
CPython minors MUST use separate paths. Missing or invalid identity MUST fail
without a shared fallback. Environment recreation and `make clean` MUST leave
legacy environments and other machine, user, and interpreter environments
untouched. `make venv-path` MUST expose the same selected environment root
without requiring a direct helper invocation or exposing the raw machine
identity.

**Evidence:**

- [`test_environment_namespace_is_stable_private_and_scoped`](../../tests/test_machine.py) - `tests/test_machine.py::test_environment_namespace_is_stable_private_and_scoped`
- [`test_invalid_identity_has_no_common_fallback`](../../tests/test_machine.py) - `tests/test_machine.py::test_invalid_identity_has_no_common_fallback`
- [`test_make_scopes_every_environment_and_preserves_other_owners`](../../tests/test_machine.py) - `tests/test_machine.py::test_make_scopes_every_environment_and_preserves_other_owners`
- [`test_make_rejects_failed_namespace_selection`](../../tests/test_machine.py) - `tests/test_machine.py::test_make_rejects_failed_namespace_selection`
- [`test_venv_path_is_exposed_through_make`](../../tests/test_project_policy.py) - `tests/test_project_policy.py::test_venv_path_is_exposed_through_make`

### `DEP-009` - Dependabot updates never conflict with each other

**Contract:** Dependabot MUST use the native `uv` ecosystem for the complete
graph, including transitive packages, with `increase-if-necessary`; the `pip`
ecosystem only for `tools/uv`; and the `github-actions` ecosystem for workflow
pins. Every ecosystem MUST allow at most one open version update, rebase it
automatically, and apply a seven-day cooldown to version updates. The `uv` and
`github-actions` ecosystems MUST group all version updates and, separately,
all security updates into one pull request each.

**Evidence:**

- [`test_repository_automation_configuration_is_project_local`](../../tests/test_project_policy.py) - `tests/test_project_policy.py::test_repository_automation_configuration_is_project_local`
