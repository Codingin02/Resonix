using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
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
        private static readonly Guid PKEY_Device_FriendlyName_FmtId = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0");

        [DllImport("ole32.dll")]
        private static extern int PropVariantClear(ref PROPVARIANT pvar);

        [DllImport("winmm.dll")]
        private static extern uint timeBeginPeriod(uint uPeriod);

        [DllImport("winmm.dll")]
        private static extern uint timeEndPeriod(uint uPeriod);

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
            IMMDeviceEnumerator enumerator = null;
            IMMDevice device = null;
            IAudioClient audioClient = null;
            IAudioCaptureClient captureClient = null;
            IntPtr pMixFormat = IntPtr.Zero;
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
                object clientObj;
                hr = device.Activate(ref iidClient, CLSCTX_ALL, IntPtr.Zero, out clientObj);
                if (hr != 0 || clientObj == null)
                {
                    Console.Error.WriteLine("{\"error\":\"Activate IAudioClient failed\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                    return 1;
                }
                audioClient = (IAudioClient)clientObj;

                hr = audioClient.GetMixFormat(out pMixFormat);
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
                ResolveChannelIndices(
                    channels, channelMask,
                    out idxFL, out idxFR, out idxFC, out idxLFE,
                    out idxBL, out idxBR, out idxBC, out idxSL, out idxSR
                );
                bool hasDiscreteRear = (channels >= 4) && (idxBL >= 0 || idxSL >= 0 || idxBC >= 0);
                int outChannels = hasDiscreteRear ? 4 : 2;
                int bytesPerFrameOut = outChannels * 4;

                hr = audioClient.Initialize(0, AUDCLNT_STREAMFLAGS_LOOPBACK, 1000000, 0, pMixFormat, IntPtr.Zero);
                if (hr != 0)
                {
                    Console.Error.WriteLine("{\"error\":\"IAudioClient.Initialize failed\",\"hr\":\"0x" + hr.ToString("X8") + "\"}");
                    return 1;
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
                    ",\"bitsPerSample\":32,\"format\":\"f32\"}"
                );
                Console.Error.Flush();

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
                    uint packetFrames;
                    hr = captureClient.GetNextPacketSize(out packetFrames);
                    if (hr == AUDCLNT_E_DEVICE_INVALIDATED)
                        return EXIT_DEVICE_CHANGED;
                    if (hr != 0)
                        return 1;

                    if (packetFrames == 0)
                    {
                        if (unchecked(Environment.TickCount - lastCheckTick) >= 1500)
                        {
                            lastCheckTick = Environment.TickCount;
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
                        }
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
            }
        }
    }
}
