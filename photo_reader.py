"""On-demand visible photo message crops. No LINE input, scrolling, cache or disk images."""
from __future__ import annotations
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile

POLICY = "photo-permissions.json"
MAX_PIXELS = 12_000_000
MAX_SIDE = 1600
MAX_IMAGES = 3

def policy_digest(raw):
    return hashlib.sha256(raw).hexdigest()

def photo_names(root, raw, allowed):
    """Fail closed on missing/malformed policy or any text-policy change."""
    try:
        p = root / POLICY
        if p.is_symlink() or p.stat().st_size > 65536:
            return set()
        obj = json.loads(p.read_bytes())
        if set(obj) != {"policy_sha256", "chats"} or obj["policy_sha256"] != policy_digest(raw):
            return set()
        if not isinstance(obj["chats"], list) or not all(isinstance(x, str) for x in obj["chats"]):
            return set()
        return set(obj["chats"]) & set(allowed)
    except (OSError, ValueError, TypeError):
        return set()

def save_permissions(root, raw, names):
    """Called only by the human-operated Dock, never by MCP."""
    if (root / "readonly-config.json").read_bytes() != raw:
        raise ValueError("Text permissions changed")
    fd, tmp = tempfile.mkstemp(prefix=".photo-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"policy_sha256": policy_digest(raw), "chats": sorted(set(names))}, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        if (root / "readonly-config.json").read_bytes() != raw:
            raise ValueError("Text permissions changed")
        os.replace(tmp, root / POLICY)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def contains(outer, inner):
    l,t,r,b = inner
    return outer[0] <= l < r <= outer[2] and outer[1] <= t < b <= outer[3]

def overlaps(a,b):
    return max(a[0],b[0]) < min(a[2],b[2]) and max(a[1],b[1]) < min(a[3],b[3])

def photo_rects(panel, client):
    from accessible_line.line_ui import _message_list
    from accessible_line.parsing import media_kind
    lst = _message_list(panel)
    bounds = tuple(lst.rect())
    result = []
    for node in lst.children():
        if node.control_type not in ("Text", "Image") or media_kind(node.name) != "photo":
            continue
        rect = tuple(node.rect())
        l,t,r,b = rect
        if not contains(bounds,rect) or not contains(client,rect):
            continue
        if not (48 <= r-l <= MAX_SIDE*2 and 48 <= b-t <= MAX_SIDE*2 and (r-l)*(b-t) <= MAX_PIXELS):
            continue
        if any(overlaps(rect,old) for old in result):
            raise ValueError("Ambiguous overlapping photo controls")
        result.append(rect)
    return sorted(result,key=lambda v:(v[1],v[0]))

def window_bounds(hwnd):
    import win32gui
    l,t,r,b = win32gui.GetClientRect(hwnd)
    a = win32gui.ClientToScreen(hwnd,(l,t))
    z = win32gui.ClientToScreen(hwnd,(r,b))
    return (*a,*z)

def foreground_uncovered(hwnd, rects):
    import win32gui
    from accessible_line.line_ui import LiveDesktop
    desktop=LiveDesktop()
    if desktop.foreground_window()!=hwnd or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
        raise ValueError("Bring the already-open approved chat to the foreground")
    # Do not trust screen pixels from obscuring apps or topmost overlays.
    for win in desktop.windows_above(hwnd):
        if win.usable and any(overlaps(tuple(win32gui.GetWindowRect(win.hwnd)),r) for r in rects):
            raise ValueError("Photo area is obscured")
    for l,t,r,b in rects:
        for x,y in ((l,t),(r-1,t),(l,b-1),(r-1,b-1),((l+r)//2,(t+b)//2)):
            if desktop.root_at(x,y)!=hwnd:
                raise ValueError("Photo area is obscured")

def snapshot(name, group):
    from accessible_line.line_ui import LineUi, live_windows
    from accessible_line.winapi import line_top_windows
    from accessible_line.line_ui import LiveDesktop
    hwnd = LiveDesktop().foreground_window()
    known = next((w for w in line_top_windows() if w.hwnd==hwnd and w.visible and not w.iconic),None)
    if known is None:
        raise ValueError("Bring the already-open approved chat to the foreground")
    ui = LineUi(live_windows)
    w,p,source = ui._locate(name,False,True,group,False)
    if w.info.hwnd != hwnd or w.info.pid != known.pid:
        raise ValueError("Foreground window is not the uniquely approved chat")
    client=window_bounds(hwnd)
    if (client[2]-client[0])*(client[3]-client[1]) > MAX_PIXELS:
        raise ValueError("Window exceeds capture size limit")
    rects=photo_rects(p,client)
    foreground_uncovered(hwnd,rects)
    return hwnd,known.pid,client,rects

def crop_client(img,client,rect):
    l,t,r,b=client
    if img.size!=(r-l,b-t) or not contains(client,rect):
        raise ValueError("Unexpected client capture geometry")
    x,y,z,w=rect
    return img.crop((x-l,y-t,z-l,w-t))

def encode_crop(img):
    from PIL import Image
    img = img.convert("RGB")
    if img.width < 48 or img.height < 48 or img.width * img.height > MAX_PIXELS:
        raise ValueError("Invalid photo crop")
    if all(lo==hi for lo,hi in img.getextrema()):
        raise ValueError("Blank or unavailable photo capture")
    img.thumbnail((MAX_SIDE,MAX_SIDE),Image.Resampling.LANCZOS)
    out=io.BytesIO()
    img.save(out,format="JPEG",quality=88,optimize=True)
    raw=out.getvalue()
    if len(raw)>2_000_000:
        raise ValueError("Photo crop exceeds size limit")
    return base64.b64encode(raw).decode("ascii")

def capture(name,group,indices,check,metadata_only):
    """One temporary UIA worker; no open/switch/scroll or persistent image storage."""
    from accessible_line.worker import UiaWorker
    from PIL import ImageGrab
    def perform():
        import ctypes
        u=ctypes.windll.user32
        # UIA uses physical screen coordinates; make this worker DPI aware.
        u.SetThreadDpiAwarenessContext.argtypes=[ctypes.c_void_p]
        u.SetThreadDpiAwarenessContext.restype=ctypes.c_void_p
        prev=u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if not prev:
            raise ValueError("DPI context unavailable")
        try:
            check()
            first=snapshot(name,group)
            hwnd,pid,client,rects=first
            if metadata_only:
                check()
                return len(rects),[]
            if not indices or len(indices)>MAX_IMAGES or len(set(indices))!=len(indices):
                raise ValueError("Choose one to three distinct visible photo indices")
            if any(type(i) is not int or i<1 or i>len(rects) for i in indices):
                raise ValueError("Photo index not visible")
            images=[]
            for i in indices:
                check()
                if snapshot(name,group)!=first:
                    raise ValueError("Chat or photo layout changed")
                rect=rects[i-1]
                # Window-specific capture (not a desktop screenshot). Crop to UIA message bounds.
                with ImageGrab.grab(window=hwnd) as img:
                    with crop_client(img,client,rect) as crop:
                        images.append(encode_crop(crop))
                if snapshot(name,group)!=first:
                    raise ValueError("Chat or photo layout changed")
                check()
            return len(rects),images
        finally:
            if prev:
                u.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev))
    worker=UiaWorker()
    try:
        return worker.call(perform,timeout=12)
    finally:
        worker.close()