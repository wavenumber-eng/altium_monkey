#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>
/// Pure, host-free helpers for PCB layer stackup normalization, controlled
/// impedance validation, Simbeor unit/etch-factor conversions, and safe
/// stackup file pre-checks.
/// </summary>
public static class LayerStackHelpers
{
    public const string OutsideUndoNote =
        "Altium Layer Stack Manager edits modify the live PCB in memory outside Altium's PCB:Undo stack. " +
        "Leave unsaved or close without saving to discard, or export a .stackup snapshot before bulk edits.";

    public const double DefaultFrequencyGHz = 1.0;
    public const double MmPerMil = 0.0254;
    public const double NmPerMm = 1_000_000.0;
    public const double OzCopperToMm = 0.035;

    // --- Roughness model mapping (0..5 matches TRoughnessModelType / TLsmSdkRoughnessModelType / RoughnessModelType) ---

    public static string RoughnessModelName(int code) => code switch
    {
        0 => "NONE",
        1 => "MODIFIED_HAMMERSTAD",
        2 => "HURAY_SNOWBALL",
        3 => "MODIFIED_GROISS",
        4 => "HEMISPHERICAL",
        5 => "HURAY_BRACKEN",
        _ => "NONE",
    };

    public static bool TryParseRoughnessModel(string? value, out int code, out string canonical)
    {
        code = 0;
        canonical = "NONE";
        if (string.IsNullOrWhiteSpace(value))
        {
            return false;
        }

        string norm = NormalizeToken(value);
        switch (norm)
        {
            case "NONE":
            case "NOROUGHNESS":
            case "ROUGHNESSMODELNOROUGHNESS":
            case "LSMTLROUGHNESSMODELNOROUGHNESS":
                code = 0;
                canonical = "NONE";
                return true;
            case "MODIFIEDHAMMERSTAD":
            case "MHAMMERSTAD":
            case "HAMMERSTAD":
            case "ROUGHNESSMODELMHAMMERSTAD":
            case "LSMTLROUGHNESSMODELMHAMMERSTAD":
                code = 1;
                canonical = "MODIFIED_HAMMERSTAD";
                return true;
            case "HURAYSNOWBALL":
            case "SNOWBALL":
            case "ROUGHNESSMODELHURAYSNOWBALL":
            case "LSMTLROUGHNESSMODELHURAYSNOWBALL":
                code = 2;
                canonical = "HURAY_SNOWBALL";
                return true;
            case "MODIFIEDGROISS":
            case "MGROISS":
            case "GROISS":
            case "ROUGHNESSMODELMGROISS":
            case "LSMTLROUGHNESSMODELMGROISS":
                code = 3;
                canonical = "MODIFIED_GROISS";
                return true;
            case "HEMISPHERICAL":
            case "ROUGHNESSMODELHEMISPHERICAL":
            case "LSMTLROUGHNESSMODELHEMISPHERICAL":
                code = 4;
                canonical = "HEMISPHERICAL";
                return true;
            case "HURAYBRACKEN":
            case "BRACKEN":
            case "ROUGHNESSMODELHURAYBRACKEN":
            case "LSMTLROUGHNESSMODELHURAYBRACKEN":
                code = 5;
                canonical = "HURAY_BRACKEN";
                return true;
            default:
                return false;
        }
    }

    // --- Dielectric type mapping (0..4 matches TDielectricType) ---

    public static string DielectricTypeName(int code) => code switch
    {
        1 => "CORE",
        2 => "PREPREG",
        3 => "SURFACE_MATERIAL",
        4 => "FILM",
        _ => "NONE",
    };

    // --- Impedance profile type mapping (0..3 matches TLsmSdkImpedanceProfileType / ImpedanceProfileType) ---

    public static string ProfileTypeName(int code) => code switch
    {
        0 => "SINGLE",
        1 => "DIFFERENTIAL",
        2 => "SINGLE_COPLANAR",
        3 => "DIFFERENTIAL_COPLANAR",
        _ => "SINGLE",
    };

    public static string ProfileTypeName(bool isDiffPair, bool isCoplanar) => (isDiffPair, isCoplanar) switch
    {
        (false, false) => "SINGLE",
        (true, false) => "DIFFERENTIAL",
        (false, true) => "SINGLE_COPLANAR",
        (true, true) => "DIFFERENTIAL_COPLANAR",
    };

    public static bool TryParseProfileType(string? value, out int code, out string canonical)
    {
        code = 0;
        canonical = "SINGLE";
        if (string.IsNullOrWhiteSpace(value))
        {
            return false;
        }

        switch (NormalizeToken(value))
        {
            case "SINGLE":
            case "SINGLEENDED":
            case "LSMTLIMPEDANCESINGLE":
                code = 0;
                canonical = "SINGLE";
                return true;
            case "DIFFERENTIAL":
            case "DIFF":
            case "DIFFPAIR":
            case "LSMTLIMPEDANCEDIFFERENTIAL":
                code = 1;
                canonical = "DIFFERENTIAL";
                return true;
            case "SINGLECOPLANAR":
            case "COPLANARSINGLE":
            case "LSMTLIMPEDANCESINGLECOPLANAR":
                code = 2;
                canonical = "SINGLE_COPLANAR";
                return true;
            case "DIFFERENTIALCOPLANAR":
            case "DIFFCOPLANAR":
            case "COPLANARDIFFERENTIAL":
            case "LSMTLIMPEDANCEDIFFERENTIALCOPLANAR":
                code = 3;
                canonical = "DIFFERENTIAL_COPLANAR";
                return true;
            default:
                return false;
        }
    }

    // --- Transmission-line calculation mode (0..3 matches TLsmSdkTLCalcMode / TLCalculationMode) ---

    public static string CalcModeName(int code) => code switch
    {
        0 => "MANUAL",
        1 => "TRACE_WIDTH",
        2 => "TRACE_CLEARANCE",
        3 => "IMPEDANCE",
        _ => "MANUAL",
    };

    public static bool TryParseCalcMode(string? value, out int code, out string canonical)
    {
        code = 0;
        canonical = "MANUAL";
        if (string.IsNullOrWhiteSpace(value))
        {
            return false;
        }

        switch (NormalizeToken(value))
        {
            case "MANUAL":
            case "LSMTLCALCMODEMANUAL":
                code = 0;
                canonical = "MANUAL";
                return true;
            case "TRACEWIDTH":
            case "WIDTH":
            case "LSMTLCALCMODETRACEWIDTH":
                code = 1;
                canonical = "TRACE_WIDTH";
                return true;
            case "TRACECLEARANCE":
            case "GAP":
            case "CLEARANCE":
            case "LSMTLCALCMODETRACECLEARANCE":
                code = 2;
                canonical = "TRACE_CLEARANCE";
                return true;
            case "IMPEDANCE":
            case "LSMTLCALCMMODEIMPEDANCE":
            case "LSMTLCALCMODEIMPEDANCE":
                code = 3;
                canonical = "IMPEDANCE";
                return true;
            default:
                return false;
        }
    }

    // --- Via span / backdrill types (0..4 matches TLsmSdkViaSpanType / ViaSpanType; 5 = BACKDRILL via IDrillSpanEditor) ---

    public static string ViaSpanTypeName(int code) => code switch
    {
        0 => "THRU",
        1 => "BLIND",
        2 => "BURIED",
        3 => "STACKED_MICROVIA",
        4 => "SKIP_MICROVIA",
        5 => "BACKDRILL",
        _ => "THRU",
    };

    public static bool TryParseViaSpanType(string? value, out int code, out string canonical)
    {
        code = 0;
        canonical = "THRU";
        if (string.IsNullOrWhiteSpace(value))
        {
            return false;
        }

        switch (NormalizeToken(value))
        {
            case "THRU":
            case "THRUVIA":
            case "THROUGH":
            case "LSMVIASPANTYPETHRUVIA":
                code = 0;
                canonical = "THRU";
                return true;
            case "BLIND":
            case "BLINDVIA":
            case "LSMVIASPANTYPEBLINDVIA":
                code = 1;
                canonical = "BLIND";
                return true;
            case "BURIED":
            case "BURIEDVIA":
            case "LSMVIASPANTYPEBURIEDVIA":
                code = 2;
                canonical = "BURIED";
                return true;
            case "STACKEDMICROVIA":
            case "MICROVIA":
            case "LSMVIASPANTYPESTACKEDMICROVIA":
                code = 3;
                canonical = "STACKED_MICROVIA";
                return true;
            case "SKIPMICROVIA":
            case "LSMVIASPANTYPESKIPMICROVIA":
                code = 4;
                canonical = "SKIP_MICROVIA";
                return true;
            case "BACKDRILL":
            case "LSMDRILLSPANTYPEBACKDRILL":
                code = 5;
                canonical = "BACKDRILL";
                return true;
            default:
                return false;
        }
    }

    // --- Symmetry options (0..3 matches TLsmSdkStackupSymmetricOptions / MakeStackupSymmetricOptions) ---

    public static bool TryParseSymmetryOption(string? value, out int code, out string canonical)
    {
        code = 0;
        canonical = "MIRROR_TOP_HALF_DOWN";
        if (string.IsNullOrWhiteSpace(value))
        {
            return false;
        }

        switch (NormalizeToken(value))
        {
            case "MIRRORTOPHALFDOWN":
                code = 0;
                canonical = "MIRROR_TOP_HALF_DOWN";
                return true;
            case "MIRRORBOTTOMHALFUP":
                code = 1;
                canonical = "MIRROR_BOTTOM_HALF_UP";
                return true;
            case "MIRRORALLDOWN":
                code = 2;
                canonical = "MIRROR_ALL_DOWN";
                return true;
            case "MIRRORALLUP":
                code = 3;
                canonical = "MIRROR_ALL_UP";
                return true;
            default:
                return false;
        }
    }

    // --- Copper orientation (0=ABOVE, 1=BELOW) ---

    public static string CopperOrientationName(int code) => code == 1 ? "BELOW" : "ABOVE";

    public static bool TryParseCopperOrientation(string? value, out int code, out string canonical)
    {
        code = 0;
        canonical = "ABOVE";
        if (string.IsNullOrWhiteSpace(value))
        {
            return false;
        }

        switch (NormalizeToken(value))
        {
            case "ABOVE":
            case "LSMCOPPERORIENTATIONABOVE":
                code = 0;
                canonical = "ABOVE";
                return true;
            case "BELOW":
            case "LSMCOPPERORIENTATIONBELOW":
                code = 1;
                canonical = "BELOW";
                return true;
            default:
                return false;
        }
    }

    // --- Unit & physics conversions ---

    public static double ToMillimeters(double value, LengthUnit unit) => unit switch
    {
        LengthUnit.Mm => value,
        LengthUnit.Nm => value / NmPerMm,
        _ => value * MmPerMil,
    };

    public static double FromMillimeters(double mm, LengthUnit unit) => unit switch
    {
        LengthUnit.Mm => mm,
        LengthUnit.Nm => mm * NmPerMm,
        _ => mm / MmPerMil,
    };

    /// <summary>
    /// Converts IPC etch factor for Simbeor's <c>TLSignalTrace.EtchFactor</c>:
    /// omitted or 0 means rectangular vertical trace walls (<see cref="double.PositiveInfinity"/>).
    /// </summary>
    public static double NormalizeEtchFactorForSimbeor(double? etchFactor)
    {
        if (!etchFactor.HasValue || etchFactor.Value == 0.0)
        {
            return double.PositiveInfinity;
        }

        if (double.IsNaN(etchFactor.Value) || double.IsInfinity(etchFactor.Value) || etchFactor.Value < 0.0)
        {
            throw new ArgumentOutOfRangeException(nameof(etchFactor), "etch_factor must be a finite non-negative number (0 or omitted for rectangular walls).");
        }

        return etchFactor.Value;
    }

    /// <summary>
    /// Converts a Simbeor/TLSignalTrace etch factor back to the API representation (0 for rectangular/infinity).
    /// </summary>
    public static double FormatEtchFactorFromSimbeor(double etchFactor)
    {
        if (double.IsNaN(etchFactor) || double.IsInfinity(etchFactor) || etchFactor <= 0.0)
        {
            return 0.0;
        }

        return Math.Round(etchFactor, 6);
    }

    /// <summary>
    /// Computes propagation velocity in m/s from propagation delay in ns/m.
    /// </summary>
    public static double? PropagationSpeedFromDelayNsPerM(double? delayNsPerM)
    {
        if (!delayNsPerM.HasValue || delayNsPerM.Value <= 0.0 || double.IsNaN(delayNsPerM.Value) || double.IsInfinity(delayNsPerM.Value))
        {
            return null;
        }

        return 1e9 / delayNsPerM.Value;
    }

    /// <summary>
    /// Computes signed impedance error percentage: (calculated - target) / target * 100.
    /// </summary>
    public static double? ImpedanceErrorPercent(double calculatedOhm, double? targetOhm)
    {
        if (!targetOhm.HasValue || targetOhm.Value <= 0.0 || double.IsNaN(calculatedOhm) || double.IsInfinity(calculatedOhm))
        {
            return null;
        }

        return ((calculatedOhm - targetOhm.Value) / targetOhm.Value) * 100.0;
    }

    /// <summary>
    /// Produces a descriptive transmission-line topology name for Simbeor evaluation output.
    /// </summary>
    public static string ClassifyTopology(bool hasTopRef, bool hasBottomRef, bool isDiffPair, bool isCoplanar, bool isCoated)
    {
        string baseKind = (hasTopRef, hasBottomRef) switch
        {
            (true, true) => "Stripline",
            (true, false) or (false, true) => isCoated ? "Coated Microstrip" : "Microstrip",
            _ => "Unreferenced Trace",
        };

        string coupling = isDiffPair ? "Edge-Coupled Differential" : "Single-Ended";
        string coplanar = isCoplanar ? " Coplanar" : string.Empty;
        return string.Create(CultureInfo.InvariantCulture, $"{coupling}{coplanar} {baseKind}");
    }

    /// <summary>
    /// Validates core <c>evaluate_impedance</c> solve-mode and geometry constraints before invoking Altium/Simbeor.
    /// Returns a list of human-readable validation problems (empty when valid).
    /// </summary>
    public static List<string> ValidateEvaluateImpedanceInputs(
        string mode,
        bool hasDocumentPath,
        bool hasCustomStackup,
        bool isDiffPair,
        bool isCoplanar,
        double? traceWidth,
        double? diffPairGap,
        double? clearanceToPlane,
        double? targetOhm,
        double? etchFactor,
        double? frequencyGHz,
        double? maskBetween,
        double? maskOnTop)
    {
        var problems = new List<string>();

        if (hasDocumentPath == hasCustomStackup)
        {
            problems.Add("Specify exactly one of 'document_path' or 'custom_stackup'.");
        }

        if (mode is not ("forward" or "reverse_width" or "reverse_gap"))
        {
            problems.Add("mode must be 'forward', 'reverse_width', or 'reverse_gap'.");
        }

        if (etchFactor.HasValue && (double.IsNaN(etchFactor.Value) || double.IsInfinity(etchFactor.Value) || etchFactor.Value < 0.0))
        {
            problems.Add("etch_factor must be a finite non-negative number (0 or omitted for rectangular).");
        }

        if (frequencyGHz.HasValue && (double.IsNaN(frequencyGHz.Value) || double.IsInfinity(frequencyGHz.Value) || frequencyGHz.Value <= 0.0))
        {
            problems.Add("frequency_ghz must be > 0.");
        }

        if (maskBetween.HasValue && (double.IsNaN(maskBetween.Value) || double.IsInfinity(maskBetween.Value) || maskBetween.Value < 0.0))
        {
            problems.Add("solder_mask_thickness_between_traces must be >= 0.");
        }

        if (maskOnTop.HasValue && (double.IsNaN(maskOnTop.Value) || double.IsInfinity(maskOnTop.Value) || maskOnTop.Value < 0.0))
        {
            problems.Add("solder_mask_thickness_on_top_of_traces must be >= 0.");
        }

        if (isCoplanar && (!clearanceToPlane.HasValue || !IsFinite(clearanceToPlane.Value) || clearanceToPlane.Value <= 0.0))
        {
            problems.Add("clearance_to_plane must be > 0 when is_coplanar is true.");
        }

        if (mode == "forward")
        {
            if (!traceWidth.HasValue || !IsFinite(traceWidth.Value) || traceWidth.Value <= 0.0)
            {
                problems.Add("trace_width must be > 0 for forward evaluation.");
            }

            if (isDiffPair && (!diffPairGap.HasValue || !IsFinite(diffPairGap.Value) || diffPairGap.Value <= 0.0))
            {
                problems.Add("diff_pair_gap must be > 0 for differential forward evaluation.");
            }
        }
        else if (mode == "reverse_width")
        {
            if (!targetOhm.HasValue || !IsFinite(targetOhm.Value) || targetOhm.Value <= 0.0)
            {
                problems.Add("target_ohm must be > 0 for reverse_width synthesis.");
            }

            if (isDiffPair && (!diffPairGap.HasValue || !IsFinite(diffPairGap.Value) || diffPairGap.Value <= 0.0))
            {
                problems.Add("diff_pair_gap must be > 0 for differential reverse_width synthesis.");
            }
        }
        else if (mode == "reverse_gap")
        {
            if (!isDiffPair)
            {
                problems.Add("reverse_gap mode requires is_diff_pair: true.");
            }

            if (!targetOhm.HasValue || !IsFinite(targetOhm.Value) || targetOhm.Value <= 0.0)
            {
                problems.Add("target_ohm must be > 0 for reverse_gap synthesis.");
            }

            if (!traceWidth.HasValue || !IsFinite(traceWidth.Value) || traceWidth.Value <= 0.0)
            {
                problems.Add("trace_width must be > 0 for reverse_gap synthesis.");
            }
        }

        return problems;
    }

    public static bool IsFinite(double v) => !double.IsNaN(v) && !double.IsInfinity(v);

    /// <summary>
    /// Pre-validates a stackup file before passing it to Altium's <c>LoadFromFile</c>
    /// so missing or non-XML/binary files fail fast without triggering Altium modal dialogs.
    /// </summary>
    public static bool TryValidateStackupFileHeader(string path, out string? error)
    {
        error = null;
        if (!File.Exists(path))
        {
            error = "Stackup file does not exist: " + path;
            return false;
        }

        try
        {
            var info = new FileInfo(path);
            if (info.Length == 0)
            {
                error = "Stackup file is empty: " + path;
                return false;
            }

            byte[] head = new byte[(int)Math.Min(info.Length, 512)];
            using (FileStream fs = File.OpenRead(path))
            {
                int read = fs.Read(head, 0, head.Length);
                if (read <= 0)
                {
                    error = "Could not read stackup file: " + path;
                    return false;
                }

                // Reject OLE2 compound binary files (D0 CF 11 E0) or ZIP/PK archives that are not XML stackups.
                if (read >= 4 && head[0] == 0xD0 && head[1] == 0xCF && head[2] == 0x11 && head[3] == 0xE0)
                {
                    error = "File appears to be a binary OLE document rather than an Altium .stackup XML file.";
                    return false;
                }

                int offset = 0;
                // Skip UTF-8 BOM if present.
                if (read >= 3 && head[0] == 0xEF && head[1] == 0xBB && head[2] == 0xBF)
                {
                    offset = 3;
                }

                while (offset < read && (head[offset] == ' ' || head[offset] == '\t' || head[offset] == '\r' || head[offset] == '\n'))
                {
                    offset++;
                }

                if (offset >= read)
                {
                    error = "Stackup file contains only whitespace.";
                    return false;
                }

                // Accept XML (.xml / xml_ext) starting with '<' OR Altium's native pipe-delimited .stackup ('|STACKUPVERSION=...').
                byte first = head[offset];
                if (first == '<')
                {
                    return true;
                }

                if (first == '|')
                {
                    string prefix = System.Text.Encoding.ASCII.GetString(head, offset, Math.Min(read - offset, 64));
                    if (prefix.IndexOf('=') > 1)
                    {
                        return true;
                    }
                }

                error = "Stackup file must start with XML ('<') or Altium pipe-delimited ('|KEY=VALUE|') stackup content.";
                return false;
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            error = "Could not read stackup file: " + ex.Message;
            return false;
        }
    }

    /// <summary>
    /// Atomically writes bytes to <paramref name="destinationPath"/> via a sibling temporary file.
    /// </summary>
    public static void WriteFileAtomically(string destinationPath, byte[] bytes)
    {
        string? dir = Path.GetDirectoryName(destinationPath);
        if (!string.IsNullOrEmpty(dir))
        {
            Directory.CreateDirectory(dir);
        }

        string tempPath = destinationPath + ".tmp." + Guid.NewGuid().ToString("N");
        try
        {
            File.WriteAllBytes(tempPath, bytes);
#if NET6_0_OR_GREATER
            File.Move(tempPath, destinationPath, overwrite: true);
#else
            if (File.Exists(destinationPath))
            {
                File.Delete(destinationPath);
            }

            File.Move(tempPath, destinationPath);
#endif
        }
        finally
        {
            if (File.Exists(tempPath))
            {
                try { File.Delete(tempPath); } catch { }
            }
        }
    }

    private static string NormalizeToken(string value)
    {
        Span<char> buffer = stackalloc char[Math.Min(value.Length, 128)];
        int len = 0;
        foreach (char c in value)
        {
            if (len >= buffer.Length)
            {
                break;
            }

            if (char.IsLetterOrDigit(c))
            {
                buffer[len++] = char.ToUpperInvariant(c);
            }
        }

        return new string(buffer.Slice(0, len));
    }
}
