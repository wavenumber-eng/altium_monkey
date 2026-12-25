// Regenerates every contract output into a temporary directory and fails if
// any committed output differs, is missing, or is unexpected.

import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const contractsRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const extensionRoot = resolve(contractsRoot, "..");
const scratch = mkdtempSync(join(tmpdir(), "agent-monkey-contracts-"));

const pairs = [
  { committed: resolve(extensionRoot, "src/AgentMonkey.Core/Schemas"), fresh: join(scratch, "schema") },
  { committed: resolve(contractsRoot, "generated/openapi"), fresh: join(scratch, "openapi") },
  { committed: resolve(extensionRoot, "src/AgentMonkey.Core/Generated"), fresh: join(scratch, "generated") },
];

function listFiles(root) {
  if (!existsSync(root)) return [];
  const files = [];
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    const path = join(root, entry.name);
    if (entry.isDirectory()) files.push(...listFiles(path).map((child) => join(entry.name, child)));
    else files.push(entry.name);
  }
  return files.sort();
}

let failures = 0;
try {
  const tsp = resolve(contractsRoot, "node_modules/@typespec/compiler/cmd/tsp.js");
  execFileSync(
    process.execPath,
    [
      tsp,
      "compile",
      ".",
      "--option",
      `@typespec/json-schema.emitter-output-dir=${pairs[0].fresh}`,
      "--option",
      `@typespec/openapi3.emitter-output-dir=${pairs[1].fresh}`,
    ],
    { cwd: contractsRoot, stdio: "inherit" },
  );
  execFileSync(
    process.execPath,
    [
      resolve(contractsRoot, "scripts/generate-tools.mjs"),
      "--openapi",
      join(pairs[1].fresh, "openapi.json"),
      "--schemas",
      pairs[0].fresh,
      "--contracts-out",
      join(pairs[2].fresh, "GeneratedContracts.cs"),
      "--tools-out",
      join(pairs[2].fresh, "tools.json"),
      "--cs-out",
      join(pairs[2].fresh, "GeneratedOperations.cs"),
    ],
    { stdio: "inherit" },
  );

  for (const pair of pairs) {
    const committed = listFiles(pair.committed);
    const fresh = listFiles(pair.fresh);
    for (const name of new Set([...committed, ...fresh])) {
      if (!committed.includes(name)) {
        console.error(`missing generated file: ${join(pair.committed, name)}`);
        failures++;
      } else if (!fresh.includes(name)) {
        console.error(`unexpected file in a generated directory: ${join(pair.committed, name)}`);
        failures++;
      } else if (!readFileSync(join(pair.committed, name)).equals(readFileSync(join(pair.fresh, name)))) {
        console.error(`stale generated file: ${join(pair.committed, name)}`);
        failures++;
      }
    }
  }
} finally {
  rmSync(scratch, { recursive: true, force: true });
}

if (failures > 0) {
  console.error(`${failures} generated file(s) out of date; run "npm run generate" in contracts/.`);
  process.exit(1);
}
console.log("contracts: generated files are current");
