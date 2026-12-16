# Building a usable fork release locally

This fork ships no CI (see [CI-DISABLED.md](../CI-DISABLED.md)), so the release
artifacts the house runs on are built locally from a clean `main`. The build uses
the upstream scripts kept in `scripts/ci/`, driven on Linux from the repository
root and always through `uv`.

Prerequisites, on the build machine:

- `uv` and Python 3.12+;
- the Rust toolchain pinned in `rust-toolchain.toml` (`cargo`, `rustc`);
- `zip` and `tar` only for the optional archive step below.

## 1. Start from `origin/main`

Build from the fork's remote `main`, not from a working copy with local edits:

```bash
git fetch origin main
git switch --detach origin/main
git status --short          # must be empty
```

## 2. Build the binary

`vibe-acp.spec` is the spec the removed release workflow shipped: the onedir
`vibe-acp` bundle, with the Rust TUI (`vibe-rs`) bundled inside `_internal/`:

```bash
bash scripts/ci/build-pyinstaller-binaries.sh vibe-acp.spec
```

The script syncs the build environment itself (`uv sync --no-dev --group build`),
builds `vibe-rs` into `.native-build/vibe-rs-target`, and runs PyInstaller.

Result: `dist/vibe-acp-dir/`

- `dist/vibe-acp-dir/vibe-acp` - the executable entry point (~26 MB, the rest of
  the bundle lives in `dist/vibe-acp-dir/_internal/`);
- `dist/vibe-acp-dir/_internal/vibe/_bin/vibe-rs` - the bundled terminal UI.

Check it:

```bash
dist/vibe-acp-dir/vibe-acp --version        # vibe-acp 3.2.3
dist/vibe-acp-dir/_internal/vibe/_bin/vibe-rs --version   # vibe 3.2.3
```

Optional archive, named as the release workflow named it. It needs `zip`:

```bash
bash scripts/ci/package-pyinstaller-artifacts.sh linux "$(uname -m)" \
  "$(uv version --short)" vibe-acp
```

Result: `dist/release-assets/vibe-acp-linux-<arch>-<version>.zip` and, on
non-Windows, `dist/release-assets/vibe-acp-linux-<arch>-<version>.tar.gz`.

## 3. Build the Python package

```bash
uv build --wheel --out-dir dist
```

The wheel is platform-specific because it carries the Rust TUI built by the
maturin backend. On this x86_64 machine:

Result: `dist/mistral_vibe-<version>-cp312-abi3-manylinux_2_28_x86_64.whl`
(~85 MB, bundles `vibe`, `vibe-acp` and the Unified Runtime).

Validate the installed wheel exactly as the release workflow did:

```bash
uv venv .release-smoke
uv pip install --python .release-smoke/bin/python dist/mistral_vibe-*.whl
.release-smoke/bin/python scripts/ci/validate-combined-wheel.py
.release-smoke/bin/vibe --version
```

Expected: `mistral-vibe 3.2.3` from the validator and `vibe 3.2.3` from the
installed entry point.

## 4. Run the test suite

Restore the development environment first, because the binary build synced it
without the dev group:

```bash
uv sync --all-extras
uv run pytest --deselect tests/test_release_wheel_tags.py::test_release_rejects_unexpected_wheel_tags
```

The deselected case is the known, accepted failure documented in
[CI-DISABLED.md](../CI-DISABLED.md): it reads the deleted
`.github/workflows/release.yml`.

Two kinds of red are expected on this fork and neither comes from the build:
that deselected case, and pre-existing failures on `main` that this fork did not
adapt - upstream agent-profile tests that select agents the fork no longer ships
(`BUILTIN_AGENTS` in `vibe/core/agents/models.py` holds only `picovibe`, so
upstream's `default` and `explore` expectations fail), and app-server backend
contract tests whose expected tool output no longer matches the runtime. Judge a
build by the version checks above and by `tests/acp/smoke_binary.py`, not by
those.

## Where the results are

| Artifact | Path |
| --- | --- |
| Binary bundle (`vibe-acp` + `_internal/`) | `dist/vibe-acp-dir/` |
| Optional archives | `dist/release-assets/` |
| Python package (wheel) | `dist/mistral_vibe-<version>-*.whl` |

`dist/` is build output and stays untracked. Nothing here publishes to an
external registry: the artifacts remain on the build machine.
