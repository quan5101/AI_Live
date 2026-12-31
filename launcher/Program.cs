using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace AlphaBooksAILive
{
    internal static class Program
    {
        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        public static string RootDir;
        public static string LogDir;
        public static readonly string ObsExe = @"C:\Program Files\obs-studio\bin\64bit\obs64.exe";
        public static readonly string WebUrl = "http://127.0.0.1:8090";

        [STAThread]
        private static int Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }

            RootDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/');
            LogDir = Path.Combine(RootDir, "logs");
            if (!Directory.Exists(LogDir))
            {
                Directory.CreateDirectory(LogDir);
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            // Smoke test mode for automated QA (renders Splash with live probe + saves PNG, does NOT start/stop services)
            if (args != null && args.Length >= 1 && args[0] == "--smoke-test")
            {
                string outPng = args.Length >= 2 ? args[1] : Path.Combine(Path.GetTempPath(), "splash_qa.png");
                return RunSmokeTest(outPng);
            }

            bool createdNew;
            using (Mutex mutex = new Mutex(true, "Global\\AlphaBooksAILiveStudio_v1", out createdNew))
            {
                if (!createdNew)
                {
                    ServiceHelper.OpenObsIfNeeded();
                    ServiceHelper.OpenDashboardApp();
                    return 0;
                }

                TrayAppContext ctx = new TrayAppContext();
                Application.Run(ctx);
                return 0;
            }
        }

        private static int RunSmokeTest(string outPng)
        {
            try
            {
                GpuInfo gpu = ServiceHelper.ProbeGpu();
                ServiceState st = ServiceHelper.ProbeAllServices();

                using (SplashForm splash = new SplashForm(null))
                {
                    splash.ApplyProbe(st, gpu, "Kiểm tra hệ thống sẵn sàng (chế độ thử nghiệm).", 68);
                    splash.CreateControl();
                    splash.Show();
                    Application.DoEvents();
                    using (Bitmap bmp = new Bitmap(splash.Width, splash.Height))
                    {
                        splash.DrawToBitmap(bmp, new Rectangle(0, 0, splash.Width, splash.Height));
                        string dir = Path.GetDirectoryName(outPng);
                        if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                        {
                            Directory.CreateDirectory(dir);
                        }
                        bmp.Save(outPng, ImageFormat.Png);
                    }
                    splash.Close();
                }

                string report = string.Format(
                    CultureInfo.InvariantCulture,
                    "{{\"ok\":true,\"mediamtx\":{0},\"tts\":{1},\"livetalking\":{2},\"brain\":{3},\"vram_free_mb\":{4},\"vram_total_mb\":{5},\"gpu_temp_c\":{6},\"png\":\"{7}\"}}",
                    st.MediaMtx ? "true" : "false",
                    st.Tts ? "true" : "false",
                    st.LiveTalking ? "true" : "false",
                    st.Brain ? "true" : "false",
                    gpu.FreeMb,
                    gpu.TotalMb,
                    gpu.TempC,
                    outPng.Replace("\\", "\\\\")
                );
                File.WriteAllText(outPng + ".json", report, Encoding.UTF8);
                return 0;
            }
            catch (Exception ex)
            {
                File.WriteAllText(outPng + ".err.txt", ex.ToString(), Encoding.UTF8);
                return 1;
            }
        }
    }

    internal class GpuInfo
    {
        public bool Available;
        public int UsedMb;
        public int FreeMb;
        public int TotalMb;
        public int TempC;
    }

    internal class ServiceState
    {
        public bool MediaMtx;
        public bool Tts;
        public bool LiveTalking;
        public bool Brain;
    }

    internal static class ServiceHelper
    {
        private static readonly HttpClient _http = CreateHttpClient();

        private static HttpClient CreateHttpClient()
        {
            HttpClient c = new HttpClient();
            c.Timeout = TimeSpan.FromMilliseconds(1800);
            return c;
        }

        public static bool TestTcp(string host, int port)
        {
            try
            {
                using (TcpClient client = new TcpClient())
                {
                    IAsyncResult ar = client.BeginConnect(host, port, null, null);
                    bool ok = ar.AsyncWaitHandle.WaitOne(700, false);
                    if (ok && client.Connected)
                    {
                        client.EndConnect(ar);
                        return true;
                    }
                    return false;
                }
            }
            catch
            {
                return false;
            }
        }

        public static bool TestHttpOk(string url)
        {
            try
            {
                HttpResponseMessage res = _http.GetAsync(url).GetAwaiter().GetResult();
                return (int)res.StatusCode == 200;
            }
            catch
            {
                return false;
            }
        }

        public static ServiceState ProbeAllServices()
        {
            ServiceState st = new ServiceState();
            st.MediaMtx = TestTcp("127.0.0.1", 1935);
            st.Tts = TestHttpOk("http://127.0.0.1:8080/health");
            st.LiveTalking = TestHttpOk("http://127.0.0.1:8010/api/admin/sessions");
            st.Brain = TestHttpOk("http://127.0.0.1:8090/api/ping");
            return st;
        }

        public static GpuInfo ProbeGpu()
        {
            GpuInfo info = new GpuInfo();
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = "nvidia-smi";
                psi.Arguments = "--query-gpu=memory.used,memory.free,memory.total,temperature.gpu --format=csv,noheader,nounits";
                psi.UseShellExecute = false;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.CreateNoWindow = true;
                using (Process p = Process.Start(psi))
                {
                    string output = p.StandardOutput.ReadToEnd();
                    p.WaitForExit(3000);
                    string[] lines = output.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                    if (lines.Length > 0)
                    {
                        string[] parts = lines[0].Split(',');
                        if (parts.Length >= 4)
                        {
                            info.UsedMb = int.Parse(parts[0].Trim(), CultureInfo.InvariantCulture);
                            info.FreeMb = int.Parse(parts[1].Trim(), CultureInfo.InvariantCulture);
                            info.TotalMb = int.Parse(parts[2].Trim(), CultureInfo.InvariantCulture);
                            info.TempC = int.Parse(parts[3].Trim(), CultureInfo.InvariantCulture);
                            info.Available = true;
                        }
                    }
                }
            }
            catch { }
            return info;
        }

        public static Process StartHiddenWithLogs(string exePath, string arguments, string workingDir, string logBaseName)
        {
            string outPath = Path.Combine(Program.LogDir, logBaseName + ".out.log");
            string errPath = Path.Combine(Program.LogDir, logBaseName + ".err.log");
            StreamWriter outWriter = new StreamWriter(new FileStream(outPath, FileMode.Create, FileAccess.Write, FileShare.ReadWrite), new UTF8Encoding(false));
            StreamWriter errWriter = new StreamWriter(new FileStream(errPath, FileMode.Create, FileAccess.Write, FileShare.ReadWrite), new UTF8Encoding(false));
            outWriter.AutoFlush = true;
            errWriter.AutoFlush = true;
            object outLock = new object();
            object errLock = new object();

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = exePath;
            psi.Arguments = arguments;
            psi.WorkingDirectory = workingDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

            Process proc = new Process();
            proc.StartInfo = psi;
            proc.EnableRaisingEvents = true;
            proc.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
            {
                if (e.Data != null)
                {
                    lock (outLock) { try { outWriter.WriteLine(e.Data); } catch { } }
                }
            };
            proc.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
            {
                if (e.Data != null)
                {
                    lock (errLock) { try { errWriter.WriteLine(e.Data); } catch { } }
                }
            };
            proc.Exited += delegate(object sender, EventArgs e)
            {
                lock (outLock) { try { outWriter.Dispose(); } catch { } }
                lock (errLock) { try { errWriter.Dispose(); } catch { } }
            };

            proc.Start();
            proc.BeginOutputReadLine();
            proc.BeginErrorReadLine();
            return proc;
        }

        public static Dictionary<string, int> LoadPidFile(string fileName)
        {
            Dictionary<string, int> map = new Dictionary<string, int>();
            string path = Path.Combine(Program.LogDir, fileName);
            if (!File.Exists(path)) return map;
            try
            {
                string txt = File.ReadAllText(path, Encoding.UTF8);
                MatchCollection matches = Regex.Matches(txt, "\"([a-zA-Z0-9_]+)\"\\s*:\\s*(\\d+)");
                foreach (Match m in matches)
                {
                    int pid;
                    if (int.TryParse(m.Groups[2].Value, out pid))
                    {
                        map[m.Groups[1].Value] = pid;
                    }
                }
            }
            catch { }
            return map;
        }

        public static void SavePidFile(string fileName, Dictionary<string, int> map)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append("{\r\n");
            int idx = 0;
            foreach (KeyValuePair<string, int> kv in map)
            {
                idx++;
                sb.AppendFormat("  \"{0}\": {1}{2}\r\n", kv.Key, kv.Value, idx < map.Count ? "," : "");
            }
            sb.Append("}\r\n");
            string path = Path.Combine(Program.LogDir, fileName);
            File.WriteAllText(path, sb.ToString(), Encoding.UTF8);
        }

        public static void RunStopAllScriptHidden()
        {
            string scriptPath = Path.Combine(Program.RootDir, "scripts", "stop-all.ps1");
            if (!File.Exists(scriptPath)) return;
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = "powershell.exe";
                psi.Arguments = string.Format("-NoProfile -ExecutionPolicy Bypass -File \"{0}\"", scriptPath);
                psi.WorkingDirectory = Program.RootDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                using (Process p = Process.Start(psi))
                {
                    p.WaitForExit(20000);
                }
            }
            catch { }
        }

        public static string FindAppBrowser()
        {
            string[] candidates = new string[]
            {
                @"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                @"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                @"C:\Program Files\Google\Chrome\Application\chrome.exe",
                @"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
            };
            foreach (string path in candidates)
            {
                if (File.Exists(path)) return path;
            }
            return null;
        }

        public static void OpenDashboardApp()
        {
            try
            {
                string browser = FindAppBrowser();
                if (!string.IsNullOrEmpty(browser))
                {
                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = browser;
                    psi.Arguments = string.Format("--app={0} --window-size=1280,860", Program.WebUrl);
                    psi.UseShellExecute = true;
                    Process.Start(psi);
                    return;
                }
                Process.Start(Program.WebUrl);
            }
            catch { }
        }

        public static void OpenObsIfNeeded()
        {
            try
            {
                if (Process.GetProcessesByName("obs64").Length > 0) return;
                if (File.Exists(Program.ObsExe))
                {
                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = Program.ObsExe;
                    psi.WorkingDirectory = Path.GetDirectoryName(Program.ObsExe);
                    psi.UseShellExecute = true;
                    Process.Start(psi);
                }
            }
            catch { }
        }
    }

    internal class TrayAppContext : ApplicationContext
    {
        private readonly NotifyIcon _tray;
        private SplashForm _splash;
        private bool _isBusy;

        public TrayAppContext()
        {
            Icon appIcon = SystemIcons.Application;
            try
            {
                Icon extracted = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                if (extracted != null) appIcon = extracted;
            }
            catch { }

            ContextMenuStrip menu = new ContextMenuStrip();
            menu.Items.Add("Mở Bảng Điều Khiển AI", null, delegate { ServiceHelper.OpenDashboardApp(); });
            menu.Items.Add("Mở OBS Studio", null, delegate { ServiceHelper.OpenObsIfNeeded(); });
            menu.Items.Add("Kiểm tra trạng thái & VRAM", null, delegate { ShowStatusPopup(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Khởi động lại toàn bộ hệ thống", null, delegate { RestartAll(); });
            menu.Items.Add("Mở thư mục nhật ký (logs)", null, delegate
            {
                try { Process.Start("explorer.exe", Program.LogDir); } catch { }
            });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Tắt toàn bộ hệ thống & Thoát", null, delegate { ShutdownAndExit(); });

            _tray = new NotifyIcon();
            _tray.Icon = appIcon;
            _tray.Text = "Alpha Books AI Live Studio";
            _tray.ContextMenuStrip = menu;
            _tray.Visible = true;
            _tray.DoubleClick += delegate { ServiceHelper.OpenDashboardApp(); };

            BeginStartupSequence();
        }

        private void BeginStartupSequence()
        {
            if (_isBusy) return;
            _isBusy = true;

            _splash = new SplashForm(this);
            _splash.Show();

            Task.Run(delegate { RunStartupWorker(); });
        }

        private void UpdateSplash(ServiceState st, GpuInfo gpu, string message, int percent)
        {
            SplashForm sf = _splash;
            if (sf == null || sf.IsDisposed) return;
            try
            {
                sf.BeginInvoke((MethodInvoker)delegate
                {
                    if (!sf.IsDisposed) sf.ApplyProbe(st, gpu, message, percent);
                });
            }
            catch { }
        }

        private bool ConfirmLowVram(GpuInfo gpu)
        {
            bool proceed = true;
            SplashForm sf = _splash;
            string msg = string.Format(
                CultureInfo.InvariantCulture,
                "VRAM trống hiện chỉ còn {0:0.0} GB / {1:0.0} GB (có thể Premiere, Photoshop hoặc CapCut đang mở).\r\n\r\nNên đóng bớt ứng dụng đồ họa nặng trước khi bật MC AI để tránh giật hoặc lỗi GPU.\r\n\r\nBạn vẫn muốn tiếp tục khởi động ngay?",
                gpu.FreeMb / 1024.0,
                gpu.TotalMb / 1024.0
            );
            if (sf != null && !sf.IsDisposed)
            {
                sf.Invoke((MethodInvoker)delegate
                {
                    DialogResult dr = MessageBox.Show(sf, msg, "Cảnh báo bộ nhớ GPU (VRAM)", MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
                    proceed = (dr == DialogResult.Yes);
                });
            }
            return proceed;
        }

        private void RunStartupWorker()
        {
            try
            {
                GpuInfo gpu = ServiceHelper.ProbeGpu();
                ServiceState st = ServiceHelper.ProbeAllServices();
                UpdateSplash(st, gpu, "Đang kiểm tra 4 dịch vụ và bộ nhớ GPU...", 12);

                if (st.MediaMtx && st.Tts && st.LiveTalking && st.Brain)
                {
                    UpdateSplash(st, gpu, "Hệ thống đã sẵn sàng! Đang mở Bảng điều khiển...", 100);
                    Thread.Sleep(600);
                    FinishStartupOpenUi();
                    return;
                }

                Dictionary<string, int> s1Pids = ServiceHelper.LoadPidFile("stage1-pids.json");
                Dictionary<string, int> s2Pids = ServiceHelper.LoadPidFile("stage2-pids.json");

                // 1. MediaMTX (:1935)
                if (!st.MediaMtx)
                {
                    UpdateSplash(st, gpu, "Đang khởi động luồng phát nội bộ MediaMTX (:1935)...", 24);
                    string mtxExe = Path.Combine(Program.RootDir, "mediamtx", "mediamtx.exe");
                    if (!File.Exists(mtxExe)) throw new FileNotFoundException("Không tìm thấy mediamtx\\mediamtx.exe");
                    Process pMtx = ServiceHelper.StartHiddenWithLogs(mtxExe, "mediamtx.yml", Path.Combine(Program.RootDir, "mediamtx"), "mediamtx");
                    s1Pids["mediamtx"] = pMtx.Id;
                    ServiceHelper.SavePidFile("stage1-pids.json", s1Pids);
                    WaitFor(delegate { return ServiceHelper.TestTcp("127.0.0.1", 1935); }, 15);
                    st.MediaMtx = ServiceHelper.TestTcp("127.0.0.1", 1935);
                }
                UpdateSplash(st, gpu, "MediaMTX sẵn sàng. Đang kiểm tra giọng đọc AI...", 36);

                // 2. VieNeu-TTS (:8080)
                if (!st.Tts)
                {
                    UpdateSplash(st, gpu, "Đang khởi động VieNeu-TTS (:8080 — chạy CPU)...", 44);
                    string ttsDir = Path.Combine(Program.RootDir, "tts-server");
                    string ttsPy = Path.Combine(ttsDir, ".venv", "Scripts", "python.exe");
                    if (!File.Exists(ttsPy)) throw new FileNotFoundException("Không tìm thấy tts-server\\.venv\\Scripts\\python.exe");
                    Process pTts = ServiceHelper.StartHiddenWithLogs(ttsPy, "server.py", ttsDir, "tts");
                    s1Pids["tts"] = pTts.Id;
                    ServiceHelper.SavePidFile("stage1-pids.json", s1Pids);
                    bool ok = WaitFor(delegate { return !pTts.HasExited && ServiceHelper.TestHttpOk("http://127.0.0.1:8080/health"); }, 90);
                    st.Tts = ok;
                    if (!ok) throw new Exception("VieNeu-TTS không khởi động được. Xem logs\\tts.err.log");
                }
                UpdateSplash(st, gpu, "Giọng đọc AI sẵn sàng. Đang kiểm tra MC Lip-Sync...", 58);

                // 3. LiveTalking (:8010) + VRAM check
                if (!st.LiveTalking)
                {
                    gpu = ServiceHelper.ProbeGpu();
                    if (gpu.Available && gpu.FreeMb < 9500)
                    {
                        if (!ConfirmLowVram(gpu))
                        {
                            UpdateSplash(st, gpu, "Đã tạm dừng bật MC AI. Đang mở bảng điều khiển...", 65);
                            Thread.Sleep(500);
                            FinishStartupOpenUi();
                            return;
                        }
                    }

                    UpdateSplash(st, gpu, "Đang nạp MC Lip-Sync MuseTalk 1.5 (:8010 — GPU)...", 66);
                    string ltDir = Path.Combine(Program.RootDir, "livetalking");
                    string ltPy = Path.Combine(ltDir, ".venv", "Scripts", "python.exe");
                    if (!File.Exists(ltPy)) throw new FileNotFoundException("Không tìm thấy livetalking\\.venv\\Scripts\\python.exe");
                    Process pLt = ServiceHelper.StartHiddenWithLogs(ltPy, "app.py --config config.yaml", ltDir, "livetalking");
                    s1Pids["livetalking"] = pLt.Id;
                    ServiceHelper.SavePidFile("stage1-pids.json", s1Pids);
                    bool ok = WaitFor(delegate { return !pLt.HasExited && ServiceHelper.TestHttpOk("http://127.0.0.1:8010/api/admin/sessions"); }, 120);
                    st.LiveTalking = ok;
                    if (!ok) throw new Exception("LiveTalking chưa sẵn sàng. Xem logs\\livetalking.err.log");
                }
                gpu = ServiceHelper.ProbeGpu();
                UpdateSplash(st, gpu, "MC Lip-Sync sẵn sàng. Đang bật Não Q&A...", 86);

                // 4. Brain (:8090)
                if (!st.Brain)
                {
                    string brPy = Path.Combine(Program.RootDir, "brain", ".venv", "Scripts", "python.exe");
                    if (!File.Exists(brPy)) throw new FileNotFoundException("Không tìm thấy brain\\.venv\\Scripts\\python.exe");
                    Process pBr = ServiceHelper.StartHiddenWithLogs(brPy, "brain\\server.py", Program.RootDir, "brain");
                    s2Pids["brain"] = pBr.Id;
                    ServiceHelper.SavePidFile("stage2-pids.json", s2Pids);
                    bool ok = WaitFor(delegate { return !pBr.HasExited && ServiceHelper.TestHttpOk("http://127.0.0.1:8090/api/ping"); }, 30);
                    st.Brain = ok;
                    if (!ok) throw new Exception("Brain Q&A không khởi động được. Xem logs\\brain.err.log");
                }

                gpu = ServiceHelper.ProbeGpu();
                UpdateSplash(st, gpu, "Hoàn tất! Đang mở OBS Studio & Bảng Điều Khiển...", 100);
                Thread.Sleep(700);
                FinishStartupOpenUi();
            }
            catch (Exception ex)
            {
                _isBusy = false;
                SplashForm sf = _splash;
                if (sf != null && !sf.IsDisposed)
                {
                    sf.BeginInvoke((MethodInvoker)delegate
                    {
                        MessageBox.Show(sf, "Lỗi khởi động hệ thống:\r\n" + ex.Message, "Alpha Books AI Live", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        sf.Hide();
                    });
                }
            }
        }

        private void FinishStartupOpenUi()
        {
            _isBusy = false;
            SplashForm sf = _splash;
            if (sf != null && !sf.IsDisposed)
            {
                try
                {
                    sf.BeginInvoke((MethodInvoker)delegate
                    {
                        sf.Hide();
                        sf.Dispose();
                    });
                }
                catch { }
            }
            _splash = null;
            ServiceHelper.OpenObsIfNeeded();
            ServiceHelper.OpenDashboardApp();
            try
            {
                _tray.ShowBalloonTip(3500, "Alpha Books AI Live đang chạy", "Nhấn đúp vào biểu tượng này để mở Bảng điều khiển, hoặc chuột phải để Tắt gọn.", ToolTipIcon.Info);
            }
            catch { }
        }

        private static bool WaitFor(Func<bool> check, int maxSeconds)
        {
            for (int i = 0; i < maxSeconds * 2; i++)
            {
                if (check()) return true;
                Thread.Sleep(500);
            }
            return false;
        }

        private void ShowStatusPopup()
        {
            ServiceState st = ServiceHelper.ProbeAllServices();
            GpuInfo gpu = ServiceHelper.ProbeGpu();
            string gpuLine = gpu.Available
                ? string.Format(CultureInfo.InvariantCulture, "VRAM đang dùng: {0:0.0} / {1:0.0} GB (trống {2:0.0} GB) | {3}°C", gpu.UsedMb / 1024.0, gpu.TotalMb / 1024.0, gpu.FreeMb / 1024.0, gpu.TempC)
                : "Không đọc được thông tin GPU (nvidia-smi).";
            string body = string.Format(
                "• MediaMTX (RTMP :1935): {0}\r\n• VieNeu-TTS (:8080): {1}\r\n• LiveTalking / MC (:8010): {2}\r\n• Brain Q&A (:8090): {3}\r\n\r\n{4}",
                st.MediaMtx ? "Đang chạy" : "Đã tắt",
                st.Tts ? "Đang chạy" : "Đã tắt",
                st.LiveTalking ? "Đang chạy" : "Đã tắt",
                st.Brain ? "Đang chạy" : "Đã tắt",
                gpuLine
            );
            MessageBox.Show(body, "Trạng thái Alpha Books AI Live", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }

        private void RestartAll()
        {
            if (_isBusy) return;
            _tray.ShowBalloonTip(2000, "Đang khởi động lại", "Đang tắt sạch 4 dịch vụ và bật lại...", ToolTipIcon.Info);
            Task.Run(delegate
            {
                ServiceHelper.RunStopAllScriptHidden();
                Thread.Sleep(800);
                try
                {
                    if (_splash != null && !_splash.IsDisposed) { }
                    BeginStartupOnUi();
                }
                catch { }
            });
        }

        private void BeginStartupOnUi()
        {
            SynchronizationContext.Current.Post(delegate { BeginStartupSequence(); }, null);
        }

        private void ShutdownAndExit()
        {
            DialogResult dr = MessageBox.Show(
                "Tắt toàn bộ 4 dịch vụ AI (MediaMTX, Giọng đọc, MC Lip-Sync, Não Q&A) và thoát ứng dụng?",
                "Xác nhận tắt hệ thống",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Question
            );
            if (dr != DialogResult.Yes) return;

            _tray.Visible = false;
            ServiceHelper.RunStopAllScriptHidden();
            _tray.Dispose();
            ExitThread();
        }
    }

    internal class SplashForm : Form
    {
        private readonly TrayAppContext _owner;
        private readonly Label _lblStep;
        private readonly Label _lblGpu;
        private readonly Panel[] _dots = new Panel[4];
        private readonly Label[] _svcLabels = new Label[4];
        private readonly Panel _barBg;
        private readonly Panel _barFill;
        private bool _dragging;
        private Point _dragStart;

        public SplashForm(TrayAppContext owner)
        {
            _owner = owner;
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(15, 20, 25);
            ForeColor = Color.FromArgb(230, 237, 243);
            Size = new Size(520, 365);
            TopMost = true;
            DoubleBuffered = true;
            Text = "Alpha Books AI Live Studio";

            try
            {
                Icon extracted = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                if (extracted != null) Icon = extracted;
            }
            catch { }

            // Header bar with emerald accent strip
            Panel accent = new Panel();
            accent.BackColor = Color.FromArgb(34, 197, 94);
            accent.Bounds = new Rectangle(0, 0, Width, 4);
            Controls.Add(accent);

            Label badge = new Label();
            badge.Text = "●  LOCAL STUDIO EDITION";
            badge.Font = new Font("Segoe UI", 8.5f, FontStyle.Bold);
            badge.ForeColor = Color.FromArgb(74, 222, 128);
            badge.Bounds = new Rectangle(28, 22, 260, 20);
            Controls.Add(badge);

            Label title = new Label();
            title.Text = "Alpha Books AI Live";
            title.Font = new Font("Segoe UI", 19f, FontStyle.Bold);
            title.ForeColor = Color.White;
            title.Bounds = new Rectangle(26, 44, 380, 38);
            Controls.Add(title);

            Label sub = new Label();
            sub.Text = "Đang chuẩn bị trường quay livestream AI (không cửa sổ đen)";
            sub.Font = new Font("Segoe UI", 9.5f, FontStyle.Regular);
            sub.ForeColor = Color.FromArgb(148, 163, 184);
            sub.Bounds = new Rectangle(28, 84, 460, 22);
            Controls.Add(sub);

            // 4 service rows
            string[] names = new string[]
            {
                "MediaMTX  —  Luồng RTMP nội bộ (:1935)",
                "VieNeu-TTS  —  Giọng đọc tiếng Việt (:8080)",
                "LiveTalking  —  MC Lip-Sync MuseTalk 1.5 (:8010)",
                "Brain Q&A  —  Đạo diễn AI & Bảng điều khiển (:8090)"
            };
            for (int i = 0; i < 4; i++)
            {
                int rowY = 124 + i * 32;
                Panel dot = new Panel();
                dot.Bounds = new Rectangle(30, rowY + 6, 12, 12);
                dot.BackColor = Color.FromArgb(71, 85, 105);
                dot.Paint += delegate(object s, PaintEventArgs e)
                {
                    Panel p = (Panel)s;
                    e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                    using (SolidBrush bg = new SolidBrush(Color.FromArgb(15, 20, 25)))
                    {
                        e.Graphics.FillRectangle(bg, p.ClientRectangle);
                    }
                    using (SolidBrush b = new SolidBrush((Color)(p.Tag ?? Color.FromArgb(71, 85, 105))))
                    {
                        e.Graphics.FillEllipse(b, 0, 0, p.Width - 1, p.Height - 1);
                    }
                };
                dot.Tag = Color.FromArgb(71, 85, 105);
                _dots[i] = dot;
                Controls.Add(dot);

                Label lbl = new Label();
                lbl.Text = names[i];
                lbl.UseMnemonic = false;
                lbl.Font = new Font("Segoe UI", 9.5f, FontStyle.Regular);
                lbl.ForeColor = Color.FromArgb(203, 213, 225);
                lbl.Bounds = new Rectangle(52, rowY + 1, 438, 22);
                _svcLabels[i] = lbl;
                Controls.Add(lbl);
            }

            // Progress bar
            _barBg = new Panel();
            _barBg.BackColor = Color.FromArgb(30, 41, 59);
            _barBg.Bounds = new Rectangle(28, 266, 464, 10);
            Controls.Add(_barBg);

            _barFill = new Panel();
            _barFill.BackColor = Color.FromArgb(34, 197, 94);
            _barFill.Bounds = new Rectangle(0, 0, 48, 10);
            _barBg.Controls.Add(_barFill);

            _lblStep = new Label();
            _lblStep.Text = "Đang khởi tạo...";
            _lblStep.Font = new Font("Segoe UI", 9f, FontStyle.Regular);
            _lblStep.ForeColor = Color.FromArgb(148, 163, 184);
            _lblStep.Bounds = new Rectangle(28, 286, 464, 20);
            Controls.Add(_lblStep);

            // GPU footer strip
            Panel footer = new Panel();
            footer.BackColor = Color.FromArgb(19, 27, 36);
            footer.Bounds = new Rectangle(0, 318, Width, 47);
            Controls.Add(footer);

            _lblGpu = new Label();
            _lblGpu.Text = "GPU: Đang đo VRAM...";
            _lblGpu.UseMnemonic = false;
            _lblGpu.Font = new Font("Segoe UI", 8.5f, FontStyle.Regular);
            _lblGpu.ForeColor = Color.FromArgb(148, 163, 184);
            _lblGpu.Bounds = new Rectangle(28, 14, 355, 22);
            footer.Controls.Add(_lblGpu);

            Button btnHide = new Button();
            btnHide.Text = "Thu gọn";
            btnHide.Font = new Font("Segoe UI", 8.5f, FontStyle.Regular);
            btnHide.ForeColor = Color.FromArgb(203, 213, 225);
            btnHide.BackColor = Color.FromArgb(30, 41, 59);
            btnHide.FlatStyle = FlatStyle.Flat;
            btnHide.FlatAppearance.BorderColor = Color.FromArgb(51, 65, 85);
            btnHide.Bounds = new Rectangle(406, 8, 88, 30);
            btnHide.Cursor = Cursors.Hand;
            btnHide.Click += delegate { Hide(); };
            footer.Controls.Add(btnHide);

            // Outer border paint
            Paint += delegate(object s, PaintEventArgs e)
            {
                using (Pen pen = new Pen(Color.FromArgb(38, 52, 69), 1))
                {
                    e.Graphics.DrawRectangle(pen, 0, 0, Width - 1, Height - 1);
                }
            };

            // Drag support
            MouseDown += delegate(object s, MouseEventArgs e) { if (e.Button == MouseButtons.Left) { _dragging = true; _dragStart = e.Location; } };
            MouseMove += delegate(object s, MouseEventArgs e) { if (_dragging) { Location = new Point(Location.X + e.X - _dragStart.X, Location.Y + e.Y - _dragStart.Y); } };
            MouseUp += delegate { _dragging = false; };
        }

        public void ApplyProbe(ServiceState st, GpuInfo gpu, string message, int percent)
        {
            bool[] flags = new bool[] { st.MediaMtx, st.Tts, st.LiveTalking, st.Brain };
            Color onColor = Color.FromArgb(34, 197, 94);
            Color offColor = Color.FromArgb(71, 85, 105);
            for (int i = 0; i < 4; i++)
            {
                _dots[i].Tag = flags[i] ? onColor : offColor;
                _dots[i].Invalidate();
                _svcLabels[i].ForeColor = flags[i] ? Color.FromArgb(240, 253, 244) : Color.FromArgb(148, 163, 184);
            }

            int clamped = Math.Max(0, Math.Min(100, percent));
            _barFill.Width = (int)Math.Round(_barBg.Width * (clamped / 100.0));
            _lblStep.Text = message;

            if (gpu != null && gpu.Available)
            {
                _lblGpu.Text = string.Format(
                    CultureInfo.InvariantCulture,
                    "GPU VRAM trống: {0:0.0} / {1:0.0} GB  ·  Nhiệt độ: {2}°C",
                    gpu.FreeMb / 1024.0,
                    gpu.TotalMb / 1024.0,
                    gpu.TempC
                );
                _lblGpu.ForeColor = gpu.FreeMb < 9500 ? Color.FromArgb(251, 191, 36) : Color.FromArgb(148, 163, 184);
            }
            else
            {
                _lblGpu.Text = "GPU: Không đọc được thông tin VRAM.";
            }
        }
    }
}
