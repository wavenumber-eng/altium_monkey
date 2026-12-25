#nullable enable

using System;
using System.Text;
using AgentMonkey.Core.Visual;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class CaptureHelpersTests
{
    private static byte[] MakeMinimalPngHeader(int width, int height)
    {
        byte[] bytes = new byte[32];
        byte[] sig = { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A };
        Array.Copy(sig, bytes, sig.Length);
        bytes[12] = (byte)'I';
        bytes[13] = (byte)'H';
        bytes[14] = (byte)'D';
        bytes[15] = (byte)'R';
        bytes[16] = (byte)((width >> 24) & 0xFF);
        bytes[17] = (byte)((width >> 16) & 0xFF);
        bytes[18] = (byte)((width >> 8) & 0xFF);
        bytes[19] = (byte)(width & 0xFF);
        bytes[20] = (byte)((height >> 24) & 0xFF);
        bytes[21] = (byte)((height >> 16) & 0xFF);
        bytes[22] = (byte)((height >> 8) & 0xFF);
        bytes[23] = (byte)(height & 0xFF);
        return bytes;
    }

    [Fact]
    public void FitDimensions_preserves_aspect_and_never_upscales()
    {
        Assert.Equal((1280, 720), CaptureHelpers.FitDimensions(2560, 1440, 1280, 960));
        Assert.Equal((800, 600), CaptureHelpers.FitDimensions(800, 600, 1280, 960));
        Assert.Equal((640, 480), CaptureHelpers.FitDimensions(1600, 1200, 1280, 480));
    }

    [Fact]
    public void IsValidPng_validates_signature_and_dimensions()
    {
        byte[] png = MakeMinimalPngHeader(1024, 768);
        Assert.True(CaptureHelpers.IsValidPng(png, out int w, out int h));
        Assert.Equal(1024, w);
        Assert.Equal(768, h);

        Assert.False(CaptureHelpers.IsValidPng(new byte[] { 1, 2, 3, 4 }, out _, out _));
        Assert.False(CaptureHelpers.IsValidPng(MakeMinimalPngHeader(0, 768), out _, out _));
    }

    [Fact]
    public void TryExtractMcpImage_extracts_image_and_strips_base64_from_text_summary()
    {
        string b64 = Convert.ToBase64String(MakeMinimalPngHeader(320, 240));
        string payload = "{\"type\":\"agent_monkey.capture_result\",\"version\":\"a0\",\"source\":\"live\",\"document_path\":\"C:\\\\a.PcbDoc\",\"document_kind\":\"board\",\"capture_method\":\"vector_render\",\"mime_type\":\"image/png\",\"width\":320,\"height\":240,\"bytes\":32,\"image_base64\":\"" + b64 + "\",\"warnings\":[]}";
        Assert.True(CaptureHelpers.TryExtractMcpImage(Encoding.UTF8.GetBytes(payload), out string mime, out string data, out string summary));
        Assert.Equal("image/png", mime);
        Assert.Equal(b64, data);
        Assert.DoesNotContain("image_base64", summary);
        Assert.Contains("\"width\":320", summary);
    }

    [Fact]
    public void TryExtractMcpImage_handles_layer_stack_render_diagram_and_ignores_non_image_manage_results()
    {
        string b64 = Convert.ToBase64String(MakeMinimalPngHeader(640, 420));
        string diagramPayload = "{\"type\":\"agent_monkey.layer_stack_manage_result\",\"version\":\"a0\",\"source\":\"live\",\"action\":\"render_diagram\",\"units\":\"mm\",\"dry_run\":false,\"applied\":false,\"document_modified\":false,\"mime_type\":\"image/png\",\"image_base64\":\"" + b64 + "\",\"image_width\":640,\"image_height\":420,\"image_bytes\":32,\"notes\":[],\"warnings\":[]}";
        Assert.True(CaptureHelpers.TryExtractMcpImage(Encoding.UTF8.GetBytes(diagramPayload), out string mime, out string data, out string summary));
        Assert.Equal("image/png", mime);
        Assert.Equal(b64, data);
        Assert.DoesNotContain("image_base64", summary);
        Assert.Contains("\"image_width\":640", summary);

        string nonDiagramPayload = "{\"type\":\"agent_monkey.layer_stack_manage_result\",\"version\":\"a0\",\"source\":\"live\",\"action\":\"compute_impedance\",\"units\":\"mm\",\"dry_run\":false,\"applied\":true,\"document_modified\":true,\"notes\":[],\"warnings\":[]}";
        Assert.False(CaptureHelpers.TryExtractMcpImage(Encoding.UTF8.GetBytes(nonDiagramPayload), out _, out _, out _));
    }
}
