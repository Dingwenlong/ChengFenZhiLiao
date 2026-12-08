using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("成分知了")]
[assembly: AssemblyDescription("打开同目录下的 Electron 工作台")]
[assembly: AssemblyProduct("成分知了")]
[assembly: AssemblyVersion("2.7.0.0")]

internal static class Launcher
{
    [STAThread]
    private static void Main()
    {
        string version = typeof(Launcher).Assembly.GetName().Version.ToString(3);
        string release = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "发布版");
        string directory = Path.Combine(release, "成分知了");
        string application = Path.Combine(directory, "成分知了.exe");
        if (!File.Exists(application))
        {
            directory = Path.Combine(release, version, "成分知了");
            application = Path.Combine(directory, "成分知了.exe");
        }
        if (!File.Exists(application))
        {
            MessageBox.Show("请从完整的 Windows 发行目录打开成分知了。", "发行目录不完整", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        try
        {
            using (Process child = Process.Start(new ProcessStartInfo(application) { WorkingDirectory = directory, UseShellExecute = true })) { }
        }
        catch (Exception)
        {
            MessageBox.Show("无法打开工作台。请解压完整发行包后再试。", "启动失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
