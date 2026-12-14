using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("SOLASO Merchant Scanner")]
[assembly: AssemblyProduct("SOLASO Merchant Scanner")]
[assembly: AssemblyVersion("1.1.0.0")]

internal static class Launcher
{
    [DllImport("kernel32.dll")]
    private static extern IntPtr GetConsoleWindow();

    [DllImport("kernel32.dll")]
    private static extern uint GetConsoleProcessList(uint[] processes, uint count);

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr handle, int command);

    [STAThread]
    private static int Main(string[] args)
    {
        bool automatic = args.Length == 0;
        if (automatic && GetConsoleProcessList(new uint[2], 2) == 1)
            ShowWindow(GetConsoleWindow(), 0);

        string root = AppDomain.CurrentDomain.BaseDirectory;
        string logPath;
        try
        {
            logPath = CreateLog(root);
        }
        catch (Exception error)
        {
            MessageBox.Show("Không tạo được nhật ký SOLASO. " + error.Message, "SOLASO",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }

        do
        {
            string reason;
            int result = Run(root, automatic ? new[] { "desktop" } : args, logPath, automatic, out reason);
            if (result == 0 || !automatic)
                return result;
            if (!RetryDialog(reason, logPath))
                return result;
        } while (true);
    }

    private static string CreateLog(string root)
    {
        string name = "launcher-" + DateTime.Now.ToString("yyyyMMdd-HHmmss-fff") + "-" +
                      Process.GetCurrentProcess().Id + ".log";
        try
        {
            return TouchLog(Path.Combine(root, "Logs"), name);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        return TouchLog(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                     "SOLASO", "Logs"), name);
    }

    private static string TouchLog(string folder, string name)
    {
        Directory.CreateDirectory(folder);
        string path = Path.Combine(folder, name);
        using (File.Open(path, FileMode.CreateNew)) { }
        return path;
    }

    private static int Run(string root, string[] args, string logPath, bool automatic, out string reason)
    {
        reason = "";
        try
        {
            using (var log = new StreamWriter(logPath, true, Encoding.UTF8))
            {
                log.AutoFlush = true;
                try
                {
                    log.WriteLine("Startup={0:o} EXE={1} LauncherPID={2}", DateTimeOffset.Now,
                        Assembly.GetExecutingAssembly().Location, Process.GetCurrentProcess().Id);
                    string entry = Path.Combine(root, "System", "App", "launcher.py");
                    var start = new ProcessStartInfo {
                        FileName = Path.Combine(root, "System", "Python", "python.exe"),
                        Arguments = "-B \"" + entry + "\"",
                        WorkingDirectory = root,
                        UseShellExecute = false,
                        CreateNoWindow = automatic,
                        RedirectStandardOutput = true,
                        RedirectStandardError = true,
                        StandardOutputEncoding = Encoding.UTF8,
                        StandardErrorEncoding = Encoding.UTF8
                    };
                    foreach (string arg in args)
                    {
                        if (!System.Text.RegularExpressions.Regex.IsMatch(arg, "^[a-z-]+$"))
                            throw new ArgumentException("Tham số không hợp lệ.");
                        start.Arguments += " " + arg;
                    }
                    log.WriteLine("Runtime={0}\nLauncher entry={1}\nApp entry={2}\nCWD={3}\nCommand={0} {4}",
                        start.FileName, entry, Path.Combine(root, "System", "App", "app.py"), root, start.Arguments);
                    if (args.Length == 1 && args[0] == "menu")
                    {
                        start.RedirectStandardOutput = false;
                        start.RedirectStandardError = false;
                        start.StandardOutputEncoding = null;
                        start.StandardErrorEncoding = null;
                    }
                    using (Process child = Process.Start(start))
                    {
                        log.WriteLine("PythonPID={0}", child.Id);
                        if (!start.RedirectStandardOutput)
                        {
                            child.WaitForExit();
                            log.WriteLine("ExitCode={0}", child.ExitCode);
                            return child.ExitCode;
                        }
                        var output = child.StandardOutput.ReadToEndAsync();
                        var errors = child.StandardError.ReadToEndAsync();
                        child.WaitForExit();
                        log.WriteLine("ExitCode={0}\nSTDOUT\n{1}\nSTDERR\n{2}",
                            child.ExitCode, output.Result, errors.Result);
                        if (!automatic)
                        {
                            WriteConsole(output.Result, errors.Result);
                        }
                        reason = errors.Result.Trim().Split('\n')[0].Trim();
                        if (reason.Length == 0)
                            reason = "Python thoát với mã " + child.ExitCode + ".";
                        return child.ExitCode;
                    }
                }
                catch (Exception error)
                {
                    log.WriteLine("ExitCode=1\n{0}", error);
                    reason = error.Message;
                    if (!automatic) WriteConsole("", reason + Environment.NewLine);
                    return 1;
                }
            }
        }
        catch (Exception error)
        {
            reason = error.Message;
            if (!automatic) WriteConsole("", reason + Environment.NewLine);
            return 1;
        }
    }

    private static void WriteConsole(string output, string error)
    {
        try
        {
            using (var stdout = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false), 1024, true))
            using (var stderr = new StreamWriter(Console.OpenStandardError(), new UTF8Encoding(false), 1024, true))
            {
                stdout.Write(output);
                stderr.Write(error);
            }
        }
        catch (IOException) { }
    }

    private static bool RetryDialog(string reason, string logPath)
    {
        using (var form = new Form())
        {
            form.Text = "SOLASO — Không mở được ứng dụng";
            form.StartPosition = FormStartPosition.CenterScreen;
            form.ClientSize = new Size(610, 240);
            form.MinimizeBox = false;
            form.MaximizeBox = false;
            var details = new TextBox { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
                Text = reason + "\r\n\r\nNhật ký: " + logPath, Bounds = new Rectangle(16, 16, 578, 166) };
            var logs = new Button { Text = "Mở nhật ký", Bounds = new Rectangle(220, 195, 115, 29) };
            logs.Click += delegate
            {
                try { Process.Start("explorer.exe", "/select,\"" + logPath + "\""); }
                catch (Exception error) { MessageBox.Show(form, error.Message, "SOLASO"); }
            };
            var retry = new Button { Text = "Thử lại", DialogResult = DialogResult.Retry,
                Bounds = new Rectangle(349, 195, 115, 29) };
            var close = new Button { Text = "Đóng", DialogResult = DialogResult.Cancel,
                Bounds = new Rectangle(478, 195, 115, 29) };
            form.Controls.AddRange(new Control[] { details, logs, retry, close });
            form.AcceptButton = retry;
            form.CancelButton = close;
            return form.ShowDialog() == DialogResult.Retry;
        }
    }
}
