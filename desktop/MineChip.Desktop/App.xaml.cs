using System.IO;
using System.Windows;
using System.Windows.Media;
using MineChip.Desktop.Services;

namespace MineChip.Desktop;

public partial class App : Application
{
    private string? _reportDir;
    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var args=e.Args;
        try
        {
            int index=Array.IndexOf(args,"--capture");
            if(index>=0 && index+1<args.Length)_reportDir=Path.GetFullPath(args[index+1]);
            var context=DesktopContext.Create(args);
            if(context.Testing)
            {
                _reportDir??=Path.Combine(context.Home,"build","desktop-tests",Guid.NewGuid().ToString("N")[..10]);
                Directory.CreateDirectory(_reportDir);
                System.Windows.Media.RenderOptions.ProcessRenderMode=System.Windows.Interop.RenderMode.SoftwareOnly;
            }
            DispatcherUnhandledException+=(_,ex)=>{
                if(context.Testing){Failure(ex.Exception);ex.Handled=true;}
            };
            var shell=new MainWindow(context);
            MainWindow=shell;
            if(context.Testing)
            {
                await shell.CheckApplication(_reportDir!,args);
                shell.Close();
                Shutdown(0);
                return;
            }
            ShutdownMode=ShutdownMode.OnMainWindowClose;
            shell.Show();
            await shell.StartAsync();
        }
        catch(Exception error){Failure(error);}
    }
    private void Failure(Exception error)
    {
        if(_reportDir!=null)
        {
            try { File.WriteAllText(Path.Combine(_reportDir,"failure.txt"),error.ToString()); }
            catch(IOException) { }
        }
        else MessageBox.Show("启动 MineChip 时出错。\n"+error.Message,"MineChip",MessageBoxButton.OK,MessageBoxImage.Error);
        Shutdown(1);
    }
}
