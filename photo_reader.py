"""On-demand visible photo message crops. No LINE input, scrolling, cache or disk images."""
from __future__ import annotations
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time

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

def snapshot(name, group, include_scroll=False):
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
    basic=(hwnd,known.pid,client,rects)
    if not include_scroll:
        return basic
    from accessible_line.line_ui import _message_list
    lst=_message_list(p)
    bounds=tuple(lst.rect())
    if not contains(client,bounds) or min(bounds[2]-bounds[0],bounds[3]-bounds[1])<48:
        raise ValueError("Invalid message list geometry")
    x,y=(bounds[0]+bounds[2])//2,(bounds[1]+bounds[3])//2
    foreground_uncovered(hwnd,[(x,y,x+1,y+1)])
    # Keep a temporary, private viewport anchor; never return message names or hashes.
    anchors=[]
    for node in lst.children():
        if node.control_type in ("Text","Image"):
            rect=tuple(node.rect())
            if overlaps(bounds,rect):
                anchors.append((hashlib.sha256(node.name.encode("utf-8")).digest(),rect))
    if not anchors:
        raise ValueError("Cannot verify viewport position")
    return basic+(bounds,tuple(anchors))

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

MAX_SCROLLS = 8

def scan_pages(snapshot_fn, grab, wheel, guard, *, max_photos, max_scrolls, settle, active):
    """Bounded older-page scan; reverse wheel steps only while the same viewport is safe."""
    if type(max_photos) is not int or not 1 <= max_photos <= MAX_IMAGES:
        raise ValueError("Invalid photo limit")
    if type(max_scrolls) is not int or not 1 <= max_scrolls <= MAX_SCROLLS:
        raise ValueError("Invalid scroll limit")
    guard()
    initial=snapshot_fn()
    identity=initial[:3]+(initial[4],)
    def stable():
        guard()
        state=snapshot_fn()
        guard()
        if state[:3]+(state[4],)!=identity:
            raise ValueError("Chat or window changed")
        return state
    images=[]
    seen=set()
    steps=0
    restored=True
    stop="scroll_limit"
    state=initial
    try:
        for page in range(max_scrolls+1):
            if not active():
                raise ValueError("Photo scan deadline exceeded")
            for rect in reversed(state[3]):
                if stable()!=state:
                    raise ValueError("Photo layout changed")
                data=grab(state,rect)
                if stable()!=state:
                    raise ValueError("Photo layout changed")
                digest=hashlib.sha256(data.encode("ascii")).digest()
                if digest not in seen:
                    seen.add(digest)
                    images.append(data)
                if len(images)>=max_photos:
                    stop="photo_limit"
                    break
            if len(images)>=max_photos or page==max_scrolls:
                break
            before=stable()
            if before!=state:
                raise ValueError("Photo layout changed")
            wheel(before,1)
            steps+=1
            settle()
            state=stable()
            if state==before:
                stop="no_viewport_change"
                break
    finally:
        if steps:
            restored=False
            # Do not fight the user or send input after a guard failure or timeout.
            try:
                for _ in range(steps):
                    if not active():
                        break
                    now=stable()
                    if now==initial:
                        restored=True
                        break
                    wheel(now,-1)
                    settle()
                if not restored and active():
                    restored=stable()==initial
            except Exception:
                restored=False
    guard()
    return {"count":len(images),"scrolls":steps,"position_restored":restored,
            "stop_reason":stop,"order":"newer_to_older"},images

def scan(name,group,max_photos,max_scrolls,check):
    """Only posted wheel events in the authorized foreground message list."""
    from accessible_line.worker import UiaWorker
    from accessible_line.line_ui import InputGuard, LiveDesktop
    from accessible_line.postinput import LivePoster
    from PIL import ImageGrab
    cancelled=threading.Event()
    def perform():
        import ctypes
        u=ctypes.windll.user32
        u.SetThreadDpiAwarenessContext.argtypes=[ctypes.c_void_p]
        u.SetThreadDpiAwarenessContext.restype=ctypes.c_void_p
        prev=u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if not prev:
            raise ValueError("DPI context unavailable")
        try:
            desktop=LiveDesktop()
            poster=LivePoster()
            input_guard=InputGuard(desktop,lambda:True)
            input_guard.begin(wait=2.5,always=True)
            deadline=time.monotonic()+24
            def active():
                return not cancelled.is_set() and time.monotonic()<deadline
            def guard():
                if not active():
                    raise ValueError("Photo scan deadline exceeded")
                check()
                input_guard.check_always()
            def state():
                guard()
                return snapshot(name,group,True)
            def wheel(current,direction):
                guard()
                if state()!=current:
                    raise ValueError("Viewport changed before scroll")
                hwnd,_,_,_,bounds,_=current
                x=(bounds[0]+bounds[2])//2
                y=(bounds[1]+bounds[3])//2
                foreground_uncovered(hwnd,[(x,y,x+1,y+1)])
                guard()
                poster.wheel(hwnd,x,y,direction)
            def grab(current,rect):
                guard()
                hwnd,_,client,_,_,_=current
                with ImageGrab.grab(window=hwnd) as img:
                    with crop_client(img,client,rect) as crop:
                        return encode_crop(crop)
            return scan_pages(state,grab,wheel,guard,max_photos=max_photos,
                max_scrolls=max_scrolls,settle=lambda:time.sleep(0.45),active=active)
        finally:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev))
    worker=UiaWorker()
    try:
        return worker.call(perform,timeout=30)
    finally:
        cancelled.set()
        worker.close()
