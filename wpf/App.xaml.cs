// SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
// PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
using System;
using System.Threading;
using System.Windows;

namespace PS3DriveMigratorWpf
{
    public partial class App : Application
    {
        private const string SingleInstanceMutexName = @"Global\PS3DriveMigratorToolkit.SingleInstance";
        private static Mutex _singleInstanceMutex;
        private static bool _ownsSingleInstanceMutex;

        public static bool ShotMode { get; private set; }

        protected override void OnStartup(StartupEventArgs e)
        {
            base.OnStartup(e);
            // --shot <dir>: render screenshots then exit (Development builds only).
            // Release builds deliberately ignore this argument so screenshots containing
            // sensitive paths cannot be enabled accidentally in production.
            string shotDir = null;
#if DEVELOPMENT
            for (int i = 0; i < e.Args.Length - 1; i++)
            {
                if (e.Args[i] == "--shot") { ShotMode = true; shotDir = e.Args[i + 1]; break; }
            }
#endif
            // The controlled Development screenshot runner may coexist with a normal
            // instance; every normal/elevated instance shares the machine-wide mutex.
            if (!ShotMode && !TryAcquireSingleInstance())
            {
                MessageBox.Show("PS3 Drive Migrator Toolkit is already running in another session.",
                    "PS3 Drive Migrator Toolkit", MessageBoxButton.OK, MessageBoxImage.Information);
                Shutdown();
                return;
            }
            var w = new MainWindow();
            MainWindow = w;
            w.WindowState = WindowState.Maximized;
            w.Show();
            if (ShotMode && shotDir != null)
            {
                w.UpdateLayout();
                var helper = new ShotHelper(w, shotDir);
                helper.Run();
            }
        }

        private static bool TryAcquireSingleInstance()
        {
            try
            {
                _singleInstanceMutex = new Mutex(true, SingleInstanceMutexName, out bool createdNew);
                _ownsSingleInstanceMutex = createdNew;
                if (createdNew) return true;
                _singleInstanceMutex.Dispose();
                _singleInstanceMutex = null;
                return false;
            }
            catch (Exception ex)
            {
                MessageBox.Show("Could not acquire the application single-instance lock: " + ex.Message,
                    "PS3 Drive Migrator Toolkit", MessageBoxButton.OK, MessageBoxImage.Error);
                return false;
            }
        }

        // Elevation starts the replacement process before this window closes. Release
        // our lock during that explicit handoff so the elevated process can start.
        internal static void ReleaseSingleInstanceForElevation()
        {
            if (_singleInstanceMutex == null) return;
            try { if (_ownsSingleInstanceMutex) _singleInstanceMutex.ReleaseMutex(); } catch { }
            _singleInstanceMutex.Dispose();
            _singleInstanceMutex = null;
            _ownsSingleInstanceMutex = false;
        }

        internal static bool RestoreSingleInstanceAfterFailedElevation() => TryAcquireSingleInstance();

        protected override void OnExit(ExitEventArgs e)
        {
            ReleaseSingleInstanceForElevation();
            base.OnExit(e);
        }
    }
}
