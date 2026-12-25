using System;
using System.Collections.Generic;
using System.Globalization;
using System.Numerics;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Json;

/// <summary>
/// Zero-dependency Draft 2020-12 JSON Schema validator over <see cref="JsonElement"/>.
/// Implements exact JSON numeric integrality/bounds, Unicode codepoint string lengths,
/// strict RFC 3339 date-time validation, non-short-circuiting <c>anyOf</c> annotation
/// propagation, and arbitrary-subschema <c>unevaluatedProperties</c>.
/// </summary>
internal static class ContractSchemaValidator
{
    private const int MaxEvaluationDepth = 128;

    public static bool Validate(CompiledSchemaNode schema, JsonElement instance, out string errorLocation, out string errorMessage)
    {
        ValidationFailure? failure = null;
        HashSet<string>? evaluated = null;
        bool valid = Evaluate(schema, instance, "$", depth: 0, ref evaluated, ref failure);
        if (valid)
        {
            errorLocation = string.Empty;
            errorMessage = string.Empty;
            return true;
        }

        errorLocation = failure?.Location ?? "$";
        errorMessage = failure?.Message ?? "validation failed";
        return false;
    }

    private static bool Evaluate(
        CompiledSchemaNode schema,
        JsonElement instance,
        string path,
        int depth,
        ref HashSet<string>? parentEvaluated,
        ref ValidationFailure? firstFailure)
    {
        if (depth > MaxEvaluationDepth)
        {
            RecordFailure(ref firstFailure, path, "maximum schema evaluation depth exceeded");
            return false;
        }

        if (schema.BooleanSchema.HasValue)
        {
            if (!schema.BooleanSchema.Value)
            {
                RecordFailure(ref firstFailure, path, "is disallowed by false schema");
                return false;
            }

            return true;
        }

        bool valid = true;
        HashSet<string>? localEvaluated = null;

        if (schema.AllowedTypes != SchemaTypeFlags.None && !MatchesType(instance, schema.AllowedTypes))
        {
            RecordFailure(ref firstFailure, path, "has invalid JSON type " + instance.ValueKind);
            valid = false;
        }

        if (schema.HasConst && !JsonValuesEqual(instance, schema.ConstValue))
        {
            RecordFailure(ref firstFailure, path, "does not match const value");
            valid = false;
        }

        if (schema.EnumValues is not null)
        {
            bool matched = false;
            foreach (JsonElement allowed in schema.EnumValues)
            {
                if (JsonValuesEqual(instance, allowed))
                {
                    matched = true;
                    break;
                }
            }

            if (!matched)
            {
                RecordFailure(ref firstFailure, path, "is not one of the allowed enum values");
                valid = false;
            }
        }

        if (instance.ValueKind == JsonValueKind.Number)
        {
            if (schema.Minimum.HasValue || schema.Maximum.HasValue ||
                schema.ExclusiveMinimum.HasValue || schema.ExclusiveMaximum.HasValue)
            {
                JsonNumber actual = JsonNumber.Parse(instance.GetRawText());
                if (schema.Minimum.HasValue && actual.CompareTo(schema.Minimum.Value) < 0)
                {
                    RecordFailure(ref firstFailure, path, "is less than minimum " + schema.Minimum.Value);
                    valid = false;
                }

                if (schema.Maximum.HasValue && actual.CompareTo(schema.Maximum.Value) > 0)
                {
                    RecordFailure(ref firstFailure, path, "exceeds maximum " + schema.Maximum.Value);
                    valid = false;
                }

                if (schema.ExclusiveMinimum.HasValue && actual.CompareTo(schema.ExclusiveMinimum.Value) <= 0)
                {
                    RecordFailure(ref firstFailure, path, "must be strictly greater than " + schema.ExclusiveMinimum.Value);
                    valid = false;
                }

                if (schema.ExclusiveMaximum.HasValue && actual.CompareTo(schema.ExclusiveMaximum.Value) >= 0)
                {
                    RecordFailure(ref firstFailure, path, "must be strictly less than " + schema.ExclusiveMaximum.Value);
                    valid = false;
                }
            }
        }
        else if (instance.ValueKind == JsonValueKind.String)
        {
            if (schema.MinLength.HasValue || schema.MaxLength.HasValue || schema.Format is not null)
            {
                string text = instance.GetString() ?? string.Empty;
                if (schema.MinLength.HasValue || schema.MaxLength.HasValue)
                {
                    int runeCount = CountRunes(text);
                    if (schema.MinLength.HasValue && runeCount < schema.MinLength.Value)
                    {
                        RecordFailure(ref firstFailure, path, "is shorter than minLength " + schema.MinLength.Value.ToString(CultureInfo.InvariantCulture));
                        valid = false;
                    }

                    if (schema.MaxLength.HasValue && runeCount > schema.MaxLength.Value)
                    {
                        RecordFailure(ref firstFailure, path, "exceeds maxLength " + schema.MaxLength.Value.ToString(CultureInfo.InvariantCulture));
                        valid = false;
                    }
                }

                if (schema.Format is not null && !IsValidRfc3339DateTime(text))
                {
                    RecordFailure(ref firstFailure, path, "is not a valid RFC 3339 date-time");
                    valid = false;
                }
            }
        }
        else if (instance.ValueKind == JsonValueKind.Array)
        {
            int count = instance.GetArrayLength();
            if (schema.MinItems.HasValue && count < schema.MinItems.Value)
            {
                RecordFailure(ref firstFailure, path, "has fewer than minItems " + schema.MinItems.Value.ToString(CultureInfo.InvariantCulture));
                valid = false;
            }

            if (schema.MaxItems.HasValue && count > schema.MaxItems.Value)
            {
                RecordFailure(ref firstFailure, path, "exceeds maxItems " + schema.MaxItems.Value.ToString(CultureInfo.InvariantCulture));
                valid = false;
            }

            if (schema.Items is not null)
            {
                int index = 0;
                foreach (JsonElement item in instance.EnumerateArray())
                {
                    HashSet<string>? itemEvaluated = null;
                    string itemPath = path + "[" + index.ToString(CultureInfo.InvariantCulture) + "]";
                    if (!Evaluate(schema.Items, item, itemPath, depth + 1, ref itemEvaluated, ref firstFailure))
                    {
                        valid = false;
                    }

                    index++;
                }
            }
        }
        else if (instance.ValueKind == JsonValueKind.Object)
        {
            if (schema.Required is not null)
            {
                foreach (string req in schema.Required)
                {
                    if (!instance.TryGetProperty(req, out _))
                    {
                        RecordFailure(ref firstFailure, path, "is missing required property '" + req + "'");
                        valid = false;
                    }
                }
            }

            if (schema.Properties is not null)
            {
                foreach (JsonProperty prop in instance.EnumerateObject())
                {
                    if (schema.Properties.TryGetValue(prop.Name, out CompiledSchemaNode? propSchema))
                    {
                        AddEvaluated(ref localEvaluated, prop.Name);
                        HashSet<string>? childEvaluated = null;
                        if (!Evaluate(propSchema, prop.Value, path + "." + prop.Name, depth + 1, ref childEvaluated, ref firstFailure))
                        {
                            valid = false;
                        }
                    }
                }
            }

            if (schema.AdditionalProperties is not null)
            {
                foreach (JsonProperty prop in instance.EnumerateObject())
                {
                    if (schema.Properties is not null && schema.Properties.ContainsKey(prop.Name))
                    {
                        continue;
                    }

                    HashSet<string>? childEvaluated = null;
                    if (Evaluate(schema.AdditionalProperties, prop.Value, path + "." + prop.Name, depth + 1, ref childEvaluated, ref firstFailure))
                    {
                        AddEvaluated(ref localEvaluated, prop.Name);
                    }
                    else
                    {
                        valid = false;
                    }
                }
            }
        }

        // Applicator keywords ($ref, allOf, anyOf, oneOf, not)
        if (schema.Ref is not null)
        {
            HashSet<string>? refEvaluated = null;
            if (Evaluate(schema.Ref, instance, path, depth + 1, ref refEvaluated, ref firstFailure))
            {
                MergeEvaluated(ref localEvaluated, refEvaluated);
            }
            else
            {
                valid = false;
            }
        }

        if (schema.AllOf is not null)
        {
            foreach (CompiledSchemaNode branch in schema.AllOf)
            {
                HashSet<string>? branchEvaluated = null;
                if (Evaluate(branch, instance, path, depth + 1, ref branchEvaluated, ref firstFailure))
                {
                    MergeEvaluated(ref localEvaluated, branchEvaluated);
                }
                else
                {
                    valid = false;
                }
            }
        }

        if (schema.AnyOf is not null)
        {
            // Draft 2020-12: MUST evaluate ALL branches without short-circuiting so
            // evaluated-property annotations from every matching branch propagate to
            // unevaluatedProperties, while failing branches' annotations are discarded.
            bool anyValid = false;
            ValidationFailure? branchFailure = null;
            foreach (CompiledSchemaNode branch in schema.AnyOf)
            {
                HashSet<string>? branchEvaluated = null;
                ValidationFailure? currentFailure = null;
                if (Evaluate(branch, instance, path, depth + 1, ref branchEvaluated, ref currentFailure))
                {
                    anyValid = true;
                    MergeEvaluated(ref localEvaluated, branchEvaluated);
                }
                else if (branchFailure is null && currentFailure is not null)
                {
                    branchFailure = currentFailure;
                }
            }

            if (!anyValid)
            {
                RecordFailure(ref firstFailure, branchFailure?.Location ?? path, branchFailure?.Message ?? "does not satisfy anyOf");
                valid = false;
            }
        }

        if (schema.OneOf is not null)
        {
            int matchedCount = 0;
            HashSet<string>? matchedEvaluated = null;
            ValidationFailure? branchFailure = null;
            foreach (CompiledSchemaNode branch in schema.OneOf)
            {
                HashSet<string>? branchEvaluated = null;
                ValidationFailure? currentFailure = null;
                if (Evaluate(branch, instance, path, depth + 1, ref branchEvaluated, ref currentFailure))
                {
                    matchedCount++;
                    matchedEvaluated = branchEvaluated;
                }
                else if (branchFailure is null && currentFailure is not null)
                {
                    branchFailure = currentFailure;
                }
            }

            if (matchedCount == 1)
            {
                MergeEvaluated(ref localEvaluated, matchedEvaluated);
            }
            else
            {
                RecordFailure(
                    ref firstFailure,
                    matchedCount == 0 ? (branchFailure?.Location ?? path) : path,
                    matchedCount == 0
                        ? (branchFailure?.Message ?? "does not satisfy oneOf")
                        : "matched multiple oneOf branches");
                valid = false;
            }
        }

        if (schema.Not is not null)
        {
            HashSet<string>? ignoredEvaluated = null;
            ValidationFailure? ignoredFailure = null;
            if (Evaluate(schema.Not, instance, path, depth + 1, ref ignoredEvaluated, ref ignoredFailure))
            {
                RecordFailure(ref firstFailure, path, "must not satisfy 'not' subschema");
                valid = false;
            }
        }

        // unevaluatedProperties runs AFTER properties, additionalProperties, $ref, allOf, anyOf, oneOf.
        if (instance.ValueKind == JsonValueKind.Object && schema.UnevaluatedProperties is not null)
        {
            List<string>? newlyEvaluated = null;
            foreach (JsonProperty prop in instance.EnumerateObject())
            {
                if (localEvaluated is not null && localEvaluated.Contains(prop.Name))
                {
                    continue;
                }

                HashSet<string>? childEvaluated = null;
                if (Evaluate(schema.UnevaluatedProperties, prop.Value, path + "." + prop.Name, depth + 1, ref childEvaluated, ref firstFailure))
                {
                    newlyEvaluated ??= new List<string>();
                    newlyEvaluated.Add(prop.Name);
                }
                else
                {
                    valid = false;
                }
            }

            if (newlyEvaluated is not null)
            {
                foreach (string name in newlyEvaluated)
                {
                    AddEvaluated(ref localEvaluated, name);
                }
            }
        }

        if (valid)
        {
            MergeEvaluated(ref parentEvaluated, localEvaluated);
        }

        return valid;
    }

    private static bool MatchesType(JsonElement element, SchemaTypeFlags allowed)
    {
        return element.ValueKind switch
        {
            JsonValueKind.Null => (allowed & SchemaTypeFlags.Null) != 0,
            JsonValueKind.True or JsonValueKind.False => (allowed & SchemaTypeFlags.Boolean) != 0,
            JsonValueKind.Object => (allowed & SchemaTypeFlags.Object) != 0,
            JsonValueKind.Array => (allowed & SchemaTypeFlags.Array) != 0,
            JsonValueKind.String => (allowed & SchemaTypeFlags.String) != 0,
            JsonValueKind.Number => (allowed & SchemaTypeFlags.Number) != 0 ||
                                    ((allowed & SchemaTypeFlags.Integer) != 0 && JsonNumber.Parse(element.GetRawText()).IsInteger),
            _ => false,
        };
    }

    internal static bool JsonValuesEqual(JsonElement a, JsonElement b)
    {
        if (a.ValueKind != b.ValueKind)
        {
            return false;
        }

        switch (a.ValueKind)
        {
            case JsonValueKind.Null:
            case JsonValueKind.True:
            case JsonValueKind.False:
                return true;

            case JsonValueKind.String:
                return string.Equals(a.GetString(), b.GetString(), StringComparison.Ordinal);

            case JsonValueKind.Number:
                return JsonNumber.Parse(a.GetRawText()).CompareTo(JsonNumber.Parse(b.GetRawText())) == 0;

            case JsonValueKind.Array:
                if (a.GetArrayLength() != b.GetArrayLength())
                {
                    return false;
                }

                int len = a.GetArrayLength();
                for (int i = 0; i < len; i++)
                {
                    if (!JsonValuesEqual(a[i], b[i]))
                    {
                        return false;
                    }
                }

                return true;

            case JsonValueKind.Object:
                int countA = 0;
                foreach (JsonProperty prop in a.EnumerateObject())
                {
                    countA++;
                    if (!b.TryGetProperty(prop.Name, out JsonElement bVal) || !JsonValuesEqual(prop.Value, bVal))
                    {
                        return false;
                    }
                }

                int countB = 0;
                foreach (JsonProperty _ in b.EnumerateObject())
                {
                    countB++;
                }

                return countA == countB;

            default:
                return false;
        }
    }

    internal static int CountRunes(string text)
    {
        int count = 0;
        foreach (Rune _ in text.EnumerateRunes())
        {
            count++;
        }

        return count;
    }

    /// <summary>
    /// Strict RFC 3339 Section 5.6 date-time validator supporting arbitrary fractional-second precision.
    /// </summary>
    internal static bool IsValidRfc3339DateTime(string text)
    {
        // Minimum length: "YYYY-MM-DDTHH:MM:SSZ" = 20 chars.
        if (text.Length < 20)
        {
            return false;
        }

        if (!TryParseDigits(text, 0, 4, out int year) ||
            text[4] != '-' ||
            !TryParseDigits(text, 5, 2, out int month) ||
            text[7] != '-' ||
            !TryParseDigits(text, 8, 2, out int day) ||
            (text[10] != 'T' && text[10] != 't') ||
            !TryParseDigits(text, 11, 2, out int hour) ||
            text[13] != ':' ||
            !TryParseDigits(text, 14, 2, out int minute) ||
            text[16] != ':' ||
            !TryParseDigits(text, 17, 2, out int second))
        {
            return false;
        }

        if (month < 1 || month > 12)
        {
            return false;
        }

        int maxDay = DaysInMonth(year, month);
        if (day < 1 || day > maxDay)
        {
            return false;
        }

        if (hour > 23 || minute > 59 || second > 60)
        {
            return false;
        }

        int pos = 19;
        if (pos < text.Length && text[pos] == '.')
        {
            pos++;
            int fracStart = pos;
            while (pos < text.Length && IsAsciiDigit(text[pos]))
            {
                pos++;
            }

            if (pos == fracStart)
            {
                return false;
            }
        }

        if (pos >= text.Length)
        {
            return false;
        }

        int offsetMinutes = 0;
        if (text[pos] == 'Z' || text[pos] == 'z')
        {
            if (pos + 1 != text.Length)
            {
                return false;
            }
        }
        else if (text[pos] == '+' || text[pos] == '-')
        {
            bool negativeOffset = text[pos] == '-';
            if (pos + 6 != text.Length ||
                !TryParseDigits(text, pos + 1, 2, out int offHour) ||
                text[pos + 3] != ':' ||
                !TryParseDigits(text, pos + 4, 2, out int offMinute) ||
                offHour > 23 ||
                offMinute > 59)
            {
                return false;
            }

            offsetMinutes = (offHour * 60 + offMinute) * (negativeOffset ? -1 : 1);
        }
        else
        {
            return false;
        }

        if (second == 60)
        {
            // RFC 3339 leap second occurs only at 23:59:60 UTC.
            int utcTotalMinutes = ((hour * 60 + minute - offsetMinutes) % 1440 + 1440) % 1440;
            if (utcTotalMinutes != (23 * 60 + 59))
            {
                return false;
            }
        }

        return true;
    }

    private static bool TryParseDigits(string s, int start, int length, out int value)
    {
        value = 0;
        if (start + length > s.Length)
        {
            return false;
        }

        for (int i = 0; i < length; i++)
        {
            char c = s[start + i];
            if (!IsAsciiDigit(c))
            {
                return false;
            }

            value = value * 10 + (c - '0');
        }

        return true;
    }

    private static bool IsAsciiDigit(char c) => c >= '0' && c <= '9';

    private static int DaysInMonth(int year, int month) => month switch
    {
        1 or 3 or 5 or 7 or 8 or 10 or 12 => 31,
        4 or 6 or 9 or 11 => 30,
        2 => (year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)) ? 29 : 28,
        _ => 0,
    };

    private static void AddEvaluated(ref HashSet<string>? target, string name)
    {
        target ??= new HashSet<string>(StringComparer.Ordinal);
        target.Add(name);
    }

    private static void MergeEvaluated(ref HashSet<string>? target, HashSet<string>? source)
    {
        if (source is null || source.Count == 0)
        {
            return;
        }

        if (target is null)
        {
            target = new HashSet<string>(source, StringComparer.Ordinal);
            return;
        }

        target.UnionWith(source);
    }

    private static void RecordFailure(ref ValidationFailure? firstFailure, string location, string message)
    {
        firstFailure ??= new ValidationFailure(location, message);
    }

    private sealed class ValidationFailure
    {
        public ValidationFailure(string location, string message)
        {
            Location = location;
            Message = message;
        }

        public string Location { get; }
        public string Message { get; }
    }
}

/// <summary>
/// Arbitrary-precision normalized decimal representation of a JSON number
/// (<c>(-1)^negative * 0.digits * 10^exponent10</c>) for exact Draft 2020-12
/// integer checks, numeric equality, and range comparisons without IEEE-754 or Int32 loss.
/// </summary>
internal readonly struct JsonNumber : IComparable<JsonNumber>
{
    private readonly bool isZero;
    private readonly bool isNegative;
    private readonly string digits;
    private readonly BigInteger exponent10;
    private readonly string rawText;

    private JsonNumber(bool isZero, bool isNegative, string digits, BigInteger exponent10, string rawText)
    {
        this.isZero = isZero;
        this.isNegative = isNegative;
        this.digits = digits;
        this.exponent10 = exponent10;
        this.rawText = rawText;
    }

    public bool IsInteger => isZero || exponent10 >= digits.Length;

    public static JsonNumber Parse(string raw)
    {
        int i = 0;
        bool neg = false;
        if (i < raw.Length && raw[i] == '-')
        {
            neg = true;
            i++;
        }

        var mantissa = new StringBuilder(raw.Length);
        int intDigitCount = 0;
        while (i < raw.Length && raw[i] >= '0' && raw[i] <= '9')
        {
            mantissa.Append(raw[i]);
            intDigitCount++;
            i++;
        }

        if (i < raw.Length && raw[i] == '.')
        {
            i++;
            while (i < raw.Length && raw[i] >= '0' && raw[i] <= '9')
            {
                mantissa.Append(raw[i]);
                i++;
            }
        }

        BigInteger explicitExp = BigInteger.Zero;
        if (i < raw.Length && (raw[i] == 'e' || raw[i] == 'E'))
        {
            i++;
            bool expNeg = false;
            if (i < raw.Length && (raw[i] == '+' || raw[i] == '-'))
            {
                expNeg = raw[i] == '-';
                i++;
            }

            int expStart = i;
            while (i < raw.Length && raw[i] >= '0' && raw[i] <= '9')
            {
                i++;
            }

            if (i > expStart)
            {
                explicitExp = BigInteger.Parse(raw.AsSpan(expStart, i - expStart), NumberStyles.None, CultureInfo.InvariantCulture);
                if (expNeg)
                {
                    explicitExp = -explicitExp;
                }
            }
        }

        int firstNonZero = 0;
        while (firstNonZero < mantissa.Length && mantissa[firstNonZero] == '0')
        {
            firstNonZero++;
        }

        if (firstNonZero == mantissa.Length)
        {
            return new JsonNumber(isZero: true, isNegative: false, digits: string.Empty, exponent10: BigInteger.Zero, rawText: raw);
        }

        int lastNonZero = mantissa.Length - 1;
        while (lastNonZero > firstNonZero && mantissa[lastNonZero] == '0')
        {
            lastNonZero--;
        }

        string normalizedDigits = mantissa.ToString(firstNonZero, lastNonZero - firstNonZero + 1);
        BigInteger exp10 = explicitExp + (intDigitCount - firstNonZero);
        return new JsonNumber(isZero: false, isNegative: neg, digits: normalizedDigits, exponent10: exp10, rawText: raw);
    }

    public int CompareTo(JsonNumber other)
    {
        if (isZero && other.isZero)
        {
            return 0;
        }

        if (isZero)
        {
            return other.isNegative ? 1 : -1;
        }

        if (other.isZero)
        {
            return isNegative ? -1 : 1;
        }

        if (isNegative != other.isNegative)
        {
            return isNegative ? -1 : 1;
        }

        int magCompare = exponent10.CompareTo(other.exponent10);
        if (magCompare == 0)
        {
            magCompare = string.CompareOrdinal(digits, other.digits);
        }

        return isNegative ? -magCompare : magCompare;
    }

    public override string ToString() => rawText;
}
