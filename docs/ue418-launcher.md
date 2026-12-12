# Rebuild the local UE 4.18 Win64 launcher

This procedure reconstructs the **local validation runtime** used by the
UE 4.18 native integration. The launcher hosts CPython in its own process.
UE 4.18 does not need embedded Python. The UE 5.5 `unreal-assistant` wheel,
the UE plugin, the web assets and the DCC Buddy service are separate.

**Redistribution is blocked.** The reconstructed tree includes the available
license texts and identifies outstanding work in `BUILD-INFO.json`. Do not
publish it as an upstream standalone release or put its binaries in Git.

## Why reuse the standalone host

The upstream `dcc-mcp/dcc-mcp-unreal` workflow builds the Windows standalone
with PyOxidizer 0.24.0, `pyoxidizer.bzl` and `tools/build_binary.py`. Its
executable imports `dcc_mcp_unreal._standalone_entry` from `$ORIGIN/lib`.
The full upstream build resolves dependencies and replaces its own output
directory. This offline recipe uses the expanded Windows release as a
read-only host input. It retains the launcher ABI, adjacent DLLs and upstream
`SHA256SUMS` format. It never invokes the installer, a package manager,
PyOxidizer, Git, a shell command supplied by an input or a download.

The old host's bundled server and Python adapter cannot reproduce this
integration. The build selects the verified host runtime, the matching Core
package, the approved adapter snapshot, the corrected entry and a separate
Gateway binary. There is no search of installed products, user profiles,
the registry or `PATH` for a replacement input.

## Prepare the inputs

Use Python 3.11 or newer for the build script. It uses only the standard
library. Obtain all inputs through a trusted local handoff. Verify the origin
of archives before extracting them. Point the script at the following
directories and files. Example names below are relative to a staging
directory outside any Git checkout.

| Argument | Expected input |
| --- | --- |
| `--host` | Expanded `dcc-mcp-unreal-v0.2.10-windows-X64.zip` from `dcc-mcp/dcc-mcp-unreal`. Supply its root with the original `SHA256SUMS`, launcher, DLLs, `lib/` and adapter 0.2.10 metadata. |
| `--python-dist` | The `python/` directory from `cpython-3.10.9+20221220-x86_64-pc-windows-msvc-shared-pgo-full.tar.zst`. It contains `PYTHON.json`, `install/` and `licenses/`. The script compares its Python DLL with the host and takes the matching notices from this distribution. |
| `--core` | Expanded `dcc_mcp_core-0.22.5-cp38-abi3-win_amd64.whl` with `dcc_mcp_core/` and `dcc_mcp_core-0.22.5.dist-info/`, including `licenses/LICENSE` and `licenses/NOTICE`. Preserve the wheel's original bytes. |
| `--adapter` | Reviewed `dcc-mcp-unreal` 0.3.20 source snapshot with `LICENSE`, `NOTICE` and the top-level Python modules in `src/dcc_mcp_unreal/`. See the snapshot requirements below. |
| `--entry` | `src/dcc_mcp_unreal/_standalone_entry.py` from the separate sidecar fix at commit `b0fdebb7124286898195a2ec2f3618fc5fc44139`. |
| `--gateway` | The Win64 `dcc-mcp-server-windows-x86_64.exe` asset from `dcc-mcp/dcc-mcp-core` tag `v0.22.5`. Its digest matches the Desktop `config/sidecars.json` pin. |
| `--output` | A new directory, conventionally `Native`, with an existing parent outside Git and the input trees. |

### Preserve the adapter snapshot

The reference adapter checkout was based on
`7627ff012a8aa0e12ecfc57b7af70319ad6ead77` **with local changes** to
`native_discovery.py` and `server.py`. A clean checkout of that commit or the
entire sidecar branch will fail verification. Preserve the reviewed source
snapshot with its two changed modules. An engineer with the known-good
runtime can also stage its top-level `lib/dcc_mcp_unreal/*.py` files under
`src/dcc_mcp_unreal/` alongside the matching adapter repository's root
`LICENSE` and `NOTICE`. Do not include caches, local settings or other project
files in that handoff.

The script always replaces the snapshot's entry with the explicitly supplied
fix. This version keeps the child launch outside discovery setup error handling
so launch and teardown failures cannot replay the child. The entry still has
the upstream diagnostic for unavailable discovery. The builder never switches
to the old entry or to a different Gateway. Source line endings are normalized
to the observed Windows snapshot, including LF for `skill_runner.py`.

| Reference bytes | SHA-256 |
| --- | --- |
| Standalone `SHA256SUMS` with original CRLF | `456f9dbfe45ee84135fcc739427522254b75fcbfa135f3b3726d0671a3759eeb` |
| CPython shared PGO archive | `9902a5cb5c3b8eb13fb49e8804d16929161c38aa6d64f004d2317ca7c37a06cb` |
| `native_discovery.py` with CRLF | `b9f4e9b65401eebeb551ebffc4f20b88faa1ae6336d962c88aa9d6c0a5c78e1a` |
| `server.py` with CRLF | `2fe1fff8e7f51f14345aa89bc055ee90a8a7aa3993e6d1e1dfbfe70f74029c04` |
| Fixed `_standalone_entry.py` with CRLF | `7c15afd0d6dcf7415f9b06cabf101c9ab2c49e8c7b2b47e49aeba18b6cf4e723` |
| Gateway | `6be59db71ca47f80dbd0017f21c72b4c9b1d01495377fd035bed79801f8ba249` |
| Combined 866-file runtime | `e4b50feb194786e8235319815d2ad4b6679d120402e22dd3ef85482a3fb9d18b` |

These values identify the local reference. They cannot authenticate the
publisher by themselves. The script verifies the extracted inputs it consumes,
including the original host manifest, selected members, Core metadata, Python
metadata, complete runtime and license trees. The CPython archive hash is for
the engineer checking the original archive separately. Tree hashes cover
UTF-8 lines of lowercase file SHA-256, two spaces, relative path with forward
slashes and LF, sorted by path. The Core and adapter component hashes use paths
relative to their individual package roots. Changes require a fresh review of
the reference and pins. Never generate new trust values from a failing input.

## Build and verify offline

Run these commands from a scratch directory with `inputs/` and a separate
`unreal-assistant/` checkout. Use direct paths without `..`, symlinks or
junctions. No paths from this machine are saved in the build report.

```powershell
$builder = 'unreal-assistant/scripts/build_ue418_launcher.py'
python -I -B $builder build-local `
  --host inputs/standalone `
  --python-dist inputs/python `
  --core inputs/core-wheel `
  --adapter inputs/adapter `
  --entry inputs/sidecar-fix/src/dcc_mcp_unreal/_standalone_entry.py `
  --gateway inputs/dcc-mcp-server-windows-x86_64.exe `
  --output Native
if ($LASTEXITCODE) { throw 'Launcher assembly failed' }
python -I -B $builder verify Native
if ($LASTEXITCODE) { throw 'Launcher verification failed' }
python -I -B $builder verify Native --smoke
if ($LASTEXITCODE) { throw 'Launcher version checks failed' }
```

The first command checks the inputs, builds in a temporary sibling directory,
rechecks the staged bytes and renames the complete result. An existing output
is never updated in place. `verify` rehashes the whole tree against the built-in
profile, so rewriting the local manifest cannot approve extra or changed files.

The optional Win64 `--smoke` step runs only the two verified executables with
`--version` in a disposable copy with isolated profile and temporary directories.
Expect `0.3.20` from the launcher and `dcc-mcp-server 0.22.5` from the Gateway.
The launcher can write Python bytecode even on a version query. Keep the
original tree pristine for verification and use a separate copy for execution.
If Windows briefly holds an executable open after exit, the script retries
scratch-directory cleanup for up to 3.15 seconds. It never retries a launch.
The version checks do not test discovery, an editor connection, a live
Gateway, DCC Buddy authorization or chat.

The unit tests use temporary inert fixtures. From the repository root run
`python -I -B tests/test_ue418_launcher.py -v`.

## Runtime layout and release blockers

```text
Native/
  dcc-mcp-unreal.exe
  dcc-mcp-server.exe
  python3.dll
  python310.dll
  vcruntime140*.dll
  lib/
    dcc_mcp_core/
    dcc_mcp_unreal/
    ... selected CPython modules and native libraries
  licenses/
    dcc-mcp-core/
    dcc-mcp-unreal/
    python/
  BUILD-INFO.json
  SHA256SUMS
```

Keep this directory together. The UE native plugin's launcher target is
`Native/dcc-mcp-unreal.exe`. The adjacent `dcc-mcp-server.exe` is its child.
The builder does not install the plugin or change any environment settings.

- The original v0.2.10 host metadata declares MIT. The inspected standalone
  lacks a complete host license and dependency notice bundle. Obtain the
  original attribution and PyOxidizer/Rust dependency notices before release.
  The newer adapter's notice identifies its own source as Apache-2.0.
- The tree includes the matching CPython, linked library, Tk and setuptools
  notices. Confirm the additional notices for vendored `pkg_resources` modules
  and redistribution terms for the three Microsoft Visual C++ runtime DLLs
  (`vcruntime140.dll`, `vcruntime140_1.dll` and `vcruntime140_threads.dll`,
  file version 14.51.36247.0).
- Core 0.22.5 supplies `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.txt` and
  `THIRD_PARTY_LICENSES.txt`. The last two remain in `lib/dcc_mcp_core/`.
  Confirm the corresponding Gateway release bundle's notices before shipping
  the standalone server. Preserve all required upstream notices.
- Review and publish the exact adapter changes through the upstream process.
  The installed host manifest and local snapshot hashes are reproducibility
  evidence. Obtain independently authenticated release artifacts and repeat
  the native host acceptance run before distributing a replacement build.
