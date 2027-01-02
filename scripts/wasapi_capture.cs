using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace ResonixCapture
{
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    internal class MMDeviceEnumerator {}

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDeviceEnumerator
    {
        [PreserveSig] int EnumAudioEndpoints(int dataFlow, int dwStateMask, out IntPtr ppDevices);
        [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppEndpoint);
        [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string pwstrId, out IMMDevice ppDevice);
        [PreserveSig] int RegisterEndpointNotificationCallback(IntPtr pClient);
        [PreserveSig] int UnregisterEndpointNotificationCallback(IntPtr pClient);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDevice
    {
        [PreserveSig] int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
        [PreserveSig] int OpenPropertyStore(int stgmAccess, out IPropertyStore ppProperties);
        [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string ppstrId);
        [PreserveSig] int GetState(out int pdwState);
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct PROPERTYKEY
    {
        public Guid fmtid;
        public uint pid;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct PROPVARIANT
    {
        public ushort vt;
        public ushort wReserved1;
        public ushort wReserved2;
        public ushort wReserved3;
        public IntPtr p1;
        public IntPtr p2;
    }

    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IPropertyStore
    {
        [PreserveSig] int GetCount(out uint cProps);
        [PreserveSig] int GetAt(uint iProp, out PROPERTYKEY pkey);
        [PreserveSig] int GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioClient
    {
        [PreserveSig] int Initialize(int ShareMode, uint StreamFlags, long hnsBufferDuration, long hnsPeriodicity, IntPtr pFormat, IntPtr AudioSessionGuid);
        [PreserveSig] int GetBufferSize(out uint pNumBufferFrames);
        [PreserveSig] int GetStreamLatency(out long phnsLatency);
        [PreserveSig] int GetCurrentPadding(out uint pNumPaddingFrames);
        [PreserveSig] int IsFormatSupported(int ShareMode, IntPtr pFormat, out IntPtr ppClosestMatch);
        [PreserveSig] int GetMixFormat(out IntPtr ppDeviceFormat);
        [PreserveSig] int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);
        [PreserveSig] int Start();
        [PreserveSig] int Stop();
        [PreserveSig] int Reset();
        [PreserveSig] int SetEventHandle(IntPtr eventHandle);
        [PreserveSig] int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport, Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioCaptureClient
    {
        [PreserveSig] int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags, out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        [PreserveSig] int ReleaseBuffer(uint NumFramesRead);
        [PreserveSig] int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    [ComImport, Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionManager2
    {
        [PreserveSig] int GetAudioSessionControl(IntPtr AudioSessionGuid, uint StreamFlags, out IntPtr SessionControl);
        [PreserveSig] int GetSimpleAudioVolume(IntPtr AudioSessionGuid, uint StreamFlags, out IntPtr AudioVolume);
        [PreserveSig] int GetSessionEnumerator(out IAudioSessionEnumerator SessionEnum);
    }

    [ComImport, Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionEnumerator
    {
        [PreserveSig] int GetCount(out int SessionCount);
        [PreserveSig] int GetSession(int SessionCount, out IAudioSessionControl Session);
    }

    [ComImport, Guid("F4B1A599-7266-4319-A8CA-E70ACB11E8CD"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionControl
    {
        [PreserveSig] int GetState(out int pRetVal);
        [PreserveSig] int GetDisplayName([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
    }

    [ComImport, Guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionControl2
    {
        [PreserveSig] int GetState(out int pRetVal);
        [PreserveSig] int GetDisplayName([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        [PreserveSig] int SetDisplayName([MarshalAs(UnmanagedType.LPWStr)] string Value, ref Guid EventContext);
        [PreserveSig] int GetIconPath([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        [PreserveSig] int SetIconPath([MarshalAs(UnmanagedType.LPWStr)] string Value, ref Guid EventContext);
        [PreserveSig] int GetGroupingParam(out Guid pRetVal);
        [PreserveSig] int SetGroupingParam(ref Guid Override, ref Guid EventContext);
        [PreserveSig] int RegisterAudioSessionNotification(IntPtr NewNotifications);
        [PreserveSig] int UnregisterAudioSessionNotification(IntPtr NewNotifications);
        [PreserveSig] int GetSessionIdentifier([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        [PreserveSig] int GetSessionInstanceIdentifier([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        [PreserveSig] int GetProcessId(out uint pRetVal);
        [PreserveSig] int IsSystemSoundsSession();
    }

    [ComImport, Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioMeterInformation
    {
        [PreserveSig] int GetPeakValue(out float pfPeak);
    }

    [ComImport, Guid("41D949AB-9862-444A-80F6-C261334DA5EB"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IActivateAudioInterfaceCompletionHandler
    {
        [PreserveSig] int ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation);
    }

    [ComImport, Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IActivateAudioInterfaceAsyncOperation
    {
        [PreserveSig] int GetActivateResult(out int activateResult, [MarshalAs(UnmanagedType.IUnknown)] out object activatedInterface);
    }

    [ComImport, Guid("94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAgileObject {}

    [StructLayout(LayoutKind.Sequential)]
    internal struct AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS
    {
        public uint TargetProcessId;
        public int ProcessLoopbackMode;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct AUDIOCLIENT_ACTIVATION_PARAMS
    {
        public int ActivationType;
        public AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS ProcessLoopbackParams;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct BLOB_PROPVARIANT
    {
        public ushort vt;
        public ushort r1;
        public ushort r2;
        public ushort r3;
        public uint cbSize;
        public IntPtr pBlobData;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct WAVEFORMATEX_RAW
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
    internal struct PROCESSENTRY32
    {
        public uint dwSize;
        public uint cntUsage;
        public uint th32ProcessID;
        public IntPtr th32DefaultHeapID;
        public uint th32ModuleID;
        public uint cntThreads;
        public uint th32ParentProcessID;
        public int pcPriClassBase;
        public uint dwFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
        public string szExeFile;
    }

    internal class LoopbackCompletionHandler : IActivateAudioInterfaceCompletionHandler, IAgileObject
    {
        public ManualResetEventSlim Done = new ManualResetEventSlim(false);
        public int Hr = -1;
        public object InterfaceObj = null;

        public int ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation)
        {
            activateOperation.GetActivateResult(out Hr, out InterfaceObj);
            Done.Set();
            return 0;
        }
    }

    internal class SessionEntry
    {
        public int Pid;
        public string Proc;
        public string Title;
        public bool Active;
        public float Peak;
    }

    internal static class Program
    {
        private const int CLSCTX_ALL = 23;
        private const uint AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
        private const uint AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002;
        private const int AUDCLNT_E_DEVICE_INVALIDATED = unchecked((int)0x88890004);
        private const int EXIT_DEVICE_CHANGED = 42;
        private const ushort WAVE_FORMAT_PCM = 1;
        private const ushort WAVE_FORMAT_IEEE_FLOAT = 3;
        private const ushort WAVE_FORMAT_EXTENSIBLE = 0xFFFE;

        // Standard Windows speaker position bitmask flags
        private const uint SPEAKER_FRONT_LEFT = 0x1;
        private const uint SPEAKER_FRONT_RIGHT = 0x2;
        private const uint SPEAKER_FRONT_CENTER = 0x4;
        private const uint SPEAKER_LOW_FREQUENCY = 0x8;
        private const uint SPEAKER_BACK_LEFT = 0x10;
        private const uint SPEAKER_BACK_RIGHT = 0x20;
        private const uint SPEAKER_FRONT_LEFT_OF_CENTER = 0x40;
        private const uint SPEAKER_FRONT_RIGHT_OF_CENTER = 0x80;
        private const uint SPEAKER_BACK_CENTER = 0x100;
        private const uint SPEAKER_SIDE_LEFT = 0x200;
        private const uint SPEAKER_SIDE_RIGHT = 0x400;

        private static readonly Guid KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = new Guid("00000003-0000-0010-8000-00aa00389b71");
        private static readonly Guid KSDATAFORMAT_SUBTYPE_PCM = new Guid("00000001-0000-0010-8000-00aa00389b71");
        private static readonly Guid IID_IAudioClient = new Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2");
        private static readonly Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317");
        private static readonly Guid IID_IAudioSessionManager2 = new Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F");
        private static readonly Guid PKEY_Device_FriendlyName_FmtId = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0");
        private const uint TH32CS_SNAPPROCESS = 0x00000002;
        private static readonly IntPtr INVALID_HANDLE_VALUE = new IntPtr(-1);

        [DllImport("ole32.dll")]
        private static extern int PropVariantClear(ref PROPVARIANT pvar);

        [DllImport("winmm.dll")]
        private static extern uint timeBeginPeriod(uint uPeriod);

        [DllImport("winmm.dll")]
        private static extern uint timeEndPeriod(uint uPeriod);

        [DllImport("mmdevapi.dll", ExactSpelling = true, PreserveSig = true)]
        private static extern int ActivateAudioInterfaceAsync(
            [MarshalAs(UnmanagedType.LPWStr)] string deviceInterfacePath,
            ref Guid riid,
            ref BLOB_PROPVARIANT activationParams,
            IActivateAudioInterfaceCompletionHandler completionHandler,
            out IActivateAudioInterfaceAsyncOperation activationOperation
        );

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr CreateToolhelp32Snapshot(uint dwFlags, uint th32ProcessID);

        [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern bool Process32First(IntPtr hSnapshot, ref PROCESSENTRY32 lppe);

        [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern bool Process32Next(IntPtr hSnapshot, ref PROCESSENTRY32 lppe);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        private static Dictionary<int, int> BuildParentMap(out Dictionary<int, string> nameMap)
        {
            Dictionary<int, int> parentMap = new Dictionary<int, int>();
            nameMap = new Dictionary<int, string>();
            IntPtr snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            if (snap == INVALID_HANDLE_VALUE || snap == IntPtr.Zero)
                return parentMap;
            try
            {
                PROCESSENTRY32 pe = new PROCESSENTRY32();
                pe.dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32));
                if (Process32First(snap, ref pe))
                {
                    do
                    {
                        int pid = (int)pe.th32ProcessID;
                        int ppid = (int)pe.th32ParentProcessID;
                        string exe = pe.szExeFile ?? "";
                        if (exe.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))
                            exe = exe.Substring(0, exe.Length - 4);
                        parentMap[pid] = ppid;
                        nameMap[pid] = exe;
                    } while (Process32Next(snap, ref pe));
                }
            }
            catch { }
            finally
            {
                CloseHandle(snap);
            }
            return parentMap;
        }

        private static int ResolveSameNameRoot(int pid, string procName, Dictionary<int, int> parentMap, Dictionary<int, string> nameMap)
        {
            int cur = pid;
            HashSet<int> seen = new HashSet<int>();
            while (seen.Add(cur))
            {
                int ppid;
                if (!parentMap.TryGetValue(cur, out ppid) || ppid <= 0 || ppid == cur)
                    break;
                string pname;
                if (!nameMap.TryGetValue(ppid, out pname))
                    break;
                if (!string.Equals(pname, procName, StringComparison.OrdinalIgnoreCase))
                    break;
                cur = ppid;
            }
            return cur;
        }

        private static bool IsDescendantOrSelf(int pid, int rootPid, Dictionary<int, int> parentMap)
        {
            int cur = pid;
            HashSet<int> seen = new HashSet<int>();
            while (seen.Add(cur))
            {
                if (cur == rootPid) return true;
                int ppid;
                if (!parentMap.TryGetValue(cur, out ppid) || ppid <= 0 || ppid == cur)
                    break;
                cur = ppid;
            }
            return false;
        }

        private static void EmitSessions(IMMDevice device, int selfPid)
        {
            if (device == null) return;
            object mgrObj = null;
            IAudioSessionManager2 mgr = null;
            IAudioSessionEnumerator se = null;
            try
            {
                Guid iidMgr = IID_IAudioSessionManager2;
                int hr = device.Activate(ref iidMgr, CLSCTX_ALL, IntPtr.Zero, out mgrObj);
                if (hr != 0 || mgrObj == null) return;
                mgr = (IAudioSessionManager2)mgrObj;
                if (mgr.GetSessionEnumerator(out se) != 0 || se == null) return;
                int count = 0;
                if (se.GetCount(out count) != 0 || count <= 0)
                {
                    Console.Error.WriteLine("{\"type\":\"sessions\",\"apps\":[]}");
                    Console.Error.Flush();
                    return;
                }

                Dictionary<int, string> nameMap;
                Dictionary<int, int> parentMap = BuildParentMap(out nameMap);
                Dictionary<string, SessionEntry> grouped = new Dictionary<string, SessionEntry>();
                Dictionary<string, string> bestTitleByProc = new Dictionary<string, string>();
                Dictionary<int, string> titleCache = new Dictionary<int, string>();

                for (int i = 0; i < count; i++)
                {
                    IAudioSessionControl ctrl = null;
                    try
                    {
                        if (se.GetSession(i, out ctrl) != 0 || ctrl == null) continue;
                        IAudioSessionControl2 c2 = ctrl as IAudioSessionControl2;
                        if (c2 == null) continue;
                        uint upid = 0;
                        if (c2.GetProcessId(out upid) != 0 || upid == 0) continue;
                        int pid = (int)upid;
                        if (pid == selfPid) continue;

                        string procName = "";
                        if (!nameMap.TryGetValue(pid, out procName) || string.IsNullOrWhiteSpace(procName))
                        {
                            try
                            {
                                Process pr = Process.GetProcessById(pid);
                                procName = pr.ProcessName;
                            }
                            catch
                            {
                                continue;
                            }
                        }
                        if (string.IsNullOrWhiteSpace(procName)) continue;
                        string procLow = procName.ToLowerInvariant();
                        if (procLow == "idle" || procLow == "wasapi_capture") continue;

                        int state = 0;
                        ctrl.GetState(out state);
                        float peak = 0.0f;
                        IAudioMeterInformation meter = ctrl as IAudioMeterInformation;
                        if (meter != null)
                        {
                            try { meter.GetPeakValue(out peak); } catch { }
                        }
                        bool active = (state == 1 || peak > 0.0005f);

                        int rootPid = ResolveSameNameRoot(pid, procName, parentMap, nameMap);
                        string title = "";
                        try
                        {
                            Process rpr = Process.GetProcessById(rootPid);
                            title = rpr.MainWindowTitle ?? "";
                        }
                        catch { }
                        if (string.IsNullOrWhiteSpace(title))
                        {
                            try
                            {
                                Process pr2 = Process.GetProcessById(pid);
                                title = pr2.MainWindowTitle ?? "";
                            }
                            catch { }
                        }
                        if (string.IsNullOrWhiteSpace(title))
                        {
                            string cachedT;
                            if (titleCache.TryGetValue(rootPid, out cachedT))
                            {
                                title = cachedT;
                            }
                            else
                            {
                                string foundT = "";
                                try
                                {
                                    Process[] peers = Process.GetProcessesByName(procName);
                                    for (int pi = 0; pi < peers.Length; pi++)
                                    {
                                        try
                                        {
                                            string pt = peers[pi].MainWindowTitle ?? "";
                                            if (!string.IsNullOrWhiteSpace(pt))
                                            {
                                                if (IsDescendantOrSelf(peers[pi].Id, rootPid, parentMap) || foundT.Length == 0)
                                                {
                                                    if (pt.Length > foundT.Length || IsDescendantOrSelf(peers[pi].Id, rootPid, parentMap))
                                                        foundT = pt;
                                                }
                                            }
                                        }
                                        catch { }
                                    }
                                }
                                catch { }
                                titleCache[rootPid] = foundT;
                                title = foundT;
                            }
                        }

                        if (title.Length > 0)
                        {
                            string prevBest;
                            if (!bestTitleByProc.TryGetValue(procLow, out prevBest) || title.Length > prevBest.Length)
                                bestTitleByProc[procLow] = title;
                        }

                        string key = rootPid.ToString(CultureInfo.InvariantCulture) + ":" + procLow;
                        SessionEntry existing;
                        if (grouped.TryGetValue(key, out existing))
                        {
                            if (peak > existing.Peak) existing.Peak = peak;
                            if (active) existing.Active = true;
                            if (title.Length > existing.Title.Length) existing.Title = title;
                        }
                        else
                        {
                            SessionEntry entry = new SessionEntry();
                            entry.Pid = rootPid;
                            entry.Proc = procName;
                            entry.Title = title;
                            entry.Active = active;
                            entry.Peak = peak;
                            grouped[key] = entry;
                        }
                    }
                    catch { }
                    finally
                    {
                        if (ctrl != null)
                        {
                            try { Marshal.ReleaseComObject(ctrl); } catch { }
                        }
                    }
                }

                StringBuilder sb = new StringBuilder();
                sb.Append("{\"type\":\"sessions\",\"apps\":[");
                bool first = true;
                foreach (SessionEntry e in grouped.Values)
                {
                    if (!first) sb.Append(",");
                    first = false;
                    string t = e.Title;
                    if (string.IsNullOrWhiteSpace(t))
                    {
                        string bt;
                        if (bestTitleByProc.TryGetValue(e.Proc.ToLowerInvariant(), out bt))
                            t = bt;
                    }
                    double rPeak = Math.Round((double)e.Peak, 3);
                    sb.Append("{\"pid\":");
                    sb.Append(e.Pid.ToString(CultureInfo.InvariantCulture));
                    sb.Append(",\"proc\":\"");
                    sb.Append(EscapeJson(e.Proc));
                    sb.Append("\",\"title\":\"");
                    sb.Append(EscapeJson(t));
                    sb.Append("\",\"active\":");
                    sb.Append(e.Active ? "true" : "false");
                    sb.Append(",\"peak\":");
                    sb.Append(rPeak.ToString("0.###", CultureInfo.InvariantCulture));
                    sb.Append("}");
                }
                sb.Append("]}");
                Console.Error.WriteLine(sb.ToString());
                Console.Error.Flush();
            }
            catch { }
            finally
            {
                if (se != null) { try { Marshal.ReleaseComObject(se); } catch { } }
                if (mgr != null) { try { Marshal.ReleaseComObject(mgr); } catch { } }
            }
        }

        private static string EscapeJson(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", " ").Replace("\n", " ").Replace("\t", " ");
        }

        private static string GetFriendlyName(IMMDevice device)
        {
            try
            {
                IPropertyStore store;
                if (device.OpenPropertyStore(0, out store) != 0 || store == null)
                    return "Default Audio";

                PROPERTYKEY key = new PROPERTYKEY { fmtid = PKEY_Device_FriendlyName_FmtId, pid = 14 };
                PROPVARIANT pv;
                if (store.GetValue(ref key, out pv) == 0)
                {
                    try
                    {
                        if (pv.vt == 31 && pv.p1 != IntPtr.Zero)
                        {
                            string name = Marshal.PtrToStringUni(pv.p1);
                            if (!string.IsNullOrWhiteSpace(name))
                                return name;
                        }
                    }
                    finally
                    {
                        PropVariantClear(ref pv);
                    }
                }
            }
            catch { }
            return "Default Audio";
        }

        private static unsafe float ReadSample(byte* frame, int ch, bool isFloat, int bytesPerSample)
        {
            byte* p = frame + ch * bytesPerSample;
            if (isFloat && bytesPerSample == 4)
                return *(float*)p;
            if (!isFloat && bytesPerSample == 2)
                return (*(short*)p) * (1.0f / 32768.0f);
            if (!isFloat && bytesPerSample == 3)
            {
                int s = (p[0] << 8) | (p[1] << 16) | (p[2] << 24);
                return (s >> 8) * (1.0f / 8388608.0f);
            }
            if (!isFloat && bytesPerSample == 4)
                return (*(int*)p) * (1.0f / 2147483648.0f);
            return 0.0f;
        }

        private static void ResolveChannelIndices(
            int channels,
            uint mask,
            out int idxFL, out int idxFR, out int idxFC, out int idxLFE,
            out int idxBL, out int idxBR, out int idxBC,
            out int idxSL, out int idxSR)
        {
            idxFL = idxFR = idxFC = idxLFE = idxBL = idxBR = idxBC = idxSL = idxSR = -1;
            if (mask != 0)
            {
                int pos = 0;
                uint[] flags = {
                    SPEAKER_FRONT_LEFT, SPEAKER_FRONT_RIGHT, SPEAKER_FRONT_CENTER,
                    SPEAKER_LOW_FREQUENCY, SPEAKER_BACK_LEFT, SPEAKER_BACK_RIGHT,
                    SPEAKER_FRONT_LEFT_OF_CENTER, SPEAKER_FRONT_RIGHT_OF_CENTER,
                    SPEAKER_BACK_CENTER, SPEAKER_SIDE_LEFT, SPEAKER_SIDE_RIGHT
                };
                foreach (uint fl in flags)
                {
                    if ((mask & fl) != 0 && pos < channels)
                    {
                        if (fl == SPEAKER_FRONT_LEFT) idxFL = pos;
                        else if (fl == SPEAKER_FRONT_RIGHT) idxFR = pos;
                        else if (fl == SPEAKER_FRONT_CENTER) idxFC = pos;
                        else if (fl == SPEAKER_LOW_FREQUENCY) idxLFE = pos;
                        else if (fl == SPEAKER_BACK_LEFT) idxBL = pos;
                        else if (fl == SPEAKER_BACK_RIGHT) idxBR = pos;
                        else if (fl == SPEAKER_BACK_CENTER) idxBC = pos;
                        else if (fl == SPEAKER_SIDE_LEFT) idxSL = pos;
                        else if (fl == SPEAKER_SIDE_RIGHT) idxSR = pos;
                        pos++;
                    }
                }
            }
            else if (channels >= 4)
            {
                // Standard positional fallback (Quad / 5.1 / 7.1)
                idxFL = 0;
                idxFR = 1;
                if (channels == 4)
                {
                    idxBL = 2; idxBR = 3;
                }
                else if (channels >= 6)
                {
                    idxFC = 2; idxLFE = 3; idxBL = 4; idxBR = 5;
                    if (channels >= 8) { idxSL = 6; idxSR = 7; }
                }
            }
            else
            {
                idxFL = 0;
                idxFR = channels >= 2 ? 1 : 0;
            }
        }

        [MTAThread]
        private static unsafe int Main(string[] args)
        {
            int targetPid = 0;
            for (int ai = 0; ai < args.Length - 1; ai++)
            {
                if (args[ai] == "--pid")
                {
                    int parsedPid = 0;
                    if (int.TryParse(args[ai + 1], out parsedPid) && parsedPid > 0)
                        targetPid = parsedPid;
                }
            }
            int selfPid = 0;
            try { selfPid = Process.GetCurrentProcess().Id; } catch { }

            IMMDeviceEnumerator enumerator = null;
            IMMDevice device = null;
            IAudioClient audioClient = null;
            IAudioCaptureClient captureClient = null;
            IntPtr pMixFormat = IntPtr.Zero;
            IntPtr pCustomFormat = IntPtr.Zero;
            bool timerSet = false;

            try
            {
                enumerator = (IMMDeviceEnumerator)new MMDeviceEnumerator();
                int hr = enumerator.GetDefaultAudioEndpoint(0, 0, out device);
                if (hr != 0 || device == null)
                {
                    Console.Error.WriteLine("{\"error\":\"No default render endpoint\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                    return 1;
                }

                string initialId;
                hr = device.GetId(out initialId);
                if (hr != 0) initialId = "";

                string deviceName = GetFriendlyName(device);

                Guid iidClient = IID_IAudioClient;
                object devClientObj;
                hr = device.Activate(ref iidClient, CLSCTX_ALL, IntPtr.Zero, out devClientObj);
                if (hr != 0 || devClientObj == null)
                {
                    Console.Error.WriteLine("{\"error\":\"Activate IAudioClient failed\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                    return 1;
                }
                IAudioClient devAudioClient = (IAudioClient)devClientObj;

                hr = devAudioClient.GetMixFormat(out pMixFormat);
                if (hr != 0 || pMixFormat == IntPtr.Zero)
                {
                    Console.Error.WriteLine("{\"error\":\"GetMixFormat failed\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                    return 1;
                }

                byte* fmt = (byte*)pMixFormat.ToPointer();
                ushort formatTag = *(ushort*)(fmt + 0);
                ushort channels = *(ushort*)(fmt + 2);
                uint sampleRate = *(uint*)(fmt + 4);
                ushort blockAlign = *(ushort*)(fmt + 12);
                ushort bitsPerSample = *(ushort*)(fmt + 14);
                ushort cbSize = *(ushort*)(fmt + 16);
                uint channelMask = 0;

                bool isFloat = (formatTag == WAVE_FORMAT_IEEE_FLOAT);
                bool isPcm = (formatTag == WAVE_FORMAT_PCM);

                if (formatTag == WAVE_FORMAT_EXTENSIBLE && cbSize >= 22)
                {
                    channelMask = *(uint*)(fmt + 20);
                    byte[] guidBytes = new byte[16];
                    Marshal.Copy(IntPtr.Add(pMixFormat, 24), guidBytes, 0, 16);
                    Guid subFormat = new Guid(guidBytes);
                    if (subFormat == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT)
                    {
                        isFloat = true;
                        isPcm = false;
                    }
                    else if (subFormat == KSDATAFORMAT_SUBTYPE_PCM)
                    {
                        isPcm = true;
                        isFloat = false;
                    }
                }

                if (!isFloat && !isPcm)
                {
                    Console.Error.WriteLine("{\"error\":\"Unsupported mix format tag " + formatTag + "\"}");
                    return 1;
                }

                int idxFL, idxFR, idxFC, idxLFE, idxBL, idxBR, idxBC, idxSL, idxSR;
                int outChannels;
                int bytesPerFrameOut;

                if (targetPid > 0)
                {
                    try { Marshal.ReleaseComObject(devAudioClient); } catch { }
                    devAudioClient = null;

                    AUDIOCLIENT_ACTIVATION_PARAMS ap = new AUDIOCLIENT_ACTIVATION_PARAMS();
                    ap.ActivationType = 1; // AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
                    ap.ProcessLoopbackParams.TargetProcessId = (uint)targetPid;
                    ap.ProcessLoopbackParams.ProcessLoopbackMode = 0; // INCLUDE_TARGET_PROCESS_TREE

                    IntPtr pAp = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(AUDIOCLIENT_ACTIVATION_PARAMS)));
                    try
                    {
                        Marshal.StructureToPtr(ap, pAp, false);
                        BLOB_PROPVARIANT pv = new BLOB_PROPVARIANT();
                        pv.vt = 65; // VT_BLOB
                        pv.cbSize = (uint)Marshal.SizeOf(typeof(AUDIOCLIENT_ACTIVATION_PARAMS));
                        pv.pBlobData = pAp;

                        LoopbackCompletionHandler handler = new LoopbackCompletionHandler();
                        IActivateAudioInterfaceAsyncOperation op;
                        hr = ActivateAudioInterfaceAsync("VAD\\Process_Loopback", ref iidClient, ref pv, handler, out op);
                        if (hr != 0 || !handler.Done.Wait(3000) || handler.Hr != 0 || handler.InterfaceObj == null)
                        {
                            Console.Error.WriteLine("{\"error\":\"Process loopback failed\",\"pid\":" + targetPid + ",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                            Console.Error.Flush();
                            return 2;
                        }
                        audioClient = (IAudioClient)handler.InterfaceObj;
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(pAp);
                    }

                    WAVEFORMATEX_RAW wfx = new WAVEFORMATEX_RAW();
                    wfx.wFormatTag = WAVE_FORMAT_IEEE_FLOAT;
                    wfx.nChannels = 2;
                    wfx.nSamplesPerSec = sampleRate;
                    wfx.wBitsPerSample = 32;
                    wfx.nBlockAlign = 8;
                    wfx.nAvgBytesPerSec = sampleRate * 8;
                    wfx.cbSize = 0;
                    pCustomFormat = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(WAVEFORMATEX_RAW)));
                    Marshal.StructureToPtr(wfx, pCustomFormat, false);

                    hr = audioClient.Initialize(0, AUDCLNT_STREAMFLAGS_LOOPBACK, 1000000, 0, pCustomFormat, IntPtr.Zero);
                    if (hr != 0)
                    {
                        Console.Error.WriteLine("{\"error\":\"Process loopback failed\",\"pid\":" + targetPid + ",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                        Console.Error.Flush();
                        return 2;
                    }

                    channels = 2;
                    blockAlign = 8;
                    bitsPerSample = 32;
                    isFloat = true;
                    isPcm = false;
                    idxFL = 0; idxFR = 1;
                    idxFC = idxLFE = idxBL = idxBR = idxBC = idxSL = idxSR = -1;
                    outChannels = 2;
                    bytesPerFrameOut = 8;
                }
                else
                {
                    audioClient = devAudioClient;
                    ResolveChannelIndices(
                        channels, channelMask,
                        out idxFL, out idxFR, out idxFC, out idxLFE,
                        out idxBL, out idxBR, out idxBC, out idxSL, out idxSR
                    );
                    bool hasDiscreteRear = (channels >= 4) && (idxBL >= 0 || idxSL >= 0 || idxBC >= 0);
                    outChannels = hasDiscreteRear ? 4 : 2;
                    bytesPerFrameOut = outChannels * 4;

                    hr = audioClient.Initialize(0, AUDCLNT_STREAMFLAGS_LOOPBACK, 1000000, 0, pMixFormat, IntPtr.Zero);
                    if (hr != 0)
                    {
                        Console.Error.WriteLine("{\"error\":\"IAudioClient.Initialize failed\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                        return 1;
                    }
                }

                Guid iidCapture = IID_IAudioCaptureClient;
                object capObj;
                hr = audioClient.GetService(ref iidCapture, out capObj);
                if (hr != 0 || capObj == null)
                {
                    Console.Error.WriteLine("{\"error\":\"GetService IAudioCaptureClient failed\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                    return 1;
                }
                captureClient = (IAudioCaptureClient)capObj;

                hr = audioClient.Start();
                if (hr != 0)
                {
                    Console.Error.WriteLine("{\"error\":\"IAudioClient.Start failed\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                    return 1;
                }

                timeBeginPeriod(1);
                timerSet = true;

                Console.Error.WriteLine(
                    "{\"device\":\"" + EscapeJson(deviceName) +
                    "\",\"sampleRate\":" + sampleRate +
                    ",\"channels\":" + outChannels +
                    ",\"sourceChannels\":" + channels +
                    ",\"bitsPerSample\":32,\"format\":\"f32\",\"focusPid\":" + targetPid + "}"
                );
                Console.Error.Flush();
                EmitSessions(device, selfPid);

                Stream stdout = Console.OpenStandardOutput();
                byte[] outBuf = new byte[4096 * bytesPerFrameOut];
                int silenceFrames = Math.Max(1, (int)(sampleRate / 100));
                int silenceBytes = silenceFrames * bytesPerFrameOut;
                byte[] silenceBuf = new byte[silenceBytes];
                long ticksPerMs = Math.Max(1, Stopwatch.Frequency / 1000);
                long lastAudioTick = Stopwatch.GetTimestamp();
                int lastCheckTick = Environment.TickCount;
                int bytesPerSample = bitsPerSample / 8;

                while (true)
                {
                    if (unchecked(Environment.TickCount - lastCheckTick) >= 1500)
                    {
                        lastCheckTick = Environment.TickCount;
                        if (targetPid > 0)
                        {
                            try
                            {
                                Process tp = Process.GetProcessById(targetPid);
                                if (tp.HasExited) return EXIT_DEVICE_CHANGED;
                            }
                            catch
                            {
                                return EXIT_DEVICE_CHANGED;
                            }
                        }
                        IMMDevice currentDev = null;
                        try
                        {
                            if (enumerator.GetDefaultAudioEndpoint(0, 0, out currentDev) == 0 && currentDev != null)
                            {
                                string currentId;
                                if (currentDev.GetId(out currentId) == 0 && currentId != initialId)
                                    return EXIT_DEVICE_CHANGED;
                            }
                        }
                        catch { }
                        finally
                        {
                            if (currentDev != null)
                            {
                                try { Marshal.ReleaseComObject(currentDev); } catch { }
                            }
                        }
                        EmitSessions(device, selfPid);
                    }

                    uint packetFrames;
                    hr = captureClient.GetNextPacketSize(out packetFrames);
                    if (hr == AUDCLNT_E_DEVICE_INVALIDATED)
                        return EXIT_DEVICE_CHANGED;
                    if (hr != 0)
                        return 1;

                    if (packetFrames == 0)
                    {
                        long nowTick = Stopwatch.GetTimestamp();
                        if ((nowTick - lastAudioTick) >= ticksPerMs * 25)
                        {
                            try
                            {
                                stdout.Write(silenceBuf, 0, silenceBytes);
                                stdout.Flush();
                            }
                            catch (IOException)
                            {
                                return 0;
                            }
                            long nextTick = lastAudioTick + ticksPerMs * 10;
                            long floorTick = nowTick - ticksPerMs * 15;
                            lastAudioTick = nextTick < floorTick ? floorTick : nextTick;
                        }
                        Thread.Sleep(2);
                        continue;
                    }

                    while (packetFrames > 0)
                    {
                        IntPtr pData;
                        uint numFrames;
                        uint flags;
                        ulong devPos;
                        ulong qpcPos;

                        hr = captureClient.GetBuffer(out pData, out numFrames, out flags, out devPos, out qpcPos);
                        if (hr == AUDCLNT_E_DEVICE_INVALIDATED)
                            return EXIT_DEVICE_CHANGED;
                        if (hr != 0)
                            return 1;

                        try
                        {
                            int outBytes = (int)numFrames * bytesPerFrameOut;
                            if (outBytes > outBuf.Length)
                                outBuf = new byte[outBytes];

                            if ((flags & AUDCLNT_BUFFERFLAGS_SILENT) != 0 || pData == IntPtr.Zero)
                            {
                                Array.Clear(outBuf, 0, outBytes);
                            }
                            else
                            {
                                byte* src = (byte*)pData.ToPointer();
                                fixed (byte* dstBase = outBuf)
                                {
                                    float* dst = (float*)dstBase;
                                    if (outChannels == 2)
                                    {
                                        for (uint f = 0; f < numFrames; f++)
                                        {
                                            byte* frame = src + f * blockAlign;
                                            float l = ReadSample(frame, idxFL >= 0 ? idxFL : 0, isFloat, bytesPerSample);
                                            float r = idxFR >= 0 ? ReadSample(frame, idxFR, isFloat, bytesPerSample) : l;
                                            dst[f * 2] = l;
                                            dst[f * 2 + 1] = r;
                                        }
                                    }
                                    else
                                    {
                                        for (uint f = 0; f < numFrames; f++)
                                        {
                                            byte* frame = src + f * blockAlign;
                                            float fl = idxFL >= 0 ? ReadSample(frame, idxFL, isFloat, bytesPerSample) : 0.0f;
                                            float fr = idxFR >= 0 ? ReadSample(frame, idxFR, isFloat, bytesPerSample) : fl;
                                            float fc = idxFC >= 0 ? ReadSample(frame, idxFC, isFloat, bytesPerSample) : 0.0f;
                                            float lfe = idxLFE >= 0 ? ReadSample(frame, idxLFE, isFloat, bytesPerSample) : 0.0f;
                                            float bl = idxBL >= 0 ? ReadSample(frame, idxBL, isFloat, bytesPerSample) : 0.0f;
                                            float br = idxBR >= 0 ? ReadSample(frame, idxBR, isFloat, bytesPerSample) : bl;
                                            float bc = idxBC >= 0 ? ReadSample(frame, idxBC, isFloat, bytesPerSample) : 0.0f;
                                            float sl = idxSL >= 0 ? ReadSample(frame, idxSL, isFloat, bytesPerSample) : 0.0f;
                                            float sr = idxSR >= 0 ? ReadSample(frame, idxSR, isFloat, bytesPerSample) : sl;

                                            // Discrete Quadraphonic [FL, FR, RL, RR] mapping preserving rear footsteps
                                            float oFL = fl + 0.707f * fc + 0.35f * lfe + 0.42f * sl;
                                            float oFR = fr + 0.707f * fc + 0.35f * lfe + 0.42f * sr;
                                            float oRL = bl + 0.65f * sl + 0.707f * bc + 0.25f * lfe;
                                            float oRR = br + 0.65f * sr + 0.707f * bc + 0.25f * lfe;

                                            dst[f * 4 + 0] = oFL;
                                            dst[f * 4 + 1] = oFR;
                                            dst[f * 4 + 2] = oRL;
                                            dst[f * 4 + 3] = oRR;
                                        }
                                    }
                                }
                            }

                            try
                            {
                                stdout.Write(outBuf, 0, outBytes);
                                stdout.Flush();
                                lastAudioTick = Stopwatch.GetTimestamp();
                            }
                            catch (IOException)
                            {
                                return 0;
                            }
                        }
                        finally
                        {
                            captureClient.ReleaseBuffer(numFrames);
                        }

                        hr = captureClient.GetNextPacketSize(out packetFrames);
                        if (hr == AUDCLNT_E_DEVICE_INVALIDATED)
                            return EXIT_DEVICE_CHANGED;
                        if (hr != 0)
                            return 1;
                    }
                }
            }
            catch (IOException)
            {
                return 0;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("{\"error\":\"" + EscapeJson(ex.Message) + "\"}");
                return 1;
            }
            finally
            {
                if (timerSet)
                {
                    try { timeEndPeriod(1); } catch { }
                }
                if (audioClient != null)
                {
                    try { audioClient.Stop(); } catch { }
                }
                if (pMixFormat != IntPtr.Zero)
                {
                    Marshal.FreeCoTaskMem(pMixFormat);
                }
                if (pCustomFormat != IntPtr.Zero)
                {
                    Marshal.FreeHGlobal(pCustomFormat);
                }
            }
        }
    }
}
