using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

namespace AgentMonkey.Core.Terminal;

/// <summary>
/// Hosts a child process inside a Windows Pseudo Console (ConPTY, Windows 10 1809+)
/// bound to a <c>JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE</c> Job Object.
/// Always passes <c>bInheritHandles = false</c> so child agents never inherit
/// Altium file handles or the loopback server socket, and always calls
/// <c>ClosePseudoConsole</c> before closing pipe handles to prevent <c>ReadFile</c> deadlocks.
/// </summary>
public sealed class ConPtyProcess : IDisposable
{
    private const int ProcThreadAttributePseudoConsole = 0x00020016;
    private const uint ExtendedStartupInfoPresent = 0x00080000;
    private const uint CreateUnicodeEnvironment = 0x00000400;
    private const uint CreateSuspended = 0x00000004;
    private const int StartfUseStdHandles = 0x00000100;
    private const int JobObjectExtendedLimitInformation = 9;
    private const uint JobObjectLimitKillOnJobClose = 0x00002000;
    private const uint StillActive = 259;

    private readonly object ptyGate = new();
    private readonly object writeGate = new();
    private IntPtr hPC;
    private IntPtr hJob;
    private IntPtr hProcess;
    private SafeFileHandle? inputWriteHandle;
    private SafeFileHandle? outputReadHandle;
    private FileStream? inputStream;
    private FileStream? outputStream;
    private RegisteredWaitHandle? exitWaitRegistration;
    private WaitHandle? processWaitEvent;
    private readonly TaskCompletionSource<int> exitedTcs = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private int disposed;
    private int pseudoConsoleClosed;
    private int exitNotified;

    private ConPtyProcess(
        int processId,
        IntPtr hPC,
        IntPtr hJob,
        IntPtr hProcess,
        SafeFileHandle inputWriteHandle,
        SafeFileHandle outputReadHandle)
    {
        ProcessId = processId;
        this.hPC = hPC;
        this.hJob = hJob;
        this.hProcess = hProcess;
        this.inputWriteHandle = inputWriteHandle;
        this.outputReadHandle = outputReadHandle;
        inputStream = new FileStream(inputWriteHandle, FileAccess.Write, 4096, isAsync: false);
        outputStream = new FileStream(outputReadHandle, FileAccess.Read, 4096, isAsync: false);

        RegisterProcessExitMonitor();
    }

    public int ProcessId { get; }

    public bool HasExited => exitedTcs.Task.IsCompleted;

    public Task<int> ExitedTask => exitedTcs.Task;

    /// <summary>Starts a command inside a new Windows ConPTY attached to a kill-on-close Job Object.</summary>
    public static ConPtyProcess Start(
        string commandLine,
        string workingDirectory,
        short cols = 120,
        short rows = 32,
        IReadOnlyDictionary<string, string>? environmentOverrides = null)
    {
        if (!OperatingSystem.IsWindows())
        {
            throw new PlatformNotSupportedException("ConPTY terminal sessions require Windows 10 1809 or later.");
        }

        if (string.IsNullOrWhiteSpace(commandLine))
        {
            throw new ArgumentException("Command line must not be empty.", nameof(commandLine));
        }

        cols = Clamp(cols, (short)2, (short)500);
        rows = Clamp(rows, (short)1, (short)200);

        SafeFileHandle? ptyInRead = null;
        SafeFileHandle? ptyInWrite = null;
        SafeFileHandle? ptyOutRead = null;
        SafeFileHandle? ptyOutWrite = null;
        IntPtr hPC = IntPtr.Zero;
        IntPtr attrList = IntPtr.Zero;
        bool attrListInitialized = false;
        IntPtr envBlockPtr = IntPtr.Zero;
        IntPtr hJob = IntPtr.Zero;
        PROCESS_INFORMATION procInfo = default;

        try
        {
            var sa = new SECURITY_ATTRIBUTES
            {
                nLength = Marshal.SizeOf<SECURITY_ATTRIBUTES>(),
                lpSecurityDescriptor = IntPtr.Zero,
                bInheritHandle = false,
            };

            if (!CreatePipe(out ptyInRead, out ptyInWrite, ref sa, 0))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "CreatePipe (input) failed.");
            }

            if (!CreatePipe(out ptyOutRead, out ptyOutWrite, ref sa, 0))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "CreatePipe (output) failed.");
            }

            int hr = CreatePseudoConsole(new COORD(cols, rows), ptyInRead, ptyOutWrite, 0, out hPC);
            if (hr != 0)
            {
                throw new Win32Exception(hr, "CreatePseudoConsole failed with HRESULT 0x" + hr.ToString("X8") + ".");
            }

            // ConPTY duplicated its pipe ends; close our copies immediately so EOF propagates cleanly.
            ptyInRead.Dispose();
            ptyInRead = null;
            ptyOutWrite.Dispose();
            ptyOutWrite = null;

            IntPtr lpSize = IntPtr.Zero;
            InitializeProcThreadAttributeList(IntPtr.Zero, 1, 0, ref lpSize);
            if (lpSize == IntPtr.Zero)
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "InitializeProcThreadAttributeList size query failed.");
            }

            attrList = Marshal.AllocHGlobal(lpSize);
            if (!InitializeProcThreadAttributeList(attrList, 1, 0, ref lpSize))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "InitializeProcThreadAttributeList failed.");
            }

            attrListInitialized = true;

            if (!UpdateProcThreadAttribute(
                attrList,
                0,
                (IntPtr)ProcThreadAttributePseudoConsole,
                hPC,
                (IntPtr)IntPtr.Size,
                IntPtr.Zero,
                IntPtr.Zero))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "UpdateProcThreadAttribute(PSEUDOCONSOLE) failed.");
            }

            var startupInfo = new STARTUPINFOEX
            {
                StartupInfo = new STARTUPINFO
                {
                    cb = Marshal.SizeOf<STARTUPINFOEX>(),
                    // Setting STARTF_USESTDHANDLES with null std handles prevents CreateProcessW from
                    // copying the parent's redirected stdout/stdin pipes and binds the child cleanly to ConPTY.
                    dwFlags = StartfUseStdHandles,
                    hStdInput = IntPtr.Zero,
                    hStdOutput = IntPtr.Zero,
                    hStdError = IntPtr.Zero,
                },
                lpAttributeList = attrList,
            };

            byte[] envBytes = BuildUnicodeEnvironmentBlock(environmentOverrides);
            envBlockPtr = Marshal.AllocHGlobal(envBytes.Length);
            Marshal.Copy(envBytes, 0, envBlockPtr, envBytes.Length);

            var cmdBuilder = new StringBuilder(commandLine, Math.Max(commandLine.Length + 1, 1024));
            string? cwd = string.IsNullOrWhiteSpace(workingDirectory) || !Directory.Exists(workingDirectory)
                ? null
                : workingDirectory;

            // CRITICAL: bInheritHandles = false so child agents never inherit Altium file handles or sockets.
            bool created = CreateProcessW(
                null,
                cmdBuilder,
                IntPtr.Zero,
                IntPtr.Zero,
                bInheritHandles: false,
                ExtendedStartupInfoPresent | CreateUnicodeEnvironment | CreateSuspended,
                envBlockPtr,
                cwd,
                ref startupInfo,
                out procInfo);

            if (!created)
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "CreateProcessW failed for command: " + commandLine);
            }

            hJob = CreateKillOnCloseJobObject();
            if (hJob != IntPtr.Zero)
            {
                if (!AssignProcessToJobObject(hJob, procInfo.hProcess))
                {
                    // Non-fatal if an outer host job policy forbids nested assignment; Dispose still terminates.
                    CloseHandle(hJob);
                    hJob = IntPtr.Zero;
                }
            }

            if (ResumeThread(procInfo.hThread) == uint.MaxValue)
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "ResumeThread failed.");
            }

            CloseHandle(procInfo.hThread);
            procInfo.hThread = IntPtr.Zero;

            var instance = new ConPtyProcess(
                procInfo.dwProcessId,
                hPC,
                hJob,
                procInfo.hProcess,
                ptyInWrite,
                ptyOutRead);

            // Ownership transferred to the ConPtyProcess instance.
            hPC = IntPtr.Zero;
            hJob = IntPtr.Zero;
            procInfo.hProcess = IntPtr.Zero;
            ptyInWrite = null;
            ptyOutRead = null;
            return instance;
        }
        finally
        {
            if (attrListInitialized)
            {
                DeleteProcThreadAttributeList(attrList);
            }

            if (attrList != IntPtr.Zero)
            {
                Marshal.FreeHGlobal(attrList);
            }

            if (envBlockPtr != IntPtr.Zero)
            {
                Marshal.FreeHGlobal(envBlockPtr);
            }

            if (procInfo.hThread != IntPtr.Zero)
            {
                CloseHandle(procInfo.hThread);
            }

            if (procInfo.hProcess != IntPtr.Zero)
            {
                TerminateProcess(procInfo.hProcess, 1);
                CloseHandle(procInfo.hProcess);
            }

            if (hPC != IntPtr.Zero)
            {
                ClosePseudoConsole(hPC);
            }

            if (hJob != IntPtr.Zero)
            {
                CloseHandle(hJob);
            }

            ptyInRead?.Dispose();
            ptyOutWrite?.Dispose();
            ptyInWrite?.Dispose();
            ptyOutRead?.Dispose();
        }
    }

    /// <summary>Resizes the ConPTY viewport.</summary>
    public void Resize(short cols, short rows)
    {
        cols = Clamp(cols, (short)2, (short)500);
        rows = Clamp(rows, (short)1, (short)200);
        lock (ptyGate)
        {
            if (Volatile.Read(ref pseudoConsoleClosed) != 0 || hPC == IntPtr.Zero)
            {
                return;
            }

            ResizePseudoConsole(hPC, new COORD(cols, rows));
        }
    }

    /// <summary>Writes raw UTF-8/VT input bytes to the PTY input stream.</summary>
    public void WriteInput(byte[] data)
    {
        if (data is null || data.Length == 0)
        {
            return;
        }

        WriteInput(data, 0, data.Length);
    }

    /// <summary>Writes raw UTF-8/VT input bytes to the PTY input stream.</summary>
    public void WriteInput(byte[] data, int offset, int count)
    {
        if (data is null || count <= 0 || Volatile.Read(ref disposed) != 0)
        {
            return;
        }

        lock (writeGate)
        {
            FileStream? stream = inputStream;
            if (stream is null || Volatile.Read(ref disposed) != 0)
            {
                return;
            }

            try
            {
                stream.Write(data, offset, count);
                stream.Flush();
            }
            catch (Exception ex) when (ex is IOException or ObjectDisposedException)
            {
                // Pipe closed because process exited or was disposed.
            }
        }
    }

    /// <summary>Writes Ctrl+C (<c>\x03</c>) to the PTY input stream.</summary>
    public void SendInterrupt() => WriteInput(new byte[] { 0x03 });

    /// <summary>
    /// Streams raw ConPTY output chunks to <paramref name="onOutput"/> until EOF or cancellation.
    /// Runs blocking anonymous-pipe reads on a dedicated long-running task so thread-pool threads are never blocked.
    /// </summary>
    public Task ReadOutputLoopAsync(Func<byte[], int, Task> onOutput, CancellationToken cancellation)
    {
        if (onOutput is null)
        {
            throw new ArgumentNullException(nameof(onOutput));
        }

        return Task.Factory.StartNew(
            () => RunReadLoop(onOutput, cancellation),
            CancellationToken.None,
            TaskCreationOptions.LongRunning,
            TaskScheduler.Default);
    }

    private void RunReadLoop(Func<byte[], int, Task> onOutput, CancellationToken cancellation)
    {
        byte[] buffer = new byte[4096];
        FileStream? stream = outputStream;
        if (stream is null)
        {
            return;
        }

        try
        {
            while (true)
            {
                int read = stream.Read(buffer, 0, buffer.Length);
                if (read <= 0)
                {
                    break;
                }

                // Keep draining the pipe until EOF even after cancellation/disposal so
                // ClosePseudoConsole never blocks on a full output pipe buffer.
                if (cancellation.IsCancellationRequested || Volatile.Read(ref disposed) != 0)
                {
                    continue;
                }

                byte[] copy = new byte[read];
                Buffer.BlockCopy(buffer, 0, copy, 0, read);
                onOutput(copy, read).GetAwaiter().GetResult();
            }
        }
        catch (Exception ex) when (ex is IOException or ObjectDisposedException or OperationCanceledException)
        {
            // Expected on normal shutdown / ClosePseudoConsole.
        }
    }

    private void RegisterProcessExitMonitor()
    {
        if (hProcess == IntPtr.Zero)
        {
            return;
        }

        // Duplicate the process handle so the WaitHandle owns its duplicate independently of Dispose().
        if (!DuplicateHandle(
            GetCurrentProcess(),
            hProcess,
            GetCurrentProcess(),
            out SafeWaitHandle duplicated,
            0,
            false,
            DuplicateSameAccess))
        {
            return;
        }

        processWaitEvent = new SafeWaitHandleWrapper(duplicated);
        exitWaitRegistration = ThreadPool.RegisterWaitForSingleObject(
            processWaitEvent,
            OnProcessSignaled,
            state: null,
            millisecondsTimeOutInterval: Timeout.Infinite,
            executeOnlyOnce: true);
    }

    private sealed class SafeWaitHandleWrapper : WaitHandle
    {
        public SafeWaitHandleWrapper(SafeWaitHandle handle)
        {
            SafeWaitHandle = handle;
        }
    }

    private void OnProcessSignaled(object? state, bool timedOut)
    {
        if (Volatile.Read(ref disposed) != 0)
        {
            return;
        }

        if (Interlocked.Exchange(ref exitNotified, 1) != 0)
        {
            return;
        }

        int exitCode = 0;
        lock (ptyGate)
        {
            if (hProcess != IntPtr.Zero && GetExitCodeProcess(hProcess, out uint raw) && raw != StillActive)
            {
                exitCode = unchecked((int)raw);
            }
        }

        // Give conhost a brief moment to flush final output bytes before closing the pseudo console
        // so the output pipe sends clean EOF and ReadFile never hangs after the child exits.
        _ = Task.Run(async () =>
        {
            try
            {
                await Task.Delay(60).ConfigureAwait(false);
            }
            catch
            {
            }

            ClosePseudoConsoleOnce();
            exitedTcs.TrySetResult(exitCode);
        });
    }

    private void ClosePseudoConsoleOnce()
    {
        if (Interlocked.Exchange(ref pseudoConsoleClosed, 1) != 0)
        {
            return;
        }

        IntPtr toClose;
        lock (ptyGate)
        {
            toClose = hPC;
            hPC = IntPtr.Zero;
        }

        if (toClose != IntPtr.Zero)
        {
            ClosePseudoConsole(toClose);
        }
    }

    public void Dispose()
    {
        if (Interlocked.Exchange(ref disposed, 1) != 0)
        {
            return;
        }

        // Unregister the exit wait callback BEFORE terminating the process/job so teardown
        // does not fire a spurious OnProcessSignaled callback.
        try
        {
            RegisteredWaitHandle? reg = exitWaitRegistration;
            exitWaitRegistration = null;
            if (reg is not null)
            {
                var unregistered = new ManualResetEvent(false);
                if (reg.Unregister(unregistered))
                {
                    if (unregistered.WaitOne(TimeSpan.FromMilliseconds(250)))
                    {
                        unregistered.Dispose();
                    }
                }
                else
                {
                    unregistered.Dispose();
                }
            }
        }
        catch
        {
        }

        // Terminate the child process tree BEFORE closing the pseudo console so an actively
        // outputting child (or one ignoring CTRL_CLOSE_EVENT) cannot stall ClosePseudoConsole
        // on Altium's UI thread during shutdown.
        IntPtr job = Interlocked.Exchange(ref hJob, IntPtr.Zero);
        if (job != IntPtr.Zero)
        {
            CloseHandle(job);
        }

        IntPtr proc;
        lock (ptyGate)
        {
            proc = hProcess;
            hProcess = IntPtr.Zero;
        }

        if (proc != IntPtr.Zero)
        {
            if (GetExitCodeProcess(proc, out uint raw) && raw == StillActive)
            {
                TerminateProcess(proc, 1);
            }

            CloseHandle(proc);
        }

        // CRITICAL: ClosePseudoConsole BEFORE closing pipe handles so any blocked ReadFile
        // receives clean EOF rather than deadlocking on synchronous pipe handle close.
        ClosePseudoConsoleOnce();

        processWaitEvent?.Dispose();
        processWaitEvent = null;

        lock (writeGate)
        {
            try { inputStream?.Dispose(); } catch { }
            inputStream = null;
        }

        try { outputStream?.Dispose(); } catch { }
        outputStream = null;
        try { inputWriteHandle?.Dispose(); } catch { }
        try { outputReadHandle?.Dispose(); } catch { }

        exitedTcs.TrySetResult(-1);
    }

    private static IntPtr CreateKillOnCloseJobObject()
    {
        IntPtr job = CreateJobObjectW(IntPtr.Zero, null);
        if (job == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            BasicLimitInformation = new JOBOBJECT_BASIC_LIMIT_INFORMATION
            {
                LimitFlags = JobObjectLimitKillOnJobClose,
            },
        };

        int length = Marshal.SizeOf<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>();
        if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, ref info, (uint)length))
        {
            CloseHandle(job);
            return IntPtr.Zero;
        }

        return job;
    }

    private static byte[] BuildUnicodeEnvironmentBlock(IReadOnlyDictionary<string, string>? overrides)
    {
        var merged = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (DictionaryEntry entry in Environment.GetEnvironmentVariables())
        {
            if (entry.Key is string k && !string.IsNullOrEmpty(k) && entry.Value is string v)
            {
                merged[k] = v;
            }
        }

        merged["TERM"] = "xterm-256color";
        merged["COLORTERM"] = "truecolor";

        if (overrides is not null)
        {
            foreach (KeyValuePair<string, string> kv in overrides)
            {
                if (!string.IsNullOrEmpty(kv.Key))
                {
                    merged[kv.Key] = kv.Value ?? string.Empty;
                }
            }
        }

        var sb = new StringBuilder();
        foreach (KeyValuePair<string, string> kv in merged)
        {
            sb.Append(kv.Key).Append('=').Append(kv.Value).Append('\0');
        }

        sb.Append('\0');
        return Encoding.Unicode.GetBytes(sb.ToString());
    }

    private static short Clamp(short value, short min, short max) =>
        value < min ? min : (value > max ? max : value);

    private const uint DuplicateSameAccess = 0x00000002;

    [StructLayout(LayoutKind.Sequential)]
    private struct COORD
    {
        public short X;
        public short Y;

        public COORD(short x, short y)
        {
            X = x;
            Y = y;
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SECURITY_ATTRIBUTES
    {
        public int nLength;
        public IntPtr lpSecurityDescriptor;
        [MarshalAs(UnmanagedType.Bool)]
        public bool bInheritHandle;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO
    {
        public int cb;
        public IntPtr lpReserved;
        public IntPtr lpDesktop;
        public IntPtr lpTitle;
        public int dwX;
        public int dwY;
        public int dwXSize;
        public int dwYSize;
        public int dwXCountChars;
        public int dwYCountChars;
        public int dwFillAttribute;
        public int dwFlags;
        public short wShowWindow;
        public short cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFOEX
    {
        public STARTUPINFO StartupInfo;
        public IntPtr lpAttributeList;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION
    {
        public IntPtr hProcess;
        public IntPtr hThread;
        public int dwProcessId;
        public int dwThreadId;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CreatePipe(
        out SafeFileHandle hReadPipe,
        out SafeFileHandle hWritePipe,
        ref SECURITY_ATTRIBUTES lpPipeAttributes,
        int nSize);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int CreatePseudoConsole(
        COORD size,
        SafeFileHandle hInput,
        SafeFileHandle hOutput,
        uint dwFlags,
        out IntPtr phPC);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int ResizePseudoConsole(IntPtr hPC, COORD size);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern void ClosePseudoConsole(IntPtr hPC);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool InitializeProcThreadAttributeList(
        IntPtr lpAttributeList,
        int dwAttributeCount,
        int dwFlags,
        ref IntPtr lpSize);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UpdateProcThreadAttribute(
        IntPtr lpAttributeList,
        uint dwFlags,
        IntPtr attribute,
        IntPtr lpValue,
        IntPtr cbSize,
        IntPtr lpPreviousValue,
        IntPtr lpReturnSize);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern void DeleteProcThreadAttributeList(IntPtr lpAttributeList);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CreateProcessW(
        string? lpApplicationName,
        StringBuilder lpCommandLine,
        IntPtr lpProcessAttributes,
        IntPtr lpThreadAttributes,
        [MarshalAs(UnmanagedType.Bool)] bool bInheritHandles,
        uint dwCreationFlags,
        IntPtr lpEnvironment,
        string? lpCurrentDirectory,
        ref STARTUPINFOEX lpStartupInfo,
        out PROCESS_INFORMATION lpProcessInformation);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint ResumeThread(IntPtr hThread);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateJobObjectW(IntPtr lpJobAttributes, string? lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetInformationJobObject(
        IntPtr hJob,
        int infoType,
        ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION lpJobObjectInfo,
        uint cbJobObjectInfoLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetExitCodeProcess(IntPtr hProcess, out uint lpExitCode);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool TerminateProcess(IntPtr hProcess, uint uExitCode);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll")]
    private static extern IntPtr GetCurrentProcess();

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool DuplicateHandle(
        IntPtr hSourceProcessHandle,
        IntPtr hSourceHandle,
        IntPtr hTargetProcessHandle,
        out SafeWaitHandle lpTargetHandle,
        uint dwDesiredAccess,
        [MarshalAs(UnmanagedType.Bool)] bool bInheritHandle,
        uint dwOptions);
}
