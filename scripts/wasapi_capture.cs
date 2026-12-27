using System;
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

        private static readonly Guid KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = new Guid("00000003-0000-0010-8000-00aa00389b71");
        private static readonly Guid KSDATAFORMAT_SUBTYPE_PCM = new Guid("00000001-0000-0010-8000-00aa00389b71");
        private static readonly Guid IID_IAudioClient = new Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2");
        private static readonly Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317");
        private static readonly Guid PKEY_Device_FriendlyName_FmtId = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0");

        [DllImport("ole32.dll")]
        private static extern int PropVariantClear(ref PROPVARIANT pvar);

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

        [MTAThread]
        private static unsafe int Main(string[] args)
        {
            IMMDeviceEnumerator enumerator = null;
            IMMDevice device = null;
            IAudioClient audioClient = null;
            IAudioCaptureClient captureClient = null;
            IntPtr pMixFormat = IntPtr.Zero;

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

                bool isFloat = (formatTag == WAVE_FORMAT_IEEE_FLOAT);
                bool isPcm = (formatTag == WAVE_FORMAT_PCM);

                if (formatTag == WAVE_FORMAT_EXTENSIBLE && cbSize >= 22)
                {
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

                // Native lossless 32-bit float stereo (8 bytes per frame)
                Console.Error.WriteLine(
                    "{\"device\":\"" + EscapeJson(deviceName) +
                    "\",\"sampleRate\":" + sampleRate +
                    ",\"channels\":2,\"bitsPerSample\":32,\"format\":\"f32\"}"
                );
                Console.Error.Flush();

                Stream stdout = Console.OpenStandardOutput();
                byte[] outBuf = new byte[4096 * 8];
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
                        if (unchecked(Environment.TickCount - lastCheckTick) >= 1000)
                        {
                            lastCheckTick = Environment.TickCount;
                            try
                            {
                                IMMDevice currentDev;
                                if (enumerator.GetDefaultAudioEndpoint(0, 0, out currentDev) == 0 && currentDev != null)
                                {
                                    string currentId;
                                    if (currentDev.GetId(out currentId) == 0 && currentId != initialId)
                                        return EXIT_DEVICE_CHANGED;
                                }
                            }
                            catch { }
                        }
                        Thread.Sleep(5);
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
                            int outBytes = (int)numFrames * 8;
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
                                    if (isFloat && bytesPerSample == 4)
                                    {
                                        for (uint f = 0; f < numFrames; f++)
                                        {
                                            float* frame = (float*)(src + f * blockAlign);
                                            float l = frame[0];
                                            float r = channels >= 2 ? frame[1] : l;
                                            dst[f * 2] = l;
                                            dst[f * 2 + 1] = r;
                                        }
                                    }
                                    else if (isPcm && bytesPerSample == 2)
                                    {
                                        const float inv16 = 1.0f / 32768.0f;
                                        for (uint f = 0; f < numFrames; f++)
                                        {
                                            short* frame = (short*)(src + f * blockAlign);
                                            float l = frame[0] * inv16;
                                            float r = channels >= 2 ? frame[1] * inv16 : l;
                                            dst[f * 2] = l;
                                            dst[f * 2 + 1] = r;
                                        }
                                    }
                                    else if (isPcm && bytesPerSample == 3)
                                    {
                                        const float inv24 = 1.0f / 8388608.0f;
                                        for (uint f = 0; f < numFrames; f++)
                                        {
                                            byte* frame = src + f * blockAlign;
                                            int sl = (frame[0] << 8) | (frame[1] << 16) | (frame[2] << 24);
                                            float l = (sl >> 8) * inv24;
                                            float r = l;
                                            if (channels >= 2)
                                            {
                                                int sr = (frame[3] << 8) | (frame[4] << 16) | (frame[5] << 24);
                                                r = (sr >> 8) * inv24;
                                            }
                                            dst[f * 2] = l;
                                            dst[f * 2 + 1] = r;
                                        }
                                    }
                                    else if (isPcm && bytesPerSample == 4)
                                    {
                                        const float inv32 = 1.0f / 2147483648.0f;
                                        for (uint f = 0; f < numFrames; f++)
                                        {
                                            int* frame = (int*)(src + f * blockAlign);
                                            float l = frame[0] * inv32;
                                            float r = channels >= 2 ? frame[1] * inv32 : l;
                                            dst[f * 2] = l;
                                            dst[f * 2 + 1] = r;
                                        }
                                    }
                                    else
                                    {
                                        Array.Clear(outBuf, 0, outBytes);
                                    }
                                }
                            }

                            try
                            {
                                stdout.Write(outBuf, 0, outBytes);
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
