// SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
// PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
// PS3 Drive Migrator Toolkit — WPF front-end (native, no pythonw launcher).
// The UI is native WPF (compiled exe, double-click to open, no pythonw window);
// all real disk work is still delegated to the proven Python CLI
// (ps3_drive_migrator.py / preboot_audit.py) so the validated formatter/crypto
// code paths are unchanged.
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Win32;

namespace PS3DriveMigratorWpf
{
    public class SessionRow
    {
        public string When { get; set; } = "";
        public string Kind { get; set; } = "";
        public string Status { get; set; } = "";
        public string Detail { get; set; } = "";
        public string Path { get; set; } = "";
    }

    public class DiskRow
    {
        public int Disk { get; set; }
        public string Vendor { get; set; } = "";
        public string Product { get; set; } = "";
        public string Serial { get; set; } = "";
        public string Bus { get; set; } = "";
        public long Bytes { get; set; }
        public bool System { get; set; }
        public string Kind { get; set; }
        public string Model { get; set; }
        public string Crypto { get; set; }
        public long? UserdataStart { get; set; }
        public bool Prepared { get; set; }
        public bool Limited { get; set; }
        public bool Boot { get; set; }
        public bool? Offline { get; set; }
        public string[] Letters { get; set; } = Array.Empty<string>();
        public string Partitions { get; set; } = "";
        public bool HasPartitions => !string.IsNullOrWhiteSpace(Partitions);
        public bool IsSystemOrBoot => System || Boot;
        public string Error { get; set; }

        public string Label
        {
            get
            {
                string name = ((Vendor ?? "") + " " + (Product ?? "")).Trim();
                if (name.Length == 0) name = "disk";
                string s = $"Disk {Disk} · {name} · {Prog.HumanBytes(Bytes)} · {Bus}";
                if (Letters != null && Letters.Length > 0) s += $" · [{string.Join(" ", Letters)}]";
                if (!string.IsNullOrWhiteSpace(Serial)) s += $" · S/N {Serial.Trim()}";
                if (Kind == "ps3") s += $" · PS3 {Model}" + (Prepared ? "" : " (no UFS2)");
                else if (Kind == "blank") s += " · blank";
                else if (Kind == "limited") s += " · (limited preview)";
                else if (Kind == "scanning") s += " · checking PS3 layout...";
                if (System) s += " · SYSTEM DISK";
                return s;
            }
        }

        public string Detail
        {
            get
            {
                string name = ((Vendor ?? "") + " " + (Product ?? "")).Trim();
                string s = $"Disk {Disk} — {(name.Length > 0 ? name : "(unknown model)")} — {Prog.HumanBytes(Bytes)} — {Bus} — serial {(string.IsNullOrWhiteSpace(Serial) ? "?" : Serial.Trim())}";
                if (Kind == "ps3")
                {
                    s += $"\nPS3 layout: {Model} ({Crypto}), USERDATA at sector {UserdataStart}";
                    s += Prepared ? ", UFS2 OK" : ", UFS2 superblock not found (not formatted for this console)";
                }
                else if (Kind == "blank") s += "\nBlank / not PS3-formatted.";
                else if (Kind == "unknown") s += "\nNot a PS3 drive (no PS3 partition table for this key) — fine as a blank destination.";
                else if (Kind == "limited") s += "\nLimited preview (open elevated for full PS3 classification).";
                else if (Kind == "scanning") s += "\nPS3 layout detection is still running; identity and Windows safety information are shown now.";
                else if (Kind == "error") s += $"\nCould not analyse: {Error}";
                else s += "\n(Load a valid key file to identify PS3 layout.)";
                if (Letters != null && Letters.Length > 0) s += $"\nDrive letters: {string.Join(", ", Letters)}";
                if (!string.IsNullOrWhiteSpace(Partitions)) s += $"\nPartitions: {Partitions}";
                if (Offline == true) s += "\nStatus: offline in Windows (raw PS3 disks keep this state).";
                if (IsSystemOrBoot) s += "\n⚠ This is the Windows system/boot disk — FORMAT IS BLOCKED. It cannot be used as a destination or source.";
                return s;
            }
        }
    }

    // ---------- progress model (port of gui_core.py tracker) ----------
    public class ProgressSnapshot
    {
        public double Fraction { get; set; }
        public string Label { get; set; } = "";
        public string Detail { get; set; } = "";
        public string Phase { get; set; }
        public double? PhaseFraction { get; set; }
        public object Completed { get; set; }
        public object Total { get; set; }
        public string Unit { get; set; }
        public double? Rate { get; set; }
        public double? Eta { get; set; }
        public string Error { get; set; } = "";
        public bool Failed { get; set; }
        public bool Finished { get; set; }
        public int? ExitCode { get; set; }
        public bool CancellationRequested { get; set; }
    }

    public static class Prog
    {
        public static readonly Dictionary<string, string> PhaseLabels = new()
        {
            ["Preflight direct migration"] = "Preflight checks",
            ["source"] = "Reading source filesystem",
            ["source-hash"] = "Hashing source files",
            ["source-maps"] = "Auditing source allocation",
            ["destination"] = "Reading destination filesystem",
            ["destination-maps"] = "Auditing destination allocation",
            ["protect-old-data"] = "Protecting target metadata",
            ["protect-outside"] = "Protecting target data outside USERDATA",
            ["Snapshot destination metadata"] = "Snapshotting target metadata",
            ["journal-snapshot"] = "Writing metadata undo journal",
            ["validate-undo"] = "Validating undo journal",
            ["validate-protected-data"] = "Validating protected target metadata",
            ["validate-outside"] = "Validating protected target data",
            ["Mark destination filesystem dirty"] = "Marking target filesystem in-progress",
            ["Destination dirty marker durable"] = "Flushing dirty marker",
            ["copy-tree"] = "Copying files",
            ["Direct data copy durable"] = "Flushing copied data",
            ["Rebuild allocation summaries"] = "Rebuilding allocation summaries",
            ["Verify direct destination"] = "Starting destination verification",
            ["verify-destination"] = "Scanning destination",
            ["verify-destination-hash"] = "Verifying copied files",
            ["verify-destination-maps"] = "Verifying destination allocation maps",
            ["verify-old-data"] = "Verifying protected metadata",
            ["verify-outside"] = "Verifying protected data",
            ["Commit verified direct destination"] = "Committing migration",
            ["Direct commit durable"] = "Flushing commit",
            ["verify-source"] = "Scanning source",
            ["verify-source-hash"] = "Hashing source files (verify)",
            ["verify-source-maps"] = "Auditing source allocation (verify)",
            ["resume-source-metadata"] = "Validating saved source metadata and hashes",
            ["resume-verification"] = "Resuming saved verification",
            ["verification-paused"] = "Verification paused — incomplete",
            ["source-recovery-qualified"] = "Qualifying source recovery view",
            ["source-recovery-view"] = "Building source recovery view",
            ["complete"] = "Complete",
        };

        public static readonly (string Phase, double Weight)[] RunFlow =
        {
            ("Preflight direct migration", 1), ("source", 3), ("source-hash", 100), ("source-maps", 1),
            ("destination", 1), ("destination-maps", 3), ("destination", 1), ("destination-maps", 5),
            ("protect-old-data", 1), ("protect-outside", 12), ("Snapshot destination metadata", 1),
            ("journal-snapshot", 6), ("validate-undo", 1), ("validate-protected-data", 1), ("validate-outside", 15),
            ("destination", 1), ("destination-maps", 2), ("Mark destination filesystem dirty", 6),
            ("Destination dirty marker durable", 1), ("copy-tree", 600), ("Direct data copy durable", 2),
            ("Rebuild allocation summaries", 12), ("Verify direct destination", 2), ("verify-destination", 10),
            ("verify-destination-hash", 205), ("verify-destination-maps", 18), ("verify-old-data", 1),
            ("verify-outside", 6), ("Commit verified direct destination", 4), ("Direct commit durable", 1),
        };

        public static readonly (string Phase, double Weight)[] VerifyFlow =
        {
            ("verify-source", 5), ("verify-source-hash", 330), ("verify-source-maps", 5),
            ("verify-destination", 35), ("verify-destination-hash", 550), ("verify-destination-maps", 50),
            ("verify-outside", 15), ("verify-old-data", 2),
        };

        public static readonly (string Phase, double Weight)[] ResumeVerifyFlow =
        {
            ("verify-source", 5), ("verify-source-maps", 5),
            ("verify-destination", 35), ("verify-destination-hash", 550),
            ("verify-destination-maps", 50), ("verify-outside", 15), ("verify-old-data", 2),
            ("Commit verified direct destination", 4), ("Direct commit durable", 1),
        };

        public static readonly (string Phase, double Weight)[] PlanFlow =
        {
            ("source", 30), ("source-maps", 5), ("destination", 15), ("destination-maps", 50),
        };

        public static string HumanBytes(long n)
        {
            if (n < 0) return "?";
            string[] units = { "B", "KB", "MB", "GB", "TB", "PB" };
            double v = n;
            foreach (string u in units)
            {
                if (v < 1000.0 || u == "PB")
                {
                    if (u == "B" || u == "KB") return $"{v:0} {u}";
                    return $"{v:0.0} {u}";
                }
                v /= 1000.0;
            }
            return $"{v:0.0} PB";
        }

        public static string FmtSeconds(double? sec)
        {
            if (sec == null) return "";
            double s = sec.Value;
            if (double.IsNaN(s) || s < 0) return "";
            long t = (long)Math.Round(s);
            if (t < 60) return $"{t}s";
            if (t < 3600) return $"{t / 60}m {t % 60:00}s";
            return $"{t / 3600}h {(t % 3600) / 60:00}m";
        }

        public static string FmtRate(double? perSecond, string unit)
        {
            if (perSecond == null || perSecond.Value <= 0) return "";
            if (unit == "bytes" || string.IsNullOrEmpty(unit)) return HumanBytes((long)perSecond.Value) + "/s";
            return $"{perSecond.Value:0} {unit}/s";
        }
    }

    public class ProgressTracker
    {
        private readonly List<(string Phase, double W, double Pref)> _flow = new();
        private readonly Dictionary<string, double> _weights = new();
        private string _phase;
        private double? _phaseFraction;
        private double _overall;
        private double _extra;
        private double _curBase, _curWeight, _curPos;
        private object _completed, _total;
        private string _unit;
        private double? _rate, _eta;
        private object _nc, _nt;
        private bool _failed, _finished;
        private int? _exitCode;
        private string _error = "";
        private bool _cancelReq;

        public ProgressTracker(IEnumerable<(string, double)> flow)
        {
            double total = 0;
            foreach (var f in flow) total += f.Item2;
            if (total <= 0) total = 1;
            double pref = 0;
            foreach (var (p, w) in flow)
            {
                double wn = w / total;
                _flow.Add((p, wn, pref));
                _weights[p] = wn;
                pref += wn;
            }
        }

        private string Label
        {
            get
            {
                if (_exitCode == 131 && _finished) return "Verification paused — incomplete";
                if (_failed) return "Failed";
                if (_exitCode == 0 && _finished) return "Complete";
                if (_phase == null) return "Waiting for the engine...";
                return Prog.PhaseLabels.TryGetValue(_phase, out string l) ? l : _phase;
            }
        }

        private void Enter(string phase)
        {
            if (phase == _phase) return;
            if (!_weights.TryGetValue(phase, out double _))
            {
                _extra += 0.005;
                _curBase = _overall; _curWeight = 0.005;
                _curPos = Math.Min(0.99, _overall + _extra);
                _phase = phase; _phaseFraction = null;
                return;
            }
            bool found = false;
            foreach (var (p, wn, pref) in _flow)
            {
                if (p == phase && pref + wn > _overall + 1e-9)
                {
                    _curBase = pref; _curWeight = wn; _curPos = pref;
                    found = true; break;
                }
            }
            if (!found)
            {
                _extra += 0.005;
                _curBase = _overall; _curWeight = 0.005;
                _curPos = Math.Min(0.99, _overall + _extra);
            }
            _phase = phase; _phaseFraction = null;
        }

        private void Recompute()
        {
            if (_finished && _exitCode == 0) { _overall = 1.0; return; }
            if (_finished && _failed) return;
            double val = _curPos;
            if (_phaseFraction != null && _curWeight > 0)
                val = _curBase + _curWeight * _phaseFraction.Value;
            _overall = Math.Min(0.995, Math.Max(_overall, val));
        }

        public void OnEvent(JsonElement ev)
        {
            string type = ev.TryGetProperty("type", out var t) ? t.GetString() : null;
            if (!ev.TryGetProperty("data", out var d) || d.ValueKind != JsonValueKind.Object) return;
            if (type == "progress" || type == "heartbeat")
            {
                JsonElement pr = d.TryGetProperty("progress", out var p) && p.ValueKind == JsonValueKind.Object
                    ? p : default;
                if (pr.ValueKind == JsonValueKind.Object && pr.TryGetProperty("Phase", out var ph) && ph.ValueKind == JsonValueKind.String)
                    Enter(ph.GetString());
                double? frac = null;
                if (d.TryGetProperty("phasePercent", out var pct) && pct.ValueKind == JsonValueKind.Number)
                    frac = pct.GetDouble() / 100.0;
                object comp = pr.ValueKind == JsonValueKind.Object && pr.TryGetProperty("Completed", out var c) ? c.Clone() : null;
                object tot = pr.ValueKind == JsonValueKind.Object && pr.TryGetProperty("Total", out var tt) ? tt.Clone() : null;
                object nc = pr.ValueKind == JsonValueKind.Object && pr.TryGetProperty("NodesCompleted", out var n1) ? n1.Clone() : null;
                object nt = pr.ValueKind == JsonValueKind.Object && pr.TryGetProperty("NodesTotal", out var n2) ? n2.Clone() : null;
                _completed = comp; _total = tot; _nc = nc; _nt = nt;
                _unit = pr.ValueKind == JsonValueKind.Object && pr.TryGetProperty("Unit", out var u) && u.ValueKind == JsonValueKind.String ? u.GetString() : null;
                if (_phase == "copy-tree" && nc is JsonElement nce && nt is JsonElement nte
                    && nce.ValueKind == JsonValueKind.Number && nte.ValueKind == JsonValueKind.Number && nte.GetDouble() > 0)
                    frac = nce.GetDouble() / nte.GetDouble();
                else if (frac == null && comp is JsonElement ce && tot is JsonElement te
                         && ce.ValueKind == JsonValueKind.Number && te.ValueKind == JsonValueKind.Number && te.GetDouble() > 0)
                    frac = ce.GetDouble() / te.GetDouble();
                if (frac != null) _phaseFraction = Math.Max(0.0, Math.Min(1.0, frac.Value));
                _rate = d.TryGetProperty("unitsPerSecond", out var r) && r.ValueKind == JsonValueKind.Number ? r.GetDouble() : (double?)null;
                _eta = d.TryGetProperty("phaseEtaSeconds", out var e) && e.ValueKind == JsonValueKind.Number ? e.GetDouble() : (double?)null;
                if (d.TryGetProperty("cancellationRequested", out var cr) && cr.ValueKind == JsonValueKind.True)
                    _cancelReq = true;
                Recompute();
            }
            else if (type == "cancel-requested")
            {
                _cancelReq = true;
            }
            else if (type == "result" || type == "paused")
            {
                _exitCode = d.TryGetProperty("exitCode", out var ec) && ec.ValueKind == JsonValueKind.Number ? ec.GetInt32() : (int?)null;
                _finished = true;
                if (_exitCode == 0) { _phase = "complete"; _phaseFraction = 1.0; _overall = 1.0; }
                else if (type == "paused" && _exitCode == 131)
                {
                    // A durable verification pause is incomplete work, not success,
                    // an ordinary cancellation, or an engine failure.
                    _failed = false;
                    _phaseFraction = null;
                }
                else _failed = true;
                Recompute();
            }
            else if (type == "error")
            {
                _failed = true; _finished = true;
                _error = "Engine error (see log)";
                _phaseFraction = null;
            }
        }

        public ProgressSnapshot Snapshot()
        {
            var s = new ProgressSnapshot
            {
                Fraction = _overall,
                Label = Label,
                Phase = _phase,
                PhaseFraction = _phaseFraction,
                Completed = _completed,
                Total = _total,
                Unit = _unit,
                Rate = _rate,
                Eta = _eta,
                Failed = _failed,
                Finished = _finished,
                ExitCode = _exitCode,
                Error = _error,
                CancellationRequested = _cancelReq,
            };
            s.Detail = Describe(s, includeLabel: false);
            return s;
        }

        public static string Describe(ProgressSnapshot s, bool includeLabel = true)
        {
            var parts = new List<string>();
            if (includeLabel && !string.IsNullOrEmpty(s.Label)) parts.Add(s.Label);
            string unit = s.Unit ?? "";
            if (s.Completed is JsonElement ce && s.Total is JsonElement te
                && ce.ValueKind == JsonValueKind.Number && te.ValueKind == JsonValueKind.Number && te.GetDouble() > 0)
            {
                double c = ce.GetDouble(), t = te.GetDouble();
                if (unit == "bytes") parts.Add($"{Prog.HumanBytes((long)c)} / {Prog.HumanBytes((long)t)}");
                else parts.Add($"{c:0} / {t:0} {unit}".Trim());
            }
            if (s.Completed == null && s.Total == null)
            {
                // nodes only (copy-tree heartbeat without byte counters fully set)
            }
            // nodes are captured separately in fields below via reflection of JsonElements is awkward;
            // use stored values if numeric
            // (kept simple: nodes shown when present on tracker via DescribeFull)
            string rate = Prog.FmtRate(s.Rate, unit);
            if (rate.Length > 0) parts.Add(rate);
            string eta = Prog.FmtSeconds(s.Eta);
            if (eta.Length > 0) parts.Add($"ETA {eta}");
            if (s.PhaseFraction != null) parts.Add($"{s.PhaseFraction.Value * 100:0}% of phase");
            return string.Join(" · ", parts);
        }
    }

    public class MigrateStepTracker
    {
        private readonly ProgressTracker _plan = new(Prog.PlanFlow);
        private readonly ProgressTracker _run = new(Prog.RunFlow);
        private readonly ProgressTracker _verify = new(Prog.VerifyFlow);
        private readonly ProgressTracker _resume = new(Prog.ResumeVerifyFlow);
        private readonly bool _expectVerify;
        private string _current = "direct-plan";

        public MigrateStepTracker(bool expectVerify) { _expectVerify = expectVerify; }

        public void OnEvent(JsonElement ev)
        {
            string cmd = null;
            if (ev.TryGetProperty("command", out var c) && c.ValueKind == JsonValueKind.String) cmd = c.GetString();
            if (cmd == null && ev.TryGetProperty("type", out var terminalType) && terminalType.ValueKind == JsonValueKind.String)
            {
                string terminalKind = terminalType.GetString();
                bool result131 = terminalKind == "result"
                    && ev.TryGetProperty("data", out var terminalData)
                    && terminalData.ValueKind == JsonValueKind.Object
                    && terminalData.TryGetProperty("exitCode", out var terminalExit)
                    && terminalExit.ValueKind == JsonValueKind.Number
                    && terminalExit.GetInt32() == 131;
                // Native resume terminal events can omit command entirely.
                if (terminalKind == "paused" || result131) cmd = "direct-resume-verification";
            }
            cmd = cmd ?? _current;
            _current = cmd;
            ProgressTracker t = cmd == "direct-plan" ? _plan
                : cmd == "direct-run" ? _run
                : cmd == "direct-verify" ? _verify
                : cmd == "direct-resume-verification" ? _resume : null;
            t?.OnEvent(ev);
        }

        public double Fraction
        {
            get
            {
                if (_current == "direct-resume-verification") return _resume.Snapshot().Fraction;
                double planW = 12, runW = 720, verW = _expectVerify ? 260 : 0;
                double tot = planW + runW + verW;
                double f = (planW * _plan.Snapshot().Fraction + runW * _run.Snapshot().Fraction) / tot;
                if (_expectVerify) f += verW * _verify.Snapshot().Fraction / tot;
                return Math.Max(0.0, Math.Min(1.0, f));
            }
        }

        public ProgressSnapshot Snapshot()
        {
            ProgressTracker t = _current == "direct-plan" ? _plan
                : _current == "direct-verify" ? _verify
                : _current == "direct-resume-verification" ? _resume : _run;
            var s = t.Snapshot();
            s.Fraction = Fraction;
            string cmdLabel = _current == "direct-plan" ? "Plan"
                : _current == "direct-verify" ? "Verify"
                : _current == "direct-resume-verification" ? "Resume verification" : "Migrate";
            if (!string.IsNullOrEmpty(s.Label)) s.Label = $"{cmdLabel}: {s.Label}";
            s.CancellationRequested = _plan.Snapshot().CancellationRequested || _run.Snapshot().CancellationRequested
                || _verify.Snapshot().CancellationRequested || _resume.Snapshot().CancellationRequested;
            return s;
        }
    }

    // ---------- text progress for non-engine steps ----------
    public class TransferTextProgress
    {
        private static readonly Regex GbLine = new(@"^\s*([0-9]+(?:\.[0-9]+)?)\s*GB\s*/\s*([0-9]+(?:\.[0-9]+)?)\s*GB\s+\(([0-9]+(?:\.[0-9]+)?)\s*MB/s avg\)");
        private static readonly Regex SizeParen = new(@"\(([0-9]+(?:\.[0-9]+)?) GB\)");
        private static readonly Regex ResumeRe = new(@"\[resume at ([0-9]+(?:\.[0-9]+)?) GB\]");
        public double? Fraction { get; private set; }
        public string Label { get; private set; }
        public string Detail { get; private set; } = "";
        private double? _totalGb;
        private readonly string _kind;
        public TransferTextProgress(string kind)
        {
            _kind = kind;
            Label = kind switch
            {
                "capture-raw" => "Capturing disk to a raw image",
                "capture-decrypt" => "Capturing and decrypting disk",
                "decrypt-image" => "Decrypting image",
                _ => "Transferring",
            };
        }
        public void Feed(string line)
        {
            string head = line.Trim();
            if (_kind.StartsWith("capture") && head.StartsWith("Capturing disk"))
            {
                Match m = SizeParen.Match(head);
                if (m.Success && double.TryParse(m.Groups[1].Value, out double tot)) _totalGb = tot;
                Match r = ResumeRe.Match(head);
                if (r.Success && _totalGb != null && double.TryParse(r.Groups[1].Value, out double done))
                {
                    Fraction = Math.Max(0, Math.Min(1, done / _totalGb.Value));
                    Detail = $"resuming at {done:0.00} GB of {_totalGb.Value:0.00} GB";
                }
            }
            else if (_kind == "decrypt-image" && head.StartsWith("Decrypting"))
            {
                Match m = SizeParen.Match(head);
                if (m.Success && double.TryParse(m.Groups[1].Value, out double tot)) { _totalGb = tot; Fraction = 0; }
            }
            Match gb = GbLine.Match(line);
            if (gb.Success)
            {
                double done = double.Parse(gb.Groups[1].Value), total = double.Parse(gb.Groups[2].Value), rate = double.Parse(gb.Groups[3].Value);
                _totalGb = total;
                Fraction = total > 0 ? Math.Max(0, Math.Min(1, done / total)) : null;
                Detail = $"{done:0.00} GB / {total:0.00} GB · {rate:0.0} MB/s";
            }
            else if (head.StartsWith("Capture complete") || head.StartsWith("Decrypt complete"))
            {
                Fraction = 1.0; Label = "Complete"; Detail = "";
            }
            else if (head.StartsWith("decrypt:")) Detail = head;
        }
        public ProgressSnapshot Snapshot() => new()
        {
            Fraction = Fraction ?? 0,
            Label = Label,
            Detail = Detail,
            PhaseFraction = Fraction,
            Finished = Fraction == 1.0,
        };
    }

    public class PrepareTextProgress
    {
        private static readonly (string Needle, double Frac, string Label)[] Stages =
        {
            ("building cylinder groups", 0.03, "Building cylinder-group templates"),
            ("writing partition table", 0.08, "Writing PS3 partition table"),
            ("writing superblock", 0.12, "Writing superblock, summary table and root directory"),
            ("cylinder-group headers", 0.70, "Writing cylinder groups, backup superblocks and inode tables"),
            ("copying VFLASH", 0.78, "Copying VFLASH (256 MB)"),
            ("copying CACHE", 0.98, "Copying CACHE (~2 GB)"),
            ("target flushed", 0.99, "Flushing target"),
            ("Verify: kind=", 0.995, "Verifying formatted destination"),
            ("Format complete", 1.0, "Format complete"),
            ("Destination is now PS3-formatted", 1.0, "Format complete"),
        };
        public double Fraction { get; private set; }
        public string Label { get; private set; } = "Preparing format...";
        public string Detail { get; private set; } = "";
        private int _stage = -1;
        public void Feed(string line)
        {
            string s = line.Trim();
            for (int i = 0; i < Stages.Length; i++)
            {
                if (s.Contains(Stages[i].Needle) && i >= _stage)
                {
                    _stage = i;
                    Fraction = Math.Max(Fraction, Stages[i].Frac);
                    Label = Stages[i].Label;
                    if (Stages[i].Needle == "cylinder-group headers")
                    {
                        Match m = Regex.Match(s, @"writing (\d+) cylinder-group headers");
                        if (m.Success) Detail = $"{m.Groups[1].Value} cylinder groups";
                    }
                    else if (Stages[i].Needle == "copying CACHE")
                        Detail = "~2 GB from the source (raw for NAND, re-encrypted for NOR)";
                    break;
                }
            }
            if (s.StartsWith("Formatting ")) Label = "Formatting target as PS3";
        }
        public ProgressSnapshot Snapshot() => new()
        {
            Fraction = Fraction, Label = Label, Detail = Detail, PhaseFraction = Fraction,
            Finished = Fraction >= 1.0,
        };
    }

    public class AuditTextProgress
    {
        public double Fraction { get; private set; }
        public string Label { get; private set; } = "Reading superblock...";
        public string Detail { get; private set; } = "";
        private long? _ncg;
        public void Feed(string line)
        {
            string s = line.Trim();
            Match m = Regex.Match(s, @"SB: magic\b.*?\bncg (\d+)");
            if (m.Success)
            {
                _ncg = long.Parse(m.Groups[1].Value);
                Fraction = Math.Max(Fraction, 0.02);
                Label = "Scanning cylinder-group headers, bitmaps and cluster maps";
                return;
            }
            m = Regex.Match(s, @"^cg scan (\d+) elapsed ([0-9.]+)");
            if (m.Success && _ncg is long ncg && ncg > 0)
            {
                long i = long.Parse(m.Groups[1].Value);
                Fraction = Math.Max(Fraction, Math.Min(0.75, 0.75 * Math.Min(1.0, (i + 1) / (double)ncg)));
                Detail = $"{i:N0} / {ncg:N0} groups · {m.Groups[2].Value}s elapsed";
                return;
            }
            if (s.StartsWith("CG scan done")) Soft(0.78, "Loading allocated inodes...");
            else if (s.StartsWith("inodes loaded")) Soft(0.82, "Walking directory tree (orphans, link counts)...");
            else if (s.StartsWith("dirs walked")) Soft(0.96, "Checking link counts");
            else if (s.StartsWith("link-count mismatches")) Soft(0.99, "Finishing audit report");
            else if (s.StartsWith("PREBOOT AUDIT:"))
            {
                string v = s.Contains(":") ? s.Substring(s.IndexOf(':') + 1).Trim() : "?";
                Fraction = 1.0; Label = $"Pre-boot audit: {v}"; Detail = "";
            }
        }
        private void Soft(double f, string label) { Fraction = Math.Max(Fraction, f); Label = label; Detail = ""; }
        public ProgressSnapshot Snapshot() => new()
        {
            Fraction = Fraction, Label = Label, Detail = Detail, PhaseFraction = Fraction,
            Finished = Fraction >= 1.0,
        };
    }

    // ---------- settings / paths ----------
    public class AppSettings
    {
        public string Src { get; set; } = "";
        public string Base { get; set; } = "";
        public string Key { get; set; } = "";
        public string Reg { get; set; } = "";
        public string Crypto { get; set; } = "auto";
        public string SourceMode { get; set; } = "image";
        public string TargetSerial { get; set; } = "";
        public string SourceSerial { get; set; } = "";
        public string BackupSerial { get; set; } = "";
        public bool Verify { get; set; } = true;
        public bool Audit { get; set; } = true;
        public bool Force { get; set; } = true;
        public bool BackupDecrypt { get; set; }
    }

    public static class Helper
    {
        public static string PythonExe()
        {
            // Every candidate must actually run Python 3.10+ and import cryptography.
            // Backends use -I and clear Python startup environment variables, so elevated
            // runs ignore user-site and PYTHONHOME/PYTHONPATH state while retaining the
            // interpreter's system packages. Residual deployment risk: if a less-trusted
            // user can write the app/interpreter tree, that code still runs when another
            // account elevates it. Install both in an administrator-controlled tree; an
            // in-place ACL rewrite is deliberately outside this front-end's scope.
            string env = Environment.GetEnvironmentVariable("PS3_PYTHON");
            if (!string.IsNullOrWhiteSpace(env))
            {
                if (File.Exists(env) && ProbePython(env, false, out _)) return env;
                throw new InvalidOperationException("PS3_PYTHON does not point to Python 3.10+ with cryptography installed.");
            }
            var candidates = new List<string>();
            string onPath = FindOnPath("python.exe");
            if (onPath != null) candidates.Add(onPath);
            foreach (string root in new[] { @"C:\", Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Python") })
            {
                try
                {
                    if (!Directory.Exists(root)) continue;
                    foreach (string dir in Directory.GetDirectories(root, "Python3*"))
                        candidates.Add(Path.Combine(dir, "python.exe"));
                }
                catch { }
            }
            foreach (string candidate in candidates)
                if (File.Exists(candidate) && ProbePython(candidate, false, out _)) return candidate;
            string py = FindOnPath("py.exe");
            if (py != null && ProbePython(py, true, out _)) return py;
            throw new InvalidOperationException("Python 3.10+ with cryptography was not found. Run setup.bat, install requirements.txt, or set PS3_PYTHON to a suitable python.exe.");
        }

        private static bool ProbePython(string exe, bool launcher, out string description)
        {
            description = "";
            try
            {
                var psi = new ProcessStartInfo(exe)
                {
                    UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true,
                    CreateNoWindow = true,
                };
                if (launcher) psi.ArgumentList.Add("-3");
                psi.ArgumentList.Add("-I");
                psi.Environment.Remove("PYTHONHOME");
                psi.Environment.Remove("PYTHONPATH");
                psi.Environment.Remove("PYTHONSTARTUP");
                psi.ArgumentList.Add("-c");
                psi.ArgumentList.Add("import sys; assert sys.version_info >= (3,10), 'Python 3.10+ required'; import cryptography; print(f'Python {sys.version.split()[0]} / cryptography {cryptography.__version__}')");
                using var p = Process.Start(psi);
                var stdout = p.StandardOutput.ReadToEndAsync();
                var stderr = p.StandardError.ReadToEndAsync();
                if (!p.WaitForExit(10000))
                {
                    try { p.Kill(true); p.WaitForExit(); } catch { }
                    try { Task.WaitAll(new Task[] { stdout, stderr }, 5000); } catch { }
                    return false;
                }
                Task.WaitAll(stdout, stderr);
                if (p.ExitCode != 0) return false;
                description = stdout.Result.Trim();
                return description.Length > 0;
            }
            catch { return false; }
        }

        public static string PythonEnvironmentDescription()
        {
            try
            {
                string py = PythonExe();
                bool launcher = Path.GetFileName(py).Equals("py.exe", StringComparison.OrdinalIgnoreCase);
                return ProbePython(py, launcher, out string description)
                    ? $"{description} (verified)" : "Python environment check failed";
            }
            catch (Exception ex) { return ex.Message; }
        }
        public static string FindOnPath(string file)
        {
            string pathVar = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string dir in pathVar.Split(';'))
            {
                if (string.IsNullOrWhiteSpace(dir)) continue;
                string cand = Path.Combine(dir.Trim(), file);
                try { if (File.Exists(cand)) return cand; } catch { }
            }
            return null;
        }
        public static bool IsAdmin()
        {
            try
            {
                using var id = System.Security.Principal.WindowsIdentity.GetCurrent();
                return new System.Security.Principal.WindowsPrincipal(id).IsInRole(
                    System.Security.Principal.WindowsBuiltInRole.Administrator);
            }
            catch { return false; }
        }
        public static (string Path, string Verb, string Args) CurrentProcessStartInfo()
        {
            string exe = Environment.ProcessPath ?? Process.GetCurrentProcess().MainModule?.FileName ?? "";
            return (exe, "runas", "");
        }
        public static string QuoteArg(string a)
        {
            if (string.IsNullOrEmpty(a)) return "\"\"";
            if (a.IndexOfAny(new[] { ' ', '"', '\t' }) < 0) return a;
            return "\"" + a.Replace("\"", "\\\"") + "\"";
        }
        public static DirectoryInfo ResolveJournalDir(string path)
        {
            if (string.IsNullOrWhiteSpace(path)) return null;
            string p = path.Trim();
            var cands = new[] { p, Path.Combine(p, "journal"), Path.Combine(p, "migrate", "journal") };
            foreach (string c in cands)
            {
                try
                {
                    var d = new DirectoryInfo(c);
                    if (!d.Exists) continue;
                    if (d.Name.Equals("journal", StringComparison.OrdinalIgnoreCase)
                        || File.Exists(Path.Combine(c, "state.json")))
                        return d;
                }
                catch { }
            }
            return null;
        }
        public static bool SessionLooksLikeMigrate(DirectoryInfo sess)
        {
            return File.Exists(Path.Combine(sess.FullName, "migrate", "copy.ndjson"))
                || Directory.Exists(Path.Combine(sess.FullName, "migrate"));
        }
    }

    public class HistoryRow
    {
        public string When { get; set; } = "";
        public string Kind { get; set; } = "";
        public string Status { get; set; } = "";
        public string Detail { get; set; } = "";
        public string Path { get; set; } = "";
    }
}
