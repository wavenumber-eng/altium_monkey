#nullable enable

using System;
using System.IO;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Visual;

/// <summary>
/// Pure, host-free image sizing, PNG header validation, and MCP image content block extraction helpers.
/// </summary>
public static class CaptureHelpers
{
    public const int MinDimension = 64;
    public const int MaxDimension = 2048;
    public const int MaxInlinePngBytes = 2 * 1024 * 1024;

    private static readonly byte[] PngSignature = { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A };

    /// <summary>
    /// Computes aspect-preserving dimensions that fit inside (maxWidth, maxHeight) without upscaling.
    /// </summary>
    public static (int Width, int Height) FitDimensions(int srcWidth, int srcHeight, int maxWidth, int maxHeight)
    {
        int mw = Math.Clamp(maxWidth, MinDimension, MaxDimension);
        int mh = Math.Clamp(maxHeight, MinDimension, MaxDimension);
        if (srcWidth <= 0 || srcHeight <= 0)
        {
            return (mw, mh);
        }

        double scale = Math.Min(1.0, Math.Min((double)mw / srcWidth, (double)mh / srcHeight));
        int w = Math.Max(1, (int)Math.Round(srcWidth * scale));
        int h = Math.Max(1, (int)Math.Round(srcHeight * scale));
        return (w, h);
    }

    /// <summary>
    /// Validates a PNG byte buffer's magic header and IHDR chunk and extracts its pixel dimensions.
    /// </summary>
    public static bool IsValidPng(byte[]? data, out int width, out int height)
    {
        width = 0;
        height = 0;
        if (data == null || data.Length < 24)
        {
            return false;
        }

        for (int i = 0; i < PngSignature.Length; i++)
        {
            if (data[i] != PngSignature[i])
            {
                return false;
            }
        }

        // Bytes 12..15 must be ASCII "IHDR".
        if (data[12] != (byte)'I' || data[13] != (byte)'H' || data[14] != (byte)'D' || data[15] != (byte)'R')
        {
            return false;
        }

        width = (data[16] << 24) | (data[17] << 16) | (data[18] << 8) | data[19];
        height = (data[20] << 24) | (data[21] << 16) | (data[22] << 8) | data[23];
        return width > 0 && height > 0;
    }

    /// <summary>
    /// Inspects an operation payload; if it is an <c>agent_monkey.capture_result</c> or
    /// <c>agent_monkey.layer_stack_manage_result</c> carrying <c>image_base64</c>,
    /// extracts mimeType, base64 data, and a compact metadata-only JSON text summary for MCP content[].
    /// </summary>
    public static bool TryExtractMcpImage(
        ReadOnlyMemory<byte> payload,
        out string mimeType,
        out string base64,
        out string summaryText)
    {
        mimeType = string.Empty;
        base64 = string.Empty;
        summaryText = string.Empty;
        if (payload.IsEmpty)
        {
            return false;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(payload);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object ||
                !root.TryGetProperty("type", out JsonElement typeEl) ||
                typeEl.ValueKind != JsonValueKind.String)
            {
                return false;
            }

            string? payloadType = typeEl.GetString();
            if (!string.Equals(payloadType, "agent_monkey.capture_result", StringComparison.Ordinal) &&
                !string.Equals(payloadType, "agent_monkey.layer_stack_manage_result", StringComparison.Ordinal))
            {
                return false;
            }

            if (!root.TryGetProperty("image_base64", out JsonElement b64El) ||
                b64El.ValueKind != JsonValueKind.String ||
                string.IsNullOrEmpty(b64El.GetString()))
            {
                return false;
            }

            base64 = b64El.GetString()!;
            mimeType = root.TryGetProperty("mime_type", out JsonElement mimeEl) && mimeEl.ValueKind == JsonValueKind.String
                ? mimeEl.GetString() ?? "image/png"
                : "image/png";

            using var ms = new MemoryStream();
            using (var w = new Utf8JsonWriter(ms))
            {
                w.WriteStartObject();
                foreach (JsonProperty prop in root.EnumerateObject())
                {
                    if (string.Equals(prop.Name, "image_base64", StringComparison.Ordinal))
                    {
                        continue;
                    }

                    prop.WriteTo(w);
                }

                w.WriteEndObject();
            }

            summaryText = Encoding.UTF8.GetString(ms.ToArray());
            return true;
        }
        catch
        {
            return false;
        }
    }
}
