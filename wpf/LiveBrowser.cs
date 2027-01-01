// SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
// PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
// Native Live Browser tab. All filesystem access is delegated to live_browser.py;
// read operations use a read-only transport and edits require separate arming.
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using Microsoft.Win32;

namespace PS3DriveMigratorWpf
{
    public partial class MainWindow
    {
        private const int LivePreviewLimit = 64 * 1024;
        private const long LiveUploadLimit = 68_753_227_776; // UFS2 direct + single + double indirect maximum.
        private const int LiveOverwriteLimit = 64 * 1024 * 1024;

        private sealed class LiveEntry
        {
            public long Ino { get; set; }
            public string Name { get; set; } = "";
            public string NameB64 { get; set; } = "";
            public string Kind { get; set; } = "";
            public int Mode { get; set; }
            public int Nlink { get; set; }
            public long Size { get; set; }
            public long Mtime { get; set; }
            public long Ctime { get; set; }
            public long Blocks512 { get; set; }
            public string SizeDisplay => Kind == "directory" ? "—" : Prog.HumanBytes(Size);
        }

        private sealed class LiveNode
        {
            public long Ino { get; set; }
            public string Path { get; set; } = "/";
            public LiveNode Parent { get; set; }
            public List<LiveEntry> Entries { get; set; } = new();
            public bool Loaded { get; set; }
            public TreeViewItem View { get; set; }
        }

        private readonly ObservableCollection<LiveEntry> _liveFiles = new();
        private string _liveBrowser;
        private bool _liveOpened;
        private bool _liveBusy;
        private bool _liveEditArmed;
        private List<string> _liveSourceArgs;
        private string _liveSourceDescription = "";
        private LiveNode _liveRoot;
        private LiveNode _liveCurrent;
        private string _lastLiveJournal = "";
        private List<string> _pendingLiveCommand;
        private string _pendingLiveDescription = "";

        private void InitLiveBrowser()
        {
            _liveBrowser = Path.GetFullPath(Path.Combine(_here, "live_browser.py"));
            LiveDiskCombo.ItemsSource = _ps3Disks;
            LiveDiskCombo.DisplayMemberPath = "Label";
            LiveFilesGrid.ItemsSource = _liveFiles;
            LiveImageBox.Text = _cfg.Src;
            LiveTabContent.IsEnabled = !_running;
        }

        private void LiveSourceMode_Changed(object sender, RoutedEventArgs e)
        {
            if (LiveImageBox == null) return;
            bool disk = LiveDiskRadio.IsChecked == true;
            if (disk && LiveDiskCombo.SelectedItem == null && _ps3Disks.Count == 1)
                LiveDiskCombo.SelectedItem = _ps3Disks[0];
            LiveImageBox.Visibility = disk ? Visibility.Collapsed : Visibility.Visible;
            LiveDiskCombo.Visibility = disk ? Visibility.Visible : Visibility.Collapsed;
            ResetLiveBrowser();
        }

        private void LiveSource_Changed(object sender, RoutedEventArgs e) => ResetLiveBrowser();

        private void ResetLiveBrowser()
        {
            _liveOpened = false;
            _liveSourceArgs = null;
            _liveSourceDescription = "";
            _liveRoot = null;
            _liveCurrent = null;
            _lastLiveJournal = "";
            _pendingLiveCommand = null;
            _pendingLiveDescription = "";
            _liveFiles.Clear();
            LiveTree.Items.Clear();
            LivePathText.Text = "Not open";
            LiveMetadata.Text = "Open a source to inspect inode metadata.";
            LivePreviewBox.Clear();
            LiveDetailsTabs.SelectedIndex = 0;
            LiveStatus.Text = "Read-only idle";
            BtnLiveEditToggle.IsEnabled = false;
            DisarmLiveEdit();
        }

        private void LiveBrowseImage_Click(object sender, RoutedEventArgs e)
        {
            var d = new OpenFileDialog { Title = "Open raw PS3 disk image read-only", Filter = "Disk images (*.img;*.bin;*.dd;*.raw)|*.img;*.bin;*.dd;*.raw|All files (*.*)|*.*" };
            if (d.ShowDialog() == true) LiveImageBox.Text = d.FileName;
        }

        private void LiveAudit_Click(object sender, RoutedEventArgs e)
        {
            if (_running || _liveBusy) return;
            if (LiveDiskRadio.IsChecked != true)
            {
                MessageBox.Show("Select the physical PS3 disk to audit. For a backup image, use preboot_audit.py --image.",
                    "Audit filesystem", MessageBoxButton.OK, MessageBoxImage.Information);
                return;
            }
            var disk = LiveDiskCombo.SelectedItem as DiskRow;
            if (disk == null)
            {
                MessageBox.Show("Select the physical PS3 disk to audit first.", "Audit filesystem",
                    MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            var target = _allDisks.FirstOrDefault(d => d.Disk == disk.Disk && d.Bytes == disk.Bytes
                && string.Equals((d.Serial ?? "").Trim(), (disk.Serial ?? "").Trim(), StringComparison.OrdinalIgnoreCase));
            if (target == null)
            {
                MessageBox.Show("The selected disk is no longer in the refreshed inventory. Refresh disks and verify its identity.",
                    "Audit filesystem", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            // Reuse the established read-only audit runner and confirmation, but
            // target exactly the disk selected here rather than another Migrate selection.
            TargetCombo.SelectedItem = target;
            RunAudit_Click(null, null);
        }

        private List<string> SelectedLiveSourceArgs()
        {
            var args = new List<string>();
            if (LiveDiskRadio.IsChecked == true)
            {
                var disk = LiveDiskCombo.SelectedItem as DiskRow;
                if (disk == null) throw new InvalidOperationException("Select a prepared physical PS3 disk.");
                args.Add("--disk"); args.Add(disk.Disk.ToString());
                args.Add("--expect-size"); args.Add(disk.Bytes.ToString());
                args.Add("--expect-serial"); args.Add((disk.Serial ?? "").Trim());
                args.Add("--expect-model"); args.Add(((disk.Vendor ?? "") + " " + (disk.Product ?? "")).Trim());
            }
            else
            {
                string image = LiveImageBox.Text.Trim();
                var fi = new FileInfo(image);
                if (!fi.Exists || fi.Length == 0 || fi.Length % 512 != 0)
                    throw new InvalidOperationException("Select an existing, nonempty, 512-byte-aligned raw PS3 image.");
                args.Add("--image"); args.Add(fi.FullName);
            }
            var (keyOk, _, keyErr, _) = InspectKey(KeyBox.Text);
            if (!keyOk) throw new InvalidOperationException(keyErr);
            args.Add("--key"); args.Add(KeyBox.Text.Trim());
            args.Add("--crypto"); args.Add(CryptoValue());
            return args;
        }

        private string SelectedLiveDescription()
        {
            if (LiveDiskRadio.IsChecked == true)
            {
                var d = LiveDiskCombo.SelectedItem as DiskRow;
                return d == null ? "" : $"Disk {d.Disk} — {d.Vendor} {d.Product}, {Prog.HumanBytes(d.Bytes)}, serial {(d.Serial ?? "").Trim()}";
            }
            return new FileInfo(LiveImageBox.Text.Trim()).FullName;
        }

        private string RunLiveJson(List<string> args)
        {
            string py = Helper.PythonExe();
            var psi = new ProcessStartInfo(py)
            {
                UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true,
                CreateNoWindow = true, WorkingDirectory = _here,
            };
            if (Path.GetFileName(py).Equals("py.exe", StringComparison.OrdinalIgnoreCase)) psi.ArgumentList.Add("-3");
            psi.ArgumentList.Add("-u");
            psi.ArgumentList.Add("-I");
            psi.ArgumentList.Add(_liveBrowser);
            foreach (string arg in args) psi.ArgumentList.Add(arg);
            psi.Environment["PYTHONUNBUFFERED"] = "1";
            psi.Environment.Remove("PYTHONHOME");
            psi.Environment.Remove("PYTHONPATH");
            psi.Environment.Remove("PYTHONSTARTUP");
            using var process = Process.Start(psi) ?? throw new InvalidOperationException("Could not start the Live Browser backend.");
            using var job = new ProcessJob();
            job.Assign(process);
            Task<string> stdout = process.StandardOutput.ReadToEndAsync();
            Task<string> stderr = process.StandardError.ReadToEndAsync();
            if (!process.WaitForExit(120000))
            {
                job.TerminateTree(process);
                try { Task.WaitAll(new Task[] { stdout, stderr }, 10000); } catch { }
                throw new TimeoutException("Live Browser backend timed out after 120 seconds; its process tree was terminated.");
            }
            Task.WaitAll(stdout, stderr);
            string error = stderr.Result.Trim();
            if (process.ExitCode != 0)
                throw new InvalidOperationException(string.IsNullOrWhiteSpace(error) ? $"Live Browser exited {process.ExitCode}" : error);
            return stdout.Result;
        }

        private static List<LiveEntry> ParseLiveEntries(string json)
        {
            using var doc = JsonDocument.Parse(json);
            var rows = new List<LiveEntry>();
            foreach (var el in doc.RootElement.GetProperty("entries").EnumerateArray())
            {
                rows.Add(new LiveEntry
                {
                    Ino = el.GetProperty("ino").GetInt64(), Name = el.GetProperty("name").GetString() ?? "",
                    NameB64 = el.GetProperty("name_b64").GetString() ?? "", Kind = el.GetProperty("kind").GetString() ?? "other",
                    Mode = el.GetProperty("mode").GetInt32(), Nlink = el.GetProperty("nlink").GetInt32(),
                    Size = el.GetProperty("size").GetInt64(), Mtime = el.GetProperty("mtime").GetInt64(),
                    Ctime = el.GetProperty("ctime").GetInt64(), Blocks512 = el.GetProperty("blocks512").GetInt64(),
                });
            }
            return rows;
        }

        private List<LiveEntry> FetchLiveEntries(long dirIno)
        {
            var args = new List<string> { "list" };
            args.AddRange(_liveSourceArgs);
            args.Add("--dir-ino"); args.Add(dirIno.ToString());
            return ParseLiveEntries(RunLiveJson(args));
        }

        private void SetLiveBusy(bool busy, string status = "")
        {
            _liveBusy = busy;
            LiveTabContent.IsEnabled = !busy && !_running;
            if (!string.IsNullOrEmpty(status)) LiveStatus.Text = status;
        }

        private async void LiveOpen_Click(object sender, RoutedEventArgs e)
        {
            if (_running || _liveBusy) return;
            try
            {
                var source = SelectedLiveSourceArgs();
                string description = SelectedLiveDescription();
                ResetLiveBrowser();
                _liveSourceArgs = source;
                _liveSourceDescription = description;
                SetLiveBusy(true, "Opening READ-ONLY filesystem...");
                var entries = await Task.Run(() => FetchLiveEntries(2));
                _liveOpened = true;
                _liveRoot = MakeLiveNode(2, "/", null, null);
                _liveCurrent = _liveRoot;
                PopulateLiveNode(_liveRoot, entries);
                LiveTree.Items.Add(_liveRoot.View);
                _liveRoot.View.IsExpanded = true;
                _liveRoot.View.IsSelected = true;
                ShowLiveEntries(_liveRoot);
                BtnLiveEditToggle.IsEnabled = true;
                LivePathText.Text = "/";
                LiveStatus.Text = "READ-ONLY open — no source writes are possible in this mode";
                LogLine($"Live Browser opened READ-ONLY: {description}");
            }
            catch (Exception ex)
            {
                ResetLiveBrowser();
                LiveStatus.Text = "Open failed: " + ex.Message;
                MessageBox.Show(ex.Message, "Live Browser", MessageBoxButton.OK, MessageBoxImage.Error);
            }
            finally { SetLiveBusy(false); }
        }

        private LiveNode MakeLiveNode(long ino, string path, LiveNode parent, string name)
        {
            var node = new LiveNode { Ino = ino, Path = path, Parent = parent };
            node.View = new TreeViewItem { Header = name ?? "/", Tag = node };
            node.View.Expanded += LiveNode_Expanded;
            return node;
        }

        private void PopulateLiveNode(LiveNode node, List<LiveEntry> entries)
        {
            node.Entries = entries;
            node.Loaded = true;
            node.View.Items.Clear();
            foreach (var entry in entries.Where(x => x.Kind == "directory"))
            {
                string childPath = node.Path == "/" ? "/" + entry.Name : node.Path + "/" + entry.Name;
                var child = MakeLiveNode(entry.Ino, childPath, node, entry.Name);
                child.View.Items.Add(new TreeViewItem { Header = "Loading…" });
                node.View.Items.Add(child.View);
            }
        }

        private async Task<bool> EnsureLiveNodeLoaded(LiveNode node)
        {
            if (node.Loaded) return true;
            try
            {
                SetLiveBusy(true, "Reading directory " + node.Path);
                var entries = await Task.Run(() => FetchLiveEntries(node.Ino));
                PopulateLiveNode(node, entries);
                LiveStatus.Text = "READ-ONLY directory loaded";
                return true;
            }
            catch (Exception ex)
            {
                LiveStatus.Text = "Directory read failed: " + ex.Message;
                return false;
            }
            finally { SetLiveBusy(false); }
        }

        private async void LiveNode_Expanded(object sender, RoutedEventArgs e)
        {
            if (sender is TreeViewItem view && view.Tag is LiveNode node && !node.Loaded)
                await EnsureLiveNodeLoaded(node);
        }

        private async void LiveTree_Selected(object sender, RoutedPropertyChangedEventArgs<object> e)
        {
            if (e.NewValue is not TreeViewItem view || view.Tag is not LiveNode node) return;
            // Never leave entries from the old directory actionable under a new path.
            _liveCurrent = null;
            _liveFiles.Clear();
            LivePreviewBox.Clear();
            LiveDetailsTabs.SelectedIndex = 0;
            LiveMetadata.Text = "Loading directory inode " + node.Ino + "…";
            LivePathText.Text = node.Path;
            if (await EnsureLiveNodeLoaded(node)) ShowLiveEntries(node);
            else
            {
                LivePathText.Text = "Directory unavailable";
                LiveMetadata.Text = "Directory load failed; no file actions are available.";
            }
        }

        private void ShowLiveEntries(LiveNode node)
        {
            _liveCurrent = node;
            LivePathText.Text = node.Path;
            _liveFiles.Clear();
            foreach (var entry in node.Entries) _liveFiles.Add(entry);
            LivePreviewBox.Clear();
            LiveDetailsTabs.SelectedIndex = 0;
            LiveMetadata.Text = $"Directory: {node.Path}\nInode: {node.Ino}\nEntries: {node.Entries.Count}\n\nSelect a file for metadata, preview or export.";
        }

        private LiveEntry SelectedLiveEntry() => LiveFilesGrid.SelectedItem as LiveEntry;

        private void LiveSelection_Changed(object sender, SelectionChangedEventArgs e)
        {
            var entry = SelectedLiveEntry();
            if (entry == null) return;
            string modified;
            try { modified = DateTimeOffset.FromUnixTimeSeconds(entry.Mtime).LocalDateTime.ToString("yyyy-MM-dd HH:mm:ss"); }
            catch { modified = entry.Mtime + " (raw timestamp)"; }
            LiveMetadata.Text = $"Name: {entry.Name}\nType: {entry.Kind}\nInode: {entry.Ino}\nSize: {entry.Size:N0} bytes\n" +
                                $"Mode: {Convert.ToString(entry.Mode, 8)}  Links: {entry.Nlink}\nAllocated: {entry.Blocks512:N0} sectors\nModified: {modified}";
            LivePreviewBox.Clear();
            LiveDetailsTabs.SelectedIndex = 0;
        }

        private void LiveFiles_DoubleClick(object sender, System.Windows.Input.MouseButtonEventArgs e)
        {
            var entry = SelectedLiveEntry();
            if (entry == null || entry.Kind != "directory" || _liveCurrent == null) return;
            var child = _liveCurrent.View.Items.OfType<TreeViewItem>().FirstOrDefault(v => v.Tag is LiveNode n && n.Ino == entry.Ino);
            if (child != null) { child.IsExpanded = true; child.IsSelected = true; }
        }

        private void LiveUp_Click(object sender, RoutedEventArgs e)
        {
            if (_liveCurrent?.Parent?.View != null) _liveCurrent.Parent.View.IsSelected = true;
        }

        private async void LivePreview_Click(object sender, RoutedEventArgs e)
        {
            var entry = SelectedLiveEntry();
            if (entry == null || entry.Kind != "file" || !_liveOpened || _liveBusy) return;
            try
            {
                SetLiveBusy(true, "Reading bounded preview...");
                var args = new List<string> { "preview" };
                args.AddRange(_liveSourceArgs);
                args.Add("--ino"); args.Add(entry.Ino.ToString());
                args.Add("--length"); args.Add(LivePreviewLimit.ToString());
                string json = await Task.Run(() => RunLiveJson(args));
                using var doc = JsonDocument.Parse(json);
                var root = doc.RootElement;
                if (root.TryGetProperty("text", out var text) && text.ValueKind == JsonValueKind.String)
                    LivePreviewBox.Text = text.GetString();
                else
                    LivePreviewBox.Text = HexDump(Convert.FromBase64String(root.GetProperty("data_b64").GetString() ?? ""));
                LiveDetailsTabs.SelectedItem = LivePreviewTab;
                LiveStatus.Text = $"Preview: first {LivePreviewLimit:N0} bytes maximum";
            }
            catch (Exception ex) { LiveStatus.Text = "Preview failed: " + ex.Message; }
            finally { SetLiveBusy(false); }
        }

        private static string HexDump(byte[] data)
        {
            var sb = new StringBuilder();
            for (int off = 0; off < data.Length; off += 16)
            {
                sb.Append(off.ToString("X8")).Append("  ");
                for (int j = 0; j < 16; j++)
                    sb.Append(j < data.Length - off ? data[off + j].ToString("X2") : "  ").Append(' ');
                sb.Append("  ");
                for (int j = 0; j < 16 && off + j < data.Length; j++)
                {
                    char c = (char)data[off + j];
                    sb.Append(c >= 32 && c <= 126 ? c : '.');
                }
                sb.AppendLine();
            }
            return sb.ToString();
        }

        private void LiveExport_Click(object sender, RoutedEventArgs e)
        {
            var entry = SelectedLiveEntry();
            if (entry == null || entry.Kind != "file" || !_liveOpened || _running) return;
            var d = new SaveFileDialog { Title = "Export PS3 file (no overwrite)", FileName = entry.Name, OverwritePrompt = false };
            if (d.ShowDialog() != true) return;
            if (File.Exists(d.FileName) || File.Exists(d.FileName + ".part"))
            {
                MessageBox.Show("Choose a new filename. Export never overwrites an existing file.", "Export", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            var command = new List<string> { "export" };
            command.AddRange(_liveSourceArgs);
            command.Add("--ino"); command.Add(entry.Ino.ToString());
            command.Add("--out"); command.Add(d.FileName);
            StartLiveCommand("live-export", command, $"Export inode {entry.Ino} ({entry.Name}, {Prog.HumanBytes(entry.Size)}) to {d.FileName}");
        }

        private void LiveEditToggle_Click(object sender, RoutedEventArgs e)
        {
            if (_liveEditArmed) { DisarmLiveEdit(); return; }
            if (!_liveOpened || _running) return;
            if (!ConfirmLiveEditMode()) return;
            _liveEditArmed = true;
            UpdateLiveEditVisuals();
        }

        private bool ConfirmLiveEditMode()
        {
            var dialog = new Window
            {
                Title = "DANGER: enable live filesystem editing", Owner = this,
                Width = 760, Height = 590, ResizeMode = ResizeMode.NoResize,
                WindowStartupLocation = WindowStartupLocation.CenterOwner,
                Background = (Brush)FindResource("AppBackground"),
            };
            var panel = new StackPanel { Margin = new Thickness(22) };
            panel.Children.Add(new TextBlock { Text = "LIVE EDIT CAN CORRUPT THE FILESYSTEM", FontSize = 23, FontWeight = FontWeights.Bold, Foreground = (Brush)FindResource("Danger") });
            panel.Children.Add(new TextBlock
            {
                Margin = new Thickness(0, 14, 0, 12), TextWrapping = TextWrapping.Wrap, FontSize = 15,
                Text = $"Target:\n{_liveSourceDescription}\n\n" +
                       "This is not a safe file manager. A power loss, disconnect, wrong disk, or interrupted write can leave UFS2 unusable. " +
                       "The editor journals affected sectors and verifies writes, but a journal is NOT a substitute for a complete raw backup.\n\n" +
                       "Operations: same-directory rename; in-place regular-file overwrite without growth; streamed multi-file and recursive folder uploads up to the UFS2 double-indirect file-size limit (about 64 GiB per file); regular-file and recursive-folder deletion. " +
                       "Each batch, folder tree or deletion is one journaled operation. Unsupported directory-growth layouts are refused during preflight; there is no arbitrary directory relocation. " +
                       "PKG files are only staged, not installed. Large imports need substantial time and journal disk space. " +
                       "Physical disks must be offline, unmounted, non-system/non-boot, and match the selected model, serial and capacity."
            });
            var backup = new CheckBox { Content = new TextBlock { Text = "I have a current complete raw backup and accept the corruption risk.", TextWrapping = TextWrapping.Wrap, Width = 670 }, FontSize = 15 };
            panel.Children.Add(backup);
            panel.Children.Add(new TextBlock { Text = "Type EDIT to arm one or more explicitly confirmed operations:", Margin = new Thickness(0, 16, 0, 5), FontWeight = FontWeights.SemiBold });
            var typed = new TextBox { FontSize = 18, MinHeight = 34 };
            panel.Children.Add(typed);
            var buttons = new WrapPanel { HorizontalAlignment = HorizontalAlignment.Right, Margin = new Thickness(0, 20, 0, 0) };
            var ok = new Button { Content = "Arm live edit", MinWidth = 130, MinHeight = 36, Margin = new Thickness(0, 0, 8, 0), IsEnabled = false };
            var cancel = new Button { Content = "Cancel", MinWidth = 100, MinHeight = 36 };
            buttons.Children.Add(ok); buttons.Children.Add(cancel); panel.Children.Add(buttons);
            dialog.Content = panel;
            void Validate() { ok.IsEnabled = backup.IsChecked == true && typed.Text == "EDIT"; }
            backup.Checked += (_, _) => Validate(); backup.Unchecked += (_, _) => Validate();
            typed.TextChanged += (_, _) => Validate();
            ok.Click += (_, _) => { dialog.DialogResult = true; };
            cancel.Click += (_, _) => { dialog.DialogResult = false; };
            return dialog.ShowDialog() == true;
        }

        private void DisarmLiveEdit()
        {
            _liveEditArmed = false;
            UpdateLiveEditVisuals();
        }

        private void UpdateLiveEditVisuals()
        {
            if (LiveEditPanel == null) return;
            LiveEditPanel.IsEnabled = _liveEditArmed;
            BtnLiveEditToggle.Content = _liveEditArmed ? "Disable live edit" : "Live edit...";
            LiveModeBanner.Background = new SolidColorBrush(_liveEditArmed ? Color.FromRgb(255, 232, 232) : Color.FromRgb(248, 250, 252));
            LiveModeBanner.BorderBrush = new SolidColorBrush(_liveEditArmed ? Color.FromRgb(197, 38, 38) : Color.FromRgb(216, 222, 231));
            LiveModeText.Foreground = new SolidColorBrush(_liveEditArmed ? Color.FromRgb(167, 29, 29) : Color.FromRgb(22, 32, 44));
            LiveModeText.Text = _liveEditArmed
                ? "⚠ LIVE EDIT ARMED — SOURCE WRITES CAN CORRUPT UFS2. Every operation asks again and writes a journal. Keep the raw backup. Disable edit when finished."
                : "READ-ONLY: browsing, preview and export cannot write to the source. Live edit is separately opt-in and can corrupt the filesystem.";
            BtnLiveUndo.IsEnabled = _liveEditArmed && !string.IsNullOrWhiteSpace(_lastLiveJournal);
        }

        private static string EncodeLiveName(string name)
        {
            try
            {
                byte[] bytes = new UTF8Encoding(false, true).GetBytes(name);
                if (bytes.Length == 0 || bytes.Length > 255 || name is "." or ".." || name.Contains('/') || name.Contains('\0'))
                    throw new InvalidOperationException("Names must be 1-255 UTF-8 bytes and cannot contain slash, NUL, '.' or '..'.");
                return Convert.ToBase64String(bytes);
            }
            catch (EncoderFallbackException)
            {
                throw new InvalidOperationException("The new name contains an invalid UTF-16 surrogate; choose a valid Unicode name.");
            }
        }

        private string LiveTextPrompt(string title, string label, string initial)
        {
            var dialog = new Window { Title = title, Owner = this, Width = 520, Height = 210, ResizeMode = ResizeMode.NoResize, WindowStartupLocation = WindowStartupLocation.CenterOwner };
            var panel = new StackPanel { Margin = new Thickness(18) };
            panel.Children.Add(new TextBlock { Text = label, TextWrapping = TextWrapping.Wrap });
            var box = new TextBox { Text = initial, Margin = new Thickness(0, 10, 0, 14), MinHeight = 30 };
            panel.Children.Add(box);
            var buttons = new WrapPanel { HorizontalAlignment = HorizontalAlignment.Right };
            var ok = new Button { Content = "OK", Width = 90, Margin = new Thickness(0, 0, 8, 0) };
            var cancel = new Button { Content = "Cancel", Width = 90 };
            buttons.Children.Add(ok); buttons.Children.Add(cancel); panel.Children.Add(buttons); dialog.Content = panel;
            ok.Click += (_, _) => { if (!string.IsNullOrWhiteSpace(box.Text)) dialog.DialogResult = true; };
            cancel.Click += (_, _) => dialog.DialogResult = false;
            return dialog.ShowDialog() == true ? box.Text : null;
        }

        private List<string> LiveEditArgs()
        {
            var args = new List<string>(_liveSourceArgs);
            args.Add("--confirm"); args.Add("EDIT"); args.Add("--backup-confirmed");
            args.Add("--journal-dir"); args.Add("{SESSION}\\live-edit-journal");
            return args;
        }

        private void StartLiveCommand(string kind, List<string> command, string description)
        {
            if (_running || !_liveOpened) return;
            _pendingLiveCommand = command;
            _pendingLiveDescription = description + "\n\nSource: " + _liveSourceDescription;
            Start(kind);
        }

        private void LiveRename_Click(object sender, RoutedEventArgs e)
        {
            var entry = SelectedLiveEntry();
            if (!_liveEditArmed || entry == null || _liveCurrent == null) return;
            string name = LiveTextPrompt("Rename in place", "New name (must fit the existing directory record):", entry.Name);
            if (string.IsNullOrWhiteSpace(name) || name == entry.Name) return;
            string encoded;
            try { encoded = EncodeLiveName(name); }
            catch (Exception ex) { MessageBox.Show(ex.Message, "Rename", MessageBoxButton.OK, MessageBoxImage.Warning); return; }
            var command = new List<string> { "rename" };
            command.AddRange(LiveEditArgs());
            command.Add("--dir-ino"); command.Add(_liveCurrent.Ino.ToString());
            command.Add("--expect-ino"); command.Add(entry.Ino.ToString());
            command.Add("--old-name-b64"); command.Add(entry.NameB64);
            command.Add("--new-name-b64"); command.Add(encoded);
            StartLiveCommand("live-rename", command, $"RENAME inode {entry.Ino}, raw name (Base64) {entry.NameB64}, to '{name}' in directory inode {_liveCurrent.Ino}. This changes directory metadata.");
        }

        private void LiveOverwrite_Click(object sender, RoutedEventArgs e)
        {
            var entry = SelectedLiveEntry();
            if (!_liveEditArmed || entry == null || entry.Kind != "file") return;
            var d = new OpenFileDialog { Title = "Select replacement contents (existing blocks only)" };
            if (d.ShowDialog() != true) return;
            long length = new FileInfo(d.FileName).Length;
            if (length > LiveOverwriteLimit)
            {
                MessageBox.Show($"Replacement input is limited to {Prog.HumanBytes(LiveOverwriteLimit)} per operation.", "Overwrite", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            var command = new List<string> { "overwrite" };
            command.AddRange(LiveEditArgs());
            command.Add("--ino"); command.Add(entry.Ino.ToString());
            command.Add("--expect-file-size"); command.Add(entry.Size.ToString());
            command.Add("--expect-file-ctime"); command.Add(entry.Ctime.ToString());
            command.Add("--expect-input-size"); command.Add(length.ToString());
            command.Add("--input"); command.Add(d.FileName);
            StartLiveCommand("live-overwrite", command, $"OVERWRITE inode {entry.Ino} ({entry.Name}) with {length:N0} bytes from {d.FileName}. Existing data will change; file growth and sparse holes are refused.");
        }

        private void LiveUpload_Click(object sender, RoutedEventArgs e)
        {
            if (!_liveEditArmed || _liveCurrent == null) return;
            var d = new OpenFileDialog
            {
                Title = "Select NEW files to upload into the selected directory",
                Multiselect = true,
            };
            if (d.ShowDialog() != true || d.FileNames.Length == 0) return;
            var items = new List<object>();
            var names = new HashSet<string>(StringComparer.Ordinal);
            long total = 0;
            try
            {
                foreach (string path in d.FileNames)
                {
                    long length = new FileInfo(path).Length;
                    if (length > LiveUploadLimit)
                    {
                        MessageBox.Show($"{Path.GetFileName(path)} exceeds {Prog.HumanBytes(LiveUploadLimit)} (the UFS2 double-indirect maximum).", "Upload files", MessageBoxButton.OK, MessageBoxImage.Warning);
                        return;
                    }
                    string encoded = EncodeLiveName(Path.GetFileName(path));
                    if (!names.Add(encoded))
                    {
                        MessageBox.Show($"The batch contains duplicate destination name '{Path.GetFileName(path)}'. Rename one of the source files first.", "Upload files", MessageBoxButton.OK, MessageBoxImage.Warning);
                        return;
                    }
                    total += length;
                    items.Add(new { input = path, expect_input_size = length, new_name_b64 = encoded });
                }
            }
            catch (Exception ex) { MessageBox.Show(ex.Message, "Upload files", MessageBoxButton.OK, MessageBoxImage.Warning); return; }

            string sessionBase = BaseBox.Text.Trim();
            if (string.IsNullOrWhiteSpace(sessionBase)) sessionBase = MainWindow.DefaultSessionDirectory;
            string manifestDir = Path.Combine(sessionBase, "upload-manifests");
            Directory.CreateDirectory(manifestDir);
            string manifest = Path.Combine(manifestDir, $"batch-{DateTime.Now:yyyyMMdd-HHmmss}-{Guid.NewGuid():N}.json");
            File.WriteAllText(manifest, JsonSerializer.Serialize(new { files = items }), new UTF8Encoding(false));
            var command = new List<string> { "upload-batch" };
            command.AddRange(LiveEditArgs());
            command.Add("--dir-ino"); command.Add(_liveCurrent.Ino.ToString());
            command.Add("--manifest"); command.Add(manifest);
            string summary = string.Join("\n", d.FileNames.Take(12).Select(x => "• " + x));
            if (d.FileNames.Length > 12) summary += $"\n• …and {d.FileNames.Length - 12} more";
            StartLiveCommand("live-upload-batch",
                command,
                $"UPLOAD {d.FileNames.Length:N0} NEW files ({total:N0} bytes total) into directory inode {_liveCurrent.Ino}. The entire batch shares one allocation plan and rollback journal.\n\n{summary}");
        }

        private void LiveUploadFolder_Click(object sender, RoutedEventArgs e)
        {
            if (!_liveEditArmed || _liveCurrent == null) return;
            var d = new OpenFolderDialog { Title = "Select a whole folder to import" };
            if (d.ShowDialog() != true || string.IsNullOrWhiteSpace(d.FolderName)) return;
            string source = new DirectoryInfo(d.FolderName).FullName;
            string defaultName = new DirectoryInfo(source).Name;
            string name = LiveTextPrompt("Upload whole folder", "New PS3 folder name:", defaultName);
            if (string.IsNullOrWhiteSpace(name)) return;
            string encoded;
            try { encoded = EncodeLiveName(name); }
            catch (Exception ex) { MessageBox.Show(ex.Message, "Upload folder", MessageBoxButton.OK, MessageBoxImage.Warning); return; }
            var command = new List<string> { "upload-folder" };
            command.AddRange(LiveEditArgs());
            command.Add("--dir-ino"); command.Add(_liveCurrent.Ino.ToString());
            command.Add("--new-name-b64"); command.Add(encoded);
            command.Add("--input-dir"); command.Add(source);
            StartLiveCommand("live-upload-folder",
                command,
                $"IMPORT THE WHOLE FOLDER '{source}' as '{name}' under directory inode {_liveCurrent.Ino}. This preserves subfolders and regular files, allocates directories/inodes/fragments, and shares one verification and rollback journal.");
        }

        private void LiveDelete_Click(object sender, RoutedEventArgs e)
        {
            if (!_liveEditArmed || _liveCurrent == null) return;
            var entry = LiveFilesGrid.SelectedItem as LiveEntry;
            if (entry == null)
            {
                MessageBox.Show("Select a regular file or folder to delete.", "Delete",
                    MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            if (entry.Kind is not ("file" or "directory"))
            {
                MessageBox.Show("Only regular files and directories can be deleted. Symlinks and special entries are not supported.",
                    "Delete", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            string action = entry.Kind == "directory"
                ? $"RECURSIVELY DELETE folder '{entry.Name}' (inode {entry.Ino}) and EVERY file/subfolder inside it from directory inode {_liveCurrent.Ino}."
                : $"DELETE regular file '{entry.Name}' (inode {entry.Ino}) from directory inode {_liveCurrent.Ino}.";
            var command = new List<string> { "delete" };
            command.AddRange(LiveEditArgs());
            command.Add("--dir-ino"); command.Add(_liveCurrent.Ino.ToString());
            command.Add("--name-b64"); command.Add(entry.NameB64);
            command.Add("--expect-ino"); command.Add(entry.Ino.ToString());
            command.Add("--expect-kind"); command.Add(entry.Kind);
            StartLiveCommand("live-delete", command,
                action + " The entire deletion uses one allocation plan, verification and rollback journal. Journal space is approximately the deleted content plus metadata.");
        }

        private void LiveUndo_Click(object sender, RoutedEventArgs e)
        {
            if (!_liveEditArmed || string.IsNullOrWhiteSpace(_lastLiveJournal) || !File.Exists(_lastLiveJournal)) return;
            var command = new List<string> { "rollback" };
            command.AddRange(_liveSourceArgs);
            command.Add("--confirm"); command.Add("EDIT"); command.Add("--backup-confirmed");
            command.Add("--journal"); command.Add(_lastLiveJournal);
            StartLiveCommand("live-rollback", command, $"ROLL BACK the latest mutation recorded in {_lastLiveJournal}. This writes the saved original sectors back to the source.");
        }

        private sealed class LiveOperationProgress
        {
            private readonly MainWindow _owner;
            public LiveOperationProgress(MainWindow owner) { _owner = owner; }
            public void Feed(string line)
            {
                if (!line.StartsWith("PROGRESS ", StringComparison.Ordinal)) return;
                string[] parts = line.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                if (parts.Length >= 4 && double.TryParse(parts[1], System.Globalization.NumberStyles.Float,
                        System.Globalization.CultureInfo.InvariantCulture, out double fraction))
                    _owner.SetProgress(fraction, "Live Browser operation", $"{parts[2]} / {parts[3]} bytes");
            }
        }

        private void CaptureLiveResult(string line, string kind)
        {
            if (!kind.StartsWith("live-") || string.IsNullOrWhiteSpace(line)) return;
            try
            {
                using var doc = JsonDocument.Parse(line);
                if (doc.RootElement.TryGetProperty("journal", out var journal) && journal.ValueKind == JsonValueKind.String)
                {
                    _lastLiveJournal = journal.GetString() ?? "";
                    BtnLiveUndo.IsEnabled = _liveEditArmed && File.Exists(_lastLiveJournal);
                }
            }
            catch { }
        }

        // Development screenshot smoke test: real read-only list + bounded preview,
        // with no edit arming and no physical-disk writes.
        internal async Task<bool> RunLiveShotSmoke()
        {
            if (_liveEditArmed || LiveEditPanel.IsEnabled) return false;
            LiveOpen_Click(null, null);
            for (int i = 0; i < 1200 && _liveBusy; i++) await Task.Delay(100);
            if (!_liveOpened || _liveRoot?.Loaded != true || _liveFiles.Count == 0) return false;
            var file = _liveFiles.FirstOrDefault(x => x.Kind == "file");
            if (file == null) return false;
            LiveFilesGrid.SelectedItem = file;
            LivePreview_Click(null, null);
            for (int i = 0; i < 1200 && _liveBusy; i++) await Task.Delay(100);
            return !_liveEditArmed && !LiveEditPanel.IsEnabled && LivePreviewBox.Text.Length > 0;
        }

        private void LiveOperationFinished(string kind, bool ok)
        {
            if (!kind.StartsWith("live-") || kind == "live-export") return;
            // Every edit attempt invalidates all cached directory state. A failed
            // automatic rollback leaves the source state especially uncertain.
            ResetLiveBrowser();
            LiveStatus.Text = ok
                ? "Edit/rollback completed. Reopen the source READ-ONLY to inspect verified state."
                : "Edit/rollback failed or state is uncertain. Keep the source unchanged, review the session log/journal, then reopen READ-ONLY.";
            if (ok && kind is "live-upload" or "live-upload-batch" or "live-upload-folder" or "live-delete")
            {
                bool deleted = kind == "live-delete";
                LiveStatus.Text = deleted
                    ? "Deletion complete. Run a full filesystem audit before using the disk."
                    : "Upload complete. Run a full filesystem audit before using the disk.";
                string summary = deleted
                    ? "Deletion complete. Allocation metadata was verified, but that alone does not prove the whole filesystem is healthy."
                    : "Upload complete. Uploaded files were SHA-256 verified, but that alone does not prove the whole filesystem is healthy.";
                MessageBox.Show(summary + "\n\n" +
                    "Before returning the disk to the PS3, run a full read-only filesystem audit:\n" +
                    "1. Keep the disk connected and the same physical disk selected in Live Browser.\n" +
                    "2. Click 'Audit FS' and review preboot_audit.txt in the session folder.\n" +
                    "3. If the audit reports FAIL, do not boot the disk until the report has been reviewed.\n\n" +
                    "For a backup image, use preboot_audit.py --image instead.",
                    "Recommended: check the filesystem", MessageBoxButton.OK, MessageBoxImage.Warning);
            }
        }
    }
}
