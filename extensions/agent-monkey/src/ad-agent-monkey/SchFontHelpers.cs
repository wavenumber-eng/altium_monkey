#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Rt_Schematic;
using SCHInterfaces;

namespace AgentMonkey.Altium;

/// <summary>
/// Schematic font resolution (<see cref="ISch_FontManager"/>), pin name/designator
/// custom font/color helpers, and alternate pin function (<c>defined_functions</c> /
/// <c>selected_functions</c>) helpers shared by <see cref="SheetObjects"/>,
/// <see cref="SheetEdit"/>, <see cref="SchLibObjects"/>, and <see cref="SchLibEdit"/>.
/// </summary>
internal static class SchFontHelpers
{
    internal sealed record FontSpec(
        string Name,
        int Size,
        int Rotation,
        bool Underline,
        bool Italic,
        bool Bold,
        bool StrikeOut);

    internal static readonly string[] FontFields =
        { "font_name", "font_size", "font_bold", "font_italic", "font_underline" };

    internal static readonly string[] PinPresentationFields =
    {
        "name_font_name", "name_font_size", "name_font_bold", "name_font_italic", "name_color",
        "designator_font_name", "designator_font_size", "designator_font_bold", "designator_font_italic", "designator_color",
        "defined_functions", "selected_functions",
    };

    internal static readonly string[] ComponentFontFields =
    {
        "designator_font_name", "designator_font_size", "designator_font_bold",
        "comment_font_name", "comment_font_size", "comment_font_bold",
    };

    internal static bool IsFontField(string field, string prefix = "font_") =>
        field == prefix + "name" || field == prefix + "size" ||
        field == prefix + "bold" || field == prefix + "italic" || field == prefix + "underline";

    internal static FontSpec ReadFontSpec(int fontId)
    {
        try
        {
            ISch_FontManager? fm = LiveDesign.SchServer?.GetState_FontManager();
            if (fm != null)
            {
                int size = 10;
                int rot = 0;
                bool underline = false;
                bool italic = false;
                bool bold = false;
                bool strikeOut = false;
                string name = "Times New Roman";
                fm.GetFontSpec(fontId, ref size, ref rot, ref underline, ref italic, ref bold, ref strikeOut, ref name);
                return new FontSpec(string.IsNullOrWhiteSpace(name) ? "Times New Roman" : name, size > 0 ? size : 10, rot, underline, italic, bold, strikeOut);
            }
        }
        catch
        {
            // Fallback to safe defaults if FontManager cannot inspect an ID.
        }

        return new FontSpec("Times New Roman", 10, 0, false, false, false, false);
    }

    internal static int ResolveFontId(FontSpec spec)
    {
        ISch_FontManager fm = LiveDesign.SchServer?.GetState_FontManager()
            ?? throw new OperationException(503, "altium_not_ready", "Schematic FontManager is unavailable.");
        return fm.GetFontID(
            Math.Max(1, spec.Size),
            spec.Rotation,
            spec.Underline,
            spec.Italic,
            spec.Bold,
            spec.StrikeOut,
            string.IsNullOrWhiteSpace(spec.Name) ? "Times New Roman" : spec.Name);
    }

    internal static void WriteFontFields(Utf8JsonWriter json, int fontId, string prefix = "font_", bool includeUnderline = true)
    {
        FontSpec spec = ReadFontSpec(fontId);
        json.WriteString(prefix + "name", spec.Name);
        json.WriteNumber(prefix + "size", spec.Size);
        json.WriteBoolean(prefix + "bold", spec.Bold);
        json.WriteBoolean(prefix + "italic", spec.Italic);
        if (includeUnderline)
        {
            json.WriteBoolean(prefix + "underline", spec.Underline);
        }
    }

    internal static void WriteCompactFontFields(Utf8JsonWriter json, int fontId, string prefix)
    {
        FontSpec spec = ReadFontSpec(fontId);
        json.WriteString(prefix + "name", spec.Name);
        json.WriteNumber(prefix + "size", spec.Size);
        json.WriteBoolean(prefix + "bold", spec.Bold);
    }

    internal static string CurrentFontToken(int fontId, string field, string prefix = "font_")
    {
        FontSpec spec = ReadFontSpec(fontId);
        if (field == prefix + "name") return spec.Name;
        if (field == prefix + "size") return spec.Size.ToString(CultureInfo.InvariantCulture);
        if (field == prefix + "bold") return spec.Bold ? "true" : "false";
        if (field == prefix + "italic") return spec.Italic ? "true" : "false";
        if (field == prefix + "underline") return spec.Underline ? "true" : "false";
        return string.Empty;
    }

    internal static (Action Apply, Action Revert) BuildFontMutation(
        object target,
        Func<int> getFontId,
        Action<int> setFontId,
        string field,
        JsonElement value,
        string prefix = "font_")
    {
        int oldId = getFontId();
        bool? oldUseDoc = TryGetUseDocumentFont(target);
        FontSpec cur = ReadFontSpec(oldId);
        FontSpec next = cur;
        if (field == prefix + "name") next = cur with { Name = value.GetString() ?? cur.Name };
        else if (field == prefix + "size") next = cur with { Size = Math.Max(1, value.GetInt32()) };
        else if (field == prefix + "bold") next = cur with { Bold = value.GetBoolean() };
        else if (field == prefix + "italic") next = cur with { Italic = value.GetBoolean() };
        else if (field == prefix + "underline") next = cur with { Underline = value.GetBoolean() };

        int newId = ResolveFontId(next);
        return (
            () =>
            {
                if (oldUseDoc.HasValue) TrySetUseDocumentFont(target, false);
                setFontId(newId);
            },
            () =>
            {
                setFontId(oldId);
                if (oldUseDoc.HasValue) TrySetUseDocumentFont(target, oldUseDoc.Value);
            });
    }

    private static bool? TryGetUseDocumentFont(object target)
        => AltiumSdkCompat.TryGetUseDocumentFont(target);

    private static void TrySetUseDocumentFont(object target, bool value)
        => AltiumSdkCompat.TrySetUseDocumentFont(target, value);

    internal static List<string> ReadDefinedFunctions(ISch_Pin pin)
    {
        var list = new List<string>();
        try
        {
            if (pin is ISchPin pin2)
            {
                int count = pin2.GetDefinedFunctionsCount();
                for (int i = 0; i < count; i++)
                {
                    string fn = pin2.GetDefinedFunction(i) ?? string.Empty;
                    if (fn.Length > 0) list.Add(fn);
                }
            }
        }
        catch { }

        return list;
    }

    internal static List<string> ReadSelectedFunctions(ISch_Pin pin)
    {
        var list = new List<string>();
        try
        {
            if (pin is ISchPin pin2)
            {
                int count = pin2.GetSelectedFunctionsCount();
                for (int i = 0; i < count; i++)
                {
                    string fn = pin2.GetSelectedFunction(i) ?? string.Empty;
                    if (fn.Length > 0) list.Add(fn);
                }
            }
        }
        catch { }

        return list;
    }

    internal static void WritePinPresentationAndFunctions(Utf8JsonWriter json, ISch_Pin pin)
    {
        try
        {
            int nameFontId = pin.GetState_Name_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Name_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            WriteFontFields(json, nameFontId, "name_font_", includeUnderline: false);
            uint nameCol = pin.GetState_Name_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Name_CustomColor()
                : pin.GetState_Color();
            json.WriteString("name_color", AltiumNames.ColorHexFromAltium(nameCol));

            int desFontId = pin.GetState_Designator_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Designator_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            WriteFontFields(json, desFontId, "designator_font_", includeUnderline: false);
            uint desCol = pin.GetState_Designator_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Designator_CustomColor()
                : pin.GetState_Color();
            json.WriteString("designator_color", AltiumNames.ColorHexFromAltium(desCol));
        }
        catch { }

        List<string> defFns = ReadDefinedFunctions(pin);
        if (defFns.Count > 0)
        {
            json.WriteStartArray("defined_functions");
            foreach (string fn in defFns) json.WriteStringValue(fn);
            json.WriteEndArray();
        }

        List<string> selFns = ReadSelectedFunctions(pin);
        if (selFns.Count > 0)
        {
            json.WriteStartArray("selected_functions");
            foreach (string fn in selFns) json.WriteStringValue(fn);
            json.WriteEndArray();
        }
    }

    internal static string CurrentPinPresentationToken(ISch_Pin pin, string field)
    {
        if (field.StartsWith("name_font_", StringComparison.Ordinal))
        {
            int id = pin.GetState_Name_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Name_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            return CurrentFontToken(id, field, "name_font_");
        }

        if (field == "name_color")
        {
            uint col = pin.GetState_Name_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Name_CustomColor()
                : pin.GetState_Color();
            return AltiumNames.ColorHexFromAltium(col);
        }

        if (field.StartsWith("designator_font_", StringComparison.Ordinal))
        {
            int id = pin.GetState_Designator_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Designator_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            return CurrentFontToken(id, field, "designator_font_");
        }

        if (field == "designator_color")
        {
            uint col = pin.GetState_Designator_FontMode() == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Designator_CustomColor()
                : pin.GetState_Color();
            return AltiumNames.ColorHexFromAltium(col);
        }

        if (field == "defined_functions")
        {
            return JsonSerializer.Serialize(ReadDefinedFunctions(pin));
        }

        if (field == "selected_functions")
        {
            return JsonSerializer.Serialize(ReadSelectedFunctions(pin));
        }

        return string.Empty;
    }

    internal static bool TryBuildPinPresentationMutation(ISch_Pin pin, JsonProperty field, out Action apply, out Action revert)
    {
        if (field.Name.StartsWith("name_font_", StringComparison.Ordinal))
        {
            TPinItemMode oldMode = pin.GetState_Name_FontMode();
            int oldId = oldMode == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Name_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            uint oldCol = oldMode == TPinItemMode.ePinItemMode_Custom ? pin.GetState_Name_CustomColor() : pin.GetState_Color();
            (Action setFont, Action _) = BuildFontMutation(pin, () => oldId, pin.SetState_Name_CustomFontID, field.Name, field.Value, "name_font_");
            apply = () =>
            {
                if (pin.GetState_Name_FontMode() != TPinItemMode.ePinItemMode_Custom)
                {
                    pin.SetState_Name_FontMode(TPinItemMode.ePinItemMode_Custom);
                    pin.SetState_Name_CustomColor(oldCol);
                }

                setFont();
            };
            revert = () =>
            {
                pin.SetState_Name_CustomFontID(oldId);
                pin.SetState_Name_FontMode(oldMode);
            };
            return true;
        }

        if (field.Name == "name_color")
        {
            TPinItemMode oldMode = pin.GetState_Name_FontMode();
            uint oldCol = pin.GetState_Name_CustomColor();
            int curFont = oldMode == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Name_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint newCol);
            apply = () =>
            {
                if (pin.GetState_Name_FontMode() != TPinItemMode.ePinItemMode_Custom)
                {
                    pin.SetState_Name_FontMode(TPinItemMode.ePinItemMode_Custom);
                    pin.SetState_Name_CustomFontID(curFont);
                }

                pin.SetState_Name_CustomColor(newCol);
            };
            revert = () =>
            {
                pin.SetState_Name_CustomColor(oldCol);
                pin.SetState_Name_FontMode(oldMode);
            };
            return true;
        }

        if (field.Name.StartsWith("designator_font_", StringComparison.Ordinal))
        {
            TPinItemMode oldMode = pin.GetState_Designator_FontMode();
            int oldId = oldMode == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Designator_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            uint oldCol = oldMode == TPinItemMode.ePinItemMode_Custom ? pin.GetState_Designator_CustomColor() : pin.GetState_Color();
            (Action setFont, Action _) = BuildFontMutation(pin, () => oldId, pin.SetState_Designator_CustomFontID, field.Name, field.Value, "designator_font_");
            apply = () =>
            {
                if (pin.GetState_Designator_FontMode() != TPinItemMode.ePinItemMode_Custom)
                {
                    pin.SetState_Designator_FontMode(TPinItemMode.ePinItemMode_Custom);
                    pin.SetState_Designator_CustomColor(oldCol);
                }

                setFont();
            };
            revert = () =>
            {
                pin.SetState_Designator_CustomFontID(oldId);
                pin.SetState_Designator_FontMode(oldMode);
            };
            return true;
        }

        if (field.Name == "designator_color")
        {
            TPinItemMode oldMode = pin.GetState_Designator_FontMode();
            uint oldCol = pin.GetState_Designator_CustomColor();
            int curFont = oldMode == TPinItemMode.ePinItemMode_Custom
                ? pin.GetState_Designator_CustomFontID()
                : LiveDesign.SchServer.GetState_FontManager().GetState_DefaultHorizontalSysFontId();
            AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint newCol);
            apply = () =>
            {
                if (pin.GetState_Designator_FontMode() != TPinItemMode.ePinItemMode_Custom)
                {
                    pin.SetState_Designator_FontMode(TPinItemMode.ePinItemMode_Custom);
                    pin.SetState_Designator_CustomFontID(curFont);
                }

                pin.SetState_Designator_CustomColor(newCol);
            };
            revert = () =>
            {
                pin.SetState_Designator_CustomColor(oldCol);
                pin.SetState_Designator_FontMode(oldMode);
            };
            return true;
        }

        if (field.Name == "defined_functions")
        {
            if (pin is not ISchPin pin2)
            {
                throw new OperationException(501, "unsupported_in_host", "Defined pin functions are not supported by this Altium host.");
            }

            List<string> oldList = ReadDefinedFunctions(pin);
            List<string> newList = ReadStringArray(field.Value);
            apply = () =>
            {
                pin2.ClearDefinedFunctions();
                foreach (string fn in newList) pin2.AddDefinedFunction(fn);
            };
            revert = () =>
            {
                pin2.ClearDefinedFunctions();
                foreach (string fn in oldList) pin2.AddDefinedFunction(fn);
            };
            return true;
        }

        if (field.Name == "selected_functions")
        {
            if (pin is not ISchPin pin2)
            {
                throw new OperationException(501, "unsupported_in_host", "Selected pin functions are not supported by this Altium host.");
            }

            List<string> oldList = ReadSelectedFunctions(pin);
            List<string> newList = ReadStringArray(field.Value);
            apply = () =>
            {
                pin2.ClearSelectedFunctions();
                foreach (string fn in newList) pin2.AddSelectedFunction(fn);
            };
            revert = () =>
            {
                pin2.ClearSelectedFunctions();
                foreach (string fn in oldList) pin2.AddSelectedFunction(fn);
            };
            return true;
        }

        apply = static () => { };
        revert = static () => { };
        return false;
    }

    internal static List<string> ReadStringArray(JsonElement arrayEl)
    {
        var list = new List<string>();
        if (arrayEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in arrayEl.EnumerateArray())
            {
                if (item.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(item.GetString()))
                {
                    list.Add(item.GetString()!.Trim());
                }
            }
        }

        return list;
    }
}
