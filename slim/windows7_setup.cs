// Framework 4.x bootstrap for the hash-bound Windows 7 Slim setup candidate.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text.RegularExpressions;

internal static class Windows7Setup
{
    private static string QuotePath(string path)
    {
        if (path.Contains("\""))
            throw new ArgumentException("An installation path cannot contain a quote.");
        return "\"" + Regex.Replace(path, @"\\+$", "$0$0") + "\"";
    }

    private static Stream ReadResource(string name)
    {
        Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
        if (resource == null)
            throw new InvalidDataException("Missing setup resource " + name);
        return resource;
    }

    private static int Install(string[] args, string script)
    {
        string installOptions = "";
        if (args.Length != 0)
        {
            if (args.Length != 3 || args[0] != "--install-dir" || args[2] != "--no-setup")
                throw new ArgumentException("Usage: Hermes-Setup.exe [--install-dir DIRECTORY --no-setup]");
            installOptions = " -Dir " + QuotePath(Path.GetFullPath(args[1])) + " -NoSetup";
        }

        string[] pin;
        using (var reader = new StreamReader(ReadResource("bundle.sha256")))
            pin = reader.ReadToEnd().Trim().Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
        if (pin.Length != 2 || !Regex.IsMatch(pin[0], "^[0-9a-f]{64}$") || Path.GetFileName(pin[1]) != pin[1])
            throw new InvalidDataException("Invalid embedded bundle digest.");
        string archive = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, pin[1]);
        using (Stream resource = ReadResource("install.ps1"))
        using (FileStream file = File.Create(script))
            resource.CopyTo(file);

        string powershell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
        var start = new ProcessStartInfo(powershell) {
            UseShellExecute = false,
            Arguments = "-NoLogo -NoProfile -ExecutionPolicy Bypass -File " + QuotePath(script)
                + " -Archive " + QuotePath(archive) + " -ArchiveSha256 " + pin[0] + installOptions
        };
        // A PowerShell 7 parent can export a module path without Windows PowerShell modules.
        start.EnvironmentVariables.Remove("PSModulePath");
        using (Process process = Process.Start(start))
        {
            process.WaitForExit();
            return process.ExitCode;
        }
    }

    public static int Main(string[] args)
    {
        string scratch = Path.Combine(Path.GetTempPath(), "hermes-setup-" + Guid.NewGuid().ToString("N"));
        try
        {
            Directory.CreateDirectory(scratch);
            return Install(args, Path.Combine(scratch, "install.ps1"));
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("Hermes Setup: " + error.Message);
            return 1;
        }
        finally
        {
            if (Directory.Exists(scratch))
                Directory.Delete(scratch, true);
        }
    }
}
