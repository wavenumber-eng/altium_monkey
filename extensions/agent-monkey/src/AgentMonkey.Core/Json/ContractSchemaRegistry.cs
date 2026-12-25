using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Json;

/// <summary>
/// Loads and compiles all embedded Draft 2020-12 JSON Schemas once, indexing
/// by both schema filename and URN <c>$id</c> with per-document lexical scope
/// for local <c>#/$defs/...</c> references.
/// </summary>
internal sealed class ContractSchemaRegistry
{
    internal const string ResourcePrefix = "AgentMonkey.Core.Schemas.";

    private static readonly Lazy<ContractSchemaRegistry> DefaultInstance = new Lazy<ContractSchemaRegistry>(LoadEmbedded);

    private readonly Dictionary<string, CompiledSchemaDocument> byFileName;

    private ContractSchemaRegistry(Dictionary<string, CompiledSchemaDocument> byFileName)
    {
        this.byFileName = byFileName;
    }

    public static ContractSchemaRegistry Default => DefaultInstance.Value;

    public int DocumentCount => byFileName.Count;

    public CompiledSchemaNode GetRootSchema(string schemaFile)
    {
        if (!byFileName.TryGetValue(schemaFile, out CompiledSchemaDocument? doc))
        {
            throw new InvalidOperationException("Embedded JSON Schema not found: " + schemaFile);
        }

        return doc.Root;
    }

    public static ContractSchemaRegistry CompileFromRaw(IReadOnlyDictionary<string, string> schemasByFileName)
    {
        var docsByFile = new Dictionary<string, RawSchemaDocument>(StringComparer.Ordinal);
        var docsById = new Dictionary<string, RawSchemaDocument>(StringComparer.Ordinal);

        try
        {
            foreach (KeyValuePair<string, string> entry in schemasByFileName)
            {
                JsonDocument jsonDoc = JsonDocument.Parse(entry.Value);
                string? id = null;
                if (jsonDoc.RootElement.ValueKind == JsonValueKind.Object &&
                    jsonDoc.RootElement.TryGetProperty("$id", out JsonElement idElem) &&
                    idElem.ValueKind == JsonValueKind.String)
                {
                    id = idElem.GetString();
                }

                var raw = new RawSchemaDocument(entry.Key, id, jsonDoc);
                docsByFile[entry.Key] = raw;
                if (!string.IsNullOrEmpty(id))
                {
                    if (docsById.ContainsKey(id))
                    {
                        throw new InvalidOperationException("Duplicate schema $id '" + id + "' in " + entry.Key);
                    }

                    docsById[id] = raw;
                }
            }

            var compiler = new SchemaCompiler(docsByFile, docsById);
            return compiler.CompileAll();
        }
        finally
        {
            foreach (RawSchemaDocument raw in docsByFile.Values)
            {
                raw.Document.Dispose();
            }
        }
    }

    private static ContractSchemaRegistry LoadEmbedded()
    {
        Assembly assembly = typeof(ContractSchemaRegistry).Assembly;
        var rawSchemas = new Dictionary<string, string>(StringComparer.Ordinal);

        foreach (string resourceName in assembly.GetManifestResourceNames())
        {
            if (!resourceName.StartsWith(ResourcePrefix, StringComparison.Ordinal) ||
                !resourceName.EndsWith(".json", StringComparison.Ordinal))
            {
                continue;
            }

            string fileName = resourceName.Substring(ResourcePrefix.Length);
            using Stream? stream = assembly.GetManifestResourceStream(resourceName);
            if (stream is null)
            {
                throw new InvalidOperationException("Could not open embedded schema resource: " + resourceName);
            }

            using var reader = new StreamReader(stream, Encoding.UTF8, detectEncodingFromByteOrderMarks: true);
            rawSchemas[fileName] = reader.ReadToEnd();
        }

        if (rawSchemas.Count == 0)
        {
            throw new InvalidOperationException("No embedded JSON Schemas were found in AgentMonkey.Core.");
        }

        return CompileFromRaw(rawSchemas);
    }

    private sealed class RawSchemaDocument
    {
        public RawSchemaDocument(string fileName, string? id, JsonDocument document)
        {
            FileName = fileName;
            Id = id;
            Document = document;
        }

        public string FileName { get; }
        public string? Id { get; }
        public JsonDocument Document { get; }
    }

    private sealed class SchemaCompiler
    {
        private readonly Dictionary<string, RawSchemaDocument> rawByFile;
        private readonly Dictionary<string, RawSchemaDocument> rawById;
        private readonly Dictionary<(string FileName, string Pointer), CompiledSchemaNode> compiledNodes = new Dictionary<(string, string), CompiledSchemaNode>();
        private readonly List<(CompiledSchemaNode Node, string FileName, string RefTarget)> unresolvedRefs = new List<(CompiledSchemaNode, string, string)>();

        public SchemaCompiler(
            Dictionary<string, RawSchemaDocument> rawByFile,
            Dictionary<string, RawSchemaDocument> rawById)
        {
            this.rawByFile = rawByFile;
            this.rawById = rawById;
        }

        public ContractSchemaRegistry CompileAll()
        {
            var compiledByFile = new Dictionary<string, CompiledSchemaDocument>(StringComparer.Ordinal);

            foreach (RawSchemaDocument raw in rawByFile.Values)
            {
                CompiledSchemaNode root = CompileNode(raw, string.Empty, raw.Document.RootElement);
                compiledByFile[raw.FileName] = new CompiledSchemaDocument(raw.FileName, raw.Id, root);
            }

            for (int i = 0; i < unresolvedRefs.Count; i++)
            {
                (CompiledSchemaNode node, string sourceFile, string refTarget) = unresolvedRefs[i];
                node.Ref = ResolveReference(sourceFile, refTarget);
            }

            VerifyNoDirectRefCycles();

            return new ContractSchemaRegistry(compiledByFile);
        }

        private CompiledSchemaNode CompileNode(RawSchemaDocument doc, string pointer, JsonElement element)
        {
            var key = (doc.FileName, pointer);
            if (compiledNodes.TryGetValue(key, out CompiledSchemaNode? existing))
            {
                return existing;
            }

            var node = new CompiledSchemaNode(doc.FileName, pointer);
            compiledNodes[key] = node;

            if (element.ValueKind == JsonValueKind.True || element.ValueKind == JsonValueKind.False)
            {
                node.BooleanSchema = element.GetBoolean();
                return node;
            }

            if (element.ValueKind != JsonValueKind.Object)
            {
                throw new InvalidOperationException(
                    "Invalid JSON Schema node kind '" + element.ValueKind + "' at " + doc.FileName + "#" + pointer);
            }

            foreach (JsonProperty prop in element.EnumerateObject())
            {
                switch (prop.Name)
                {
                    case "$schema":
                    case "$id":
                        if (pointer.Length > 0)
                        {
                            throw new InvalidOperationException(
                                "Nested '" + prop.Name + "' subresource is not supported at " + doc.FileName + "#" + pointer);
                        }

                        break;

                    case "title":
                    case "description":
                    case "default":
                        break;

                    case "$defs":
                        if (prop.Value.ValueKind != JsonValueKind.Object)
                        {
                            throw new InvalidOperationException("$defs must be an object in " + doc.FileName + "#" + pointer);
                        }

                        foreach (JsonProperty def in prop.Value.EnumerateObject())
                        {
                            string defPointer = pointer + "/$defs/" + EscapeJsonPointer(def.Name);
                            CompileNode(doc, defPointer, def.Value);
                        }

                        break;

                    case "$ref":
                        if (prop.Value.ValueKind != JsonValueKind.String)
                        {
                            throw new InvalidOperationException("$ref must be a string in " + doc.FileName + "#" + pointer);
                        }

                        unresolvedRefs.Add((node, doc.FileName, prop.Value.GetString() ?? string.Empty));
                        break;

                    case "type":
                        node.AllowedTypes = ParseTypes(doc.FileName, pointer, prop.Value);
                        break;

                    case "const":
                        node.HasConst = true;
                        node.ConstValue = prop.Value.Clone();
                        break;

                    case "enum":
                        if (prop.Value.ValueKind != JsonValueKind.Array)
                        {
                            throw new InvalidOperationException("enum must be an array in " + doc.FileName + "#" + pointer);
                        }

                        var enumItems = new List<JsonElement>();
                        foreach (JsonElement item in prop.Value.EnumerateArray())
                        {
                            enumItems.Add(item.Clone());
                        }

                        node.EnumValues = enumItems.ToArray();
                        break;

                    case "anyOf":
                        node.AnyOf = CompileSchemaArray(doc, pointer + "/anyOf", prop.Value);
                        break;

                    case "allOf":
                        node.AllOf = CompileSchemaArray(doc, pointer + "/allOf", prop.Value);
                        break;

                    case "oneOf":
                        node.OneOf = CompileSchemaArray(doc, pointer + "/oneOf", prop.Value);
                        break;

                    case "not":
                        node.Not = CompileNode(doc, pointer + "/not", prop.Value);
                        break;

                    case "properties":
                        if (prop.Value.ValueKind != JsonValueKind.Object)
                        {
                            throw new InvalidOperationException("properties must be an object in " + doc.FileName + "#" + pointer);
                        }

                        var props = new Dictionary<string, CompiledSchemaNode>(StringComparer.Ordinal);
                        foreach (JsonProperty p in prop.Value.EnumerateObject())
                        {
                            props[p.Name] = CompileNode(doc, pointer + "/properties/" + EscapeJsonPointer(p.Name), p.Value);
                        }

                        node.Properties = props;
                        break;

                    case "required":
                        if (prop.Value.ValueKind != JsonValueKind.Array)
                        {
                            throw new InvalidOperationException("required must be an array in " + doc.FileName + "#" + pointer);
                        }

                        var req = new List<string>();
                        foreach (JsonElement item in prop.Value.EnumerateArray())
                        {
                            if (item.ValueKind != JsonValueKind.String)
                            {
                                throw new InvalidOperationException("required entries must be strings in " + doc.FileName + "#" + pointer);
                            }

                            req.Add(item.GetString() ?? string.Empty);
                        }

                        node.Required = req.ToArray();
                        break;

                    case "additionalProperties":
                        node.AdditionalProperties = CompileNode(doc, pointer + "/additionalProperties", prop.Value);
                        break;

                    case "unevaluatedProperties":
                        node.UnevaluatedProperties = CompileNode(doc, pointer + "/unevaluatedProperties", prop.Value);
                        break;

                    case "items":
                        node.Items = CompileNode(doc, pointer + "/items", prop.Value);
                        break;

                    case "minimum":
                        node.Minimum = ParseBoundNumber(doc.FileName, pointer, "minimum", prop.Value);
                        break;

                    case "maximum":
                        node.Maximum = ParseBoundNumber(doc.FileName, pointer, "maximum", prop.Value);
                        break;

                    case "exclusiveMinimum":
                        node.ExclusiveMinimum = ParseBoundNumber(doc.FileName, pointer, "exclusiveMinimum", prop.Value);
                        break;

                    case "exclusiveMaximum":
                        node.ExclusiveMaximum = ParseBoundNumber(doc.FileName, pointer, "exclusiveMaximum", prop.Value);
                        break;

                    case "minLength":
                        node.MinLength = ParseNonNegativeInt(doc.FileName, pointer, "minLength", prop.Value);
                        break;

                    case "maxLength":
                        node.MaxLength = ParseNonNegativeInt(doc.FileName, pointer, "maxLength", prop.Value);
                        break;

                    case "minItems":
                        node.MinItems = ParseNonNegativeInt(doc.FileName, pointer, "minItems", prop.Value);
                        break;

                    case "maxItems":
                        node.MaxItems = ParseNonNegativeInt(doc.FileName, pointer, "maxItems", prop.Value);
                        break;

                    case "format":
                        if (prop.Value.ValueKind != JsonValueKind.String)
                        {
                            throw new InvalidOperationException("format must be a string in " + doc.FileName + "#" + pointer);
                        }

                        string formatName = prop.Value.GetString() ?? string.Empty;
                        if (!string.Equals(formatName, "date-time", StringComparison.Ordinal))
                        {
                            throw new InvalidOperationException(
                                "Unsupported JSON Schema format '" + formatName + "' in " + doc.FileName + "#" + pointer);
                        }

                        node.Format = formatName;
                        break;

                    default:
                        throw new InvalidOperationException(
                            "Unsupported JSON Schema keyword '" + prop.Name + "' in " + doc.FileName + "#" + pointer);
                }
            }

            return node;
        }

        private CompiledSchemaNode[] CompileSchemaArray(RawSchemaDocument doc, string pointer, JsonElement array)
        {
            if (array.ValueKind != JsonValueKind.Array)
            {
                throw new InvalidOperationException("Schema array expected at " + doc.FileName + "#" + pointer);
            }

            var list = new List<CompiledSchemaNode>();
            int index = 0;
            foreach (JsonElement item in array.EnumerateArray())
            {
                list.Add(CompileNode(doc, pointer + "/" + index.ToString(CultureInfo.InvariantCulture), item));
                index++;
            }

            return list.ToArray();
        }

        private CompiledSchemaNode ResolveReference(string sourceFile, string refTarget)
        {
            if (string.IsNullOrEmpty(refTarget))
            {
                throw new InvalidOperationException("Empty $ref in " + sourceFile);
            }

            string targetDocFile;
            string fragment;

            int hashIndex = refTarget.IndexOf('#', StringComparison.Ordinal);
            if (hashIndex == 0)
            {
                targetDocFile = sourceFile;
                fragment = refTarget.Substring(1);
            }
            else if (hashIndex > 0)
            {
                string uriPart = refTarget.Substring(0, hashIndex);
                fragment = refTarget.Substring(hashIndex + 1);
                targetDocFile = ResolveDocumentFile(sourceFile, uriPart);
            }
            else
            {
                targetDocFile = ResolveDocumentFile(sourceFile, refTarget);
                fragment = string.Empty;
            }

            if (fragment.Length > 0)
            {
                fragment = Uri.UnescapeDataString(fragment);
                if (fragment[0] != '/')
                {
                    throw new InvalidOperationException(
                        "Unsupported non-JSON-Pointer fragment '" + refTarget + "' in " + sourceFile);
                }
            }

            string normalizedPointer = fragment;
            if (compiledNodes.TryGetValue((targetDocFile, normalizedPointer), out CompiledSchemaNode? cached))
            {
                return cached;
            }

            RawSchemaDocument targetDoc = rawByFile[targetDocFile];
            JsonElement targetElement = ResolveJsonPointer(targetDoc, normalizedPointer);
            return CompileNode(targetDoc, normalizedPointer, targetElement);
        }

        private string ResolveDocumentFile(string sourceFile, string targetUri)
        {
            if (rawById.TryGetValue(targetUri, out RawSchemaDocument? byIdDoc))
            {
                return byIdDoc.FileName;
            }

            if (rawByFile.TryGetValue(targetUri, out RawSchemaDocument? byFileDoc))
            {
                return byFileDoc.FileName;
            }

            throw new InvalidOperationException(
                "Unresolved schema $ref '" + targetUri + "' from " + sourceFile);
        }

        private static JsonElement ResolveJsonPointer(RawSchemaDocument doc, string pointer)
        {
            JsonElement current = doc.Document.RootElement;
            if (string.IsNullOrEmpty(pointer))
            {
                return current;
            }

            string[] segments = pointer.Split('/');
            for (int i = 1; i < segments.Length; i++)
            {
                string token = UnescapeJsonPointer(segments[i]);
                if (current.ValueKind == JsonValueKind.Object)
                {
                    if (!current.TryGetProperty(token, out JsonElement next))
                    {
                        throw new InvalidOperationException(
                            "Unresolved JSON pointer '" + pointer + "' in " + doc.FileName);
                    }

                    current = next;
                }
                else if (current.ValueKind == JsonValueKind.Array &&
                         int.TryParse(token, NumberStyles.None, CultureInfo.InvariantCulture, out int idx) &&
                         idx >= 0 &&
                         idx < current.GetArrayLength())
                {
                    current = current[idx];
                }
                else
                {
                    throw new InvalidOperationException(
                        "Unresolved JSON pointer '" + pointer + "' in " + doc.FileName);
                }
            }

            return current;
        }

        private void VerifyNoDirectRefCycles()
        {
            foreach (CompiledSchemaNode start in compiledNodes.Values)
            {
                if (start.Ref is null)
                {
                    continue;
                }

                var visited = new HashSet<CompiledSchemaNode> { start };
                CompiledSchemaNode? current = start.Ref;
                while (current is not null)
                {
                    if (!visited.Add(current))
                    {
                        throw new InvalidOperationException(
                            "Direct $ref cycle detected starting at " + start.SourceFile + "#" + start.Pointer);
                    }

                    current = current.Ref;
                }
            }
        }

        private static SchemaTypeFlags ParseTypes(string fileName, string pointer, JsonElement element)
        {
            if (element.ValueKind == JsonValueKind.String)
            {
                return ParseSingleType(fileName, pointer, element.GetString() ?? string.Empty);
            }

            if (element.ValueKind == JsonValueKind.Array)
            {
                SchemaTypeFlags flags = SchemaTypeFlags.None;
                foreach (JsonElement item in element.EnumerateArray())
                {
                    if (item.ValueKind != JsonValueKind.String)
                    {
                        throw new InvalidOperationException("type array entries must be strings in " + fileName + "#" + pointer);
                    }

                    flags |= ParseSingleType(fileName, pointer, item.GetString() ?? string.Empty);
                }

                if (flags == SchemaTypeFlags.None)
                {
                    throw new InvalidOperationException("type array must not be empty in " + fileName + "#" + pointer);
                }

                return flags;
            }

            throw new InvalidOperationException("type must be a string or array in " + fileName + "#" + pointer);
        }

        private static SchemaTypeFlags ParseSingleType(string fileName, string pointer, string typeName) => typeName switch
        {
            "null" => SchemaTypeFlags.Null,
            "boolean" => SchemaTypeFlags.Boolean,
            "object" => SchemaTypeFlags.Object,
            "array" => SchemaTypeFlags.Array,
            "string" => SchemaTypeFlags.String,
            "number" => SchemaTypeFlags.Number,
            "integer" => SchemaTypeFlags.Integer,
            _ => throw new InvalidOperationException(
                "Unsupported JSON Schema type '" + typeName + "' in " + fileName + "#" + pointer),
        };

        private static JsonNumber ParseBoundNumber(string fileName, string pointer, string keyword, JsonElement element)
        {
            if (element.ValueKind != JsonValueKind.Number)
            {
                throw new InvalidOperationException(keyword + " must be a number in " + fileName + "#" + pointer);
            }

            return JsonNumber.Parse(element.GetRawText());
        }

        private static int ParseNonNegativeInt(string fileName, string pointer, string keyword, JsonElement element)
        {
            if (element.ValueKind != JsonValueKind.Number || !element.TryGetInt32(out int value) || value < 0)
            {
                throw new InvalidOperationException(keyword + " must be a non-negative integer in " + fileName + "#" + pointer);
            }

            return value;
        }

        private static string EscapeJsonPointer(string token) =>
            token.Replace("~", "~0", StringComparison.Ordinal).Replace("/", "~1", StringComparison.Ordinal);

        private static string UnescapeJsonPointer(string token) =>
            token.Replace("~1", "/", StringComparison.Ordinal).Replace("~0", "~", StringComparison.Ordinal);
    }
}

internal sealed class CompiledSchemaDocument
{
    public CompiledSchemaDocument(string fileName, string? id, CompiledSchemaNode root)
    {
        FileName = fileName;
        Id = id;
        Root = root;
    }

    public string FileName { get; }
    public string? Id { get; }
    public CompiledSchemaNode Root { get; }
}

[Flags]
internal enum SchemaTypeFlags
{
    None = 0,
    Null = 1 << 0,
    Boolean = 1 << 1,
    Object = 1 << 2,
    Array = 1 << 3,
    String = 1 << 4,
    Number = 1 << 5,
    Integer = 1 << 6,
}

internal sealed class CompiledSchemaNode
{
    public CompiledSchemaNode(string sourceFile, string pointer)
    {
        SourceFile = sourceFile;
        Pointer = pointer;
    }

    public string SourceFile { get; }
    public string Pointer { get; }

    public bool? BooleanSchema { get; set; }
    public CompiledSchemaNode? Ref { get; set; }
    public SchemaTypeFlags AllowedTypes { get; set; }
    public bool HasConst { get; set; }
    public JsonElement ConstValue { get; set; }
    public JsonElement[]? EnumValues { get; set; }
    public CompiledSchemaNode[]? AnyOf { get; set; }
    public CompiledSchemaNode[]? AllOf { get; set; }
    public CompiledSchemaNode[]? OneOf { get; set; }
    public CompiledSchemaNode? Not { get; set; }
    public Dictionary<string, CompiledSchemaNode>? Properties { get; set; }
    public string[]? Required { get; set; }
    public CompiledSchemaNode? AdditionalProperties { get; set; }
    public CompiledSchemaNode? UnevaluatedProperties { get; set; }
    public CompiledSchemaNode? Items { get; set; }
    public JsonNumber? Minimum { get; set; }
    public JsonNumber? Maximum { get; set; }
    public JsonNumber? ExclusiveMinimum { get; set; }
    public JsonNumber? ExclusiveMaximum { get; set; }
    public int? MinLength { get; set; }
    public int? MaxLength { get; set; }
    public int? MinItems { get; set; }
    public int? MaxItems { get; set; }
    public string? Format { get; set; }
}
