"""Local, human-operated, read-only LINE allowlist manager."""
from __future__ import annotations
import copy
import json
import os
import queue
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

ROOT = Path(__file__).resolve().parent
GUARDS = dict(send_enabled=False, dry_run_default=True, start_tray=False,
              auto_popout=False, hand_back_focus=False, read_opens_chat=False,
              switch_main_chat=False, redact_messages=True)

def validate(raw):
    from accessible_line.config import Settings
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or any(data.get(k) is not v for k, v in GUARDS.items()):
        raise ValueError("唯讀安全設定不符")
    settings = Settings.model_validate(data, strict=True)
    if any(c.send for c in settings.chats) or len({c.name.casefold() for c in settings.chats}) != len(settings.chats):
        raise ValueError("禁止發送或重複名稱")
    return data

def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

def rules(data):
    return {c["name"]: c for c in data.get("chats", [])}

class PolicyStore:
    def __init__(self, path):
        self.path = Path(path)
        self.backups = self.path.parent / "access-manager-backups"

    def load(self):
        raw = self.path.read_bytes()
        return validate(raw), raw

    def backup(self, raw):
        validate(raw)
        self.backups.mkdir(exist_ok=True)
        p = self.backups / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8] + ".json")
        with p.open("xb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        return p

    def save(self, data, expected):
        import msvcrt
        raw = encode(data)
        validate(raw)
        with (self.path.parent / ".access-manager.lock").open("a+b") as lock:
            lock.seek(0)
            if not lock.read(1):
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                current, original = self.load()
                if original != expected:
                    raise RuntimeError("設定已在其他地方變更，請重載後重試")
                if {k:v for k,v in current.items() if k != "chats"} != {k:v for k,v in data.items() if k != "chats"}:
                    raise ValueError("只能修改聊天室授權")
                if current == data:
                    return None
                backup = self.backup(original)
                fd, tmp = tempfile.mkstemp(prefix=".access-", suffix=".tmp", dir=self.path.parent)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(raw)
                        f.flush()
                        os.fsync(f.fileno())
                    if self.path.read_bytes() != expected:
                        raise RuntimeError("設定已變更，已取消寫入")
                    os.replace(tmp, self.path)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                return backup
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    def restore_candidate(self, path, current):
        path = Path(path).resolve()
        if path.parent != self.backups.resolve() or path.suffix.lower() != ".json":
            raise ValueError("只能復原本機管理器建立的備份")
        old = validate(path.read_bytes())
        result = copy.deepcopy(current)
        result["chats"] = old.get("chats", [])
        validate(encode(result))
        return result

def scan_chats():
    from accessible_line.gui.picker import read_line_chats
    return read_line_chats()

class Manager:
    def __init__(self, root, store, reader=scan_chats):
        self.root, self.store, self.reader = root, store, reader
        self.discovered = {}
        self.q = queue.Queue()
        self.busy = False
        self.data, self.raw = self.store.load()
        root.title("LINE Access Manager")
        root.geometry("850x670")
        root.minsize(740, 640)
        root.option_add("*Font", ("Microsoft JhengHei UI", 10))
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=29, font=("Microsoft JhengHei UI", 10))
        style.configure("Treeview.Heading", font=("Microsoft JhengHei UI", 10, "bold"))
        body = ttk.Frame(root, padding=20)
        body.pack(fill="both", expand=True)
        top = ttk.Frame(body)
        top.pack(fill="x")
        ttk.Label(top, text="LINE 存取管理", font=("Microsoft JhengHei UI", 19, "bold")).pack(side="left")
        ttk.Label(top, text="唯讀  ·  禁止發送  ·  手動更新", foreground="#267650").pack(side="right")
        ttk.Label(body, text="只列出 LINE 可辨識的聊天室名稱，不讀取正文。請勿授權同名聊天室；群組需手動另開視窗才能讓 AI 讀取。", wraplength=700).pack(anchor="w", pady=(8,14))
        toolbar = ttk.Frame(body)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="搜尋").pack(side="left")
        self.query = tk.StringVar()
        entry = ttk.Entry(toolbar, textvariable=self.query)
        entry.pack(side="left", fill="x", expand=True, padx=8)
        self.filter = tk.StringVar(value="全部")
        combo = ttk.Combobox(toolbar, textvariable=self.filter, values=("全部","已授權","未授權"), state="readonly", width=10)
        combo.pack(side="left", padx=(0,8))
        self.scan_button = ttk.Button(toolbar, text="更新聊天室", command=self.scan)
        self.scan_button.pack(side="left")
        self.query.trace_add("write", lambda *_: self.fill())
        combo.bind("<<ComboboxSelected>>", lambda _: self.fill())
        listbox = ttk.Frame(body)
        listbox.pack(fill="both", expand=True, pady=(12,8))
        self.tree = ttk.Treeview(listbox, columns=("name","kind","state"), show="headings", selectmode="extended")
        for col,label,width in (("name","聊天室",370),("kind","類型",110),("state","存取權限",115)):
            self.tree.heading(col,text=label,anchor="w")
            self.tree.column(col,width=width,stretch=col=="name",anchor="w")
        sb=ttk.Scrollbar(listbox,orient="vertical",command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right",fill="y")
        self.tree.pack(side="left",fill="both",expand=True)
        self.tree.tag_configure("allowed", foreground="#267650")
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.update_controls())
        self.tree.bind("<Control-a>", self.select_all)
        actions=ttk.Frame(body)
        actions.pack(fill="x")
        ttk.Button(actions,text="全選顯示項目",command=self.select_all).pack(side="left")
        ttk.Button(actions,text="清除選取",command=lambda: self.tree.selection_remove(*self.tree.selection())).pack(side="left",padx=6)
        self.grant_button=ttk.Button(actions,text="批次授權",command=lambda: self.change(True))
        self.grant_button.pack(side="right")
        self.revoke_button=ttk.Button(actions,text="撤銷授權",command=lambda: self.change(False))
        self.revoke_button.pack(side="right",padx=6)
        self.count=tk.StringVar()
        ttk.Label(body,textvariable=self.count).pack(anchor="w",pady=(6,10))
        ttk.Separator(body).pack(fill="x")
        footer=ttk.Frame(body)
        footer.pack(fill="x",pady=(10,0))
        ttk.Button(footer,text="備份設定",command=self.backup).pack(side="left")
        ttk.Button(footer,text="復原授權",command=self.restore).pack(side="left",padx=6)
        ttk.Button(footer,text="重載設定",command=self.reload).pack(side="left")
        ttk.Button(footer,text="LINE 列表附掛授權",command=self.open_dock).pack(side="right")
        self.status=tk.StringVar(value="尚未掃描 LINE；現有授權已載入。")
        ttk.Label(body,textvariable=self.status,wraplength=700).pack(anchor="w",pady=(8,0))
        self.rows={}
        self.fill()
        entry.focus_set()

    def open_dock(self):
        import subprocess
        try:
            subprocess.Popen([str(ROOT / ".venv" / "Scripts" / "pythonw.exe"), str(ROOT / "access_dock.py")], cwd=ROOT)
            self.status.set("請切換到 LINE 主視窗，附掛工具列將顯示在聊天室列表旁。")
        except OSError:
            messagebox.showerror("無法啟動", "請從開始功能表開啟 LINE Access Dock。", parent=self.root)

    def selected(self):
        return [self.rows[i] for i in self.tree.selection() if i in self.rows]

    def fill(self):
        self.tree.delete(*self.tree.get_children())
        existing=rules(self.data)
        query=self.query.get().strip().casefold()
        self.rows={}
        for name in sorted(set(existing)|set(self.discovered),key=str.casefold):
            is_allowed=bool(existing.get(name,{}).get("read",False))
            if query not in name.casefold() or (self.filter.get()=="已授權" and not is_allowed) or (self.filter.get()=="未授權" and is_allowed):
                continue
            chat=self.discovered.get(name,existing.get(name,{}))
            kind="群組" if chat.get("group") else "個人／其他"
            iid=self.tree.insert("","end",values=(name,kind,"已授權" if is_allowed else "未授權"),tags=("allowed",) if is_allowed else ())
            self.rows[iid]=name
        self.update_controls()

    def select_all(self, *_):
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def update_controls(self):
        selected=self.selected()
        existing=rules(self.data)
        self.count.set(f"顯示 {len(self.rows)} 項  ·  選取 {len(selected)} 項  ·  已授權 {sum(bool(c.get('read')) for c in existing.values())} 項")
        self.grant_button.configure(state="normal" if any(n in self.discovered and not existing.get(n,{}).get("read") for n in selected) and not self.busy else "disabled")
        self.revoke_button.configure(state="normal" if any(existing.get(n,{}).get("read") for n in selected) else "disabled")

    def scan(self):
        if self.busy:
            return
        self.busy=True
        self.discovered={}
        self.fill()
        self.scan_button.configure(state="disabled")
        self.status.set("正在讀取目前可見的聊天室名稱…")
        def work():
            try:
                self.q.put((True,self.reader()))
            except Exception:
                self.q.put((False,[]))
        threading.Thread(target=work,daemon=True).start()
        self.root.after(100,self.poll)

    def poll(self):
        try:
            ok, items=self.q.get_nowait()
        except queue.Empty:
            self.root.after(100,self.poll)
            return
        self.busy=False
        self.scan_button.configure(state="normal")
        self.discovered={}
        if ok:
            for item in items:
                if isinstance(item.get("name"),str) and item["name"].strip():
                    self.discovered[item["name"]]=dict(name=item["name"],group=bool(item.get("group")))
            self.status.set(f"已取得 {len(self.discovered)} 個名稱（僅此次記憶體內顯示）。")
        else:
            self.status.set("無法取得名稱：請確認 LINE 已登入且聊天室列表可見，再手動更新。")
        self.fill()

    def confirm(self, title, added, removed, changed=()):
        # Every name is shown locally. Large batches get a scrollable review dialog.
        dlg=tk.Toplevel(self.root)
        dlg.title(title)
        dlg.geometry("540x430")
        dlg.transient(self.root)
        dlg.grab_set()
        f=ttk.Frame(dlg,padding=16)
        f.pack(fill="both",expand=True)
        ttk.Label(f,text=f"新增 {len(added)} · 撤銷 {len(removed)} · 類型變更 {len(changed)}",font=("Microsoft JhengHei UI",12,"bold")).pack(anchor="w")
        ttk.Label(f,text="請確認名稱唯一且為你允許 AI 存取的對象。",wraplength=490).pack(anchor="w",pady=8)
        area=ttk.Frame(f)
        area.pack(fill="both",expand=True)
        txt=tk.Text(area,wrap="word",height=10)
        scroll=ttk.Scrollbar(area,orient="vertical",command=txt.yview)
        txt.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        txt.pack(side="left",fill="both",expand=True)
        for label,names in (("新增",added),("撤銷",removed),("類型變更",changed)):
            for name in sorted(names,key=str.casefold):
                txt.insert("end",f"{label}：{name}\n")
        txt.configure(state="disabled")
        answer=[]
        def accept():
            answer.append(True)
            dlg.destroy()
        row=ttk.Frame(f)
        row.pack(fill="x",pady=(12,0))
        ttk.Button(row,text="取消",command=dlg.destroy).pack(side="right")
        ttk.Button(row,text="確認變更",command=accept).pack(side="right",padx=8)
        dlg.protocol("WM_DELETE_WINDOW",dlg.destroy)
        self.root.wait_window(dlg)
        return bool(answer)

    def apply(self,candidate,title):
        before={n:c for n,c in rules(self.data).items() if c.get("read")}
        after={n:c for n,c in rules(candidate).items() if c.get("read")}
        added=set(after)-set(before)
        removed=set(before)-set(after)
        changed={n for n in set(before)&set(after) if before[n]!=after[n]}
        if not (added or removed or changed):
            self.status.set("沒有授權變更。")
            return
        if not self.confirm(title,added,removed,changed):
            return
        try:
            self.store.save(candidate,self.raw)
            self.data,self.raw=self.store.load()
            self.fill()
            self.status.set("已儲存授權並建立復原備份；之後 MCP 讀取新版白名單。")
        except Exception:
            messagebox.showerror("未儲存","變更未完成：設定無效、已被其他程式更新或無法寫入。請重載後再試。",parent=self.root)

    def change(self, grant):
        candidate=copy.deepcopy(self.data)
        existing=rules(candidate)
        for name in self.selected():
            if grant and name in self.discovered and not existing.get(name,{}).get("read"):
                existing[name]=dict(name=name,read=True,send=False,group=self.discovered[name]["group"])
            elif not grant and existing.get(name,{}).get("read"):
                del existing[name]
        candidate["chats"]=list(existing.values())
        self.apply(candidate,"確認批次授權" if grant else "確認撤銷授權")

    def backup(self):
        try:
            _,raw=self.store.load()
            p=self.store.backup(raw)
            self.status.set("備份完成："+p.name)
        except Exception:
            messagebox.showerror("備份失敗","無法建立安全備份。",parent=self.root)

    def restore(self):
        if not self.store.backups.exists():
            self.status.set("目前沒有備份。")
            return
        selected=filedialog.askopenfilename(parent=self.root,title="選擇授權備份",initialdir=self.store.backups,filetypes=[("設定備份","*.json")])
        if not selected:
            return
        try:
            self.apply(self.store.restore_candidate(selected,self.data),"確認復原授權")
        except Exception:
            messagebox.showerror("復原失敗","備份來源或安全設定不符。",parent=self.root)

    def reload(self):
        try:
            self.data,self.raw=self.store.load()
            self.fill()
            self.status.set("已重載本機設定。")
        except Exception:
            messagebox.showerror("重載失敗","唯讀安全設定無效。",parent=self.root)

def main():
    root=tk.Tk()
    try:
        Manager(root,PolicyStore(ROOT/"readonly-config.json"))
    except Exception:
        root.withdraw()
        messagebox.showerror("LINE Access Manager","無法載入安全設定，已停止。",parent=root)
        root.destroy()
        return
    root.mainloop()

if __name__=="__main__":
    main()
