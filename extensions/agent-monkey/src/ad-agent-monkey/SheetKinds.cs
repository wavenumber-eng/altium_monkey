#nullable enable

using System;
using System.Collections.Generic;
using System.Text;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>The object tools' kind names for schematic objects.</summary>
internal static class SheetKinds
{
    private static readonly Dictionary<string, string> KindNames = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["eSchComponent"] = "component",
        ["ePowerObject"] = "power_port",
        ["eLabel"] = "text",
        ["eCrossSheetConnector"] = "off_sheet_connector",
        ["eRoundRectangle"] = "rounded_rectangle",
        ["eImplementation"] = "footprint_link",
    };

    /// <summary>The contract's kind name for an Altium object id, for example eNetLabel becomes net_label.</summary>
    internal static string KindOf(string objectIdName)
    {
        if (KindNames.TryGetValue(objectIdName, out string? known))
        {
            return known;
        }

        string name = objectIdName.StartsWith("e", StringComparison.Ordinal) && objectIdName.Length > 1 ? objectIdName.Substring(1) : objectIdName;
        var snake = new StringBuilder(name.Length + 8);
        for (int index = 0; index < name.Length; index++)
        {
            char character = name[index];
            if (char.IsUpper(character) && index > 0 && !char.IsUpper(name[index - 1]))
            {
                snake.Append('_');
            }

            snake.Append(char.ToLowerInvariant(character));
        }

        return snake.ToString();
    }

    internal static string KindOf(ISch_BasicContainer item) => KindOf(item.GetState_ObjectId().ToString());

    /// <summary>True when either end of the polyline is an arrowhead.</summary>
    internal static bool IsArrow(ISch_Polyline polyline) =>
        IsArrowShape(polyline.GetState_EndLineShape()) || IsArrowShape(polyline.GetState_StartLineShape());

    private static bool IsArrowShape(TLineShape shape) => shape == TLineShape.eLineShapeArrow || shape == TLineShape.eLineShapeSolidArrow;
}
