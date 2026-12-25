#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.Operations;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// get_netlist: the compiled design's components and nets in a compact form
/// for agents. It compiles as review_live_design does. Components are keyed by
/// their physical designator (channel suffix, no part letter), and pins by the
/// physical designator of the part they belong to, so a multi-part component's
/// pins all carry the component's designator.
/// </summary>
internal static class NetlistOperation
{
    internal static void Write(JsonElement input, Utf8JsonWriter writer)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        IProject project = LiveDesign.RequireOpenProject(projectPath);
        string fullProjectPath = project.DM_ProjectFullPath() ?? projectPath;
        if (fullProjectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(
                "get_netlist targets single-board .PrjPcb projects; compiling a .PrjMbd directly can trigger .MbaDoc 3D rebuilds. " +
                "Use get_multiboard_system for live .MbsDoc system connectivity, or run headless `x3 compile \"" + fullProjectPath +
                "\"` and `x3 inspect system-nets \"" + fullProjectPath + "\" --json` for the full multi-board system netlist.");
        }
        IReadOnlyList<string> parameterNames = Names(input, "parameters");
        HashSet<string>? netFilter = Filter(input, "nets");
        HashSet<string>? designatorFilter = Filter(input, "designators");
        bool pinNames = input.TryGetProperty("pin_names", out JsonElement flag) && flag.GetBoolean();

        var warnings = new ReadWarnings();
        bool compiled = LiveCompile.Run(project, ReviewOperation.CompileStrategy, warnings);
        IDocument? flattened = warnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");
        List<ComponentRow> components = flattened == null ? new List<ComponentRow>() : ReadComponents(flattened, warnings);
        List<NetRow> nets = flattened == null ? new List<NetRow>() : ReadNets(flattened, warnings);

        List<NetRow> keptNets = nets
            .Where(net => netFilter == null || netFilter.Contains(net.Name))
            .Where(net => designatorFilter == null || net.Pins.Any(pin => designatorFilter.Contains(pin.Designator)))
            .ToList();
        List<ComponentRow> keptComponents;
        if (netFilter == null && designatorFilter == null)
        {
            keptComponents = components;
        }
        else
        {
            var onKeptNets = new HashSet<string>(keptNets.SelectMany(net => net.Pins).Select(pin => pin.Designator), StringComparer.OrdinalIgnoreCase);
            keptComponents = components
                .Where(component => onKeptNets.Contains(component.Designator) || designatorFilter?.Contains(component.Designator) == true)
                .ToList();
        }

        WarnUnmatched(warnings, netFilter, nets.Select(net => net.Name), "net");
        WarnUnmatched(warnings, designatorFilter, components.Select(component => component.Designator), "component");

        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.netlist");
        writer.WriteString("version", "a0");
        writer.WriteString("source", "live");
        writer.WriteString("project_path", project.DM_ProjectFullPath());
        writer.WriteBoolean("compiled", compiled);

        writer.WriteStartObject("summary");
        writer.WriteNumber("component_count", components.Count);
        writer.WriteNumber("net_count", nets.Count);
        writer.WriteNumber("pin_count", nets.Sum(net => net.Pins.Count));
        writer.WriteStartArray("parameter_names");
        foreach (string name in components
            .SelectMany(component => component.Parameters.Keys)
            .GroupBy(name => name, StringComparer.OrdinalIgnoreCase)
            .Select(group => group.First())
            .OrderBy(name => name, StringComparer.OrdinalIgnoreCase))
        {
            writer.WriteStringValue(name);
        }

        writer.WriteEndArray();
        writer.WriteEndObject();

        writer.WriteStartArray("components");
        foreach (ComponentRow component in keptComponents)
        {
            writer.WriteStartObject();
            writer.WriteString("designator", component.Designator);
            writer.WriteString("comment", component.Comment);
            writer.WriteString("description", component.Description);
            writer.WriteString("library_reference", component.LibraryReference);
            writer.WriteString("footprint", component.Footprint);
            writer.WriteString("sheet", component.Sheet);
            if (parameterNames.Count > 0)
            {
                writer.WriteStartObject("parameters");
                foreach (string requested in parameterNames)
                {
                    if (component.Parameters.TryGetValue(requested, out (string Name, string Value) parameter))
                    {
                        writer.WriteString(parameter.Name, parameter.Value);
                    }
                }

                writer.WriteEndObject();
            }

            writer.WriteEndObject();
        }

        writer.WriteEndArray();

        writer.WriteStartArray("nets");
        foreach (NetRow net in keptNets)
        {
            writer.WriteStartObject();
            writer.WriteString("name", net.Name);
            writer.WriteStartArray("pins");
            foreach (PinRow pin in net.Pins)
            {
                string reference = pin.Designator + "." + pin.Number;
                writer.WriteStringValue(pinNames && pin.Name.Length > 0 ? reference + " " + pin.Name : reference);
            }

            writer.WriteEndArray();
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteStartArray("warnings");
        foreach (string warning in warnings.Items)
        {
            writer.WriteStringValue(warning);
        }

        writer.WriteEndArray();
        writer.WriteEndObject();
    }

    private static List<ComponentRow> ReadComponents(IDocument flattened, ReadWarnings warnings)
    {
        var rows = new List<ComponentRow>();
        int count = warnings.Try(() => flattened.DM_ComponentCount(), 0, "component count");
        for (int index = 0; index < count; index++)
        {
            int captured = index;
            IComponent? component = warnings.Try(() => flattened.DM_Components(captured), null, "component " + captured);
            if (component == null)
            {
                warnings.Add("component " + captured + " unavailable");
                continue;
            }

            string where = "component " + captured;
            var parameters = new Dictionary<string, (string Name, string Value)>(StringComparer.OrdinalIgnoreCase);
            int parameterCount = warnings.Try(() => component.DM_ParameterCount(), 0, where + " parameter count");
            for (int p = 0; p < parameterCount; p++)
            {
                int capturedParameter = p;
                IParameter? parameter = warnings.Try(() => component.DM_Parameters(capturedParameter), null, where + " parameter " + p);
                string name = parameter == null ? string.Empty : warnings.Try(() => parameter.DM_Name(), string.Empty, where + " parameter name") ?? string.Empty;
                if (name.Length > 0 && !parameters.ContainsKey(name))
                {
                    parameters[name] = (name, warnings.Try(() => parameter!.DM_Value(), string.Empty, where + " parameter " + name) ?? string.Empty);
                }
            }

            string comment = warnings.Try(() => component.DM_Comment(), string.Empty, where + " comment") ?? string.Empty;
            rows.Add(new ComponentRow(
                warnings.Try(() => component.DM_PhysicalDesignator(), string.Empty, where + " designator") ?? string.Empty,
                ShownComment(comment, parameters),
                warnings.Try(() => component.DM_Description(), string.Empty, where + " description") ?? string.Empty,
                warnings.Try(() => component.DM_LibraryReference(), string.Empty, where + " library reference") ?? string.Empty,
                warnings.Try(() => component.DM_Footprint(), string.Empty, where + " footprint") ?? string.Empty,
                warnings.Try(() => component.DM_OwnerDocumentName(), string.Empty, where + " sheet") ?? string.Empty,
                parameters));
        }

        return rows;
    }

    private static List<NetRow> ReadNets(IDocument flattened, ReadWarnings warnings)
    {
        var rows = new List<NetRow>();
        int count = warnings.Try(() => flattened.DM_NetCount(), 0, "net count");
        for (int index = 0; index < count; index++)
        {
            int captured = index;
            INet? net = warnings.Try(() => flattened.DM_Nets(captured), null, "net " + captured);
            if (net == null)
            {
                warnings.Add("net " + captured + " unavailable");
                continue;
            }

            string name = warnings.Try(() => net.DM_NetName(), string.Empty, "net " + captured + " name") ?? string.Empty;
            var pins = new List<PinRow>();
            int pinCount = warnings.Try(() => net.DM_PinCount(), 0, "net " + name + " pin count");
            for (int p = 0; p < pinCount; p++)
            {
                int capturedPin = p;
                INetItem? pin = warnings.Try(() => net.DM_Pins(capturedPin), null, "net " + name + " pin " + p);
                if (pin == null)
                {
                    warnings.Add("net " + name + " pin " + p + " unavailable");
                    continue;
                }

                pins.Add(new PinRow(
                    warnings.Try(() => pin.DM_PhysicalPartDesignator(), string.Empty, "net " + name + " pin designator") ?? string.Empty,
                    warnings.Try(() => pin.DM_PinNumber(), string.Empty, "net " + name + " pin number") ?? string.Empty,
                    warnings.Try(() => pin.DM_PinName(), string.Empty, "net " + name + " pin name") ?? string.Empty));
            }

            rows.Add(new NetRow(name, pins));
        }

        return rows;
    }

    /// <summary>A comment of the form "=Name" shows that parameter's value, as Altium displays it.</summary>
    internal static string ShownComment(string comment, IReadOnlyDictionary<string, (string Name, string Value)> parameters) =>
        comment.Length > 1 && comment[0] == '=' && parameters.TryGetValue(comment.Substring(1).Trim(), out (string Name, string Value) parameter)
            ? parameter.Value
            : comment;

    private static IReadOnlyList<string> Names(JsonElement input, string property) =>
        input.TryGetProperty(property, out JsonElement names)
            ? names.EnumerateArray().Select(name => name.GetString()!).Distinct(StringComparer.OrdinalIgnoreCase).ToList()
            : Array.Empty<string>();

    private static HashSet<string>? Filter(JsonElement input, string property) =>
        input.TryGetProperty(property, out _) ? new HashSet<string>(Names(input, property), StringComparer.OrdinalIgnoreCase) : null;

    private static void WarnUnmatched(ReadWarnings warnings, HashSet<string>? filter, IEnumerable<string> present, string what)
    {
        if (filter == null)
        {
            return;
        }

        var found = new HashSet<string>(present, StringComparer.OrdinalIgnoreCase);
        foreach (string name in filter.Where(name => !found.Contains(name)))
        {
            warnings.Add("no " + what + " named " + name);
        }
    }

    private sealed record ComponentRow(
        string Designator,
        string Comment,
        string Description,
        string LibraryReference,
        string Footprint,
        string Sheet,
        IReadOnlyDictionary<string, (string Name, string Value)> Parameters);

    private sealed record PinRow(string Designator, string Number, string Name);

    private sealed record NetRow(string Name, IReadOnlyList<PinRow> Pins);
}
