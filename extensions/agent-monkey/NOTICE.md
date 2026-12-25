# Third-party components

## Shipped in the package

`AgentMonkey.Core`, `ad-agent-monkey`, and `agent-monkey-bridge` ship with zero
third-party NuGet dependencies (only the .NET Base Class Library).

Bundled frontend and documentation assets:

- `@xterm/xterm` and `@xterm/addon-fit` (MIT) for the embedded Agent Terminal pane.
- Local documentation web fonts (`docs/assets/VENDOR.md`).

`packages.lock.json` in each project records the exact NuGet resolution.

## Used to build and test, not shipped

- TypeSpec compiler and emitters (MIT); exact versions in `contracts/package-lock.json`.
- xUnit (Apache-2.0) and Microsoft.NET.Test.Sdk (MIT).

Altium Designer assemblies are referenced from the local Altium installation at
build time and are never redistributed.

## Test fixtures

`tests/fixtures/simple_hierchical`, `m2_emmc`, `rt_super_c1` and `hydroscope`
are copies of example projects published with Altium Monkey
(`examples/assets/projects/`, AGPL-3.0), without the `.PrjPcbStructure` files
Altium regenerates. Only host tests use them; they are not shipped in the
package.
