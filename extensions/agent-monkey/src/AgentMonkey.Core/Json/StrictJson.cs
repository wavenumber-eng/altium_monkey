using System;
using System.Collections.Generic;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Json;

/// <summary>
/// Handwritten JSON framing that runs before any generated binding sees a
/// payload: UTF-8 only, bounded nesting, no duplicate keys, no trailing data.
/// </summary>
public static class StrictJson
{
    public const int MaximumDepth = 32;

    private static readonly UTF8Encoding StrictUtf8 = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false, throwOnInvalidBytes: true);

    /// <summary>Throws <see cref="ContractException"/> unless <paramref name="utf8"/> is strict JSON.</summary>
    public static void Validate(ReadOnlySpan<byte> utf8)
    {
        if (utf8.Length >= 3 && utf8[0] == 0xEF && utf8[1] == 0xBB && utf8[2] == 0xBF)
        {
            throw new ContractException("json_invalid", "JSON must not start with a byte order mark.");
        }

        // The reader checks UTF-8 only in what it decodes, so a bad byte in a value would reach a handler.
        try
        {
            StrictUtf8.GetCharCount(utf8);
        }
        catch (DecoderFallbackException)
        {
            throw new ContractException("json_invalid", "JSON must be valid UTF-8.");
        }

        var reader = new Utf8JsonReader(utf8, new JsonReaderOptions
        {
            MaxDepth = MaximumDepth,
            CommentHandling = JsonCommentHandling.Disallow,
            AllowTrailingCommas = false,
        });

        var scopes = new Stack<HashSet<string>?>();
        try
        {
            while (reader.Read())
            {
                switch (reader.TokenType)
                {
                    case JsonTokenType.StartObject:
                        scopes.Push(new HashSet<string>(StringComparer.Ordinal));
                        break;
                    case JsonTokenType.StartArray:
                        scopes.Push(null);
                        break;
                    case JsonTokenType.EndObject:
                    case JsonTokenType.EndArray:
                        scopes.Pop();
                        break;
                    case JsonTokenType.PropertyName:
                        string name = reader.GetString() ?? string.Empty;
                        HashSet<string>? keys = scopes.Peek();
                        if (keys is not null && !keys.Add(name))
                        {
                            throw new ContractException("json_duplicate_key", "Duplicate JSON key '" + name + "'.");
                        }

                        break;
                }
            }
        }
        catch (JsonException exception)
        {
            throw new ContractException("json_invalid", exception.Message);
        }

        if (reader.BytesConsumed != utf8.Length)
        {
            throw new ContractException("json_invalid", "Unexpected data after the JSON value.");
        }
    }

    public static byte[] Utf8(string json) => Encoding.UTF8.GetBytes(json);
}
