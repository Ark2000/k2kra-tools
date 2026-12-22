// USB speaker: plays everything Windows plays on an Android device over USB.
//
//   loopback capture -> adb server -> USB -> player/usbspeaker on the device
//
// A small supervisor process restarts the worker if it ever dies and makes sure
// the Windows default output is put back. Build with install.ps1, which uses the
// C# 5 compiler that ships with Windows.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

[assembly: AssemblyTitle("Android USB speaker")]
[assembly: AssemblyVersion("2.0.0.0")]

namespace UsbSpeaker
{
    // ---- Windows interfaces -------------------------------------------------

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class MMDeviceEnumerator { }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator
    {
        [PreserveSig] int EnumAudioEndpoints(int flow, int stateMask, out IMMDeviceCollection devices);
        [PreserveSig] int GetDefaultAudioEndpoint(int flow, int role, out IMMDevice device);
        [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IMMDevice device);
    }

    [ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceCollection
    {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int Item(uint index, out IMMDevice device);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice
    {
        [PreserveSig] int Activate(ref Guid iid, int context, IntPtr parameters, [MarshalAs(UnmanagedType.IUnknown)] out object instance);
        [PreserveSig] int OpenPropertyStore(int access, out IPropertyStore store);
        [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
        [PreserveSig] int GetState(out int state);
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PropertyKey { public Guid Set; public int Id; }

    [StructLayout(LayoutKind.Sequential)]
    struct PropVariant { public ushort Type, R1, R2, R3; public IntPtr Value, Value2; }

    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        [PreserveSig] int GetCount(out int count);
        [PreserveSig] int GetAt(int index, out PropertyKey key);
        [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioClient
    {
        [PreserveSig] int Initialize(int shareMode, uint flags, long duration, long period, IntPtr format, IntPtr session);
        [PreserveSig] int GetBufferSize(out uint frames);
        [PreserveSig] int GetStreamLatency(out long latency);
        [PreserveSig] int GetCurrentPadding(out uint frames);
        [PreserveSig] int IsFormatSupported(int shareMode, IntPtr format, out IntPtr closest);
        [PreserveSig] int GetMixFormat(out IntPtr format);
        [PreserveSig] int GetDevicePeriod(out long standard, out long minimum);
        [PreserveSig] int Start();
        [PreserveSig] int Stop();
        [PreserveSig] int Reset();
        [PreserveSig] int SetEventHandle(IntPtr handle);
        [PreserveSig] int GetService(ref Guid iid, [MarshalAs(UnmanagedType.IUnknown)] out object service);
    }

    [ComImport, Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioCaptureClient
    {
        [PreserveSig] int GetBuffer(out IntPtr data, out uint frames, out uint flags, out ulong position, out ulong qpc);
        [PreserveSig] int ReleaseBuffer(uint frames);
        [PreserveSig] int GetNextPacketSize(out uint frames);
    }

    [ComImport, Guid("F294ACFC-3146-4483-A7BF-ADDCA7C260E2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioRenderClient
    {
        [PreserveSig] int GetBuffer(uint frames, out IntPtr data);
        [PreserveSig] int ReleaseBuffer(uint frames, uint flags);
    }

    [ComImport, Guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")]
    class PolicyConfigClient { }

    // Undocumented but unchanged since Windows 7. The Sound control panel uses it.
    [ComImport, Guid("F8679F50-850A-41CF-9C72-430F290290C8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPolicyConfig
    {
        [PreserveSig] int GetMixFormat(IntPtr a, IntPtr b);
        [PreserveSig] int GetDeviceFormat(IntPtr a, int b, IntPtr c);
        [PreserveSig] int ResetDeviceFormat(IntPtr a);
        [PreserveSig] int SetDeviceFormat(IntPtr a, IntPtr b, IntPtr c);
        [PreserveSig] int GetProcessingPeriod(IntPtr a, int b, IntPtr c, IntPtr d);
        [PreserveSig] int SetProcessingPeriod(IntPtr a, IntPtr b);
        [PreserveSig] int GetShareMode(IntPtr a, IntPtr b);
        [PreserveSig] int SetShareMode(IntPtr a, IntPtr b);
        [PreserveSig] int GetPropertyValue(IntPtr a, int b, IntPtr c, IntPtr d);
        [PreserveSig] int SetPropertyValue(IntPtr a, int b, IntPtr c, IntPtr d);
        [PreserveSig] int SetDefaultEndpoint([MarshalAs(UnmanagedType.LPWStr)] string id, int role);
    }

    [StructLayout(LayoutKind.Sequential, Pack = 2)]
    struct WaveFormat
    {
        public ushort Tag, Channels;
        public int Rate, BytesPerSecond;
        public ushort BlockAlign, Bits, ExtraSize;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PowerThrottling { public int Version, ControlMask, StateMask; }

    static class Native
    {
        [DllImport("avrt.dll", CharSet = CharSet.Unicode)]
        public static extern IntPtr AvSetMmThreadCharacteristics(string task, ref uint index);
        [DllImport("avrt.dll")]
        public static extern bool AvSetMmThreadPriority(IntPtr handle, int priority);
        [DllImport("winmm.dll")]
        public static extern uint timeBeginPeriod(uint ms);
        [DllImport("kernel32.dll")]
        static extern bool SetProcessInformation(IntPtr process, int kind, ref PowerThrottling info, int size);
        [DllImport("kernel32.dll")]
        public static extern bool AttachConsole(int process);
        [DllImport("ole32.dll")]
        public static extern int PropVariantClear(ref PropVariant value);

        public static void Check(int hr, string what)
        {
            if (hr < 0) throw new COMException(what + " failed", hr);
        }

        // Background processes otherwise land on slow cores at low clock speed.
        public static void FullSpeed(Process p)
        {
            try
            {
                if (p.PriorityClass != ProcessPriorityClass.High) p.PriorityClass = ProcessPriorityClass.High;
                var off = new PowerThrottling { Version = 1, ControlMask = 1 | 4, StateMask = 0 };
                SetProcessInformation(p.Handle, 4, ref off, Marshal.SizeOf(typeof(PowerThrottling)));
            }
            catch (Exception) { }   // an elevated adb server cannot be changed, which is fine
        }

        public static WaitHandle ExitOf(Process p)
        {
            return new ManualResetEvent(false) { SafeWaitHandle = new SafeWaitHandle(p.Handle, false) };
        }
    }

    static class Log
    {
        static readonly object gate = new object();
        static readonly Dictionary<string, DateTime> recent = new Dictionary<string, DateTime>();
        public static readonly string Folder = AppDomain.CurrentDomain.BaseDirectory;
        static readonly string file = Path.Combine(Folder, "usb_speaker_server.log");

        public static void Line(string text)
        {
            lock (gate)
            {
                try
                {
                    var info = new FileInfo(file);
                    if (info.Exists && info.Length > 512 * 1024)
                    {
                        string old = Path.Combine(Folder, "usb_speaker_server.old.log");
                        File.Delete(old);
                        File.Move(file, old);
                    }
                    File.AppendAllText(file, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss ", CultureInfo.InvariantCulture) + text + "\r\n");
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        // For problems that are retried all the time: at most once in ten minutes each.
        public static void Problem(string text)
        {
            lock (gate)
            {
                DateTime at;
                if (recent.TryGetValue(text, out at) && (DateTime.UtcNow - at).TotalMinutes < 10) return;
                if (recent.Count > 100) recent.Clear();
                recent[text] = DateTime.UtcNow;
            }
            Line(text);
        }
    }

    class Options
    {
        public string Serial, Endpoint, Trace;
        public bool KeepOutput, NoMmap;
        public int Margin;

        public Options(string[] args)
        {
            foreach (string a in args)
            {
                if (a.StartsWith("--serial=")) Serial = a.Substring(9);
                else if (a.StartsWith("--endpoint=")) Endpoint = a.Substring(11);
                else if (a.StartsWith("--trace=")) Trace = a.Substring(8);
                else if (a.StartsWith("--margin=")) int.TryParse(a.Substring(9), out Margin);
                else if (a == "--keep-output") KeepOutput = true;
                else if (a == "--no-mmap") NoMmap = true;
                else if (!a.StartsWith("--worker=")) Log.Problem("unknown option " + a);
            }
        }
    }

    // ---- choosing and switching the Windows output ----------------------------

    static class Endpoints
    {
        static IMMDeviceEnumerator All() { return (IMMDeviceEnumerator)new MMDeviceEnumerator(); }

        public static IMMDevice Get(string id)
        {
            IMMDevice device;
            Native.Check(All().GetDevice(id, out device), "Opening the audio endpoint");
            return device;
        }

        public static string Default(int role)
        {
            IMMDevice device;
            string id;
            return All().GetDefaultAudioEndpoint(0, role, out device) == 0 && device.GetId(out id) == 0 ? id : null;
        }

        public static bool Active(string id)
        {
            IMMDevice device;
            int state;
            return !string.IsNullOrEmpty(id) && All().GetDevice(id, out device) == 0 && device.GetState(out state) == 0 && state == 1;
        }

        static string Name(IMMDevice device)
        {
            IPropertyStore store;
            if (device.OpenPropertyStore(0, out store) != 0) return "";
            var key = new PropertyKey { Set = new Guid("A45C254E-DF1C-4EFD-8020-67D146A850E0"), Id = 14 };
            PropVariant value;
            if (store.GetValue(ref key, out value) != 0) return "";
            string name = value.Type == 31 ? Marshal.PtrToStringUni(value.Value) : "";
            Native.PropVariantClear(ref value);
            return name;
        }

        public static string Name(string id)
        {
            try { return Name(Get(id)); } catch (COMException) { return "an endpoint that is gone"; }
        }

        public static List<KeyValuePair<string, string>> List()
        {
            var found = new List<KeyValuePair<string, string>>();
            IMMDeviceCollection devices;
            uint count;
            if (All().EnumAudioEndpoints(0, 1, out devices) != 0 || devices.GetCount(out count) != 0) return found;
            for (uint i = 0; i < count; i++)
            {
                IMMDevice device;
                string id;
                if (devices.Item(i, out device) == 0 && device.GetId(out id) == 0) found.Add(new KeyValuePair<string, string>(id, Name(device)));
            }
            return found;
        }

        public static string Find(string nameOrId)
        {
            foreach (var e in List())
                if (e.Key == nameOrId || e.Value.IndexOf(nameOrId, StringComparison.OrdinalIgnoreCase) >= 0) return e.Key;
            return null;
        }
    }

    // Loopback on a real sound card can lag by 70 ms and more, because the driver
    // records after its own processing. A virtual sound card has no such delay, so
    // when one is installed it becomes the default output while the device is
    // connected, and the previous default returns afterwards.
    static class Output
    {
        static readonly string[] sinks = { "Steam Streaming Speakers", "CABLE Input", "Virtual Desktop Audio" };
        static readonly string file = Path.Combine(Log.Folder, "usb_speaker_server.state");
        static readonly object gate = new object();
        static string sink;
        static bool switched, ours;             // done for this connection; still in effect
        static DateTime closed;
        public static volatile string Target;   // endpoint to record

        public static void Update(Options options, bool connected, double lostSeconds)
        {
            lock (gate)
            {
                if ((DateTime.UtcNow - closed).TotalSeconds < 60) return;
                string current = Endpoints.Default(0);
                if (options.Endpoint != null) { Target = Endpoints.Find(options.Endpoint) ?? current; return; }
                if (!options.KeepOutput && !Endpoints.Active(sink))
                {
                    sink = null;
                    foreach (string name in sinks) if (sink == null) sink = Endpoints.Find(name);
                }
                if (options.KeepOutput || sink == null) { Target = current; return; }
                Target = sink;

                if (connected && !switched)
                {
                    switched = true;
                    if (current == sink) return;
                    File.WriteAllLines(file, new[] { sink, current ?? "", Endpoints.Default(1) ?? "", Endpoints.Default(2) ?? "" });
                    ours = true;
                    for (int role = 0; role < 3; role++) Set(sink, role);
                    Log.Line("Windows output: " + Endpoints.Name(sink) + " (was " + Endpoints.Name(current) + ")");
                }
                else if (ours && current != sink)
                {
                    Log.Line("Windows output was changed to " + Endpoints.Name(current) + ", leaving it alone");
                    ours = false;
                    File.Delete(file);
                }
                else if (!connected && switched && lostSeconds > 15) RestoreLocked();
            }
        }

        static void Set(string id, int role)
        {
            int hr = ((IPolicyConfig)new PolicyConfigClient()).SetDefaultEndpoint(id, role);
            if (hr < 0) Log.Problem("Changing the Windows output failed: 0x" + hr.ToString("X8"));
        }

        // For the end of the process or session. A cancelled shutdown gets a minute.
        public static void Restore()
        {
            lock (gate)
            {
                closed = DateTime.UtcNow;
                RestoreLocked();
            }
        }

        static void RestoreLocked()
        {
            switched = ours = false;
            try
            {
                if (!File.Exists(file)) return;
                string[] saved = File.ReadAllLines(file);
                for (int role = 0; role < 3 && saved.Length == 4; role++)
                    if (Endpoints.Default(role) == saved[0] && Endpoints.Active(saved[role + 1])) Set(saved[role + 1], role);
                File.Delete(file);
                Log.Line("Windows output restored: " + Endpoints.Name(Endpoints.Default(0)));
            }
            catch (IOException e) { Log.Problem("restoring the Windows output: " + e.Message); }
        }
    }

    // ---- adb ------------------------------------------------------------------

    static class Adb
    {
        static Socket Request(string service)
        {
            var s = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            try
            {
                s.NoDelay = true;
                s.SendBufferSize = 1 << 20;
                s.ReceiveTimeout = s.SendTimeout = 5000;
                s.Connect(IPAddress.Loopback, 5037);
                Ask(s, service);
                return s;
            }
            catch { s.Close(); throw; }
        }

        static void Ask(Socket s, string service)
        {
            byte[] text = Encoding.UTF8.GetBytes(service);
            s.Send(Encoding.ASCII.GetBytes(text.Length.ToString("x4")));
            s.Send(text);
            string status = Encoding.ASCII.GetString(Read(s, 4));
            if (status != "OKAY") throw new IOException(status == "FAIL" ? "adb: " + ReadString(s) : "adb gave an unexpected reply");
        }

        static byte[] Read(Socket s, int n)
        {
            var b = new byte[n];
            for (int have = 0; have < n; )
            {
                int k = s.Receive(b, have, n - have, SocketFlags.None);
                if (k == 0) throw new IOException("adb closed the connection");
                have += k;
            }
            return b;
        }

        static string ReadString(Socket s)
        {
            return Encoding.UTF8.GetString(Read(s, Convert.ToInt32(Encoding.ASCII.GetString(Read(s, 4)), 16)));
        }

        public static Socket Open(string serial, string service)
        {
            Socket s = Request("host:transport:" + serial);
            try { Ask(s, service); return s; } catch { s.Close(); throw; }
        }

        // The first ready device on a cable, or null.
        public static string FindDevice(string wanted, out string problem)
        {
            problem = "waiting for " + (wanted ?? "a device") + " (connect it over USB with USB debugging on)";
            using (Socket s = Request("host:devices"))
            {
                foreach (string line in ReadString(s).Split('\n'))
                {
                    string[] f = line.Trim().Split('\t');
                    if (f.Length < 2) continue;
                    bool cable = f[0].IndexOf(':') < 0 && !f[0].Contains("._adb-tls") && !f[0].StartsWith("emulator-");
                    if (wanted != null ? f[0] != wanted : !cable) continue;
                    if (f[1] == "device") return f[0];
                    problem = f[0] + " is " + f[1] + (f[1] == "unauthorized" ? ": allow USB debugging on its screen" : "");
                }
            }
            return null;
        }

        public static void Push(string serial, byte[] data, string path)
        {
            using (Socket s = Open(serial, "sync:"))
            {
                Action<string, int> head = (id, value) =>
                {
                    s.Send(Encoding.ASCII.GetBytes(id));
                    s.Send(BitConverter.GetBytes(value));
                };
                byte[] name = Encoding.UTF8.GetBytes(path + ",33261");  // regular file, mode 0755
                head("SEND", name.Length);
                s.Send(name);
                for (int i = 0; i < data.Length; i += 65536)
                {
                    int n = Math.Min(65536, data.Length - i);
                    head("DATA", n);
                    s.Send(data, i, n, SocketFlags.None);
                }
                head("DONE", (int)(DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds);
                byte[] reply = Read(s, 8);
                if (Encoding.ASCII.GetString(reply, 0, 4) != "OKAY")
                    throw new IOException("copying the player failed: " + Encoding.UTF8.GetString(Read(s, BitConverter.ToInt32(reply, 4))));
            }
        }

        public static void StartServer()
        {
            var places = new List<string> { Log.Folder };
            places.AddRange((Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'));
            places.Add(@"C:\platform-tools");
            places.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Android\Sdk\platform-tools"));
            foreach (string place in places)
            {
                string exe;
                try { exe = Path.Combine(place.Trim().Trim('"'), "adb.exe"); } catch (ArgumentException) { continue; }
                if (!File.Exists(exe)) continue;
                Log.Problem("starting the adb server: " + exe);
                using (Process p = Process.Start(new ProcessStartInfo(exe, "start-server") { UseShellExecute = false, CreateNoWindow = true }))
                    p.WaitForExit(10000);
                return;
            }
            Log.Problem("adb.exe not found: install Android platform-tools and add the folder to PATH");
        }
    }

    // ---- the connection to the player ------------------------------------------

    class Link
    {
        const string Remote = "/data/local/tmp/usbspeaker";
        const int HeaderSize = 40, MaxFrames = 4800;
        static readonly double tick = 1e9 / Stopwatch.Frequency;

        readonly object gate = new object();
        readonly Options options;
        readonly byte[] player;
        readonly string hash;
        readonly byte[] packet = new byte[HeaderSize + MaxFrames * 8];
        Socket socket;
        volatile bool ready, stop;
        int sent, acked;
        bool restart;
        long position, lost = Now();

        public Link(Options o)
        {
            options = o;
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("usbspeaker"))
            {
                player = new byte[s.Length];
                s.Read(player, 0, player.Length);
            }
            using (MD5 md5 = MD5.Create()) hash = BitConverter.ToString(md5.ComputeHash(player)).Replace("-", "").ToLowerInvariant();
        }

        public bool Ready { get { return ready; } }
        public double LostSeconds { get { return ready ? 0 : (Now() - lost) / 1e9; } }
        public static long Now() { return (long)(Stopwatch.GetTimestamp() * tick); }

        // The next packet starts a new timeline.
        public void Restart() { lock (gate) restart = true; }

        // Called by the capture thread with float stereo frames, or null for silence.
        // Never waits: audio that cannot leave now is already late, so it is dropped,
        // and the player learns from the position how much is missing.
        public void Send(IntPtr data, int frames, int rate, int missing)
        {
            for (position += missing; frames > 0; )
            {
                int n = Math.Min(frames, MaxFrames);
                SendPacket(data, n, rate);
                if (data != IntPtr.Zero) data += n * 8;
                position += n;
                frames -= n;
            }
        }

        void SendPacket(IntPtr data, int frames, int rate)
        {
            lock (gate)
            {
                if (!ready) return;
                if ((long)(sent - acked) * frames > rate * 3L / 10) return;
                Put(0, 0x32505355);
                Put(4, sent);
                Put(8, frames);
                Put(12, rate);
                Put(16, restart ? 1 : 0);
                Put(24, Now());
                Put(32, position);
                if (data == IntPtr.Zero) Array.Clear(packet, HeaderSize, frames * 8);
                else Marshal.Copy(data, packet, HeaderSize, frames * 8);
                try
                {
                    socket.Send(packet, 0, HeaderSize + frames * 8, SocketFlags.None);
                    sent++;
                    restart = false;
                }
                catch (SocketException) { ready = false; }
                catch (ObjectDisposedException) { ready = false; }
            }
        }

        void Put(int at, int v) { for (int i = 0; i < 4; i++) packet[at + i] = (byte)(v >> 8 * i); }
        void Put(int at, long v) { for (int i = 0; i < 8; i++) packet[at + i] = (byte)(v >> 8 * i); }

        public void Close()
        {
            stop = true;
            ready = false;
            Socket s = socket;
            if (s != null) s.Close();
        }

        public void Run()
        {
            for (int failures = 0; !stop; )
            {
                long began = Now();
                try
                {
                    string problem, serial = Adb.FindDevice(options.Serial, out problem);
                    if (serial == null) { Log.Problem(problem); Thread.Sleep(700); continue; }
                    foreach (Process p in Process.GetProcessesByName("adb")) using (p) Native.FullSpeed(p);
                    Play(serial);
                }
                catch (SocketException e)
                {
                    if (stop) return;
                    if (e.SocketErrorCode == SocketError.ConnectionRefused) Adb.StartServer();
                    else Log.Problem("connection: " + e.Message);
                }
                catch (Exception e) { if (!stop) Log.Problem("connection: " + e.Message); }
                failures = Now() - began > 10000000000L ? 0 : Math.Min(failures + 1, 5);
                for (int i = 0; i < 1 << failures && !stop; i++) Thread.Sleep(80);
            }
        }

        void Play(string serial)
        {
            string arguments = (options.NoMmap ? " --no-mmap" : "") + (options.Trace != null ? " --trace" : "") + (options.Margin > 0 ? " --margin=" + options.Margin : "");
            string command = "exec:pkill -x usbspeaker && sleep 0.3; case \"$(md5sum " + Remote + " 2>/dev/null)\" in " + hash + "*) exec " + Remote + arguments + ";; *) echo OLD;; esac";
            FileStream trace = options.Trace != null ? new FileStream(options.Trace, FileMode.Create, FileAccess.Write, FileShare.Read) : null;
            bool played = false;
            try
            {
                socket = Adb.Open(serial, command);
                socket.ReceiveTimeout = 8000;
                var stats = new Stats();
                foreach (string line in Lines(socket))
                {
                    if (line.StartsWith("S "))
                    {
                        int next = stats.Add(line, Now());
                        lock (gate) acked = next;
                        stats.LogEachMinute();
                    }
                    else if (line.StartsWith("P ") && trace != null)
                    {
                        string[] f = line.Split(' ');
                        for (int i = 1; i < 3; i++) trace.Write(BitConverter.GetBytes(long.Parse(f[i])), 0, 8);
                    }
                    else if (line.StartsWith("H "))         // also sent when the player had to reopen its stream
                    {
                        Log.Line("playing on " + serial + ": " + line.Substring(2));
                        if (played) continue;
                        socket.ReceiveTimeout = 5000;       // status arrives ten times a second
                        lock (gate)
                        {
                            sent = acked = 0;
                            restart = ready = played = true;
                        }
                    }
                    else if (line == "OLD")
                    {
                        Log.Line("copying the player to " + serial);
                        Adb.Push(serial, player, Remote);
                        return;
                    }
                    else Log.Problem(serial + ": " + line);
                }
                if (!stop) Log.Line("connection to " + serial + " closed");
            }
            finally
            {
                ready = false;
                if (played) lost = Now();
                if (socket != null) socket.Close();
                if (trace != null) trace.Close();
            }
        }

        static IEnumerable<string> Lines(Socket s)
        {
            var buffer = new byte[65536];
            for (int have = 0; ; )
            {
                int n = s.Receive(buffer, have, buffer.Length - have, SocketFlags.None);
                if (n == 0) yield break;
                have += n;
                int from = 0, end;
                while ((end = Array.IndexOf(buffer, (byte)10, from, have - from)) >= 0)
                {
                    yield return Encoding.UTF8.GetString(buffer, from, end - from).TrimEnd('\r');
                    from = end + 1;
                }
                have -= from;
                if (have == buffer.Length) have = 0;
                Buffer.BlockCopy(buffer, from, buffer, 0, have);
            }
        }
    }

    // Latency from Windows handing over a block of audio to the device's DAC playing
    // it. The clocks are matched through the fastest recent round trip, as in NTP.
    class Stats
    {
        readonly Dictionary<string, long> now = new Dictionary<string, long>(), before = new Dictionary<string, long>();
        long bestTrip = long.MaxValue, bestAt, offset, logged;
        double sum, low = 1e9, high;
        int count;

        // Returns how many packets the player has received.
        public int Add(string line, long time)
        {
            foreach (string part in line.Substring(2).Split(' '))
            {
                int eq = part.IndexOf('=');
                long v;
                if (eq > 0 && long.TryParse(part.Substring(eq + 1), out v)) now[part.Substring(0, eq)] = v;
            }
            long pc = now["pc"], trip = time - pc - (now["tx"] - now["rx"]);
            if (pc == 0) return 0;
            if (trip < bestTrip || time - bestAt > 10000000000L)
            {
                bestTrip = trip;
                bestAt = time;
                offset = now["rx"] - pc - trip / 2;
            }
            if (now["dac"] != 0)
            {
                double ms = (now["dac"] - offset - pc) / 1e6;
                sum += ms;
                count++;
                low = Math.Min(low, ms);
                high = Math.Max(high, ms);
            }
            return (int)now["seq"] + 1;
        }

        long Since(string key)
        {
            long a;
            before.TryGetValue(key, out a);
            return now[key] - a;
        }

        public void LogEachMinute()
        {
            long t = Link.Now();
            if (logged == 0) logged = t - 50000000000L;     // first line after ten seconds
            if (t - logged < 60000000000L || count == 0) return;
            logged = t;
            Log.Line(string.Format(CultureInfo.InvariantCulture,
                "latency {0:F0} ms ({1:F0}-{2:F0}), {3:F0} of it for USB jitter; {4} short gaps, {5} stalls, {6} device underruns, {7} ms lost",
                sum / count, low, high, now["margin"] / 1000.0, Since("late"), Since("stalls"), Since("xruns"), Since("lost") / 48));
            foreach (var pair in now) before[pair.Key] = pair.Value;
            sum = high = count = 0;
            low = 1e9;
        }
    }

    // ---- recording what Windows plays --------------------------------------------

    class Capture
    {
        const uint Loopback = 0x20000, EventCallback = 0x40000, AutoConvert = 0x88000000, Silent = 2;
        const long Buffer200ms = 2000000;
        readonly Link link;
        volatile bool stop;

        public Capture(Link l) { link = l; }
        public void Stop() { stop = true; }

        public void Run()
        {
            uint index = 0;
            IntPtr task = Native.AvSetMmThreadCharacteristics("Pro Audio", ref index);
            if (task != IntPtr.Zero) Native.AvSetMmThreadPriority(task, 2);
            else Thread.CurrentThread.Priority = ThreadPriority.Highest;
            while (!stop)
            {
                string target = Output.Target;
                if (target == null || !link.Ready) { Thread.Sleep(50); continue; }
                try { Record(target); }
                catch (COMException e)      // device unplugged, format changed, exclusive use, ...
                {
                    Log.Problem("recording " + Endpoints.Name(target) + ": " + e.Message + " (0x" + e.ErrorCode.ToString("X8") + "), retrying");
                    Thread.Sleep(300);
                }
            }
        }

        static T Activate<T>(IMMDevice device)
        {
            object o;
            Guid iid = typeof(T).GUID;
            Native.Check(device.Activate(ref iid, 23, IntPtr.Zero, out o), "Activating the audio client");
            return (T)o;
        }

        static T Service<T>(IAudioClient client)
        {
            object o;
            Guid iid = typeof(T).GUID;
            Native.Check(client.GetService(ref iid, out o), "Opening the audio service");
            return (T)o;
        }

        void Record(string id)
        {
            IMMDevice device = Endpoints.Get(id);
            IAudioClient player = Activate<IAudioClient>(device), recorder = Activate<IAudioClient>(device);
            IntPtr mix, format = Marshal.AllocCoTaskMem(18);
            Native.Check(player.GetMixFormat(out mix), "GetMixFormat");
            try
            {
                // Always float stereo at the device's own rate. Windows converts if needed.
                var f = (WaveFormat)Marshal.PtrToStructure(mix, typeof(WaveFormat));
                bool native = f.Channels == 2 && f.Bits == 32 && (f.Tag == 3 || f.Tag == 0xFFFE);
                Marshal.StructureToPtr(new WaveFormat { Tag = 3, Channels = 2, Rate = f.Rate, BytesPerSecond = f.Rate * 8, BlockAlign = 8, Bits = 32 }, format, false);

                // Loopback only runs while something is playing, so play silence.
                uint size, padding, frames;
                IntPtr data;
                Native.Check(player.Initialize(0, 0, Buffer200ms, 0, mix, IntPtr.Zero), "Starting silent playback");
                Native.Check(player.GetBufferSize(out size), "GetBufferSize");
                var silence = Service<IAudioRenderClient>(player);
                Native.Check(silence.GetBuffer(size, out data), "GetBuffer");
                Native.Check(silence.ReleaseBuffer(size, Silent), "ReleaseBuffer");

                using (var arrived = new AutoResetEvent(false))
                {
                    Native.Check(recorder.Initialize(0, Loopback | EventCallback | (native ? 0 : AutoConvert), Buffer200ms, 0, format, IntPtr.Zero), "Starting loopback capture");
                    Native.Check(recorder.SetEventHandle(arrived.SafeWaitHandle.DangerousGetHandle()), "SetEventHandle");
                    var packets = Service<IAudioCaptureClient>(recorder);
                    Native.Check(player.Start(), "Start");
                    Native.Check(recorder.Start(), "Start");
                    Log.Line("recording " + Endpoints.Name(id) + ", " + f.Rate + " Hz" + (native ? "" : ", converted from " + f.Channels + " channels, " + f.Bits + " bits"));
                    link.Restart();
                    ulong expected = 0;
                    int wait = 20;
                    while (!stop && link.Ready && Output.Target == id)
                    {
                        bool signalled = arrived.WaitOne(wait);
                        bool any = false;
                        while (true)
                        {
                            Native.Check(packets.GetNextPacketSize(out frames), "GetNextPacketSize");
                            if (frames == 0) break;
                            uint flags;
                            ulong at, qpc;
                            Native.Check(packets.GetBuffer(out data, out frames, out flags, out at, out qpc), "GetBuffer");
                            int missing = expected != 0 && at > expected && at - expected < (ulong)f.Rate ? (int)(at - expected) : 0;
                            expected = at + frames;
                            link.Send((flags & Silent) != 0 ? IntPtr.Zero : data, (int)frames, f.Rate, missing);
                            Native.Check(packets.ReleaseBuffer(frames), "ReleaseBuffer");
                            any = true;
                        }
                        if (any && !signalled) wait = 2;    // some drivers never signal the event
                        if (player.GetCurrentPadding(out padding) >= 0 && size - padding > size / 4 && silence.GetBuffer(size - padding, out data) >= 0)
                            silence.ReleaseBuffer(size - padding, Silent);
                    }
                    recorder.Stop();
                    player.Stop();
                }
            }
            finally
            {
                Marshal.FreeCoTaskMem(mix);
                Marshal.FreeCoTaskMem(format);
                Marshal.ReleaseComObject(recorder);
                Marshal.ReleaseComObject(player);
            }
        }
    }

    // ---- processes ----------------------------------------------------------------

    static class Program
    {
        static readonly string exe = Assembly.GetExecutingAssembly().Location;

        [MTAThread]
        static int Main(string[] args)
        {
            foreach (string a in args)
            {
                if (a.StartsWith("--worker=")) return Work(int.Parse(a.Substring(9)), new Options(args));
                if (a == "--stop") { StopOthers(); Output.Restore(); return 0; }
                if (a == "--list")
                {
                    Native.AttachConsole(-1);
                    foreach (var e in Endpoints.List()) Console.WriteLine(e.Value + "\r\n    " + e.Key);
                    return 0;
                }
            }
            return Supervise(args);
        }

        static EventWaitHandle StopEvent() { return new EventWaitHandle(false, EventResetMode.ManualReset, "Local\\AndroidUsbSpeaker.Stop"); }

        // Ask a running instance to finish, then make sure.
        static void StopOthers()
        {
            int self = Process.GetCurrentProcess().Id;
            using (EventWaitHandle stop = StopEvent())
            {
                stop.Set();
                for (int i = 0; i < 70; i++)
                {
                    int left = 0;
                    foreach (Process p in Process.GetProcessesByName("usb_speaker_server"))
                        using (p)
                        {
                            if (p.Id == self) continue;
                            left++;
                            if (i >= 50) try { p.Kill(); } catch (Exception) { }
                        }
                    if (left == 0) break;
                    Thread.Sleep(100);
                }
                stop.Reset();
            }
        }

        static int Supervise(string[] args)
        {
            StopOthers();
            Output.Restore();       // in case the last run ended with a power cut
            Log.Line(("started " + string.Join(" ", args)).Trim());
            string line = "--worker=" + Process.GetCurrentProcess().Id;
            foreach (string a in args) line += " \"" + a + "\"";
            using (EventWaitHandle stop = StopEvent())
            {
                for (int crashes = 0; ; )
                {
                    DateTime began = DateTime.UtcNow;
                    using (Process worker = Process.Start(new ProcessStartInfo(exe, line) { UseShellExecute = false }))
                    {
                        if (WaitHandle.WaitAny(new[] { stop, Native.ExitOf(worker) }) == 0 && !worker.WaitForExit(4000))
                            try { worker.Kill(); } catch (Exception) { }
                        Output.Restore();
                        if (stop.WaitOne(0)) { Log.Line("stopped"); return 0; }
                        Log.Line("worker ended unexpectedly (" + worker.ExitCode + "), restarting");
                    }
                    crashes = (DateTime.UtcNow - began).TotalSeconds > 60 ? 0 : Math.Min(crashes + 1, 5);
                    if (stop.WaitOne(250 << crashes)) return 0;
                }
            }
        }

        static int Work(int parent, Options options)
        {
            AppDomain.CurrentDomain.UnhandledException += (s, e) => { Log.Line("error: " + e.ExceptionObject); Environment.Exit(1); };
            Native.timeBeginPeriod(1);
            GCSettings.LatencyMode = GCLatencyMode.SustainedLowLatency;
            using (Process self = Process.GetCurrentProcess()) Native.FullSpeed(self);
            var link = new Link(options);
            var capture = new Capture(link);
            var threads = new[] { new Thread(link.Run), new Thread(capture.Run) };
            foreach (Thread t in threads) { t.IsBackground = true; t.Start(); }
            SystemEvents.SessionEnding += (s, e) => Output.Restore();   // sign-out or shutdown

            using (EventWaitHandle stop = StopEvent())
            using (Process supervisor = Process.GetProcessById(parent))
            {
                var ends = new[] { stop, Native.ExitOf(supervisor) };
                do
                {
                    try { Output.Update(options, link.Ready, link.LostSeconds); }
                    catch (COMException e) { Log.Problem("audio endpoints: " + e.Message); }    // the audio service is restarting
                    catch (IOException e) { Log.Problem("audio endpoints: " + e.Message); }
                } while (WaitHandle.WaitAny(ends, 500) == WaitHandle.WaitTimeout);
            }
            capture.Stop();
            link.Close();
            foreach (Thread t in threads) t.Join(1000);
            Output.Restore();
            return 0;
        }
    }
}
