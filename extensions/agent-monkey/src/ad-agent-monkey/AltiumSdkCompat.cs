#nullable enable

using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Verification;
using Basic;
using PCBInterfaces;
using RT_BOM2;
using RT_ClientServerInterface;
using RT_InterfaceListAdapter;
using RT_MBA2.SDK;
using RT_PCB;
using RT_Workspace;
using Rt_EDMS;
using Rt_LayerStackManager.Interfaces;
using Rt_Schematic;
using SCHInterfaces;

namespace AgentMonkey.Altium;

/// <summary>
/// Centralized cross-version Altium SDK compatibility shims.
/// Every late-bound member lookup or interface downcast that bridges differences
/// across AD24 (24.10.1 / net6.0), AD25 (25.8.1 / net6.0), Altium 26.1+ (26.1.1 / net8.0),
/// and Altium 26.12+ (26.12.2 / net10.0) lives here and is traced in <c>docs/sdk-compatibility.md</c>.
/// </summary>
internal static class AltiumSdkCompat
{
    private static readonly MethodInfo? ProjectVaultHridMethod =
        typeof(IProject).GetMethod("DM_VaultHRID", Type.EmptyTypes);

    private static readonly MethodInfo? UnionManagerGetAllUnionsMethod =
        typeof(IPCB_BoardUnionManager2).GetMethod("GetAllUnions", Type.EmptyTypes);

    private static readonly MethodInfo? UnionManagerGetAllObjectsInUnionMethod =
        typeof(IPCB_BoardUnionManager2).GetMethod("GetAllObjectsInUnion", new[] { typeof(int) });

    private static readonly Type? ZAxisClearanceRuleType =
        typeof(IPCB_Rule).Assembly.GetType("RT_PCB.IPCB_ZAxisClearanceRule", throwOnError: false);

    private static readonly TRuleKind? ZAxisClearanceRuleKind =
        Enum.TryParse<TRuleKind>("eRule_ZAxisClearance", ignoreCase: false, out TRuleKind parsedZAxisKind)
            ? parsedZAxisKind
            : null;

    private static readonly MethodInfo? Rule1CheckExpressionMethod =
        typeof(IPCB_Rule1).GetMethod("CheckExpression", new[] { typeof(string) });

    private static readonly MethodInfo? GitLocalRepoNeedsUpdateMethod =
        typeof(RT_VcsInterfaces.IGitVcsProject).GetMethod("GetLocalRepoNeedsUpdate", Type.EmptyTypes);

    private static readonly Type? ActiveBomManagerFactoryType =
        typeof(IActiveBomManager).Assembly.GetType("RT_BOM2.IActiveBomManagerFactory", throwOnError: false);

    private static readonly MethodInfo? ActiveBomManagerLoadDocumentMethod =
        typeof(IActiveBomManager).GetMethod("LoadDocument", new[] { typeof(string) });

    internal static bool SupportsActiveBomAuthoring =>
        ActiveBomManagerFactoryType is not null && ActiveBomManagerLoadDocumentMethod is not null;
    // --- Width rule scalar limits (added in Altium 26.1; AD25.8 uses per-layer methods only) ---

    internal static void TrySetWidthMinLimit(IPCB_MaxMinWidthConstraint rule, int coord)
        => TryInvokeVoid(typeof(IPCB_MaxMinWidthConstraint), rule, "SetState_MinLimit", coord);

    internal static void TrySetWidthPreferredLimit(IPCB_MaxMinWidthConstraint rule, int coord)
        => TryInvokeVoid(typeof(IPCB_MaxMinWidthConstraint), rule, "SetState_PreferedWidth", coord);

    internal static void TrySetWidthMaxLimit(IPCB_MaxMinWidthConstraint rule, int coord)
        => TryInvokeVoid(typeof(IPCB_MaxMinWidthConstraint), rule, "SetState_MaxLimit", coord);

    internal static int GetWidthMinLimit(IPCB_MaxMinWidthConstraint rule, TV7_Layer fallbackLayer)
        => TryInvokeInt32(typeof(IPCB_MaxMinWidthConstraint), rule, "GetState_MinLimit") ?? rule.GetState_MinWidth(fallbackLayer);

    internal static int GetWidthPreferredLimit(IPCB_MaxMinWidthConstraint rule, TV7_Layer fallbackLayer)
        => TryInvokeInt32(typeof(IPCB_MaxMinWidthConstraint), rule, "GetState_PreferedWidth") ?? rule.GetState_FavoredWidth(fallbackLayer);

    internal static int GetWidthMaxLimit(IPCB_MaxMinWidthConstraint rule, TV7_Layer fallbackLayer)
        => TryInvokeInt32(typeof(IPCB_MaxMinWidthConstraint), rule, "GetState_MaxLimit") ?? rule.GetState_MaxWidth(fallbackLayer);

    // --- PCB violation extra involved primitives (added in Altium 26.1; AD25.8 has Primitive1/Primitive2) ---

    internal static IEnumerable<IPCB_Primitive> EnumerateExtraInvolvedPrimitives(IPCB_Violation violation)
    {
        int count = TryInvokeInt32(typeof(IPCB_Violation), violation, "InvolvedPrimitivesCount") ?? 0;
        if (count <= 0) yield break;

        MethodInfo? getter;
        try
        {
            getter = typeof(IPCB_Violation).GetMethod("GetState_InvolvedPrimitiveItem", new[] { typeof(int) });
        }
        catch
        {
            yield break;
        }

        if (getter == null) yield break;

        for (int i = 0; i < count; i++)
        {
            IPCB_Primitive? item = null;
            try
            {
                item = getter.Invoke(violation, new object[] { i }) as IPCB_Primitive;
            }
            catch
            {
                // Keep returning already-discovered primitives on subtypes that throw.
            }

            if (item != null) yield return item;
        }
    }

    // --- Harness wire color names (added in Altium 26.1; AD25.8 exposes RGB uint colors only) ---

    internal static string GetHarnessWireColorName(ISch_HarnessWire wire, int slot)
    {
        string methodName = slot switch
        {
            0 => "GetState_PrimaryColorName",
            1 => "GetState_SecondaryColorName",
            _ => "GetState_TertiaryColorName",
        };

        string? name = TryInvokeString(wire, methodName);
        if (!string.IsNullOrEmpty(name)) return name!;

        try
        {
            uint raw = slot switch
            {
                0 => wire.GetState_Color(),
                1 => wire.GetState_SecondaryColor(),
                _ => wire.GetState_TertiaryColor(),
            };
            if (raw != 0)
            {
                int r = (int)(raw & 0xFF);
                int g = (int)((raw >> 8) & 0xFF);
                int b = (int)((raw >> 16) & 0xFF);
                return string.Format(CultureInfo.InvariantCulture, "#{0:X2}{1:X2}{2:X2}", r, g, b);
            }
        }
        catch
        {
            // Leave blank when unavailable on older builds.
        }

        return string.Empty;
    }

    // --- Harness bundle drawn length (added in Altium 26.12; absent on AD25.8 and Altium 26.1) ---

    internal static long TryGetHarnessBundleDrawnLength(ISch_HarnessBundle bundle, long fallback)
        => TryInvokeInt64(bundle, "GetState_DrawnLength", fallback);

    // --- Schematic document-font override toggle (varies across ISch_* subtypes / Altium 26.12) ---

    internal static bool? TryGetUseDocumentFont(object target)
    {
        try
        {
            MethodInfo? m = target.GetType().GetMethod("GetState_UseDocumentFont", Type.EmptyTypes);
            if (m != null && m.Invoke(target, null) is bool b) return b;
        }
        catch
        {
            // Absent on subtypes or older AD builds.
        }

        return null;
    }

    internal static void TrySetUseDocumentFont(object target, bool value)
    {
        try
        {
            MethodInfo? m = target.GetType().GetMethod("SetState_UseDocumentFont", new[] { typeof(bool) });
            m?.Invoke(target, new object[] { value });
        }
        catch
        {
            // Absent on subtypes or older AD builds.
        }
    }

    // --- Schematic pin alternate functions (on SCHInterfaces.ISchPin in AD25.8/Altium 26.1; promoted to ISch_Pin in Altium 26.12) ---

    internal static ISchPin? AsExtendedPin(ISch_Pin pin) => pin as ISchPin;

    // --- ActiveBOM factory & part choice lifecycle (factory via Altium.SDK when loaded; GetLifecycleStatus in Altium 26.12+) ---

    internal static IBomManagerFactory? TryGetSdkBomManagerFactory()
    {
        try
        {
            foreach (Assembly asm in AppDomain.CurrentDomain.GetAssemblies())
            {
                if (!string.Equals(asm.GetName().Name, "Altium.SDK", StringComparison.OrdinalIgnoreCase)) continue;
                Type? utils = asm.GetType("EDP.Utils");
                MethodInfo? m = utils?.GetMethod("GetBomManagerFactory", Type.EmptyTypes);
                if (m != null && m.Invoke(null, null) is IBomManagerFactory f)
                {
                    return f;
                }
            }
        }
        catch
        {
            // Fall through to IClient.GetServerModuleByName("ActiveBOM").
        }

        return null;
    }

    internal static string? TryGetBomPartChoiceLifecycle(IBomPartChoice choice)
        => TryInvokeString(choice, "GetLifecycleStatus");

    // --- Compiled component type / kind (DM_ComponentType in Altium 26.12+; DM_ComponentKind on earlier builds) ---

    internal static string ReadComponentTypeString(IComponent comp)
    {
        try
        {
            MethodInfo? m = comp.GetType().GetMethod("DM_ComponentType", Type.EmptyTypes)
                ?? comp.GetType().GetMethod("DM_ComponentKind", Type.EmptyTypes);
            if (m != null)
            {
                return m.Invoke(comp, null)?.ToString() ?? string.Empty;
            }
        }
        catch
        {
            // Ignore; caller falls back to default behavior.
        }

        return string.Empty;
    }

    // --- Managed A365 project GUID & cloud provenance (strict: never falls back to local DM_UniqueId or GUID_NULL) ---

    internal static string ResolveManagedProjectGuid(IProject project)
    {
        try
        {
            string? guid = project.DM_ManagedProjectGUID();
            if (!AgentMonkey.Core.A365.A365Helpers.IsNullOrZeroGuid(guid))
            {
                return guid!.Trim();
            }
        }
        catch
        {
            // Try linked managed GUID next.
        }

        try
        {
            string? linked = project.DM_GetLinkedManagedProjectGUID();
            if (!AgentMonkey.Core.A365.A365Helpers.IsNullOrZeroGuid(linked))
            {
                return linked!.Trim();
            }
        }
        catch
        {
            // Ignore when unmanaged or unavailable.
        }

        return string.Empty;
    }

    internal readonly record struct ProjectCloudInfo(
        bool IsManaged,
        string ManagedProjectGuid,
        string VaultGuid,
        string VaultHrid,
        bool VcsActive);

    internal static ProjectCloudInfo ReadProjectCloudInfo(IProject project)
    {
        string managedGuid = ResolveManagedProjectGuid(project);
        string vaultGuid = string.Empty;
        string vaultHrid = string.Empty;
        bool vcsActive = false;

        try
        {
            string? rawVault = project.DM_VaultGUID();
            if (!AgentMonkey.Core.A365.A365Helpers.IsNullOrZeroGuid(rawVault))
            {
                vaultGuid = rawVault!.Trim();
            }
        }
        catch { }

        if (ProjectVaultHridMethod != null)
        {
            try
            {
                vaultHrid = (ProjectVaultHridMethod.Invoke(project, null) as string ?? string.Empty).Trim();
            }
            catch { }
        }

        try { vcsActive = project.DM_GetVCSProject() != null; } catch { }

        bool isManaged = managedGuid.Length > 0 || vaultGuid.Length > 0;
        return new ProjectCloudInfo(isManaged, managedGuid, vaultGuid, vaultHrid, vcsActive);
    }

    // --- rt_basic.IInterfaceList interop via Basic.DotNetHelpers.Factory.CreateInterfaceListAdapter ---

    internal static List<T> ReadInterfaceList<T>(rt_basic.IInterfaceList? rawList)
        where T : class
    {
        var result = new List<T>();
        if (rawList == null)
        {
            return result;
        }

        IInterfaceListAdapter? adapter = null;
        int count = 0;
        try
        {
            adapter = DotNetHelpers.Factory?.CreateInterfaceListAdapter(rawList);
            if (adapter == null) return result;
            count = adapter.GetCount();
        }
        catch
        {
            return result;
        }

        for (int i = 0; i < count; i++)
        {
            try
            {
                if (adapter.Get(i) is T typed)
                {
                    result.Add(typed);
                }
            }
            catch
            {
                // Skip unreadable element rather than aborting the whole list.
            }
        }

        return result;
    }

    internal static rt_basic.IInterfaceList? CreateInterfaceList(IEnumerable<object>? items)
    {
        if (items == null)
        {
            return null;
        }

        try
        {
            IInterfaceListAdapter? adapter = DotNetHelpers.Factory?.CreateInterfaceListAdapter();
            if (adapter == null)
            {
                return null;
            }

            foreach (object item in items)
            {
                if (item != null)
                {
                    adapter.Add(item);
                }
            }

            return adapter.AsInterfaceList();
        }
        catch
        {
            return null;
        }
    }

    // --- A365 Vault user search (7-arg SearchUsersEx on Altium 26+, 6-arg SearchUsers on AD25) & GUID -> name resolution ---

    internal static IEDM_UsersResult? TrySearchVaultUsers(
        IEDMS_Vault vault,
        string query,
        int maxCount,
        TEDMS_VaultFlags flags)
    {
        try
        {
            MethodInfo? exMethod = typeof(IEDMS_Vault).GetMethod("SearchUsersEx");
            if (exMethod != null)
            {
                ParameterInfo[] ps = exMethod.GetParameters();
                if (ps.Length == 7)
                {
                    object? res = exMethod.Invoke(vault, new object?[] { query, true, true, maxCount, flags, null, null });
                    if (res is IEDM_UsersResult typed)
                    {
                        return typed;
                    }
                }
            }
        }
        catch
        {
            // Fall through to AD25-compatible SearchUsers.
        }

        return vault.SearchUsers(query, true, maxCount, flags, null, null);
    }

    internal static string TryGetUserDisplayName(
        IEDMS_DXPServerManager? srvMgr,
        string? userGuid,
        Dictionary<string, string>? cache = null)
    {
        string raw = (userGuid ?? string.Empty).Trim();
        if (raw.Length == 0 || srvMgr == null)
        {
            return raw;
        }

        if (cache != null && cache.TryGetValue(raw, out string? cached))
        {
            return cached;
        }

        string resolved = raw;
        try
        {
            string? name = srvMgr.GetUserNameByGUID(raw);
            if (!string.IsNullOrWhiteSpace(name))
            {
                resolved = name.Trim();
            }
        }
        catch
        {
            // Keep raw GUID if server cannot resolve it.
        }

        if (cache != null)
        {
            cache[raw] = resolved;
        }

        return resolved;
    }

    // --- Managed project sharing via Rt_EDMS.IEDMS_ManagedProjectsService (Altium 26.12+) or DXP.IEDMS_ManagedProjectsService fallback ---

    internal static List<IEDMS_ManagedProjectSharing> TryGetManagedProjectSharing(
        IEDMS_ManagedProjectsService service,
        string projectGuid,
        List<string> warnings)
    {
        var result = new List<IEDMS_ManagedProjectSharing>();
        if (service == null || string.IsNullOrWhiteSpace(projectGuid))
        {
            return result;
        }

        try
        {
            // On Altium 26.12+ (net10.0), Rt_EDMS.IEDMS_ManagedProjectsService directly declares GetProjectSharing
            // (check typeof(IEDMS_ManagedProjectsService) first because service.GetType() is System.__ComObject).
            MethodInfo? m = typeof(IEDMS_ManagedProjectsService).GetMethod("GetProjectSharing")
                ?? service.GetType().GetMethod("GetProjectSharing");
            if (m == null)
            {
                Type? dxpType = AppDomain.CurrentDomain.GetAssemblies()
                    .Select(a => a.GetType("DXP.IEDMS_ManagedProjectsService", throwOnError: false))
                    .FirstOrDefault(t => t != null);
                if (dxpType != null && dxpType.IsInstanceOfType(service))
                {
                    m = dxpType.GetMethod("GetProjectSharing");
                }
            }

            if (m == null)
            {
                warnings.Add("Project sharing lookup (GetProjectSharing) is unavailable on this Altium Designer build; returning empty sharing list.");
                return result;
            }

            rt_basic.IInterfaceList? list = CreateInterfaceList(Array.Empty<object>());
            if (list == null)
            {
                warnings.Add("Could not allocate IInterfaceListAdapter for GetProjectSharing.");
                return result;
            }

            object?[] args = { projectGuid, list, string.Empty };
            object? ret = m.Invoke(service, args);
            string? errMsg = args[2] as string;
            if (!string.IsNullOrWhiteSpace(errMsg))
            {
                warnings.Add("GetProjectSharing(" + projectGuid + "): " + errMsg);
            }

            if (ret is true)
            {
                result.AddRange(ReadInterfaceList<IEDMS_ManagedProjectSharing>(list));
            }
        }
        catch (Exception ex)
        {
            string msg = (ex.InnerException ?? ex).Message;
            warnings.Add("Could not read project sharing for " + projectGuid + ": " + msg);
        }

        return result;
    }

    // --- Multi-board system ERC performer (WS_Interfaces.IErcPerformer added in Altium 26.12+) ---

    internal static bool TryRunMultiBoardSystemErc(IDocument mbsLogicalDoc)
    {
        try
        {
            Type? ercType = AppDomain.CurrentDomain.GetAssemblies()
                .Select(a => a.GetType("WS_Interfaces.IErcPerformer", throwOnError: false))
                .FirstOrDefault(t => t != null);
            if (ercType != null && ercType.IsInstanceOfType(mbsLogicalDoc))
            {
                MethodInfo? canRun = ercType.GetMethod("GetCanRunErc");
                MethodInfo? runErc = ercType.GetMethod("RunErc");
                bool ok = canRun == null || (bool)(canRun.Invoke(mbsLogicalDoc, null) ?? false);
                if (ok && runErc != null)
                {
                    runErc.Invoke(mbsLogicalDoc, null);
                }

                return true;
            }
        }
        catch
        {
            // Fall back to existing DM_Violations.
        }

        return false;
    }

    // --- Multi-board part components list (late-bound GetComponents across IMBA2_SDK_Part revisions) ---

    internal static List<IMBA2_SDK_Component> CollectMultiBoardPartComponents(IMBA2_SDK_Part part)
    {
        var result = new List<IMBA2_SDK_Component>();
        try
        {
            MethodInfo? getComps = part.GetType().GetMethod("GetComponents");
            if (getComps?.Invoke(part, null) is IMBA2_SDK_ArrayList arr)
            {
                int n = arr.GetCount();
                for (int i = 0; i < n; i++)
                {
                    if (arr.GetItems(i) is IMBA2_SDK_Component c) result.Add(c);
                }
            }
        }
        catch
        {
            // Ignore if unavailable on this Altium build.
        }

        return result;
    }

    // --- OutJob medium direct Generate() fallback (present on publish mediums in some AD builds) ---

    internal static bool TryInvokeOutputMediumGenerate(object medium, out string? error)
    {
        error = null;
        try
        {
            MethodInfo? genMethod = medium.GetType().GetMethod("Generate", Type.EmptyTypes);
            if (genMethod == null) return false;
            genMethod.Invoke(medium, null);
            return true;
        }
        catch (Exception ex)
        {
            error = ex.InnerException?.Message ?? ex.Message;
            return true;
        }
    }

    // --- Review net/document metadata fields absent on some Altium interface assembly versions ---

    internal static string LateBoundString(object target, string method)
    {
        try
        {
            object? value = target.GetType().InvokeMember(
                method,
                BindingFlags.Instance | BindingFlags.Public | BindingFlags.InvokeMethod,
                null,
                target,
                null,
                CultureInfo.InvariantCulture);
            return Convert.ToString(value, CultureInfo.InvariantCulture) ?? string.Empty;
        }
        catch (Exception)
        {
            return string.Empty;
        }
    }

    // --- PCB component & footprint parameters (IPCB_Component3 on AD25+; IPCB_Primitive_SaveLoadParameters on Altium 26.12+) ---

    internal static Dictionary<string, string> ReadComponentParameters(IPCB_Component comp)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (comp is not IPCB_Component3 comp3) return result;
        try
        {
            IPCBComponentInfo? info = comp3.GetPCBComponentInfo();
            if (info == null) return result;
            CopyParameterList(info.GetFootprintParameters(), result);
            CopyParameterList(info.GetUserParameters(), result);
        }
        catch
        {
            // Leave empty when unavailable on a component subtype.
        }

        return result;
    }

    internal static Dictionary<string, string> ReadComponentUserParameters(IPCB_Component comp)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (comp is not IPCB_Component3 comp3) return result;
        try
        {
            IPCBComponentInfo? info = comp3.GetPCBComponentInfo();
            if (info != null) CopyParameterList(info.GetUserParameters(), result);
        }
        catch
        {
            // Ignore when unavailable.
        }

        return result;
    }

    internal static void WriteComponentUserParameters(LiveBoard live, IPCB_Component comp, IReadOnlyDictionary<string, string> values)
    {
        if (comp is not IPCB_Component3 comp3)
        {
            throw new InvalidOperationException("Component does not implement IPCB_Component3.");
        }

        IPCBComponentInfo info = comp3.GetPCBComponentInfo()
            ?? throw new InvalidOperationException("Altium did not expose IPCBComponentInfo for this component.");
        IPCB_ParametersFactory factory = live.Server.GetParametersFactory()
            ?? throw new InvalidOperationException("Altium did not expose IPCB_ParametersFactory.");
        IPCB_ParameterList list = factory.CreateParameterList();
        foreach (KeyValuePair<string, string> kv in values.OrderBy(k => k.Key, StringComparer.OrdinalIgnoreCase))
        {
            IPCB_Parameter param = factory.CreateParameterNameValue(kv.Key, kv.Value);
            list.Add(param);
        }

        info.SetUserParameters(list);
    }

    internal static Dictionary<string, string> ReadFootprintParameters(IPCB_LibComponent fp)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        try
        {
            IPCB_PrimitiveParameters? pp = TryGetPrimitiveParameters(fp);
            if (pp != null)
            {
                int count = pp.Count();
                for (int i = 0; i < count; i++)
                {
                    IPCB_Parameter? p = pp.GetParameterByIndex(i);
                    string name = p?.GetName() ?? string.Empty;
                    if (name.Length > 0) result[name] = p?.GetValue() ?? string.Empty;
                }
            }
        }
        catch
        {
            // Leave empty when unavailable on this Altium build.
        }

        return result;
    }

    internal static bool TryWriteFootprintParameters(LiveBoard backing, IPCB_LibComponent fp, IReadOnlyDictionary<string, string> values, out string? error)
    {
        error = null;
        try
        {
            IPCB_PrimitiveParameters? pp = TryGetPrimitiveParameters(fp);
            if (pp == null)
            {
                IPCB_ParametersFactory? factory = backing.Server.GetParametersFactory();
                pp = factory?.CreatePrimitiveParameters(fp, string.Empty);
            }

            if (pp == null)
            {
                error = "Altium did not expose writable footprint parameters on this host build.";
                return false;
            }

            IPCB_ParametersFactory? pf = backing.Server.GetParametersFactory();
            if (pf != null)
            {
                IPCB_ParameterList list = pf.CreateParameterList();
                foreach (KeyValuePair<string, string> kv in values.OrderBy(k => k.Key, StringComparer.OrdinalIgnoreCase))
                {
                    list.Add(pf.CreateParameterNameValue(kv.Key, kv.Value));
                }

                pp.ImportFromList(list);
            }
            else
            {
                pp.RemoveAllParameters();
                foreach (KeyValuePair<string, string> kv in values.OrderBy(k => k.Key, StringComparer.OrdinalIgnoreCase))
                {
                    pp.SetOrNewValueByName(kv.Key, kv.Value);
                }
            }

            return true;
        }
        catch (Exception ex)
        {
            error = ex.InnerException?.Message ?? ex.Message;
            return false;
        }
    }

    // --- Mechanical layer pairs (IPCB_MechanicalLayerPairs on AD25/Altium 26.1/Altium 26.12) ---

    internal static string GetMechanicalPairToken(LiveBoard live, TV7_Layer mechLayer)
    {
        try
        {
            IPCB_MechanicalLayerPairs? pairs = live.Board.GetState_MechanicalPairs();
            if (pairs == null || !pairs.LayerUsed(mechLayer)) return string.Empty;
            TV7_Layer flipped = mechLayer;
            if (pairs.FlipLayerV7(ref flipped) && flipped.ID != mechLayer.ID)
            {
                return live.LayerToken(flipped);
            }
        }
        catch
        {
            // Return empty if pairs unavailable.
        }

        return string.Empty;
    }

    internal static TV7_Layer? SetMechanicalPair(LiveBoard live, TV7_Layer mechLayer, TV7_Layer? newPartner)
    {
        IPCB_MechanicalLayerPairs? pairs = live.Board.GetState_MechanicalPairs();
        if (pairs == null) return null;

        TV7_Layer? oldPartner = null;
        if (pairs.LayerUsed(mechLayer))
        {
            TV7_Layer flipped = mechLayer;
            if (pairs.FlipLayerV7(ref flipped) && flipped.ID != mechLayer.ID)
            {
                oldPartner = flipped;
                pairs.RemovePair(mechLayer, flipped);
            }
        }

        if (newPartner is TV7_Layer partner && partner.ID != mechLayer.ID)
        {
            // Ensure partner is not already paired elsewhere.
            if (pairs.LayerUsed(partner))
            {
                TV7_Layer partnerOld = partner;
                if (pairs.FlipLayerV7(ref partnerOld) && partnerOld.ID != partner.ID)
                {
                    pairs.RemovePair(partner, partnerOld);
                }
            }

            IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
            if (stack.GetState_LayerObject_V7(mechLayer) is IPCB_MechanicalLayer ml1 && !ml1.GetState_MechLayerEnabled())
            {
                ml1.SetState_MechLayerEnabled(true);
            }

            if (stack.GetState_LayerObject_V7(partner) is IPCB_MechanicalLayer ml2 && !ml2.GetState_MechLayerEnabled())
            {
                ml2.SetState_MechLayerEnabled(true);
            }

            pairs.AddPair(mechLayer, partner);
        }

        return oldPartner;
    }

    private static IPCB_PrimitiveParameters? TryGetPrimitiveParameters(object primitive)
    {
        try
        {
            MethodInfo? m = primitive.GetType().GetMethod("GetPrimitiveParameters", Type.EmptyTypes);
            return m?.Invoke(primitive, null) as IPCB_PrimitiveParameters;
        }
        catch
        {
            return null;
        }
    }

    private static void CopyParameterList(IPCB_ParameterList? list, Dictionary<string, string> dest)
    {
        if (list == null) return;
        int count = list.GetCount();
        for (int i = 0; i < count; i++)
        {
            IPCB_Parameter? p = list.GetByIndex(i);
            string name = p?.GetName() ?? string.Empty;
            if (name.Length > 0)
            {
                dest[name] = p?.GetValue() ?? string.Empty;
            }
        }
    }

    // --- Preferences flush & Altium 26+ ISystemPreferences (added in Altium 26.1.1; absent on AD25.8) ---

    /// <summary>
    /// Flushes an <c>IOptionsWriter</c> on Altium 26.1.1+ where <c>IOptionsWriter.Flush()</c>
    /// exists; harmless no-op returning <c>false</c> on AD25.8.
    /// </summary>
    internal static bool TryFlushOptionsWriter(IOptionsWriter writer)
    {
        try
        {
            MethodInfo? m = writer.GetType().GetMethod("Flush", Type.EmptyTypes);
            if (m == null) return false;
            m.Invoke(writer, null);
            return true;
        }
        catch
        {
            return false;
        }
    }

    /// <summary>
    /// Reads optional Altium 26.1+ <c>ISystemPreferences</c> fields and newer
    /// <c>SpecialFolder_*</c> paths from <c>IClientAPI_Interface</c>. Returns an
    /// empty dictionary on AD25.8 where those members are absent.
    /// </summary>
    internal static Dictionary<string, object?> ReadSystemPreferencesExtra(IClientAPI_Interface? clientApi)
    {
        var result = new Dictionary<string, object?>(StringComparer.Ordinal);
        if (clientApi == null) return result;

        try
        {
            MethodInfo? getSysPrefs = clientApi.GetType().GetMethod("GetSystemPreferences", Type.EmptyTypes);
            object? sysPrefs = getSysPrefs?.Invoke(clientApi, null);
            if (sysPrefs != null)
            {
                AddIfNonNull(result, "ui_theme_name_pref", TryInvokeString(sysPrefs, "GetUIThemeName"));
                AddIfNonNull(result, "current_look_and_feel", TryInvokeString(sysPrefs, "GetCurrentLookAndFeel"));
                AddIfNonNull(result, "status_bar_visible", TryInvokeBool(sysPrefs, "GetStatusBarVisible"));
                AddIfNonNull(result, "command_status_bar_visible", TryInvokeBool(sysPrefs, "GetCommandStatusBarVisible"));
                AddIfNonNull(result, "access_features_in_development", TryInvokeBool(sysPrefs, "GetAccessFeaturesInDevelopment"));
                AddIfNonNull(result, "help_trace", TryInvokeBool(sysPrefs, "GetHelpTrace"));
                AddIfNonNull(result, "borrow_duration_in_hours", TryInvokeInt32(sysPrefs, "GetBorrowDurationInHours"));
            }
        }
        catch
        {
            // Absent on AD25.8; base ClientAPI fields still populate system preferences.
        }

        // Altium 26.1+ extra special folder helpers (absent on AD25.8).
        AddIfNonEmpty(result, "folder_recovery", TryInvokeString(clientApi, "SpecialFolder_Recovery"));
        AddIfNonEmpty(result, "folder_view_configurations", TryInvokeString(clientApi, "SpecialFolder_AltiumViewConfigurationsApplicationData"));
        AddIfNonEmpty(result, "folder_scripts", TryInvokeString(clientApi, "SpecialFolder_AltiumScripts"));
        AddIfNonEmpty(result, "folder_design_examples", TryInvokeString(clientApi, "SpecialFolder_DesignExamples"));
        AddIfNonEmpty(result, "folder_public_documents", TryInvokeString(clientApi, "SpecialFolder_AltiumPublicDocuments"));

        return result;
    }

    /// <summary>
    /// Exports a full <c>.DXPPrf</c> preferences archive via Altium 26.1+
    /// <c>IClientAPI_Interface.GetSystemPreferences().SavePreferencesToFile(path)</c>.
    /// Returns <c>false</c> on AD25.8 (with <paramref name="error"/> null) so the
    /// caller can fall back to an INI snapshot.
    /// </summary>
    internal static bool TrySavePreferencesToDxpPrf(IClientAPI_Interface? clientApi, string fullPath, out string? error)
    {
        error = null;
        if (clientApi == null) return false;

        try
        {
            MethodInfo? getSysPrefs = clientApi.GetType().GetMethod("GetSystemPreferences", Type.EmptyTypes);
            object? sysPrefs = getSysPrefs?.Invoke(clientApi, null);
            if (sysPrefs == null) return false;

            MethodInfo? save = sysPrefs.GetType().GetMethod("SavePreferencesToFile", new[] { typeof(string) });
            if (save == null) return false;

            save.Invoke(sysPrefs, new object[] { fullPath });
            return true;
        }
        catch (Exception ex)
        {
            error = ex.InnerException?.Message ?? ex.Message;
            return false;
        }
    }

    private static void AddIfNonNull(Dictionary<string, object?> dest, string key, object? value)
    {
        if (value != null)
        {
            dest[key] = value;
        }
    }

    private static void AddIfNonEmpty(Dictionary<string, object?> dest, string key, string? value)
    {
        if (!string.IsNullOrWhiteSpace(value))
        {
            dest[key] = value;
        }
    }

    // --- PCB routing context & assist shims (AD25.8 / Altium 26.1+ / Altium 26.12+) ---

    /// <summary>
    /// Reads the 64-bit routed length of a PCB net (<c>IPCB_Net2.GetState_RoutedLength64</c>,
    /// present on AD25..Altium 26.12+) so nets longer than ~5.45 m never overflow 32-bit coordinates.
    /// </summary>
    internal static long GetNetRoutedLength64(IPCB_Net net)
    {
        try
        {
            if (net is IPCB_Net2 net2)
            {
                return net2.GetState_RoutedLength64();
            }

            return net.GetState_RoutedLength();
        }
        catch
        {
            return 0L;
        }
    }

    /// <summary>
    /// Reads the optional per-net target length (<c>IPCB_Net2.GetState_TargetLength</c>,
    /// added in Altium 26.1; absent on AD25.8). Reflects on <c>typeof(IPCB_Net2)</c> directly
    /// because Altium COM RCWs report <c>System.__ComObject</c> from <c>GetType()</c>.
    /// Returns <c>null</c> on AD25.8, when length tracking is disabled, or when no
    /// positive target length is set.
    /// </summary>
    internal static int? TryGetNetTargetLength(IPCB_Net net)
    {
        try
        {
            if (net is not IPCB_Net2 net2 || net2.GetState_IsDisabledLength())
            {
                return null;
            }

            MethodInfo? getter = typeof(IPCB_Net2).GetMethod("GetState_TargetLength", Type.EmptyTypes);
            if (getter != null && getter.Invoke(net2, null) is object value)
            {
                int raw = Convert.ToInt32(value, CultureInfo.InvariantCulture);
                return raw > 0 ? raw : null;
            }
        }
        catch
        {
            // Absent on AD25.8 or unavailable on this net subtype.
        }

        return null;
    }

    /// <summary>
    /// Reads a net's differential pair name safely via <c>IPCB_Net2.GetPCBDifferentialPair()</c>
    /// (avoiding raw <c>IntPtr IPCB_Net.GetState_DifferentialPair()</c>).
    /// </summary>
    internal static string? TryGetNetDifferentialPairName(IPCB_Net net)
    {
        try
        {
            if (net is IPCB_Net2 net2 && net2.GetPCBDifferentialPair() is IPCB_DifferentialPair pair)
            {
                string name = pair.GetState_Name() ?? string.Empty;
                return name.Length > 0 ? name : null;
            }
        }
        catch
        {
            // Fall back to board-level differential pair map when unavailable.
        }

        return null;
    }

    /// <summary>
    /// Acquires Altium's live <c>IPCB_ConnectivityGraph</c> via <c>RT_PCB.IPCB_BoardEx3</c>
    /// (slots <c>GetCurrentConnectivityGraph</c> / <c>CreateNewConnectivityGraph</c> only;
    /// available on Altium 26+ in <c>Altium.Edp.Interfaces</c>, returns <c>null</c> on AD25.8).
    /// </summary>
    internal static IPCB_ConnectivityGraph? TryGetConnectivityGraph(IPCB_Board board)
    {
        try
        {
            Type? boardEx3Type = typeof(IPCB_Board).Assembly.GetType("RT_PCB.IPCB_BoardEx3", throwOnError: false);
            if (boardEx3Type == null || !boardEx3Type.IsInstanceOfType(board))
            {
                return null;
            }

            MethodInfo? getCurrent = boardEx3Type.GetMethod("GetCurrentConnectivityGraph", Type.EmptyTypes);
            if (getCurrent?.Invoke(board, null) is IPCB_ConnectivityGraph current)
            {
                return current;
            }

            MethodInfo? createNew = boardEx3Type.GetMethod("CreateNewConnectivityGraph", Type.EmptyTypes);
            return createNew?.Invoke(board, null) as IPCB_ConnectivityGraph;
        }
        catch
        {
            return null;
        }
    }

    /// <summary>
    /// Returns true when the PCB document is in read-only mode or board-locked via <c>IPCB_BoardEx</c>.
    /// </summary>
    internal static bool IsBoardReadOnlyOrLocked(IPCB_Board board)
    {
        try
        {
            return board is IPCB_BoardEx ex && (ex.IsReadOnly() || ex.GetState_IsLocked());
        }
        catch
        {
            return false;
        }
    }

    /// <summary>Reads <c>IPCB_BoardEx.SelectedObjects_GetFilterDisabled()</c> if available.</summary>
    internal static bool? TryGetSelectionFilterDisabled(IPCB_Board board)
    {
        try
        {
            return board is IPCB_BoardEx ex ? ex.SelectedObjects_GetFilterDisabled() : null;
        }
        catch
        {
            return null;
        }
    }

    /// <summary>Sets <c>IPCB_BoardEx.SelectedObjects_SetFilterDisabled(disabled)</c> if available.</summary>
    internal static void TrySetSelectionFilterDisabled(IPCB_Board board, bool disabled)
    {
        try
        {
            if (board is IPCB_BoardEx ex)
            {
                ex.SelectedObjects_SetFilterDisabled(disabled);
            }
        }
        catch
        {
            // Non-fatal on builds without IPCB_BoardEx selection-filter toggle.
        }
    }

    /// <summary>Returns true when Altium or its PCB server module reports an active interactive process depth &gt; 0.</summary>
    internal static bool HasRunningInteractiveProcess(IClient client)
    {
        try
        {
            if ((client.GetProcessControl()?.GetProcessDepth() ?? 0) > 0)
            {
                return true;
            }

            if ((client.GetServerModuleByName("PCB")?.GetProcessControl()?.GetProcessDepth() ?? 0) > 0)
            {
                return true;
            }

            return false;
        }
        catch
        {
            return false;
        }
    }

    // --- PCB design rule compatibility shims (AD25.8 vs Altium 26.1+) ---

    /// <summary>Reads <c>IPCB_ComponentClearanceConstraint.GetState_HorizontalGap</c> (Altium 26+; null on AD25.8).</summary>
    internal static int? TryGetComponentClearanceHorizontalGap(IPCB_ComponentClearanceConstraint rule)
    {
        try
        {
            MethodInfo? m = typeof(IPCB_ComponentClearanceConstraint).GetMethod("GetState_HorizontalGap", Type.EmptyTypes);
            if (m != null && m.Invoke(rule, null) is object v)
            {
                return Convert.ToInt32(v, CultureInfo.InvariantCulture);
            }
        }
        catch
        {
            // Absent on AD25.8.
        }

        return null;
    }

    /// <summary>Sets <c>IPCB_ComponentClearanceConstraint.SetState_HorizontalGap</c> (Altium 26.1+; returns false on AD25.8).</summary>
    internal static bool TrySetComponentClearanceHorizontalGap(IPCB_ComponentClearanceConstraint rule, int coord)
    {
        try
        {
            MethodInfo? m = typeof(IPCB_ComponentClearanceConstraint).GetMethod("SetState_HorizontalGap", new[] { typeof(int) });
            if (m != null)
            {
                m.Invoke(rule, new object[] { coord });
                return true;
            }
        }
        catch
        {
            // Absent on AD25.8.
        }

        return false;
    }

    /// <summary>Reads <c>IPCB_ReturnPathRule.GetState_ReferenceNet</c> (Altium 26.12+; null on AD25.8 and Altium 26.1).</summary>
    internal static string? TryGetReturnPathReferenceNet(IPCB_ReturnPathRule rule)
    {
        try
        {
            MethodInfo? m = typeof(IPCB_ReturnPathRule).GetMethod("GetState_ReferenceNet", Type.EmptyTypes);
            return m?.Invoke(rule, null) as string;
        }
        catch
        {
            return null;
        }
    }

    /// <summary>Sets <c>IPCB_ReturnPathRule.SetState_ReferenceNet</c> (Altium 26.12+; returns false on AD25.8 and Altium 26.1).</summary>
    internal static bool TrySetReturnPathReferenceNet(IPCB_ReturnPathRule rule, string value)
    {
        try
        {
            MethodInfo? m = typeof(IPCB_ReturnPathRule).GetMethod("SetState_ReferenceNet", new[] { typeof(string) });
            if (m != null)
            {
                m.Invoke(rule, new object[] { value });
                return true;
            }
        }
        catch
        {
            // Absent on AD25.8 and Altium 26.1.
        }

        return false;
    }

    /// <summary>Reads <c>IPCB_ReturnPathRule.GetState_ReferenceNetKind</c> as string (Altium 26.12+; null on AD25.8 and Altium 26.1).</summary>
    internal static string? TryGetReturnPathReferenceNetKind(IPCB_ReturnPathRule rule)
    {
        try
        {
            MethodInfo? m = typeof(IPCB_ReturnPathRule).GetMethod("GetState_ReferenceNetKind", Type.EmptyTypes);
            return m?.Invoke(rule, null)?.ToString();
        }
        catch
        {
            return null;
        }
    }

    /// <summary>Sets <c>IPCB_ReturnPathRule.SetState_ReferenceNetKind</c> by enum name (Altium 26.12+; returns false on AD25.8 and Altium 26.1).</summary>
    internal static bool TrySetReturnPathReferenceNetKind(IPCB_ReturnPathRule rule, string canonicalKind)
    {
        try
        {
            MethodInfo? m = typeof(IPCB_ReturnPathRule).GetMethod("SetState_ReferenceNetKind");
            ParameterInfo[]? ps = m?.GetParameters();
            if (m != null && ps is { Length: 1 } && ps[0].ParameterType.IsEnum)
            {
                string enumName = canonicalKind == "NET_CLASS" ? "eReferenceNetKind_NetClass" : "eReferenceNetKind_Net";
                object parsed = Enum.Parse(ps[0].ParameterType, enumName, ignoreCase: true);
                m.Invoke(rule, new[] { parsed });
                return true;
            }
        }
        catch
        {
            // Absent on AD25.8 and Altium 26.1.
        }

        return false;
    }

    /// <summary>
    /// Sets a rule's 1-based priority using <c>IPCB_RuleManager</c> when the board implements it,
    /// falling back to <c>IPCB_Rule1.SetState_Priority</c>. When <paramref name="sortAfter"/> is
    /// false (for batch reordering), callers must invoke <see cref="TrySortRulesByPriority"/> once
    /// after updating all rules of the kind.
    /// </summary>
    internal static bool TrySetRulePriority(IPCB_Board board, IPCB_Rule rule, ushort priority, bool sortAfter = true)
    {
        bool applied = false;
        try
        {
            if (board is IPCB_RuleManager mgr)
            {
                mgr.SetRulePriority(rule, priority);
                if (sortAfter)
                {
                    mgr.UpdateRulePrioritiesByRuleKind(rule.GetState_RuleKind());
                }

                applied = true;
            }
        }
        catch
        {
            // Fall through to IPCB_Rule1.
        }

        if (!applied)
        {
            try
            {
                if (rule is IPCB_Rule1 rule1)
                {
                    rule1.SetState_Priority(priority);
                    applied = true;
                }
            }
            catch
            {
                // Best-effort.
            }
        }

        if (sortAfter)
        {
            TrySortRulesByPriority(board, rule.GetState_RuleKind());
        }

        return applied;
    }

    /// <summary>Re-sorts and normalizes board rule priorities via <c>IPCB_RuleManager</c> and <c>IPCB_BoardEx</c>.</summary>
    internal static void TrySortRulesByPriority(IPCB_Board board, TRuleKind kind)
    {
        try
        {
            if (board is IPCB_RuleManager mgr)
            {
                mgr.UpdateRulePrioritiesByRuleKind(kind);
            }
        }
        catch
        {
            // Non-fatal.
        }

        try
        {
            if (board is IPCB_BoardEx ex)
            {
                ex.SortRulesByPriority();
            }
        }
        catch
        {
            // Non-fatal.
        }
    }

    /// <summary>Validates an Altium rule scope query expression via <c>IPCB_Rule1.CheckExpression</c>.</summary>
    internal static bool? TryCheckRuleScopeExpression(IPCB_Rule rule, string expression)
    {
        if (Rule1CheckExpressionMethod == null)
        {
            return null;
        }

        try
        {
            if (rule is IPCB_Rule1 rule1 &&
                Rule1CheckExpressionMethod.Invoke(rule1, new object[] { expression }) is bool ok)
            {
                return ok;
            }
        }
        catch
        {
            // Unavailable on this rule subtype or Altium release.
        }

        return null;
    }

    // --- PCB board union enumeration & member count (GetAllUnions / GetAllObjectsInUnion added in AD25; AD24 uses GetState_UnionCount / GetState_Unions) ---

    /// <summary>
    /// Enumerates all unions on <paramref name="board"/>. Uses <c>IPCB_BoardUnionManager2.GetAllUnions()</c>
    /// when available (AD25+) and falls back to <c>IPCB_BoardUnionManager.GetState_UnionCount()</c> /
    /// <c>GetState_Unions(i)</c> on AD24. Returns <c>false</c> when the board exposes no union manager.
    /// </summary>
    internal static bool TryEnumerateBoardUnions(
        IPCB_Board board,
        out List<IPCB_Union> unions,
        ReadWarnings? warnings = null)
    {
        unions = new List<IPCB_Union>();

        if (UnionManagerGetAllUnionsMethod != null && board is IPCB_BoardUnionManager2 manager2)
        {
            object? list = RunUnionStep(
                warnings,
                () => InvokeUnwrapped(UnionManagerGetAllUnionsMethod, manager2, null),
                null,
                "board unions");
            if (list == null)
            {
                return true;
            }

            Type listType = UnionManagerGetAllUnionsMethod.ReturnType;
            MethodInfo? getCount = listType.GetMethod("GetCount", Type.EmptyTypes);
            MethodInfo? getItem = listType.GetMethod("Get", new[] { typeof(int) });
            if (getCount != null && getItem != null)
            {
                int count = RunUnionStep(
                    warnings,
                    () => Convert.ToInt32(InvokeUnwrapped(getCount, list, null) ?? 0, CultureInfo.InvariantCulture),
                    0,
                    "board union count");
                for (int i = 0; i < count; i++)
                {
                    int captured = i;
                    IPCB_Union? union = RunUnionStep(
                        warnings,
                        () => InvokeUnwrapped(getItem, list, new object[] { captured }) as IPCB_Union,
                        null,
                        "board union " + captured);
                    if (union != null)
                    {
                        unions.Add(union);
                    }
                }

                return true;
            }
        }

        if (board is not IPCB_BoardUnionManager manager)
        {
            return false;
        }

        int legacyCount = RunUnionStep(warnings, () => manager.GetState_UnionCount(), 0, "board union count");
        for (int i = 0; i < legacyCount; i++)
        {
            int captured = i;
            IPCB_Union? union = RunUnionStep(
                warnings,
                () => manager.GetState_Unions(captured),
                null,
                "board union " + captured);
            if (union != null)
            {
                unions.Add(union);
            }
        }

        return true;
    }

    /// <summary>
    /// Queries <c>IPCB_BoardUnionManager2.GetAllObjectsInUnion(unionIndex).GetCount()</c> on AD25+;
    /// returns <c>null</c> on AD24 where the method is absent.
    /// </summary>
    internal static int? TryGetUnionMemberCount(IPCB_Board board, int unionIndex)
    {
        if (UnionManagerGetAllObjectsInUnionMethod == null || board is not IPCB_BoardUnionManager2 manager2)
        {
            return null;
        }

        try
        {
            object? list = InvokeUnwrapped(UnionManagerGetAllObjectsInUnionMethod, manager2, new object[] { unionIndex });
            if (list == null)
            {
                return null;
            }

            MethodInfo? getCount = UnionManagerGetAllObjectsInUnionMethod.ReturnType.GetMethod("GetCount", Type.EmptyTypes);
            if (getCount != null && InvokeUnwrapped(getCount, list, null) is object value)
            {
                return Convert.ToInt32(value, CultureInfo.InvariantCulture);
            }
        }
        catch
        {
            // Unavailable on this Altium release.
        }

        return null;
    }

    // --- PCB Z-axis clearance rule (IPCB_ZAxisClearanceRule / eRule_ZAxisClearance added in AD25; absent on AD24) ---

    internal static bool TryGetZAxisClearanceRuleKind(out TRuleKind kind)
    {
        if (ZAxisClearanceRuleKind is TRuleKind k)
        {
            kind = k;
            return true;
        }

        kind = default;
        return false;
    }

    internal static bool IsZAxisClearanceRuleKind(TRuleKind kind)
        => ZAxisClearanceRuleKind is TRuleKind k && kind == k;

    internal static bool IsZAxisClearanceRule(IPCB_Rule rule)
    {
        if (ZAxisClearanceRuleType == null)
        {
            return false;
        }

        try
        {
            return ZAxisClearanceRuleType.IsInstanceOfType(rule);
        }
        catch
        {
            return false;
        }
    }

    internal static bool TryGetZAxisClearance(IPCB_Rule rule, out int coord)
    {
        coord = 0;
        if (ZAxisClearanceRuleType == null || !IsZAxisClearanceRule(rule))
        {
            return false;
        }

        int? value = TryInvokeInt32(ZAxisClearanceRuleType, rule, "GetState_ZAxisClearance");
        if (value is int v)
        {
            coord = v;
            return true;
        }

        return false;
    }

    internal static bool TrySetZAxisClearance(IPCB_Rule rule, int coord)
    {
        if (ZAxisClearanceRuleType == null || !IsZAxisClearanceRule(rule))
        {
            return false;
        }

        try
        {
            MethodInfo? m = ZAxisClearanceRuleType.GetMethod("SetState_ZAxisClearance", new[] { typeof(int) });
            if (m == null)
            {
                return false;
            }

            InvokeUnwrapped(m, rule, new object[] { coord });
            return true;
        }
        catch
        {
            return false;
        }
    }

    // --- Git VCS local repo update check (GetLocalRepoNeedsUpdate added in AD25; absent on AD24) ---

    internal static bool TryGetGitLocalRepoNeedsUpdate(RT_VcsInterfaces.IGitVcsProject gitProject)
    {
        if (GitLocalRepoNeedsUpdateMethod == null)
        {
            return false;
        }

        try
        {
            if (InvokeUnwrapped(GitLocalRepoNeedsUpdateMethod, gitProject, null) is bool value)
            {
                return value;
            }
        }
        catch
        {
            // Unavailable on this VCS provider or Altium release.
        }

        return false;
    }

    private static T RunUnionStep<T>(ReadWarnings? warnings, Func<T> action, T fallback, string label)
    {
        if (warnings != null)
        {
            return warnings.Try(action, fallback, label);
        }

        try
        {
            return action();
        }
        catch
        {
            return fallback;
        }
    }

    private static object? InvokeUnwrapped(MethodInfo method, object? target, object?[]? args)
    {
        try
        {
            return method.Invoke(target, args);
        }
        catch (TargetInvocationException tie) when (tie.InnerException != null)
        {
            System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(tie.InnerException).Throw();
            throw;
        }
    }

    /// <summary>Exports an Altium rule's native pipe-delimited parameter string via <c>Export_ToParameters</c>.</summary>
    internal static string? TryExportRuleParameters(IPCB_Rule rule)
    {
        try
        {
            int capacity = 16384;
            try
            {
                int needed = rule.RequiredParamterSpace();
                if (needed > 0) capacity = Math.Max(capacity, needed + 4096);
            }
            catch
            {
                // Fall back to default 16 KB buffer.
            }

            var sb = new StringBuilder(capacity);
            rule.Export_ToParameters(sb);
            string text = sb.ToString();
            if (text.Length > 0)
            {
                return text;
            }
        }
        catch
        {
            // Fall back to IPCB_Rule1.GetState_Data.
        }

        try
        {
            if (rule is IPCB_Rule1 rule1)
            {
                return rule1.GetState_Data();
            }
        }
        catch
        {
            // Unavailable.
        }

        return null;
    }

    /// <summary>Imports a pipe-delimited parameter string into a rule via <c>IPCB_Rule1.Import_FromParameters</c>.</summary>
    internal static bool TryImportRuleParameters(IPCB_Rule rule, string parameterString)
    {
        try
        {
            if (rule is IPCB_Rule1 rule1)
            {
                var sb = new StringBuilder(parameterString);
                rule1.Import_FromParameters(sb);
                return true;
            }
        }
        catch (Exception ex)
        {
            ModuleLog.Info("TryImportRuleParameters failed on " + (rule.GetState_Name() ?? rule.GetState_RuleKind().ToString()) + ": " + ex.Message);
        }

        return false;
    }

    /// <summary>Refreshes board class caches after creating/updating/deleting PCB object classes.</summary>
    internal static void TryCacheClassesIntoNetsAndComponents(IPCB_Board board)
    {
        try
        {
            if (board is IPCB_Board2 board2)
            {
                board2.CacheClassesIntoNetsAndComponents();
            }
        }
        catch
        {
            // Non-fatal.
        }
    }

    // --- Shared low-level helpers ---

    private static bool? TryInvokeBool(object target, string methodName)
    {
        try
        {
            MethodInfo? m = target.GetType().GetMethod(methodName, Type.EmptyTypes);
            if (m != null && m.Invoke(target, null) is bool b) return b;
        }
        catch
        {
            // Absent on older AD builds.
        }

        return null;
    }

    private static string? TryInvokeString(object target, string methodName)
    {
        try
        {
            MethodInfo? m = target.GetType().GetMethod(methodName, Type.EmptyTypes);
            return m?.Invoke(target, null) as string;
        }
        catch
        {
            return null;
        }
    }

    private static int? TryInvokeInt32(Type interfaceType, object target, string methodName)
    {
        try
        {
            MethodInfo? m = interfaceType.GetMethod(methodName, Type.EmptyTypes);
            if (m != null && m.Invoke(target, null) is object v)
            {
                return Convert.ToInt32(v, CultureInfo.InvariantCulture);
            }
        }
        catch
        {
            // Absent on older AD builds.
        }

        return null;
    }

    private static void TryInvokeVoid(Type interfaceType, object target, string methodName, int arg)
    {
        try
        {
            MethodInfo? m = interfaceType.GetMethod(methodName, new[] { typeof(int) });
            m?.Invoke(target, new object[] { arg });
        }
        catch
        {
            // Absent on older AD builds.
        }
    }

    private static int? TryInvokeInt32(object target, string methodName)
    {
        try
        {
            MethodInfo? m = target.GetType().GetMethod(methodName, Type.EmptyTypes);
            if (m != null && m.Invoke(target, null) is object v)
            {
                return Convert.ToInt32(v, CultureInfo.InvariantCulture);
            }
        }
        catch
        {
            // Absent on older AD builds.
        }

        return null;
    }

    private static long TryInvokeInt64(object target, string methodName, long fallback)
    {
        try
        {
            MethodInfo? m = target.GetType().GetMethod(methodName, Type.EmptyTypes);
            if (m != null && m.Invoke(target, null) is object v)
            {
                return Convert.ToInt64(v, CultureInfo.InvariantCulture);
            }
        }
        catch
        {
            // Absent on older AD builds.
        }

        return fallback;
    }

    // =========================================================================
    // Layer Stack Manager, Controlled Impedance, Simbeor & Material Library
    // (AD25.8 / Altium 26.1 / Altium 26.12 cross-version & dual-LSM shims)
    // =========================================================================

    /// <summary>
    /// Reads <c>IPCB_DrillLayerPair.GetProperty_ViaType()</c> (added in Altium 26.12; absent on AD25.8 &amp; Altium 26.1).
    /// </summary>
    internal static string? TryGetDrillPairViaType(IPCB_DrillLayerPair dp)
    {
        try
        {
            MethodInfo? m = typeof(IPCB_DrillLayerPair).GetMethod("GetProperty_ViaType", Type.EmptyTypes);
            return m?.Invoke(dp, null)?.ToString();
        }
        catch
        {
            return null;
        }
    }

    /// <summary>
    /// Reads the substack IDs associated with a drill layer pair using Altium 26.1+
    /// <c>Stacks_Count</c>/<c>Stacks_Item</c>, falling back to <c>Substacks_ToString()</c> on AD25.8.
    /// </summary>
    internal static List<string> GetDrillPairSubstacks(IPCB_DrillLayerPair dp)
    {
        var result = new List<string>();
        try
        {
            MethodInfo? countM = typeof(IPCB_DrillLayerPair).GetMethod("Stacks_Count", Type.EmptyTypes);
            MethodInfo? itemM = typeof(IPCB_DrillLayerPair).GetMethod("Stacks_Item", new[] { typeof(int) });
            if (countM != null && itemM != null && countM.Invoke(dp, null) is int count && count > 0)
            {
                for (int i = 0; i < count; i++)
                {
                    if (itemM.Invoke(dp, new object[] { i }) is string s && !string.IsNullOrWhiteSpace(s))
                    {
                        result.Add(s.Trim());
                    }
                }

                return result;
            }
        }
        catch
        {
            // Fall through to AD25.8 Substacks_ToString().
        }

        try
        {
            string? raw = dp.Substacks_ToString();
            if (!string.IsNullOrWhiteSpace(raw))
            {
                foreach (string part in raw.Split(new[] { ',', ';', '|' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    string trimmed = part.Trim();
                    if (trimmed.Length > 0) result.Add(trimmed);
                }
            }
        }
        catch
        {
            // Ignore when unavailable.
        }

        return result;
    }

    /// <summary>
    /// Reads pin descriptor strings for a PCB pin-pair using <c>GetState_PinsCount()</c>
    /// and <c>GetState_PinDescriptorString(i)</c> (present on AD25.8, Altium 26.1, and Altium 26.12).
    /// </summary>
    internal static List<string> GetPinPairDescriptors(IPCB_PinPair pp)
    {
        var pins = new List<string>();
        try
        {
            int count = pp.GetState_PinsCount();
            for (int i = 0; i < count; i++)
            {
                string? desc = pp.GetState_PinDescriptorString(i);
                if (!string.IsNullOrWhiteSpace(desc))
                {
                    pins.Add(desc.Trim());
                }
            }
        }
        catch
        {
            // Leave empty when unavailable.
        }

        return pins;
    }

    /// <summary>
    /// Starts (if needed) and acquires Altium's <c>LayerStackManager</c> server module as
    /// <see cref="ILayerStackManager"/> (present in <c>Altium.Edp.Interfaces</c> on AD25.8, Altium 26.1, and Altium 26.12).
    /// </summary>
    internal static ILayerStackManager? TryGetLayerStackManager(IClient client, out string? error)
    {
        error = null;
        try
        {
            object? mod = client.GetServerModuleByName("LayerStackManager");
            if (mod == null)
            {
                client.StartServer("LayerStackManager");
                mod = client.GetServerModuleByName("LayerStackManager");
            }

            if (mod is ILayerStackManager lsm)
            {
                return lsm;
            }

            error = "Altium's LayerStackManager server module did not expose ILayerStackManager.";
            return null;
        }
        catch (Exception ex)
        {
            error = "Could not acquire Altium LayerStackManager: " + (ex.InnerException?.Message ?? ex.Message);
            return null;
        }
    }

    /// <summary>
    /// Opens a headless <see cref="ILayerStackDocument"/> bound to <paramref name="board"/>
    /// (preserving GUIDs and without opening any GUI tab), or a detached document when <paramref name="board"/> is null.
    /// </summary>
    internal static ILayerStackDocument? TryOpenLsmDocument(IClient client, IPCB_Board? board, out string? error)
    {
        ILayerStackManager? lsm = TryGetLayerStackManager(client, out error);
        if (lsm == null) return null;

        try
        {
            ILayerStackDocument? doc = board != null ? lsm.OpenDocumentFromPcb(board) : lsm.CreateDocument();
            if (doc == null)
            {
                error = "LayerStackManager returned a null ILayerStackDocument.";
            }

            return doc;
        }
        catch (Exception ex)
        {
            error = "Could not open LayerStackManager document: " + (ex.InnerException?.Message ?? ex.Message);
            return null;
        }
    }

    /// <summary>
    /// Extracts the backing <c>IStackupDocumentInternal</c> from a live <see cref="ILayerStackDocument"/>
    /// regardless of whether Altium loaded <c>System\LayerStackManager\</c> or <c>System\LayerStackManager2\</c>.
    /// </summary>
    internal static object? TryGetInnerStackupDocument(ILayerStackDocument doc)
    {
        try
        {
            Type t = doc.GetType();
            PropertyInfo? prop = t.GetProperty("Document", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (prop != null)
            {
                object? val = prop.GetValue(doc);
                if (val != null) return val;
            }

            FieldInfo? field = t.GetField("document", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            return field?.GetValue(doc);
        }
        catch
        {
            return null;
        }
    }

    /// <summary>
    /// Cross-ABI reader for <c>HasValue</c> on <see cref="TLsmSdkNullableDouble"/>,
    /// <see cref="TLsmSdkLengthValue"/>, and <see cref="TLsmSdkMassValue"/>.
    /// Avoids emitting direct <c>ldfld HasValue</c> or <c>call get_HasValue</c> IL, which changed
    /// ABI between Altium 26.1–26.5 (<c>public bool HasValue</c>) and Altium 26.9+ (<c>private byte hasValueByteValue</c> + <c>ref bool HasValue</c>).
    /// </summary>
    internal static bool GetLsmStructHasValue(object boxedStruct)
    {
        try
        {
            Type t = boxedStruct.GetType();
            FieldInfo? fBool = t.GetField("HasValue", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (fBool != null && fBool.GetValue(boxedStruct) is bool b) return b;

            FieldInfo? fByte = t.GetField("hasValueByteValue", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (fByte != null && fByte.GetValue(boxedStruct) is byte by) return by != 0;

            PropertyInfo? prop = t.GetProperty("HasValue", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (prop != null && prop.GetValue(boxedStruct) is bool pb) return pb;
        }
        catch
        {
            // Treat unreadable struct as absent.
        }

        return false;
    }

    private static void SetLsmStructHasValue(object boxedStruct, bool hasValue)
    {
        Type t = boxedStruct.GetType();
        FieldInfo? fBool = t.GetField("HasValue", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
        if (fBool != null && fBool.FieldType == typeof(bool))
        {
            fBool.SetValue(boxedStruct, hasValue);
            return;
        }

        FieldInfo? fByte = t.GetField("hasValueByteValue", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
        if (fByte != null && fByte.FieldType == typeof(byte))
        {
            fByte.SetValue(boxedStruct, hasValue ? (byte)1 : (byte)0);
        }
    }

    internal static double? TryReadLsmNullableDouble(TLsmSdkNullableDouble v)
        => GetLsmStructHasValue(v) && LayerStackHelpers.IsFinite(v.Value) ? v.Value : null;

    internal static double? TryReadLsmLengthMm(TLsmSdkLengthValue v)
    {
        if (!GetLsmStructHasValue(v) || !LayerStackHelpers.IsFinite(v.Value)) return null;
        return v.LengthUnit switch
        {
            TLsmSdkLengthUnit.LsmSdkLengthUnit_Millimeters => v.Value,
            TLsmSdkLengthUnit.LsmSdkLengthUnit_Mils => v.Value * LayerStackHelpers.MmPerMil,
            TLsmSdkLengthUnit.LsmSdkLengthUnit_Inches => v.Value * 25.4,
            TLsmSdkLengthUnit.LsmSdkLengthUnit_Centimeters => v.Value * 10.0,
            TLsmSdkLengthUnit.LsmSdkLengthUnit_Meters => v.Value * 1000.0,
            _ => v.Value,
        };
    }

    internal static double? TryReadLsmWeightOz(TLsmSdkMassValue v)
    {
        if (!GetLsmStructHasValue(v) || v.Value <= 0 || !LayerStackHelpers.IsFinite(v.Value)) return null;
        return v.MassUnit switch
        {
            TLsmSdkMassUnit.LsmSdkMassUnit_Ounce => v.Value,
            TLsmSdkMassUnit.LsmSdkMassUnit_Gram => v.Value / 28.349523125,
            TLsmSdkMassUnit.LsmSdkMassUnit_Kilogram => v.Value * 35.27396195,
            TLsmSdkMassUnit.LsmSdkMassUnit_Pound => v.Value * 16.0,
            _ => v.Value,
        };
    }

    internal static TLsmSdkNullableDouble MakeLsmNullableDouble(double value)
    {
        object boxed = new TLsmSdkNullableDouble { Value = value };
        SetLsmStructHasValue(boxed, true);
        return (TLsmSdkNullableDouble)boxed;
    }

    internal static TLsmSdkLengthValue MakeLsmLengthValue(double val, LengthUnit unit)
    {
        object boxed = unit switch
        {
            LengthUnit.Mm => new TLsmSdkLengthValue { Value = val, LengthUnit = TLsmSdkLengthUnit.LsmSdkLengthUnit_Millimeters },
            LengthUnit.Nm => new TLsmSdkLengthValue { Value = val / LayerStackHelpers.NmPerMm, LengthUnit = TLsmSdkLengthUnit.LsmSdkLengthUnit_Millimeters },
            _ => new TLsmSdkLengthValue { Value = val, LengthUnit = TLsmSdkLengthUnit.LsmSdkLengthUnit_Mils },
        };
        SetLsmStructHasValue(boxed, true);
        return (TLsmSdkLengthValue)boxed;
    }

    internal static TLsmSdkMassValue MakeLsmMassValue(double oz)
    {
        object boxed = new TLsmSdkMassValue { Value = oz, MassUnit = TLsmSdkMassUnit.LsmSdkMassUnit_Ounce };
        SetLsmStructHasValue(boxed, true);
        return (TLsmSdkMassValue)boxed;
    }

    /// <summary>
    /// Runs <c>doc.ApplyToPcb(boardPath)</c> with export pre-validation (via <c>PcbStackupExporter.ValidateExportErrors()</c>)
    /// and interactive message/dialog factories suppressed so export validation errors return structured diagnostics
    /// instead of silently aborting or popping a blocking modal dialog.
    /// </summary>
    internal static bool TryApplyLsmDocumentToPcbNonModal(
        ILayerStackDocument doc,
        string boardPath,
        out List<string> validationErrors,
        out string? error)
    {
        validationErrors = new List<string>();
        error = null;

        object? innerDoc = TryGetInnerStackupDocument(doc);
        object? savedExternalFactory = null;
        MethodInfo? setExternalFactory = null;
        object? dataProvider = null;
        PropertyInfo? providerFactoryProp = null;
        FieldInfo? providerFactoryField = null;
        object? savedProviderFactory = null;

        try
        {
            if (innerDoc != null)
            {
                // 1. Pre-check LSM document validation result.
                try
                {
                    object? valRes = InvokeGetter(innerDoc, "ValidationResult", "GetValidationResult");
                    CollectValidationErrors(valRes, validationErrors);
                }
                catch { }

                // 2. Pre-run PcbStackupExporter.ValidateExportErrors() so PCB export errors never silently abort ApplyToPcb.
                dataProvider = InvokeGetter(innerDoc, "DocumentDataProvider");
                if (dataProvider != null)
                {
                    try
                    {
                        Type dpType = dataProvider.GetType();
                        Type? exporterType = dpType.Assembly.GetType("Altium.LayerStackManager.Module.PcbIntegration.PcbStackupExporter", throwOnError: false);
                        if (exporterType != null)
                        {
                            object? pcbServer = InvokeGetter(dataProvider, "PcbServer", "GetPcbServer");
                            object? pcbBoard = InvokeGetter(dataProvider, "PcbBoard", "GetPcbBoard");
                            object? lsm = InvokeGetter(innerDoc, "LayerStackManager");
                            object? serializer = lsm != null ? FindMethodInHierarchy(lsm.GetType(), "GetDocumentDataSerializer", 0)?.Invoke(lsm, null) : null;
                            if (pcbServer != null && pcbBoard != null && serializer != null)
                            {
                                ConstructorInfo? ctor = exporterType.GetConstructors(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                                    .FirstOrDefault(c => c.GetParameters().Length == 4);
                                if (ctor != null)
                                {
                                    object exporter = ctor.Invoke(new[] { pcbServer, pcbBoard, innerDoc, serializer });
                                    MethodInfo? valM = FindMethodInHierarchy(exporterType, "ValidateExportErrors", 0);
                                    object? expValRes = valM?.Invoke(exporter, null);
                                    CollectValidationErrors(expValRes, validationErrors);
                                }
                            }
                        }
                    }
                    catch { }
                }

                // 3. Suppress external & provider interactive process factories so no modal dialog can appear.
                savedExternalFactory = InvokeGetter(innerDoc, "ExternalInteractiveProcessFactory");
                setExternalFactory = FindMethodInHierarchy(innerDoc.GetType(), "SetExternalInteractiveProcessFactory", 1);
                if (setExternalFactory != null)
                {
                    try { setExternalFactory.Invoke(innerDoc, new object?[] { null }); } catch { }
                }

                if (dataProvider != null)
                {
                    Type dpType = dataProvider.GetType();
                    providerFactoryProp = FindPropertyInHierarchy(dpType, "InteractiveProcessFactory");
                    if (providerFactoryProp != null && providerFactoryProp.CanWrite)
                    {
                        savedProviderFactory = providerFactoryProp.GetValue(dataProvider);
                        try { providerFactoryProp.SetValue(dataProvider, null); } catch { }
                    }
                    else
                    {
                        providerFactoryField = FindFieldInHierarchy(dpType, "interactiveProcessFactory")
                            ?? FindFieldInHierarchy(dpType, "<InteractiveProcessFactory>k__BackingField");
                        if (providerFactoryField != null)
                        {
                            savedProviderFactory = providerFactoryField.GetValue(dataProvider);
                            try { providerFactoryField.SetValue(dataProvider, null); } catch { }
                        }
                    }
                }
            }

            if (validationErrors.Count > 0)
            {
                error = "Layer Stack Manager validation failed: " + string.Join("; ", validationErrors);
                return false;
            }

            doc.ApplyToPcb(boardPath);
            return true;
        }
        catch (Exception ex)
        {
            error = "ApplyToPcb failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
        finally
        {
            if (setExternalFactory != null && innerDoc != null)
            {
                try { setExternalFactory.Invoke(innerDoc, new[] { savedExternalFactory }); } catch { }
            }

            if (dataProvider != null && savedProviderFactory != null)
            {
                try
                {
                    if (providerFactoryProp != null && providerFactoryProp.CanWrite)
                    {
                        providerFactoryProp.SetValue(dataProvider, savedProviderFactory);
                    }
                    else if (providerFactoryField != null)
                    {
                        providerFactoryField.SetValue(dataProvider, savedProviderFactory);
                    }
                }
                catch { }
            }
        }
    }

    // --- Bypass Altium's broken Sdk*EditorExportAdapter Update* casts by invoking innerDoc.DocumentEditor directly ---

    internal static bool TryLsmCommitLayerAdapter(object innerDoc, ILsmSdkLayer2 layerAdapter, Guid stackGuid, out string? error)
    {
        error = null;
        try
        {
            object? sourceObj = InvokeGetter(layerAdapter, "SourceObject");
            if (sourceObj == null)
            {
                error = "Could not unwrap underlying ILayerData from SDK layer adapter.";
                return false;
            }

            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? layerEditor = InvokeGetter(editor, "LayerEditor");
            MethodInfo? updM = layerEditor != null ? FindMethodInHierarchy(layerEditor.GetType(), "UpdateLayer", 3) : null;
            if (layerEditor == null || updM == null)
            {
                error = "UpdateLayer(ILayerData, Guid, Action<EditorSettings>) not found on ILayerEditor.";
                return false;
            }

            object dto = CloneLayerDataDto(sourceObj, updM.GetParameters()[0].ParameterType.Assembly);
            updM.Invoke(layerEditor, new object?[] { dto, stackGuid, null });
            return true;
        }
        catch (Exception ex)
        {
            error = "UpdateLayer failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static bool TryLsmCommitStackupAdapter(object innerDoc, ILsmSdkStackup stackupAdapter, int? symmetryOptionCode, out string? error)
    {
        error = null;
        try
        {
            object? sourceObj = InvokeGetter(stackupAdapter, "SourceObject");
            if (sourceObj == null)
            {
                error = "Could not unwrap underlying IStackupData from SDK stackup adapter.";
                return false;
            }

            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? stEditor = InvokeGetter(editor, "StackupEditor");
            if (stEditor == null)
            {
                error = "StackupEditor not found on IStackupDocumentEditor.";
                return false;
            }

            MethodInfo? canUpd = FindMethodInHierarchy(stEditor.GetType(), "CanUpdateStackup", 1);
            MethodInfo? updM = FindMethodInHierarchy(stEditor.GetType(), "UpdateStackup", 1);
            if (updM == null)
            {
                error = "UpdateStackup not found on IStackupEditor.";
                return false;
            }

            object dto = CloneStackupDataDto(sourceObj, updM.GetParameters()[0].ParameterType.Assembly);
            if (canUpd != null && canUpd.Invoke(stEditor, new[] { dto }) is bool can && !can)
            {
                error = "Altium Layer Stack Manager refused updating stackup settings.";
                return false;
            }

            updM.Invoke(stEditor, new[] { dto });

            if (symmetryOptionCode.HasValue)
            {
                MethodInfo? symM = FindMethodInHierarchy(stEditor.GetType(), "MakeStackupSymmetric", 2);
                if (symM != null)
                {
                    Type optEnum = symM.GetParameters()[1].ParameterType;
                    symM.Invoke(stEditor, new[] { dto, Enum.ToObject(optEnum, symmetryOptionCode.Value) });
                }
            }

            return true;
        }
        catch (Exception ex)
        {
            error = "UpdateStackup failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static bool TryLsmCommitSubstackAdapter(object innerDoc, ILsmSdkLayerStack subStackAdapter, out string? error)
    {
        error = null;
        try
        {
            object? sourceObj = InvokeGetter(subStackAdapter, "SourceObject");
            if (sourceObj == null)
            {
                error = "Could not unwrap underlying ILayerStackData from SDK substack adapter.";
                return false;
            }

            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? stEditor = InvokeGetter(editor, "StackEditor");
            if (stEditor == null)
            {
                error = "StackEditor not found on IStackupDocumentEditor.";
                return false;
            }

            MethodInfo? canUpd = FindMethodInHierarchy(stEditor.GetType(), "CanUpdateStack", 1);
            MethodInfo? updM = FindMethodInHierarchy(stEditor.GetType(), "UpdateStack", 1);
            if (updM == null)
            {
                error = "UpdateStack not found on IStackEditor.";
                return false;
            }

            object dto = CloneLayerStackDataDto(sourceObj, updM.GetParameters()[0].ParameterType.Assembly);
            if (canUpd != null && canUpd.Invoke(stEditor, new[] { dto }) is bool can && !can)
            {
                error = "Altium Layer Stack Manager refused updating substack.";
                return false;
            }

            updM.Invoke(stEditor, new[] { dto });
            return true;
        }
        catch (Exception ex)
        {
            error = "UpdateStack failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    private static object CloneStackupDataDto(object sourceObj, Assembly absAsm)
    {
        Type? dtoType = absAsm.GetType("Altium.LayerStackManager.StackupData", throwOnError: false);
        if (dtoType == null || dtoType.IsInstanceOfType(sourceObj)) return sourceObj;
        object dto = Activator.CreateInstance(dtoType)!;
        string[] props =
        {
            "Type", "IsSymmetric", "LibraryCompliance",
            "RoughnessModelType", "RoughnessFactorModelSR", "RoughnessFactorModelRF",
            "CopperResistance", "ViaPlatingThickness", "AmbientTemperature", "TemperatureRise",
        };
        foreach (string p in props)
        {
            object? val = InvokeGetter(sourceObj, p);
            if (val != null) SetProp(dto, p, val);
        }

        return dto;
    }

    private static object CloneLayerDataDto(object sourceObj, Assembly absAsm)
    {
        Type? dtoType = absAsm.GetType("Altium.LayerStackManager.LayerData", throwOnError: false);
        if (dtoType == null || dtoType.IsInstanceOfType(sourceObj)) return sourceObj;
        object dto = Activator.CreateInstance(dtoType)!;
        string[] props = { "Id", "Name", "IsEnabled", "HasPrimitives", "TypeId", "RevisionId", "RevisionDate" };
        foreach (string p in props)
        {
            object? val = InvokeGetter(sourceObj, p);
            if (val != null) SetProp(dto, p, val);
        }

        if (InvokeGetter(dto, "Properties") is IDictionary<string, object> dstProps &&
            InvokeGetter(sourceObj, "Properties") is IEnumerable srcProps)
        {
            foreach (object? entry in srcProps)
            {
                if (entry == null) continue;
                string? key = InvokeGetter(entry, "Key") as string;
                object? val = InvokeGetter(entry, "Value");
                if (!string.IsNullOrEmpty(key) && val != null)
                {
                    dstProps[key] = val;
                }
            }
        }

        return dto;
    }

    private static object CloneLayerStackDataDto(object sourceObj, Assembly absAsm)
    {
        Type? dtoType = absAsm.GetType("Altium.LayerStackManager.LayerStackData", throwOnError: false);
        if (dtoType == null || dtoType.IsInstanceOfType(sourceObj)) return sourceObj;
        object dto = Activator.CreateInstance(dtoType)!;
        string[] props = { "Id", "Name", "Type", "IsSymmetric", "IsFlex", "IsManaged" };
        foreach (string p in props)
        {
            object? val = InvokeGetter(sourceObj, p);
            if (val != null) SetProp(dto, p, val);
        }

        return dto;
    }

    internal static Guid? TryLsmCreateViaSpan(
        object innerDoc,
        Guid stackId,
        int viaSpanTypeCode,
        Guid startLayerId,
        Guid stopLayerId,
        string? customName,
        bool? isSymmetric,
        out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? viaEditor = InvokeGetter(editor, "ViaSpanEditor");
            MethodInfo? insertM = viaEditor != null ? FindMethodInHierarchy(viaEditor.GetType(), "InsertViaSpan", 4) : null;
            if (viaEditor == null || insertM == null)
            {
                error = "InsertViaSpan not found on IViaSpanEditor.";
                return null;
            }

            Assembly absAsm = insertM.GetParameters()[0].ParameterType.Assembly;
            Type dataType = absAsm.GetType("Altium.LayerStackManager.ViaSpanData", throwOnError: true)!;
            Type typeEnum = dataType.GetProperty("Type")!.PropertyType;
            object data = Activator.CreateInstance(dataType)!;

            Guid id = Guid.NewGuid();
            SetProp(data, "Id", id);
            SetProp(data, "StackId", stackId);
            SetProp(data, "Type", Enum.ToObject(typeEnum, viaSpanTypeCode));
            SetProp(data, "StartLayerId", (Guid?)startLayerId);
            SetProp(data, "StopLayerId", (Guid?)stopLayerId);
            if (!string.IsNullOrWhiteSpace(customName)) SetProp(data, "CustomName", customName.Trim());
            if (isSymmetric.HasValue) SetProp(data, "IsSymmetric", isSymmetric.Value);

            MethodInfo? canIns = FindMethodInHierarchy(viaEditor.GetType(), "CanInsertViaSpan", 4);
            if (canIns != null && canIns.Invoke(viaEditor, new object?[] { data, stackId, null, false }) is bool can && !can)
            {
                error = "Altium Layer Stack Manager refused inserting this via span.";
                return null;
            }

            object? created = insertM.Invoke(viaEditor, new object?[] { data, stackId, null, false });
            if (InvokeGetter(created, "Id") is Guid g) return g;
            return id;
        }
        catch (Exception ex)
        {
            error = "Create via span failed: " + (ex.InnerException?.Message ?? ex.Message);
            return null;
        }
    }

    internal static bool TryLsmUpdateViaSpan(
        object innerDoc,
        Guid stackId,
        Guid viaSpanId,
        int? viaSpanTypeCode,
        Guid? startLayerId,
        Guid? stopLayerId,
        string? customName,
        bool? isSymmetric,
        out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? viaEditor = InvokeGetter(editor, "ViaSpanEditor");
            MethodInfo? getM = viaEditor != null ? FindMethodInHierarchy(viaEditor.GetType(), "GetViaSpanData", 1) : null;
            MethodInfo? canUpd = viaEditor != null ? FindMethodInHierarchy(viaEditor.GetType(), "CanUpdateViaSpan", 2) : null;
            MethodInfo? updM = viaEditor != null ? FindMethodInHierarchy(viaEditor.GetType(), "UpdateViaSpan", 3) : null;
            if (viaEditor == null || getM == null || updM == null)
            {
                error = "GetViaSpanData/UpdateViaSpan not found on IViaSpanEditor.";
                return false;
            }

            Type idType = getM.GetParameters()[0].ParameterType;
            object vsId = Activator.CreateInstance(idType, viaSpanId, stackId)!;
            object? data = getM.Invoke(viaEditor, new[] { vsId });
            if (data == null)
            {
                error = "Via span not found: " + viaSpanId;
                return false;
            }

            if (viaSpanTypeCode.HasValue)
            {
                Type typeEnum = data.GetType().GetProperty("Type")!.PropertyType;
                SetProp(data, "Type", Enum.ToObject(typeEnum, viaSpanTypeCode.Value));
            }

            if (startLayerId.HasValue) SetProp(data, "StartLayerId", (Guid?)startLayerId.Value);
            if (stopLayerId.HasValue) SetProp(data, "StopLayerId", (Guid?)stopLayerId.Value);
            if (customName != null) SetProp(data, "CustomName", customName.Trim());
            if (isSymmetric.HasValue) SetProp(data, "IsSymmetric", isSymmetric.Value);

            if (canUpd != null && canUpd.Invoke(viaEditor, new object?[] { data, stackId }) is bool can && !can)
            {
                error = "Altium Layer Stack Manager refused updating via span.";
                return false;
            }

            updM.Invoke(viaEditor, new object?[] { data, stackId, null });
            return true;
        }
        catch (Exception ex)
        {
            error = "Update via span failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static bool TryLsmCanDeleteViaSpan(object innerDoc, Guid stackId, Guid viaSpanId, out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? viaEditor = InvokeGetter(editor, "ViaSpanEditor");
            MethodInfo? canDel = viaEditor != null ? FindMethodInHierarchy(viaEditor.GetType(), "CanDeleteViaSpan", 1) : null;
            if (viaEditor == null || canDel == null) return true;

            Type idType = canDel.GetParameters()[0].ParameterType;
            object vsId = Activator.CreateInstance(idType, viaSpanId, stackId)!;
            if (canDel.Invoke(viaEditor, new[] { vsId }) is bool ok && !ok)
            {
                error = "Altium Layer Stack Manager refused deleting this via span.";
                return false;
            }

            return true;
        }
        catch (Exception ex)
        {
            error = ex.InnerException?.Message ?? ex.Message;
            return false;
        }
    }

    internal static bool TryLsmDeleteViaSpan(object innerDoc, Guid stackId, Guid viaSpanId, out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? viaEditor = InvokeGetter(editor, "ViaSpanEditor");
            MethodInfo? delM = viaEditor != null ? FindMethodInHierarchy(viaEditor.GetType(), "DeleteViaSpan", 1) : null;
            if (viaEditor == null || delM == null)
            {
                error = "DeleteViaSpan not found on IViaSpanEditor.";
                return false;
            }

            Type idType = delM.GetParameters()[0].ParameterType;
            object vsId = Activator.CreateInstance(idType, viaSpanId, stackId)!;
            delM.Invoke(viaEditor, new[] { vsId });
            return true;
        }
        catch (Exception ex)
        {
            error = "Delete via span failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    // --- Sanctioned Simbeor field solver via IImpedanceCalculatorComponent.GetAdvancedCalculator() ---

    internal sealed record SimbeorLayerSpec(
        string Name,
        string Kind,
        double ThicknessMm,
        double Dk,
        double Df,
        double FrequencyHz,
        bool OrientationAbove);

    internal sealed record SimbeorEvalSpec(
        IReadOnlyList<SimbeorLayerSpec> Layers,
        int SignalLayerIndex,
        int? TopRefIndex,
        int? BottomRefIndex,
        bool IsDiffPair,
        bool IsCoplanar,
        string Mode,
        double TraceWidthMm,
        double DiffPairGapMm,
        double ClearanceToPlaneMm,
        double? TargetOhm,
        double EtchFactorSimbeor,
        bool UseSolderMask,
        double? CoatedHeight1Mm,
        double? CoatedHeight2Mm,
        int RoughnessModelCode,
        double RoughnessSrMm,
        double RoughnessRfPercent,
        string? ExportSlsPath);

    internal sealed record SimbeorEvalOutput(
        bool Supported,
        double TraceWidthMm,
        double? DiffPairGapMm,
        double ZOhm,
        double? ZDiffOhm,
        double? ZCommonOhm,
        double? ZeOhm,
        double? ZoOhm,
        double? TpNsPerM,
        double? LNhPerM,
        double? CPfPerM,
        string? Error);

    /// <summary>
    /// Resolves Altium's sanctioned <c>SimbeorSDKImpedanceCalculator</c> from
    /// <c>innerDoc.ImpedanceCalculatorComponent.GetAdvancedCalculator()</c> (matching whichever of
    /// <c>LayerStackManager\</c> or <c>LayerStackManager2\</c> Altium loaded) and runs a
    /// forward or reverse Simbeor 2D field-solver evaluation plus optional <c>.sls</c> export.
    /// </summary>
    internal static SimbeorEvalOutput EvaluateWithSimbeor(object innerDoc, SimbeorEvalSpec spec)
    {
        object? calcComp = InvokeGetter(innerDoc, "ImpedanceCalculatorComponent", "GetImpedanceCalculatorComponent");
        if (calcComp == null)
        {
            return new SimbeorEvalOutput(false, 0, null, 0, null, null, null, null, null, null, null,
                "Altium LayerStackManager did not expose ImpedanceCalculatorComponent.");
        }

        // Always use GetAdvancedCalculator() -> SimbeorSDKImpedanceCalculator (implements both IImpedanceCalculator & IAdvancedImpedanceCalculator).
        MethodInfo? getAdv = FindMethod(calcComp.GetType(), "GetAdvancedCalculator", 0);
        object? calculator = getAdv?.Invoke(calcComp, null);
        if (calculator == null)
        {
            MethodInfo? getBasic = FindMethod(calcComp.GetType(), "GetCalculator", 0);
            calculator = getBasic?.Invoke(calcComp, null);
        }

        if (calculator == null)
        {
            return new SimbeorEvalOutput(false, 0, null, 0, null, null, null, null, null, null, null,
                "Altium ImpedanceCalculatorComponent did not return a Simbeor calculator instance.");
        }

        try
        {
            // Resolve Abstractions and Dimensional types directly from the live calculator's interface assembly so LSM1/LSM2 types always match.
            Type? iCalcType = calculator.GetType().GetInterfaces()
                .FirstOrDefault(i => string.Equals(i.FullName, "Altium.ImpedanceCalculator.IImpedanceCalculator", StringComparison.Ordinal));
            if (iCalcType == null)
            {
                return new SimbeorEvalOutput(false, 0, null, 0, null, null, null, null, null, null, null,
                    "Simbeor calculator instance does not implement IImpedanceCalculator.");
            }

            Assembly absAsm = iCalcType.Assembly;
            Type tlConfigType = absAsm.GetType("Altium.ImpedanceCalculator.TLConfig", throwOnError: true)!;
            Type tlLayerType = absAsm.GetType("Altium.ImpedanceCalculator.TLLayer", throwOnError: true)!;
            Type tlConductorType = absAsm.GetType("Altium.ImpedanceCalculator.TLConductor", throwOnError: true)!;
            Type tlDielectricType = absAsm.GetType("Altium.ImpedanceCalculator.TLDielectric", throwOnError: true)!;
            Type tlSignalTraceType = absAsm.GetType("Altium.ImpedanceCalculator.TLSignalTrace", throwOnError: true)!;
            Type tlElecParamsType = absAsm.GetType("Altium.ImpedanceCalculator.TLElectricParameters", throwOnError: true)!;
            Type orientationType = tlConductorType.GetProperty("PressOrientation")!.PropertyType;

            Assembly dimAsm = tlConfigType.GetProperty("CoatedHeight1")!.PropertyType.Assembly;
            Type lengthValType = dimAsm.GetType("Altium.Data.Dimensional.LengthValue", throwOnError: true)!;
            Type lengthUnitType = dimAsm.GetType("Altium.Data.Dimensional.LengthUnit", throwOnError: true)!;
            Type resValType = dimAsm.GetType("Altium.Data.Dimensional.ElectricResistanceValue", throwOnError: true)!;
            Type resUnitType = dimAsm.GetType("Altium.Data.Dimensional.ElectricResistanceUnit", throwOnError: true)!;
            Type relPctType = dimAsm.GetType("Altium.Data.Dimensional.RelativePercentValue", throwOnError: true)!;

            object mmUnit = Enum.Parse(lengthUnitType, "Millimetre");
            object ohmUnit = Enum.Parse(resUnitType, "Ohm");
            object orientAbove = Enum.Parse(orientationType, "Above");
            object orientBelow = Enum.Parse(orientationType, "Below");

            object MakeLen(double mm) => Activator.CreateInstance(lengthValType, mm, mmUnit)!;
            object MakeOhm(double ohm) => Activator.CreateInstance(resValType, ohm, ohmUnit)!;
            object MakePct(double pct) => Activator.CreateInstance(relPctType, pct)!;

            // Build TLLayer[] in top-to-bottom order.
            Array layerArray = Array.CreateInstance(tlLayerType, spec.Layers.Count);
            object? signalConductor = null;
            object? topRefConductor = null;
            object? bottomRefConductor = null;

            for (int i = 0; i < spec.Layers.Count; i++)
            {
                SimbeorLayerSpec ls = spec.Layers[i];
                object layerObj;
                if (ls.Kind is "signal" or "plane")
                {
                    layerObj = Activator.CreateInstance(tlConductorType)!;
                    SetProp(layerObj, "Name", ls.Name);
                    SetProp(layerObj, "Thickness", MakeLen(ls.ThicknessMm));
                    SetProp(layerObj, "PressOrientation", ls.OrientationAbove ? orientAbove : orientBelow);

                    if (i == spec.SignalLayerIndex) signalConductor = layerObj;
                    if (spec.TopRefIndex.HasValue && i == spec.TopRefIndex.Value) topRefConductor = layerObj;
                    if (spec.BottomRefIndex.HasValue && i == spec.BottomRefIndex.Value) bottomRefConductor = layerObj;
                }
                else
                {
                    layerObj = Activator.CreateInstance(tlDielectricType)!;
                    SetProp(layerObj, "Name", ls.Name);
                    SetProp(layerObj, "Thickness", MakeLen(ls.ThicknessMm));
                    SetProp(layerObj, "DielectricConstant", ls.Dk > 0 ? ls.Dk : 4.2);
                    SetProp(layerObj, "DielectricLoss", ls.Df >= 0 ? ls.Df : 0.02);
                    SetProp(layerObj, "Frequency", ls.FrequencyHz > 0 ? ls.FrequencyHz : 1e9);
                    SetProp(layerObj, "IsCoating", string.Equals(ls.Kind, "solder_mask", StringComparison.OrdinalIgnoreCase));
                }

                layerArray.SetValue(layerObj, i);
            }

            if (signalConductor == null)
            {
                return new SimbeorEvalOutput(false, 0, null, 0, null, null, null, null, null, null, null,
                    "Signal layer could not be mapped to a TLConductor.");
            }

            if (topRefConductor == null && bottomRefConductor == null)
            {
                return new SimbeorEvalOutput(false, 0, null, 0, null, null, null, null, null, null, null,
                    "At least one reference copper layer (top or bottom) is required.");
            }

            object tlConfig = Activator.CreateInstance(tlConfigType)!;
            SetProp(tlConfig, "LayerStack", layerArray);
            if (topRefConductor != null) SetProp(tlConfig, "TopRef", topRefConductor);
            if (bottomRefConductor != null) SetProp(tlConfig, "BottomRef", bottomRefConductor);

            double initWidthMm = spec.Mode == "reverse_width" ? 0.0 : spec.TraceWidthMm;
            double initGapMm = spec.Mode == "reverse_gap" ? 0.0 : (spec.IsDiffPair ? spec.DiffPairGapMm : 0.0);

            int traceCount = spec.IsDiffPair ? 2 : 1;
            Array tracesArray = Array.CreateInstance(tlSignalTraceType, traceCount);
            for (int t = 0; t < traceCount; t++)
            {
                object tr = Activator.CreateInstance(tlSignalTraceType)!;
                SetProp(tr, "Conductor", signalConductor);
                SetProp(tr, "BaseWidth", MakeLen(initWidthMm));
                SetProp(tr, "EtchFactor", spec.EtchFactorSimbeor);
                if (spec.IsDiffPair)
                {
                    object halfGap = MakeLen(initGapMm * 0.5);
                    if (t == 0) SetProp(tr, "ClearanceRight", halfGap);
                    else SetProp(tr, "ClearanceLeft", halfGap);
                }

                tracesArray.SetValue(tr, t);
            }

            SetProp(tlConfig, "SignalTraces", tracesArray);
            if (spec.IsDiffPair)
            {
                SetProp(tlConfig, "TraceToTraceClearance", MakeLen(initGapMm));
            }

            SetProp(tlConfig, "IsCoplanar", spec.IsCoplanar);
            if (spec.IsCoplanar && spec.ClearanceToPlaneMm > 0)
            {
                SetProp(tlConfig, "ClearanceToPlane", MakeLen(spec.ClearanceToPlaneMm));
            }

            SetProp(tlConfig, "UseSolderMask", spec.UseSolderMask);
            // CoatedHeight1 = between traces, CoatedHeight2 = on top of traces (verified in SimbeorSDKImpedanceCalculator.BuildStackup).
            if (spec.CoatedHeight1Mm.HasValue) SetProp(tlConfig, "CoatedHeight1", MakeLen(spec.CoatedHeight1Mm.Value));
            if (spec.CoatedHeight2Mm.HasValue) SetProp(tlConfig, "CoatedHeight2", MakeLen(spec.CoatedHeight2Mm.Value));

            SetProp(tlConfig, "RoughnessModelType", spec.RoughnessModelCode);
            SetProp(tlConfig, "RoughnessFactorModelSr", MakeLen(spec.RoughnessSrMm));
            SetProp(tlConfig, "RoughnessFactorModelRf", MakePct(spec.RoughnessRfPercent));

            object elecParams = Activator.CreateInstance(tlElecParamsType)!;
            if (spec.Mode == "forward")
            {
                MethodInfo calcFwd = iCalcType.GetMethod("CalculateForward", new[] { tlConfigType, tlElecParamsType })!;
                calcFwd.Invoke(calculator, new[] { tlConfig, elecParams });
            }
            else
            {
                double target = spec.TargetOhm ?? 0.0;
                if (spec.IsDiffPair)
                {
                    // Differential reverse validates electricParameters.Zdif (= 2 * Zo), NOT Z!
                    SetProp(elecParams, "Zo", MakeOhm(target * 0.5));
                }
                else
                {
                    SetProp(elecParams, "Z", MakeOhm(target));
                }

                MethodInfo calcRev = iCalcType.GetMethod("CalculateReverse", new[] { tlConfigType, tlElecParamsType })!;
                calcRev.Invoke(calculator, new[] { tlConfig, elecParams });
            }

            // Read back solved geometry and electrical parameters.
            double solvedWidthMm = ReadDimValueAs(InvokeGetter(tlConfig, "BaseTraceWidth"), "Millimetre") ?? spec.TraceWidthMm;
            double? solvedGapMm = spec.IsDiffPair
                ? (ReadDimValueAs(InvokeGetter(tlConfig, "TraceToTraceClearance"), "Millimetre") ?? spec.DiffPairGapMm)
                : null;

            double? zSingle = ReadDimValueAs(InvokeGetter(elecParams, "Z"), "Ohm");
            double? zDiff = ReadDimValueAs(InvokeGetter(elecParams, "Zdif"), "Ohm");
            double? zCom = ReadDimValueAs(InvokeGetter(elecParams, "Zcom"), "Ohm");
            double? ze = ReadDimValueAs(InvokeGetter(elecParams, "Ze"), "Ohm");
            double? zo = ReadDimValueAs(InvokeGetter(elecParams, "Zo"), "Ohm");
            double? tp = ReadDimValueAs(InvokeGetter(elecParams, "TP"), "NanosecondPerMetre");
            double? l = ReadDimValueAs(InvokeGetter(elecParams, "L"), "NanohenryPerMetre");
            double? c = ReadDimValueAs(InvokeGetter(elecParams, "C"), "PicofaradPerMetre");
            double primaryZ = spec.IsDiffPair ? (zDiff ?? zSingle ?? 0.0) : (zSingle ?? 0.0);

            if (!string.IsNullOrWhiteSpace(spec.ExportSlsPath))
            {
                Type? iAdvType = calculator.GetType().GetInterfaces()
                    .FirstOrDefault(i => string.Equals(i.FullName, "Altium.ImpedanceCalculator.IAdvancedImpedanceCalculator", StringComparison.Ordinal));
                if (iAdvType == null)
                {
                    return new SimbeorEvalOutput(true, solvedWidthMm, solvedGapMm, primaryZ, zDiff, zCom, ze, zo, tp, l, c,
                        "Active calculator does not implement IAdvancedImpedanceCalculator for .sls export.");
                }

                string? dir = Path.GetDirectoryName(spec.ExportSlsPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);

                MethodInfo? addCfg = iAdvType.GetMethod("AddConfig", new[] { typeof(string), tlConfigType });
                MethodInfo? saveSln = iAdvType.GetMethod("SaveSolution", new[] { typeof(string) });
                MethodInfo? cleanup = iAdvType.GetMethod("Cleanup", Type.EmptyTypes);
                try
                {
                    // Clear accumulated native Simbeor projects from CalculateForward/Reverse before exporting a clean solution.
                    cleanup?.Invoke(calculator, null);
                    addCfg?.Invoke(calculator, new object[] { "AgentMonkey", tlConfig });
                    saveSln?.Invoke(calculator, new object[] { spec.ExportSlsPath! });
                    SyncSimbeorSolutionPath(spec.ExportSlsPath!);
                }
                finally
                {
                    try { cleanup?.Invoke(calculator, null); } catch { }
                }
            }

            return new SimbeorEvalOutput(true, solvedWidthMm, solvedGapMm, primaryZ, zDiff, zCom, ze, zo, tp, l, c, null);
        }
        catch (TargetInvocationException tie)
        {
            Exception inner = tie.InnerException ?? tie;
            bool unsupported = inner.Message.IndexOf("not supported", StringComparison.OrdinalIgnoreCase) >= 0
                || inner.Message.IndexOf("Unsupported", StringComparison.OrdinalIgnoreCase) >= 0;
            return new SimbeorEvalOutput(!unsupported, 0, null, 0, null, null, null, null, null, null, null, inner.Message);
        }
        catch (Exception ex)
        {
            return new SimbeorEvalOutput(false, 0, null, 0, null, null, null, null, null, null, null, ex.Message);
        }
    }

    // --- LSM internal editor, export, material library & template shims ---

    internal sealed record LsmMaterialItem(
        string Id,
        string Name,
        string? Category,
        double? Dk,
        double? Df,
        double? ThicknessMm,
        Dictionary<string, string> Properties);

    internal sealed record LsmTemplateItem(
        string Name,
        string? Category,
        string Uri,
        bool IsDefault,
        bool IsPrinted,
        bool IsSingleLayer);

    internal static Dictionary<string, string> LsmGetTransmissionLineErrors(object innerDoc)
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        try
        {
            object? stackup = InvokeGetter(innerDoc, "Stackup");
            object? tls = InvokeGetter(stackup, "TransmissionLines");
            if (tls is IEnumerable enumerable)
            {
                foreach (object? tl in enumerable)
                {
                    if (tl == null) continue;
                    string? err = InvokeGetter(tl, "CalculationError") as string;
                    if (string.IsNullOrWhiteSpace(err)) continue;
                    object? idObj = InvokeGetter(tl, "Id");
                    if (idObj == null) continue;
                    string key = FormatTlKey(
                        InvokeGetter(idObj, "ProfileId")?.ToString(),
                        InvokeGetter(idObj, "LayerId")?.ToString(),
                        InvokeGetter(idObj, "StackId")?.ToString());
                    map[key] = err.Trim();
                }
            }
        }
        catch
        {
            // Advisory only.
        }

        return map;
    }

    internal static string FormatTlKey(string? profileId, string? layerId, string? stackId)
    {
        static string Norm(string? s) => Guid.TryParse(s, out Guid g) ? g.ToString("D") : (s ?? string.Empty).Trim().ToUpperInvariant();
        return Norm(profileId) + "|" + Norm(layerId) + "|" + Norm(stackId);
    }

    internal static List<LsmTemplateItem> LsmListTemplates(object innerDoc)
    {
        var list = new List<LsmTemplateItem>();
        try
        {
            object? lsm = InvokeGetter(innerDoc, "LayerStackManager");
            MethodInfo? getTemplates = lsm != null ? FindMethod(lsm.GetType(), "GetStackupTemplates", 0) : null;
            if (getTemplates?.Invoke(lsm, null) is IEnumerable enumerable)
            {
                foreach (object? item in enumerable)
                {
                    if (item == null) continue;
                    string name = InvokeGetter(item, "DisplayName") as string ?? string.Empty;
                    string? cat = InvokeGetter(item, "Category") as string;
                    string uri = InvokeGetter(item, "Uri")?.ToString() ?? string.Empty;
                    bool isDef = InvokeGetter(item, "IsDefault") is bool d && d;
                    bool isPr = InvokeGetter(item, "IsPrinted") is bool p && p;
                    bool isSl = InvokeGetter(item, "IsSingleLayer") is bool s && s;
                    if (name.Length > 0 || uri.Length > 0)
                    {
                        list.Add(new LsmTemplateItem(name, cat, uri, isDef, isPr, isSl));
                    }
                }
            }
        }
        catch
        {
            // Return whatever was collected.
        }

        return list;
    }

    internal static List<LsmMaterialItem> LsmListMaterials(IClient client, object? innerDoc, string? filter)
    {
        var list = new List<LsmMaterialItem>();
        object? entityLibrary = null;

        try
        {
            // Prefer MaterialLibrary server module when available, else innerDoc.DefaultMaterialLibrary / MaterialLibrary.
            object? mlMod = client.GetServerModuleByName("MaterialLibrary");
            if (mlMod == null)
            {
                try
                {
                    client.StartServer("MaterialLibrary");
                    mlMod = client.GetServerModuleByName("MaterialLibrary");
                }
                catch
                {
                    // Fall back to innerDoc.
                }
            }

            if (mlMod != null)
            {
                entityLibrary = InvokeGetter(mlMod, "Library");
            }

            if (entityLibrary == null && innerDoc != null)
            {
                object? ml = InvokeGetter(innerDoc, "MaterialLibrary");
                entityLibrary = InvokeGetter(ml, "Library") ?? InvokeGetter(innerDoc, "DefaultMaterialLibrary");
            }

            if (entityLibrary == null) return list;

            MethodInfo? getAll = FindMethodInHierarchy(entityLibrary.GetType(), "GetAllEntities", 0);
            if (getAll?.Invoke(entityLibrary, null) is not IEnumerable entities) return list;

            string needle = (filter ?? string.Empty).Trim();
            foreach (object? ent in entities)
            {
                if (ent == null) continue;
                object? refObj = InvokeGetter(ent, "Reference");
                string id = InvokeGetter(refObj, "Id")?.ToString() ?? string.Empty;
                string name = InvokeGetter(ent, "DisplayName") as string
                    ?? InvokeGetter(refObj, "Name") as string
                    ?? string.Empty;
                if (string.IsNullOrWhiteSpace(name)) continue;

                object? typeMeta = InvokeGetter(ent, "Type");
                string? category = InvokeGetter(typeMeta, "DisplayName") as string
                    ?? InvokeGetter(typeMeta, "Name") as string;

                var props = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                double? dk = null;
                double? df = null;
                double? thicknessMm = null;

                object? rawProps = InvokeGetter(ent, "Properties");
                if (rawProps is IEnumerable propPairs)
                {
                    foreach (object? kv in propPairs)
                    {
                        if (kv == null) continue;
                        string? pk = InvokeGetter(kv, "Key") as string;
                        object? pv = InvokeGetter(kv, "Value");
                        if (string.IsNullOrWhiteSpace(pk) || pv == null) continue;
                        string pvs = pv.ToString() ?? string.Empty;
                        if (pvs.Length > 0) props[pk] = pvs;

                        if (string.Equals(pk, "DielectricConstant", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(pk, "Dk", StringComparison.OrdinalIgnoreCase))
                        {
                            dk ??= TryParseDoubleValue(pv);
                        }
                        else if (string.Equals(pk, "LossTangent", StringComparison.OrdinalIgnoreCase) ||
                                 string.Equals(pk, "Df", StringComparison.OrdinalIgnoreCase) ||
                                 string.Equals(pk, "DissipationFactor", StringComparison.OrdinalIgnoreCase))
                        {
                            df ??= TryParseDoubleValue(pv);
                        }
                        else if (string.Equals(pk, "Thickness", StringComparison.OrdinalIgnoreCase))
                        {
                            thicknessMm ??= ReadDimValueAs(pv, "Millimetre") ?? TryParseDoubleValue(pv);
                        }
                    }
                }

                if (needle.Length > 0 &&
                    name.IndexOf(needle, StringComparison.OrdinalIgnoreCase) < 0 &&
                    (category == null || category.IndexOf(needle, StringComparison.OrdinalIgnoreCase) < 0))
                {
                    continue;
                }

                list.Add(new LsmMaterialItem(id, name, category, dk, df, thicknessMm, props));
            }
        }
        catch
        {
            // Return whatever was collected.
        }

        return list;
    }

    internal static bool TryLsmExportDocument(object innerDoc, string outputPath, bool isSimbeor, out string? error)
    {
        error = null;
        try
        {
            object? lsm = InvokeGetter(innerDoc, "LayerStackManager");
            if (lsm == null)
            {
                error = "Could not access Altium.LayerStackManager.ILayerStackManager on stackup document.";
                return false;
            }

            MethodInfo? exportM = lsm.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public)
                .FirstOrDefault(m => m.Name == "ExportDocument" && m.GetParameters().Length == 4);
            if (exportM == null)
            {
                error = "ExportDocument(document, outputPath, format, dimPreferences) was not found on ILayerStackManager.";
                return false;
            }

            Type fmtType = exportM.GetParameters()[2].ParameterType;
            object fmtVal = Enum.Parse(fmtType, isSimbeor ? "Simbeor" : "Csv");
            object? dimPrefs = InvokeGetter(innerDoc, "DimPreferences");

            string? dir = Path.GetDirectoryName(outputPath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);

            exportM.Invoke(lsm, new[] { innerDoc, outputPath, fmtVal, dimPrefs });
            if (isSimbeor) SyncSimbeorSolutionPath(outputPath);
            return true;
        }
        catch (Exception ex)
        {
            error = "LSM ExportDocument failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static bool TryLsmExportImpedanceProfileToSls(object innerDoc, Guid profileId, string outputPath, out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? profEditor = InvokeGetter(editor, "ImpedanceProfileEditor");
            if (profEditor == null)
            {
                error = "Could not access IImpedanceProfileEditor on stackup document.";
                return false;
            }

            MethodInfo? exportM = FindMethodInHierarchy(profEditor.GetType(), "ExportImpedanceProfile", 2);
            if (exportM == null)
            {
                error = "ExportImpedanceProfile was not found on IImpedanceProfileEditor.";
                return false;
            }

            string? dir = Path.GetDirectoryName(outputPath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);

            exportM.Invoke(profEditor, new object[] { profileId, outputPath });
            SyncSimbeorSolutionPath(outputPath);
            return true;
        }
        catch (Exception ex)
        {
            error = "ExportImpedanceProfile failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    private static void SyncSimbeorSolutionPath(string requestedPath)
    {
        try
        {
            if (File.Exists(requestedPath)) return;
            string esxPath = Path.ChangeExtension(requestedPath, ".esx");
            if (!string.Equals(esxPath, requestedPath, StringComparison.OrdinalIgnoreCase) && File.Exists(esxPath))
            {
                File.Copy(esxPath, requestedPath, overwrite: true);
            }
        }
        catch
        {
            // Keep Simbeor's native .esx file intact if copy fails.
        }
    }

    internal static bool TryLsmBindLayerMaterialById(object innerDoc, Guid layerGuid, Guid stackGuid, Guid materialGuid, out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? layerEditor = InvokeGetter(editor, "LayerEditor");
            if (layerEditor == null)
            {
                error = "Could not access ILayerEditor on stackup document.";
                return false;
            }

            MethodInfo? editMat = FindMethodInHierarchy(layerEditor.GetType(), "EditLayerMaterialProperty", 2);
            if (editMat == null)
            {
                error = "EditLayerMaterialProperty was not found on ILayerEditor.";
                return false;
            }

            Type layerIdType = editMat.GetParameters()[0].ParameterType;
            object layerId = Activator.CreateInstance(layerIdType, layerGuid, stackGuid)!;
            editMat.Invoke(layerEditor, new object[] { layerId, materialGuid });
            return true;
        }
        catch (Exception ex)
        {
            error = "Binding material_id failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static Guid? TryLsmCreateImpedanceProfile(
        object innerDoc,
        string name,
        int profileTypeCode,
        double targetOhm,
        double tolerancePercent,
        out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? profEditor = InvokeGetter(editor, "ImpedanceProfileEditor");
            if (profEditor == null)
            {
                error = "Could not access IImpedanceProfileEditor on stackup document.";
                return null;
            }

            MethodInfo? insertM = FindMethodInHierarchy(profEditor.GetType(), "InsertImpedanceProfile", 3);
            if (insertM == null)
            {
                error = "InsertImpedanceProfile was not found on IImpedanceProfileEditor.";
                return null;
            }

            Assembly absAsm = insertM.GetParameters()[0].ParameterType.Assembly;
            Type dataType = absAsm.GetType("Altium.LayerStackManager.ImpedanceProfileData", throwOnError: true)!;
            object data = Activator.CreateInstance(dataType)!;

            Guid newId = Guid.NewGuid();
            SetProp(data, "Id", newId);
            if (!string.IsNullOrWhiteSpace(name)) SetProp(data, "CustomName", name.Trim());

            Type pTypeEnum = dataType.GetProperty("Type")!.PropertyType;
            SetProp(data, "Type", Enum.ToObject(pTypeEnum, profileTypeCode));

            Type resType = dataType.GetProperty("Impedance")!.PropertyType;
            Type resUnitType = resType.GetProperty("Unit")!.PropertyType;
            SetProp(data, "Impedance", Activator.CreateInstance(resType, targetOhm, Enum.Parse(resUnitType, "Ohm"))!);

            Type pctType = dataType.GetProperty("Tolerance")!.PropertyType;
            SetProp(data, "Tolerance", Activator.CreateInstance(pctType, tolerancePercent)!);

            object? created = insertM.Invoke(profEditor, new object?[] { data, null, false });
            if (InvokeGetter(created, "Id") is Guid g) return g;
            return newId;
        }
        catch (Exception ex)
        {
            error = "Create impedance profile failed: " + (ex.InnerException?.Message ?? ex.Message);
            return null;
        }
    }

    internal static bool TryLsmUpdateImpedanceProfile(
        object innerDoc,
        Guid profileId,
        string? newName,
        int? profileTypeCode,
        double? targetOhm,
        double? tolerancePercent,
        out string? error)
    {
        error = null;
        try
        {
            object? stackup = InvokeGetter(innerDoc, "Stackup");
            object? profiles = InvokeGetter(stackup, "ImpedanceProfiles");
            object? existing = FindInHashedCollection(profiles, profileId);
            if (existing == null)
            {
                error = "Impedance profile not found in LSM document: " + profileId;
                return false;
            }

            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? profEditor = InvokeGetter(editor, "ImpedanceProfileEditor");
            MethodInfo? updateM = profEditor != null ? FindMethodInHierarchy(profEditor.GetType(), "UpdateImpedanceProfile", 1) : null;
            if (profEditor == null || updateM == null)
            {
                error = "UpdateImpedanceProfile was not found on IImpedanceProfileEditor.";
                return false;
            }

            Assembly absAsm = updateM.GetParameters()[0].ParameterType.Assembly;
            Type dataType = absAsm.GetType("Altium.LayerStackManager.ImpedanceProfileData", throwOnError: true)!;
            object data = Activator.CreateInstance(dataType)!;

            SetProp(data, "Id", profileId);
            SetProp(data, "CustomName", newName != null ? newName.Trim() : (InvokeGetter(existing, "CustomName") as string ?? string.Empty));
            SetProp(data, "AutoName", InvokeGetter(existing, "AutoName") as string ?? string.Empty);

            Type pTypeEnum = dataType.GetProperty("Type")!.PropertyType;
            object curType = InvokeGetter(existing, "Type")!;
            SetProp(data, "Type", profileTypeCode.HasValue ? Enum.ToObject(pTypeEnum, profileTypeCode.Value) : curType);

            Type resType = dataType.GetProperty("Impedance")!.PropertyType;
            Type resUnitType = resType.GetProperty("Unit")!.PropertyType;
            object curImp = InvokeGetter(existing, "Impedance")!;
            SetProp(data, "Impedance", targetOhm.HasValue
                ? Activator.CreateInstance(resType, targetOhm.Value, Enum.Parse(resUnitType, "Ohm"))!
                : curImp);

            Type pctType = dataType.GetProperty("Tolerance")!.PropertyType;
            object curTol = InvokeGetter(existing, "Tolerance")!;
            SetProp(data, "Tolerance", tolerancePercent.HasValue
                ? Activator.CreateInstance(pctType, tolerancePercent.Value)!
                : curTol);

            updateM.Invoke(profEditor, new[] { data });
            return true;
        }
        catch (Exception ex)
        {
            error = "Update impedance profile failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static bool TryLsmDeleteImpedanceProfile(object innerDoc, Guid profileId, out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? profEditor = InvokeGetter(editor, "ImpedanceProfileEditor");
            MethodInfo? delM = profEditor != null ? FindMethodInHierarchy(profEditor.GetType(), "DeleteImpedanceProfile", 1) : null;
            if (profEditor == null || delM == null)
            {
                error = "DeleteImpedanceProfile was not found on IImpedanceProfileEditor.";
                return false;
            }

            delM.Invoke(profEditor, new object[] { profileId });
            return true;
        }
        catch (Exception ex)
        {
            error = "Delete impedance profile failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal sealed record LsmTraceUpdateSpec(
        Guid ProfileId,
        Guid LayerId,
        Guid StackId,
        bool? Enabled,
        int? CalcModeCode,
        Guid? TopRefLayerId,
        bool ClearTopRef,
        Guid? BottomRefLayerId,
        bool ClearBottomRef,
        double? TraceWidthMm,
        double? TraceGapMm,
        double? ClearanceToPlaneMm,
        double? EtchFactor,
        bool? UseSolderMask,
        double? CoatedHeight1Mm,
        double? CoatedHeight2Mm,
        bool? HasPlating);

    internal static bool TryLsmUpdateTransmissionLine(object innerDoc, LsmTraceUpdateSpec spec, out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? tlEditor = InvokeGetter(editor, "TransmissionLineEditor");
            if (tlEditor == null)
            {
                error = "Could not access ITransmissionLineEditor on stackup document.";
                return false;
            }

            MethodInfo? getDataM = FindMethodInHierarchy(tlEditor.GetType(), "GetTransmissionLineData", 1);
            MethodInfo? updateM = FindMethodInHierarchy(tlEditor.GetType(), "UpdateTransmissionLine", 1);
            if (getDataM == null || updateM == null)
            {
                error = "GetTransmissionLineData/UpdateTransmissionLine not found on ITransmissionLineEditor.";
                return false;
            }

            Type tlIdType = getDataM.GetParameters()[0].ParameterType;
            object tlId = Activator.CreateInstance(tlIdType, spec.ProfileId, spec.LayerId, spec.StackId)!;
            object? data = getDataM.Invoke(tlEditor, new[] { tlId });
            if (data == null)
            {
                error = "Transmission line entry was not found for the requested profile, layer, and substack.";
                return false;
            }

            Type dataType = data.GetType();
            Assembly dimAsm = dataType.GetProperty("TraceWidth")!.PropertyType.GetGenericArguments()[0].Assembly;
            Type lengthValType = dimAsm.GetType("Altium.Data.Dimensional.LengthValue", throwOnError: true)!;
            Type lengthUnitType = dimAsm.GetType("Altium.Data.Dimensional.LengthUnit", throwOnError: true)!;
            Type dimlessValType = dimAsm.GetType("Altium.Data.Dimensional.DimensionlessValue", throwOnError: true)!;
            Type dimlessUnitType = dimAsm.GetType("Altium.Data.Dimensional.DimensionlessUnit", throwOnError: true)!;
            object mmUnit = Enum.Parse(lengthUnitType, "Millimetre");
            object genUnit = Enum.Parse(dimlessUnitType, "General");

            object MakeLen(double mm) => Activator.CreateInstance(lengthValType, mm, mmUnit)!;

            if (spec.Enabled.HasValue) SetProp(data, "IsEnabled", spec.Enabled.Value);
            if (spec.HasPlating.HasValue) SetProp(data, "HasPlating", spec.HasPlating.Value);
            if (spec.UseSolderMask.HasValue) SetProp(data, "UseSolderMask", spec.UseSolderMask.Value);

            if (spec.CalcModeCode.HasValue)
            {
                Type calcEnum = dataType.GetProperty("CalcMode")!.PropertyType;
                SetProp(data, "CalcMode", Enum.ToObject(calcEnum, spec.CalcModeCode.Value));
            }

            if (spec.ClearTopRef) SetProp(data, "TopRefLayerId", null);
            else if (spec.TopRefLayerId.HasValue) SetProp(data, "TopRefLayerId", (Guid?)spec.TopRefLayerId.Value);

            if (spec.ClearBottomRef) SetProp(data, "BottomRefLayerId", null);
            else if (spec.BottomRefLayerId.HasValue) SetProp(data, "BottomRefLayerId", (Guid?)spec.BottomRefLayerId.Value);

            if (spec.TraceWidthMm.HasValue) SetProp(data, "TraceWidth", MakeLen(spec.TraceWidthMm.Value));
            if (spec.TraceGapMm.HasValue) SetProp(data, "TraceGap", MakeLen(spec.TraceGapMm.Value));
            if (spec.ClearanceToPlaneMm.HasValue) SetProp(data, "ClearanceToPlane", MakeLen(spec.ClearanceToPlaneMm.Value));
            if (spec.CoatedHeight1Mm.HasValue) SetProp(data, "CoatedHeight1", MakeLen(spec.CoatedHeight1Mm.Value));
            if (spec.CoatedHeight2Mm.HasValue) SetProp(data, "CoatedHeight2", MakeLen(spec.CoatedHeight2Mm.Value));

            if (spec.EtchFactor.HasValue)
            {
                if (spec.EtchFactor.Value == 0.0)
                {
                    // Reviewer 1: 0/rectangular maps to null on ITransmissionLineData.EtchFactor.
                    SetProp(data, "EtchFactor", null);
                }
                else
                {
                    SetProp(data, "EtchFactor", Activator.CreateInstance(dimlessValType, spec.EtchFactor.Value, genUnit)!);
                }
            }

            updateM.Invoke(tlEditor, new[] { data });
            return true;
        }
        catch (Exception ex)
        {
            error = "Update transmission line failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static Guid? TryLsmCreateBackdrillSpan(
        object innerDoc,
        Guid stackId,
        Guid startLayerId,
        Guid stopLayerId,
        string? customName,
        bool? isSymmetric,
        out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? drillEditor = InvokeGetter(editor, "DrillSpanEditor");
            if (drillEditor == null)
            {
                error = "Could not access IDrillSpanEditor on stackup document.";
                return null;
            }

            MethodInfo? insertM = FindMethodInHierarchy(drillEditor.GetType(), "InsertDrillSpan", 4);
            if (insertM == null)
            {
                error = "InsertDrillSpan was not found on IDrillSpanEditor.";
                return null;
            }

            Assembly absAsm = insertM.GetParameters()[0].ParameterType.Assembly;
            Type dataType = absAsm.GetType("Altium.LayerStackManager.DrillSpanData", throwOnError: true)!;
            Type typeEnum = dataType.GetProperty("Type")!.PropertyType;
            object data = Activator.CreateInstance(dataType)!;

            Guid id = Guid.NewGuid();
            SetProp(data, "Id", id);
            SetProp(data, "Type", Enum.Parse(typeEnum, "BackDrill"));
            SetProp(data, "StartLayerId", (Guid?)startLayerId);
            SetProp(data, "StopLayerId", (Guid?)stopLayerId);
            if (!string.IsNullOrWhiteSpace(customName)) SetProp(data, "CustomName", customName.Trim());
            if (isSymmetric.HasValue) SetProp(data, "IsSymmetric", isSymmetric.Value);

            object? created = insertM.Invoke(drillEditor, new object?[] { data, stackId, null, false });
            if (InvokeGetter(created, "Id") is Guid g) return g;
            return id;
        }
        catch (Exception ex)
        {
            error = "Create backdrill span failed: " + (ex.InnerException?.Message ?? ex.Message);
            return null;
        }
    }

    internal static bool TryLsmUpdateBackdrillSpan(
        object innerDoc,
        Guid stackId,
        Guid drillSpanId,
        Guid? startLayerId,
        Guid? stopLayerId,
        string? customName,
        bool? isSymmetric,
        out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? drillEditor = InvokeGetter(editor, "DrillSpanEditor");
            MethodInfo? getM = drillEditor != null ? FindMethodInHierarchy(drillEditor.GetType(), "GetDrillSpanData", 1) : null;
            MethodInfo? updM = drillEditor != null ? FindMethodInHierarchy(drillEditor.GetType(), "UpdateDrillSpan", 3) : null;
            if (drillEditor == null || getM == null || updM == null)
            {
                error = "GetDrillSpanData/UpdateDrillSpan not found on IDrillSpanEditor.";
                return false;
            }

            Type idType = getM.GetParameters()[0].ParameterType;
            object dsId = Activator.CreateInstance(idType, drillSpanId, stackId)!;
            object? data = getM.Invoke(drillEditor, new[] { dsId });
            if (data == null)
            {
                error = "Backdrill span not found: " + drillSpanId;
                return false;
            }

            if (startLayerId.HasValue) SetProp(data, "StartLayerId", (Guid?)startLayerId.Value);
            if (stopLayerId.HasValue) SetProp(data, "StopLayerId", (Guid?)stopLayerId.Value);
            if (customName != null) SetProp(data, "CustomName", customName.Trim());
            if (isSymmetric.HasValue) SetProp(data, "IsSymmetric", isSymmetric.Value);

            updM.Invoke(drillEditor, new object?[] { data, stackId, null });
            return true;
        }
        catch (Exception ex)
        {
            error = "Update backdrill span failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static bool TryLsmDeleteBackdrillSpan(object innerDoc, Guid stackId, Guid drillSpanId, out string? error)
    {
        error = null;
        try
        {
            object? editor = InvokeGetter(innerDoc, "DocumentEditor");
            object? drillEditor = InvokeGetter(editor, "DrillSpanEditor");
            MethodInfo? delM = drillEditor != null ? FindMethodInHierarchy(drillEditor.GetType(), "DeleteDrillSpan", 1) : null;
            if (drillEditor == null || delM == null)
            {
                error = "DeleteDrillSpan not found on IDrillSpanEditor.";
                return false;
            }

            Type idType = delM.GetParameters()[0].ParameterType;
            object dsId = Activator.CreateInstance(idType, drillSpanId, stackId)!;
            delM.Invoke(drillEditor, new[] { dsId });
            return true;
        }
        catch (Exception ex)
        {
            error = "Delete backdrill span failed: " + (ex.InnerException?.Message ?? ex.Message);
            return false;
        }
    }

    internal static IBoardStackReportSettings CreateBoardStackReportSettings(ILayerStackProvider provider, LengthUnit unit)
    {
        var settings = new ManagedBoardStackReportSettings(unit == LengthUnit.Mm || unit == LengthUnit.Nm ? RT_PCB.TUnit.eMetric : RT_PCB.TUnit.eImperial);
        try
        {
            provider.PopulateLayerStackColumns(settings);
        }
        catch
        {
            // Keep default populated columns if provider fails.
        }

        return settings;
    }

    private sealed class ManagedBoardStackReportSettings : IBoardStackReportSettings
    {
        private sealed class Col
        {
            public string Title;
            public string Name;
            public bool Visible;
            public Col(string title, string name, bool visible) { Title = title; Name = name; Visible = visible; }
        }

        private RT_PCB.TUnit _unit;
        private readonly List<Col> _cols = new();

        public ManagedBoardStackReportSettings(RT_PCB.TUnit unit) => _unit = unit;
        public RT_PCB.TUnit GetState_Units() => _unit;
        public void SetState_Units(RT_PCB.TUnit argValue) => _unit = argValue;
        public int GetState_ColumnsCount() => _cols.Count;
        public string GetState_ColumnTitle(int argIndex) => argIndex >= 0 && argIndex < _cols.Count ? _cols[argIndex].Title : string.Empty;
        public string GetState_ColumnName(int argIndex) => argIndex >= 0 && argIndex < _cols.Count ? _cols[argIndex].Name : string.Empty;
        public bool GetState_ColumnVisible(int argIndex) => argIndex >= 0 && argIndex < _cols.Count && _cols[argIndex].Visible;
        public void SetState_ColumnVisible(int argIndex, bool argVisible)
        {
            if (argIndex >= 0 && argIndex < _cols.Count) _cols[argIndex].Visible = argVisible;
        }

        public void SetState_NewColumn(string argTitle, string argName, bool argVisible)
            => _cols.Add(new Col(argTitle ?? string.Empty, argName ?? string.Empty, argVisible));

        public void SetState_MoveUp(int argIndex)
        {
            if (argIndex > 0 && argIndex < _cols.Count)
            {
                (_cols[argIndex - 1], _cols[argIndex]) = (_cols[argIndex], _cols[argIndex - 1]);
            }
        }

        public void SetState_MoveDown(int argIndex)
        {
            if (argIndex >= 0 && argIndex + 1 < _cols.Count)
            {
                (_cols[argIndex + 1], _cols[argIndex]) = (_cols[argIndex], _cols[argIndex + 1]);
            }
        }
    }

    // --- Reflection utility helpers strictly private to AltiumSdkCompat ---

    private static object? InvokeGetter(object? target, string propertyName, string? fallbackMethodName = null)
    {
        if (target == null) return null;
        Type t = target.GetType();
        PropertyInfo? prop = FindPropertyInHierarchy(t, propertyName);
        if (prop != null && prop.CanRead)
        {
            return prop.GetValue(target);
        }

        if (!string.IsNullOrEmpty(fallbackMethodName))
        {
            MethodInfo? m = FindMethodInHierarchy(t, fallbackMethodName!, 0);
            if (m != null) return m.Invoke(target, null);
        }

        return null;
    }

    private static void SetProp(object target, string propertyName, object? value)
    {
        PropertyInfo? prop = FindPropertyInHierarchy(target.GetType(), propertyName)
            ?? throw new InvalidOperationException($"Property '{propertyName}' not found on {target.GetType().FullName}.");
        prop.SetValue(target, value);
    }

    private static PropertyInfo? FindPropertyInHierarchy(Type type, string name)
    {
        const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
        for (Type? cur = type; cur != null; cur = cur.BaseType)
        {
            PropertyInfo? p = cur.GetProperty(name, flags | BindingFlags.DeclaredOnly);
            if (p != null) return p;
        }

        foreach (Type iface in type.GetInterfaces())
        {
            PropertyInfo? p = iface.GetProperty(name, flags);
            if (p != null) return p;
        }

        return null;
    }

    private static FieldInfo? FindFieldInHierarchy(Type type, string name)
    {
        const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;
        for (Type? cur = type; cur != null; cur = cur.BaseType)
        {
            FieldInfo? f = cur.GetField(name, flags);
            if (f != null) return f;
        }

        return null;
    }

    private static MethodInfo? FindMethod(Type type, string name, int paramCount)
    {
        const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
        return type.GetMethods(flags).FirstOrDefault(m => m.Name == name && m.GetParameters().Length == paramCount);
    }

    private static MethodInfo? FindMethodInHierarchy(Type type, string name, int paramCount)
    {
        MethodInfo? m = FindMethod(type, name, paramCount);
        if (m != null) return m;
        foreach (Type iface in type.GetInterfaces())
        {
            m = FindMethod(iface, name, paramCount);
            if (m != null) return m;
        }

        return null;
    }

    private static double? ReadDimValueAs(object? dimObj, string targetUnitName)
    {
        if (dimObj == null) return null;
        try
        {
            Type t = dimObj.GetType();
            MethodInfo? convertTo = t.GetMethods(BindingFlags.Instance | BindingFlags.Public)
                .FirstOrDefault(m => m.Name == "ConvertTo" && m.GetParameters().Length == 1 && m.GetParameters()[0].ParameterType.IsEnum);
            object target = dimObj;
            if (convertTo != null)
            {
                Type unitEnum = convertTo.GetParameters()[0].ParameterType;
                object unitVal = Enum.Parse(unitEnum, targetUnitName);
                target = convertTo.Invoke(dimObj, new[] { unitVal }) ?? dimObj;
            }

            if (InvokeGetter(target, "Value") is double d && !double.IsNaN(d) && !double.IsInfinity(d))
            {
                return d;
            }
        }
        catch
        {
            // Ignore unconvertible values.
        }

        return null;
    }

    private static double? TryParseDoubleValue(object value)
    {
        if (value is double d && !double.IsNaN(d) && !double.IsInfinity(d)) return d;
        if (value is float f && !float.IsNaN(f) && !float.IsInfinity(f)) return f;
        if (InvokeGetter(value, "Value") is double dv && !double.IsNaN(dv) && !double.IsInfinity(dv)) return dv;
        string? s = value.ToString();
        if (s != null && double.TryParse(s.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double parsed) && LayerStackHelpers.IsFinite(parsed))
        {
            return parsed;
        }

        return null;
    }

    private static object? FindInHashedCollection(object? collection, Guid key)
    {
        if (collection == null) return null;
        try
        {
            PropertyInfo? indexer = collection.GetType().GetProperty("Item", new[] { typeof(Guid) });
            if (indexer != null) return indexer.GetValue(collection, new object[] { key });
        }
        catch
        {
            // Fall through to linear scan.
        }

        if (collection is IEnumerable enumerable)
        {
            foreach (object? item in enumerable)
            {
                if (item != null && InvokeGetter(item, "Id") is Guid g && g == key) return item;
            }
        }

        return null;
    }

    private static void CollectValidationErrors(object? validationResult, List<string> dest)
    {
        if (validationResult == null) return;
        object? hasErrors = InvokeGetter(validationResult, "HasErrors") ?? InvokeGetter(validationResult, "IsValid");
        if (hasErrors is bool b)
        {
            bool isErr = InvokeGetter(validationResult, "HasErrors") is bool he ? he : !b;
            if (!isErr) return;
        }

        object? items = InvokeGetter(validationResult, "Errors")
            ?? InvokeGetter(validationResult, "Items")
            ?? InvokeGetter(validationResult, "Messages");
        if (items is IEnumerable enumerable)
        {
            foreach (object? item in enumerable)
            {
                if (item == null) continue;
                string? msg = InvokeGetter(item, "Content") as string
                    ?? InvokeGetter(item, "Message") as string
                    ?? InvokeGetter(item, "Description") as string
                    ?? item.ToString();
                if (!string.IsNullOrWhiteSpace(msg)) dest.Add(msg.Trim());
            }
        }
    }

    /// <summary>
    /// Resolves Altium's <c>VersionControl</c> server module as <see cref="RT_VcsInterfaces.IVcsManager"/>
    /// (starting the <c>VersionControl</c> server non-modally if not yet loaded).
    /// </summary>
    internal static RT_VcsInterfaces.IVcsManager? TryGetVcsManager(IClient? client)
    {
        if (client == null) return null;
        foreach (string modName in new[] { "VersionControl", "VCS" })
        {
            try
            {
                object? mod = client.GetServerModuleByName(modName);
                if (mod == null && modName == "VersionControl")
                {
                    try
                    {
                        client.StartServer(modName);
                        mod = client.GetServerModuleByName(modName);
                    }
                    catch { }
                }

                if (mod is RT_VcsInterfaces.IVcsManager mgr)
                {
                    return mgr;
                }
            }
            catch { }
        }

        return null;
    }

    /// <summary>
    /// Resolves <see cref="RT_VcsInterfaces.IVcsBasedProjectCommands"/> from Altium's
    /// <c>VersionControl</c> server module (where <c>TryCheckoutProjectNoUI2</c>,
    /// <c>GetDesignVaultByGUID</c>, and <c>GetDesignVaultByPath</c> live across AD25–Altium 26.12).
    /// </summary>
    internal static RT_VcsInterfaces.IVcsBasedProjectCommands? TryGetVcsBasedProjectCommands(IClient? client)
    {
        if (TryGetVcsManager(client) is RT_VcsInterfaces.IVcsBasedProjectCommands fromMgr)
        {
            return fromMgr;
        }

        if (client != null)
        {
            foreach (string modName in new[] { "VersionControl", "VCS", "WorkspaceManager" })
            {
                try
                {
                    if (client.GetServerModuleByName(modName) is RT_VcsInterfaces.IVcsBasedProjectCommands cmds)
                    {
                        return cmds;
                    }
                }
                catch { }
            }
        }

        try
        {
            if (DXP.GlobalVars.EDesignData?.GetVcsBasedProjectActions() is RT_VcsInterfaces.IVcsBasedProjectCommands fallback)
            {
                return fallback;
            }
        }
        catch { }

        return null;
    }

    /// <summary>
    /// Creates an Altium <c>IVcsFileNames</c> list populated with <paramref name="paths"/>,
    /// preferring Altium's native <c>IVcsManager.GetVcsFileNamesFactory()</c> when available
    /// and falling back to a COM-visible managed <c>IVcsFileNames</c> implementation.
    /// </summary>
    internal static RT_VCSFileNames.IVcsFileNames CreateVcsFileNames(IClient? client, IEnumerable<string> paths)
    {
        RT_VCSFileNames.IVcsFileNames? list = null;
        try
        {
            RT_VCSFileNames.IVcsFileNamesFactory? factory = TryGetVcsManager(client)?.GetVcsFileNamesFactory();
            if (factory != null)
            {
                list = factory.GetEmptyList();
            }
        }
        catch { }

        list ??= new ManagedVcsFileNames();
        foreach (string p in paths)
        {
            if (!string.IsNullOrWhiteSpace(p)) list.Add(p);
        }

        return list;
    }

    /// <summary>
    /// Creates Altium's native <see cref="PartCatalog.PartChoice2List"/> (implementing
    /// <see cref="RT_Catalog2.IPartChoice2List"/> via <c>EDP.InterfaceList</c>) for
    /// <see cref="RT_Catalog2.IPartCatalog2.UpsertPartChoiceList"/>.
    /// </summary>
    internal static RT_Catalog2.IPartChoice2List CreatePartChoice2List(
        IEnumerable<(string ItemGuid, string Manufacturer, string Mpn, string Description, string SourceName, string SourceGuid, string PartId, string ChoiceGuid, RT_Catalog2.TActionPartChoice Action)> entries)
    {
        var list = new PartCatalog.PartChoice2List();
        foreach (var e in entries)
        {
            int choiceType = (!string.IsNullOrWhiteSpace(e.PartId) && !string.IsNullOrWhiteSpace(e.SourceGuid))
                ? (int)RT_Catalog2.TPartChoiceType.pctCiiva
                : (int)RT_Catalog2.TPartChoiceType.pctUnlinkedMpn;
            list.Add(new PartCatalog.PartChoice2(
                e.ChoiceGuid,
                e.ItemGuid,
                e.SourceName,
                e.SourceGuid,
                e.PartId,
                e.Mpn,
                e.Manufacturer,
                e.Description,
                choiceType,
                e.Action));
        }

        return list;
    }

    /// <summary>
    /// Resolves Altium's <c>RT_BOM2.IActiveBomManagerFactory</c> (added in AD25; absent on AD24)
    /// from the <c>ActiveBOM</c> server module (optionally starting it non-modally under
    /// <see cref="PanelFocusGuard"/>) or <see cref="TryGetSdkBomManagerFactory"/>.
    /// </summary>
    internal static object? TryGetActiveBomManagerFactory(IClient? client, bool allowStartServer = true)
    {
        if (ActiveBomManagerFactoryType == null)
        {
            return null;
        }

        object? fromSdk = TryGetSdkBomManagerFactory();
        if (fromSdk != null && ActiveBomManagerFactoryType.IsInstanceOfType(fromSdk))
        {
            return fromSdk;
        }

        if (client != null)
        {
            try
            {
                object? mod = client.GetServerModuleByName("ActiveBOM");
                if (mod == null && allowStartServer)
                {
                    try
                    {
                        PanelFocusGuard.Preserve(() => client.StartServer("ActiveBOM"));
                        mod = client.GetServerModuleByName("ActiveBOM");
                    }
                    catch { }
                }

                if (mod != null && ActiveBomManagerFactoryType.IsInstanceOfType(mod))
                {
                    return mod;
                }
            }
            catch { }
        }

        return null;
    }

    /// <summary>
    /// Invokes <c>IActiveBomManagerFactory.GetManagerForProject(project)</c> on AD25+.
    /// </summary>
    internal static IActiveBomManager? GetActiveBomManagerForProject(object activeFactory, IProject project)
    {
        MethodInfo? method = ActiveBomManagerFactoryType?.GetMethod("GetManagerForProject", new[] { typeof(IProject) });
        if (method == null)
        {
            return null;
        }

        return InvokeUnwrapped(method, activeFactory, new object[] { project }) as IActiveBomManager;
    }

    /// <summary>
    /// Invokes <c>IActiveBomManager.LoadDocument(bomDocPath)</c> on AD25+; returns <c>false</c>
    /// on AD24 where the method is absent.
    /// </summary>
    internal static bool TryLoadActiveBomDocument(IActiveBomManager manager, string bomDocPath)
    {
        if (ActiveBomManagerLoadDocumentMethod == null)
        {
            return false;
        }

        InvokeUnwrapped(ActiveBomManagerLoadDocumentMethod, manager, new object[] { bomDocPath });
        return true;
    }

    // --- Headless Schematic-to-PCB ECO (AD 25+ via WorkspaceManager managed assemblies; 501 on AD 24.10) ---

    internal sealed record HeadlessEcoOutcome(
        int DifferenceCount,
        int ModificationCount,
        int EnabledModificationCount,
        bool ValidatedOk,
        bool ExecutedOk,
        IReadOnlyList<EcoPlanEngine.EcoModificationItem> Modifications,
        IReadOnlyList<string> Warnings,
        IReadOnlyList<string> Notes);

    private sealed class ContinuousCompilationGuard : IDisposable
    {
        private readonly IWorkspace workspace;
        private readonly ISchCompilator? compilator;
        private readonly string projectPath;
        private readonly bool suspendedWorkspaceForm;
        private readonly bool suspendedCompilator;
        private bool disposed;

        internal ContinuousCompilationGuard(
            IWorkspace workspace,
            ISchCompilator? compilator,
            string projectPath,
            bool suspendedWorkspaceForm,
            bool suspendedCompilator)
        {
            this.workspace = workspace;
            this.compilator = compilator;
            this.projectPath = projectPath;
            this.suspendedWorkspaceForm = suspendedWorkspaceForm;
            this.suspendedCompilator = suspendedCompilator;
        }

        public void Dispose()
        {
            if (disposed)
            {
                return;
            }

            disposed = true;
            if (compilator != null && suspendedCompilator)
            {
                try
                {
                    compilator.ResumeContinuousCompilation(projectPath);
                }
                catch
                {
                }
            }

            if (suspendedWorkspaceForm)
            {
                try
                {
                    workspace.DM_SuspendWorkspaceForm(false);
                }
                catch
                {
                }
            }
        }
    }

    /// <summary>
    /// Suspends Altium's background continuous schematic compilation and workspace form churn
    /// across AD 24.10 through AD 26.12 without depending on AD 26.9-only
    /// <c>ContinuousCompilationSuspendGuard</c>.
    /// </summary>
    internal static IDisposable SuspendContinuousCompilation(IWorkspace workspace, string projectPath)
    {
        string path = projectPath ?? string.Empty;
        bool suspendedForm = false;
        ISchCompilator? compilator = null;
        bool suspendedComp = false;

        try
        {
            workspace.DM_SuspendWorkspaceForm(true);
            suspendedForm = true;
        }
        catch
        {
        }

        try
        {
            if (workspace.DM_IsSchCompilatorLoaded())
            {
                compilator = workspace.DM_GetSchCompilator(false);
                if (compilator != null)
                {
                    suspendedComp = compilator.SuspendContinuousCompilation(path);
                }
            }
        }
        catch
        {
        }

        return new ContinuousCompilationGuard(workspace, compilator, path, suspendedForm, suspendedComp);
    }

    /// <summary>
    /// Resets, compiles, and elaborates a PCB logical <see cref="IDocument"/> using
    /// <c>Altium.WorkspaceManager.Core.DMObjectHelper</c> (handles AD 25, AD 26.1–26.8,
    /// and AD 26.9–26.12 <c>IWSM_Document</c>), falling back to <see cref="IDocument.DM_Compile"/>.
    /// </summary>
    internal static bool CompilePcbLogicalDocument(IDocument pcbDoc)
    {
        try
        {
            Type? helperType = FindLoadedType("Altium.WorkspaceManager.Core", "Altium.WorkspaceManager.Core.DMObjectHelper");
            if (helperType != null)
            {
                MethodInfo? reset = helperType.GetMethod("Reset", BindingFlags.Public | BindingFlags.Static, null, new[] { typeof(IDocument) }, null);
                MethodInfo? compile = helperType.GetMethod("Compile", BindingFlags.Public | BindingFlags.Static, null, new[] { typeof(IDocument) }, null);
                MethodInfo? elaborate = helperType.GetMethod("Elaborate", BindingFlags.Public | BindingFlags.Static, null, new[] { typeof(IDocument) }, null);
                if (reset != null && compile != null && elaborate != null)
                {
                    InvokeUnwrapped(reset, null, new object[] { pcbDoc });
                    InvokeUnwrapped(compile, null, new object[] { pcbDoc });
                    InvokeUnwrapped(elaborate, null, new object[] { pcbDoc });
                    return true;
                }
            }
        }
        catch (Exception ex)
        {
            ModuleLog.Info("CompilePcbLogicalDocument DMObjectHelper fallback: " + ex.Message);
        }

        return pcbDoc.DM_Compile();
    }

    /// <summary>
    /// Probes whether this live Altium Designer host exposes the managed WorkspaceManager
    /// ECO assemblies (AD 25+); returns <c>false</c> on AD 24.10.
    /// </summary>
    internal static bool SupportsHeadlessEco(IClient client)
    {
        TryStartWorkspaceManagerServer(client);
        return TryResolveEcoServices(out _, out _, out _, out _);
    }

    /// <summary>
    /// Executes Altium's Schematic-to-PCB ECO headlessly via WorkspaceManager's managed
    /// comparator, difference, and change services without opening any modal dialog.
    /// Never calls <c>Action_PerformECOs(true)</c> or <c>IChangeManager.Clear()</c>.
    /// </summary>
    internal static HeadlessEcoOutcome RunHeadlessSchToPcbEco(
        IClient client,
        IProject project,
        IDocument flattenedSchDoc,
        IDocument pcbDoc,
        bool dryRun,
        bool includeRooms,
        IReadOnlySet<string> excludeModificationKinds)
    {
        TryStartWorkspaceManagerServer(client);
        if (!TryResolveEcoServices(
                out object? comparisonManager,
                out object? diffService,
                out object? changeService,
                out Type? differenceBaseType) ||
            comparisonManager == null ||
            diffService == null ||
            changeService == null ||
            differenceBaseType == null)
        {
            throw new OperationException(
                501,
                "unsupported_altium_version",
                "update_pcb requires Altium Designer 25 or later; use link_components, create_objects, and compare_sch_pcb on AD 24.10.");
        }

        var warnings = new List<string>();
        var notes = new List<string>();

        // Defensively bind ChangeService onto DifferenceService on AD 25 / AD 26.1.
        MethodInfo? getChangeService = FindEcoMethod(diffService, "GetChangeService", Type.EmptyTypes, "IDifferenceService");
        MethodInfo? setChangeService = FindEcoMethod(diffService, "SetChangeService", null, "IDifferenceService");
        if (getChangeService != null && setChangeService != null)
        {
            object? currentChangeService = InvokeUnwrapped(getChangeService, diffService, null);
            if (currentChangeService == null)
            {
                InvokeUnwrapped(setChangeService, diffService, new[] { changeService });
            }
        }

        MethodInfo getSilentCompare = RequireEcoMethod(comparisonManager, "GetSilentCompareMode", Type.EmptyTypes, "IComparisonManager");
        MethodInfo setSilentCompare = RequireEcoMethod(comparisonManager, "SetSilentCompareMode", new[] { typeof(bool) }, "IComparisonManager");
        MethodInfo beginComparison = RequireEcoMethod(comparisonManager, "BeginComparison", Type.EmptyTypes, "IComparisonManager");
        MethodInfo endComparison = RequireEcoMethod(comparisonManager, "EndComparison", Type.EmptyTypes, "IComparisonManager");
        MethodInfo createSyncComparator = RequireEcoMethod(comparisonManager, "CreateDocumentComparator_Synchronizer", null, "IComparisonManager");
        MethodInfo createDocDiffMgr = RequireEcoMethod(diffService, "CreateDocumentDifferenceManager", Type.EmptyTypes, "IDifferenceService");
        MethodInfo createChangeMgr = RequireEcoMethod(changeService, "CreateChangeManager", null, "IChangeService");
        MethodInfo createEcoMethod = differenceBaseType.GetMethod(
            "CreateECO",
            BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic,
            null,
            new[] { typeof(IChangeManager) },
            null) ?? throw new OperationException(500, "eco_unavailable", "Altium Difference.CreateECO(IChangeManager) was not found.");

        bool previousSilentCompare = Convert.ToBoolean(InvokeUnwrapped(getSilentCompare, comparisonManager, null) ?? false, CultureInfo.InvariantCulture);
        InvokeUnwrapped(setSilentCompare, comparisonManager, new object[] { true });
        try
        {
            InvokeUnwrapped(beginComparison, comparisonManager, null);
            object? comparator = null;
            try
            {
                object diffMgr = InvokeUnwrapped(createDocDiffMgr, diffService, null)
                    ?? throw new OperationException(500, "eco_failed", "Altium did not create a document difference manager.");

                InvokeUnwrapped(RequireEcoMethod(diffMgr, "SetProject1", new[] { typeof(IProject) }, "IDifferenceManager"), diffMgr, new object[] { project });
                InvokeUnwrapped(RequireEcoMethod(diffMgr, "SetProject2", new[] { typeof(IProject) }, "IDifferenceManager"), diffMgr, new object[] { project });
                InvokeUnwrapped(RequireEcoMethod(diffMgr, "SetConnective1", new[] { typeof(IDMObject) }, "IDifferenceManager"), diffMgr, new object[] { flattenedSchDoc });
                InvokeUnwrapped(RequireEcoMethod(diffMgr, "SetConnective2", new[] { typeof(IDMObject) }, "IDifferenceManager"), diffMgr, new object[] { pcbDoc });

                comparator = InvokeUnwrapped(createSyncComparator, comparisonManager, new[] { diffMgr })
                    ?? throw new OperationException(500, "eco_failed", "Altium did not create DocumentComparator_Synchronizer.");

                MethodInfo runExt = RequireEcoMethod(comparator, "RunExt", Type.EmptyTypes, "IDocumentComparator");
                object? runOkObj = InvokeUnwrapped(runExt, comparator, null);
                if (runOkObj is bool runOk && !runOk)
                {
                    warnings.Add("Altium's ECO comparator returned false while comparing schematic to PCB.");
                }

                MethodInfo setActionTo = RequireEcoMethod(diffMgr, "SetActionTo", null, "IDifferenceManager");
                Type decisionEnumType = setActionTo.GetParameters()[0].ParameterType;
                object updateDoc2 = Enum.Parse(decisionEnumType, "eUpdateDocument2", ignoreCase: false);
                InvokeUnwrapped(setActionTo, diffMgr, new[] { updateDoc2 });

                MethodInfo getDiffCount = RequireEcoMethod(diffMgr, "GetDifferenceCount", Type.EmptyTypes, "IDifferenceManager");
                MethodInfo getDifference = RequireEcoMethod(diffMgr, "GetDifference", new[] { typeof(int) }, "IDifferenceManager");
                int diffCount = Convert.ToInt32(InvokeUnwrapped(getDiffCount, diffMgr, null) ?? 0, CultureInfo.InvariantCulture);

                object cmObj = InvokeUnwrapped(createChangeMgr, changeService, new object?[] { project, project, null, false })
                    ?? throw new OperationException(500, "eco_failed", "Altium did not create an ECO change manager.");

                MethodInfo? setSilentMode = FindEcoMethod(cmObj, "SetSilentMode", new[] { typeof(bool) }, "IChangeManager2");
                if (setSilentMode != null)
                {
                    InvokeUnwrapped(setSilentMode, cmObj, new object[] { true });
                }

                for (int i = 0; i < diffCount; i++)
                {
                    object? diff = InvokeUnwrapped(getDifference, diffMgr, new object[] { i });
                    if (diff == null)
                    {
                        continue;
                    }

                    MethodInfo? doEcoAction = FindEcoMethod(diff, "DoEcoAction", new[] { typeof(TECO_Mode) }, "IDifference");
                    bool supported = doEcoAction == null ||
                        Convert.ToBoolean(InvokeUnwrapped(doEcoAction, diff, new object[] { TECO_Mode.eECO_CheckSupportForAction }) ?? false, CultureInfo.InvariantCulture);
                    if (supported)
                    {
                        InvokeUnwrapped(createEcoMethod, diff, new[] { cmObj });
                    }
                }

                MethodInfo? normalizePinSwaps = FindEcoMethod(cmObj, "NormalizePinSwaps", new[] { typeof(IProject), typeof(IProject) }, "IChangeManager2");
                if (normalizePinSwaps != null)
                {
                    InvokeUnwrapped(normalizePinSwaps, cmObj, new object[] { project, project });
                }

                MethodInfo getModCount = RequireEcoMethod(cmObj, "GetModificationCount", Type.EmptyTypes, "IChangeManager2");
                MethodInfo getMod = RequireEcoMethod(cmObj, "GetModification", new[] { typeof(int) }, "IChangeManager2");
                int modCount = Convert.ToInt32(InvokeUnwrapped(getModCount, cmObj, null) ?? 0, CultureInfo.InvariantCulture);

                var modRecords = new List<(object Mod, string Kind, string RawKind, string Verb, string ObjDesc, string Details)>(modCount);
                int enabledModCount = 0;

                for (int i = 0; i < modCount; i++)
                {
                    object? mod = InvokeUnwrapped(getMod, cmObj, new object[] { i });
                    if (mod == null)
                    {
                        continue;
                    }

                    string rawKind = ReadEcoModificationRawKind(mod);
                    string verb = ReadEcoString(mod, "GetVerbString", "IModification2");
                    string objDesc = ReadEcoString(mod, "GetAffectedObjectDescriptorString", "IModification2");
                    string details = ReadEcoString(mod, "GetModificationDetails", "IModification2");
                    string kind = EcoPlanEngine.NormalizeModificationKind(rawKind, verb, details);

                    bool isRoom = kind is "add_room" or "remove_room" or "modify_room";
                    bool shouldDisable = (!includeRooms && isRoom) ||
                        (excludeModificationKinds != null && excludeModificationKinds.Contains(kind));

                    bool enabled = ReadEcoBool(mod, "GetEnabled", "IModification2", fallback: true);
                    if (shouldDisable && enabled)
                    {
                        MethodInfo? setEnabled = FindEcoMethod(mod, "SetEnabled", new[] { typeof(bool) }, "IModification2");
                        if (setEnabled != null)
                        {
                            InvokeUnwrapped(setEnabled, mod, new object[] { false });
                            enabled = false;
                        }
                    }

                    if (enabled)
                    {
                        enabledModCount++;
                    }

                    modRecords.Add((mod, kind, rawKind, verb, objDesc, details));
                }

                bool validatedOk = true;
                bool executedOk = false;

                if (dryRun)
                {
                    if (enabledModCount > 0)
                    {
                        MethodInfo validateActions = RequireEcoMethod(cmObj, "ValidateActions", Type.EmptyTypes, "IChangeManager2");
                        validatedOk = Convert.ToBoolean(InvokeUnwrapped(validateActions, cmObj, null) ?? false, CultureInfo.InvariantCulture);
                    }
                    else
                    {
                        validatedOk = true;
                    }

                    executedOk = false;
                }
                else
                {
                    if (enabledModCount > 0)
                    {
                        MethodInfo performActions = RequireEcoMethod(cmObj, "PerformActions", Type.EmptyTypes, "IChangeManager2");
                        executedOk = Convert.ToBoolean(InvokeUnwrapped(performActions, cmObj, null) ?? false, CultureInfo.InvariantCulture);
                    }
                    else
                    {
                        validatedOk = true;
                        executedOk = true;
                        if (modCount > 0)
                        {
                            notes.Add("All generated ECO modifications were disabled by filters; PCB was left unchanged.");
                        }
                    }
                }

                var items = new List<EcoPlanEngine.EcoModificationItem>(modRecords.Count);
                bool anyFailedValidation = false;
                bool anyFailedExecution = false;

                for (int i = 0; i < modRecords.Count; i++)
                {
                    var rec = modRecords[i];
                    bool enabled = ReadEcoBool(rec.Mod, "GetEnabled", "IModification2", fallback: true);
                    TModificationStatus rawStatus = ReadEcoStatus(rec.Mod);
                    string errorMessage = ReadEcoString(rec.Mod, "GetErrorMessage", "IModification2");
                    string status = MapEcoModificationStatus(enabled, rawStatus);

                    if (enabled)
                    {
                        if (rawStatus == TModificationStatus.eStatusFailedVerification)
                        {
                            anyFailedValidation = true;
                        }
                        else if (rawStatus == TModificationStatus.eStatusFailedExecution)
                        {
                            anyFailedExecution = true;
                        }
                    }

                    items.Add(new EcoPlanEngine.EcoModificationItem(
                        i,
                        rec.Kind,
                        rec.RawKind.Length > 0 ? rec.RawKind : null,
                        rec.Verb,
                        rec.ObjDesc,
                        rec.Details,
                        enabled,
                        status,
                        errorMessage.Length > 0 ? errorMessage : null));
                }

                if (dryRun)
                {
                    validatedOk = validatedOk && !anyFailedValidation;
                    executedOk = false;
                }
                else
                {
                    validatedOk = !anyFailedValidation;
                    executedOk = executedOk && !anyFailedValidation && !anyFailedExecution;
                }

                return new HeadlessEcoOutcome(
                    diffCount,
                    items.Count,
                    enabledModCount,
                    validatedOk,
                    executedOk,
                    items,
                    warnings,
                    notes);
            }
            finally
            {
                if (comparator != null)
                {
                    try
                    {
                        MethodInfo? release = FindEcoMethod(comparator, "ReleaseResources", Type.EmptyTypes, "IDocumentComparator");
                        if (release != null)
                        {
                            InvokeUnwrapped(release, comparator, null);
                        }
                    }
                    catch
                    {
                    }
                }

                try
                {
                    InvokeUnwrapped(endComparison, comparisonManager, null);
                }
                catch
                {
                }
            }
        }
        finally
        {
            try
            {
                InvokeUnwrapped(setSilentCompare, comparisonManager, new object[] { previousSilentCompare });
            }
            catch
            {
            }
        }
    }

    private static void TryStartWorkspaceManagerServer(IClient client)
    {
        try
        {
            client.StartServer("WorkspaceManager");
        }
        catch
        {
        }
    }

    private static bool TryResolveEcoServices(
        out object? comparisonManager,
        out object? diffService,
        out object? changeService,
        out Type? differenceBaseType)
    {
        comparisonManager = null;
        diffService = null;
        changeService = null;
        differenceBaseType = null;

        try
        {
            Type? compFactory = FindLoadedType("Altium.WorkspaceManager.Comparators", "Altium.WorkspaceManager.Comparators.ComparisonManagerFactory");
            Type? diffFactory = FindLoadedType("Altium.WorkspaceManager.Differences", "Altium.WorkspaceManager.Differences.DifferenceServiceFactory");
            Type? changeFactory = FindLoadedType("Altium.WorkspaceManager.Changes", "Altium.WorkspaceManager.Changes.ChangeServiceFactory");
            differenceBaseType = FindLoadedType("Altium.WorkspaceManager.Differences", "Altium.WorkspaceManager.Differences.Difference");

            if (compFactory == null || diffFactory == null || changeFactory == null || differenceBaseType == null)
            {
                return false;
            }

            comparisonManager = compFactory.GetProperty("ComparisonManager", BindingFlags.Public | BindingFlags.Static)?.GetValue(null);
            diffService = diffFactory.GetProperty("DifferenceService", BindingFlags.Public | BindingFlags.Static)?.GetValue(null);
            changeService = changeFactory.GetProperty("ChangeService", BindingFlags.Public | BindingFlags.Static)?.GetValue(null);

            return comparisonManager != null && diffService != null && changeService != null;
        }
        catch (Exception ex)
        {
            ModuleLog.Info("TryResolveEcoServices probe notice: " + (ex.InnerException ?? ex).Message);
            return false;
        }
    }

    private static Type? FindLoadedType(string assemblyName, string fullTypeName)
    {
        foreach (Assembly asm in AppDomain.CurrentDomain.GetAssemblies())
        {
            if (string.Equals(asm.GetName().Name, assemblyName, StringComparison.OrdinalIgnoreCase))
            {
                Type? t = asm.GetType(fullTypeName, throwOnError: false);
                if (t != null)
                {
                    return t;
                }
            }
        }

        // Cold-start Altium Designer 25/26 loads WorkspaceManager ECO assemblies lazily on first
        // use. Attempt normal Assembly.Load first, then load from Altium's System\ directory beside
        // IProject so AD 25/26 cold starts work while AD 24.10 (missing those DLLs) still returns null.
        Assembly? loaded = null;
        try
        {
            loaded = Assembly.Load(new AssemblyName(assemblyName));
        }
        catch
        {
        }

        if (loaded == null)
        {
            try
            {
                string? hostDir = Path.GetDirectoryName(typeof(IProject).Assembly.Location);
                if (!string.IsNullOrEmpty(hostDir))
                {
                    string candidate = Path.Combine(hostDir, assemblyName + ".dll");
                    if (File.Exists(candidate))
                    {
                        loaded = System.Runtime.Loader.AssemblyLoadContext.Default.LoadFromAssemblyPath(candidate);
                    }
                }
            }
            catch
            {
            }
        }

        return loaded?.GetType(fullTypeName, throwOnError: false);
    }

    private static MethodInfo? FindEcoMethod(object target, string methodName, Type[]? paramTypes, string? preferredInterface)
    {
        Type runtimeType = target.GetType();
        const BindingFlags Flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;

        MethodInfo? found = paramTypes != null
            ? runtimeType.GetMethod(methodName, Flags, null, paramTypes, null)
            : runtimeType.GetMethod(methodName, Flags);
        if (found != null)
        {
            return found;
        }

        if (!string.IsNullOrEmpty(preferredInterface))
        {
            foreach (Type iface in runtimeType.GetInterfaces())
            {
                if (string.Equals(iface.Name, preferredInterface, StringComparison.Ordinal))
                {
                    found = paramTypes != null
                        ? iface.GetMethod(methodName, Flags, null, paramTypes, null)
                        : iface.GetMethod(methodName, Flags);
                    if (found != null)
                    {
                        return found;
                    }
                }
            }
        }

        foreach (Type iface in runtimeType.GetInterfaces())
        {
            found = paramTypes != null
                ? iface.GetMethod(methodName, Flags, null, paramTypes, null)
                : iface.GetMethod(methodName, Flags);
            if (found != null)
            {
                return found;
            }
        }

        return null;
    }

    private static MethodInfo RequireEcoMethod(object target, string methodName, Type[]? paramTypes, string? preferredInterface) =>
        FindEcoMethod(target, methodName, paramTypes, preferredInterface)
        ?? throw new OperationException(
            500,
            "eco_unavailable",
            "Altium ECO service " + target.GetType().Name + " does not expose expected method " + methodName + ".");

    private static string ReadEcoModificationRawKind(object mod)
    {
        try
        {
            MethodInfo? m = FindEcoMethod(mod, "GetModificationKind", Type.EmptyTypes, "IModification2");
            if (m != null)
            {
                string? kindStr = InvokeUnwrapped(m, mod, null)?.ToString();
                if (!string.IsNullOrWhiteSpace(kindStr))
                {
                    return kindStr.Trim();
                }
            }
        }
        catch
        {
        }

        return mod.GetType().Name;
    }

    private static string ReadEcoString(object mod, string methodName, string preferredInterface)
    {
        try
        {
            MethodInfo? m = FindEcoMethod(mod, methodName, Type.EmptyTypes, preferredInterface);
            if (m != null)
            {
                return (InvokeUnwrapped(m, mod, null) as string ?? string.Empty).Trim();
            }
        }
        catch
        {
        }

        return string.Empty;
    }

    private static bool ReadEcoBool(object mod, string methodName, string preferredInterface, bool fallback)
    {
        try
        {
            MethodInfo? m = FindEcoMethod(mod, methodName, Type.EmptyTypes, preferredInterface);
            if (m != null && InvokeUnwrapped(m, mod, null) is bool b)
            {
                return b;
            }
        }
        catch
        {
        }

        return fallback;
    }

    private static TModificationStatus ReadEcoStatus(object mod)
    {
        try
        {
            MethodInfo? m = FindEcoMethod(mod, "GetStatus", Type.EmptyTypes, "IModification2");
            if (m != null)
            {
                object? raw = InvokeUnwrapped(m, mod, null);
                if (raw is TModificationStatus status)
                {
                    return status;
                }

                if (raw != null)
                {
                    return (TModificationStatus)Convert.ToInt32(raw, CultureInfo.InvariantCulture);
                }
            }
        }
        catch
        {
        }

        return TModificationStatus.eStatusNone;
    }

    private static string MapEcoModificationStatus(bool enabled, TModificationStatus status)
    {
        if (!enabled)
        {
            return "skipped";
        }

        return status switch
        {
            TModificationStatus.eStatusPassedVerification => "ok",
            TModificationStatus.eStatusPassedExecution => "ok",
            TModificationStatus.eStatusFailedVerification => "error",
            TModificationStatus.eStatusFailedExecution => "error",
            TModificationStatus.eStatusIsNotSupported => "warning",
            _ => "pending",
        };
    }

    [System.Runtime.InteropServices.ComVisible(true)]
    [System.Runtime.InteropServices.ClassInterface(System.Runtime.InteropServices.ClassInterfaceType.None)]
    private sealed class ManagedVcsFileNames : RT_VCSFileNames.IVcsFileNames
    {
        private readonly List<(string Path, int Value)> items = new();

        public void Add(string argFileName) => items.Add((argFileName ?? string.Empty, 0));

        public void AddStrings(RT_VCSFileNames.IVcsFileNames argFileNames)
        {
            if (argFileNames == null) return;
            int n = argFileNames.GetCount();
            for (int i = 0; i < n; i++) items.Add((argFileNames.GetItems(i) ?? string.Empty, argFileNames.GetValues(i)));
        }

        public void AddValue(string argFileName, int argValue) => items.Add((argFileName ?? string.Empty, argValue));

        public void Clear() => items.Clear();

        public void Delete(int argIndex)
        {
            if (argIndex >= 0 && argIndex < items.Count) items.RemoveAt(argIndex);
        }

        public int GetCount() => items.Count;

        public string GetItems(int argIndex) => argIndex >= 0 && argIndex < items.Count ? items[argIndex].Path : string.Empty;

        public int GetValues(int argIndex) => argIndex >= 0 && argIndex < items.Count ? items[argIndex].Value : 0;

        public int IndexOf(string argFileName)
        {
            for (int i = 0; i < items.Count; i++)
            {
                if (string.Equals(items[i].Path, argFileName, StringComparison.OrdinalIgnoreCase)) return i;
            }

            return -1;
        }
    }
}
