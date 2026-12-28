using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text;

namespace MineChip.Desktop.Services;

internal sealed class Jobs
{
    private readonly SemaphoreSlim _lock = new(1,1);
    public bool Active => _lock.CurrentCount==0;

    public async Task<string> ExecuteAsync(ProcessStartInfo start, IProgress<string>? log, CancellationToken token)
    {
        if(!await _lock.WaitAsync(0, token))
            throw new InvalidOperationException("已有任务正在运行。请等它结束或先停止任务。");
        try {
            token.ThrowIfCancellationRequested();
            using var child = new Process {StartInfo=start};
            if(!child.Start()) throw new IOException("未能启动本地编译器。");
            child.StandardInput.Close();
            try { child.PriorityClass=ProcessPriorityClass.BelowNormal; }
            catch(Exception e) when(e is Win32Exception or InvalidOperationException) { }
            using var abort = token.Register(() => {
                try { if(!child.HasExited) child.Kill(entireProcessTree:true); }
                catch(Exception ex) when(ex is InvalidOperationException or Win32Exception or NotSupportedException) { }
            });
            async Task<string> Drain(StreamReader stream)
            {
                var lines=new StringBuilder();
                while(await stream.ReadLineAsync().ConfigureAwait(false) is string line)
                {
                    if(lines.Length>256*1024) lines.Remove(0,Math.Min(64*1024,lines.Length));
                    lines.AppendLine(line);
                    if(log!=null && line.Length!=0)log.Report(line.Length>3000 ? line[..3000]+" …":line);
                }
                return lines.ToString();
            }
            var output=Drain(child.StandardOutput);
            var errors=Drain(child.StandardError);
            await Task.WhenAll(output,errors,child.WaitForExitAsync());
            token.ThrowIfCancellationRequested();
            var stderr=await errors;
            var stdout=await output;
            if(child.ExitCode!=0)
            {
                var reason=(string.IsNullOrWhiteSpace(stderr)?stdout:stderr).Trim()
                           .Split('\n',StringSplitOptions.RemoveEmptyEntries).LastOrDefault()?.Trim();
                throw new InvalidOperationException(string.IsNullOrEmpty(reason) ? $"引擎退出，返回码 {child.ExitCode}" : reason);
            }
            return stdout;
        }
        finally {_lock.Release();}
    }
}
