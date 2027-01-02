using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Resonix")]
[assembly: AssemblyDescription("Resonix Audio Suite Desktop Launcher")]
[assembly: AssemblyCompany("Codingin02")]
[assembly: AssemblyProduct("Resonix")]
[assembly: AssemblyVersion("6.0.0.0")]
[assembly: AssemblyFileVersion("6.0.0.0")]

namespace ResonixLauncher
{
    internal static class Program
    {
        private const string MutexName = "Local\\ResonixDesktopGUI_v6";
        private const int SW_RESTORE = 9;

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern IntPtr FindWindow(string lpClassName, string lpWindowName);

        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        private static string QuoteArg(string arg)
        {
            if (string.IsNullOrEmpty(arg)) return "\"\"";
            if (arg.IndexOf(' ') < 0 && arg.IndexOf('\t') < 0 && arg.IndexOf('"') < 0)
                return arg;
            return "\"" + arg.Replace("\"", "\\\"") + "\"";
        }

        private static string FindPython(string baseDir, string exeName)
        {
            string localBundled = Path.Combine(baseDir, "python", exeName);
            if (File.Exists(localBundled)) return localBundled;

            string default314 = Path.Combine(@"C:\Python314", exeName);
            if (File.Exists(default314)) return default314;

            RegistryKey[] roots = new RegistryKey[] { Registry.CurrentUser, Registry.LocalMachine };
            foreach (RegistryKey root in roots)
            {
                try
                {
                    using (RegistryKey core = root.OpenSubKey(@"SOFTWARE\Python\PythonCore"))
                    {
                        if (core == null) continue;
                        string[] vers = core.GetSubKeyNames();
                        Array.Sort(vers);
                        Array.Reverse(vers);
                        foreach (string ver in vers)
                        {
                            using (RegistryKey ip = core.OpenSubKey(ver + @"\InstallPath"))
                            {
                                if (ip == null) continue;
                                object dirObj = ip.GetValue(null);
                                if (dirObj == null) continue;
                                string cand = Path.Combine(dirObj.ToString(), exeName);
                                if (File.Exists(cand)) return cand;
                            }
                        }
                    }
                }
                catch { }
            }

            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string part in pathEnv.Split(';'))
            {
                string trimmed = part.Trim();
                if (trimmed.Length == 0) continue;
                try
                {
                    string cand = Path.Combine(trimmed, exeName);
                    if (File.Exists(cand)) return cand;
                }
                catch { }
            }

            string fallback = exeName.Equals("pythonw.exe", StringComparison.OrdinalIgnoreCase) ? "pyw.exe" : "py.exe";
            foreach (string part in pathEnv.Split(';'))
            {
                string trimmed = part.Trim();
                if (trimmed.Length == 0) continue;
                try
                {
                    string cand = Path.Combine(trimmed, fallback);
                    if (File.Exists(cand)) return cand;
                }
                catch { }
            }

            return null;
        }

        private static bool HasArg(string[] args, string target)
        {
            foreach (string a in args)
            {
                if (string.Equals(a, target, StringComparison.OrdinalIgnoreCase))
                    return true;
            }
            return false;
        }

        [STAThread]
        private static int Main(string[] args)
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            bool cliMode = HasArg(args, "--cli");
            bool captureMode = HasArg(args, "--capture-tabs");

            if (cliMode)
            {
                string py = FindPython(baseDir, "python.exe");
                if (py == null)
                {
                    MessageBox.Show("Python 3 tidak ditemukan di komputer ini.", "Resonix", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return 1;
                }
                string cliScript = Path.Combine(baseDir, "scripts", "resonix_cli.py");
                ProcessStartInfo psiCli = new ProcessStartInfo();
                psiCli.FileName = py;
                psiCli.Arguments = QuoteArg(cliScript);
                psiCli.WorkingDirectory = baseDir;
                psiCli.UseShellExecute = true;
                Process.Start(psiCli);
                return 0;
            }

            Mutex mutex = null;
            bool createdNew = false;
            if (!captureMode)
            {
                mutex = new Mutex(true, MutexName, out createdNew);
                if (!createdNew)
                {
                    IntPtr existing = FindWindow(null, "Resonix");
                    if (existing != IntPtr.Zero)
                    {
                        if (IsIconic(existing)) ShowWindow(existing, SW_RESTORE);
                        SetForegroundWindow(existing);
                    }
                    return 0;
                }
            }

            try
            {
                string pyw = FindPython(baseDir, "pythonw.exe");
                if (pyw == null)
                {
                    DialogResult dr = MessageBox.Show(
                        "Python 3 belum terpasang di komputer ini.\n\nApakah Anda ingin memasang Python 3.14 melalui winget sekarang?",
                        "Resonix - Komponen Diperlukan",
                        MessageBoxButtons.YesNo,
                        MessageBoxIcon.Warning);
                    if (dr == DialogResult.Yes)
                    {
                        ProcessStartInfo psiInst = new ProcessStartInfo();
                        psiInst.FileName = "cmd.exe";
                        psiInst.Arguments = "/k winget install --id Python.Python.3.14 -e --accept-package-agreements --accept-source-agreements";
                        psiInst.UseShellExecute = true;
                        Process.Start(psiInst);
                    }
                    return 1;
                }

                string guiScript = Path.Combine(baseDir, "scripts", "resonix_gui.py");
                if (!File.Exists(guiScript))
                {
                    MessageBox.Show("File GUI tidak ditemukan:\n" + guiScript, "Resonix", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return 1;
                }

                string extraArgs = "";
                for (int i = 0; i < args.Length; i++)
                {
                    extraArgs += " " + QuoteArg(args[i]);
                }

                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = pyw;
                psi.Arguments = QuoteArg(guiScript) + extraArgs;
                psi.WorkingDirectory = baseDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                Process.Start(psi);
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show("Gagal menjalankan Resonix:\n" + ex.Message, "Resonix", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            finally
            {
                if (mutex != null)
                {
                    if (createdNew)
                    {
                        try { mutex.ReleaseMutex(); } catch { }
                    }
                    mutex.Dispose();
                }
            }
        }
    }
}
