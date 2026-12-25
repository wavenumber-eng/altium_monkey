using System;
using DXP;
using RT_ClientServerInterface;
using RT_WebAppHost;

namespace AgentMonkey.Altium.Docs;

/// <summary>
/// Builds an embedded browser form via Altium's <c>WebAppHost</c> server module
/// (CefSharp / WebView2, matching Altium's own engagement tabs). Passing null
/// for <c>IWebSessionManager</c> keeps Altium 365 cookies out of local docs.
/// </summary>
internal static class WebAppHostBrowserFactory
{
    internal static IExternalForm CreateSimpleBrowserForm(IClient client, out string failureReason)
    {
        failureReason = string.Empty;
        try
        {
            IClient resolved = client ?? GlobalVars.Client;
            if (resolved == null)
            {
                failureReason = "Altium IClient is null; cannot host web view.";
                return null;
            }

            IWebAppHostModule webHost = resolved.GetServerModuleByName("WebAppHost") as IWebAppHostModule;
            if (webHost == null)
            {
                failureReason = "Altium 'WebAppHost' server module is unavailable.";
                return null;
            }

            var options = new TBrowserOptions(TBrowserOptionsValues.boUseThemedBackground);
            IExternalForm browserForm = webHost.CreateSimpleBrowserForm(null, options);
            if (browserForm == null)
            {
                failureReason = "WebAppHost.CreateSimpleBrowserForm returned null.";
                return null;
            }

            return browserForm;
        }
        catch (Exception exception)
        {
            failureReason = "WebAppHostBrowserFactory failed: " + exception.Message;
            ModuleLog.Info(failureReason);
            return null;
        }
    }
}
