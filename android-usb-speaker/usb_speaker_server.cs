using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading;

namespace UsbSpeakerServer
{
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    internal class MMDeviceEnumeratorComObject { }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDeviceEnumerator
    {
        int EnumAudioEndpoints(int dataFlow, int dwStateMask, out IntPtr ppDevices);
        int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppEndpoint);
        int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string pwstrId, out IMMDevice ppDevice);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDevice
    {
        int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioClient
    {
        int Initialize(int shareMode, uint streamFlags, long hnsBufferDuration, long hnsPeriodicity, IntPtr pFormat, IntPtr audioSessionGuid);
        int GetBufferSize(out uint pNumBufferFrames);
        int GetStreamLatency(out long phnsLatency);
        int GetCurrentPadding(out uint pNumPaddingFrames);
        int IsFormatSupported(int shareMode, IntPtr pFormat, out IntPtr ppClosestMatch);
        int GetMixFormat(out IntPtr ppDeviceFormat);
        int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);
        int Start();
        int Stop();
        int Reset();
        int SetEventHandle(IntPtr eventHandle);
        int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport, Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioCaptureClient
    {
        int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags, out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        int ReleaseBuffer(uint numFramesRead);
        int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    [ComImport, Guid("F294ACFC-3146-4483-A7BF-ADDCA7C260E2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioRenderClient
    {
        int GetBuffer(uint numFramesRequested, out IntPtr ppData);
        int ReleaseBuffer(uint numFramesWritten, uint dwFlags);
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct WAVEFORMATEX
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    class Program
    {
        [DllImport("winmm.dll")]
        static extern uint timeBeginPeriod(uint period);

        [DllImport("winmm.dll")]
        static extern uint timeEndPeriod(uint period);

        [DllImport("avrt.dll", CharSet = CharSet.Unicode)]
        static extern IntPtr AvSetMmThreadCharacteristics(string taskName, ref uint taskIndex);

        private const int eRender = 0;
        private const int eConsole = 0;
        private const int CLSCTX_ALL = 23;
        private const int AUDCLNT_SHAREMODE_SHARED = 0;
        private const uint AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
        private const uint AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000;
        private const uint AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002;

        private static readonly Guid IID_IAudioClient = new Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2");
        private static readonly Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317");
        private static readonly Guid IID_IAudioRenderClient = new Guid("F294ACFC-3146-4483-A7BF-ADDCA7C260E2");

        private static volatile Socket _activeClient = null;
        private static readonly object _clientLock = new object();

        static void Main(string[] args)
        {
            int port = 65531;
            string endpointId = null;

            foreach (var a in args)
            {
                if (a.StartsWith("--port=")) int.TryParse(a.Substring(7), out port);
                else if (a.StartsWith("--endpoint=")) endpointId = a.Substring(11);
            }

            timeBeginPeriod(1);
            try
            {
                while (true)
                {
                    try
                    {
                        RunServer(port, endpointId);
                    }
                    catch (Exception ex)
                    {
                        Console.WriteLine("[USB-Speaker] Restarting after error: " + ex.Message);
                        Console.Out.Flush();
                        Thread.Sleep(500);
                    }
                }
            }
            finally
            {
                timeEndPeriod(1);
            }
        }

        static void RunServer(int port, string endpointId)
        {
            var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
            IMMDevice device;
            int hr;
            if (!string.IsNullOrEmpty(endpointId))
            {
                hr = enumerator.GetDevice(endpointId, out device);
                Console.WriteLine("[USB-Speaker] Using specific endpoint: " + endpointId);
            }
            else
            {
                hr = enumerator.GetDefaultAudioEndpoint(eRender, eConsole, out device);
                Console.WriteLine("[USB-Speaker] Using default Windows playback endpoint");
            }
            if (hr != 0) throw new COMException("Failed to get audio endpoint", hr);

            // 1. Continuous silent render keep-alive so WASAPI loopback ALWAYS ticks smoothly even during silence
            object renderObj;
            Guid iidClient = IID_IAudioClient;
            hr = device.Activate(ref iidClient, CLSCTX_ALL, IntPtr.Zero, out renderObj);
            if (hr != 0) throw new COMException("Activate render client failed", hr);
            var silentClient = (IAudioClient)renderObj;

            IntPtr mixFormatPtr;
            hr = silentClient.GetMixFormat(out mixFormatPtr);
            if (hr != 0) throw new COMException("GetMixFormat failed", hr);
            var fmt = (WAVEFORMATEX)Marshal.PtrToStructure(mixFormatPtr, typeof(WAVEFORMATEX));
            Console.WriteLine(string.Format("[USB-Speaker] MixFormat: {0} Hz, {1} ch, {2} bit (tag=0x{3:X})",
                fmt.nSamplesPerSec, fmt.nChannels, fmt.wBitsPerSample, fmt.wFormatTag));

            var silentEvent = new AutoResetEvent(false);
            hr = silentClient.Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, 400000, 0, mixFormatPtr, IntPtr.Zero);
            if (hr == 0)
            {
                silentClient.SetEventHandle(silentEvent.SafeWaitHandle.DangerousGetHandle());
                uint rBufSize;
                silentClient.GetBufferSize(out rBufSize);
                object rSvcObj;
                Guid iidRender = IID_IAudioRenderClient;
                silentClient.GetService(ref iidRender, out rSvcObj);
                var renderClient = (IAudioRenderClient)rSvcObj;
                IntPtr rBuf;
                if (renderClient.GetBuffer(rBufSize, out rBuf) == 0)
                    renderClient.ReleaseBuffer(rBufSize, AUDCLNT_BUFFERFLAGS_SILENT);
                silentClient.Start();

                var silentThread = new Thread(() =>
                {
                    while (true)
                    {
                        silentEvent.WaitOne(50);
                        uint pad;
                        if (silentClient.GetCurrentPadding(out pad) != 0) break;
                        uint avail = rBufSize - pad;
                        if (avail > 0)
                        {
                            IntPtr p;
                            if (renderClient.GetBuffer(avail, out p) == 0)
                                renderClient.ReleaseBuffer(avail, AUDCLNT_BUFFERFLAGS_SILENT);
                        }
                    }
                });
                silentThread.IsBackground = true;
                silentThread.Start();
            }

            // 2. Loopback capture client (2ms poll avoids broken EVENTCALLBACK on HDA loopback drivers)
            object capObj;
            hr = device.Activate(ref iidClient, CLSCTX_ALL, IntPtr.Zero, out capObj);
            if (hr != 0) throw new COMException("Activate capture client failed", hr);
            var captureAudioClient = (IAudioClient)capObj;

            long defPeriod, minPeriod;
            captureAudioClient.GetDevicePeriod(out defPeriod, out minPeriod);
            Console.WriteLine(string.Format("[USB-Speaker] WASAPI period: default={0:F2}ms, min={1:F2}ms",
                defPeriod / 10000.0, minPeriod / 10000.0));

            hr = captureAudioClient.Initialize(
                AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_LOOPBACK,
                400000, // 40ms ring buffer
                0,
                mixFormatPtr,
                IntPtr.Zero);
            if (hr != 0) throw new COMException("Loopback Initialize failed", hr);
            Console.WriteLine("[USB-Speaker] Loopback capture active (2ms low-jitter poll)");

            object capSvcObj;
            Guid iidCap = IID_IAudioCaptureClient;
            hr = captureAudioClient.GetService(ref iidCap, out capSvcObj);
            if (hr != 0) throw new COMException("GetService IAudioCaptureClient failed", hr);
            var captureClient = (IAudioCaptureClient)capSvcObj;

            hr = captureAudioClient.Start();
            if (hr != 0) throw new COMException("Capture Start failed", hr);

            // 3. TCP listener on 127.0.0.1:<port> (USB via adb reverse)
            var listener = new TcpListener(IPAddress.Loopback, port);
            listener.Server.NoDelay = true;
            listener.Start();
            Console.WriteLine("[USB-Speaker] Listening on 127.0.0.1:" + port + " (USB adb reverse ready)");
            Console.Out.Flush();

            var acceptThread = new Thread(() =>
            {
                while (true)
                {
                    try
                    {
                        var sock = listener.AcceptSocket();
                        sock.NoDelay = true;
                        sock.SendBufferSize = 32768;
                        sock.SendTimeout = 1000;
                        lock (_clientLock)
                        {
                            if (_activeClient != null)
                            {
                                try { _activeClient.Close(); } catch { }
                            }
                            _activeClient = sock;
                        }
                        Console.WriteLine("[USB-Speaker] Android device connected via USB!");
                        Console.Out.Flush();
                    }
                    catch (ObjectDisposedException)
                    {
                        break;
                    }
                    catch (Exception ex)
                    {
                        Console.WriteLine("[USB-Speaker] Accept error: " + ex.Message);
                        Thread.Sleep(200);
                    }
                }
            });
            acceptThread.IsBackground = true;
            acceptThread.Start();

            // 4. Windows MMCSS "Pro Audio" real-time priority capture & continuous send loop
            uint mmcssTaskIndex = 0;
            IntPtr mmcssHandle = AvSetMmThreadCharacteristics("Pro Audio", ref mmcssTaskIndex);
            Thread.CurrentThread.Priority = ThreadPriority.Highest;
            Console.WriteLine("[USB-Speaker] MMCSS Pro Audio scheduling: " + (mmcssHandle != IntPtr.Zero ? "ACTIVE" : "fallback"));
            Console.Out.Flush();

            int channels = fmt.nChannels;
            bool isFloat32 = (fmt.wBitsPerSample == 32);
            float[] floatTmp = new float[16384];
            byte[] pcm16Out = new byte[16384 * 4];
            long packetsSent = 0;

            try
            {
                while (true)
                {
                    uint packetFrames = 0;
                    captureClient.GetNextPacketSize(out packetFrames);

                    if (packetFrames == 0)
                    {
                        Thread.Sleep(2);
                        continue;
                    }

                    while (packetFrames > 0)
                    {
                        IntPtr dataPtr;
                        uint framesRead;
                        uint flags;
                        ulong devPos, qpcPos;
                        hr = captureClient.GetBuffer(out dataPtr, out framesRead, out flags, out devPos, out qpcPos);
                        if (hr == unchecked((int)0x88890004)) // AUDCLNT_E_DEVICE_INVALIDATED
                        {
                            throw new COMException("Audio device changed, reconnecting...", hr);
                        }
                        if (hr != 0) break;

                        int outBytes = (int)framesRead * 4;
                        if (outBytes > pcm16Out.Length) pcm16Out = new byte[outBytes];

                        if ((flags & AUDCLNT_BUFFERFLAGS_SILENT) != 0)
                        {
                            Array.Clear(pcm16Out, 0, outBytes);
                        }
                        else if (isFloat32)
                        {
                            int totalSamples = (int)framesRead * channels;
                            if (totalSamples > floatTmp.Length) floatTmp = new float[totalSamples];
                            Marshal.Copy(dataPtr, floatTmp, 0, totalSamples);
                            int o = 0;
                            for (int f = 0; f < framesRead; f++)
                            {
                                float fl = floatTmp[f * channels];
                                float fr = channels >= 2 ? floatTmp[f * channels + 1] : fl;
                                if (fl > 1.0f) fl = 1.0f; else if (fl < -1.0f) fl = -1.0f;
                                if (fr > 1.0f) fr = 1.0f; else if (fr < -1.0f) fr = -1.0f;
                                short sl = (short)(fl * 32767.0f);
                                short sr = (short)(fr * 32767.0f);
                                pcm16Out[o++] = (byte)(sl & 0xFF);
                                pcm16Out[o++] = (byte)((sl >> 8) & 0xFF);
                                pcm16Out[o++] = (byte)(sr & 0xFF);
                                pcm16Out[o++] = (byte)((sr >> 8) & 0xFF);
                            }
                        }
                        else
                        {
                            Marshal.Copy(dataPtr, pcm16Out, 0, outBytes);
                        }

                        captureClient.ReleaseBuffer(framesRead);

                        Socket cli = _activeClient;
                        if (cli != null)
                        {
                            try
                            {
                                int sent = 0;
                                while (sent < outBytes)
                                {
                                    int n = cli.Send(pcm16Out, sent, outBytes - sent, SocketFlags.None);
                                    if (n <= 0) throw new IOException("Client closed");
                                    sent += n;
                                }
                                packetsSent++;
                                if (packetsSent == 1)
                                {
                                    Console.WriteLine("[USB-Speaker] Streaming smoothly (" + outBytes + " bytes = " + (framesRead * 1000.0 / fmt.nSamplesPerSec).ToString("F1") + " ms/pkt)");
                                    Console.Out.Flush();
                                }
                            }
                            catch
                            {
                                lock (_clientLock)
                                {
                                    if (_activeClient == cli)
                                    {
                                        try { cli.Close(); } catch { }
                                        _activeClient = null;
                                        packetsSent = 0;
                                        Console.WriteLine("[USB-Speaker] Device disconnected, waiting for reconnect...");
                                        Console.Out.Flush();
                                    }
                                }
                            }
                        }

                        captureClient.GetNextPacketSize(out packetFrames);
                    }
                }
            }
            finally
            {
                try { listener.Stop(); } catch { }
                try { captureAudioClient.Stop(); } catch { }
                try { silentClient.Stop(); } catch { }
            }
        }
    }
}
