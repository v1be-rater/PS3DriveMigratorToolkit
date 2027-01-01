// SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
// PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;

namespace PS3DriveMigratorWpf
{
    // A kill-on-close Job Object makes every descendant of a worker die with the
    // worker, including the native migration engine spawned by Python.
    internal sealed class ProcessJob : IDisposable
    {
        private const uint JobObjectLimitKillOnJobClose = 0x00002000;
        private const int JobObjectExtendedLimitInformation = 9;
        private IntPtr _handle;

        public ProcessJob()
        {
            _handle = CreateJobObject(IntPtr.Zero, null);
            if (_handle == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
            try
            {
                var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
                info.BasicLimitInformation.LimitFlags = JobObjectLimitKillOnJobClose;
                int length = Marshal.SizeOf<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>();
                IntPtr buffer = Marshal.AllocHGlobal(length);
                try
                {
                    Marshal.StructureToPtr(info, buffer, false);
                    if (!SetInformationJobObject(_handle, JobObjectExtendedLimitInformation, buffer, (uint)length))
                        throw new Win32Exception(Marshal.GetLastWin32Error());
                }
                finally { Marshal.FreeHGlobal(buffer); }
            }
            catch
            {
                Dispose();
                throw;
            }
        }

        public void Assign(Process process)
        {
            if (process == null) throw new ArgumentNullException(nameof(process));
            if (_handle == IntPtr.Zero) throw new ObjectDisposedException(nameof(ProcessJob));
            if (!AssignProcessToJobObject(_handle, process.Handle))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Could not assign the child process to its Job Object.");
        }

        public void TerminateTree(Process process)
        {
            try
            {
                if (_handle != IntPtr.Zero && !TerminateJobObject(_handle, 130))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            catch
            {
                // Keep a tree-kill fallback for an already-closed/invalid job handle.
                try { if (process != null && !process.HasExited) process.Kill(true); } catch { }
            }
            // Do not let the UI report completion until the parent has actually exited.
            // Draining redirected stdout/stderr also waits for descendants holding them.
            try { process?.WaitForExit(); } catch { }
        }

        public void Dispose()
        {
            IntPtr handle = InterlockedExchangeZero();
            if (handle != IntPtr.Zero) CloseHandle(handle);
            GC.SuppressFinalize(this);
        }

        private IntPtr InterlockedExchangeZero()
        {
            IntPtr old;
            lock (this) { old = _handle; _handle = IntPtr.Zero; }
            return old;
        }

        ~ProcessJob()
        {
            IntPtr handle = InterlockedExchangeZero();
            if (handle != IntPtr.Zero) CloseHandle(handle);
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
        {
            public long PerProcessUserTimeLimit;
            public long PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize;
            public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass;
            public uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct IO_COUNTERS
        {
            public ulong ReadOperationCount;
            public ulong WriteOperationCount;
            public ulong OtherOperationCount;
            public ulong ReadTransferCount;
            public ulong WriteTransferCount;
            public ulong OtherTransferCount;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
            public IO_COUNTERS IoInfo;
            public UIntPtr ProcessMemoryLimit;
            public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed;
            public UIntPtr PeakJobMemoryUsed;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr CreateJobObject(IntPtr jobAttributes, string name);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(IntPtr job, int infoClass, IntPtr info, uint infoLength);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool TerminateJobObject(IntPtr job, uint exitCode);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr handle);
    }
}
