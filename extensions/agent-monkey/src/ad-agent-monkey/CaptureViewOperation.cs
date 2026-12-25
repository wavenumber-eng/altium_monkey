#nullable enable

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Visual;
using RT_ClientServerInterface;
using RT_MBA2.SDK;
using RT_PCB;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>
/// capture_view: produces a bounded PNG snapshot of an open Altium document
/// (schematic, library, board, or multi-board) without modal dialogs or desktop
/// screen grabs. Runs a short UI-thread phase inside <see cref="UiWorkQueue"/>
/// to grab the live window bitmap (skipping redundant <c>doc.Focus()</c> when
/// the target document is already active and checking uniformity via
/// <c>LockBits</c>), then releases Altium's UI thread and performs downscaling,
/// PNG encoding, byte-budget enforcement, atomic disk write, and Base64
/// encoding on a bounded off-UI worker.
/// </summary>
internal static class CaptureViewOperation
{
    private const uint PwRenderFullContent = 0x00000002;

    // Bounds peak unmanaged 4K bitmap memory (1 capture in flight at a time) and prevents output_path write races.
    private static readonly SemaphoreSlim OffUiCaptureGate = new SemaphoreSlim(1, 1);
    private static int pendingCaptures;

    internal static void RegisterOffUi(
        IDictionary<string, AsyncOffUiOperation> offUiOperations,
        IClient client,
        UiWorkQueue queue) =>
        offUiOperations["capture_view"] = (input, json, cancellation) => CaptureAsync(client, queue, input, json, cancellation);

    private sealed class UiCaptureResult : IDisposable
    {
        public string ResolvedPath { get; init; } = string.Empty;
        public string DocKind { get; init; } = string.Empty;
        public string Method { get; set; } = "vector_render";
        public Bitmap? RawBitmap { get; set; }
        public byte[]? ReadyPngBytes { get; set; }
        public List<string> Warnings { get; } = new List<string>();
        public long FocusMs { get; set; }
        public long PrintMs { get; set; }
        public long UniformMs { get; set; }
        public bool SkippedFocus { get; set; }
        public bool? OnCurrentDesktop { get; set; }
        public int SourceWidth { get; set; }
        public int SourceHeight { get; set; }

        public void Dispose()
        {
            RawBitmap?.Dispose();
            RawBitmap = null;
        }
    }

    private static async Task CaptureAsync(
        IClient client,
        UiWorkQueue queue,
        JsonElement input,
        Utf8JsonWriter json,
        CancellationToken cancellation)
    {
        string documentPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string mode = ObjectEdits.Text(input, "mode") ?? "auto";
        int maxWidth = input.TryGetProperty("max_width", out JsonElement mwEl) && mwEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(mwEl.GetInt32(), CaptureHelpers.MinDimension, CaptureHelpers.MaxDimension)
            : 1280;
        int maxHeight = input.TryGetProperty("max_height", out JsonElement mhEl) && mhEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(mhEl.GetInt32(), CaptureHelpers.MinDimension, CaptureHelpers.MaxDimension)
            : 960;
        bool includeBase64 = ObjectEdits.Flag(input, "include_base64") ?? true;
        string? outputPath = ObjectEdits.Text(input, "output_path");
        if (!string.IsNullOrWhiteSpace(outputPath))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(outputPath, out string normalizedOut))
            {
                throw OperationException.BadInput("output_path must be a full path ending in .png.");
            }

            if (!normalizedOut.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
            {
                throw OperationException.BadInput("output_path must end in .png.");
            }

            outputPath = normalizedOut;
        }

        var highlightIds = new HashSet<string>(StringComparer.Ordinal);
        if (input.TryGetProperty("object_ids", out JsonElement idsEl) && idsEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement idEl in idsEl.EnumerateArray())
            {
                if (idEl.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(idEl.GetString()))
                {
                    highlightIds.Add(idEl.GetString()!);
                }
            }
        }

        if (Interlocked.Increment(ref pendingCaptures) > UiWorkQueue.MaximumPending)
        {
            Interlocked.Decrement(ref pendingCaptures);
            throw new OperationException(503, "queue_full", "Altium already has " + UiWorkQueue.MaximumPending + " capture requests waiting; retry shortly.");
        }

        long gateMs = 0;
        bool gateAcquired = false;
        try
        {
            Stopwatch gateSw = Stopwatch.StartNew();
            gateAcquired = await OffUiCaptureGate.WaitAsync(UiWorkQueue.DefaultQueueWaitTimeout, cancellation).ConfigureAwait(false);
            gateSw.Stop();
            gateMs = gateSw.ElapsedMilliseconds;
            if (!gateAcquired)
            {
                throw new OperationException(
                    504,
                    "altium_timeout",
                    "Another capture_view request remained active for over " + UiWorkQueue.DefaultQueueWaitTimeout.TotalSeconds + " seconds; retry shortly.");
            }

            UiWorkOutcome<UiCaptureResult> uiOutcome = await queue.RunWithTimingAsync(
                () => CaptureOnUiThread(client, documentPath, mode, maxWidth, maxHeight, highlightIds),
                cancellation).ConfigureAwait(false);
            using UiCaptureResult captured = uiOutcome.Value;
            OperationTimingContext.RecordUiTiming(uiOutcome.QueueWaitMs, uiOutcome.UiExecMs);
            cancellation.ThrowIfCancellationRequested();

            // Off-UI processing: downscale, PNG encode, budget enforcement, atomic disk write, Base64.
            long encodeMs = 0;
            long diskMs = 0;
            long b64Ms = 0;
            byte[] pngBytes;

            if (captured.RawBitmap != null)
            {
                Stopwatch encSw = Stopwatch.StartNew();
                pngBytes = ResizeAndEncodeWithinBudget(captured.RawBitmap, maxWidth, maxHeight, CaptureHelpers.MaxInlinePngBytes);
                encSw.Stop();
                encodeMs = encSw.ElapsedMilliseconds;
                // Release the large 4K unmanaged bitmap as soon as PNG encoding finishes.
                captured.Dispose();
            }
            else
            {
                Stopwatch encSw = Stopwatch.StartNew();
                pngBytes = EnforceByteBudgetFromPng(captured.ReadyPngBytes!, CaptureHelpers.MaxInlinePngBytes);
                encSw.Stop();
                encodeMs = encSw.ElapsedMilliseconds;
            }

            if (!CaptureHelpers.IsValidPng(pngBytes, out int width, out int height))
            {
                throw new OperationException(500, "capture_failed", "Generated image failed PNG header validation.");
            }

            if (!string.IsNullOrWhiteSpace(outputPath))
            {
                cancellation.ThrowIfCancellationRequested();
                Stopwatch diskSw = Stopwatch.StartNew();
                WriteFileAtomically(outputPath, pngBytes);
                diskSw.Stop();
                diskMs = diskSw.ElapsedMilliseconds;
            }

            string? base64 = null;
            if (includeBase64)
            {
                Stopwatch b64Sw = Stopwatch.StartNew();
                base64 = Convert.ToBase64String(pngBytes);
                b64Sw.Stop();
                b64Ms = b64Sw.ElapsedMilliseconds;
            }

            int srcW = captured.SourceWidth > 0 ? captured.SourceWidth : width;
            int srcH = captured.SourceHeight > 0 ? captured.SourceHeight : height;
            OperationTimingContext.AddNote(string.Format(
                CultureInfo.InvariantCulture,
                "method={0} gate={1}ms focus={2}ms print={3}ms uniform={4}ms encode={5}ms disk={6}ms b64={7}ms src={8}x{9} out={10}x{11} bytes={12} skip_focus={13} desktop_cur={14}",
                captured.Method,
                gateMs,
                captured.FocusMs,
                captured.PrintMs,
                captured.UniformMs,
                encodeMs,
                diskMs,
                b64Ms,
                srcW,
                srcH,
                width,
                height,
                pngBytes.Length,
                captured.SkippedFocus ? "true" : "false",
                captured.OnCurrentDesktop.HasValue ? (captured.OnCurrentDesktop.Value ? "true" : "false") : "unknown"));

            json.WriteStartObject();
            json.WriteString("type", "agent_monkey.capture_result");
            json.WriteString("version", "a0");
            json.WriteString("source", "live");
            json.WriteString("document_path", captured.ResolvedPath);
            json.WriteString("document_kind", captured.DocKind);
            json.WriteString("capture_method", captured.Method);
            json.WriteString("mime_type", "image/png");
            json.WriteNumber("width", width);
            json.WriteNumber("height", height);
            json.WriteNumber("bytes", pngBytes.Length);
            if (!string.IsNullOrWhiteSpace(outputPath))
            {
                json.WriteString("output_path", outputPath);
            }

            if (base64 != null)
            {
                json.WriteString("image_base64", base64);
            }

            json.WriteStartArray("warnings");
            foreach (string w in captured.Warnings) json.WriteStringValue(w);
            json.WriteEndArray();
            json.WriteEndObject();
        }
        finally
        {
            if (gateAcquired)
            {
                OffUiCaptureGate.Release();
            }

            Interlocked.Decrement(ref pendingCaptures);
        }
    }

    private static UiCaptureResult CaptureOnUiThread(
        IClient client,
        string documentPath,
        string mode,
        int maxWidth,
        int maxHeight,
        HashSet<string> highlightIds)
    {
        (string resolvedPath, string rawKind) = LiveDesign.FindDocument(client, documentPath) ?? throw OperationException.NotFound(
            "document_not_found",
            "No open project or open editor has the document " + documentPath + ".");
        string docKind = NormalizeDocumentKind(rawKind);
        var result = new UiCaptureResult
        {
            ResolvedPath = resolvedPath,
            DocKind = docKind,
            Method = "vector_render",
        };

        try
        {
            if (mode != "vector")
            {
                if (TryGrabMbaBitmap(client, resolvedPath, out Bitmap? mbaBmp))
                {
                    result.RawBitmap = mbaBmp;
                    result.Method = "mba_screenshot";
                    result.SourceWidth = mbaBmp!.Width;
                    result.SourceHeight = mbaBmp.Height;
                    return result;
                }

                if (TryGrabOpenWindowBitmap(client, resolvedPath, result, out Bitmap? winBmp))
                {
                    result.RawBitmap = winBmp;
                    result.Method = "window_print";
                    result.SourceWidth = winBmp!.Width;
                    result.SourceHeight = winBmp.Height;
                    return result;
                }

                if (mode == "window")
                {
                    throw new OperationException(409, "view_not_visible", "The document does not have a visible Altium window to capture in mode=window; use mode=auto or mode=vector.");
                }

                result.Warnings.Add("Document viewport was not open/visible; rendered directly from live Altium objects (vector_render).");
            }

            result.ReadyPngBytes = RenderVectorPng(client, resolvedPath, docKind, maxWidth, maxHeight, highlightIds, result.Warnings);
            result.Method = "vector_render";
            return result;
        }
        catch
        {
            result.Dispose();
            throw;
        }
    }

    private static string NormalizeDocumentKind(string raw) => raw.ToUpperInvariant() switch
    {
        "SCH" => "sheet",
        "SCHLIB" => "schlib",
        "PCB" => "board",
        "PCBLIB" => "pcblib",
        "SDDOC" or "MBS" or "MBSDOC" or "MULTIBOARDSCHEMATIC" or "SYSTEMDESIGN" => "mbs",
        "MBADOC" or "MULTIBOARDASSEMBLY" or "MBA" or "MBA2" => "mba",
        _ => raw.ToLowerInvariant(),
    };

    private static bool TryGrabMbaBitmap(IClient client, string path, out Bitmap? bitmap)
    {
        bitmap = null;
        try
        {
            IServerDocument? doc = client.GetDocumentByPath(path);
            if (doc == null || !doc.GetIsShown()) return false;
            IServerDocumentView? view = doc.GetSnippetView();
            if (view is IMBA2_SDK_DocumentView mbaView)
            {
                string temp = Path.Combine(Path.GetTempPath(), "agent-monkey-mba-" + Guid.NewGuid().ToString("N") + ".png");
                try
                {
                    mbaView.SaveScreenshot(temp);
                    if (File.Exists(temp))
                    {
                        // Copy into a detached bitmap so the temp file can be deleted immediately.
                        using var loaded = new Bitmap(temp);
                        bitmap = new Bitmap(loaded);
                        return true;
                    }
                }
                finally
                {
                    if (File.Exists(temp)) File.Delete(temp);
                }
            }
        }
        catch
        {
            bitmap?.Dispose();
            bitmap = null;
        }

        return false;
    }

    private static bool TryGrabOpenWindowBitmap(
        IClient client,
        string path,
        UiCaptureResult timing,
        out Bitmap? bitmap)
    {
        bitmap = null;
        try
        {
            IServerDocument? doc = client.GetDocumentByPath(path);
            if (doc == null || !doc.GetIsShown())
            {
                return false;
            }

            // Skip redundant doc.Focus() ONLY when Client.GetCurrentView() confirms the requested
            // document is the actively painted editor view (never relying on DM_FocusedDocument fallback).
            IServerDocument? activeDoc = null;
            try
            {
                activeDoc = client.GetCurrentView()?.GetOwnerDocument();
            }
            catch
            {
                activeDoc = null;
            }

            if (activeDoc != null && LiveDesign.SamePath(activeDoc.GetFileName(), path))
            {
                timing.SkippedFocus = true;
                timing.FocusMs = 0;
            }
            else
            {
                Stopwatch focusSw = Stopwatch.StartNew();
                doc.Focus();
                focusSw.Stop();
                timing.FocusMs = focusSw.ElapsedMilliseconds;
                timing.SkippedFocus = false;
            }

            IntPtr hwnd = AltiumModalState.MainWindow(client);
            if (hwnd == IntPtr.Zero || !GetClientRect(hwnd, out RECT rect))
            {
                return false;
            }

            timing.OnCurrentDesktop = VirtualDesktopState.TryIsOnCurrentVirtualDesktop(hwnd);

            int w = rect.Right - rect.Left;
            int h = rect.Bottom - rect.Top;
            if (w < CaptureHelpers.MinDimension || h < CaptureHelpers.MinDimension)
            {
                return false;
            }

            var bmp = new Bitmap(w, h, PixelFormat.Format32bppArgb);
            try
            {
                Stopwatch printSw = Stopwatch.StartNew();
                bool printed;
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    IntPtr hdc = g.GetHdc();
                    try
                    {
                        printed = PrintWindow(hwnd, hdc, PwRenderFullContent);
                    }
                    finally
                    {
                        g.ReleaseHdc(hdc);
                    }
                }

                printSw.Stop();
                timing.PrintMs = printSw.ElapsedMilliseconds;
                if (!printed)
                {
                    bmp.Dispose();
                    return false;
                }

                Stopwatch uniSw = Stopwatch.StartNew();
                bool uniform = IsUniformBitmapFast(bmp);
                uniSw.Stop();
                timing.UniformMs = uniSw.ElapsedMilliseconds;
                if (uniform)
                {
                    bmp.Dispose();
                    return false;
                }

                bitmap = bmp;
                return true;
            }
            catch
            {
                bmp.Dispose();
                throw;
            }
        }
        catch
        {
            bitmap?.Dispose();
            bitmap = null;
            return false;
        }
    }

    private static byte[] RenderVectorPng(
        IClient client,
        string path,
        string docKind,
        int maxWidth,
        int maxHeight,
        HashSet<string> highlightIds,
        List<string> warnings)
    {
        var items = new List<(string Id, string Kind, string Layer, string Label, CoordBox Box)>();
        CoordBox? totalBounds = null;
        using var dummyMs = new MemoryStream();
        using var dummyJson = new Utf8JsonWriter(dummyMs);

        try
        {
            if (docKind == "board")
            {
                LiveBoard live = LiveBoard.Require(client, path);
                var writer = new ObjectWriter(dummyJson, LengthUnit.Mil, live.Board.GetState_XOrigin(), live.Board.GetState_YOrigin());
                BoardObjects.Visit(live, writer, new ReadWarnings(), found =>
                {
                    if (found.Row.Bounds is CoordBox b && found.Row.Kind != "layer")
                    {
                        string label = found.Row.Texts.FirstOrDefault(t => !string.IsNullOrWhiteSpace(t)) ?? string.Empty;
                        items.Add((found.Row.Id, found.Row.Kind, found.Row.Layer, label, b));
                        totalBounds = totalBounds is CoordBox cur ? cur.Union(b) : b;
                    }
                });
            }
            else if (docKind == "pcblib")
            {
                (IPCB_Library lib, LiveBoard backing) = LiveBoard.RequirePcbLib(client, path);
                var writer = new ObjectWriter(dummyJson, LengthUnit.Mil, 0, 0);
                PcbLibObjects.Visit(lib, backing, writer, new ReadWarnings(), found =>
                {
                    if (found.Row.Bounds is CoordBox b)
                    {
                        string label = found.Row.Texts.FirstOrDefault(t => !string.IsNullOrWhiteSpace(t)) ?? string.Empty;
                        items.Add((found.Row.Id, found.Row.Kind, found.Row.Layer, label, b));
                        totalBounds = totalBounds is CoordBox cur ? cur.Union(b) : b;
                    }
                });
            }
            else if (docKind == "sheet")
            {
                ISch_Document doc = LiveDesign.SchServer.GetSchDocumentByPath(path) ?? LiveDesign.RequireSchematic(path, load: true);
                var writer = new ObjectWriter(dummyJson, LengthUnit.Mil, 0, 0);
                SheetObjects.Visit(doc, writer, new ReadWarnings(), found =>
                {
                    if (found.Row.Bounds is CoordBox b)
                    {
                        string label = found.Row.Texts.FirstOrDefault(t => !string.IsNullOrWhiteSpace(t)) ?? string.Empty;
                        items.Add((found.Row.Id, found.Row.Kind, string.Empty, label, b));
                        totalBounds = totalBounds is CoordBox cur ? cur.Union(b) : b;
                    }
                });
            }
            else if (docKind == "schlib")
            {
                (ISch_Lib lib, _) = LiveDesign.RequireSchLib(client, path, load: true);
                var writer = new ObjectWriter(dummyJson, LengthUnit.Mil, 0, 0);
                SchLibObjects.Visit(lib, writer, new ReadWarnings(), found =>
                {
                    if (found.Row.Bounds is CoordBox b)
                    {
                        string label = found.Row.Texts.FirstOrDefault(t => !string.IsNullOrWhiteSpace(t)) ?? string.Empty;
                        items.Add((found.Row.Id, found.Row.Kind, string.Empty, label, b));
                        totalBounds = totalBounds is CoordBox cur ? cur.Union(b) : b;
                    }
                });
            }
            else if (docKind == "mbs")
            {
                (IServerDocument mbsSrv, ISch_Document? mbsSch) = MultiBoardObjects.RequireMbs(client, path);
                var writer = new ObjectWriter(dummyJson, LengthUnit.Mil, 0, 0);
                MultiBoardObjects.VisitMbs(mbsSrv, mbsSch, writer, new ReadWarnings(), found =>
                {
                    if (found.Row.Bounds is CoordBox b)
                    {
                        string label = found.Row.Texts.FirstOrDefault(t => !string.IsNullOrWhiteSpace(t)) ?? string.Empty;
                        items.Add((found.Row.Id, found.Row.Kind, string.Empty, label, b));
                        totalBounds = totalBounds is CoordBox cur ? cur.Union(b) : b;
                    }
                });
            }
            else if (docKind == "mba")
            {
                IMBA2_SDK_Document mba = MultiBoardObjects.RequireMba(client, path);
                var writer = new ObjectWriter(dummyJson, LengthUnit.Mm, 0, 0);
                MultiBoardObjects.VisitMba(mba, writer, new ReadWarnings(), found =>
                {
                    if (found.Row.Bounds is CoordBox b)
                    {
                        string label = found.Row.Texts.FirstOrDefault(t => !string.IsNullOrWhiteSpace(t)) ?? string.Empty;
                        items.Add((found.Row.Id, found.Row.Kind, string.Empty, label, b));
                        totalBounds = totalBounds is CoordBox cur ? cur.Union(b) : b;
                    }
                });
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Vector fallback partial read: " + ex.Message);
        }

        // If object_ids were supplied and found, zoom viewport onto their bounding box.
        if (highlightIds.Count > 0)
        {
            CoordBox? focused = null;
            foreach (var it in items)
            {
                if (highlightIds.Contains(it.Id))
                {
                    focused = focused is CoordBox cur ? cur.Union(it.Box) : it.Box;
                }
            }

            if (focused is CoordBox f)
            {
                totalBounds = f;
            }
        }

        CoordBox world = totalBounds ?? new CoordBox(0, 0, 10_000_000, 7_500_000);
        double worldW = Math.Max(1.0, world.Right - world.Left);
        double worldH = Math.Max(1.0, world.Top - world.Bottom);

        int margin = 36;
        double aspect = worldW / worldH;
        int imgW = maxWidth;
        int imgH = (int)Math.Round(imgW / aspect);
        if (imgH > maxHeight)
        {
            imgH = maxHeight;
            imgW = (int)Math.Round(imgH * aspect);
        }

        int minW = Math.Min(320, maxWidth);
        int minH = Math.Min(240, maxHeight);
        imgW = Math.Clamp(imgW, minW, maxWidth);
        imgH = Math.Clamp(imgH, minH, maxHeight);

        double drawW = Math.Max(1.0, imgW - (2 * margin));
        double drawH = Math.Max(1.0, imgH - (2 * margin));
        double scale = Math.Min(drawW / worldW, drawH / worldH);
        double offsetX = margin + ((drawW - (worldW * scale)) * 0.5);
        double offsetY = margin + ((drawH - (worldH * scale)) * 0.5);

        float MapX(long x) => (float)(offsetX + ((x - world.Left) * scale));
        float MapY(long y) => (float)(imgH - (offsetY + ((y - world.Bottom) * scale)));

        using var bmp = new Bitmap(imgW, imgH, PixelFormat.Format32bppArgb);
        using (Graphics g = Graphics.FromImage(bmp))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            bool isPcb = docKind is "board" or "pcblib";
            g.Clear(isPcb ? Color.FromArgb(14, 16, 20) : Color.FromArgb(250, 248, 242));

            using var labelFont = new Font("Consolas", 8.5f, FontStyle.Regular);
            using var titleFont = new Font("Consolas", 9.5f, FontStyle.Bold);
            using var titleBrush = new SolidBrush(isPcb ? Color.FromArgb(245, 179, 53) : Color.FromArgb(40, 44, 52));
            g.DrawString(Path.GetFileName(path) + " (" + docKind + ", " + items.Count + " objects)", titleFont, titleBrush, 10, 8);

            foreach (var it in items)
            {
                bool hl = highlightIds.Contains(it.Id);
                float x1 = MapX(it.Box.Left);
                float x2 = MapX(it.Box.Right);
                float yTop = MapY(it.Box.Top);
                float yBot = MapY(it.Box.Bottom);
                float rw = Math.Max(2f, Math.Abs(x2 - x1));
                float rh = Math.Max(2f, Math.Abs(yBot - yTop));
                float rx = Math.Min(x1, x2);
                float ry = Math.Min(yTop, yBot);

                Color c = ColorFor(it.Kind, it.Layer, isPcb, hl);
                using var pen = new Pen(c, hl ? 2.5f : (it.Kind is "board_outline" or "component" or "symbol" ? 1.6f : 1.1f));
                if (it.Kind is "pad" or "via" or "fill" or "polygon" or "region")
                {
                    using var brush = new SolidBrush(Color.FromArgb(it.Kind == "polygon" ? 48 : 135, c));
                    g.FillRectangle(brush, rx, ry, rw, rh);
                    g.DrawRectangle(pen, rx, ry, rw, rh);
                }
                else
                {
                    g.DrawRectangle(pen, rx, ry, rw, rh);
                }

                if ((it.Kind is "component" or "symbol" or "footprint" or "net_label" or "port" or "power_port") &&
                    it.Label.Length > 0 && rw >= 14)
                {
                    using var tb = new SolidBrush(c);
                    g.DrawString(it.Label, labelFont, tb, rx + 2, Math.Max(22f, ry - 12f));
                }
            }
        }

        return EncodePng(bmp);
    }

    private static Color ColorFor(string kind, string layer, bool isPcb, bool highlighted)
    {
        if (highlighted) return Color.FromArgb(255, 230, 0);
        if (!isPcb)
        {
            return kind switch
            {
                "component" or "symbol" or "sheet_symbol" => Color.FromArgb(145, 35, 35),
                "wire" or "bus" => Color.FromArgb(20, 75, 160),
                "net_label" or "port" or "power_port" => Color.FromArgb(160, 40, 140),
                "pin" => Color.FromArgb(40, 40, 40),
                _ => Color.FromArgb(80, 90, 100),
            };
        }

        if (kind == "board_outline") return Color.FromArgb(245, 179, 53);
        if (layer.StartsWith("BOTTOM", StringComparison.OrdinalIgnoreCase)) return Color.FromArgb(72, 149, 239);
        if (layer.StartsWith("TOP", StringComparison.OrdinalIgnoreCase)) return Color.FromArgb(230, 68, 68);
        if (layer == "MULTILAYER") return Color.FromArgb(190, 195, 205);
        if (layer.StartsWith("MECHANICAL", StringComparison.OrdinalIgnoreCase)) return Color.FromArgb(180, 120, 220);
        return Color.FromArgb(120, 200, 140);
    }

    /// <summary>
    /// Resizes <paramref name="source"/> directly from the in-memory bitmap and enforces
    /// the byte budget without decoding intermediate PNG buffers back into GDI+ bitmaps.
    /// </summary>
    private static byte[] ResizeAndEncodeWithinBudget(Bitmap source, int maxWidth, int maxHeight, int maxBytes)
    {
        int curMaxW = maxWidth;
        int curMaxH = maxHeight;
        byte[] encoded = ResizeToPng(source, curMaxW, curMaxH);
        for (int attempt = 0; attempt < 3 && encoded.Length > maxBytes; attempt++)
        {
            var (prevW, prevH) = CaptureHelpers.FitDimensions(source.Width, source.Height, curMaxW, curMaxH);
            curMaxW = Math.Max(CaptureHelpers.MinDimension, (int)(prevW * 0.7));
            curMaxH = Math.Max(CaptureHelpers.MinDimension, (int)(prevH * 0.7));
            encoded = ResizeToPng(source, curMaxW, curMaxH);
        }

        return encoded;
    }

    private static byte[] ResizeToPng(Bitmap source, int maxWidth, int maxHeight)
    {
        var (w, h) = CaptureHelpers.FitDimensions(source.Width, source.Height, maxWidth, maxHeight);
        if (w == source.Width && h == source.Height)
        {
            return EncodePng(source);
        }

        using var scaled = new Bitmap(w, h, PixelFormat.Format32bppArgb);
        using (Graphics g = Graphics.FromImage(scaled))
        {
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.DrawImage(source, 0, 0, w, h);
        }

        return EncodePng(scaled);
    }

    private static byte[] EncodePng(Bitmap bmp)
    {
        using var ms = new MemoryStream();
        bmp.Save(ms, ImageFormat.Png);
        return ms.ToArray();
    }

    private static byte[] EnforceByteBudgetFromPng(byte[] pngBytes, int maxBytes)
    {
        byte[] current = pngBytes;
        for (int attempt = 0; attempt < 3 && current.Length > maxBytes; attempt++)
        {
            using var ms = new MemoryStream(current);
            using var bmp = new Bitmap(ms);
            current = ResizeToPng(bmp, Math.Max(CaptureHelpers.MinDimension, (int)(bmp.Width * 0.7)), Math.Max(CaptureHelpers.MinDimension, (int)(bmp.Height * 0.7)));
        }

        return current;
    }

    private static void WriteFileAtomically(string outputPath, byte[] bytes)
    {
        string? dir = Path.GetDirectoryName(outputPath);
        if (!string.IsNullOrEmpty(dir))
        {
            Directory.CreateDirectory(dir);
        }

        string tempPath = Path.Combine(
            string.IsNullOrEmpty(dir) ? Path.GetTempPath() : dir,
            ".am-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".tmp");
        try
        {
            File.WriteAllBytes(tempPath, bytes);
            File.Move(tempPath, outputPath, overwrite: true);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            throw new OperationException(500, "output_write_failed", "Could not write capture PNG to " + outputPath + ": " + ex.Message);
        }
        finally
        {
            try
            {
                if (File.Exists(tempPath)) File.Delete(tempPath);
            }
            catch
            {
            }
        }
    }

    /// <summary>
    /// Samples a 16x16 grid via <see cref="Bitmap.LockBits"/> and <see cref="Marshal.Copy"/>
    /// (safe, no <c>unsafe</c> blocks, sub-millisecond vs hundreds of <c>GetPixel</c> locks).
    /// </summary>
    private static bool IsUniformBitmapFast(Bitmap bmp)
    {
        int width = bmp.Width;
        int height = bmp.Height;
        if (width <= 0 || height <= 0)
        {
            return true;
        }

        var rect = new Rectangle(0, 0, width, height);
        BitmapData data = bmp.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        try
        {
            byte[] row = new byte[width * 4];
            int stepX = Math.Max(1, width / 16);
            int stepY = Math.Max(1, height / 16);

            bool hasSample = false;
            byte sb = 0, sg = 0, sr = 0, sa = 0;

            for (int y = 0; y < height; y += stepY)
            {
                IntPtr rowPtr = new IntPtr(data.Scan0.ToInt64() + ((long)y * data.Stride));
                Marshal.Copy(rowPtr, row, 0, row.Length);
                for (int x = 0; x < width; x += stepX)
                {
                    int idx = x * 4;
                    if (!hasSample)
                    {
                        sb = row[idx];
                        sg = row[idx + 1];
                        sr = row[idx + 2];
                        sa = row[idx + 3];
                        hasSample = true;
                    }
                    else if (row[idx] != sb || row[idx + 1] != sg || row[idx + 2] != sr || row[idx + 3] != sa)
                    {
                        return false;
                    }
                }
            }

            return true;
        }
        finally
        {
            bmp.UnlockBits(data);
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct RECT
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetClientRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool PrintWindow(IntPtr hwnd, IntPtr hdcBlt, uint nFlags);
}
