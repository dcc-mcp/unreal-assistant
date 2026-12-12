# UE 4.18 sidecar with external CPython

This optional Windows x64 route runs the official Unreal adapter in its own
CPython process. It works without editor Python, a frozen launcher, a private
runtime snapshot or a Python package installed into the user's environment.
The existing standalone executable route remains independent. The UE native
plugin must support the two-variable launch contract below.

## Trusted inputs

Use a native, 64-bit CPython 3.12 installation with `python.exe` beside
`python312.dll`. The reference check used CPython 3.12.13. Avoid Store aliases,
virtual-environment redirectors, pip-generated executables and interpreter
shims. Use absolute paths to the actual interpreter and the staged script.

Prepare the following inputs locally before staging. The staging tool uses
only the Python standard library and performs no downloads.

| Input | Source and identity |
| --- | --- |
| Core wheel | [dcc-mcp-core 0.22.5 on PyPI](https://pypi.org/project/dcc-mcp-core/0.22.5/#files), `dcc_mcp_core-0.22.5-cp38-abi3-win_amd64.whl`. The stable ABI wheel supports CPython 3.12. |
| Adapter wheel | `dcc_mcp_unreal-0.3.20-py3-none-any.whl` built from [commit 7f440b7](https://github.com/dcc-mcp/dcc-mcp-unreal/commit/7f440b7e88c27399c6f041ef393a801bb7466325) in [PR #310](https://github.com/dcc-mcp/dcc-mcp-unreal/pull/310), including the [single-launch fix #308](https://github.com/dcc-mcp/dcc-mcp-unreal/pull/308). The adapter declares Core `>=0.22.2,<0.23.0`. A matching version string alone is insufficient. |
| User-supplied Gateway | [Core v0.22.5 release](https://github.com/dcc-mcp/dcc-mcp-core/releases/tag/v0.22.5), `dcc-mcp-server-windows-x86_64.exe`. The upstream entry resolves it as `dcc-mcp-server.exe` next to the script. |

Keep the upstream licenses and notices with your inputs. No Gateway,
interpreter or third-party binary is distributed by this repository.

## Reproduce the adapter wheel

Use a trusted local Git clone containing the pinned public commit. Run the
following PowerShell commands in a new scratch directory outside Git.
Set `$AdapterRepo` to the clone's absolute path and `$BuildPython` to an
already provisioned build interpreter with Hatchling 1.33.0. The build
interpreter may be separate from the runtime. No dependencies are installed
by these commands.

```powershell
$revision = '7f440b7e88c27399c6f041ef393a801bb7466325'
$scratch = (Get-Location).Path
$source = (New-Item -ItemType Directory -Path 'adapter-src').FullName
$wheels = (New-Item -ItemType Directory -Path 'wheelhouse').FullName
$archive = Join-Path $scratch 'adapter.tar'
git -C $AdapterRepo -c core.autocrlf=false -c core.eol=lf archive --format=tar --output $archive $revision
if ($LASTEXITCODE) { throw 'Missing adapter commit or Git archive failed' }
tar.exe -xf $archive -C $source
if ($LASTEXITCODE) { throw 'Could not unpack the adapter source' }
$previousEpoch = $env:SOURCE_DATE_EPOCH
Push-Location $source
try {
    $env:SOURCE_DATE_EPOCH = '1580601600'
    & $BuildPython -I -B -m hatchling build -t wheel -d $wheels
    if ($LASTEXITCODE) { throw 'Adapter wheel build failed' }
} finally {
    $env:SOURCE_DATE_EPOCH = $previousEpoch
    Pop-Location
}
```

Put the original Core wheel in the same `wheelhouse`. Keep the user-supplied
Gateway in the scratch directory. The Git archive excludes local edits and
uses LF source bytes. The builder checks every adapter wheel member,
including the original `RECORD`, before selecting the runtime files.

## Stage a dedicated directory

Set `$Python` to the absolute native CPython path and `$Repo` to the
`unreal-assistant` checkout. Use a private parent directory whose access
controls prevent untrusted writers. Use direct paths without junctions,
symlinks or `..`. Choose a new destination outside Git, the wheelhouse,
Python installations, virtual environments and site-packages.

```powershell
$builder = Join-Path $Repo 'scripts/stage_python_sidecar.py'
$tests = Join-Path $Repo 'tests/test_python_sidecar.py'
$runtime = Join-Path $scratch 'UnrealSidecar'
$gateway = Join-Path $scratch 'dcc-mcp-server-windows-x86_64.exe'
& $Python -I -B -S $builder stage --wheelhouse $wheels --gateway $gateway --output $runtime
if ($LASTEXITCODE) { throw 'Sidecar staging failed' }
& $Python -I -B -S $builder verify $runtime
if ($LASTEXITCODE) { throw 'Sidecar verification failed' }
```

The builder writes a temporary sibling, verifies the staged tree and renames
it into place. It refuses to replace a directory. The two fixed wheels use
the standard import layout, so no pip installation, dependency resolution,
console wrappers, `.pth` processing or changes to the base interpreter are
needed. Core's executable dependency is supplied explicitly as the adjacent
Gateway. The adapter's editor plugin and Python skill examples are omitted.
The adapter's installed `RECORD` reflects this selection. Both distributions
retain their metadata and licenses. Native discovery uses the adapter's
script-free tool declarations.

```text
UnrealSidecar/
  dcc_mcp_unreal_sidecar.py
  dcc-mcp-server.exe
  python/
    dcc_mcp_core/
    dcc_mcp_core-0.22.5.dist-info/
    dcc_mcp_unreal/
    dcc_mcp_unreal-0.3.20.dist-info/
```

## Launch contract

The native owner supplies the following values to the intended editor
process. There is no need for persistent user environment changes.

| Environment variable | Value |
| --- | --- |
| `DCC_MCP_SERVER_EXECUTABLE` | Absolute path to the real CPython 3.12 x64 `python.exe` |
| `DCC_MCP_UNREAL_SIDECAR_SCRIPT` | Absolute path to `UnrealSidecar/dcc_mcp_unreal_sidecar.py` |

The native command has the form
`python.exe -I -B -S "<absolute script>" sidecar --dcc unreal ...`.
The owner supplies the remaining arguments and manages the process lifetime.
The script verifies its adjacent Gateway and private package tree, puts
`python/` on this process's import path and calls
`dcc_mcp_unreal._standalone_entry.main()` once. It leaves `sys.argv` intact,
including the script path at index zero, and propagates the official exit
code. A missing or changed Gateway fails before the upstream lookup can
select a different binary near the interpreter.

For an upgrade, stage and verify a fresh sibling directory, stop the old
owner and switch its script path. To uninstall, stop the owning process,
remove the two overrides from its launch configuration and remove only the
private directory. Leave the shared interpreter intact.

## Tests

```powershell
$entry = Join-Path $runtime 'dcc_mcp_unreal_sidecar.py'
& $Python -I -B -S $tests -v
& $Python -I -B -S $entry --version
& $Python -I -B -S $tests --discovery $runtime
```

The unit tests use inert temporary fixtures. The version check should print
`0.3.20`. The optional discovery test uses a temporary profile and registry,
disables the Gateway and remote listener, opens the adapter's loopback-only
MCP endpoint and calls `load_skill` for four skills. It checks all 12 native
tool names (5 actor, 2 asset, 3 blueprint and 2 level tools), closes the
endpoint and verifies the installation again. It does not start Unreal,
launch the Gateway executable or dispatch a native editor action. Test the
C++ process ownership and live editor connection separately.

## Integrity reference

| Bytes checked | SHA-256 |
| --- | --- |
| Core wheel file | `373a4e4d4ae0ba61db92ba57e580d8d4cd6296812ef23d01b7944b46dcc2417b` |
| Gateway executable | `6be59db71ca47f80dbd0017f21c72b4c9b1d01495377fd035bed79801f8ba249` |
| Complete adapter wheel member tree | `494f65fc0c02e0e567bf89345d48236c84317dbc6aab223cbb09f1f49fb34707` |
| Installed `python/` tree, 318 files | `e7fa535c83ad5b0b7c983865f87f0f9cb42057dadba44ba5f1054b1015cec300` |

Tree digests hash UTF-8 lines sorted by relative path. Each line contains
the lowercase file SHA-256, two spaces, a forward-slash path and LF.
This permits equivalent ZIP compression and member order. Verification also
compares the staged entry with the trusted checkout's LF-normalized script.
If a check fails, review the inputs and revision before changing any pin.
