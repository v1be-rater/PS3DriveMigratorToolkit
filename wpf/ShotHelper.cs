// SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
// PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
using System;
using System.IO;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace PS3DriveMigratorWpf
{
    public class ShotHelper
    {
        private readonly Window _w;
        private readonly string _outDir;
        private TabControl _tabs;

        public ShotHelper(Window w, string outDir) { _w = w; _outDir = outDir; }

        public async void Run()
        {
            try { Directory.CreateDirectory(_outDir); } catch { }
            _w.Dispatcher.Invoke(() =>
            {
                _tabs = FindChild<TabControl>(_w);
                _w.UpdateLayout();
            });
            await Task.Delay(6500);
            Snap(Path.Combine(_outDir, "wpf_migrate.png"));
            SetTab(1);
            await Task.Delay(900);
            Snap(Path.Combine(_outDir, "wpf_backup.png"));
            SetTab(2);
            if (Environment.GetEnvironmentVariable("PS3_SHOT_LIVE") == "1")
            {
                bool ok = await ((MainWindow)_w).RunLiveShotSmoke();
                if (!ok) throw new InvalidOperationException("Live Browser read-only GUI smoke test failed.");
                await Task.Delay(900);
                Snap(Path.Combine(_outDir, "wpf_live_readonly.png"));
                _w.Dispatcher.Invoke(() => ((MainWindow)_w).LiveDetailsTabs.SelectedIndex = 0);
                await Task.Delay(300);
                Snap(Path.Combine(_outDir, "wpf_live_details.png"));
            }
            else
            {
                await Task.Delay(900);
                Snap(Path.Combine(_outDir, "wpf_live.png"));
            }
            SetTab(3);
            await Task.Delay(900);
            Snap(Path.Combine(_outDir, "wpf_tools.png"));
            Application.Current.Shutdown();
        }

        private static T FindChild<T>(DependencyObject parent) where T : DependencyObject
        {
            int count = VisualTreeHelper.GetChildrenCount(parent);
            for (int i = 0; i < count; i++)
            {
                var child = VisualTreeHelper.GetChild(parent, i);
                if (child is T hit) return hit;
                var deeper = FindChild<T>(child);
                if (deeper != null) return deeper;
            }
            return null;
        }

        private void SetTab(int idx)
        {
            _w.Dispatcher.Invoke(() =>
            {
                if (_tabs != null && idx < _tabs.Items.Count) _tabs.SelectedIndex = idx;
                _w.UpdateLayout();
            });
        }

        private void Snap(string path)
        {
            _w.Dispatcher.Invoke(() =>
            {
                _w.UpdateLayout();
                double dpiX = 1.0, dpiY = 1.0;
                var src = PresentationSource.FromVisual(_w);
                if (src?.CompositionTarget != null)
                {
                    dpiX = src.CompositionTarget.TransformToDevice.M11;
                    dpiY = src.CompositionTarget.TransformToDevice.M22;
                }
                int width = (int)Math.Round(_w.ActualWidth * dpiX);
                int height = (int)Math.Round(_w.ActualHeight * dpiY);
                if (width <= 0 || height <= 0) return;
                var bmp = new RenderTargetBitmap(width, height, 96 * dpiX, 96 * dpiY, PixelFormats.Pbgra32);
                bmp.Render(_w);
                var enc = new PngBitmapEncoder();
                enc.Frames.Add(BitmapFrame.Create(bmp));
                using (var fs = File.Create(path)) enc.Save(fs);
                Console.WriteLine("saved " + path);
            });
        }
    }
}
