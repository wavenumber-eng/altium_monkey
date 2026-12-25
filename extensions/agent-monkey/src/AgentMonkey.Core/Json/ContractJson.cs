using System;
using System.IO;
using System.Text.Json;

namespace AgentMonkey.Core.Json;

/// <summary>
/// Writes a payload with <see cref="Utf8JsonWriter"/>, then proves it against
/// its embedded Draft 2020-12 JSON Schema before it leaves the process.
/// </summary>
public static class ContractJson
{
    public static byte[] Write(Action<Utf8JsonWriter> write)
    {
        if (write is null)
        {
            throw new ArgumentNullException(nameof(write));
        }

        using var stream = new MemoryStream();
        using (var writer = new Utf8JsonWriter(stream, new JsonWriterOptions { Indented = false }))
        {
            write(writer);
        }

        return stream.ToArray();
    }

    /// <summary>Strictly parses <paramref name="utf8"/> and validates it against <typeparamref name="T"/> without cloning.</summary>
    public static void Validate<T>(ReadOnlyMemory<byte> utf8)
        where T : struct, IContractSchema
    {
        StrictJson.Validate(utf8.Span);
        CompiledSchemaNode schema = CompiledSchemaCache<T>.Schema;
        try
        {
            using JsonDocument document = JsonDocument.Parse(utf8);
            if (!ContractSchemaValidator.Validate(schema, document.RootElement, out string location, out string message))
            {
                throw new ContractException(
                    "schema_invalid",
                    "Payload does not satisfy " + typeof(T).Name + ": " + location + " " + message);
            }
        }
        catch (JsonException exception)
        {
            throw new ContractException("json_invalid", exception.Message);
        }
    }

    /// <summary>Strictly parses <paramref name="utf8"/>, validates it against <typeparamref name="T"/>, and returns a cloned <see cref="JsonElement"/>.</summary>
    public static JsonElement Read<T>(ReadOnlyMemory<byte> utf8)
        where T : struct, IContractSchema
    {
        StrictJson.Validate(utf8.Span);
        CompiledSchemaNode schema = CompiledSchemaCache<T>.Schema;
        try
        {
            using JsonDocument document = JsonDocument.Parse(utf8);
            if (!ContractSchemaValidator.Validate(schema, document.RootElement, out string location, out string message))
            {
                throw new ContractException(
                    "schema_invalid",
                    "Payload does not satisfy " + typeof(T).Name + ": " + location + " " + message);
            }

            return document.RootElement.Clone();
        }
        catch (JsonException exception)
        {
            throw new ContractException("json_invalid", exception.Message);
        }
    }

    /// <summary>Writes a payload and fails closed if it does not satisfy <typeparamref name="T"/>.</summary>
    public static byte[] WriteValidated<T>(Action<Utf8JsonWriter> write)
        where T : struct, IContractSchema
    {
        byte[] payload = Write(write);
        Validate<T>(payload);
        return payload;
    }

    private static class CompiledSchemaCache<T>
        where T : struct, IContractSchema
    {
        public static readonly CompiledSchemaNode Schema =
            ContractSchemaRegistry.Default.GetRootSchema(default(T).SchemaFile);
    }
}
