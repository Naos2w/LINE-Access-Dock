"""Explicitly launched LINE-list permission dock. No LINE input or message reading."""
from __future__ import annotations
import copy
import ctypes as C
from ctypes import wintypes as W
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
from access_manager import ROOT, PolicyStore, Manager, rules

@dataclass(frozen=True)
class Row:
    name: str
    group: bool
    rect: tuple[int,int,int,int]

@dataclass(frozen=True)
class Snapshot:
    hwnd: int
    rect: tuple[int,int,int,int]
    rows: tuple[Row,...]
    counts: dict[str,int]
    groups: dict[str,bool]

def intersection(a,b):
    r=(max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3]))
    return r if r[0]<r[2] and r[1]<r[3] else None

def locate_main():
    # Root-class discovery only. No list enumeration, names, or chat metadata.
    from accessible_line.line_ui import LineUi, live_windows, MAIN_CLASS
    main,_=LineUi(live_windows)._snapshot()
    if main is None or main.root is None or main.root.class_name!=MAIN_CLASS:
        raise RuntimeError("LINE main unavailable")
    return main.info.hwnd

def snapshot(full=False):
    """Read list metadata only; never invoke, select, focus, scroll or read messages."""
    from accessible_line.line_ui import LineUi, live_windows, chat_rows, find_first
    from accessible_line.parsing import row_candidate
    from accessible_line.config import MAX_CHAT_NAME
    ui=LineUi(live_windows)
    main,others=ui._snapshot()
    root=ui._require_main_tree(main,others)
    panel=find_first(root,class_name="MainChatPanel")
    lst=panel and find_first(panel,control_type="List",class_name="LcListView")
    if lst is None:
        raise RuntimeError("list unavailable")
    bounds=tuple(lst.rect())
    if bounds[2]<=bounds[0] or bounds[3]<=bounds[1]:
        raise RuntimeError("list hidden")
    visible=[]
    counts=Counter()
    groups={}
    for row in chat_rows(root):
        rect=intersection(tuple(row.rect()),bounds)
        if rect is None and not full:
            continue
        name,members=row_candidate(row.name)
        if not name or len(name)>MAX_CHAT_NAME:
            continue
        counts[name]+=1
        groups[name]=members is not None
        if rect is not None:
            visible.append(Row(name,members is not None,rect))
    visible.sort(key=lambda r:r.rect[1])
    # Refuse overlapping geometry rather than guess which chat is at a position.
    if any(intersection(a.rect,b.rect) for i,a in enumerate(visible) for b in visible[i+1:]):
        raise RuntimeError("overlap")
    return Snapshot(main.info.hwnd,bounds,tuple(visible),dict(counts),groups)

def click_valid(expected,current,row):
    return (expected.hwnd==current.hwnd and expected.rect==current.rect
            and current.counts.get(row.name)==1 and row in current.rows)

def candidate(data,changes):
    result=copy.deepcopy(data)
    entries=rules(result)
    for name,(grant,group) in changes.items():
        if grant:
            entries[name]=dict(name=name,read=True,send=False,group=group)
        else:
            entries.pop(name,None)
    result["chats"]=list(entries.values())
    return result

def batch_valid(changes,current):
    return all(not grant or (current.counts.get(name)==1 and current.groups.get(name)==group) for name,(grant,group) in changes.items())

class Probe:
    """Single UIA worker. No scans until this dock requests one."""
    def __init__(self):
        self.requests=queue.Queue()
        self.results=queue.Queue()
        self.thread=threading.Thread(target=self.loop,daemon=True)
        self.thread.start()

    def loop(self):
        from accessible_line.worker import UiaWorker
        worker=None
        try:
            while True:
                item=self.requests.get()
                if item is None:
                    return
                kind,full,payload=item
                if kind=="idle":
                    if worker is not None:
                        worker.close()
                        worker=None
                    continue
                try:
                    if worker is None:
                        worker=UiaWorker()
                    s=worker.call(locate_main if kind=="locate" else lambda:snapshot(full),timeout=12)
                    self.results.put((kind,payload,s,None))
                except Exception:
                    self.results.put((kind,payload,None,"LINE 清單不可用"))
                finally:
                    if kind=="locate" and worker is not None:
                        worker.close()
                        worker=None
        finally:
            if worker is not None:
                worker.close()

    def close(self):
        self.requests.put(None)

user32=C.windll.user32
user32.GetForegroundWindow.restype=W.HWND
user32.GetAncestor.argtypes=[W.HWND,W.UINT]
user32.GetAncestor.restype=W.HWND
user32.IsWindow.argtypes=[W.HWND]
user32.IsIconic.argtypes=[W.HWND]
user32.IsWindowVisible.argtypes=[W.HWND]
user32.MonitorFromWindow.argtypes=[W.HWND,W.DWORD]
user32.MonitorFromWindow.restype=W.HANDLE
user32.GetWindowLongW.argtypes=[W.HWND,C.c_int]
user32.SetWindowLongW.argtypes=[W.HWND,C.c_int,C.c_long]
user32.SetWindowPos.argtypes=[W.HWND,W.HWND,C.c_int,C.c_int,C.c_int,C.c_int,W.UINT]
user32.ShowWindow.argtypes=[W.HWND,C.c_int]

class MonitorInfo(C.Structure):
    _fields_=[("cbSize",W.DWORD),("rcMonitor",W.RECT),("rcWork",W.RECT),("dwFlags",W.DWORD)]

def monitor_work(hwnd):
    info=MonitorInfo()
    info.cbSize=C.sizeof(info)
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd,2),C.byref(info)):
        raise RuntimeError("monitor")
    r=info.rcWork
    return (r.left,r.top,r.right,r.bottom)

def window_rect(hwnd):
    r=W.RECT()
    user32.GetWindowRect.argtypes=[W.HWND,C.POINTER(W.RECT)]
    if not user32.GetWindowRect(hwnd,C.byref(r)):
        return None
    return (r.left,r.top,r.right,r.bottom)

def trigger_bounds(view,work,width=42,height=28):
    a,b,c,d=view
    l,t,r,bot=work
    # Prefer just above LINE's top-right edge, never over the title-bar controls.
    if b-height-4>=t:
        return (max(l,min(c-width,r-width)),b-height-4,width,height)
    if c+5+width<=r:
        return (c+5,max(t,b+5),width,height)
    if a-width-5>=l:
        return (a-width-5,max(t,b+5),width,height)
    # Maximized windows have no outer margin. Keep clear of minimize/maximize/close.
    return (max(l,min(c-178,r-width)),max(t,b+3),width,height)

def dock_bounds(view,work,width=248,header=44,footer=38):
    a,b,c,d=view
    x=c+5
    if x+width>work[2]:
        x=a-width-5
    if x<work[0] or x+width>work[2]:
        return None
    top=max(b-header,work[1])
    bottom=min(d+footer,work[3])
    if bottom-top<header+footer+30 or b<top+26 or d>bottom-27:
        return None
    return (x,top,width,bottom-top)

def theme_palette(base):
    def rgb(h):
        return tuple(int(h[i:i+2],16) for i in (1,3,5))
    def mix(a,b,amount):
        return "#"+"".join(f"{round(x*(1-amount)+y*amount):02x}" for x,y in zip(rgb(a),rgb(b)))
    dark=sum(rgb(base))/3<128
    edge=mix(base,"#ffffff" if dark else "#000000",.12)
    surface=mix(base,"#ffffff" if dark else "#000000",.045)
    return dict(base=base, surface=surface, edge=edge,
                text="#ededed" if dark else "#252525",
                muted="#b5b5b5" if dark else "#626262",
                accent="#61db91" if dark else "#087f43",
                selected=mix(base,"#06c755",.20 if dark else .11),
                button=mix(base,"#ffffff" if dark else "#000000",.09),
                hover=mix(base,"#ffffff" if dark else "#000000",.17))

def default_theme():
    try:
        import re
        cached=(ROOT/"dock-theme.txt").read_text(encoding="utf-8").strip()
        if re.fullmatch(r"#[0-9a-fA-F]{6}",cached):
            return cached.lower()
    except OSError:
        pass
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            light=winreg.QueryValueEx(key,"AppsUseLightTheme")[0]
        return "#ffffff" if light else "#202020"
    except OSError:
        return "#ffffff"

def sample_theme(s):
    # Only sample pixels belonging to the foreground LINE list. No image stored.
    from accessible_line.winapi import LiveDesktop
    if user32.GetForegroundWindow()!=s.hwnd:
        return None
    desktop=LiveDesktop()
    gd=C.windll.gdi32
    gd.GetPixel.argtypes=[W.HDC,C.c_int,C.c_int]
    gd.GetPixel.restype=W.DWORD
    user32.GetDC.argtypes=[W.HWND]
    user32.GetDC.restype=W.HDC
    user32.ReleaseDC.argtypes=[W.HWND,W.HDC]
    dc=user32.GetDC(None)
    if not dc:
        return None
    colors=Counter()
    try:
        for row in s.rows:
            a,b,c,d=row.rect
            if d-b<12 or c-a<20:
                continue
            for x,y in ((a+3,b+4),(a+5,(b+d)//2),(c-6,b+4),(c-6,d-5)):
                if desktop.root_at(x,y)!=s.hwnd:
                    continue
                p=gd.GetPixel(dc,x,y)
                if p==0xffffffff:
                    continue
                rgb=(p&255,(p>>8)&255,(p>>16)&255)
                if max(rgb)-min(rgb)<=35:
                    colors["#"+"".join(f"{v:02x}" for v in rgb)]+=1
    finally:
        user32.ReleaseDC(None,dc)
    if colors:
        color,n=colors.most_common(1)[0]
        if n>=3:
            return color
    return None

class Dock:
    def __init__(self,root,store,probe=None,auto=False):
        self.root,self.store=root,store
        self.probe=probe or Probe()
        self.data,self.raw=store.load()
        self.current=None
        self.expanded=False
        self.trigger_position=None
        self.pending={}
        self.inflight=False
        self.active_kind=None
        self.ignore_next=False
        self.intents={}
        self.commit_requested=False
        self.review=False
        self.edit_mode=False
        self.backup_mode=False
        self.photo_mode=False
        self.photo_raw=None
        self.photo_list=[]
        self.photo_original=set()
        self.photo_pending=set()
        self.restore_data=None
        self.restore_diff=[]
        self.modal=False
        self.closed=False
        self.shown=True
        self.last_poll=0.0
        self.line_hwnd=0
        self.last_discovery=0.0
        self.line_windows=set()
        self.last_theme_sample=0.0
        self.base_color=default_theme()
        self.colors=theme_palette(self.base_color)
        self.selection_serial=0
        self.status=tk.StringVar(value="請將 LINE 主視窗切至前景")
        root.title("LINE 列表授權")
        root.overrideredirect(True)
        root.attributes("-topmost",True)
        root.attributes("-alpha",0.0)
        root.geometry("42x28+40+80")
        root.configure(bg="#e1e6e5")
        root.option_add("*Font",("Microsoft JhengHei UI",9))
        self.header=tk.Frame(root,bg="#edf5f0")
        self.header.place(x=1,y=1,width=246,height=42)
        self.title_label=tk.Label(self.header,text="LINE  授權管理",bg="#edf5f0",fg="#17613b",font=("Microsoft JhengHei UI",10,"bold"))
        self.title_label.pack(side="left",padx=7)
        ttk.Button(self.header,text="−",width=3,command=self.collapse).pack(side="right",padx=3)
        self.review_btn=ttk.Button(self.header,text="編輯",width=7,command=self.toggle_edit)
        self.review_btn.pack(side="right")
        self.body=tk.Frame(root,bg="#f7f9f8")
        self.body.place(x=1,y=43,width=246,height=1)
        self.footer=tk.Frame(root,bg="#edf5f0")
        self.footer.place(x=1,y=44,width=246,height=50)
        self.label=tk.Label(self.footer,textvariable=self.status,bg="#edf5f0",fg="#36544a",anchor="w")
        self.label.pack(fill="x",padx=5)
        f=tk.Frame(self.footer,bg="#edf5f0")
        f.pack(fill="x")
        self.apply_btn=ttk.Button(f,text="套用選取 (0)",command=self.commit,width=15,state="disabled")
        self.apply_btn.pack(side="left",padx=3)
        self.clear_btn=ttk.Button(f,text="清除",command=self.clear,width=5)
        self.clear_btn.pack(side="right",padx=3)
        self.widgets=[]
        self.trigger=ttk.Button(root,text="AI",width=3,style="Trigger.TButton",command=self.expand)
        self.style=ttk.Style(root)
        self.style.theme_use("clam")
        self.apply_theme(self.base_color)
        root.update_idletasks()
        self.hwnd=user32.GetAncestor(root.winfo_id(),2)
        # No focus stealing when positioning or showing the dock.
        style=user32.GetWindowLongW(self.hwnd,-20)
        user32.SetWindowLongW(self.hwnd,-20,style|0x08000000|0x00000080)
        self.hide()
        root.attributes("-alpha",1.0)
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.after(30,self.tick)

    def apply_theme(self,base):
        self.base_color=base
        p=self.colors=theme_palette(base)
        self.root.configure(bg=p["edge"])
        self.root.option_add("*Text.background",p["base"])
        self.root.option_add("*Text.foreground",p["text"])
        self.root.option_add("*Text.insertBackground",p["text"])
        self.root.option_add("*Toplevel.background",p["surface"])
        for parent in (self.header,self.footer):
            parent.configure(bg=p["surface"])
            stack=list(parent.winfo_children())
            while stack:
                child=stack.pop()
                if isinstance(child,tk.Frame):
                    child.configure(bg=p["surface"])
                    stack.extend(child.winfo_children())
                elif isinstance(child,tk.Label):
                    child.configure(bg=p["surface"],fg=p["muted"])
        self.title_label.configure(fg=p["accent"])
        self.body.configure(bg=p["base"])
        self.style.configure(".",background=p["surface"],foreground=p["text"],fieldbackground=p["base"],bordercolor=p["edge"],lightcolor=p["edge"],darkcolor=p["edge"])
        self.style.configure("TButton",background=p["button"],foreground=p["text"],bordercolor=p["edge"],padding=(6,3))
        self.style.map("TButton",background=[("active",p["hover"]),("pressed",p["selected"])],foreground=[("disabled",p["muted"])])
        self.style.configure("TCheckbutton",background=p["surface"],foreground=p["text"],indicatorcolor=p["button"])
        self.style.map("TCheckbutton",background=[("active",p["surface"])],indicatorcolor=[("selected",p["accent"]),("!selected",p["button"])])
        self.style.configure("Trigger.TButton",background=p["selected"],foreground=p["accent"],bordercolor=p["edge"],font=("Microsoft JhengHei UI",10,"bold"),padding=(2,1))
        self.style.map("Trigger.TButton",background=[("active",p["hover"])],foreground=[("active",p["accent"])])
        self.style.configure("TFrame",background=p["surface"])
        self.style.configure("TLabel",background=p["surface"],foreground=p["text"])

    def refresh_theme(self,s):
        now=time.monotonic()
        if now-self.last_theme_sample<5:
            return False
        self.last_theme_sample=now
        try:
            base=sample_theme(s)
        except Exception:
            base=None
        if base and base!=self.base_color:
            self.apply_theme(base)
            try:
                (ROOT/"dock-theme.txt").write_text(base+"\n",encoding="utf-8")
            except OSError:
                pass
            return True
        return False

    def request(self,kind,full=False,payload=None):
        if self.inflight:
            return False
        self.inflight=True
        self.active_kind=kind
        self.probe.requests.put((kind,full,payload))
        return True

    def hide(self):
        if self.shown:
            user32.ShowWindow(self.hwnd,0)
            self.shown=False

    def present_trigger(self):
        hwnd=self.line_hwnd
        if not hwnd or not user32.IsWindow(hwnd):
            self.hide()
            return
        rect=window_rect(hwnd)
        if rect is None:
            self.hide()
            return
        pos=trigger_bounds(rect,monitor_work(hwnd))
        if self.shown and self.trigger_position==pos:
            return
        self.header.place_forget()
        self.body.place_forget()
        self.footer.place_forget()
        self.trigger.configure(text="AI")
        self.trigger.place(x=0,y=0,width=pos[2],height=pos[3])
        user32.SetWindowPos(self.hwnd,W.HWND(-1),*pos,0x0010|0x0040)
        self.trigger_position=pos
        self.shown=True

    def expand(self):
        if self.expanded or not self.line_hwnd:
            return
        if user32.GetForegroundWindow() not in (self.line_hwnd,self.hwnd):
            return
        self.expanded=True
        self.current=None
        self.last_poll=0.0
        self.trigger.configure(text="…")
        if not self.inflight:
            self.request("poll")

    def collapse(self):
        if self.commit_requested or self.active_kind=="commit":
            self.status.set("正在套用，請稍候")
            return
        self.photo_mode=False
        self.expanded=False
        self.current=None
        if self.inflight:
            self.ignore_next=True
        self.intents.clear()
        self.trigger_position=None
        for widget in self.widgets:
            widget.destroy()
        self.widgets=[]
        # Release the UIA worker once its in-flight request finishes; keep verified staging in memory.
        self.probe.requests.put(("idle",False,None))
        if self.line_hwnd and user32.GetForegroundWindow() in (self.line_hwnd,self.hwnd):
            self.present_trigger()
        else:
            self.hide()

    def present(self,s):
        self.expanded=True
        self.line_hwnd=s.hwnd
        self.trigger.place_forget()
        self.trigger_position=None
        pos=dock_bounds(s.rect,monitor_work(s.hwnd),footer=54)
        if pos is None:
            self.collapse()
            return
        x,y,w,h=pos
        body_y=s.rect[1]-y
        body_h=s.rect[3]-s.rect[1]
        if body_y<30:
            self.hide()
            return
        self.body.place(x=1,y=body_y,width=w-2,height=body_h)
        self.header.place(x=1,y=1,width=w-2,relwidth=0,height=body_y-2)
        self.footer.place(x=1,y=body_y+body_h,width=w-2,height=h-body_y-body_h)
        user32.SetWindowPos(self.hwnd,W.HWND(-1),x,y,w,h,0x0010|0x0040)
        self.shown=True
        self.draw(s)

    def draw(self,s):
        for w in self.widgets:
            w.destroy()
        self.widgets=[]
        existing=rules(self.data)
        p=self.colors
        if self.photo_mode:
            self.draw_photo_permissions()
            self.refresh_footer()
            return
        if self.edit_mode and self.backup_mode:
            self.draw_backups()
            self.refresh_footer()
            return
        if self.edit_mode and not self.review:
            self.draw_authorized()
            self.refresh_footer()
            return
        if self.review:
            frame=tk.Frame(self.body,bg=p["base"])
            frame.place(x=0,y=0,relwidth=1,relheight=1)
            nav=tk.Frame(frame,bg=p["base"])
            nav.pack(fill="x",padx=5,pady=4)
            tk.Label(nav,text="待套用授權明細",bg=p["base"],fg=p["accent"],anchor="w").pack(side="left")
            ttk.Button(nav,text="返回",command=self.toggle_review,width=5).pack(side="right")
            list_area=tk.Frame(frame,bg=p["base"])
            list_area.pack(fill="both",expand=True)
            view=tk.Listbox(list_area,bg=p["base"],fg=p["text"],selectbackground=p["selected"],highlightthickness=0,relief="flat")
            sc=ttk.Scrollbar(list_area,orient="vertical",command=view.yview)
            view.configure(yscrollcommand=sc.set)
            sc.pack(side="right",fill="y")
            view.pack(side="left",fill="both",expand=True)
            for name,(grant,_) in self.pending.items():
                view.insert("end",("＋ " if grant else "− ")+name)
            for name,(_,row,_) in self.intents.items():
                grant=not bool(existing.get(name,{}).get("read"))
                view.insert("end",("＋ " if grant else "− ")+name+"（核對中）")
            self.widgets.append(frame)
            self.refresh_footer()
            return
        for row in s.rows:
            y=row.rect[1]-s.rect[1]
            h=row.rect[3]-row.rect[1]
            if h<20:
                continue
            chosen=row.name in self.pending or row.name in self.intents
            allowed=bool(existing.get(row.name,{}).get("read"))
            bg=p["selected"] if chosen else p["surface"] if allowed else p["base"]
            cell=tk.Frame(self.body,bg=bg,highlightbackground=p["edge"],highlightthickness=1)
            cell.place(x=0,y=y,width=246,height=h)
            # Name is always visible, so the user can verify the row independently of position.
            name=row.name if len(row.name)<=16 else row.name[:15]+"…"
            tk.Label(cell,text=name,anchor="w",bg=bg,fg=p["accent"] if allowed else p["text"]).place(x=8,rely=.5,anchor="w",width=180)
            label=("待撤銷" if chosen else "已授權") if allowed else "…" if row.name in self.intents else "✓" if chosen else "＋"
            btn=ttk.Button(cell,text=label,width=5,command=lambda s=s,r=row:self.choose(s,r))
            btn.place(relx=1,x=-5,rely=.5,anchor="e")
            if allowed or s.counts.get(row.name)!=1:
                btn.configure(state="disabled")
            self.widgets.append(cell)
        self.refresh_footer()

    def toggle_edit(self):
        if self.photo_mode:
            self.leave_photo_permissions()
            return
        if self.commit_requested or self.active_kind=="commit":
            return
        if self.restore_data is not None:
            self.status.set("請先套用或清除復原預覽")
            return
        if not self.edit_mode:
            try:
                current,raw=self.store.load()
                if raw!=self.raw:
                    self.data,self.raw=current,raw
                    self.pending.clear()
                    self.intents.clear()
                    self.status.set("已重載最新授權")
            except Exception:
                self.status.set("設定無法安全載入")
                return
        self.edit_mode=not self.edit_mode
        self.review=False
        self.backup_mode=False
        if self.current:
            self.draw(self.current)

    def stage_revoke(self,name):
        if self.commit_requested or self.active_kind=="commit" or self.restore_data is not None:
            return False
        rule=rules(self.data).get(name)
        if not rule or not rule.get("read"):
            return False
        # This is an explicit selection of an already authorized local rule,
        # not a chat-list coordinate, so the chat need not appear in LINE.
        if name in self.pending:
            self.pending.pop(name)
        else:
            self.pending[name]=(False,bool(rule.get("group")))
        self.selection_status()
        self.refresh_footer()
        return True

    def new_panel(self):
        f=tk.Frame(self.body,bg=self.colors["base"])
        f.place(x=0,y=0,relwidth=1,relheight=1)
        self.widgets.append(f)
        return f

    def list_widget(self,parent):
        p=self.colors
        area=tk.Frame(parent,bg=p["base"])
        area.pack(fill="both",expand=True,padx=4,pady=3)
        view=tk.Listbox(area,bg=p["base"],fg=p["text"],selectbackground=p["selected"],selectforeground=p["text"],highlightthickness=0,relief="flat",exportselection=False,activestyle="none")
        sc=ttk.Scrollbar(area,orient="vertical",command=view.yview)
        view.configure(yscrollcommand=sc.set)
        sc.pack(side="right",fill="y")
        view.pack(side="left",fill="both",expand=True)
        return view

    def draw_authorized(self):
        p=self.colors
        f=self.new_panel()
        names=sorted((n for n,c in rules(self.data).items() if c.get("read")),key=str.casefold)
        nav=tk.Frame(f,bg=p["base"])
        nav.pack(fill="x",padx=4,pady=3)
        tk.Label(nav,text=f"已授權 {len(names)}",fg=p["accent"],bg=p["base"]).pack(side="left",padx=3)
        self.edit_pending_btn=ttk.Button(nav,text=f"待選 {len(self.pending)+len(self.intents)}",width=8,command=self.toggle_review)
        self.edit_pending_btn.pack(side="right")
        tools=tk.Frame(f,bg=p["base"])
        tools.pack(fill="x",padx=4,pady=2)
        ttk.Button(tools,text="照片授權",command=self.photo_permissions).pack(side="left",expand=True,fill="x")
        ttk.Button(tools,text="檢查更新",command=self.check_update).pack(side="right",expand=True,fill="x")
        ttk.Label(f,text="選取要撤銷的授權（不刪除聊天室）",wraplength=232).pack(fill="x",padx=4,pady=(2,4))
        view=self.list_widget(f)
        def format_row(n):
            return ("✓  " if n in self.pending else "□  ")+n
        for name in names:
            view.insert("end",format_row(name))
        def toggle(event):
            if not names:
                return "break"
            ix=view.nearest(event.y)
            box=view.bbox(ix)
            if box is None or not (box[1]<=event.y<box[1]+box[3]):
                return "break"
            if self.stage_revoke(names[ix]):
                y=view.yview()[0]
                view.delete(ix)
                view.insert(ix,format_row(names[ix]))
                view.yview_moveto(y)
            return "break"
        view.bind("<Button-1>",toggle)
        row=tk.Frame(f,bg=p["base"])
        row.pack(fill="x",padx=4,pady=4)
        def all_revoke():
            if self.commit_requested or self.active_kind=="commit":
                return
            selected=all(n in self.pending for n in names)
            for n in names:
                if selected:
                    self.pending.pop(n,None)
                elif n not in self.pending:
                    rule=rules(self.data)[n]
                    self.pending[n]=(False,bool(rule.get("group")))
            self.selection_status()
            if self.current:self.draw(self.current)
        ttk.Button(row,text="全選／取消",command=all_revoke).pack(side="left")
        ttk.Button(row,text="復原",command=self.open_backups,width=5).pack(side="right")
        ttk.Button(row,text="備份",command=self.backup_now,width=5).pack(side="right",padx=3)

    def photo_permissions(self):
        if self.modal or self.pending or self.intents or self.commit_requested or self.active_kind=="commit" or self.restore_data is not None:
            self.status.set("請先套用或清除待選項目")
            return
        from photo_reader import photo_names
        try:
            data,raw=self.store.load()
            self.photo_list=sorted((n for n,c in rules(data).items() if c.get("read")),key=str.casefold)
            self.photo_original=photo_names(ROOT,raw,self.photo_list)
            self.photo_pending=set(self.photo_original)
            self.photo_raw=raw
        except Exception:
            self.status.set("無法安全載入照片授權")
            return
        self.photo_mode=True
        self.status.set("點選聊天室，最後按套用")
        if self.current:
            self.draw(self.current)

    def leave_photo_permissions(self):
        dirty=self.photo_pending!=self.photo_original
        self.photo_mode=False
        self.photo_raw=None
        self.photo_pending=set()
        self.photo_original=set()
        self.status.set("照片授權未套用" if dirty else "已返回授權管理")
        if self.current:
            self.draw(self.current)

    def draw_photo_permissions(self):
        p=self.colors
        f=self.new_panel()
        nav=tk.Frame(f,bg=p["base"])
        nav.pack(fill="x",padx=4,pady=3)
        tk.Label(nav,text="照片授權",fg=p["accent"],bg=p["base"]).pack(side="left",padx=3)
        ttk.Button(nav,text="返回",width=5,command=self.leave_photo_permissions).pack(side="right")
        ttk.Label(f,text="僅允許 AI 按需讀取可見照片；需獨立授權。",wraplength=232).pack(fill="x",padx=4,pady=3)
        view=self.list_widget(f)
        names=self.photo_list
        def label(n):
            return ("✓  " if n in self.photo_pending else "□  ")+n
        for n in names:
            view.insert("end",label(n))
        def toggle(event):
            if not names:
                return "break"
            ix=view.nearest(event.y)
            box=view.bbox(ix)
            if box is None or not (box[1]<=event.y<box[1]+box[3]):
                return "break"
            name=names[ix]
            if name in self.photo_pending:
                self.photo_pending.remove(name)
            else:
                self.photo_pending.add(name)
            y=view.yview()[0]
            view.delete(ix)
            view.insert(ix,label(name))
            view.yview_moveto(y)
            self.status.set(f"照片授權 {len(self.photo_pending)} 項 · 尚未套用")
            self.refresh_footer()
            return "break"
        view.bind("<Button-1>",toggle)
        ttk.Label(f,text="變更文字授權後須重新確認。",wraplength=232).pack(fill="x",padx=4,pady=4)

    def apply_photo_permissions(self):
        if not self.photo_mode or self.photo_raw is None:
            return
        from photo_reader import save_permissions
        try:
            _,raw=self.store.load()
            if raw!=self.photo_raw:
                raise ValueError("Text policy changed")
            save_permissions(ROOT,raw,self.photo_pending)
            count=len(self.photo_pending)
            self.photo_mode=False
            self.photo_raw=None
            self.photo_pending=set()
            self.photo_original=set()
            self.status.set(f"已儲存 {count} 項照片授權")
        except Exception:
            self.status.set("照片授權未寫入；請返回再試")
        if self.current:
            self.draw(self.current)

    def check_update(self):
        if self.modal or self.pending or self.intents or self.commit_requested or self.restore_data:
            self.status.set("請先套用或清除待選項目")
            return
        import updater
        import os
        import subprocess
        import sys
        self.modal=True
        self.status.set("正在檢查版本…")
        result=queue.Queue()
        def worker():
            try:
                current=(ROOT/"VERSION").read_text(encoding="ascii").strip()
                result.put((updater.check_latest(current),None))
            except Exception:
                result.put((None,"無法檢查版本"))
        threading.Thread(target=worker,daemon=True).start()
        def ready():
            if self.closed:
                return
            try:
                info,error=result.get_nowait()
            except queue.Empty:
                self.root.after(150,ready)
                return
            try:
                if error:
                    self.status.set(error)
                elif not info:
                    self.status.set("目前已是最新版本")
                elif (ROOT/".git").exists():
                    messagebox.showinfo("LINE Access Dock",f"v{info[0]} 可更新。Git 開發目錄請使用 git pull 及 Install.ps1。",parent=self.root)
                elif messagebox.askyesno("LINE Access Dock",f"更新至 v{info[0]}？請先中斷 MCP 連線。Dock 將重新啟動，LINE 與本機授權不會被變更。",parent=self.root):
                    subprocess.Popen([sys.executable,str(ROOT/"updater.py"),"--confirmed",info[0],info[1],str(os.getpid())],cwd=ROOT)
                    self.close()
            finally:
                self.modal=False
        self.root.after(150,ready)

    def backup_now(self):
        try:
            _,raw=self.store.load()
            self.store.backup(raw)
            self.status.set("已建立本機設定備份")
        except Exception:
            self.status.set("備份失敗，設定未變更")

    def open_backups(self):
        if self.pending or self.intents or self.commit_requested or self.active_kind=="commit":
            self.status.set("請先套用或清除待選項目")
            return
        self.backup_mode=True
        self.review=False
        if self.current:self.draw(self.current)

    def back_from_backups(self):
        if self.restore_data is not None:
            self.restore_data=None
            self.restore_diff=[]
        self.backup_mode=False
        self.selection_status()
        if self.current:self.draw(self.current)

    def draw_backups(self):
        f=self.new_panel()
        p=self.colors
        nav=tk.Frame(f,bg=p["base"])
        nav.pack(fill="x",padx=4,pady=4)
        tk.Label(nav,text="復原預覽" if self.restore_data is not None else "本機授權備份",fg=p["accent"],bg=p["base"]).pack(side="left")
        ttk.Button(nav,text="返回",width=5,command=self.back_from_backups).pack(side="right")
        view=self.list_widget(f)
        if self.restore_data is not None:
            for label in self.restore_diff:
                view.insert("end",label)
            ttk.Label(f,text="按下底部復原才會寫入設定",wraplength=232).pack(fill="x",padx=4,pady=4)
            return
        backups=sorted(self.store.backups.glob("*.json"),key=lambda p:p.name,reverse=True)
        for path in backups:
            view.insert("end",path.stem)
        def preview():
            selected=view.curselection()
            if selected:
                self.preview_backup(backups[selected[0]])
        ttk.Button(f,text="預覽選取的備份",command=preview).pack(fill="x",padx=5,pady=5)

    def preview_backup(self,path):
        if self.pending or self.intents or self.commit_requested or self.active_kind=="commit":
            return
        try:
            current,raw=self.store.load()
            if raw!=self.raw:
                self.data,self.raw=current,raw
            next_data=self.store.restore_candidate(path,current)
            old,new=rules(current),rules(next_data)
            diff=[]
            for name in sorted(set(old)|set(new),key=str.casefold):
                if old.get(name)==new.get(name):
                    continue
                was=bool(old.get(name,{}).get("read"))
                will=bool(new.get(name,{}).get("read"))
                prefix="新增 " if will and not was else "撤銷 " if was and not will else "變更 "
                diff.append(prefix+name)
            if not diff:
                self.status.set("此備份與目前授權相同")
                return
            self.restore_data,self.restore_diff=next_data,diff
            self.status.set(f"將復原 {len(diff)} 項，尚未套用")
            if self.current:self.draw(self.current)
        except Exception:
            self.status.set("備份無效，設定未變更")

    def apply_restore(self):
        if self.restore_data is None:
            return
        try:
            _,raw=self.store.load()
            if raw!=self.raw:
                self.data,self.raw=self.store.load()
                self.restore_data=None
                self.restore_diff=[]
                self.status.set("設定已更新，請重新預覽")
            else:
                count=len(self.restore_diff)
                self.store.save(self.restore_data,raw)
                self.data,self.raw=self.store.load()
                self.restore_data=None
                self.restore_diff=[]
                self.backup_mode=False
                self.status.set(f"已復原 {count} 項並備份")
        except Exception:
            self.status.set("復原失敗，設定未變更")
        if self.current:self.draw(self.current)

    def refresh_footer(self):
        if self.photo_mode:
            n=len(self.photo_pending ^ self.photo_original)
            self.review_btn.configure(text="返回")
            self.apply_btn.configure(text=f"套用照片 ({n})",state="normal" if n else "disabled")
            self.clear_btn.configure(state="normal" if n else "disabled")
            return
        n=len(self.restore_diff) if self.restore_data is not None else len(self.pending)+len(self.intents)
        busy=self.commit_requested or self.active_kind=="commit"
        self.review_btn.configure(text="返回" if self.edit_mode else "編輯")
        btn=getattr(self,"edit_pending_btn",None)
        if btn is not None and btn.winfo_exists():
            btn.configure(text=f"待選 {len(self.pending)+len(self.intents)}")
        self.apply_btn.configure(text="核對後套用…" if busy else f"復原 ({n})" if self.restore_data is not None else f"套用 ({n})",state="normal" if n and not busy else "disabled")
        self.clear_btn.configure(state="normal" if n and not busy else "disabled")

    def selection_status(self):
        add=sum(1 for grant,_ in self.pending.values() if grant)
        remove=len(self.pending)-add
        if self.intents:
            self.status.set(f"已選 {add+remove} · 核對中 {len(self.intents)}")
        else:
            self.status.set(f"新增 {add} · 撤銷 {remove}（尚未套用）" if add+remove else "點擊列旁按鈕，最後一次套用")

    def toggle_review(self):
        self.review=not self.review
        if self.current:
            self.draw(self.current)

    def clear(self):
        if self.photo_mode:
            self.photo_pending=set(self.photo_original)
            self.status.set("已清除未套用的照片變更")
            if self.current:
                self.draw(self.current)
            return
        if self.active_kind=="commit" or self.commit_requested:
            return
        self.pending.clear()
        self.intents.clear()
        self.restore_data=None
        self.restore_diff=[]
        self.selection_status()
        if self.current:
            self.draw(self.current)

    def choose(self,s,row):
        # Stage instantly; all rendered positions are then revalidated together.
        if self.commit_requested or self.active_kind=="commit":
            self.status.set("正在套用，請稍候")
            return
        if row.name in self.pending or row.name in self.intents:
            self.pending.pop(row.name,None)
            self.intents.pop(row.name,None)
        else:
            self.selection_serial+=1
            self.intents[row.name]=(s,row,self.selection_serial)
        self.selection_status()
        if self.current:
            self.draw(self.current)

    def commit(self):
        if self.photo_mode:
            self.apply_photo_permissions()
            return
        # This inline Apply button is the user's explicit confirmation. No modal.
        if self.restore_data is not None:
            self.apply_restore()
            return
        if (self.pending or self.intents) and not self.commit_requested and self.active_kind!="commit":
            self.commit_requested=True
            self.status.set("正在核對，通過後一次套用…")
            self.refresh_footer()

    def apply_changes(self,changes,s):
        self.commit_requested=False
        if not batch_valid(changes,s):
            self.status.set("同名或已消失，未套用")
            return
        try:
            current,raw=self.store.load()
            if raw!=self.raw:
                self.data,self.raw=current,raw
                self.pending.clear()
                self.intents.clear()
                self.status.set("設定已更新，請重新選取")
                return
            next_data=candidate(current,changes)
            self.store.save(next_data,raw)
            self.data,self.raw=self.store.load()
            self.pending.clear()
            self.intents.clear()
            self.review=False
            self.status.set(f"已套用 {len(changes)} 項並備份")
        except Exception:
            self.status.set("未變更：設定已修改或無法寫入")

    def handle(self,kind,payload,s,error):
        if error:
            if kind=="poll":
                self.last_poll=time.monotonic()
                self.collapse()
            else:
                self.commit_requested=False
                if kind=="select":
                    for name,intent in payload.items():
                        if self.intents.get(name)==intent:
                            self.intents.pop(name,None)
                self.status.set("定位失敗，未套用任何變更")
                if self.current:
                    self.draw(self.current)
            return
        if kind=="poll":
            self.last_poll=time.monotonic()
            self.line_hwnd=s.hwnd
            if self.status.get()=="請將 LINE 主視窗切至前景":
                self.status.set("點擊列旁按鈕，最後一次套用")
            theme_changed=self.refresh_theme(s)
            if self.current!=s or not self.shown or theme_changed:
                old=self.current
                self.current=s
                if user32.GetForegroundWindow()==s.hwnd:
                    if not (self.edit_mode and self.shown and not theme_changed and old and old.hwnd==s.hwnd and old.rect==s.rect):
                        self.present(s)
                else:
                    self.hide()
            return
        if kind=="select":
            rejected=0
            for name,intent in payload.items():
                if self.intents.get(name)!=intent:
                    continue  # User cancelled or selected it again while validation ran.
                self.intents.pop(name,None)
                old,row,_=intent
                if not click_valid(old,s,row):
                    rejected+=1
                    continue
                allowed=bool(rules(self.data).get(name,{}).get("read"))
                self.pending[name]=(not allowed,row.group)
            if rejected:
                self.commit_requested=False
                self.status.set(f"{rejected} 項位置已變，請重新選取")
            elif not self.commit_requested:
                self.selection_status()
            self.current=s
            if user32.GetForegroundWindow()==s.hwnd:
                self.present(s)
        elif kind=="commit":
            self.apply_changes(payload,s)
        if self.current:
            self.draw(self.current)

    def tick(self):
        if self.closed:
            return
        if self.modal:
            self.root.after(100,self.tick)
            return
        try:
            while True:
                kind,payload,s,error=self.probe.results.get_nowait()
                self.inflight=False
                self.active_kind=None
                if self.ignore_next:
                    self.ignore_next=False
                    continue
                if kind=="locate":
                    if s and not error:
                        self.line_hwnd=int(s)
                    continue
                if not self.expanded:
                    continue
                if kind in ("select","commit") and s is not None and user32.GetForegroundWindow() not in (s.hwnd,self.hwnd):
                    self.handle(kind,payload,None,"LINE 已離開前景")
                else:
                    self.handle(kind,payload,s,error)
                self.refresh_footer()
        except queue.Empty:
            pass
        fg=user32.GetForegroundWindow()
        if not self.expanded:
            if self.line_hwnd:
                if not user32.IsWindow(self.line_hwnd):
                    self.close()
                    return
                if fg in (self.line_hwnd,self.hwnd) and user32.IsWindowVisible(self.line_hwnd) and not user32.IsIconic(self.line_hwnd):
                    self.present_trigger()
                else:
                    self.hide()
            elif not self.inflight and time.monotonic()-self.last_discovery>=1.0:
                self.last_discovery=time.monotonic()
                from accessible_line.winapi import line_top_windows,_class_name
                if fg and _class_name(fg).endswith("QWindowIcon"):
                    if any(w.hwnd==fg and w.visible and not w.iconic for w in line_top_windows()):
                        self.request("locate")
            # No chat-list polling when collapsed. Only geometry while LINE is foreground.
            self.root.after(160 if self.shown else 400,self.tick)
            return
        if self.current:
            hwnd=self.current.hwnd
            if not user32.IsWindow(hwnd):
                self.close()
                return
            if fg!=hwnd and fg!=self.hwnd:
                if self.commit_requested:
                    self.commit_requested=False
                    self.status.set("已離開 LINE，請重新按套用")
                    self.refresh_footer()
                self.hide()
            elif user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
                self.commit_requested=False
                self.hide()
            elif not self.inflight:
                if self.intents:
                    self.request("select",True,dict(self.intents))
                elif self.commit_requested:
                    if self.pending:
                        self.request("commit",True,dict(self.pending))
                    else:
                        self.commit_requested=False
                        self.refresh_footer()
                elif time.monotonic()-self.last_poll>=.75:
                    self.request("poll")
        elif not self.inflight:
            now=time.monotonic()
            if self.line_hwnd and not user32.IsWindow(self.line_hwnd):
                self.close()
                return
            if self.line_hwnd and fg in (self.line_hwnd,self.hwnd) and now-self.last_poll>=.25:
                self.last_poll=now
                self.request("poll")
            elif fg not in (self.line_hwnd,self.hwnd):
                self.hide()
        self.root.after(80,self.tick)

    def close(self):
        self.closed=True
        self.probe.close()
        self.root.destroy()

def main():
    try:
        user32.SetProcessDpiAwarenessContext(C.c_void_p(-4))
    except Exception:
        pass
    kernel=C.WinDLL("kernel32",use_last_error=True)
    kernel.CreateMutexW.argtypes=[C.c_void_p,W.BOOL,W.LPCWSTR]
    kernel.CreateMutexW.restype=W.HANDLE
    mutex=kernel.CreateMutexW(None,False,"Local\\Naos.LINE.AccessDock")
    if not mutex:
        return
    if C.get_last_error()==183:
        kernel.CloseHandle(mutex)
        return
    root=tk.Tk()
    try:
        import sys
        Dock(root,PolicyStore(ROOT/"readonly-config.json"),auto="--auto" in sys.argv)
    except Exception:
        root.withdraw()
        messagebox.showerror("LINE 列表授權","無法安全載入設定。",parent=root)
        root.destroy()
        return
    root.mainloop()

if __name__=="__main__":
    main()
