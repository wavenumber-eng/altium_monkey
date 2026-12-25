using System;
using System.Windows.Forms;
using DXP;
using RT_ClientServerInterface;

namespace AgentMonkey.Altium.Docs;

/// <summary>
/// Center-pane Altium document tab that displays the Agent Monkey Monkey Kit
/// HTML documentation inside Altium's built-in <c>WebAppHost</c> browser.
/// Single-instance deduped via <see cref="INavigateAttributes"/>.
/// </summary>
internal sealed class AgentMonkeyDocsDocument : ServerDocument, IServerDocument2, IServerDocumentEx, INavigateAttributes
{
    internal const string DocumentKind = "AgentMonkeyDocs";
    internal const string TabCaption = "Agent Monkey Docs";
    internal const string DocsAddressKey = "DXPProcess://WorkspaceManager:OpenObject?ObjectKind=NewAnything|Kind=" + DocumentKind;
    internal const string ReportAddressKey = "DXPProcess://WorkspaceManager:OpenObject?ObjectKind=NewAnything|Kind=" + DocumentKind + "|Role=Report";

    private readonly string addressKey;
    private readonly IExternalForm browserForm;
    private readonly IHTMLViewExternalForm htmlView;
    private bool browserClosed;
    private string lastUrl = string.Empty;
    private string caption = TabCaption;

    internal bool BrowserAvailable => htmlView != null && !browserClosed;

    internal bool IsDocsRole => string.Equals(addressKey, DocsAddressKey, StringComparison.OrdinalIgnoreCase);

    internal void SetTabCaption(string newCaption)
    {
        if (!string.IsNullOrWhiteSpace(newCaption))
        {
            caption = newCaption.Trim();
            try
            {
                base.SetDisplayName(caption);
            }
            catch
            {
            }
        }
    }

    internal AgentMonkeyDocsDocument(
        IServerModule serverModule,
        IClient client,
        string argKind,
        string argFileName,
        string initialUrl,
        bool isDocsRole = true)
        : base(serverModule, argKind, argFileName)
    {
        addressKey = isDocsRole ? DocsAddressKey : ReportAddressKey;
        browserForm = WebAppHostBrowserFactory.CreateSimpleBrowserForm(client, out string reason);
        var editorForm = new ServerEditorForm();
        if (browserForm != null)
        {
            var browserHost = new ExternalFormComponent(editorForm);
            browserHost.SetExternalForm(browserForm);
            htmlView = browserForm as IHTMLViewExternalForm;
        }
        else
        {
            editorForm.Controls.Add(new Label
            {
                Dock = DockStyle.Fill,
                AutoSize = false,
                Text = "Agent Monkey documentation web view is unavailable.\r\n\r\n" + reason +
                    "\r\n\r\nURL: " + (initialUrl ?? string.Empty) +
                    "\r\nLog: " + ModuleLog.Path,
            });
            ModuleLog.Info("AgentMonkeyDocsDocument: web view unavailable - " + reason);
        }

        var editorView = new ServerDocumentEditorView(editorForm, DocumentKind, this);
        AddView(editorView);

        if (!string.IsNullOrWhiteSpace(initialUrl))
        {
            NavigateTo(initialUrl);
        }
    }

    internal void NavigateTo(string url)
    {
        if (string.IsNullOrWhiteSpace(url) || browserClosed)
        {
            return;
        }

        try
        {
            lastUrl = url;
            htmlView?.NavigateTo(url);
        }
        catch (Exception exception)
        {
            ModuleLog.Info("AgentMonkeyDocsDocument.NavigateTo failed: " + exception.Message);
        }
    }

    internal void Refresh()
    {
        if (browserClosed)
        {
            return;
        }

        try
        {
            if (browserForm is INavigatorView navigator)
            {
                navigator.Refresh();
                return;
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("AgentMonkeyDocsDocument.Refresh failed: " + exception.Message);
        }

        if (!string.IsNullOrWhiteSpace(lastUrl))
        {
            NavigateTo(lastUrl);
        }
    }

    internal void Close()
    {
        if (browserClosed)
        {
            return;
        }

        browserClosed = true;
        try
        {
            (browserForm as INavigatorView)?.Close();
        }
        catch (Exception exception)
        {
            ModuleLog.Info("AgentMonkeyDocsDocument.Close failed: " + exception.Message);
        }
    }

    public override bool OwnsFile() => false;

    public override bool GetSupportsOwnSave() => false;

    public override bool GetModified() => false;

    public override void SetModified(bool argValue)
    {
    }

    public override void SetFileModifiedDate(double argValue)
    {
    }

    public override void UpdateModifiedDate()
    {
    }

    public override void AcquireDataFileHandle()
    {
    }

    public override void ReleaseDataFileHandle()
    {
    }

    public override void AcquireFileOwnership()
    {
    }

    public override void ReleaseFileOwnership()
    {
    }

    public override void DocumentDirectoryChanged()
    {
    }

    public override bool DoFileLoad()
    {
        Refresh();
        return true;
    }

    public override bool DoFileSave(string argKind) => true;

    public override bool DoSafeFileSave(string argKind) => true;

    public override bool DoSafeChangeFileNameAndSave(string argNewFileName, string argKind) => true;

    public override bool SupportsReload() => browserForm != null;

    public override bool WarnIfOwnedByOther(TFileOwnershipWarningLevel argWarningLevel) => false;

    public override bool CanCreateSnippet(IServerDocumentView argView, TSnippetCreationMode argMode, bool argContextSensitive) => false;

    public override bool CreateSnippetFile(IServerDocumentView argView, string argSnippetFilePath, TSnippetCreationMode argMode, bool argContextSensitive) => false;

    public override bool CanPlaceSnippet(string argSnippetPath) => false;

    public override void PlaceSnippet(string argSnippetAddress, IServerDocumentView argView)
    {
    }

    public override IServerDocumentView GetSnippetView() => null;

    public override void ZoomSnippetContents()
    {
    }

    public override bool CompareWithShadow(IServerDocument argShadowDoc, IServerView argCompareView) => false;

    public override string GetContextHelpTopicName() => string.Empty;

    string IServerDocument2.GetDisplayName() => caption;

    void IServerDocument2.SetDisplayName(string argValue)
    {
        if (!string.IsNullOrWhiteSpace(argValue))
        {
            caption = argValue;
        }

        base.SetDisplayName(argValue);
    }

    string IServerDocument2.GetOpenDocumentId() => base.GetOpenDocumentId();

    public void PlaceSnippetWithAnalytics(string argSnippetAddress, string argVaultGuid, string argItemRevisionGuid, IServerDocumentView argView, bool argAsBlock)
    {
    }

    public void PlaceSnippetAsBlock(string argSnippetAddress, IServerDocumentView argView)
    {
    }

    public void RemoveViewByName(string argViewName)
    {
        IServerDocumentView view = base.GetViewByName(argViewName);
        if (view == null)
        {
            return;
        }

        RemoveView(view);
        Close();
    }

    // INavigateAttributes

    public string GetAddress() => addressKey;

    public string GetCaption() => caption;

    public bool IsSameAddress(string argnAddress) =>
        argnAddress != null && argnAddress.Equals(addressKey, StringComparison.OrdinalIgnoreCase);

    public bool SupportsProtocol(string argProtocol) => false;
}
