// Turns the generated OpenAPI document into the MCP tool list and the C#
// operation list. Both are derived; edit main.tsp, then run `npm run generate`.
//
// Usage: node scripts/generate-tools.mjs [--openapi <file>] [--schemas <dir>]
//          [--tools-out <file>] [--cs-out <file>] [--contracts-out <file>]

import { readFileSync, readdirSync, writeFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const contractsRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const extensionRoot = resolve(contractsRoot, "..");

const options = {
  openapi: resolve(contractsRoot, "generated/openapi/openapi.json"),
  schemas: resolve(extensionRoot, "src/AgentMonkey.Core/Schemas"),
  contractsOut: resolve(extensionRoot, "src/AgentMonkey.Core/Generated/GeneratedContracts.cs"),
  toolsOut: resolve(extensionRoot, "src/AgentMonkey.Core/Generated/tools.json"),
  csOut: resolve(extensionRoot, "src/AgentMonkey.Core/Generated/GeneratedOperations.cs"),
};
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i += 2) {
  const value = argv[i + 1];
  if (value === undefined) throw new Error(`missing value for ${argv[i]}`);
  if (argv[i] === "--openapi") options.openapi = resolve(value);
  else if (argv[i] === "--schemas") options.schemas = resolve(value);
  else if (argv[i] === "--contracts-out") options.contractsOut = resolve(value);
  else if (argv[i] === "--tools-out") options.toolsOut = resolve(value);
  else if (argv[i] === "--cs-out") options.csOut = resolve(value);
  else throw new Error(`unknown argument ${argv[i]}`);
}

const TRANSPORT_ONLY = "x-agent-monkey-transport-only";
const EFFECT = "x-agent-monkey-effect";

// Every tool states its effect; MCP clients use these hints to decide what
// needs the user's approval. Nothing here touches anything outside Altium.
const ANNOTATIONS = {
  read: { readOnlyHint: true, openWorldHint: false },
  session: { readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  // An edit overwrites design values. A repeat is refused, because the expected old values no longer match.
  edit: { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: false },
  // An add changes nothing that is there; a repeat adds again.
  add: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: false },
  // A create adds a new document; a repeat is refused, because the name is taken.
  create: { readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
};
const document = JSON.parse(readFileSync(options.openapi, "utf8"));
const schemas = document.components?.schemas ?? {};

// Convert a root OpenAPI schema into a standalone JSON Schema with local $defs
// so shared models (DesignObject, ReviewNetItem, Point, Rect) are defined once
// per tool rather than duplicated on every property reference.
function buildStandaloneSchema(rootRefOrSchema) {
  const defs = {};
  const visiting = new Set();

  function rewrite(node, isRoot) {
    if (Array.isArray(node)) return node.map((item) => rewrite(item, false));
    if (node === null || typeof node !== "object") return node;
    if (typeof node.$ref === "string") {
      const prefix = "#/components/schemas/";
      if (!node.$ref.startsWith(prefix)) throw new Error(`unsupported $ref ${node.$ref}`);
      const name = node.$ref.slice(prefix.length);
      if (!(name in schemas)) throw new Error(`unknown schema ${name}`);
      if (isRoot) return rewrite(schemas[name], true);
      if (!(name in defs) && !visiting.has(name)) {
        visiting.add(name);
        defs[name] = seal(rewrite(schemas[name], false));
        visiting.delete(name);
      }
      return { $ref: `#/$defs/${name}` };
    }
    const result = {};
    for (const [key, value] of Object.entries(node)) result[key] = rewrite(value, false);
    return result;
  }

  const root = seal(rewrite(rootRefOrSchema, true));
  const defKeys = Object.keys(defs).sort();
  if (defKeys.length > 0) {
    const orderedDefs = {};
    for (const key of defKeys) orderedDefs[key] = defs[key];
    root.$defs = orderedDefs;
  }
  return root;
}

// The JSON Schemas are sealed (seal-object-schemas), so the server refuses
// unknown properties. Say so in the tool schemas, which come from the OpenAPI.
// Pure Record<T> maps emit `unevaluatedProperties` without `properties`; rewrite
// those to `additionalProperties` so both Draft-07 and Draft-2020-12 MCP clients
// validate open string-keyed maps cleanly instead of seeing `additionalProperties: false`.
function seal(node) {
  if (Array.isArray(node)) return node.map(seal);
  if (node === null || typeof node !== "object") return node;
  const result = {};
  for (const [key, value] of Object.entries(node)) result[key] = seal(value);
  if (result.type === "object" && !("additionalProperties" in result)) {
    if ("unevaluatedProperties" in result) {
      if (!("properties" in result)) {
        result.additionalProperties = result.unevaluatedProperties;
        delete result.unevaluatedProperties;
      }
    } else if (!("$defs" in result && !("properties" in result))) {
      result.additionalProperties = false;
    }
  }
  return result;
}

function successSchema(operation) {
  const response = operation.responses?.["200"];
  return response?.content?.["application/json"]?.schema;
}

// Every operation's input and output is a root model with its own JSON Schema
// file, so the server can validate both against a generated C# binding.
const rootSchemas = readdirSync(options.schemas)
  .filter((file) => file.endsWith(".json"))
  .map((file) => file.slice(0, -".json".length))
  .sort();

function rootName(schema, where) {
  const prefix = "#/components/schemas/";
  if (typeof schema?.$ref !== "string" || !schema.$ref.startsWith(prefix)) {
    throw new Error(`${where} must be a named model`);
  }
  const name = schema.$ref.slice(prefix.length);
  if (!rootSchemas.includes(name)) throw new Error(`${where} model ${name} needs @jsonSchema and @id`);
  return name;
}

const operations = [];
for (const [path, item] of Object.entries(document.paths ?? {})) {
  for (const method of ["get", "post", "put", "delete", "patch"]) {
    const operation = item[method];
    if (operation === undefined) continue;
    if (typeof operation.operationId !== "string") throw new Error(`${method} ${path} has no operationId`);
    const requestSchema = operation.requestBody?.content?.["application/json"]?.schema;
    const responseSchema = successSchema(operation);
    const where = `${method.toUpperCase()} ${path}`;
    operations.push({
      name: operation.operationId,
      method: method.toUpperCase(),
      path,
      transportOnly: operation[TRANSPORT_ONLY] === true,
      effect: operation[EFFECT],
      description: (operation.description ?? operation.summary ?? "").trim(),
      inputName: requestSchema === undefined ? undefined : rootName(requestSchema, `${where} input`),
      outputName: rootName(responseSchema, `${where} output`),
      inputSchema: requestSchema === undefined ? { type: "object", properties: {}, additionalProperties: false } : buildStandaloneSchema(requestSchema),
      outputSchema: buildStandaloneSchema(responseSchema),
    });
  }
}
operations.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));

const tools = operations
  .filter((operation) => !operation.transportOnly)
  .map((operation) => {
    if (operation.description === "") throw new Error(`tool ${operation.name} needs a doc comment`);
    const annotations = ANNOTATIONS[operation.effect];
    if (annotations === undefined) {
      throw new Error(`tool ${operation.name} needs ${EFFECT} set to one of: ${Object.keys(ANNOTATIONS).join(", ")}`);
    }
    return {
      name: operation.name,
      description: operation.description,
      inputSchema: operation.inputSchema,
      outputSchema: operation.outputSchema,
      annotations,
    };
  });

function csString(value) {
  return `"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
}

const header = [
  "// <auto-generated>",
  "// Generated by contracts/scripts/generate-tools.mjs from main.tsp. Do not edit.",
  "// </auto-generated>",
  "",
];

function validator(name) {
  return name === undefined ? "null" : `static utf8 => ContractJson.Validate<${name}>(utf8)`;
}

const csLines = [
  ...header,
  "#nullable enable",
  "",
  "using System;",
  "using System.Collections.Generic;",
  "using AgentMonkey.Core.Contracts;",
  "using AgentMonkey.Core.Json;",
  "",
  "namespace AgentMonkey.Core.Generated;",
  "",
  "/// <summary>One operation of the Agent Monkey loopback API.</summary>",
  "public sealed class GeneratedOperation",
  "{",
  "    public GeneratedOperation(",
  "        string name,",
  "        string method,",
  "        string path,",
  "        bool transportOnly,",
  "        Action<ReadOnlyMemory<byte>>? validateInput,",
  "        Action<ReadOnlyMemory<byte>> validateOutput)",
  "    {",
  "        Name = name;",
  "        Method = method;",
  "        Path = path;",
  "        TransportOnly = transportOnly;",
  "        ValidateInput = validateInput;",
  "        ValidateOutput = validateOutput;",
  "    }",
  "",
  "    public string Name { get; }",
  "    public string Method { get; }",
  "    public string Path { get; }",
  "",
  "    /// <summary>True for operations that are not offered as MCP tools.</summary>",
  "    public bool TransportOnly { get; }",
  "",
  "    /// <summary>Strictly parses and validates a request body; null when the operation takes none.</summary>",
  "    public Action<ReadOnlyMemory<byte>>? ValidateInput { get; }",
  "",
  "    /// <summary>Strictly parses and validates a success response body.</summary>",
  "    public Action<ReadOnlyMemory<byte>> ValidateOutput { get; }",
  "}",
  "",
  "public static class GeneratedOperations",
  "{",
  "    public static IReadOnlyList<GeneratedOperation> All { get; } = new[]",
  "    {",
  ...operations.flatMap((operation) => [
    "        new GeneratedOperation(",
    `            ${csString(operation.name)},`,
    `            ${csString(operation.method)},`,
    `            ${csString(operation.path)},`,
    `            ${operation.transportOnly ? "true" : "false"},`,
    `            ${validator(operation.inputName)},`,
    `            ${validator(operation.outputName)}),`,
  ]),
  "    };",
  "}",
  "",
];

// Emit lightweight IContractSchema marker structs for operation input/output
// models plus ErrorResult. All Schemas/*.json files (including shared sub-models)
// are embedded as resources and validated at runtime by ContractSchemaValidator.
const usedContracts = new Set(["ErrorResult"]);
for (const operation of operations) {
  if (operation.inputName !== undefined) usedContracts.add(operation.inputName);
  if (operation.outputName !== undefined) usedContracts.add(operation.outputName);
}
const emittedContracts = rootSchemas.filter((name) => usedContracts.has(name));

const contractLines = [
  ...header,
  "#nullable enable",
  "",
  "using AgentMonkey.Core.Json;",
  "",
  "namespace AgentMonkey.Core.Contracts;",
  "",
  "// Marker structs mapping each operation contract to its embedded",
  "// TypeSpec-emitted Draft 2020-12 JSON Schema in Schemas/.",
  ...emittedContracts.flatMap((name) => [
    "",
    `public readonly struct ${name} : IContractSchema`,
    "{",
    `    public string SchemaFile => ${csString(`${name}.json`)};`,
    "}",
  ]),
  "",
];

for (const file of [options.toolsOut, options.csOut, options.contractsOut]) mkdirSync(dirname(file), { recursive: true });
writeFileSync(options.toolsOut, `${JSON.stringify({ tools })}\n`);
writeFileSync(options.csOut, csLines.join("\n"));
writeFileSync(options.contractsOut, contractLines.join("\n"));
console.log(`${operations.length} operations, ${tools.length} MCP tools, ${emittedContracts.length} contracts (${rootSchemas.length} schemas)`);
