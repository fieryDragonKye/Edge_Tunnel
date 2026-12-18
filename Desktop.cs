using System;
using System.Windows.Forms;
using System.Drawing;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Runtime.InteropServices;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

class Desktop : Form {
    [DllImport("user32")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32")] static extern int GetDpiForSystem();
    [DllImport("dwmapi")] static extern int DwmSetWindowAttribute(IntPtr hwnd,int attr,ref int value,int size);
    void Theme(){
        int dark=1, caption=0x1f1007, text=0xfff4ea;
        DwmSetWindowAttribute(Handle,20,ref dark,4);
        DwmSetWindowAttribute(Handle,35,ref caption,4);
        DwmSetWindowAttribute(Handle,36,ref text,4);
    }
    protected override void OnHandleCreated(EventArgs e){base.OnHandleCreated(e);Theme();}
    protected override void WndProc(ref Message m){
        base.WndProc(ref m);
        if(m.Msg==0x31a) Theme();
        if(m.Msg==0x2e0){
            int dpi=m.WParam.ToInt32()&65535;
            var r=new int[4];Marshal.Copy(m.LParam,r,0,4);
            MinimumSize=new Size(840*dpi/96,620*dpi/96);
            Bounds=Rectangle.FromLTRB(r[0],r[1],r[2],r[3]);
        }
    }
    readonly WebView2 web = new WebView2();
    readonly NotifyIcon tray = new NotifyIcon();
    readonly Process worker = new Process();
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    readonly bool smoke;
    bool quitting, busy;
    static EventWaitHandle wake;
    [STAThread] static int Main(string[] args) {
        SetProcessDpiAwarenessContext(new IntPtr(-4));
        bool test = Array.IndexOf(args,"--check")>=0;
        bool created;
        using (var mutex = new Mutex(true, test ? "Local\\EdgeTunnelCheck":"Local\\EdgeTunnelUI", out created)) {
            wake = new EventWaitHandle(false,EventResetMode.AutoReset,test?"Local\\EdgeTunnelCheckShow":"Local\\EdgeTunnelShow");
            if (!created) { wake.Set(); return 0; }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Desktop(test,Array.IndexOf(args,"--tray")>=0));
            return Environment.ExitCode;
        }
    }
    Desktop(bool test,bool background) {
        smoke=test;
        Text="Edge Tunnel";
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        AutoScaleMode=AutoScaleMode.None;
        int dpi=GetDpiForSystem();
        var area=Screen.PrimaryScreen.WorkingArea;
        MinimumSize=new Size(Math.Min(area.Width,840*dpi/96),Math.Min(area.Height,620*dpi/96));
        Size=new Size(Math.Min(area.Width,1150*dpi/96),Math.Min(area.Height,830*dpi/96));
        StartPosition=FormStartPosition.CenterScreen;
        BackColor=Color.FromArgb(7,17,34);
        web.DefaultBackgroundColor=BackColor;
        web.Dock=DockStyle.Fill;
        Controls.Add(web);
        var menu=new ContextMenuStrip();
        menu.Items.Add("打开控制台",null,(s,e)=>Restore());
        var startup=new ToolStripMenuItem("登录时启动管理器");
        const string runKey=@"Software\Microsoft\Windows\CurrentVersion\Run";
        string command="\""+Application.ExecutablePath+"\" --tray";
        using(var key=Microsoft.Win32.Registry.CurrentUser.OpenSubKey(runKey))
            startup.Checked=key!=null && command.Equals(key.GetValue("EdgeTunnel"));
        startup.Click+=(s,e)=>{
            using(var key=Microsoft.Win32.Registry.CurrentUser.CreateSubKey(runKey)){
                if(startup.Checked)key.DeleteValue("EdgeTunnel",false);
                else key.SetValue("EdgeTunnel",command);
                startup.Checked=!startup.Checked;
            }
        };
        menu.Items.Add(startup);
        menu.Items.Add("检测主节点出口",null,(s,e)=>{Restore();if(web.CoreWebView2!=null)web.CoreWebView2.PostWebMessageAsString("check");});
        menu.Items.Add("退出管理器",null,(s,e)=>{
            if(MessageBox.Show("退出会停止由管理器启动的附加 SSH 隧道。独立的主节点隧道会继续运行。","退出 Edge Tunnel",MessageBoxButtons.OKCancel)==DialogResult.OK){quitting=true; Close();}
        });
        tray.Icon=Icon;tray.Text=Text;tray.ContextMenuStrip=menu;
        tray.DoubleClick+=(s,e)=>Restore();
        tray.Visible=!smoke;
        if(smoke){ShowInTaskbar=false;Opacity=0;}
        var tick=new System.Windows.Forms.Timer{Interval=500};
        tick.Tick+=(s,e)=>{if(wake.WaitOne(0))Restore();};
        tick.Start();
        FormClosing+=(s,e)=>{
            if(!quitting && !smoke && e.CloseReason==CloseReason.UserClosing){e.Cancel=true;Hide();}
        };
        FormClosed+=(s,e)=>{
            tick.Stop();tray.Dispose();
            try {worker.StandardInput.Close();} catch(InvalidOperationException){}
            web.Dispose();
        };
        Shown+=Start;
        if(background)Shown+=(s,e)=>Hide();
    }
    void Restore(){Show(); WindowState=FormWindowState.Normal; Activate();}
    void Failure(string message){
        if(smoke){Console.Error.WriteLine(message);Environment.ExitCode=1;}
        else MessageBox.Show(message,Text);
        quitting=true;Close();
    }
    async void Start(object sender,EventArgs e) {
        try {
            var paths=File.ReadAllLines(Path.Combine(root,"paths.txt"),Encoding.UTF8);
            worker.StartInfo=new ProcessStartInfo(paths[0],"-B -u manager.py"+(smoke?" --check":"")) {
                WorkingDirectory=paths[1],CreateNoWindow=true,UseShellExecute=false,
                RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
                StandardErrorEncoding=Encoding.UTF8,
                StandardOutputEncoding=Encoding.UTF8
            };
            worker.StartInfo.EnvironmentVariables["PYTHONUTF8"]="1";
            worker.ErrorDataReceived+=(sender2,line)=>{
                if(smoke || line.Data==null || !line.Data.StartsWith("ALERT ") || !IsHandleCreated)return;
                try{
                    BeginInvoke(new Action(()=>{
                        if(!IsDisposed && tray.Visible)
                            tray.ShowBalloonTip(6000,"Edge Tunnel",line.Data.Substring(6),ToolTipIcon.Warning);
                    }));
                }catch(InvalidOperationException){}
            };
            worker.Start();
            worker.BeginErrorReadLine();
            var env=await CoreWebView2Environment.CreateAsync(null,Path.Combine(root,smoke?"CheckView":"View"));
            await web.EnsureCoreWebView2Async(env);
            var core=web.CoreWebView2;
            core.Settings.AreDevToolsEnabled=false;
            core.Settings.AreDefaultContextMenusEnabled=false;
            core.Settings.AreBrowserAcceleratorKeysEnabled=false;
            core.Settings.IsStatusBarEnabled=false;
            core.Settings.IsPasswordAutosaveEnabled=false;
            core.Settings.IsGeneralAutofillEnabled=false;
            core.Settings.AreHostObjectsAllowed=false;
            core.Settings.IsBuiltInErrorPageEnabled=false;
            web.AllowExternalDrop=false;
            core.NewWindowRequested+=(s,a)=>a.Handled=true;
            bool initial=true;
            core.NavigationStarting+=(s,a)=>{
                a.Cancel=!initial || !a.Uri.StartsWith("data:text/html;charset=utf-8;base64,",StringComparison.Ordinal);
                initial=false;
            };
            core.WebMessageReceived+=async(s,a)=>{
                if(a.Source!="about:blank")return;
                try{
                    string req=a.WebMessageAsJson;
                    if(smoke && req=="\"ready\""){Close();return;}
                    if(smoke && req!="{\"op\":\"state\"}"){Failure(req);return;}
                    if(busy)return;
                    if(req=="\"pickKey\""){
                        using(var picker=new OpenFileDialog{Title="选择 SSH 私钥文件",InitialDirectory=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),".ssh"),RestoreDirectory=true}){
                            if(picker.ShowDialog(this)==DialogResult.OK)core.PostWebMessageAsString("key:"+picker.FileName);
                        }
                        return;
                    }
                    busy=true;
                    byte[] cmd=Encoding.UTF8.GetBytes(req+"\n");
                    await worker.StandardInput.BaseStream.WriteAsync(cmd,0,cmd.Length);
                    await worker.StandardInput.BaseStream.FlushAsync();
                    var response=await worker.StandardOutput.ReadLineAsync();
                    busy=false;
                    if(response==null)throw new IOException("后台已退出");
                    if(!IsDisposed)core.PostWebMessageAsJson(response);
                }catch(Exception err){if(!IsDisposed)Failure(err.Message);}
            };
            string html=File.ReadAllText(Path.Combine(paths[1],"desktop.html"));
            core.NavigateToString(html.Replace("/*CHECK*/",smoke?"window.checkMode=true; window.onerror=(m,u,l)=>window.chrome.webview.postMessage(l+' '+m);":""));
            if(smoke){await System.Threading.Tasks.Task.Delay(15000);if(!IsDisposed)Failure("UI timeout");}
        }catch(Exception err){Failure(err.ToString());}
    }
}
