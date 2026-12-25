#nullable enable

using System;
using System.Collections.Generic;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Threading;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;

namespace AgentMonkey.Altium;

/// <summary>
/// Operations only an Altium started by the Agent Monkey host-test runner
/// accepts. The runner marks its Altium with an environment variable.
/// </summary>
internal sealed class HostTestOperations
{
    internal const string EnvironmentVariable = "AGENT_MONKEY_HOST_TEST";

    private readonly Dispatcher dispatcher;
    private readonly RT_ClientServerInterface.IClient client;
    private readonly Panel.PanelHost panel;

    internal HostTestOperations(Dispatcher dispatcher, RT_ClientServerInterface.IClient client, Panel.PanelHost panel)
    {
        this.dispatcher = dispatcher;
        this.client = client;
        this.panel = panel;
    }

    internal static bool IsHostTestSession =>
        string.Equals(Environment.GetEnvironmentVariable(EnvironmentVariable), "1", StringComparison.Ordinal);

    internal void Register(IDictionary<string, HostOperation> operations)
    {
        operations["host_test_quit"] = Quit;
        operations["host_test_modal"] = Modal;
        operations["host_test_compile_probe"] = (input, writer) =>
        {
            RequireHostTestSession("host_test_compile_probe");
            CompileProbe.Write(input, writer, client);
        };
        operations["host_test_pcb_probe"] = (input, writer) =>
        {
            RequireHostTestSession("host_test_pcb_probe");
            PcbProbe.Write(input, writer, client);
        };
        operations["host_test_rename_net_label"] = RenameNetLabel;
        operations["host_test_document_action"] = DocumentAction;
        operations["host_test_panel_state"] = (input, writer) =>
        {
            RequireHostTestSession("host_test_panel_state");
            panel.WriteState(input, writer);
        };
    }

    /// <summary>Undoes the last edit of a schematic, PCB, or library document as Ctrl+Z does (Sch:Undo / PCB:Undo), or saves it.</summary>
    private void DocumentAction(JsonElement input, Utf8JsonWriter writer)
    {
        RequireHostTestSession("host_test_document_action");
        string requested = input.GetProperty("document_path").GetString()!;
        string action = input.GetProperty("action").GetString()!;
        if (LiveDesign.FindOpenProject(requested) is RT_Workspace.IProject project)
        {
            SaveProject(project, action);
            Ack(writer);
            return;
        }

        string path = LiveDesign.FindProjectDocument(requested)?.DM_FullPath() ?? throw OperationException.NotFound(
            "document_not_found", "No open project has the document " + requested + ".");
        RT_ClientServerInterface.IServerDocument server = client.GetDocumentByPath(path) ??
            throw OperationException.NotFound("document_not_open", path + " is not open as a client document.");
        if (action == "undo")
        {
            // Sch:Undo / PCB:Undo acts on the document in the active editor tab.
            client.ShowDocument(server);
            string kind = server.GetKind() ?? string.Empty;
            string undoCmd = kind.Equals("PCB", StringComparison.OrdinalIgnoreCase) || kind.Equals("PCBLIB", StringComparison.OrdinalIgnoreCase)
                ? "PCB:Undo"
                : "Sch:Undo";
            DXP.Utils.RunCommand(undoCmd, string.Empty);
        }
        else if (!server.DoSafeFileSave("Binary"))
        {
            // The argument is a file format, as Altium's local history service passes it, not the document kind.
            throw new OperationException(500, "save_failed", "Altium did not save " + path + ".");
        }

        ModuleLog.Info("host-test " + action + " on " + path + "; modified=" + server.GetModified());
        Ack(writer);
    }

    private void SaveProject(RT_Workspace.IProject project, string action)
    {
        string path = project.DM_ProjectFullPath();
        if (action != "save")
        {
            throw OperationException.BadInput("A project can only be saved.");
        }

        RT_ClientServerInterface.IServerDocument server = project.DM_ServerDocument() ?? client.GetDocumentByPath(path) ??
            throw OperationException.NotFound("document_not_open", path + " is not open as a client document.");
        string kind = server.GetKind() ?? string.Empty;
        bool saved = server.DoSafeFileSave(kind) || server.DoFileSave(kind);
        ModuleLog.Info("host-test save on project " + path + " (" + kind + "); saved=" + saved + " modified=" + server.GetModified());
        if (!saved)
        {
            throw new OperationException(500, "save_failed", "Altium did not save " + path + ".");
        }
    }

    /// <summary>
    /// An in-memory edit for the unsaved-edits probe, made the way the interop
    /// plugin's guarded edit (SchNamedFields) makes one: on the client document,
    /// inside the SCH process bracket and the robot manager's modify messages.
    /// </summary>
    private void RenameNetLabel(JsonElement input, Utf8JsonWriter writer)
    {
        RequireHostTestSession("host_test_rename_net_label");
        string requested = input.GetProperty("document_path").GetString()!;
        string uniqueId = input.GetProperty("unique_id").GetString()!;
        string text = input.GetProperty("text").GetString()!;
        string path = LiveDesign.FindProjectDocument(requested)?.DM_FullPath() ?? throw OperationException.NotFound(
            "document_not_found", "No open project has the document " + requested + ".");
        RT_ClientServerInterface.IServerDocument server = client.GetDocumentByPath(path) ?? client.OpenDocument("SCH", path) ??
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + " as a client document.");
        Rt_Schematic.ISch_Document document = LiveDesign.SchServer.GetSchDocumentByPath(path) ??
            throw new OperationException(500, "document_not_open", "The schematic server has no document " + path + ".");
        Rt_Schematic.ISch_NetLabel? label = null;
        LiveDesign.Iterate(document, Rt_Schematic.TIterationDepth.eIterateFirstLevel, item =>
        {
            if (item.GetState_ObjectId() == Rt_Schematic.TObjectId.eNetLabel && item.GetState_UniqueId() == uniqueId)
            {
                label = (Rt_Schematic.ISch_NetLabel)item;
                return false;
            }

            return true;
        });
        if (label == null)
        {
            throw OperationException.NotFound("object_not_found", "No net label " + uniqueId + " on " + path + ".");
        }

        RT_ClientServerInterface.IProcessControl process = client.GetServerModuleByName("SCH").GetProcessControl();
        Rt_Schematic.ISch_RobotManager robots = LiveDesign.SchServer.GetState_RobotManager();
        process.PreProcess(null, null);
        try
        {
            robots.SendMessage(label, null, SchModifyBegin, null);
            try
            {
                label.SetState_Text(text);
                label.GraphicallyInvalidate();
            }
            finally
            {
                robots.SendMessage(label, null, SchModifyEnd, null);
            }
        }
        finally
        {
            process.PostProcess(null, null);
        }

        server.SetModified(true);
        ModuleLog.Info("host-test renamed net label " + uniqueId + " on " + path);
        Ack(writer);
    }

    // Robot-manager messages that bracket a change to one object (SCHM_BeginModify, SCHM_EndModify).
    private const ushort SchModifyBegin = 2;
    private const ushort SchModifyEnd = 3;

    private void Quit(JsonElement input, Utf8JsonWriter writer)
    {
        RequireHostTestSession("host_test_quit");
        ModuleLog.Info("host-test quit requested");
        After(TimeSpan.FromMilliseconds(500), () =>
        {
            try
            {
                DXP.Utils.RunCommand("Client:QuitFromEDAClient", string.Empty);
            }
            catch (Exception exception)
            {
                // Some Altium versions fault in this command when it is not started from the command line.
                ModuleLog.Info("Client:QuitFromEDAClient failed (" + exception.Message + "); closing the main window instead: " +
                    AltiumModalState.PostClose(client));
            }
        });
        Ack(writer);
    }

    private void Modal(JsonElement input, Utf8JsonWriter writer)
    {
        RequireHostTestSession("host_test_modal");
        int seconds = input.GetProperty("seconds").GetInt32();
        ModuleLog.Info("host-test modal dialog for " + seconds + " s");

        // A modal that closes itself; it never waits for a person, so it cannot hang a hidden desktop.
        After(TimeSpan.FromMilliseconds(100), () =>
        {
            var window = new Window
            {
                Title = "Agent Monkey host test",
                Width = 320,
                Height = 120,
                ShowInTaskbar = false,
                WindowStartupLocation = WindowStartupLocation.CenterScreen,
            };
            IntPtr owner = AltiumModalState.MainWindow(client);
            if (owner != IntPtr.Zero)
            {
                new WindowInteropHelper(window).Owner = owner;
            }

            // The tick runs inside the modal loop, so it records what the busy check sees while the dialog is open.
            var timer = new DispatcherTimer(TimeSpan.FromSeconds(seconds), DispatcherPriority.Normal, (_, _) =>
            {
                ModuleLog.Info("closing host-test modal; busy=" + AltiumModalState.MainWindowIsDisabled(client) +
                    "; windows: " + AltiumModalState.Describe(client));
                window.Close();
            }, dispatcher);
            window.Closed += (_, _) => timer.Stop();
            timer.Start();
            window.ShowDialog();
        });
        Ack(writer);
    }

    private static void RequireHostTestSession(string operation)
    {
        if (!IsHostTestSession)
        {
            throw new OperationException(403, "not_host_test", operation + " is accepted only by an Altium started by the Agent Monkey host-test runner.");
        }
    }

    /// <summary>Runs <paramref name="action"/> on the UI thread after the current response has been sent.</summary>
    private void After(TimeSpan delay, Action action) =>
        _ = Task.Delay(delay).ContinueWith(
            _ => dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(() =>
            {
                try
                {
                    action();
                }
                catch (Exception exception)
                {
                    ModuleLog.Info("host-test action failed: " + exception.Message);
                }
            })),
            TaskScheduler.Default);

    private static void Ack(Utf8JsonWriter writer)
    {
        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.host_test_ack");
        writer.WriteString("version", "a0");
        writer.WriteEndObject();
    }
}
