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

def photo_rows(lst,client,include_anchors=False):
    from accessible_line.parsing import media_kind
    bounds=tuple(lst.rect())
    result=[]
    anchors=[]
    nearby=None
    for node in lst.children():
        rect=tuple(node.rect())
        if not overlaps(bounds,rect):
            if (include_anchors and rect[1]<bounds[1] and 48<=rect[3]-rect[1]<=bounds[3]-bounds[1]
                and bounds[1]-rect[1]<=max(600,bounds[3]-bounds[1])
                and node.control_type in ("Text","Image") and media_kind(node.name)=="photo"):
                dist=bounds[1]-rect[1]
                nearby=dist if nearby is None else min(nearby,dist)
            continue
        kind=node.control_type
        if kind not in ("Text","Image"):
            continue
        name=node.name
        if include_anchors:
            anchors.append((hashlib.sha256(name.encode("utf-8")).digest(),rect))
        if media_kind(name)!="photo":
            continue
        l,t,r,b=rect
        if not contains(bounds,rect) or not contains(client,rect):
            if include_anchors and rect[1]<bounds[1] and rect[3]-rect[1]<=bounds[3]-bounds[1]:
                dist=bounds[1]-rect[1]
                nearby=dist if nearby is None else min(nearby,dist)
            continue
        if not (48 <= r-l <= MAX_SIDE*2 and 48 <= b-t <= MAX_SIDE*2 and (r-l)*(b-t) <= MAX_PIXELS):
            continue
        if any(overlaps(rect,old) for old in result):
            raise ValueError("Ambiguous overlapping photo controls")
        result.append(rect)
    return sorted(result,key=lambda v:(v[1],v[0])),tuple(anchors),nearby

def photo_rects(panel,client):
    from accessible_line.line_ui import _message_list
    return photo_rows(_message_list(panel),client)[0]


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
    from accessible_line.line_ui import _message_list
    lst=_message_list(p)
    rects,anchors,nearby=photo_rows(lst,client,include_scroll)
    foreground_uncovered(hwnd,rects)
    basic=(hwnd,known.pid,client,rects)
    if not include_scroll:
        return basic
    bounds=tuple(lst.rect())
    if not contains(client,bounds) or min(bounds[2]-bounds[0],bounds[3]-bounds[1])<48:
        raise ValueError("Invalid message list geometry")
    x,y=(bounds[0]+bounds[2])//2,(bounds[1]+bounds[3])//2
    foreground_uncovered(hwnd,[(x,y,x+1,y+1)])
    if not anchors:
        raise ValueError("Cannot verify viewport position")
    return basic+(bounds,anchors,nearby)


def crop_client(img,client,rect):
    l,t,r,b=client
    if img.size!=(r-l,b-t) or not contains(client,rect):
        raise ValueError("Unexpected client capture geometry")
    x,y,z,w=rect
    return img.crop((x-l,y-t,z-l,w-t))

class UnavailablePhoto(ValueError):
    pass

def looks_like_placeholder(img):
    """Reject a small flat neutral square with a centred neutral placeholder icon.

    Conservative heuristic: only a tightly shaped tile is rejected. Actual photo
    availability still cannot be inferred exclusively from a UIA media label.
    """
    from collections import Counter, deque
    probe=img.convert("RGB")
    probe.thumbnail((600,600))
    w,h=probe.size
    px=probe.get_flattened_data() if hasattr(probe,"get_flattened_data") else list(probe.getdata())
    if w<45 or h<45:
        return False
    neutral=[((r+g+b)//3 if max(r,g,b)-min(r,g,b)<=5 else -100) for r,g,b in px]
    counts=Counter((v//8)*8+4 for v in neutral if v>=0)
    for tone,n in counts.most_common(6):
        if n<1400:
            continue
        mask=bytearray(abs(v-tone)<=8 for v in neutral)
        for seed in range(w*h):
            if not mask[seed]:
                continue
            mask[seed]=0
            q=deque([seed])
            minx=maxx=seed%w
            miny=maxy=seed//w
            total=0
            while q:
                i=q.popleft()
                x,y=i%w,i//w
                total+=1
                minx=min(minx,x); maxx=max(maxx,x)
                miny=min(miny,y); maxy=max(maxy,y)
                for j in (i-1 if x else -1,i+1 if x+1<w else -1,
                          i-w if y else -1,i+w if y+1<h else -1):
                    if j>=0 and mask[j]:
                        mask[j]=0
                        q.append(j)
            bw,bh=maxx-minx+1,maxy-miny+1
            if not (40<=bw<=180 and 40<=bh<=180 and 0.85<=bw/bh<=1.18
                    and 0.68<=total/(bw*bh)<=0.96):
                continue
            # The icon occupies a small central region; the surrounding tile is flat.
            cx,cy=(minx+maxx)//2,(miny+maxy)//2
            changes=[]
            outside=0
            for y in range(miny+bh//6,maxy-bh//6+1):
                for x in range(minx+bw//6,maxx-bw//6+1):
                    v=neutral[y*w+x]
                    if abs(v-tone)>12:
                        if v<0 or abs(v-tone)>85:
                            outside+=1
                        else:
                            changes.append((x,y))
            if len(changes)<bw*bh*0.035 or outside>bw*bh*0.015:
                continue
            xs,ys=zip(*changes)
            iw,ih=max(xs)-min(xs)+1,max(ys)-min(ys)+1
            if (0.2*bw<=iw<=0.55*bw and 0.2*bh<=ih<=0.55*bh and
                abs((min(xs)+max(xs))/2-cx)<=bw*.12 and
                abs((min(ys)+max(ys))/2-cy)<=bh*.12):
                return True
    return False

def encode_crop(img):
    from PIL import Image
    img = img.convert("RGB")
    if img.width < 48 or img.height < 48 or img.width * img.height > MAX_PIXELS:
        raise ValueError("Invalid photo crop")
    if all(lo==hi for lo,hi in img.getextrema()):
        raise UnavailablePhoto("Blank or unavailable photo capture")
    if looks_like_placeholder(img):
        raise UnavailablePhoto("Photo thumbnail is not loaded")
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

def viewport_offset(initial,current):
    """Consistent displacement of unique, unchanged visible row anchors."""
    from collections import Counter
    a,b=initial[5],current[5]
    ac,bc=Counter(k for k,_ in a),Counter(k for k,_ in b)
    by_key={k:r for k,r in b if bc[k]==1}
    offsets=[]
    for key,r in a:
        q=by_key.get(key)
        if ac[key]==1 and q and r[0]==q[0] and r[2]==q[2] and r[3]-r[1]==q[3]-q[1]:
            offsets.append(q[1]-r[1])
    if len(offsets)>=2 and max(offsets)-min(offsets)<=2:
        return sorted(offsets)[len(offsets)//2]
    return None

def scan_pages(snapshot_fn, grab, wheel, guard, *, max_photos, max_scrolls, settle, active, search_active=None):
    """Bounded older-page scan; reverse wheel steps only while the same viewport is safe."""
    if type(max_photos) is not int or not 1 <= max_photos <= MAX_IMAGES:
        raise ValueError("Invalid photo limit")
    if type(max_scrolls) is not int or not 1 <= max_scrolls <= MAX_SCROLLS:
        raise ValueError("Invalid scroll limit")
    search_active=search_active or active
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
    def restored_position(now):
        return now==initial or (now[:3]+(now[4],)==identity and
            viewport_offset(initial,now) in (-2,-1,0,1,2))
    images=[]
    seen=set()
    history=[]
    scrolls=0
    wheel_notches=0
    last_delta=None
    unavailable=0
    restored=True
    stop="scroll_limit"
    state=initial
    try:
        for page in range(max_scrolls+1):
            if not search_active():
                stop="search_time_limit"
                break
            for rect in reversed(state[3]):
                if not search_active():
                    stop="search_time_limit"
                    break
                guard()
                try:
                    data=grab(state,rect)
                except UnavailablePhoto:
                    data=None
                    unavailable+=1
                if stable()!=state:
                    raise ValueError("Photo layout changed")
                if data is None:
                    continue
                digest=hashlib.sha256(data.encode("ascii")).digest()
                if digest not in seen:
                    seen.add(digest)
                    images.append(data)
                if len(images)>=max_photos:
                    stop="photo_limit"
                    break
            if len(images)>=max_photos or page==max_scrolls or not search_active():
                if len(images)<max_photos and not search_active():
                    stop="search_time_limit"
                break
            before=state
            stride=1
            # Calibrate using an observed single notch, then accelerate only in
            # the confirmed blank gap before the next fully displayable photo.
            if len(before)>6 and last_delta and last_delta>0:
                height=before[4][3]-before[4][1]
                distance=before[6]
                limit=min(4,max(1,int((height-80)/last_delta)))
                if distance is not None:
                    limit=min(limit,max(1,int(distance/last_delta)-1))
                stride=limit
            wheel(before,stride)
            history.append(stride)
            scrolls+=1
            wheel_notches+=stride
            settle()
            state=stable()
            delta=viewport_offset(before,state)
            if stride==1 and delta is not None and delta>0:
                last_delta=delta
            if state==before:
                history.pop()
                stop="no_viewport_change"
                break
    finally:
        if history:
            restored=False
            # Do not fight the user or send input after a guard failure or timeout.
            try:
                now=stable()
                for stride in reversed(history):
                    if not active():
                        break
                    if restored_position(now):
                        restored=True
                        break
                    wheel(now,-stride)
                    settle()
                    now=stable()
                if not restored and active():
                    restored=restored_position(now)
                # If inverse wheel motion was asymmetric, only try one corrective notch
                # when matching anchors prove its direction and substantial displacement.
                if not restored and active():
                    delta=viewport_offset(initial,now)
                    if delta is not None and abs(delta)>=45:
                        wheel(now,-1 if delta>0 else 1)
                        settle()
                        restored=restored_position(stable())
            except Exception:
                restored=False
    guard()
    return {"count":len(images),"scrolls":scrolls,"wheel_notches":wheel_notches,"position_restored":restored,
            "stop_reason":stop,"unavailable_candidates":unavailable,"order":"newer_to_older"},images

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
            search_deadline=time.monotonic()+20
            deadline=time.monotonic()+48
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
                hwnd,pid,client,_,bounds,*_=current
                if group:
                    # Exact-title independent group windows cannot change chats in place.
                    # Still validate the foreground, PID and client geometry before every post.
                    import win32gui
                    from accessible_line.winapi import line_top_windows
                    if (win32gui.GetWindowText(hwnd)!=name or window_bounds(hwnd)!=client or
                        not any(w.hwnd==hwnd and w.pid==pid and w.visible and not w.iconic for w in line_top_windows())):
                        raise ValueError("Group window changed before scroll")
                elif state()!=current:
                    raise ValueError("Viewport changed before scroll")
                x=(bounds[0]+bounds[2])//2
                y=(bounds[1]+bounds[3])//2
                foreground_uncovered(hwnd,[(x,y,x+1,y+1)])
                guard()
                for _ in range(abs(direction)):
                    guard()
                    foreground_uncovered(hwnd,[(x,y,x+1,y+1)])
                    poster.wheel(hwnd,x,y,1 if direction>0 else -1)
            def grab(current,rect):
                guard()
                hwnd,_,client,*_=current
                with ImageGrab.grab(window=hwnd) as img:
                    with crop_client(img,client,rect) as crop:
                        return encode_crop(crop)
            return scan_pages(state,grab,wheel,guard,max_photos=max_photos,
                max_scrolls=max_scrolls,settle=lambda:time.sleep(0.45),active=active,
                search_active=lambda:active() and time.monotonic()<search_deadline)
        finally:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev))
    worker=UiaWorker()
    try:
        return worker.call(perform,timeout=52)
    finally:
        cancelled.set()
        worker.close()
