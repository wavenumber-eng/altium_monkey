using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;

namespace AgentMonkey.Core.MultiBoard;

public sealed record SystemModuleNode(
    string Designator,
    string Title,
    string SourceProjectPath,
    string BoardFileName,
    int EntryCount);

public sealed record SystemPinLink(
    string FromModule,
    string FromEntry,
    string FromPin,
    string FromLocalNet,
    string ToModule,
    string ToEntry,
    string ToPin,
    string ToLocalNet,
    string DefinedSystemNet);

public sealed record SystemConnectionEdge(
    string Id,
    string Designator,
    string ConnectionKind,
    string FromModule,
    string FromEntry,
    string ToModule,
    string ToEntry,
    IReadOnlyList<SystemPinLink> PinLinks);

public sealed record SystemC0Group(
    string GroupId,
    string SourceProjectPath,
    IReadOnlyList<string> Modules);

public sealed record SystemResolvedNet(
    string SystemNet,
    IReadOnlyList<string> BoardAliases,
    IReadOnlyList<string> ModuleEndpoints,
    bool HasAliasMismatch,
    bool RepeatedBoardFanout,
    string Notes);

public sealed record SystemGraphAnalysis(
    IReadOnlyList<SystemModuleNode> Modules,
    IReadOnlyDictionary<string, string> ModuleSharedGroupByDesignator,
    IReadOnlyList<SystemC0Group> C0Groups,
    IReadOnlyList<SystemResolvedNet> SystemNets,
    IReadOnlyList<string> Hazards);

/// <summary>
/// Pure Union-Find multi-board system netlist closure and C0 repeated-board
/// hazard analyzer. Joins mated pins across child modules, detects cross-board
/// net alias mismatches (e.g. I2C-SDA0 vs SYS-I2C-SDA), and flags C0 shared-source
/// fanout when editing one child .PrjPcb affects multiple module instances.
/// </summary>
public static class SystemNetlistGraph
{
    public static SystemGraphAnalysis Analyze(
        IReadOnlyList<SystemModuleNode> modules,
        IReadOnlyList<SystemConnectionEdge> connections)
    {
        // 1. Detect C0 repeated-board groups (2+ modules sharing one child .PrjPcb path).
        var c0Groups = new List<SystemC0Group>();
        var groupByModule = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var sourceByModule = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

        foreach (SystemModuleNode m in modules)
        {
            if (!string.IsNullOrWhiteSpace(m.SourceProjectPath))
            {
                sourceByModule[m.Designator] = NormalizeKey(m.SourceProjectPath);
            }
        }

        int groupNum = 0;
        foreach (IGrouping<string, SystemModuleNode> grp in modules
            .Where(m => !string.IsNullOrWhiteSpace(m.SourceProjectPath))
            .GroupBy(m => NormalizeKey(m.SourceProjectPath), StringComparer.OrdinalIgnoreCase)
            .Where(g => g.Count() >= 2)
            .OrderBy(g => g.Key, StringComparer.OrdinalIgnoreCase))
        {
            groupNum++;
            string fileStem = Path.GetFileNameWithoutExtension(grp.First().SourceProjectPath);
            string groupId = "C0_" + (string.IsNullOrWhiteSpace(fileStem) ? groupNum.ToString(CultureInfo.InvariantCulture) : fileStem.ToUpperInvariant());
            List<string> memberDes = grp.Select(m => m.Designator).OrderBy(d => d, StringComparer.OrdinalIgnoreCase).ToList();
            c0Groups.Add(new SystemC0Group(groupId, grp.First().SourceProjectPath, memberDes));
            foreach (string des in memberDes)
            {
                groupByModule[des] = groupId;
            }
        }

        // 2. Union-Find over (Module, LocalNet) vertices joined by mated pin links.
        var parent = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var vertexInfo = new Dictionary<string, (string Module, string LocalNet)>(StringComparer.OrdinalIgnoreCase);
        var definedNamesByVertex = new Dictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
        var endpointsByVertex = new Dictionary<string, HashSet<string>>(StringComparer.OrdinalIgnoreCase);

        string EnsureVertex(string module, string localNet, string entry, string pin)
        {
            string netClean = string.IsNullOrWhiteSpace(localNet) ? ("UNCONNECTED:" + entry + "." + pin) : localNet.Trim();
            string key = module.Trim() + "::" + netClean;
            if (!parent.ContainsKey(key))
            {
                parent[key] = key;
                vertexInfo[key] = (module.Trim(), netClean);
                endpointsByVertex[key] = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            }

            if (!string.IsNullOrWhiteSpace(entry) || !string.IsNullOrWhiteSpace(pin))
            {
                endpointsByVertex[key].Add(module.Trim() + ":" + entry.Trim() + "." + pin.Trim());
            }

            return key;
        }

        string Find(string x)
        {
            while (!string.Equals(parent[x], x, StringComparison.OrdinalIgnoreCase))
            {
                parent[x] = parent[parent[x]];
                x = parent[x];
            }

            return x;
        }

        void Union(string a, string b)
        {
            string ra = Find(a);
            string rb = Find(b);
            if (!string.Equals(ra, rb, StringComparison.OrdinalIgnoreCase))
            {
                if (string.Compare(ra, rb, StringComparison.OrdinalIgnoreCase) <= 0)
                {
                    parent[rb] = ra;
                }
                else
                {
                    parent[ra] = rb;
                }
            }
        }

        foreach (SystemConnectionEdge edge in connections)
        {
            foreach (SystemPinLink link in edge.PinLinks)
            {
                string va = EnsureVertex(link.FromModule, link.FromLocalNet, link.FromEntry, link.FromPin);
                string vb = EnsureVertex(link.ToModule, link.ToLocalNet, link.ToEntry, link.ToPin);
                Union(va, vb);

                if (!string.IsNullOrWhiteSpace(link.DefinedSystemNet))
                {
                    if (!definedNamesByVertex.TryGetValue(va, out List<string>? names))
                    {
                        names = new List<string>();
                        definedNamesByVertex[va] = names;
                    }

                    names.Add(link.DefinedSystemNet.Trim());
                }
            }
        }

        // 3. Aggregate connected components into SystemResolvedNets.
        var compVertices = new Dictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
        foreach (string v in parent.Keys)
        {
            string root = Find(v);
            if (!compVertices.TryGetValue(root, out List<string>? list))
            {
                list = new List<string>();
                compVertices[root] = list;
            }

            list.Add(v);
        }

        // Track (SharedSourceProject, LocalNet) -> set of distinct system net component roots to detect C0 fanout!
        var sharedLocalNetToComponents = new Dictionary<string, HashSet<string>>(StringComparer.OrdinalIgnoreCase);
        foreach (var kv in compVertices)
        {
            foreach (string v in kv.Value)
            {
                var (mod, localNet) = vertexInfo[v];
                if (groupByModule.ContainsKey(mod) &&
                    sourceByModule.TryGetValue(mod, out string? srcProj) &&
                    !localNet.StartsWith("UNCONNECTED:", StringComparison.Ordinal))
                {
                    string sharedKey = srcProj + "::" + localNet;
                    if (!sharedLocalNetToComponents.TryGetValue(sharedKey, out HashSet<string>? roots))
                    {
                        roots = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                        sharedLocalNetToComponents[sharedKey] = roots;
                    }

                    roots.Add(kv.Key);
                }
            }
        }

        var resolvedNets = new List<SystemResolvedNet>();
        var hazards = new List<string>();

        foreach (SystemC0Group c0 in c0Groups)
        {
            hazards.Add(
                "C0 repeated board group " + c0.GroupId + ": modules [" + string.Join(", ", c0.Modules) +
                "] share " + Path.GetFileName(c0.SourceProjectPath) +
                " — renaming a local net in that child project affects all " + c0.Modules.Count.ToString(CultureInfo.InvariantCulture) + " instances.");
        }

        int aliasMismatchCount = 0;
        int c0FanoutNetCount = 0;

        foreach (var kv in compVertices.OrderBy(k => k.Key, StringComparer.OrdinalIgnoreCase))
        {
            var distinctLocalNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var boardAliases = new List<string>();
            var endpoints = new SortedSet<string>(StringComparer.OrdinalIgnoreCase);
            var definedNames = new List<string>();
            bool hasC0Fanout = false;

            foreach (string v in kv.Value)
            {
                var (mod, localNet) = vertexInfo[v];
                if (!localNet.StartsWith("UNCONNECTED:", StringComparison.Ordinal))
                {
                    distinctLocalNames.Add(localNet);
                    boardAliases.Add(mod + ":" + localNet);
                }

                foreach (string ep in endpointsByVertex[v])
                {
                    endpoints.Add(ep);
                }

                if (definedNamesByVertex.TryGetValue(v, out List<string>? dn))
                {
                    definedNames.AddRange(dn);
                }

                if (groupByModule.ContainsKey(mod) &&
                    sourceByModule.TryGetValue(mod, out string? srcProj) &&
                    !localNet.StartsWith("UNCONNECTED:", StringComparison.Ordinal))
                {
                    string sharedKey = srcProj + "::" + localNet;
                    if (sharedLocalNetToComponents.TryGetValue(sharedKey, out HashSet<string>? roots) && roots.Count > 1)
                    {
                        hasC0Fanout = true;
                    }
                }
            }

            boardAliases.Sort(StringComparer.OrdinalIgnoreCase);
            string canonicalName = definedNames.FirstOrDefault(n => !string.IsNullOrWhiteSpace(n))
                ?? distinctLocalNames.OrderBy(n => n, StringComparer.OrdinalIgnoreCase).FirstOrDefault()
                ?? kv.Key;

            bool hasAliasMismatch = distinctLocalNames.Count > 1;
            if (hasAliasMismatch) aliasMismatchCount++;
            if (hasC0Fanout) c0FanoutNetCount++;

            var noteParts = new List<string>();
            if (hasAliasMismatch)
            {
                noteParts.Add("Cross-board aliases differ (" + string.Join(" vs ", distinctLocalNames.OrderBy(n => n, StringComparer.OrdinalIgnoreCase)) + ").");
            }

            if (hasC0Fanout)
            {
                noteParts.Add("C0 fanout: shares a child project net across multiple distinct system nets.");
            }

            resolvedNets.Add(new SystemResolvedNet(
                canonicalName,
                boardAliases,
                endpoints.ToList(),
                hasAliasMismatch,
                hasC0Fanout,
                string.Join(" ", noteParts)));
        }

        if (aliasMismatchCount > 0)
        {
            hazards.Add(aliasMismatchCount.ToString(CultureInfo.InvariantCulture) + " system net(s) have differing local net names across child boards (candidates for refactor_net).");
        }

        if (c0FanoutNetCount > 0)
        {
            hazards.Add(c0FanoutNetCount.ToString(CultureInfo.InvariantCulture) + " system net(s) exhibit C0 repeated-board fanout (refactor_net will require allow_c0_fanout: true).");
        }

        resolvedNets.Sort((a, b) => string.Compare(a.SystemNet, b.SystemNet, StringComparison.OrdinalIgnoreCase));

        return new SystemGraphAnalysis(
            modules,
            groupByModule,
            c0Groups,
            resolvedNets,
            hazards);
    }

    private static string NormalizeKey(string path) =>
        path.Trim().Replace('/', '\\').ToLowerInvariant();
}
