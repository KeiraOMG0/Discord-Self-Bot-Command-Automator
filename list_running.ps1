# Lists every running .bat/.cmd and .py process with its PID, start time and working directory.
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File list_running.ps1

Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices; using System.Text;
public static class ProcCwd {
  [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(int access, bool inherit, int pid);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [DllImport("kernel32.dll")] static extern bool ReadProcessMemory(IntPtr h, IntPtr addr, byte[] buf, int size, out IntPtr read);
  [DllImport("ntdll.dll")] static extern int NtQueryInformationProcess(IntPtr h, int cls, byte[] info, int len, out int ret);
  public static string Get(int pid) {
    IntPtr h = OpenProcess(0x0410, false, pid);
    if (h == IntPtr.Zero) return "<access denied>";
    try {
      var pbi = new byte[48]; int ret; IntPtr r;
      if (NtQueryInformationProcess(h, 0, pbi, 48, out ret) != 0) return "<unknown>";
      var ptr = new byte[8];
      ReadProcessMemory(h, (IntPtr)(BitConverter.ToInt64(pbi, 8) + 0x20), ptr, 8, out r);   // PEB -> ProcessParameters
      var us = new byte[16];
      ReadProcessMemory(h, (IntPtr)(BitConverter.ToInt64(ptr, 0) + 0x38), us, 16, out r);   // CurrentDirectory
      var s = new byte[BitConverter.ToUInt16(us, 0)];
      ReadProcessMemory(h, (IntPtr)BitConverter.ToInt64(us, 8), s, s.Length, out r);
      return Encoding.Unicode.GetString(s);
    } finally { CloseHandle(h); }
  }
}
"@

Get-CimInstance Win32_Process |
  Where-Object {
    ($_.Name -eq 'cmd.exe' -and $_.CommandLine -match '\.(bat|cmd)\b') -or
    ($_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match '\.py\b')
  } |
  ForEach-Object {
    [pscustomobject]@{
      PID     = $_.ProcessId
      Parent  = $_.ParentProcessId
      Started = $_.CreationDate
      Dir     = [ProcCwd]::Get([int]$_.ProcessId)
      Command = $_.CommandLine
    }
  } |
  Sort-Object Started |
  Format-Table -AutoSize -Wrap
