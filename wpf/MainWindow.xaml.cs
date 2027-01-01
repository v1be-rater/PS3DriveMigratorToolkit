// SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
// PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Win32;

namespace PS3DriveMigratorWpf
{
    public partial class MainWindow : Window, INotifyPropertyChanged
    {
        public event PropertyChangedEventHandler PropertyChanged;
        private void Notify(string n) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(n));

        internal static string DefaultSessionDirectory => Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "PS3DriveMigrator", "sessions");

        private string _here;
        private string _tool;
        private string _audit;
        private string _settingsPath;
        private AppSettings _cfg;

        private ObservableCollection<DiskRow> _allDisks = new();
        private ObservableCollection<DiskRow> _ps3Disks = new();
        private ObservableCollection<HistoryRow> _history = new();
        private bool _scanning;
        private bool _diskInventoryComplete;
        private int _diskRefreshVersion;

        private bool _running;
        private string _runningKind = "";
        private Process _workerProc;
        private ProcessJob _workerJob;
        private readonly object _procLock = new();
        private string _cancelFile;
        private string _cancelKind = "";
        private string _sessionDir;
        private List<string> _logLines = new();
        private readonly Queue<string> _visibleLogLines = new();
        private const int VisibleLogLineLimit = 1200;

        public ICommand HelpCommand => new RelayCommand(() => Help_Click(null, null));
        public ICommand RefreshDisksCommand => new RelayCommand(() => RefreshDisks());
        public ICommand OpenSessionCommand => new RelayCommand(() => OpenSession(null, null));
        public ICommand SaveSettingsCommand => new RelayCommand(() => SaveCfg());

        private class RelayCommand : ICommand
        {
            private readonly Action _a;
            public RelayCommand(Action a) { _a = a; }
            public bool CanExecute(object p) => true;
            public void Execute(object p) => _a?.Invoke();
            public event EventHandler CanExecuteChanged { add { } remove { } }
        }

        public MainWindow()
        {
            InitializeComponent();
            Init();
        }

        // ---------- init / settings ----------
        private void Init()
        {
            _here = AppDomain.CurrentDomain.BaseDirectory;
            // Repo root = folder containing ps3_drive_migrator.py. The exe lives in
            // PS3DriveMigratorWpf\dist, sibling of the Python repo folder
            // PS3DriveMigrator\. Check env override, our own subtree, then walk up.
            string found = null;
            string envRoot = Environment.GetEnvironmentVariable("PS3_MIGRATOR_DIR");
            if (!string.IsNullOrWhiteSpace(envRoot) && File.Exists(Path.Combine(envRoot, "ps3_drive_migrator.py")))
                found = envRoot;
            if (found == null)
            {
                // Release layout: exe sits beside ps3_drive_migrator.py (or one level down under app\).
                var probes = new List<string>();
                var startDir = new DirectoryInfo(_here);
                for (int i = 0; i < 5 && startDir != null; i++)
                {
                    probes.Add(startDir.FullName);
                    probes.Add(Path.Combine(startDir.FullName, "PS3DriveMigrator"));
                    startDir = startDir.Parent;
                }
                foreach (string probe in probes)
                {
                    if (!string.IsNullOrWhiteSpace(probe) && File.Exists(Path.Combine(probe, "ps3_drive_migrator.py")))
                    {
                        found = probe;
                        break;
                    }
                }
            }
            if (found == null) found = FindRepoRoot(_here);
            if (found != null) _here = found;
            _tool = Path.GetFullPath(Path.Combine(_here, "ps3_drive_migrator.py"));
            _audit = Path.GetFullPath(Path.Combine(_here, "preboot_audit.py"));
            _settingsPath = Path.Combine(_here, "gui_settings.json");

            var defaults = DefaultPaths();
            _cfg = LoadSettings(defaults);

            SrcImageBox.Text = _cfg.Src;
            KeyBox.Text = _cfg.Key;
            RegBox.Text = _cfg.Reg;
            BaseBox.Text = _cfg.Base;
            CryptoCombo.SelectedItem = FindItem(CryptoCombo, _cfg.Crypto);
            bool diskMode = string.Equals(_cfg.SourceMode, "disk", StringComparison.OrdinalIgnoreCase);
            SrcDiskRadio.IsChecked = diskMode;
            SrcImageRadio.IsChecked = !diskMode;
            SourceMode_Changed(null, null);

            VerifyCheck.IsChecked = _cfg.Verify;
            AuditCheck.IsChecked = _cfg.Audit;
            ForceCheck.IsChecked = _cfg.Force;
            BackupDecryptCheck.IsChecked = _cfg.BackupDecrypt;
            RefreshVerifyWarning();

            TargetCombo.ItemsSource = _allDisks;
            TargetCombo.DisplayMemberPath = "Label";
            SrcDiskCombo.ItemsSource = _ps3Disks;
            SrcDiskCombo.DisplayMemberPath = "Label";
            BackupCombo.ItemsSource = _allDisks;
            BackupCombo.DisplayMemberPath = "Label";
            HistoryGrid.ItemsSource = _history;
            InitLiveBrowser();

            KeyBox.TextChanged += (_, _) => RefreshKeyStatus();
            RegBox.TextChanged += (_, _) => RefreshRegStatus();
            SrcImageBox.TextChanged += (_, _) => RefreshSourceStatus();
            CryptoCombo.SelectionChanged += (_, _) => RefreshSourceStatus();

            RefreshKeyStatus();
            RefreshRegStatus();
            RefreshSourceStatus();
            RefreshEnvBadge();
            RefreshSessions();
            LogLine($"PS3 Drive Migrator Toolkit v1.4.0 ready. Repo: {_here}");
            LogLine("Tip: the target disk is erased. Keep the old PS3 HDD / a full backup until the console boots cleanly.");

            // Elevate once if needed (deferred so the window paints first).
            Loaded += (_, _) => { WindowState = WindowState.Maximized; };
            if (App.ShotMode)
            {
                RefreshDisks();
            }
            else
            {
                Dispatcher.BeginInvoke(new Action(() =>
                {
                    if (!Helper.IsAdmin()) ElevateSelf();
                    else RefreshDisks();
                }));
            }
        }

        private static string FindRepoRoot(string start)
        {
            var d = new DirectoryInfo(start);
            for (int i = 0; i < 8 && d != null; i++)
            {
                if (File.Exists(Path.Combine(d.FullName, "ps3_drive_migrator.py"))) return d.FullName;
                d = d.Parent;
            }
            return null;
        }

        private object FindItem(ComboBox combo, string content)
        {
            foreach (object o in combo.Items)
                if (o is ComboBoxItem ci && string.Equals(ci.Content?.ToString(), content, StringComparison.OrdinalIgnoreCase))
                    return ci;
            return combo.Items.Count > 0 ? combo.Items[0] : null;
        }

        private string CryptoValue() =>
            (CryptoCombo.SelectedItem as ComboBoxItem)?.Content?.ToString() ?? "auto";

        private (string Src, string Base, string Key, string Reg) DefaultPaths()
        {
            string src = Environment.GetEnvironmentVariable("PS3_SOURCE_IMAGE") ?? "";
            if (string.IsNullOrWhiteSpace(src))
            {
                // Auto-detect only inside this repo (inputs\source.img) — no machine-specific paths.
                string c1 = Path.Combine(_here, "inputs", "source.img");
                if (File.Exists(c1)) src = c1;
            }
            string base_ = Environment.GetEnvironmentVariable("PS3_SESSION_BASE");
            if (string.IsNullOrWhiteSpace(base_)) base_ = DefaultSessionDirectory;
            string key = Environment.GetEnvironmentVariable("PS3_KEY_FILE");
            if (string.IsNullOrWhiteSpace(key)) key = Path.Combine(_here, "inputs", "eid_root_key");
            string reg = Environment.GetEnvironmentVariable("PS3_REGISTRY_FILE");
            if (string.IsNullOrWhiteSpace(reg)) reg = Path.Combine(_here, "inputs", "xRegistry.sys");
            try { Directory.CreateDirectory(base_); } catch { }
            return (src, base_, key, reg);
        }

        private AppSettings LoadSettings((string Src, string Base, string Key, string Reg) defaults)
        {
            var s = new AppSettings
            {
                Src = defaults.Src,
                Base = defaults.Base,
                Key = defaults.Key,
                Reg = defaults.Reg,
            };
            try
            {
                if (File.Exists(_settingsPath))
                {
                    using var doc = JsonDocument.Parse(File.ReadAllText(_settingsPath));
                    var r = doc.RootElement;
                    string GetStr(string n, string fb) =>
                        r.TryGetProperty(n, out var v) && v.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(v.GetString()) ? v.GetString() : fb;
                    bool GetBool(string n, bool fb) =>
                        r.TryGetProperty(n, out var v) && (v.ValueKind == JsonValueKind.True || v.ValueKind == JsonValueKind.False) ? v.GetBoolean() : fb;
                    s.Src = GetStr("src", s.Src);
                    s.Base = GetStr("base", GetStr("base_v", s.Base));
                    s.Key = GetStr("key", s.Key);
                    s.Reg = GetStr("reg", s.Reg);
                    string cr = GetStr("crypto", "auto");
                    s.Crypto = (cr == "nand" || cr == "nor") ? cr : "auto";
                    string sm = GetStr("source_mode", "image");
                    s.SourceMode = sm == "disk" ? "disk" : "image";
                    s.TargetSerial = r.TryGetProperty("target_serial", out var ts) && ts.ValueKind == JsonValueKind.String ? ts.GetString() : "";
                    s.SourceSerial = r.TryGetProperty("source_serial", out var ss) && ss.ValueKind == JsonValueKind.String ? ss.GetString() : "";
                    s.BackupSerial = r.TryGetProperty("backup_serial", out var bs) && bs.ValueKind == JsonValueKind.String ? bs.GetString() : "";
                    s.Verify = GetBool("verify", GetBool("verify_v", true));
                    s.Audit = GetBool("audit", GetBool("audit_v", true));
                    s.Force = GetBool("force", true);
                    s.BackupDecrypt = GetBool("backup_decrypt", false);
                }
            }
            catch { }
            return s;
        }

        private void SaveCfg()
        {
            try
            {
                var target = SelectedTarget();
                var srcDisk = SelectedSrcDisk();
                var bkp = (BackupCombo.SelectedItem as DiskRow);
                var data = new Dictionary<string, object>
                {
                    ["src"] = SrcImageBox.Text.Trim(),
                    ["key"] = KeyBox.Text.Trim(),
                    ["reg"] = RegBox.Text.Trim(),
                    ["base"] = BaseBox.Text.Trim(),
                    ["crypto"] = CryptoValue(),
                    ["source_mode"] = SrcDiskRadio.IsChecked == true ? "disk" : "image",
                    ["target_serial"] = target?.Serial ?? _cfg.TargetSerial,
                    ["source_serial"] = srcDisk?.Serial ?? _cfg.SourceSerial,
                    ["backup_serial"] = bkp?.Serial ?? _cfg.BackupSerial,
                    ["verify"] = VerifyCheck.IsChecked == true,
                    ["audit"] = AuditCheck.IsChecked == true,
                    ["force"] = ForceCheck.IsChecked == true,
                    ["backup_decrypt"] = BackupDecryptCheck.IsChecked == true,
                };
                File.WriteAllText(_settingsPath, JsonSerializer.Serialize(data, new JsonSerializerOptions { WriteIndented = true }));
                _cfg = new AppSettings
                {
                    Src = (string)data["src"], Base = (string)data["base"], Key = (string)data["key"], Reg = (string)data["reg"],
                    Crypto = (string)data["crypto"], SourceMode = (string)data["source_mode"],
                    TargetSerial = (string)data["target_serial"], SourceSerial = (string)data["source_serial"],
                    BackupSerial = (string)data["backup_serial"], Verify = (bool)data["verify"], Audit = (bool)data["audit"],
                    Force = (bool)data["force"], BackupDecrypt = (bool)data["backup_decrypt"],
                };
            }
            catch { }
        }

        // ---------- elevation ----------
        private void ElevateSelf()
        {
            // If we were already relaunched elevated once and still aren't admin
            // (UAC declined / filtered token), don't loop — stay in limited preview.
            if (Environment.GetCommandLineArgs().Any(a => a == "--elevated-attempt"))
            {
                LogLine("Administrator elevation did not grant privileges. Continuing in limited preview; run elevated for real disk work.");
                StatusText.Text = "Not Administrator — limited preview (right-click the exe → Run as administrator)";
                RefreshDisks();
                return;
            }
            try
            {
                string exe = Environment.ProcessPath ?? "";
                if (string.IsNullOrEmpty(exe)) return;
                var psi = new ProcessStartInfo(exe)
                {
                    UseShellExecute = true,
                    Verb = "runas",
                    WorkingDirectory = _here,
                    Arguments = "--elevated-attempt",
                };
                App.ReleaseSingleInstanceForElevation();
                Process.Start(psi);
                Close();
            }
            catch (Exception ex)
            {
                if (!App.RestoreSingleInstanceAfterFailedElevation()) { Close(); return; }
                LogLine($"Could not elevate ({ex.Message}). Continuing un-elevated — disk operations need Administrator.");
                StatusText.Text = "Not Administrator — limited disk preview (run elevated for real work)";
                RefreshDisks();
            }
        }

        private void RefreshEnvBadge()
        {
            bool adm = Helper.IsAdmin();
            EnvBadge.Text = adm ? "● Administrator · environment details below" : "● Limited (not Administrator)";
            string engine = File.Exists(Path.Combine(_here, "cli", "PS3HddTool.Migrate.exe"))
                ? "engine CLI present (hash checked at use)" : "engine CLI not downloaded (verified download on first use)";
            EnvStatus.Text = (adm ? "Admin: OK · " : "NOT ADMIN (required for physical disks) · ")
                + Helper.PythonEnvironmentDescription() + " · " + engine;
        }

        // ---------- status helpers ----------
        private void SetStatus(TextBlock tb, string text, bool? ok)
        {
            tb.Text = text;
            tb.Foreground = ok == true
                ? (System.Windows.Media.Brush)FindResource("OkColor")
                : ok == false
                    ? (System.Windows.Media.Brush)new System.Windows.Media.BrushConverter().ConvertFromString("#C52626")
                    : (System.Windows.Media.Brush)FindResource("TextMuted");
        }

        private (bool Ok, string Desc, string Err, long Bytes) InspectKey(string path)
        {
            if (string.IsNullOrWhiteSpace(path)) return (false, "", "No key file selected.", 0);
            try
            {
                var fi = new FileInfo(path.Trim());
                if (!fi.Exists) return (false, "", "File not found.", 0);
                long n = fi.Length;
                string desc = n switch
                {
                    48 => "48-byte EID root key (ERK) — derives NAND and NOR HDD keys in memory",
                    24 => "24-byte derived NAND ATA key (CBC-192)",
                    32 => "32-byte derived NOR key (XTS-128 data + tweak)",
                    _ => $"{n}-byte key file",
                };
                bool ok = n == 48 || n == 24 || n == 32;
                return (ok, desc, ok ? "" : "Key file must be 48 bytes (ERK), 24 bytes (NAND ATA) or 32 bytes (NOR XTS).", n);
            }
            catch (Exception ex) { return (false, "", ex.Message, 0); }
        }

        private void RefreshKeyStatus()
        {
            var (ok, desc, err, _) = InspectKey(KeyBox.Text);
            if (ok) SetStatus(KeyStatus, $"✓ {desc}", true);
            else if (string.IsNullOrWhiteSpace(KeyBox.Text))
                SetStatus(KeyStatus, "Choose your 48-byte eid_root_key (or 24/32-byte derived HDD key) in inputs/.", null);
            else SetStatus(KeyStatus, $"✗ Key not usable: {err}", false);
        }

        private void RefreshRegStatus()
        {
            string p = RegBox.Text.Trim();
            try
            {
                var fi = new FileInfo(p);
                if (!fi.Exists) { SetStatus(RegStatus, "xRegistry.sys is required for migration (256 KiB from /dev_flash2/etc/).", null); return; }
                if (fi.Length == 262144) SetStatus(RegStatus, "✓ xRegistry.sys (256 KiB) — console state snapshots match", true);
                else SetStatus(RegStatus, $"✗ xRegistry.sys: must be exactly 262,144 bytes (256 KiB), found {fi.Length:N0}", false);
            }
            catch (Exception ex) { SetStatus(RegStatus, $"✗ xRegistry.sys: {ex.Message}", false); }
        }

        private void RefreshSourceStatus()
        {
            if (SrcDiskRadio.IsChecked == true)
            {
                var r = SelectedSrcDisk();
                if (r != null && r.Kind == "ps3" && r.Prepared)
                    SetStatus(SrcStatus, $"✓ Source: PS3 {r.Model} ({r.Crypto}) — UFS2 OK", true);
                else if (r != null)
                    SetStatus(SrcStatus, $"✗ Selected source disk is not a PS3 filesystem for this key" + (!string.IsNullOrEmpty(r.Error) ? $" ({r.Error})" : ""), false);
                else
                    SetStatus(SrcStatus, "Select the physical source PS3 HDD (read-only).", null);
            }
            else
            {
                string p = SrcImageBox.Text.Trim();
                try
                {
                    var fi = new FileInfo(p);
                    if (!fi.Exists) { SetStatus(SrcStatus, "Select a raw encrypted backup image of the old PS3 HDD.", null); }
                    else if (fi.Length > 0 && fi.Length % 512 == 0)
                        SetStatus(SrcStatus, $"✓ Image: {Prog.HumanBytes(fi.Length)} ({fi.Length:N0} bytes, sector-aligned)", true);
                    else
                        SetStatus(SrcStatus, "✗ Source image: not a sector-aligned (512 B) raw disk image", false);
                }
                catch (Exception ex) { SetStatus(SrcStatus, $"✗ Source image: {ex.Message}", false); }
            }
            RefreshTargetWarning();
        }

        private void RefreshVerifyWarning()
        {
            if (VerifyWarnBorder != null)
                VerifyWarnBorder.Visibility = VerifyCheck.IsChecked == true ? Visibility.Collapsed : Visibility.Visible;
        }

        private void RefreshTargetWarning()
        {
            var t = SelectedTarget();
            var blockers = TargetBlockers(t);
            if (blockers.Count > 0)
            {
                TargetWarnBorder.Visibility = Visibility.Visible;
                TargetWarn.Text = "⚠ " + string.Join(" · ", blockers);
            }
            else
            {
                TargetWarnBorder.Visibility = Visibility.Collapsed;
                TargetWarn.Text = "";
            }
            TargetDetail.Text = t != null ? t.Detail : "Select a target disk to see its details.";
            if (t != null) TargetDetail.Text = t.Detail;
        }

        private List<string> TargetBlockers(DiskRow target)
        {
            var outList = new List<string>();
            if (target == null) return new List<string> { "Select a target disk." };
            if (target.IsSystemOrBoot) outList.Add($"Disk {target.Disk} is the Windows system/boot disk — FORMAT BLOCKED.");
            else if (target.Letters != null && target.Letters.Length > 0)
                outList.Add($"Disk {target.Disk} has mounted Windows drive letter(s) [{string.Join(" ", target.Letters)}] — take it offline / remove letters first, then re-scan. Formatting a mounted Windows volume is blocked.");
            else if (target.HasPartitions)
                outList.Add($"Disk {target.Disk} contains Windows partitions ({target.Partitions}) — formatting is blocked until it is offline/unmounted.");
            DiskRow srcDisk = SrcDiskRadio.IsChecked == true ? SelectedSrcDisk() : null;
            if (srcDisk != null && srcDisk.Disk == target.Disk)
                outList.Add($"Source and target are the same disk (Disk {target.Disk}).");
            long? srcBytes = null;
            if (SrcDiskRadio.IsChecked == true && srcDisk != null) srcBytes = srcDisk.Bytes;
            else if (SrcImageRadio.IsChecked == true)
            {
                try { var fi = new FileInfo(SrcImageBox.Text.Trim()); if (fi.Exists) srcBytes = fi.Length; } catch { }
            }
            if (srcBytes != null && target.Bytes > 0 && target.Bytes < srcBytes.Value)
                outList.Add($"Target ({Prog.HumanBytes(target.Bytes)}) is smaller than the source ({Prog.HumanBytes(srcBytes.Value)}).");
            return outList;
        }

        private DiskRow SelectedTarget() => TargetCombo.SelectedItem as DiskRow;
        private DiskRow SelectedSrcDisk() => SrcDiskCombo.SelectedItem as DiskRow;
        private DiskRow SelectedBackup() => BackupCombo.SelectedItem as DiskRow;

        // ---------- disk scan (background) ----------
        private async void RefreshDisks()
        {
            if (_scanning) return;
            _scanning = true;
            _diskInventoryComplete = false;
            int version = ++_diskRefreshVersion;
            StatusText.Text = "Scanning disks...";
            string keyPath = KeyBox.Text.Trim();
            try
            {
                // Populate identity, capacity and write-safety metadata first.
                // PS3 classification opens and decrypts sectors and can take much longer.
                string basicJson = await Task.Run(() => RunPythonCapture(keyPath, basic: true));
                if (version != _diskRefreshVersion) return;
                var basicRows = ParseDisks(basicJson);
                ApplyDisks(basicRows);
                StatusText.Text = $"Disk list loaded ({basicRows.Count} disks). Checking PS3 layouts...";

                string detailedJson = await Task.Run(() => RunPythonCapture(keyPath));
                if (version != _diskRefreshVersion) return;
                var rows = ParseDisks(detailedJson);
                ApplyDisks(rows);
                _diskInventoryComplete = true;
                LogLine($"Disk list refreshed: {rows.Count} disks ({rows.Count(d => d.Kind == "ps3")} PS3).");
                StatusText.Text = $"Disk list refreshed ({rows.Count} disks).";
            }
            catch (Exception ex)
            {
                if (version != _diskRefreshVersion) return;
                TargetDetail.Text = $"Could not list disks: {ex.Message}";
                LogLine($"ERROR listing disks: {ex.Message}");
                StatusText.Text = "Disk scan failed.";
            }
            finally
            {
                if (version == _diskRefreshVersion) _scanning = false;
            }
        }

        private string RunPythonCapture(string keyPath, bool basic = false)
        {
            string py = Helper.PythonExe();
            var psi = new ProcessStartInfo(py)
            {
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                CreateNoWindow = true,
                WorkingDirectory = _here,
            };
            // py launcher needs -3; python.exe/pythonw do not.
            if (Path.GetFileName(py).Equals("py.exe", StringComparison.OrdinalIgnoreCase))
            {
                psi.ArgumentList.Add("-3"); psi.ArgumentList.Add("-u"); psi.ArgumentList.Add("-I");
            }
            else { psi.ArgumentList.Add("-u"); psi.ArgumentList.Add("-I"); }
            psi.Environment.Remove("PYTHONHOME");
            psi.Environment.Remove("PYTHONPATH");
            psi.Environment.Remove("PYTHONSTARTUP");
            psi.ArgumentList.Add(_tool);
            psi.ArgumentList.Add("--disks-json");
            if (basic) psi.ArgumentList.Add("--basic");
            if (!string.IsNullOrWhiteSpace(keyPath)) { psi.ArgumentList.Add("--key"); psi.ArgumentList.Add(keyPath); }
            using var p = Process.Start(psi) ?? throw new InvalidOperationException("Could not start the disk scanner.");
            using var job = new ProcessJob();
            job.Assign(p);
            Task<string> stdout = p.StandardOutput.ReadToEndAsync();
            Task<string> stderr = p.StandardError.ReadToEndAsync();
            if (!p.WaitForExit(120000))
            {
                job.TerminateTree(p);
                // The Job Object kills every descendant; wait for both redirected
                // streams to close so no late reader survives the reported timeout.
                try { Task.WaitAll(new Task[] { stdout, stderr }, 10000); } catch { }
                throw new TimeoutException("Disk scan timed out after 120 seconds; its process tree was terminated.");
            }
            Task.WaitAll(stdout, stderr);
            string output = stdout.Result;
            string error = stderr.Result;
            if (p.ExitCode != 0 && string.IsNullOrWhiteSpace(output))
                throw new Exception(string.IsNullOrWhiteSpace(error) ? $"python exited {p.ExitCode}" : error.Trim());
            return output;
        }

        private List<DiskRow> ParseDisks(string json)
        {
            var rows = new List<DiskRow>();
            if (string.IsNullOrWhiteSpace(json)) return rows;
            try
            {
                using var doc = JsonDocument.Parse(json);
                foreach (var el in doc.RootElement.EnumerateArray())
                {
                    string S(string n) => el.TryGetProperty(n, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : "";
                    long L(string n, long fb = 0) => el.TryGetProperty(n, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetInt64() : fb;
                    bool B(string n) => el.TryGetProperty(n, out var v) && v.ValueKind == JsonValueKind.True;
                    rows.Add(new DiskRow
                    {
                        Disk = (int)L("disk"),
                        Vendor = S("vendor"),
                        Product = S("product"),
                        Serial = S("serial"),
                        Bus = S("bus"),
                        Bytes = L("bytes"),
                        System = B("system"),
                        Boot = B("boot"),
                        Offline = el.TryGetProperty("offline", out var off) && (off.ValueKind == JsonValueKind.True || off.ValueKind == JsonValueKind.False) ? off.GetBoolean() : (bool?)null,
                        Letters = el.TryGetProperty("letters", out var lets) && lets.ValueKind == JsonValueKind.Array
                            ? lets.EnumerateArray().Select(e => e.ValueKind == JsonValueKind.String ? e.GetString() : "").Where(x => !string.IsNullOrEmpty(x)).ToArray()
                            : Array.Empty<string>(),
                        Partitions = S("partitions"),
                        Kind = S("kind"),
                        Model = S("model"),
                        Crypto = S("crypto"),
                        UserdataStart = el.TryGetProperty("userdata_start", out var us) && us.ValueKind == JsonValueKind.Number ? us.GetInt64() : (long?)null,
                        Prepared = B("prepared"),
                        Limited = B("limited"),
                        Error = S("error"),
                    });
                }
            }
            catch (Exception ex) { LogLine($"Disk parse error: {ex.Message}"); }
            return rows;
        }

        private void ApplyDisks(List<DiskRow> rows)
        {
            rows = rows.Where(r => r.Bytes > 0).ToList();
            var prevTarget = SelectedTarget();
            var prevSrc = SelectedSrcDisk();
            var prevBkp = SelectedBackup();

            _allDisks.Clear();
            foreach (var r in rows) _allDisks.Add(r);
            _ps3Disks.Clear();
            foreach (var r in rows.Where(r => r.Kind == "ps3" && r.Prepared)) _ps3Disks.Add(r);

            DiskRow pick(List<DiskRow> list, DiskRow prev, string serial)
            {
                if (prev != null)
                {
                    string prevModel = ((prev.Vendor ?? "") + " " + (prev.Product ?? "")).Trim();
                    var matches = list.Where(r => r.Bytes == prev.Bytes && !r.System
                        && string.Equals((r.Serial ?? "").Trim(), (prev.Serial ?? "").Trim(), StringComparison.OrdinalIgnoreCase)
                        && string.Equals(((r.Vendor ?? "") + " " + (r.Product ?? "")).Trim(), prevModel, StringComparison.OrdinalIgnoreCase)).ToList();
                    if (matches.Count == 1) return matches[0];
                    if (matches.Count > 1) LogLine("Disk selection cleared: identical model/serial/capacity matches are ambiguous.");
                }
                if (!string.IsNullOrWhiteSpace(serial))
                {
                    var matches = list.Where(r => string.Equals((r.Serial ?? "").Trim(), serial.Trim(), StringComparison.OrdinalIgnoreCase) && !r.System).ToList();
                    if (matches.Count == 1) return matches[0];
                }
                return null;
            }

            // Never default to a disk by number, capacity or model. The user must
            // positively select and confirm the current model/serial/capacity.
            var t = pick(rows.ToList(), prevTarget, _cfg.TargetSerial);
            var s = pick(_ps3Disks.ToList(), prevSrc, _cfg.SourceSerial);
            var b = pick(rows.ToList(), prevBkp, _cfg.BackupSerial);

            TargetCombo.SelectedItem = t;
            SrcDiskCombo.SelectedItem = s;
            BackupCombo.SelectedItem = b;

            RefreshSourceStatus();
            RefreshBackupStatus();
            RefreshTargetWarning();
        }

        private void RefreshBackupStatus()
        {
            var r = SelectedBackup();
            BackupDetail.Text = r != null ? r.Detail : "Select the source disk to back up.";
            string outPath = BackupOutBox.Text.Trim();
            if (r != null && !string.IsNullOrWhiteSpace(outPath))
            {
                long done = 0;
                try { var fi = new FileInfo(outPath); if (fi.Exists) done = fi.Length; } catch { }
                long total = r.Bytes;
                long need = Math.Max(0, total - done);
                long? free = FreeBytesFor(outPath);
                var bits = new List<string>();
                if (done > 0 && total > 0) bits.Add($"Resume: {Prog.HumanBytes(done)} / {Prog.HumanBytes(total)} ({100.0 * done / total:0.0}% done)");
                else bits.Add($"Estimated image size: {Prog.HumanBytes(total)}");
                if (free != null)
                {
                    bool ok = need <= free.Value;
                    bits.Add($"Free on output volume: {Prog.HumanBytes(free.Value)}" + (ok ? "" : " — NOT ENOUGH SPACE"));
                    BackupFree.Foreground = ok
                        ? (System.Windows.Media.Brush)FindResource("OkColor")
                        : (System.Windows.Media.Brush)new System.Windows.Media.BrushConverter().ConvertFromString("#C52626");
                }
                else
                {
                    bits.Add("Free space: UNKNOWN — backup will be blocked until the output volume can be checked");
                    BackupFree.Foreground = (System.Windows.Media.Brush)new System.Windows.Media.BrushConverter().ConvertFromString("#C52626");
                }
                BackupFree.Text = string.Join(" · ", bits);
            }
            else BackupFree.Text = "";
        }

        private static long? FreeBytesFor(string path)
        {
            try
            {
                string p = Path.GetFullPath(path);
                var di = new DirectoryInfo(Path.GetDirectoryName(p) ?? p);
                while (di != null && !di.Exists) di = di.Parent;
                if (di != null) return new DriveInfo(di.FullName).AvailableFreeSpace;
            }
            catch { }
            return null;
        }

        // ---------- log / progress ----------
        private void LogLine(string text)
        {
            _logLines.Add(text);
            if (_logLines.Count > 6000) _logLines.RemoveRange(0, 1000);
            _visibleLogLines.Enqueue(text);
            if (_visibleLogLines.Count > VisibleLogLineLimit)
            {
                while (_visibleLogLines.Count > VisibleLogLineLimit - 200) _visibleLogLines.Dequeue();
                LogBox.Text = string.Join("\n", _visibleLogLines) + "\n";
            }
            else LogBox.AppendText(text + "\n");
            LogBox.ScrollToEnd();
        }

        private void SetProgress(double? frac, string label = "", string detail = "")
        {
            int pct = frac == null ? 0 : (int)Math.Round(Math.Max(0, Math.Min(1, frac.Value)) * 100);
            Pbar.Value = pct;
            PctText.Text = $"{pct}%";
            PhaseText.Text = label ?? "";
            DetailText.Text = detail ?? "";
        }

        // ---------- sessions ----------
        private void RefreshSessions()
        {
            _history.Clear();
            try
            {
                string baseDir = BaseBox.Text.Trim();
                if (string.IsNullOrWhiteSpace(baseDir)) baseDir = DefaultSessionDirectory;
                if (!Directory.Exists(baseDir)) return;
                var dirs = Directory.GetDirectories(baseDir);
                var rows = new List<HistoryRow>();
                foreach (string dir in dirs)
                {
                    var di = new DirectoryInfo(dir);
                    string name = di.Name;
                    string kind = "unknown";
                    string status = "unknown";
                    string detail = "";
                    string sj = Path.Combine(dir, "session.json");
                    if (File.Exists(sj))
                    {
                        try
                        {
                            using var doc = JsonDocument.Parse(File.ReadAllText(sj));
                            var r = doc.RootElement;
                            kind = r.TryGetProperty("kind", out var k) && k.ValueKind == JsonValueKind.String ? k.GetString() : kind;
                            status = r.TryGetProperty("status", out var s) && s.ValueKind == JsonValueKind.String ? s.GetString() : status;
                            detail = r.TryGetProperty("summary", out var u) && u.ValueKind == JsonValueKind.String ? u.GetString()
                                : r.TryGetProperty("detail", out var d) && d.ValueKind == JsonValueKind.String ? d.GetString() : "";
                            string started = r.TryGetProperty("started", out var st) && st.ValueKind == JsonValueKind.String ? st.GetString() : "";
                            rows.Add(new HistoryRow
                            {
                                When = started?.Length >= 19 ? started.Substring(0, 19).Replace("T", " ") : name,
                                Kind = kind,
                                Status = (status ?? "?").ToUpperInvariant(),
                                Detail = detail,
                                Path = dir,
                            });
                            continue;
                        }
                        catch { }
                    }
                    // legacy session
                    bool hasMigrate = Directory.Exists(Path.Combine(dir, "migrate"));
                    bool hasPrep = File.Exists(Path.Combine(dir, "prepare.log"));
                    if (hasMigrate) kind = hasPrep ? "all" : "migrate";
                    else if (File.Exists(Path.Combine(dir, "preboot_audit.txt"))) kind = "audit";
                    else if (name.StartsWith("gui-backup")) kind = "backup-raw";
                    rows.Add(new HistoryRow
                    {
                        When = di.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss"),
                        Kind = kind,
                        Status = status.ToUpperInvariant(),
                        Detail = name,
                        Path = dir,
                    });
                }
                foreach (var r in rows.OrderByDescending(x => x.When).Take(200)) _history.Add(r);
            }
            catch { }
        }

        private HistoryRow SelectedHistory() => HistoryGrid.SelectedItem as HistoryRow;

        // ---------- validation / steps ----------
        private string Validate(string kind, out DiskRow target, out DiskRow srcDisk, out string srcImage)
        {
            target = SelectedTarget();
            srcDisk = SrcDiskRadio.IsChecked == true ? SelectedSrcDisk() : null;
            srcImage = SrcImageBox.Text.Trim();
            try { _ = Helper.PythonExe(); }
            catch (Exception ex) { return ex.Message; }
            var (keyOk, _, keyErr, _) = InspectKey(KeyBox.Text);
            bool liveOperation = kind.StartsWith("live-", StringComparison.Ordinal);
            if (liveOperation)
            {
                if (!_liveOpened || _liveSourceArgs == null) return "Open the Live Browser source read-only first.";
                if (_pendingLiveCommand == null) return "No Live Browser operation was prepared.";
                if (kind is not ("live-export" or "live-export-dir") && !_liveEditArmed) return "Arm live edit and type EDIT first.";
            }
            bool needsDiskInventory = kind is "all" or "format" or "migrate" or "audit"
                or "backup-raw" or "backup-decrypt" or "info"
                || (liveOperation && _liveSourceArgs.Contains("--disk"));
            // Offline images, crypto selftests, journal inspection/recovery and PS3
            // registry operations remain available when local disk inventory fails.
            if (needsDiskInventory && !_diskInventoryComplete)
                return "Wait for a successful full disk safety scan before starting this physical-disk operation.";
            if (liveOperation) return null;
            if (kind is "all" or "format" or "migrate" or "backup-decrypt" or "decrypt")
            {
                if (!keyOk) return "Select a valid key file (48 B eid_root_key or 24/32 B derived HDD key): " + keyErr;
            }
            if (kind is "all" or "migrate" or "push-registry")
            {
                string rp = RegBox.Text.Trim();
                try
                {
                    var fi = new FileInfo(rp);
                    if (!fi.Exists) return "Select a valid xRegistry.sys (262,144 bytes): file not found";
                    if (fi.Length != 262144) return $"Select a valid xRegistry.sys (262,144 bytes): found {fi.Length:N0} bytes";
                }
                catch (Exception ex) { return ex.Message; }
            }
            if (kind == "decrypt")
            {
                if (string.IsNullOrWhiteSpace(DecInBox.Text.Trim()) || !File.Exists(DecInBox.Text.Trim()))
                    return "Select a valid raw encrypted image to decrypt.";
                if (string.IsNullOrWhiteSpace(DecOutBox.Text.Trim()))
                    return "Choose a plaintext output image path.";
                if (File.Exists(DecOutBox.Text.Trim()) || Directory.Exists(DecOutBox.Text.Trim()))
                    return "The plaintext output already exists. Choose a new/nonexisting filename; decryption never overwrites an existing file.";
            }
            if (kind == "audit")
            {
                // Auditing is read-only: migration-only source/target, size and
                // format-safety blockers must not prevent an inspection.
                if (target == null) return "Select a target disk.";
            }
            else if (kind is "all" or "format" or "migrate")
            {
                if (target == null) return "Select a target disk.";
                var b = TargetBlockers(target);
                if (b.Count > 0) return string.Join(" ", b);
            }
            if (kind is "all" or "format")
            {
                if (SrcImageRadio.IsChecked == true)
                {
                    try { var fi = new FileInfo(srcImage); if (!fi.Exists) return "Select a valid source image: file not found"; }
                    catch (Exception ex) { return ex.Message; }
                }
                else if (srcDisk == null) return "Select the live source PS3 disk.";
            }
            if (kind == "migrate")
            {
                if (SrcImageRadio.IsChecked == true && !File.Exists(srcImage)) return "Select a valid source image.";
                if (SrcDiskRadio.IsChecked == true && srcDisk == null) return "Select the live source PS3 disk.";
            }
            if (kind is "backup-raw" or "backup-decrypt")
            {
                var bk = SelectedBackup();
                string outP = BackupOutBox.Text.Trim();
                if (bk == null) return "Select the source disk to back up.";
                if (string.IsNullOrWhiteSpace(outP))
                {
                    outP = Path.Combine(string.IsNullOrWhiteSpace(BaseBox.Text.Trim()) ? DefaultSessionDirectory : BaseBox.Text.Trim(),
                        "backup-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".img");
                    BackupOutBox.Text = outP;
                }
                try
                {
                    var fi = new FileInfo(outP);
                    long done = fi.Exists ? fi.Length : 0;
                    long need = Math.Max(0, bk.Bytes - done);
                    long? free = FreeBytesFor(outP);
                    if (free == null)
                        return "Could not determine free space on the backup output volume. Choose a valid local output path.";
                    if (need > free.Value)
                        return $"Not enough free space on the output volume: need {Prog.HumanBytes(need)}, free {Prog.HumanBytes(free.Value)}.";
                }
                catch (Exception ex) { return "Could not validate backup output/free space: " + ex.Message; }
                if (kind == "backup-decrypt" && !keyOk)
                    return "Decrypted backup requires a valid key file.";
            }
            if (kind is "recover" or "status" or "resume-verification")
            {
                if (Helper.ResolveJournalDir(JournalBox.Text) == null)
                    return "Select a valid journal folder (or a migrate session containing 'journal').";
            }
            if (kind == "push-registry")
            {
                if (string.IsNullOrWhiteSpace(Ps3IpBox.Text.Trim())) return "Enter the PS3 IP address (webMAN FTP).";
            }
            return null;
        }

        private bool Confirm(string kind, DiskRow target, string srcDesc)
        {
            string cap = target != null ? Prog.HumanBytes(target.Bytes) : "?";
            string targetLine = target != null
                ? $"Target : Disk {target.Disk} — {target.Vendor} {target.Product}\n          {cap}, bus {target.Bus}, serial {(string.IsNullOrWhiteSpace(target.Serial) ? "?" : target.Serial.Trim())}"
                : "";
            string extra = "";
            if (target != null && target.Kind == "ps3" && target.Prepared)
                extra += "\n⚠ This target already has a PS3 filesystem — Format will ERASE it.";
            if (target != null && target.IsSystemOrBoot)
                extra += "\n⛔ THIS IS THE WINDOWS SYSTEM/BOOT DISK — operation blocked.";
            if (target != null && target.Letters != null && target.Letters.Length > 0)
                extra += $"\n⚠ Mounted in Windows as [{string.Join(" ", target.Letters)}] — blocked until offline/unmounted.";
            if (target != null && !string.IsNullOrWhiteSpace(target.Partitions))
                extra += $"\n⚠ Windows partitions present ({target.Partitions}) — blocked until offline/unmounted.";
            long? srcBytes = null;
            if (SrcDiskRadio.IsChecked == true && SelectedSrcDisk() != null) srcBytes = SelectedSrcDisk().Bytes;
            else if (SrcImageRadio.IsChecked == true)
            {
                try { var fi = new FileInfo(SrcImageBox.Text.Trim()); if (fi.Exists) srcBytes = fi.Length; } catch { }
            }
            if (target != null && srcBytes != null && target.Bytes == srcBytes.Value)
                extra += "\n⚠ Same capacity as the source — make sure this is NOT the original drive itself.";

            bool Ask(string title, string body, MessageBoxImage img = MessageBoxImage.Warning) =>
                MessageBox.Show(body, title, MessageBoxButton.YesNo, img, MessageBoxResult.No,
                                MessageBoxOptions.DefaultDesktopOnly) == MessageBoxResult.Yes;

            if ((kind is "all" or "migrate") && VerifyCheck.IsChecked != true)
            {
                if (!Ask("Confirm UNVERIFIED migration",
                    "Final verification is DISABLED. Finishing the copy will NOT mean the migration is verified.\n\n" +
                    "Keep the destination offline and run full verification before using it, or roll it back. " +
                    "The native engine will still preserve its journal and recovery checks.\n\nContinue without final verification?"))
                    return false;
            }

            switch (kind)
            {
                case "all":
                    return Ask("Confirm: Format + Migrate",
                        $"{targetLine}\nSource : {srcDesc}\nAction : ERASE this disk, PC-format it as a full-capacity PS3 drive, then migrate the source tree into it. Final verification: {(VerifyCheck.IsChecked == true ? "ON" : "OFF — RESULT WILL BE UNVERIFIED")}; pre-boot audit: {(AuditCheck.IsChecked == true ? "ON" : "OFF")}.{extra}\n\nDisk numbers can change after a reconnect — double-check capacity and serial. Continue?");
                case "format":
                    return Ask("Confirm: Format only (ERASE)",
                        $"{targetLine}\nSource : {srcDesc} (VFLASH/CACHE copy source)\nAction : ERASE this disk and write a fresh full-capacity PS3 UFS2 layout. No files are copied.{extra}\n\nDouble-check capacity and serial. Continue?");
                case "migrate":
                    return Ask("Confirm: Migrate only",
                        $"{targetLine}\nSource : {srcDesc}\nAction : Copy the source USERDATA tree into this PS3-prepared disk (journaled, rollback on failure). Final verification: {(VerifyCheck.IsChecked == true ? "ON" : "OFF — RESULT WILL BE UNVERIFIED")}; pre-boot audit: {(AuditCheck.IsChecked == true ? "ON" : "OFF")}.{extra}\n\nContinue?");
                case "audit":
                {
                    string looks = "";
                    if (target != null && target.Bytes > 0 && target.Bytes < 200_000_000_000L)
                        looks = "\n⚠ This looks like the original 80 GB PS3 HDD. A live/dirty original filesystem may report FAIL; review the report before further writes or booting.";
                    return Ask("Confirm: Audit filesystem (read-only)",
                        $"{targetLine}\nAction : READ-ONLY pre-boot audit of Disk {target.Disk} (superblock, every cylinder group, inode tree, link counts). Nothing is written and no formatting or migration will run.{looks}\n\nContinue?",
                        MessageBoxImage.Question);
                }
                case "resume-verification":
                {
                    var j = Helper.ResolveJournalDir(JournalBox.Text);
                    return Ask("Confirm: Resume full verification",
                        $"Journal: {j?.FullName}\n\nThis revalidates the original endpoints and saved source hashes, restarts FULL destination verification from 0%, then commits only if every check passes. No payload is recopied. Keep the destination offline and do not reformat it or edit state.json. A fresh event log and cancellation marker will be used. Continue?");
                }
                case "recover":
                {
                    var j = Helper.ResolveJournalDir(JournalBox.Text);
                    return Ask("Confirm: Recover journal",
                        $"Journal: {j?.FullName}\n\nRecovery restores the destination to its pre-copy state. Keep the destination offline and do not reformat it. Do not interrupt recovery. Continue?");
                }
                case "backup-raw":
                case "backup-decrypt":
                {
                    var b = SelectedBackup();
                    string outP = BackupOutBox.Text.Trim();
                    long done = 0;
                    try { var fi = new FileInfo(outP); if (fi.Exists) done = fi.Length; } catch { }
                    string note = done > 0 ? $"\n\nExisting output: {Prog.HumanBytes(done)} — capture will RESUME from that offset." : "";
                    return Ask("Confirm backup",
                        $"Source : Disk {b.Disk} — {b.Vendor} {b.Product} ({Prog.HumanBytes(b.Bytes)}, serial {(string.IsNullOrWhiteSpace(b.Serial) ? "?" : b.Serial.Trim())})\nOutput : {outP}\nFormat : {(kind == "backup-decrypt" ? "decrypted plaintext" : "raw encrypted")}{note}\n\nContinue?",
                        MessageBoxImage.Question);
                }
                case "decrypt":
                    return Ask("Confirm decryption",
                        $"Input : {DecInBox.Text.Trim()}\nOutput: {DecOutBox.Text.Trim()}\n\nThis writes a full-size plaintext image (no disk is modified). Continue?",
                        MessageBoxImage.Question);
                case "live-export":
                    return Ask("Confirm read-only export", _pendingLiveDescription + "\n\nThe source remains read-only; only the host output file is written. Continue?", MessageBoxImage.Question);
                case "live-export-dir":
                    return Ask("Confirm recursive read-only export", _pendingLiveDescription + "\n\nThe source remains read-only. A complete new host directory, including empty folders and a SHA-256 manifest, is published only after every file exports successfully. Continue?", MessageBoxImage.Question);
                case "live-rename":
                case "live-overwrite":
                case "live-upload":
                case "live-upload-batch":
                case "live-upload-folder":
                case "live-delete":
                case "live-rollback":
                    return Ask("CONFIRM LIVE FILESYSTEM WRITE", _pendingLiveDescription + "\n\n⚠ This can CORRUPT the source filesystem. Verify the source identity above. The backend journals and verifies the write, but a full raw backup is essential. Continue?");
                case "push-registry":
                    return Ask("Confirm: Push xRegistry to PS3",
                        $"PS3 IP : {Ps3IpBox.Text.Trim()}\nFile   : {RegBox.Text.Trim()}\n\nThis uploads xRegistry.sys (and atrac.bin if present) to /dev_flash2 on the console via FTP, then reboots are required. Continue?",
                        MessageBoxImage.Question);
                default:
                    return true;
            }
        }

        private List<(string Name, List<string> Args, string ProgressKind, string CancelFile)> BuildSteps(
            string kind, string sess, DiskRow target, DiskRow srcDisk, string srcImage)
        {
            var steps = new List<(string, List<string>, string, string)>();
            string py = Helper.PythonExe();
            // We'll pass py + args separately by encoding in Args[0] is python; worker builds ProcessStartInfo.
            // Simpler: Args contains full argv including python exe as first element.
            List<string> Cmd(params string[] rest)
            {
                var l = new List<string> { py };
                if (Path.GetFileName(py).Equals("py.exe", StringComparison.OrdinalIgnoreCase)) { l.Add("-3"); }
                l.Add("-u");
                l.Add("-I");
                l.AddRange(rest);
                return l;
            }
            void AddIdentity(List<string> command, DiskRow disk, string prefix)
            {
                if (disk == null) throw new InvalidOperationException("The confirmed physical disk selection is missing. Refresh and reselect it.");
                command.Add("--" + prefix + "-model"); command.Add(((disk.Vendor ?? "") + " " + (disk.Product ?? "")).Trim());
                command.Add("--" + prefix + "-serial"); command.Add((disk.Serial ?? "").Trim());
                command.Add("--" + prefix + "-size"); command.Add(disk.Bytes.ToString());
            }
            string key = KeyBox.Text.Trim();
            string reg = RegBox.Text.Trim();
            string crypto = CryptoValue();
            bool imageMode = SrcImageRadio.IsChecked == true;
            string srcVal = imageMode ? srcImage : srcDisk?.Disk.ToString();
            string migSess = Path.Combine(sess, "migrate");
            string cancelFlag = Path.Combine(migSess, "cancel.flag");
            List<string> AuditCommand()
            {
                var command = Cmd(_audit, "--disk", target.Disk.ToString(), "--out", Path.Combine(sess, "preboot_audit.txt"), "--key", key);
                AddIdentity(command, target, "expect");
                return command;
            }

            if (kind.StartsWith("live-", StringComparison.Ordinal))
            {
                var command = _pendingLiveCommand.ToArray();
                for (int i = 0; i < command.Length; i++)
                {
                    // Substitute only our dedicated generated arguments. A legal
                    // user output path may itself contain the text {SESSION}.
                    bool journalPlaceholder = i > 0 && command[i - 1] == "--journal-dir"
                        && command[i] == "{SESSION}\\live-edit-journal";
                    bool cancelPlaceholder = i > 0 && command[i - 1] == "--cancel-file"
                        && command[i] == "{SESSION}\\live-export-dir.cancel";
                    if (journalPlaceholder || cancelPlaceholder)
                        command[i] = command[i].Replace("{SESSION}", sess);
                }
                if (kind == "live-export-dir")
                    TrackLiveExportStaging(); // Pre-create and retain the original root identity before launch.
                var liveCmd = Cmd(_liveBrowser);
                liveCmd.AddRange(command);
                string liveCancel = kind == "live-export-dir" ? Path.Combine(sess, "live-export-dir.cancel") : null;
                steps.Add((KindTitle(kind), liveCmd, "live", liveCancel));
            }
            else if (kind == "all")
            {
                var c = Cmd(_tool, "prepare-dest", "--dest", target.Disk.ToString(), "--key", key, "--crypto", crypto);
                AddIdentity(c, target, "expect-dest");
                if (imageMode) { c.Add("--source-image"); c.Add(srcVal); }
                else { c.Add("--source"); c.Add(srcVal); AddIdentity(c, srcDisk, "expect-source"); }
                if (ForceCheck.IsChecked == true) c.Add("--force");
                steps.Add(("PC format target SSD", c, "prepare", null));
                var m = Cmd(_tool, "migrate", "--dest", target.Disk.ToString(), "--key", key, "--registry", reg,
                            "--session", migSess, "--yes");
                AddIdentity(m, target, "expect-dest");
                if (imageMode) { m.Add("--source-image"); m.Add(srcVal); }
                else { m.Add("--source"); m.Add(srcVal); AddIdentity(m, srcDisk, "expect-source"); }
                if (VerifyCheck.IsChecked == true) m.Add("--verify");
                steps.Add((VerifyCheck.IsChecked == true ? "Migrate source -> target (with verify)" : "Migrate source -> target (UNVERIFIED copy)", m, null, cancelFlag));
                if (AuditCheck.IsChecked == true)
                    steps.Add(("Pre-boot filesystem audit",
                        AuditCommand(),
                        "audit", null));
            }
            else if (kind == "format")
            {
                var c = Cmd(_tool, "prepare-dest", "--dest", target.Disk.ToString(), "--key", key, "--crypto", crypto);
                AddIdentity(c, target, "expect-dest");
                if (imageMode) { c.Add("--source-image"); c.Add(srcVal); }
                else { c.Add("--source"); c.Add(srcVal); AddIdentity(c, srcDisk, "expect-source"); }
                if (ForceCheck.IsChecked == true) c.Add("--force");
                steps.Add(("PC format target SSD", c, "prepare", null));
            }
            else if (kind == "migrate")
            {
                var m = Cmd(_tool, "migrate", "--dest", target.Disk.ToString(), "--key", key, "--registry", reg,
                            "--session", migSess, "--yes");
                AddIdentity(m, target, "expect-dest");
                if (imageMode) { m.Add("--source-image"); m.Add(srcVal); }
                else { m.Add("--source"); m.Add(srcVal); AddIdentity(m, srcDisk, "expect-source"); }
                if (VerifyCheck.IsChecked == true) m.Add("--verify");
                steps.Add((VerifyCheck.IsChecked == true ? "Migrate source -> target (with verify)" : "Migrate source -> target (UNVERIFIED copy)", m, null, cancelFlag));
                if (AuditCheck.IsChecked == true)
                    steps.Add(("Pre-boot filesystem audit",
                        AuditCommand(),
                        "audit", null));
            }
            else if (kind == "audit")
            {
                steps.Add(("Pre-boot filesystem audit",
                    AuditCommand(),
                    "audit", null));
            }
            else if (kind is "backup-raw" or "backup-decrypt")
            {
                var b = SelectedBackup();
                bool dec = kind == "backup-decrypt";
                var c = Cmd(_tool, "capture", "--disk", b.Disk.ToString(), "--out", BackupOutBox.Text.Trim());
                AddIdentity(c, b, "expect");
                if (dec) { c.Add("--decrypt"); c.Add("--key"); c.Add(key); c.Add("--crypto"); c.Add(crypto); }
                steps.Add(("Backup disk -> image (" + (dec ? "decrypted" : "raw encrypted") + ")",
                    c, dec ? "capture-decrypt" : "capture-raw", null));
            }
            else if (kind == "decrypt")
            {
                var c = Cmd(_tool, "decrypt-image", "--image", DecInBox.Text.Trim(), "--out", DecOutBox.Text.Trim(),
                            "--key", key, "--crypto", crypto);
                steps.Add(("Decrypt existing raw image", c, "decrypt-image", null));
            }
            else if (kind == "resume-verification")
            {
                var j = Helper.ResolveJournalDir(JournalBox.Text);
                string resumeCancel = Path.Combine(sess, "resume-verification.cancel");
                var c = Cmd(_tool, "resume-verification", "--journal", j.FullName,
                    "--event-log", Path.Combine(sess, "resume-verification.ndjson"),
                    "--cancel-file", resumeCancel, "--echo-events");
                steps.Add(("Resume full destination verification", c, null, resumeCancel));
            }
            else if (kind == "recover")
            {
                var j = Helper.ResolveJournalDir(JournalBox.Text);
                steps.Add(("Recover journal", Cmd(_tool, "recover", "--journal", j.FullName), null, null));
            }
            else if (kind == "status")
            {
                var j = Helper.ResolveJournalDir(JournalBox.Text);
                steps.Add(("Journal status", Cmd(_tool, "status", "--journal", j.FullName), null, null));
            }
            else if (kind == "selftest")
            {
                steps.Add(("Crypto selftest", Cmd(_tool, "selftest"), null, null));
            }
            else if (kind == "info")
            {
                steps.Add(("List disks", Cmd(_tool, "info", "--key", key), null, null));
            }
            else if (kind == "push-registry")
            {
                var c = Cmd(_tool, "push-registry", "--ip", Ps3IpBox.Text.Trim(), "--file", reg);
                string atrac = Path.Combine(_here, "inputs", "atrac.bin");
                if (File.Exists(atrac)) { c.Add("--atrac"); c.Add(atrac); }
                steps.Add(("Push xRegistry via FTP", c, null, null));
            }
            return steps;
        }

        // ---------- run ----------
        private void Start(string kind)
        {
            if (_running) return;
            string err = Validate(kind, out var target, out var srcDisk, out string srcImage);
            if (err != null)
            {
                MessageBox.Show(err, "Missing input", MessageBoxButton.OK, MessageBoxImage.Error);
                return;
            }
            string srcDesc = kind.StartsWith("live-", StringComparison.Ordinal) ? _liveSourceDescription
                : kind is "backup-raw" or "backup-decrypt"
                ? DiskLabelOf(SelectedBackup())
                : kind == "decrypt" ? DecInBox.Text.Trim()
                : SrcImageRadio.IsChecked == true ? srcImage
                : srcDisk != null ? DiskLabelOf(srcDisk) : "";
            if (!Confirm(kind, target, srcDesc)) return;

            string sess = CreateSession();
            if (sess == null) return;
            var steps = BuildSteps(kind, sess, target, srcDisk, srcImage);
            if (steps.Count == 0) return;

            var meta = new Dictionary<string, object>
            {
                ["app"] = "PS3 Drive Migrator Toolkit",
                ["version"] = "1.4.0",
                ["started"] = DateTime.Now.ToString("o"),
                ["status"] = "running",
                ["kind"] = kind,
                ["title"] = KindTitle(kind),
                ["target"] = target != null ? target.Label : (kind.StartsWith("backup") ? BackupOutBox.Text.Trim() : kind == "decrypt" ? DecOutBox.Text.Trim() : ""),
                ["source"] = srcDesc,
                ["session"] = sess,
            };
            WriteSessionMeta(sess, meta);
            _sessionDir = sess;

            SetProgress(0, "Starting...", "");
            StatusText.Text = "Starting...";
            LogLine("");
            LogLine(new string('═', 78));
            LogLine($"{KindTitle(kind)}  ·  session: {sess}");
            SaveCfg();
            RefreshSessions();
            _runningKind = kind;
            SetRunning(true);

            _ = Task.Run(() => Worker(steps, sess, kind));
        }

        private string DiskLabelOf(DiskRow r) => r != null ? r.Label : "";
        private static string KindTitle(string kind) => kind switch
        {
            "all" => "Format + Migrate",
            "format" => "Format only",
            "migrate" => "Migrate only",
            "audit" => "Audit FS",
            "live-export" => "Live Browser export",
            "live-export-dir" => "Live Browser recursive folder export",
            "live-rename" => "Live Browser rename",
            "live-overwrite" => "Live Browser overwrite",
            "live-upload" => "Live Browser upload",
            "live-upload-batch" => "Live Browser batch upload",
            "live-upload-folder" => "Live Browser folder import",
            "live-delete" => "Live Browser recursive delete",
            "live-rollback" => "Live Browser rollback",
            "backup-raw" => "Backup (raw)",
            "backup-decrypt" => "Backup (decrypted)",
            "decrypt" => "Decrypt image",
            "recover" => "Recover journal",
            "resume-verification" => "Resume verification",
            "status" => "Journal status",
            "push-registry" => "Push xRegistry",
            "selftest" => "Selftest",
            "info" => "List disks",
            _ => kind,
        };

        private string CreateSession()
        {
            try
            {
                string baseDir = BaseBox.Text.Trim();
                if (string.IsNullOrWhiteSpace(baseDir)) baseDir = DefaultSessionDirectory;
                Directory.CreateDirectory(baseDir);
                string stamp = DateTime.Now.ToString("yyyyMMdd-HHmmss");
                // A fresh GUID makes names collision-proof across processes and users;
                // CreateDirectory then materializes this one unique session atomically.
                string cand = Path.Combine(baseDir, $"gui-{stamp}-{Guid.NewGuid():N}");
                if (Directory.Exists(cand) || File.Exists(cand))
                    throw new IOException("The generated unique session path already exists.");
                Directory.CreateDirectory(cand);
                WriteSessionMeta(cand, new Dictionary<string, object>
                {
                    ["app"] = "PS3 Drive Migrator Toolkit",
                    ["version"] = "1.4.0",
                    ["started"] = DateTime.Now.ToString("o"),
                    ["status"] = "running",
                });
                return cand;
            }
            catch (Exception ex)
            {
                MessageBox.Show($"Could not create session folder:\n{ex.Message}", "Session folder",
                    MessageBoxButton.OK, MessageBoxImage.Error);
                return null;
            }
        }

        private void WriteSessionMeta(string sess, Dictionary<string, object> updates)
        {
            try
            {
                string p = Path.Combine(sess, "session.json");
                var data = new Dictionary<string, object>();
                if (File.Exists(p))
                {
                    try
                    {
                        using var doc = JsonDocument.Parse(File.ReadAllText(p));
                        foreach (var prop in doc.RootElement.EnumerateObject())
                            data[prop.Name] = prop.Value.Clone();
                    }
                    catch { }
                }
                foreach (var kv in updates) data[kv.Key] = kv.Value;
                string tmp = p + ".tmp";
                File.WriteAllText(tmp, JsonSerializer.Serialize(data, new JsonSerializerOptions { WriteIndented = true }));
                File.Move(tmp, p, true);
            }
            catch { }
        }

        private void SetRunning(bool running)
        {
            _running = running;
            if (!running) _runningKind = "";
            foreach (Button b in new[] { BtnAll, BtnFormat, BtnMigrate, BtnAudit, BtnRecover, BtnBkpRaw, BtnBkpDec, BtnDecrypt, BtnJStatus, BtnJResume, BtnJRecover, BtnSelftest, BtnInfo, BtnPush })
            {
                if (b != null) b.IsEnabled = !running;
            }
            BtnCancel.IsEnabled = running;
            BtnCancel.Content = "Cancel";
            LiveTabContent.IsEnabled = !running && !_liveBusy;
            LiveEditPanel.IsEnabled = !running && _liveEditArmed;
            if (running) SetProgress(0, "Starting...", "");
            else
            {
                _cancelFile = null;
                _cancelKind = "";
            }
        }

        private void Cancel_Click(object sender, RoutedEventArgs e)
        {
            if (!_running) return;
            if (_runningKind is "live-rename" or "live-overwrite" or "live-upload" or "live-upload-batch" or "live-upload-folder" or "live-delete" or "live-rollback")
            {
                MessageBox.Show("A short live filesystem write is active. Let it finish and verify; do not disconnect the disk or terminate the backend mid-write. Cancel is disabled for this operation to reduce corruption risk.",
                    "Live edit in progress", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            lock (_procLock)
            {
                if (_cancelKind == "graceful")
                {
                    _cancelKind = "terminate";
                    BtnCancel.Content = "Stop now";
                    LogLine("Stop requested: terminating the entire worker process tree and waiting for it to exit.");
                    try
                    {
                        if (_workerJob != null) _workerJob.TerminateTree(_workerProc);
                        else if (_workerProc != null && !_workerProc.HasExited) { _workerProc.Kill(true); _workerProc.WaitForExit(); }
                    }
                    catch (Exception ex) { LogLine("Process-tree termination: " + ex.Message); }
                    return;
                }
                _cancelKind = "graceful";
                BtnCancel.Content = "Stop now";
                if (!string.IsNullOrEmpty(_cancelFile))
                {
                    try
                    {
                        Directory.CreateDirectory(Path.GetDirectoryName(_cancelFile));
                        File.WriteAllText(_cancelFile, "cancel\n");
                        LogLine($"Graceful cancellation requested at safe checkpoint ({_cancelFile}).");
                        StatusText.Text = "Cancellation requested — waiting for the engine to roll back...";
                        return;
                    }
                    catch (Exception ex) { LogLine($"Could not write cancel flag: {ex.Message}"); }
                }
                LogLine("Requesting graceful stop (terminate)...");
                StatusText.Text = "Cancellation requested...";
                try
                {
                    if (_workerProc != null && !_workerProc.HasExited)
                    {
                        // Migration uses its cancel-file checkpoint. Other operations
                        // have no graceful protocol, so stop the complete process tree.
                        if (_workerJob != null) _workerJob.TerminateTree(_workerProc);
                        else { _workerProc.Kill(true); _workerProc.WaitForExit(); }
                    }
                }
                catch { }
            }
        }

        private void Worker(List<(string Name, List<string> Args, string ProgressKind, string CancelFile)> steps,
                            string sess, string kind)
        {
            string logpath = Path.Combine(sess, "run.log");
            bool ok = true;
            bool auditFailed = false;
            int finalRc = 0;
            string failedStep = "";
            using (var lf = new StreamWriter(logpath, false, Encoding.UTF8))
            {
                void W(string s)
                {
                    lf.WriteLine(s);
                    lf.Flush();
                    Dispatcher.Invoke(() => LogLine(s));
                }
                try
                {
                    W($"PS3 Drive Migrator Toolkit v1.4.0 — {KindTitle(kind)}");
                    W("Session: " + sess);
                    W("Started: " + DateTime.Now.ToString("o"));
                    for (int idx = 0; idx < steps.Count; idx++)
                    {
                        var (name, args, pkind, cancelFile) = steps[idx];
                        if (cancelFile != null)
                        {
                            try { if (File.Exists(cancelFile)) File.Delete(cancelFile); } catch { }
                            lock (_procLock) _cancelFile = cancelFile;
                        }
                        if (_cancelKind == "graceful")
                        {
                            ok = false; finalRc = 130; failedStep = name; break;
                        }
                        W("");
                        W(new string('═', 78));
                        W($"STEP {idx + 1}/{steps.Count}: {name}");
                        W("$ " + string.Join(" ", args.Select(Helper.QuoteArg)));
                        int stepNo = idx + 1;
                        Dispatcher.Invoke(() => StatusText.Text = $"Step {stepNo}/{steps.Count}: {name}");

                        MigrateStepTracker engine = null;
                        TransferTextProgress transfer = null;
                        PrepareTextProgress prep = null;
                        AuditTextProgress auditP = null;
                        LiveOperationProgress liveP = null;
                        if (pkind == null)
                        {
                            bool expectVerify = args.Contains("--verify");
                            engine = new MigrateStepTracker(expectVerify);
                            var snap = engine.Snapshot();
                            Dispatcher.Invoke(() => SetProgress(snap.Fraction, snap.Label, snap.Detail));
                        }
                        else if (pkind == "prepare") { prep = new PrepareTextProgress(); }
                        else if (pkind == "audit") { auditP = new AuditTextProgress(); }
                        else if (pkind == "live") { liveP = new LiveOperationProgress(this); }
                        else { transfer = new TransferTextProgress(pkind); }

                        var psi = new ProcessStartInfo(args[0])
                        {
                            UseShellExecute = false,
                            RedirectStandardOutput = true,
                            RedirectStandardError = true,
                            CreateNoWindow = true,
                            WorkingDirectory = _here,
                        };
                        for (int i = 1; i < args.Count; i++) psi.ArgumentList.Add(args[i]);
                        psi.Environment["PYTHONUNBUFFERED"] = "1";
                        psi.Environment.Remove("PYTHONHOME");
                        psi.Environment.Remove("PYTHONPATH");
                        psi.Environment.Remove("PYTHONSTARTUP");

                        Process p;
                        using (p = new Process())
                        using (var job = new ProcessJob())
                        {
                            p.StartInfo = psi;
                            p.Start();
                            job.Assign(p);
                            lock (_procLock) { _workerProc = p; _workerJob = job; }
                            // Merge stderr into stdout by reading both; order is approximate but complete.
                            var tOut = Task.Run(() =>
                            {
                                string line;
                                while ((line = p.StandardOutput.ReadLine()) != null)
                                {
                                    string captured = line;
                                    void Handle()
                                    {
                                        W(captured);
                                        string s = captured.Trim();
                                        if (engine != null && s.StartsWith("{"))
                                        {
                                            try
                                            {
                                                using var doc = JsonDocument.Parse(s);
                                                engine.OnEvent(doc.RootElement);
                                                var snap = engine.Snapshot();
                                                SetProgress(snap.Fraction, snap.Label, snap.Detail);
                                            }
                                            catch { }
                                        }
                                        else if (transfer != null) { transfer.Feed(captured); var sn = transfer.Snapshot(); SetProgress(sn.Fraction, sn.Label, sn.Detail); }
                                        else if (prep != null) { prep.Feed(captured); var sn = prep.Snapshot(); SetProgress(sn.Fraction, sn.Label, sn.Detail); }
                                        else if (auditP != null) { auditP.Feed(captured); var sn = auditP.Snapshot(); SetProgress(sn.Fraction, sn.Label, sn.Detail); }
                                        else if (liveP != null) { liveP.Feed(captured); }
                                        if (kind.StartsWith("live-", StringComparison.Ordinal)) CaptureLiveResult(captured.Trim(), kind);
                                    }
                                    Dispatcher.Invoke(Handle);
                                }
                            });
                            var tErr = Task.Run(() =>
                            {
                                string line;
                                while ((line = p.StandardError.ReadLine()) != null)
                                {
                                    string captured = line;
                                    Dispatcher.Invoke(() => W(captured));
                                }
                            });
                            try
                            {
                                p.WaitForExit();
                                // Both readers must finish after tree termination before
                                // the worker is allowed to report a final UI state.
                                Task.WaitAll(tOut, tErr);
                                finalRc = p.ExitCode;
                            }
                            finally
                            {
                                try { if (!p.HasExited) job.TerminateTree(p); } catch { }
                                lock (_procLock) { _workerProc = null; _workerJob = null; }
                            }
                        }
                        W($"[exit code {finalRc}]");
                        bool auditReportExists = pkind != "audit" || File.Exists(Path.Combine(sess, "preboot_audit.txt"));
                        if (pkind == "audit" && finalRc == 1 && auditReportExists)
                        {
                            auditFailed = true;
                            W("AUDIT REPORTED FAIL (exit 1) — a report was produced; the filesystem has problems. See preboot_audit.txt.");
                            W("If you audited the original 80 GB source HDD this is EXPECTED (dirty superblock counters / orphans). Audit the NEW migrated SSD instead.");
                            Dispatcher.Invoke(() => StatusText.Text = "Pre-boot audit: FAIL (see log) — continuing");
                            finalRc = 0;
                            Dispatcher.Invoke(() => SetProgress(1.0, "Audit complete: FAIL (see log)", ""));
                            continue;
                        }
                        if (pkind == "audit" && !auditReportExists)
                        {
                            W("AUDIT EXECUTION FAILED: no preboot_audit.txt report was produced. This is not a completed filesystem FAIL audit.");
                            if (finalRc == 0 || finalRc == 1) finalRc = 2;
                        }
                        if (finalRc != 0)
                        {
                            ok = false;
                            failedStep = name;
                            if (finalRc == 4 || finalRc == 130 || finalRc == 131)
                            {
                                string jdir = kind == "resume-verification"
                                    ? args[args.IndexOf("--journal") + 1]
                                    : Path.Combine(sess, "migrate", "journal");
                                W("");
                                W("RECOVERY NOTE: keep the destination offline and do not reformat it or edit state.json.");
                                W($"  Journal: {jdir}");
                                W($"  Status : python ps3_drive_migrator.py status --journal \"{jdir}\"");
                                if (finalRc == 131)
                                    W($"  Resume : python ps3_drive_migrator.py resume-verification --journal \"{jdir}\" --event-log NEW_LOG --cancel-file NEW_UNUSED_MARKER");
                                W($"  Recover: python ps3_drive_migrator.py recover --journal \"{jdir}\"");
                                Dispatcher.Invoke(() => JournalBox.Text = jdir);
                            }
                            break;
                        }
                        Dispatcher.Invoke(() => SetProgress(1.0, "Step complete", ""));
                    }
                    if (ok && !auditFailed)
                    {
                        W("");
                        W("ALL STEPS COMPLETED SUCCESSFULLY");
                    }
                }
                catch (Exception ex)
                {
                    ok = false;
                    if (finalRc == 0) finalRc = 1;
                    failedStep = string.IsNullOrEmpty(failedStep) ? "worker" : failedStep;
                    try { W("ERROR: " + ex); } catch { }
                }
            }
            CleanupLiveExportStaging();
            bool verificationPaused = finalRc == 131;
            bool cancelled = !verificationPaused && (_cancelKind.Length > 0 || finalRc == 130);
            WriteSessionMeta(sess, new Dictionary<string, object>
            {
                ["status"] = auditFailed ? "audit-failed" : ok ? "ok" : verificationPaused ? "verification-paused" : (cancelled ? "cancelled" : "failed"),
                ["finished"] = DateTime.Now.ToString("o"),
                ["exit_code"] = finalRc,
                ["summary"] = auditFailed ? "completed with AUDIT FAIL (see preboot_audit.txt)" : ok ? "completed"
                    : verificationPaused ? "verification paused — incomplete; resume or roll back" : $"failed in {failedStep} (exit {finalRc})",
            });
            Dispatcher.Invoke(() =>
            {
                SetRunning(false);
                RefreshSessions();
                Finish(ok && !auditFailed, finalRc, sess, failedStep, cancelled, KindTitle(kind), auditFailed);
                LiveOperationFinished(kind, ok && !auditFailed);
            });
        }

        private void Finish(bool ok, int rc, string sess, string failedStep, bool cancelled, string title, bool auditFailed = false)
        {
            if (rc == 131)
            {
                StatusText.Text = "Verification paused — migration INCOMPLETE";
                SetProgress(null, "Verification paused — incomplete", "Resume full verification or explicitly recover the destination");
                LogLine("");
                LogLine($"VERIFICATION PAUSED (exit 131). This is not successful completion. Session: {sess}");
                MessageBox.Show("Verification is PAUSED and the migration is INCOMPLETE (exit 131).\n\n" +
                    "Keep the destination offline, retain the journal, and do not edit state.json. " +
                    "Use Tools & Sessions → Resume verification to restart full destination checks with fresh logs, " +
                    "or Recover journal to roll back explicitly. Do not start another copy.\n\n" +
                    $"The original journal has been loaded into Tools & Sessions.\nSession:\n{sess}",
                    title, MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            else if (auditFailed)
            {
                StatusText.Text = "Completed — but pre-boot audit reported FAIL (see log)";
                SetProgress(1.0, "Audit complete: FAIL", "See preboot_audit.txt in the session folder");
                LogLine("");
                LogLine($"AUDIT FAIL REPORTED. Session: {sess}");
                MessageBox.Show("The pre-boot audit ran correctly but REPORTED FAIL (exit 1).\n\n" +
                    "This is a filesystem report, not a crash.\n" +
                    "• Audited the NEW migrated SSD? Do NOT boot it yet — inspect preboot_audit.txt.\n" +
                    "• Audited the original 80 GB source HDD? FAIL is expected (dirty superblock, stale counters, orphans). Audit the migrated SSD instead.\n\n" +
                    $"Session:\n{sess}\n\nSee preboot_audit.txt for details.",
                    title, MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            else if (ok)
            {
                StatusText.Text = "Done — all steps succeeded";
                SetProgress(1.0, "Complete", "");
                LogLine("");
                LogLine($"DONE. Session: {sess}");
                MessageBox.Show($"All steps completed successfully.\n\nSession:\n{sess}\n\nSee the session folder for logs and results.",
                    title, MessageBoxButton.OK, MessageBoxImage.Information);
            }
            else
            {
                string what = cancelled || rc == 130 || rc == 131 ? "Cancelled" : "Failed";
                StatusText.Text = $"{what} (exit {rc})";
                SetProgress(null, $"{what}: {failedStep} (exit {rc})", "");
                LogLine("");
                LogLine($"{what.ToUpperInvariant()} during: {failedStep} (exit {rc}). Session: {sess}");
                MessageBox.Show($"{what} (exit {rc}).\n\nStep: {failedStep}\nSession:\n{sess}\n\nCheck the log window / run.log for details.",
                    title, MessageBoxButton.OK, MessageBoxImage.Error);
            }
        }

        // ---------- event handlers ----------
        private void SourceMode_Changed(object sender, RoutedEventArgs e)
        {
            if (SrcImageGrid == null) return;
            bool disk = SrcDiskRadio.IsChecked == true;
            SrcImageGrid.Visibility = disk ? Visibility.Collapsed : Visibility.Visible;
            SrcDiskGrid.Visibility = disk ? Visibility.Visible : Visibility.Collapsed;
            RefreshSourceStatus();
        }
        private void SrcDisk_Changed(object sender, SelectionChangedEventArgs e) => RefreshSourceStatus();
        private void Target_Changed(object sender, SelectionChangedEventArgs e) => RefreshTargetWarning();
        private void VerifyCheck_Changed(object sender, RoutedEventArgs e) => RefreshVerifyWarning();
        private void Backup_Changed(object sender, EventArgs e) => RefreshBackupStatus();
        private void Backup_Changed(object sender, TextChangedEventArgs e) => RefreshBackupStatus();
        private void Refresh_Click(object sender, RoutedEventArgs e) => RefreshDisks();

        private void RunAll_Click(object s, RoutedEventArgs e) => Start("all");
        private void RunFormat_Click(object s, RoutedEventArgs e) => Start("format");
        private void RunMigrate_Click(object s, RoutedEventArgs e) => Start("migrate");
        private void RunAudit_Click(object s, RoutedEventArgs e) => Start("audit");
        private void RunRecover_Click(object s, RoutedEventArgs e) => Start("recover");
        private void BackupRaw_Click(object s, RoutedEventArgs e) => Start(BackupDecryptCheck.IsChecked == true ? "backup-decrypt" : "backup-raw");
        private void BackupDec_Click(object s, RoutedEventArgs e) => Start("backup-decrypt");
        private void Decrypt_Click(object s, RoutedEventArgs e) => Start("decrypt");
        private void JStatus_Click(object s, RoutedEventArgs e) => Start("status");
        private void JResume_Click(object s, RoutedEventArgs e) => Start("resume-verification");
        private void JRecover_Click(object s, RoutedEventArgs e) => Start("recover");
        private void Selftest_Click(object s, RoutedEventArgs e) => Start("selftest");
        private void Info_Click(object s, RoutedEventArgs e) => Start("info");
        private void Push_Click(object s, RoutedEventArgs e) => Start("push-registry");

        private void RegistryHelp_Click(object s, RoutedEventArgs e)
        {
            MessageBox.Show(
                "Push xRegistry is a NOR/Slim recovery helper, not a package or game installer.\n\n" +
                "With webMAN MOD FTP running on the PS3, enter the console's IP address. The tool uploads the xRegistry.sys selected on the Migrate tab to /dev_flash2/etc/xRegistry.sys and /dev_flash2/etc/backup/xRegistry.sys. If inputs/atrac.bin exists, it uploads that activation file too. It then reads the main registry back and verifies that it matches.\n\n" +
                "Use only registry files backed up from the same console. This restores console settings and account-related registry data after preparing a replacement drive on NOR/Slim systems. Reboot the PS3 afterward, then power it off before connecting the drive to the PC.\n\n" +
                "NAND consoles keep xRegistry in NAND flash, so this step is normally unnecessary. This operation writes to the PS3 over FTP; it does not write to PC disks.",
                "Push xRegistry — what it does", MessageBoxButton.OK, MessageBoxImage.Information);
        }

        private void BrowseSrc_Click(object s, RoutedEventArgs e)
        {
            var d = new OpenFileDialog { Title = "Select source disk image", Filter = "Disk images (*.img;*.bin;*.dd;*.raw)|*.img;*.bin;*.dd;*.raw|All files (*.*)|*.*" };
            if (string.IsNullOrWhiteSpace(SrcImageBox.Text) == false) d.InitialDirectory = Path.GetDirectoryName(SrcImageBox.Text.Trim()) ?? "";
            if (d.ShowDialog() == true) { SrcImageBox.Text = d.FileName; RefreshSourceStatus(); }
        }
        private void BrowseKey_Click(object s, RoutedEventArgs e)
        {
            var d = new OpenFileDialog { Title = "Select eid_root_key / derived HDD key", Filter = "Key / binary files (*.*)|*.*" };
            if (d.ShowDialog() == true) { KeyBox.Text = d.FileName; RefreshKeyStatus(); RefreshDisks(); }
        }
        private void BrowseReg_Click(object s, RoutedEventArgs e)
        {
            var d = new OpenFileDialog { Title = "Select xRegistry.sys", Filter = "xRegistry (*.sys)|*.sys|All files (*.*)|*.*" };
            if (d.ShowDialog() == true) { RegBox.Text = d.FileName; RefreshRegStatus(); }
        }
        private void BrowseBase_Click(object s, RoutedEventArgs e)
        {
            var d = new OpenFolderDialogX();
            if (d.ShowDialog() == true) { BaseBox.Text = d.SelectedPath; RefreshSessions(); }
        }
        private void BrowseBackupOut_Click(object s, RoutedEventArgs e)
        {
            string initial = BackupOutBox.Text.Trim();
            string dir = string.IsNullOrWhiteSpace(initial) ? BaseBox.Text.Trim() : Path.GetDirectoryName(initial) ?? BaseBox.Text.Trim();
            if (string.IsNullOrWhiteSpace(dir)) dir = DefaultSessionDirectory;
            if (string.IsNullOrWhiteSpace(initial))
                initial = Path.Combine(dir, "backup-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".img");
            var d = new SaveFileDialog { Title = "Save disk image as", Filter = "Disk images (*.img;*.bin)|*.img;*.bin|All files (*.*)|*.*", InitialDirectory = dir, FileName = Path.GetFileName(initial) };
            if (d.ShowDialog() == true) BackupOutBox.Text = d.FileName;
        }
        private void BrowseDecIn_Click(object s, RoutedEventArgs e)
        {
            var d = new OpenFileDialog { Title = "Select raw encrypted image", Filter = "Disk images (*.img;*.bin;*.dd;*.raw)|*.img;*.bin;*.dd;*.raw|All files (*.*)|*.*" };
            if (d.ShowDialog() == true) DecInBox.Text = d.FileName;
        }
        private void BrowseDecOut_Click(object s, RoutedEventArgs e)
        {
            var d = new SaveFileDialog
            {
                Title = "Save decrypted image as a NEW file (no overwrite)",
                Filter = "Disk images (*.img;*.bin)|*.img;*.bin|All files (*.*)|*.*",
                DefaultExt = ".img",
                OverwritePrompt = false,
            };
            if (d.ShowDialog() != true) return;
            if (File.Exists(d.FileName) || Directory.Exists(d.FileName))
            {
                MessageBox.Show("Choose a new/nonexisting filename. Decryption never overwrites an existing output file.",
                    "Decrypt image", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            DecOutBox.Text = d.FileName;
        }
        private void BrowseJournal_Click(object s, RoutedEventArgs e)
        {
            var d = new OpenFolderDialogX();
            string b = BaseBox.Text.Trim();
            if (!string.IsNullOrWhiteSpace(b) && Directory.Exists(b)) d.InitialDirectory = b;
            if (d.ShowDialog() == true) JournalBox.Text = d.SelectedPath;
        }

        private void CopyLog_Click(object s, RoutedEventArgs e)
        {
            try { Clipboard.SetText(string.Join("\n", _logLines)); StatusText.Text = "Log copied to clipboard"; } catch { }
        }
        private void SaveLog_Click(object s, RoutedEventArgs e)
        {
            var d = new SaveFileDialog { Title = "Save log", Filter = "Text files (*.txt)|*.txt|All files (*.*)|*.*", FileName = "ps3-migrator-log.txt" };
            if (d.ShowDialog() == true)
            {
                try { File.WriteAllText(d.FileName, string.Join("\n", _logLines) + "\n"); StatusText.Text = "Log saved"; }
                catch (Exception ex) { MessageBox.Show(ex.Message, "Save log"); }
            }
        }
        private void OpenSession_Click(object s, RoutedEventArgs e) => OpenSession(null, null);
        private void ClearLog_Click(object s, RoutedEventArgs e) { _logLines.Clear(); _visibleLogLines.Clear(); LogBox.Clear(); }

        public void OpenSession(object sender, RoutedEventArgs e)
        {
            string p = _sessionDir;
            if (!string.IsNullOrEmpty(p) && Directory.Exists(p))
            {
                try { Process.Start(new ProcessStartInfo("explorer.exe", Helper.QuoteArg(p)) { UseShellExecute = true }); return; }
                catch { }
            }
            MessageBox.Show("No session folder yet (or it no longer exists).", "Session folder");
        }

        private void Help_Click(object s, RoutedEventArgs e)
        {
            MessageBox.Show(
                "1. Supply your console's eid_root_key (48 B) and xRegistry.sys (256 KiB), plus the source backup image or live PS3 disk.\n" +
                "2. Select the NEW larger target drive (never a system disk; double-check the serial).\n" +
                "3. Click 'Format + Migrate SSD'. This erases the target, writes a full-capacity PS3 UFS2 layout, copies the tree, verifies it and runs a pre-boot audit.\n" +
                "4. Put the SSD in the same PS3 and boot. Keep the old HDD until satisfied.\n\n" +
                "Shortcuts: F1 help · Ctrl+R refresh disks · Ctrl+O open session · Ctrl+S save settings.\n" +
                "Engine phase percentages are phase-local; the overall bar is a weighted estimate from the NDJSON stream.",
                "PS3 Drive Migrator Toolkit — quick guide");
        }

        private void AutoDetect_Click(object sender, RoutedEventArgs e)
        {
            // Re-resolve the repo folder (exe may have been moved) and our inputs.
            string probeRoot = Environment.GetEnvironmentVariable("PS3_MIGRATOR_DIR");
            if (!string.IsNullOrWhiteSpace(probeRoot) && File.Exists(Path.Combine(probeRoot, "ps3_drive_migrator.py")))
                _here = probeRoot;
            else
            {
                string f = FindRepoRoot(AppDomain.CurrentDomain.BaseDirectory);
                if (f != null) _here = f;
            }
            _tool = Path.GetFullPath(Path.Combine(_here, "ps3_drive_migrator.py"));
            _audit = Path.GetFullPath(Path.Combine(_here, "preboot_audit.py"));
            _settingsPath = Path.Combine(_here, "gui_settings.json");

            var d = DefaultPaths();
            if (File.Exists(Path.Combine(_here, "inputs", "eid_root_key"))) KeyBox.Text = Path.Combine(_here, "inputs", "eid_root_key");
            else if (!string.IsNullOrWhiteSpace(d.Key)) KeyBox.Text = d.Key;
            if (File.Exists(Path.Combine(_here, "inputs", "xRegistry.sys"))) RegBox.Text = Path.Combine(_here, "inputs", "xRegistry.sys");
            else if (!string.IsNullOrWhiteSpace(d.Reg)) RegBox.Text = d.Reg;
            if (!string.IsNullOrWhiteSpace(d.Src) && File.Exists(d.Src)) SrcImageBox.Text = d.Src;
            if (!string.IsNullOrWhiteSpace(d.Base)) { BaseBox.Text = d.Base; try { Directory.CreateDirectory(d.Base); } catch { } }

            RefreshKeyStatus();
            RefreshRegStatus();
            RefreshSourceStatus();
            RefreshSessions();
            SaveCfg();
            LogLine($"Auto-detect applied. Repo: {_here}");
            StatusText.Text = "Folders auto-detected";
        }

        private void Settings_Click(object s, RoutedEventArgs e)
        {
            var w = new SettingsWindow(_cfg, DefaultPaths())
            {
                Owner = this,
            };
            if (w.ShowDialog() == true)
            {
                _cfg = w.Result;
                SrcImageBox.Text = _cfg.Src;
                KeyBox.Text = _cfg.Key;
                RegBox.Text = _cfg.Reg;
                BaseBox.Text = _cfg.Base;
                try { Directory.CreateDirectory(_cfg.Base); } catch { }
                SaveCfg();
            }
        }

        private void RefreshSessions_Click(object s, RoutedEventArgs e) => RefreshSessions();
        private void HistoryOpen_Click(object s, RoutedEventArgs e)
        {
            var r = SelectedHistory();
            string p = r?.Path ?? _sessionDir;
            if (!string.IsNullOrEmpty(p) && Directory.Exists(p))
            {
                try { Process.Start(new ProcessStartInfo("explorer.exe", Helper.QuoteArg(p)) { UseShellExecute = true }); return; } catch { }
            }
            MessageBox.Show("Select a session row first.", "Session folder");
        }
        private void HistoryJournal_Click(object s, RoutedEventArgs e)
        {
            var r = SelectedHistory();
            var j = r != null ? Helper.ResolveJournalDir(r.Path) : null;
            if (j != null)
            {
                JournalBox.Text = j.FullName;
                MainTabs.SelectedIndex = 2;
                LogLine($"Loaded journal: {j.FullName}");
            }
            else MessageBox.Show("That session has no journal folder.", "Journal");
        }
        private void HistoryProgress_Click(object s, RoutedEventArgs e)
        {
            var r = SelectedHistory();
            if (r == null) { MessageBox.Show("Select a session row first.", "Session progress"); return; }
            string c = Path.Combine(r.Path, "migrate", "copy.ndjson");
            string v = Path.Combine(r.Path, "migrate", "verify.ndjson");
            string resume = Path.Combine(r.Path, "resume-verification.ndjson");
            if (File.Exists(resume))
            {
                var resumed = new ProgressTracker(Prog.ResumeVerifyFlow);
                try
                {
                    foreach (string line in File.ReadLines(resume))
                    {
                        if (string.IsNullOrWhiteSpace(line)) continue;
                        try { using var doc = JsonDocument.Parse(line); resumed.OnEvent(doc.RootElement); } catch { }
                    }
                }
                catch { }
                var snap = resumed.Snapshot();
                string resumeLabel = "Resume verification: " + snap.Label;
                LogLine("");
                LogLine($"Session {Path.GetFileName(r.Path)}: ~{snap.Fraction * 100:0.0}% — {resumeLabel} — {snap.Detail}");
                LogLine("  Full log: " + Path.Combine(r.Path, "run.log"));
                SetProgress(snap.Fraction, resumeLabel, snap.Detail);
                return;
            }
            if (!File.Exists(c)) { MessageBox.Show("No copy.ndjson or resume-verification.ndjson found in that session.", "Session progress"); return; }
            // Best-effort: replay both NDJSON logs through the tracker.
            var run = new ProgressTracker(Prog.RunFlow);
            var ver = new ProgressTracker(Prog.VerifyFlow);
            try
            {
                foreach (string line in File.ReadLines(c))
                {
                    if (string.IsNullOrWhiteSpace(line)) continue;
                    try { using var doc = JsonDocument.Parse(line); run.OnEvent(doc.RootElement); } catch { }
                }
            }
            catch { }
            try
            {
                if (File.Exists(v))
                    foreach (string line in File.ReadLines(v))
                    {
                        if (string.IsNullOrWhiteSpace(line)) continue;
                        try { using var doc = JsonDocument.Parse(line); ver.OnEvent(doc.RootElement); } catch { }
                    }
            }
            catch { }
            var rs = run.Snapshot();
            var vs = ver.Snapshot();
            double frac = vs.Finished ? 0.75 + 0.25 * vs.Fraction : 0.75 * rs.Fraction;
            if (vs.ExitCode == 0) frac = 1.0;
            string label = vs.Finished ? "Verify: " + vs.Label : rs.Label;
            string detail = vs.Finished ? vs.Detail : rs.Detail;
            LogLine("");
            LogLine($"Session {Path.GetFileName(r.Path)}: ~{frac * 100:0.0}% — {label} — {detail}");
            string full = Path.Combine(r.Path, "migrate.log");
            LogLine($"  Full log: {(File.Exists(full) ? full : c)}");
            SetProgress(frac, label, detail);
        }

        protected override void OnClosing(CancelEventArgs e)
        {
            if (_runningKind is "live-rename" or "live-overwrite" or "live-upload" or "live-upload-batch" or "live-upload-folder" or "live-delete" or "live-rollback")
            {
                MessageBox.Show("A live filesystem write/rollback is active. Keep the application open and let verification finish; closing now would leave the write unmonitored.",
                    "Live edit still running", MessageBoxButton.OK, MessageBoxImage.Warning);
                e.Cancel = true;
                return;
            }
            if (_liveBusy)
            {
                MessageBox.Show("A read-only Live Browser request is still active. Wait for it to finish before closing.",
                    "Live Browser busy", MessageBoxButton.OK, MessageBoxImage.Information);
                e.Cancel = true;
                return;
            }
            if (_running)
            {
                var r = MessageBox.Show(
                    "An operation is still running.\n\nClick Cancel in the GUI to request a graceful rollback before closing.\nClose anyway? (the child process may continue)",
                    "Still running", MessageBoxButton.YesNo, MessageBoxImage.Warning);
                if (r != MessageBoxResult.Yes)
                {
                    e.Cancel = true;
                    return;
                }
            }
            SaveCfg();
            base.OnClosing(e);
        }
    }

    // Minimal folder picker wrapper (WinForms FolderBrowser via interop is overkill;
    // use WPF Vista folder dialog through reflection-free COM-free approach:
    // actually use System.Windows.Forms? No — implement with SHBrowseForFolder via P/Invoke is noisy.
    // Simplest reliable: use Microsoft.Win32 SaveFileDialog trick is ugly. Use the
    // native dialog through a tiny P/Invoke helper below.)
    public class OpenFolderDialogX
    {
        public string SelectedPath { get; set; } = "";
        public string InitialDirectory { get; set; } = "";
        public bool ShowDialog()
        {
            // Use the Vista IFileDialog via COM interop is verbose; instead use
            // System.Windows.Forms if available through WPF's interop assembly.
            // Fallback: prompt via OpenFileDialog folder hack is confusing, so use
            // the shell32 SHBrowseForFolder API.
            return NativeFolderPicker.Pick(InitialDirectory, out string p) && SetPath(p);
        }
        private bool SetPath(string p) { SelectedPath = p; return true; }
    }

    internal static class NativeFolderPicker
    {
        [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential, CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        private struct BROWSEINFO
        {
            public IntPtr hwndOwner;
            public IntPtr pidlRoot;
            [System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)]
            public string pszDisplayName;
            [System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)]
            public string lpszTitle;
            public uint ulFlags;
            public IntPtr lpfn;
            public IntPtr lParam;
            public int iImage;
        }

        [System.Runtime.InteropServices.DllImport("shell32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        private static extern IntPtr SHBrowseForFolder(ref BROWSEINFO lpbi);

        [System.Runtime.InteropServices.DllImport("shell32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        private static extern bool SHGetPathFromIDList(IntPtr pidl, StringBuilder pszPath);

        [System.Runtime.InteropServices.DllImport("ole32.dll")]
        private static extern void CoTaskMemFree(IntPtr pv);

        public static bool Pick(string initialDir, out string path)
        {
            path = "";
            var bi = new BROWSEINFO
            {
                pszDisplayName = new string(' ', 260),
                lpszTitle = "Select folder",
                ulFlags = 0x00000041, // BIF_NEWDIALOGSTYLE | BIF_RETURNONLYFSDIRS
            };
            if (!string.IsNullOrWhiteSpace(initialDir) && Directory.Exists(initialDir))
            {
                // BIF editing via root is brittle; initial dir is best-effort here.
            }
            IntPtr pidl = SHBrowseForFolder(ref bi);
            if (pidl == IntPtr.Zero) return false;
            try
            {
                var sb = new StringBuilder(260);
                if (SHGetPathFromIDList(pidl, sb)) { path = sb.ToString(); return true; }
                return false;
            }
            finally { CoTaskMemFree(pidl); }
        }
    }

    public class SettingsWindow : Window
    {
        public AppSettings Result { get; private set; }
        private TextBox _src, _base, _key, _reg;
        private ComboBox _theme;
        private readonly (string Src, string Base, string Key, string Reg) _defaults;
        private readonly string _repoHere;
        public SettingsWindow(AppSettings cfg, (string Src, string Base, string Key, string Reg) defaults)
            : this(cfg, defaults, FindRepoRootStatic()) { }
        public SettingsWindow(AppSettings cfg, (string Src, string Base, string Key, string Reg) defaults, string repoHere)
        {
            _defaults = defaults;
            _repoHere = repoHere ?? defaults.Base;
            Title = "Settings";
            Width = 680; Height = 430;
            WindowStartupLocation = WindowStartupLocation.CenterOwner;
            Background = (System.Windows.Media.Brush)FindResource("AppBackground");
            var grid = new Grid { Margin = new Thickness(18) };
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(170) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            StackPanel Btns(string browseText, string autoText, Action onBrowse, Action onAuto)
            {
                var sp = new StackPanel { Orientation = Orientation.Horizontal };
                var b = new Button { Content = browseText, Margin = new Thickness(6, 3, 0, 3) };
                b.Style = (Style)FindResource("SmallButton");
                b.Click += (_, _) => onBrowse();
                var a = new Button { Content = autoText, Margin = new Thickness(6, 3, 0, 3) };
                a.Style = (Style)FindResource("SmallButton");
                a.Click += (_, _) => onAuto();
                sp.Children.Add(b); sp.Children.Add(a);
                return sp;
            }
            void Row(int r, string label, string val, out TextBox box, StackPanel buttons)
            {
                var t = new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center };
                box = new TextBox { Text = val };
                box.Style = (Style)FindResource("InputStyle");
                box.Margin = new Thickness(0, 5, 6, 5);
                Grid.SetRow(t, r); Grid.SetColumn(t, 0); grid.Children.Add(t);
                Grid.SetRow(box, r); Grid.SetColumn(box, 1); grid.Children.Add(box);
                Grid.SetRow(buttons, r); Grid.SetColumn(buttons, 2); Grid.SetColumnSpan(buttons, 2); grid.Children.Add(buttons);
            }
            string PickFile(string title, string initial, string filter)
            {
                var d = new OpenFileDialog { Title = title, Filter = filter };
                if (!string.IsNullOrWhiteSpace(initial))
                {
                    try { d.InitialDirectory = Path.GetDirectoryName(initial); d.FileName = Path.GetFileName(initial); } catch { }
                }
                return d.ShowDialog() == true ? d.FileName : null;
            }
            string PickFolder()
            {
                var d = new OpenFolderDialogX();
                if (NativeFolderPicker.Pick("", out string p) && !string.IsNullOrWhiteSpace(p)) return p;
                return null;
            }
            var title = new TextBlock { Text = "Portable defaults & preferences", FontSize = 16, FontWeight = FontWeights.Bold, Margin = new Thickness(0, 0, 0, 6) };
            Grid.SetColumnSpan(title, 4); grid.Children.Add(title);
            Row(1, "Default source image", cfg.Src, out _src, Btns("Browse...", "Auto",
                () => { string p = PickFile("Select source disk image", _src.Text, "Disk images (*.img;*.bin;*.dd;*.raw)|*.img;*.bin;*.dd;*.raw|All files (*.*)|*.*"); if (p != null) _src.Text = p; },
                () => { _src.Text = File.Exists(_defaults.Src) ? _defaults.Src : (_hereInputs("source.img") ?? ""); if (string.IsNullOrWhiteSpace(_src.Text)) _src.Text = _defaults.Src; }));
            Row(2, "Session base folder", cfg.Base, out _base, Btns("Browse...", "Auto",
                () => { string p = PickFolder(); if (p != null) _base.Text = p; },
                () => { _base.Text = string.IsNullOrWhiteSpace(_defaults.Base) ? MainWindow.DefaultSessionDirectory : _defaults.Base; }));
            Row(3, "Default key file", cfg.Key, out _key, Btns("Browse...", "Auto",
                () => { string p = PickFile("Select eid_root_key / derived HDD key", _key.Text, "Key / binary files (*.*)|*.*"); if (p != null) _key.Text = p; },
                () => { _key.Text = _hereInputs("eid_root_key") ?? _defaults.Key; }));
            Row(4, "Default xRegistry.sys", cfg.Reg, out _reg, Btns("Browse...", "Auto",
                () => { string p = PickFile("Select xRegistry.sys", _reg.Text, "xRegistry (*.sys)|*.sys|All files (*.*)|*.*"); if (p != null) _reg.Text = p; },
                () => { _reg.Text = _hereInputs("xRegistry.sys") ?? _defaults.Reg; }));
            string _hereInputs(string name)
            {
                string p1 = Path.Combine(_repoHere, "inputs", name);
                if (File.Exists(p1)) return p1;
                string p2 = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "inputs", name);
                return File.Exists(p2) ? p2 : null;
            }
            var themeLabel = new TextBlock { Text = "Theme (WPF is light)", VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 10, 0, 0) };
            Grid.SetRow(themeLabel, 5); grid.Children.Add(themeLabel);
            _theme = new ComboBox { Width = 140, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 10, 0, 0) };
            _theme.Items.Add("light"); _theme.Items.Add("dark"); _theme.SelectedIndex = 0;
            Grid.SetRow(_theme, 5); Grid.SetColumn(_theme, 1); grid.Children.Add(_theme);

            var notes = new TextBlock { Text = "Browse picks manually. Sessions default to per-user %LOCALAPPDATA%\\PS3DriveMigrator\\sessions. Inputs auto-detect inside this repo; environment overrides: PS3_SOURCE_IMAGE, PS3_SESSION_BASE, PS3_KEY_FILE, PS3_REGISTRY_FILE.", TextWrapping = TextWrapping.Wrap, Foreground = (System.Windows.Media.Brush)FindResource("TextMuted"), Margin = new Thickness(0, 8, 0, 0) };
            Grid.SetRow(notes, 6); Grid.SetColumnSpan(notes, 4); grid.Children.Add(notes);
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

            var bar = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Margin = new Thickness(0, 16, 0, 0) };
            var cancel = new Button { Content = "Cancel", Margin = new Thickness(0, 0, 8, 0) };
            cancel.Style = (Style)FindResource("BaseButton");
            cancel.Click += (_, _) => { DialogResult = false; Close(); };
            var save = new Button { Content = "Save", Style = (Style)FindResource("PrimaryButton") };
            save.Click += (_, _) =>
            {
                Result = new AppSettings
                {
                    Src = _src.Text.Trim(),
                    Base = _base.Text.Trim(),
                    Key = _key.Text.Trim(),
                    Reg = _reg.Text.Trim(),
                    Crypto = cfg.Crypto,
                    SourceMode = cfg.SourceMode,
                    TargetSerial = cfg.TargetSerial,
                    SourceSerial = cfg.SourceSerial,
                    BackupSerial = cfg.BackupSerial,
                    Verify = cfg.Verify,
                    Audit = cfg.Audit,
                    Force = cfg.Force,
                    BackupDecrypt = cfg.BackupDecrypt,
                };
                DialogResult = true; Close();
            };
            bar.Children.Add(cancel); bar.Children.Add(save);
            Grid.SetRow(bar, 7); Grid.SetColumnSpan(bar, 4); grid.Children.Add(bar);
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

            Content = grid;
            Result = cfg;
        }

        private static string FindRepoRootStatic()
        {
            string envRoot = Environment.GetEnvironmentVariable("PS3_MIGRATOR_DIR");
            if (!string.IsNullOrWhiteSpace(envRoot) && File.Exists(Path.Combine(envRoot, "ps3_drive_migrator.py")))
                return envRoot;
            var d = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory);
            for (int i = 0; i < 8 && d != null; i++)
            {
                if (File.Exists(Path.Combine(d.FullName, "ps3_drive_migrator.py"))) return d.FullName;
                string sib = Path.Combine(d.FullName, "PS3DriveMigrator");
                if (File.Exists(Path.Combine(sib, "ps3_drive_migrator.py"))) return sib;
                d = d.Parent;
            }
            return AppDomain.CurrentDomain.BaseDirectory;
        }
    }
}
