# Continuous integration is intentionally absent from this fork

This fork (`Anhydrite/mistral-vibe`) does **not** run continuous integration. The
GitHub Actions workflows inherited from upstream (`Build and upload`, `CI`,
`Issue Labeler`, `Release to PyPI`) have been deliberately removed: the free
GitHub account cannot absorb the cost of the automatic checks, and no run has
been created on this fork since 10 December, so a pull request here can never
obtain a green check.

Consequences to keep in mind:

- A pull request without any status check is **expected** on this fork. Its
  absence is not a failure and must not be reported as one.
- Validation happens **locally**, before opening a pull request (see below).
- **Preserve this removal when merging from upstream.** The upstream
  `mistralai/mistral-vibe` repository still ships `.github/workflows/*`. Merging
  or rebasing from upstream must not bring those files back; delete them again in
  the merge commit if they reappear.

Nothing else changes: no product code, no upstream documentation, no tests.

## Local validation before a pull request

Run these from the repository root, always through `uv` (never bare `python` or
`pip`):

```bash
uv sync --all-extras                          # dependencies up to date
uv run pytest                                 # test suite
uv run ruff check .                           # linter
uv run ruff format --check .                  # formatting
uv run pyright                                # strict type check
```

To fix lint and formatting findings rather than only report them:

```bash
uv run ruff check --fix .
uv run ruff format .
```

The full lint pass is available too, once `pre-commit` is installed locally:

```bash
uv run pre-commit run --all-files
```

A pull request is expected to be opened only after these commands pass locally.

### One known, expected failure

`tests/test_release_wheel_tags.py::test_release_rejects_unexpected_wheel_tags`
reads the now-deleted `.github/workflows/release.yml` and fails with
`FileNotFoundError` (five parametrised cases). This is a direct, accepted
consequence of removing the workflows, and the test is upstream's: this fork
keeps it untouched rather than editing it. Deselect it to get a meaningful local
signal:

```bash
uv run pytest --deselect tests/test_release_wheel_tags.py::test_release_rejects_unexpected_wheel_tags
```

The rest of that file still passes and keeps covering `scripts/ci/validate-release-tags.py`.

## Building the fork's binary and wheel

Release artifacts are built locally too, with the scripts the removed workflows
used. See [docs/fork-release-build.md](docs/fork-release-build.md) for the exact
commands, the version checks, and where `dist/` holds the results.
