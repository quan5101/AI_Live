using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Windows.Forms;
using Microsoft.Win32;

namespace HardwareCheckerAILive
{
    internal static class Program
    {
        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        [STAThread]
        private static int Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            if (args != null && args.Length >= 1 && args[0] == "--smoke-test")
            {
                string outPng = args.Length >= 2 ? args[1] : Path.Combine(Path.GetTempPath(), "checker_qa.png");
                try
                {
                    HardwareReport rep = HardwareScanner.Scan(AppDomain.CurrentDomain.BaseDirectory);
                    using (CheckerForm form = new CheckerForm(rep))
                    {
                        form.CreateControl();
                        form.Show();
                        Application.DoEvents();
                        using (Bitmap bmp = new Bitmap(form.Width, form.Height))
                        {
                            form.DrawToBitmap(bmp, new Rectangle(0, 0, form.Width, form.Height));
                            string dir = Path.GetDirectoryName(outPng);
                            if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                            {
                                Directory.CreateDirectory(dir);
                            }
                            bmp.Save(outPng, ImageFormat.Png);
                        }
                        form.Close();
                    }
                    File.WriteAllText(outPng + ".txt", rep.ToPlainText(), new UTF8Encoding(false));
                    return 0;
                }
                catch (Exception ex)
                {
                    File.WriteAllText(outPng + ".err.txt", ex.ToString(), new UTF8Encoding(false));
                    return 1;
                }
            }

            HardwareReport initial = HardwareScanner.Scan(AppDomain.CurrentDomain.BaseDirectory);
            Application.Run(new CheckerForm(initial));
            return 0;
        }
    }

    internal class HardwareReport
    {
        public bool HasNvidia;
        public string GpuName = "";
        public string OtherGpuName = "";
        public int VramTotalMb;
        public int VramFreeMb;
        public string DriverVersion = "";
        public string CpuName = "";
        public int CpuCores;
        public double RamGb;
        public double DiskFreeGb;
        public string DiskDrive = "";

        public bool HasPython;
        public string PythonVersion = "";
        public bool PythonSupported;
        public bool HasGit;
        public bool HasFfmpeg;
        public bool HasObs;

        public string Tier = "cpu_only";
        public string TierBadge = "KHÔNG ĐẠT";
        public string Verdict = "";
        public string ProfileSummary = "";
        public string TorchCudaTag = "cpu";
        public bool CanRunMuseTalk;
        public int BatchSize = 4;
        public int Fps = 20;
        public int MaxClips = 1;
        public List<string> Notes = new List<string>();
        public DateTime ScannedAt = DateTime.Now;

        public string ToPlainText()
        {
            StringBuilder sb = new StringBuilder();
            sb.AppendLine("=== BÁO CÁO KIỂM TRA CẤU HÌNH — ALPHA BOOKS AI LIVE ===");
            sb.AppendLine("Thời gian quét : " + ScannedAt.ToString("yyyy-MM-dd HH:mm:ss"));
            sb.AppendLine("Xếp loại       : " + TierBadge + " (" + Tier.ToUpperInvariant() + ")");
            sb.AppendLine("Kết luận       : " + Verdict);
            sb.AppendLine();
            sb.AppendLine("[Phần cứng]");
            if (HasNvidia)
            {
                sb.AppendLine(string.Format(CultureInfo.InvariantCulture,
                    "- GPU NVIDIA   : {0} | VRAM: {1:0.0} GB (trống {2:0.0} GB) | Driver: {3}",
                    GpuName, VramTotalMb / 1024.0, VramFreeMb / 1024.0, DriverVersion));
            }
            else
            {
                sb.AppendLine("- GPU NVIDIA   : Không phát hiện" + (string.IsNullOrEmpty(OtherGpuName) ? "" : " (hiện có: " + OtherGpuName + ")"));
            }
            sb.AppendLine(string.Format(CultureInfo.InvariantCulture, "- CPU          : {0} ({1} luồng)", CpuName, CpuCores));
            sb.AppendLine(string.Format(CultureInfo.InvariantCulture, "- RAM          : {0:0.0} GB", RamGb));
            sb.AppendLine(string.Format(CultureInfo.InvariantCulture, "- Ổ đĩa trống  : {0:0.0} GB (ổ {1})", DiskFreeGb, DiskDrive));
            sb.AppendLine();
            sb.AppendLine("[Công cụ cần có]");
            sb.AppendLine("- Python 3.10–3.12 : " + (HasPython ? (PythonVersion + (PythonSupported ? " (Đạt)" : " (Lệch phiên bản!)")) : "Chưa cài"));
            sb.AppendLine("- Git              : " + (HasGit ? "Đã có" : "Chưa cài"));
            sb.AppendLine("- FFmpeg           : " + (HasFfmpeg ? "Đã có" : "Chưa cài"));
            sb.AppendLine("- OBS Studio       : " + (HasObs ? "Đã có" : "Chưa cài"));
            sb.AppendLine();
            sb.AppendLine("[Cấu hình AI Live đề xuất]");
            sb.AppendLine("- " + ProfileSummary);
            if (Notes.Count > 0)
            {
                sb.AppendLine();
                sb.AppendLine("[Lưu ý / Việc cần làm]");
                foreach (string n in Notes)
                {
                    sb.AppendLine("- " + n);
                }
            }
            return sb.ToString();
        }
    }

    internal static class HardwareScanner
    {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
        private class MEMORYSTATUSEX
        {
            public uint dwLength;
            public uint dwMemoryLoad;
            public ulong ullTotalPhys;
            public ulong ullAvailPhys;
            public ulong ullTotalPageFile;
            public ulong ullAvailPageFile;
            public ulong ullTotalVirtual;
            public ulong ullAvailVirtual;
            public ulong ullAvailExtendedVirtual;
            public MEMORYSTATUSEX()
            {
                dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
            }
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GlobalMemoryStatusEx([In, Out] MEMORYSTATUSEX lpBuffer);

        public static HardwareReport Scan(string baseDir)
        {
            HardwareReport r = new HardwareReport();
            r.ScannedAt = DateTime.Now;
            r.CpuCores = Environment.ProcessorCount;
            r.CpuName = ReadCpuName();
            r.RamGb = ReadRamGb();

            try
            {
                string root = Path.GetPathRoot(string.IsNullOrEmpty(baseDir) ? "C:\\" : baseDir);
                if (string.IsNullOrEmpty(root)) root = "C:\\";
                DriveInfo di = new DriveInfo(root);
                r.DiskDrive = root.TrimEnd('\\');
                r.DiskFreeGb = Math.Round(di.AvailableFreeSpace / (1024.0 * 1024.0 * 1024.0), 1);
            }
            catch { r.DiskDrive = "?"; }

            ProbeNvidia(r);
            if (!r.HasNvidia)
            {
                r.OtherGpuName = ReadDisplayAdapterFromRegistry();
            }

            ProbePython(r);
            r.HasGit = ExistsInPath("git.exe");
            r.HasFfmpeg = ExistsInPath("ffmpeg.exe");
            r.HasObs = File.Exists(@"C:\Program Files\obs-studio\bin\64bit\obs64.exe")
                || File.Exists(@"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe")
                || ExistsInPath("obs64.exe");

            ScoreReport(r);
            return r;
        }

        private static string ReadCpuName()
        {
            try
            {
                using (RegistryKey key = Registry.LocalMachine.OpenSubKey(@"HARDWARE\DESCRIPTION\System\CentralProcessor\0"))
                {
                    if (key != null)
                    {
                        object val = key.GetValue("ProcessorNameString");
                        if (val != null) return val.ToString().Trim();
                    }
                }
            }
            catch { }
            return "CPU x64";
        }

        private static string ReadDisplayAdapterFromRegistry()
        {
            try
            {
                using (RegistryKey root = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"))
                {
                    if (root == null) return "";
                    foreach (string sub in root.GetSubKeyNames())
                    {
                        if (sub.Length != 4) continue;
                        using (RegistryKey sk = root.OpenSubKey(sub))
                        {
                            if (sk == null) continue;
                            string desc = sk.GetValue("DriverDesc") as string;
                            if (!string.IsNullOrEmpty(desc) && !desc.ToLowerInvariant().Contains("basic display"))
                            {
                                return desc.Trim();
                            }
                        }
                    }
                }
            }
            catch { }
            return "";
        }

        private static double ReadRamGb()
        {
            try
            {
                MEMORYSTATUSEX mem = new MEMORYSTATUSEX();
                if (GlobalMemoryStatusEx(mem))
                {
                    return Math.Round(mem.ullTotalPhys / (1024.0 * 1024.0 * 1024.0), 1);
                }
            }
            catch { }
            return 0;
        }

        private static string RunCmd(string fileName, string args, int timeoutMs)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = fileName;
                psi.Arguments = args;
                psi.UseShellExecute = false;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.CreateNoWindow = true;
                using (Process p = Process.Start(psi))
                {
                    string outTxt = p.StandardOutput.ReadToEnd();
                    string errTxt = p.StandardError.ReadToEnd();
                    if (!p.WaitForExit(timeoutMs))
                    {
                        try { p.Kill(); } catch { }
                        return "";
                    }
                    return string.IsNullOrEmpty(outTxt) ? errTxt : outTxt;
                }
            }
            catch
            {
                return "";
            }
        }

        private static void ProbeNvidia(HardwareReport r)
        {
            string txt = RunCmd("nvidia-smi", "--query-gpu=name,memory.total,memory.free,driver_version --format=csv,noheader,nounits", 4500);
            if (string.IsNullOrEmpty(txt)) return;
            string[] lines = txt.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            if (lines.Length == 0) return;
            string[] parts = lines[0].Split(',');
            if (parts.Length >= 3)
            {
                r.HasNvidia = true;
                r.GpuName = parts[0].Trim();
                double tot = 0, fr = 0;
                double.TryParse(parts[1].Trim(), NumberStyles.Any, CultureInfo.InvariantCulture, out tot);
                double.TryParse(parts[2].Trim(), NumberStyles.Any, CultureInfo.InvariantCulture, out fr);
                r.VramTotalMb = (int)Math.Round(tot);
                r.VramFreeMb = (int)Math.Round(fr);
                r.DriverVersion = parts.Length >= 4 ? parts[3].Trim() : "";
            }
        }

        private static bool ExistsInPath(string exeName)
        {
            string envPath = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string rawDir in envPath.Split(';'))
            {
                string dir = rawDir.Trim().Trim('"');
                if (string.IsNullOrEmpty(dir)) continue;
                try
                {
                    if (File.Exists(Path.Combine(dir, exeName))) return true;
                }
                catch { }
            }
            return false;
        }

        private static void ProbePython(HardwareReport r)
        {
            string[] cmds = new string[] { "python", "py" };
            string[] argsList = new string[] { "--version", "-3 --version" };
            for (int i = 0; i < cmds.Length; i++)
            {
                string outTxt = RunCmd(cmds[i], argsList[i], 3000);
                Match m = Regex.Match(outTxt ?? "", @"Python\s+(\d+)\.(\d+)\.(\d+)");
                if (m.Success)
                {
                    r.HasPython = true;
                    int maj = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
                    int min = int.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture);
                    r.PythonVersion = m.Groups[0].Value.Trim();
                    r.PythonSupported = (maj == 3 && min >= 10 && min <= 12);
                    return;
                }
            }
        }

        private static string PickCudaTag(string gpuName, string driverVersion)
        {
            string low = (gpuName ?? "").ToLowerInvariant();
            if (low.Contains("rtx 50") || low.Contains("blackwell")) return "cu128";
            if (!string.IsNullOrEmpty(driverVersion))
            {
                string majorStr = driverVersion.Split('.')[0];
                int maj = 0;
                if (int.TryParse(majorStr, out maj) && maj >= 570) return "cu128";
            }
            return "cu124";
        }

        // Exact same 4-tier thresholds as scripts/hardware_profile.py
        private static void ScoreReport(HardwareReport r)
        {
            r.TorchCudaTag = r.HasNvidia ? PickCudaTag(r.GpuName, r.DriverVersion) : "cpu";

            if (r.HasNvidia && r.VramTotalMb >= 11500 && r.RamGb >= 22.0)
            {
                r.Tier = "high";
                r.TierBadge = "RẤT PHÙ HỢP";
                r.CanRunMuseTalk = true;
                r.BatchSize = 16;
                r.Fps = 25;
                r.MaxClips = 10;
                r.Verdict = "Chạy mượt tối đa — bật trọn bộ MC nhép miệng 10/10 cử chỉ.";
                r.ProfileSummary = "Mức High (batch_size=16, 25 FPS, 10 clip MC, PyTorch " + r.TorchCudaTag + ")";
            }
            else if (r.HasNvidia && r.VramTotalMb >= 7500 && r.RamGb >= 14.0)
            {
                r.Tier = "mid";
                r.TierBadge = "PHÙ HỢP";
                r.CanRunMuseTalk = true;
                r.BatchSize = 8;
                r.Fps = 25;
                r.MaxClips = 6;
                r.Verdict = "Chạy ổn định tốt — tự hạ xuống 6 clip chủ lực cho mượt.";
                r.ProfileSummary = "Mức Mid (batch_size=8, 25 FPS, 6 clip MC, PyTorch " + r.TorchCudaTag + ")";
            }
            else if (r.HasNvidia && r.VramTotalMb >= 3800)
            {
                r.Tier = "entry";
                r.TierBadge = "CHẠY NHẸ";
                r.CanRunMuseTalk = true;
                r.BatchSize = 4;
                r.Fps = 20;
                r.MaxClips = 3;
                r.Verdict = "Chạy được mức nhẹ (3 clip, 20 FPS) — nên tắt app nặng khi live.";
                r.ProfileSummary = "Mức Entry (batch_size=4, 20 FPS, 3 clip MC, PyTorch " + r.TorchCudaTag + ")";
                if (r.RamGb > 0 && r.RamGb < 15.0)
                {
                    r.Notes.Add("RAM dưới 16 GB: nên đóng trình duyệt nhiều tab/app đồ họa trước khi live.");
                }
            }
            else
            {
                r.Tier = "cpu_only";
                r.TierBadge = "KHÔNG ĐỦ GPU";
                r.CanRunMuseTalk = false;
                r.BatchSize = 4;
                r.Fps = 20;
                r.MaxClips = 1;
                r.Verdict = "Không chạy được MC nhép miệng thời gian thực (cần GPU NVIDIA ≥ 4–6 GB VRAM).";
                r.ProfileSummary = "Chỉ dùng được Brain + Giọng đọc + OBS Overlay (khuyến nghị nâng cấp RTX 3060/4060+).";
                r.Notes.Add("Không thấy card rời NVIDIA ≥ 4 GB VRAM — máy này không gánh nổi MuseTalk real-time.");
            }

            if (r.DiskFreeGb > 0 && r.DiskFreeGb < 15.0)
            {
                r.Notes.Add(string.Format(CultureInfo.InvariantCulture,
                    "Ổ {0} chỉ còn {1:0.0} GB trống — nên dọn trống ít nhất 15 GB để cài thư viện & model AI.", r.DiskDrive, r.DiskFreeGb));
            }
            if (!r.HasPython)
            {
                r.Notes.Add("Chưa cài Python 3.12 (tải từ python.org, nhớ tích 'Add python.exe to PATH').");
            }
            else if (!r.PythonSupported)
            {
                r.Notes.Add("Đang có " + r.PythonVersion + " — khuyến nghị dùng Python 3.10 đến 3.12 để không lỗi thư viện AI.");
            }
            if (!r.HasGit) r.Notes.Add("Chưa cài Git (tải từ git-scm.com).");
            if (!r.HasFfmpeg) r.Notes.Add("Chưa cài FFmpeg (chạy: winget install Gyan.FFmpeg).");
            if (!r.HasObs) r.Notes.Add("Chưa cài OBS Studio (tải từ obsproject.com).");
            if (r.HasNvidia && r.VramFreeMb > 0 && r.VramFreeMb < 5500)
            {
                r.Notes.Add(string.Format(CultureInfo.InvariantCulture,
                    "VRAM trống hiện tại chỉ {0:0.0} GB (có thể Premiere/CapCut/game đang chiếm).", r.VramFreeMb / 1024.0));
            }
        }
    }

    internal class CheckerForm : Form
    {
        private HardwareReport _report;
        private Label _badgeLbl;
        private Label _verdictLbl;
        private Label _gpuVal;
        private Label _ramVal;
        private Label _diskVal;
        private Label _toolsVal;
        private Label _profileVal;
        private TextBox _notesBox;
        private Label _footerLbl;

        private static readonly Color BgDark = Color.FromArgb(18, 21, 31);
        private static readonly Color CardBg = Color.FromArgb(27, 32, 48);
        private static readonly Color BorderCol = Color.FromArgb(46, 54, 78);
        private static readonly Color TextMain = Color.FromArgb(237, 242, 255);
        private static readonly Color TextMuted = Color.FromArgb(154, 165, 196);
        private static readonly Color Mint = Color.FromArgb(110, 231, 183);
        private static readonly Color Sky = Color.FromArgb(125, 211, 252);
        private static readonly Color Amber = Color.FromArgb(252, 211, 77);
        private static readonly Color Rose = Color.FromArgb(253, 164, 175);

        public CheckerForm(HardwareReport report)
        {
            _report = report;
            Text = "Kiểm Tra Cấu Hình Máy — Alpha Books AI Live";
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            BackColor = BgDark;
            ForeColor = TextMain;
            Font = new Font("Segoe UI", 9.5f, FontStyle.Regular);
            ClientSize = new Size(710, 514);

            try
            {
                string icoPath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "launcher", "app.ico");
                if (File.Exists(icoPath)) Icon = new Icon(icoPath);
            }
            catch { }

            BuildUi();
            ApplyReport(report);
        }

        private void BuildUi()
        {
            // Header
            Panel header = new Panel { Left = 18, Top = 16, Width = 674, Height = 82, BackColor = CardBg };
            header.Paint += DrawCardBorder;

            Label title = new Label
            {
                Text = "Kiểm Tra Cấu Hình Máy · AI Livestream",
                Left = 16, Top = 12, Width = 470, Height = 26,
                UseMnemonic = false,
                Font = new Font("Segoe UI", 12.5f, FontStyle.Bold),
                ForeColor = TextMain
            };
            _badgeLbl = new Label
            {
                Text = "...",
                Left = 516, Top = 12, Width = 142, Height = 28,
                UseMnemonic = false,
                TextAlign = ContentAlignment.MiddleCenter,
                Font = new Font("Segoe UI", 9f, FontStyle.Bold),
                BackColor = Color.FromArgb(40, 48, 72),
                ForeColor = Mint
            };
            _verdictLbl = new Label
            {
                Text = "",
                Left = 16, Top = 44, Width = 642, Height = 28,
                UseMnemonic = false,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Regular),
                ForeColor = Sky
            };
            header.Controls.AddRange(new Control[] { title, _badgeLbl, _verdictLbl });
            Controls.Add(header);

            // Spec card
            Panel specCard = new Panel { Left = 18, Top = 110, Width = 674, Height = 212, BackColor = CardBg };
            specCard.Paint += DrawCardBorder;

            _gpuVal = AddSpecRow(specCard, 12, "GPU rời & VRAM");
            _ramVal = AddSpecRow(specCard, 50, "RAM & CPU");
            _diskVal = AddSpecRow(specCard, 88, "Ổ đĩa trống");
            _toolsVal = AddSpecRow(specCard, 126, "Công cụ phụ");
            _profileVal = AddSpecRow(specCard, 164, "Đề xuất cấu hình");
            Controls.Add(specCard);

            // Notes box
            Label notesTitle = new Label
            {
                Text = "LƯU Ý & VIỆC CẦN LÀM",
                Left = 20, Top = 334, Width = 340, Height = 20,
                UseMnemonic = false,
                Font = new Font("Segoe UI", 8.2f, FontStyle.Bold),
                ForeColor = TextMuted
            };
            Controls.Add(notesTitle);

            _notesBox = new TextBox
            {
                Left = 18, Top = 356, Width = 674, Height = 88,
                Multiline = true, ReadOnly = true, TabStop = false, ScrollBars = ScrollBars.Vertical,
                BackColor = CardBg, ForeColor = TextMain, BorderStyle = BorderStyle.FixedSingle,
                Font = new Font("Segoe UI", 9f, FontStyle.Regular)
            };
            Controls.Add(_notesBox);

            // Buttons
            Button btnRescan = MakeButton("Quét lại", 18, 458, 110, Color.FromArgb(37, 45, 68), TextMain);
            btnRescan.Click += delegate
            {
                _report = HardwareScanner.Scan(AppDomain.CurrentDomain.BaseDirectory);
                ApplyReport(_report);
                _footerLbl.Text = "Đã quét lại lúc " + _report.ScannedAt.ToString("HH:mm:ss");
            };

            Button btnCopy = MakeButton("Copy báo cáo", 136, 458, 130, Color.FromArgb(24, 58, 72), Sky);
            btnCopy.Click += delegate
            {
                try
                {
                    Clipboard.SetText(_report.ToPlainText());
                    _footerLbl.Text = "Đã copy báo cáo — dán gửi Zalo / chat được ngay!";
                }
                catch { _footerLbl.Text = "Không copy được, hãy dùng nút Lưu .txt."; }
            };

            Button btnSave = MakeButton("Lưu file .txt", 274, 458, 122, Color.FromArgb(25, 62, 52), Mint);
            btnSave.Click += delegate
            {
                using (SaveFileDialog sfd = new SaveFileDialog())
                {
                    sfd.Filter = "Text file (*.txt)|*.txt";
                    sfd.FileName = "bao_cao_cau_hinh_AI_Live.txt";
                    if (sfd.ShowDialog(this) == DialogResult.OK)
                    {
                        File.WriteAllText(sfd.FileName, _report.ToPlainText(), new UTF8Encoding(true));
                        _footerLbl.Text = "Đã lưu: " + Path.GetFileName(sfd.FileName);
                    }
                }
            };

            Button btnClose = MakeButton("Đóng", 592, 458, 100, Color.FromArgb(42, 48, 66), TextMuted);
            btnClose.Click += delegate { Close(); };

            _footerLbl = new Label
            {
                Text = "Không cần cài đặt · So khớp ngưỡng setup-machine.ps1",
                Left = 18, Top = 493, Width = 674, Height = 16,
                UseMnemonic = false,
                Font = new Font("Segoe UI", 7.8f, FontStyle.Regular),
                ForeColor = TextMuted
            };

            Controls.AddRange(new Control[] { btnRescan, btnCopy, btnSave, btnClose, _footerLbl });
            ActiveControl = btnCopy;
        }

        private Label AddSpecRow(Panel parent, int top, string label)
        {
            Label k = new Label
            {
                Text = label,
                Left = 16, Top = top + 4, Width = 135, Height = 26,
                UseMnemonic = false,
                Font = new Font("Segoe UI", 9f, FontStyle.Bold),
                ForeColor = TextMuted
            };
            Label v = new Label
            {
                Text = "--",
                Left = 156, Top = top + 4, Width = 502, Height = 28,
                UseMnemonic = false,
                Font = new Font("Segoe UI", 9.1f, FontStyle.Regular),
                ForeColor = TextMain
            };
            parent.Controls.Add(k);
            parent.Controls.Add(v);
            if (top < 160)
            {
                Panel line = new Panel { Left = 16, Top = top + 34, Width = 642, Height = 1, BackColor = BorderCol };
                parent.Controls.Add(line);
            }
            return v;
        }

        private Button MakeButton(string text, int left, int top, int width, Color bg, Color fg)
        {
            Button b = new Button
            {
                Text = text, Left = left, Top = top, Width = width, Height = 30,
                FlatStyle = FlatStyle.Flat, BackColor = bg, ForeColor = fg,
                Font = new Font("Segoe UI", 9f, FontStyle.Bold), Cursor = Cursors.Hand
            };
            b.FlatAppearance.BorderColor = BorderCol;
            b.FlatAppearance.BorderSize = 1;
            return b;
        }

        private void DrawCardBorder(object sender, PaintEventArgs e)
        {
            Panel p = sender as Panel;
            if (p == null) return;
            using (Pen pen = new Pen(BorderCol, 1))
            {
                e.Graphics.DrawRectangle(pen, 0, 0, p.Width - 1, p.Height - 1);
            }
        }

        private void ApplyReport(HardwareReport r)
        {
            _badgeLbl.Text = r.TierBadge;
            if (r.Tier == "high" || r.Tier == "mid")
            {
                _badgeLbl.BackColor = Color.FromArgb(20, 62, 50);
                _badgeLbl.ForeColor = Mint;
                _verdictLbl.ForeColor = Mint;
            }
            else if (r.Tier == "entry")
            {
                _badgeLbl.BackColor = Color.FromArgb(66, 54, 22);
                _badgeLbl.ForeColor = Amber;
                _verdictLbl.ForeColor = Amber;
            }
            else
            {
                _badgeLbl.BackColor = Color.FromArgb(68, 28, 38);
                _badgeLbl.ForeColor = Rose;
                _verdictLbl.ForeColor = Rose;
            }

            _verdictLbl.Text = r.Verdict;
            _gpuVal.Text = r.HasNvidia
                ? string.Format(CultureInfo.InvariantCulture, "{0} · {1:0.0} GB (trống {2:0.0} GB) · Drv {3}",
                    r.GpuName, r.VramTotalMb / 1024.0, r.VramFreeMb / 1024.0, r.DriverVersion)
                : ("Không có GPU NVIDIA" + (string.IsNullOrEmpty(r.OtherGpuName) ? "" : " (" + r.OtherGpuName + ")"));
            _gpuVal.ForeColor = r.CanRunMuseTalk ? TextMain : Rose;

            _ramVal.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.0} GB RAM · {1} ({2} luồng)", r.RamGb, r.CpuName, r.CpuCores);
            _diskVal.Text = string.Format(CultureInfo.InvariantCulture, "Trống {0:0.0} GB (ổ {1})", r.DiskFreeGb, r.DiskDrive);
            _diskVal.ForeColor = (r.DiskFreeGb >= 15.0) ? TextMain : Amber;

            string pyTxt = r.HasPython ? (r.PythonSupported ? "Python ✓" : "Python !") : "Python ✗";
            string gitTxt = r.HasGit ? "Git ✓" : "Git ✗";
            string ffTxt = r.HasFfmpeg ? "FFmpeg ✓" : "FFmpeg ✗";
            string obsTxt = r.HasObs ? "OBS ✓" : "OBS ✗";
            _toolsVal.Text = string.Format("{0}   |   {1}   |   {2}   |   {3}", pyTxt, gitTxt, ffTxt, obsTxt);
            _toolsVal.ForeColor = (r.HasPython && r.PythonSupported && r.HasGit && r.HasFfmpeg && r.HasObs) ? Mint : Amber;

            _profileVal.Text = r.ProfileSummary;
            _profileVal.ForeColor = r.CanRunMuseTalk ? Sky : Rose;

            if (r.Notes.Count == 0)
            {
                _notesBox.Text = "Mọi thứ đều sẵn sàng! Có thể tải bộ Shopee Vid AI và bấm đúp CAI_DAT_LAN_DAU.bat để cài đặt ngay.";
                _notesBox.ForeColor = Mint;
            }
            else
            {
                StringBuilder sb = new StringBuilder();
                foreach (string n in r.Notes) sb.AppendLine("• " + n);
                _notesBox.Text = sb.ToString().TrimEnd();
                _notesBox.ForeColor = TextMain;
            }
            _notesBox.SelectionStart = 0;
            _notesBox.SelectionLength = 0;
        }
    }
}
