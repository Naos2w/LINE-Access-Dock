// Event-driven, current-user LINE Access Dock lifecycle host.
// No LINE UI Automation, input, networking, polling, or administrator privileges.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

internal static class Native {
    internal delegate bool EnumProc(IntPtr hwnd, IntPtr lParam);
    internal delegate void WinEventProc(IntPtr hook,uint evt,IntPtr hwnd,int obj,int child,uint thread,uint time);
    internal delegate void TimerProc(IntPtr hwnd,uint msg,UIntPtr timer,uint time);
    [StructLayout(LayoutKind.Sequential)] internal struct Msg {
        internal IntPtr hwnd;internal uint message;internal UIntPtr wParam;internal IntPtr lParam;
        internal uint time;internal int x,y;internal uint lPrivate;
    }
    [DllImport("user32.dll")] internal static extern UIntPtr SetTimer(IntPtr hwnd,UIntPtr id,uint ms,TimerProc callback);
    [DllImport("user32.dll")] internal static extern bool KillTimer(IntPtr hwnd,UIntPtr id);
    [DllImport("user32.dll")] internal static extern int GetMessage(out Msg msg,IntPtr hwnd,uint min,uint max);
    [DllImport("user32.dll")] internal static extern bool TranslateMessage(ref Msg msg);
    [DllImport("user32.dll")] internal static extern IntPtr DispatchMessage(ref Msg msg);
    internal static void MessageLoop(){
        Msg msg;while(GetMessage(out msg,IntPtr.Zero,0,0)>0){TranslateMessage(ref msg);DispatchMessage(ref msg);}
    }
    [DllImport("user32.dll")] internal static extern bool EnumWindows(EnumProc cb,IntPtr param);
    [DllImport("user32.dll")] internal static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] internal static extern IntPtr GetAncestor(IntPtr h,uint flag);
    [DllImport("user32.dll")] internal static extern uint GetWindowThreadProcessId(IntPtr h,out uint pid);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] internal static extern int GetClassName(IntPtr h,StringBuilder s,int size);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] internal static extern int GetWindowText(IntPtr h,StringBuilder s,int size);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] internal static extern IntPtr FindWindow(string cls,string title);
    [DllImport("user32.dll")] internal static extern bool PostMessage(IntPtr h,uint msg,IntPtr wp,IntPtr lp);
    [DllImport("user32.dll")] internal static extern IntPtr SetWinEventHook(uint min,uint max,IntPtr module,WinEventProc callback,uint pid,uint thread,uint flags);
    [DllImport("user32.dll")] internal static extern bool UnhookWinEvent(IntPtr hook);
}

internal sealed class Watcher : IDisposable {
    private readonly bool test;
    private readonly string root=AppDomain.CurrentDomain.BaseDirectory;
    private readonly HashSet<IntPtr> known=new HashSet<IntPtr>();
    private UIntPtr debounce=UIntPtr.Zero;
    private readonly Native.TimerProc timerCallback;
    private readonly Native.WinEventProc callback;
    private readonly IntPtr objectHook, foregroundHook;
    private Process launcher;
    private bool? previous;
    internal int testStarts, testStops;

    internal Watcher(bool isTest) {
        test=isTest;
        timerCallback=OnTimer;
        callback=OnWindowEvent;
        // Out-of-context event delivery on this thread's message loop. Skip own process.
        objectHook=Native.SetWinEventHook(0x8000,0x8003,IntPtr.Zero,callback,0,0,2);
        foregroundHook=Native.SetWinEventHook(3,3,IntPtr.Zero,callback,0,0,2);
        if (objectHook==IntPtr.Zero || foregroundHook==IntPtr.Zero)
            throw new InvalidOperationException("WinEvent hook unavailable");
    }

    private bool IsTarget(IntPtr hwnd) {
        if (hwnd==IntPtr.Zero || Native.GetAncestor(hwnd,2)!=hwnd) return false;
        var text=new StringBuilder(256);
        if(test) {
            Native.GetWindowText(hwnd,text,text.Capacity);
            return text.ToString()=="LINE Access Lifecycle Fixture";
        }
        Native.GetClassName(hwnd,text,text.Capacity);
        if(!text.ToString().EndsWith("QWindowIcon",StringComparison.Ordinal))return false;
        uint pid; Native.GetWindowThreadProcessId(hwnd,out pid);
        if(pid==0)return false;
        try {
            using(var p=Process.GetProcessById((int)pid))
                return String.Equals(p.ProcessName,"LINE",StringComparison.OrdinalIgnoreCase);
        } catch {return false;}
    }

    private bool VisibleLine() {
        bool visible=false;
        var next=new HashSet<IntPtr>();
        Native.EnumWindows((h,l)=>{
            if(IsTarget(h)) {
                next.Add(h);
                if(Native.IsWindowVisible(h))visible=true;
            }
            return true;
        },IntPtr.Zero);
        known.Clear();
        foreach(var h in next) known.Add(h);
        return visible;
    }

    private void OnWindowEvent(IntPtr hook,uint evt,IntPtr hwnd,int obj,int child,uint thread,uint time) {
        // Ignore accessibility object changes and app-internal controls.
        if(hwnd==IntPtr.Zero || obj!=0 || child!=0)return;
        if(!known.Contains(hwnd) && !IsTarget(hwnd))return;
        if(debounce!=UIntPtr.Zero)Native.KillTimer(IntPtr.Zero,debounce);
        debounce=Native.SetTimer(IntPtr.Zero,UIntPtr.Zero,700,timerCallback);
    }

    private void OnTimer(IntPtr hwnd,uint msg,UIntPtr id,uint time){
        if(id!=debounce)return;
        Native.KillTimer(IntPtr.Zero,id);debounce=UIntPtr.Zero;
        Reconcile();
    }

    internal void Reconcile() {
        bool visible=VisibleLine();
        if(test) {
            if(previous.HasValue && previous.Value!=visible) {
                if(visible)testStarts++;else testStops++;
            }
            previous=visible;
            return;
        }
        var dock=Native.FindWindow(null,"LINE 列表授權");
        if(visible) {
            if(dock!=IntPtr.Zero)return;
            if(launcher!=null) {
                try { if(!launcher.HasExited)return; } catch {}
                launcher.Dispose(); launcher=null;
            }
            string python=Path.Combine(root,@".venv\Scripts\pythonw.exe");
            string script=Path.Combine(root,"access_dock.py");
            if(!File.Exists(python)||!File.Exists(script))return;
            try {
                launcher=Process.Start(new ProcessStartInfo(python,"\""+script+"\" --auto") {
                    WorkingDirectory=root, UseShellExecute=false, CreateNoWindow=true
                });
            } catch {}
        } else if(dock!=IntPtr.Zero) {
            // Only close the dedicated dock window. LINE is never focused or closed.
            uint pid; Native.GetWindowThreadProcessId(dock,out pid);
            try {
                using(var p=Process.GetProcessById((int)pid)) {
                    if(String.Equals(p.ProcessName,"pythonw",StringComparison.OrdinalIgnoreCase))
                        Native.PostMessage(dock,0x0010,IntPtr.Zero,IntPtr.Zero);
                }
            } catch {}
        }
    }
    public void Dispose() {
        if(debounce!=UIntPtr.Zero)Native.KillTimer(IntPtr.Zero,debounce);
        GC.KeepAlive(timerCallback);
        if(objectHook!=IntPtr.Zero)Native.UnhookWinEvent(objectHook);
        if(foregroundHook!=IntPtr.Zero)Native.UnhookWinEvent(foregroundHook);
        if(launcher!=null)launcher.Dispose();
        GC.KeepAlive(callback);
    }
}

internal sealed class Fixture : Form {
    private int step=0;
    private readonly System.Windows.Forms.Timer timer=new System.Windows.Forms.Timer();
    internal Fixture(){
        Text="LINE Access Lifecycle Fixture";
        ShowInTaskbar=false; FormBorderStyle=FormBorderStyle.None;
        StartPosition=FormStartPosition.Manual;
        Location=new System.Drawing.Point(-20000,-20000);
        Size=new System.Drawing.Size(1,1);
        timer.Interval=1500;
        timer.Tick+=(s,e)=>{
            step++;
            if(step==1)Hide();
            else if(step==2)Show();
            else if(step==3){Hide();timer.Stop();Close();}
        };
        timer.Start();
    }
    protected override bool ShowWithoutActivation { get { return true; } }
    protected override CreateParams CreateParams {
        get { var p=base.CreateParams;p.ExStyle|=0x08000000|0x80;return p; }
    }
}

internal static class Program {
    private static int RunFixture(){
        Application.EnableVisualStyles();
        Application.Run(new Fixture());return 0;
    }
    private static int RunSelfTest(){
        Application.EnableVisualStyles();
        using(var watcher=new Watcher(true)) {
            watcher.Reconcile();
            var fixture=Process.Start(new ProcessStartInfo(Application.ExecutablePath,"--fixture"){UseShellExecute=false});
            var timer=new System.Windows.Forms.Timer();timer.Interval=6500;
            int result=1;
            timer.Tick+=(s,e)=>{
                timer.Stop();
                watcher.Reconcile();
                result=(watcher.testStarts==2 && watcher.testStops==2)?0:1;
                File.WriteAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"watcher-self-test.txt"),
                    "show_events="+watcher.testStarts+" hide_events="+watcher.testStops+" pass="+(result==0));
                Application.ExitThread();
            };
            timer.Start();Application.Run();timer.Dispose();
            if(fixture!=null)fixture.Dispose();
            return result;
        }
    }
    [STAThread] private static int Main(string[] args) {
        if(args.Length>0 && args[0]=="--fixture") return RunFixture();
        if(args.Length>0 && args[0]=="--self-test") return RunSelfTest();
        bool created;
        using(var mutex=new Mutex(true,@"Local\Naos.LINE.AccessDock.Watcher",out created)) {
            if(!created)return 0;
            try {
                using(var watcher=new Watcher(false)) {
                    watcher.Reconcile();
                    Native.MessageLoop();
                }
                return 0;
            } catch {return 2;}
        }
    }
}
