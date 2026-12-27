"""On-demand authorized LINE photo reads, bounded scrolling and opt-in preview; no sending or image files."""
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
from collections import Counter
from statistics import median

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

def snapshot(name, group, include_scroll=False, query=None, stitch=None, collect=False):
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
    if query is None:
        rects,anchors,nearby=photo_rows(lst,client,include_scroll)
        details=None
    else:
        rects,anchors,nearby,details=filtered_photo_rows(lst,client,query)
    foreground_uncovered(hwnd,rects)
    if query is not None and query.preview:
        from PIL import ImageGrab
        observations=[]
        for key,full,clip,day,sender in details[6]:
            layout=None
            if stitch is not None:
                if collect:
                    stitch.register(key,full)
                    if stitch.needs_pixels(key) and min(clip[2]-clip[0],clip[3]-clip[1])>=8:
                        with ImageGrab.grab(bbox=clip,all_screens=True) as crop:
                            stitch.add(key,full,clip,crop)
                layout=stitch.layout(key)
            elif min(clip[2]-clip[0],clip[3]-clip[1])>=65:
                with ImageGrab.grab(bbox=clip,all_screens=True) as crop:
                    layout=detect_layout(crop,clip[1]>full[1],clip[3]<full[3])
            observations.append((key,full,clip,day,sender,layout or None))
        details=details[:6]+(tuple(observations),)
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
    result=basic+(bounds,anchors,nearby)
    return result if details is None else result+(details,)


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


# v0.3.0: strictly scoped, in-memory multi-batch photo search.
from dataclasses import dataclass,field
from datetime import date,timedelta,datetime
import re
import secrets

MAX_SESSION_ROUNDS=64
MAX_SESSION_PHOTOS=100
SESSION_IDLE_SECONDS=300

def separator_date(raw,today):
    """Do not infer a year for ambiguous yearless date separators."""
    from accessible_line.parsing import DATE_RE
    raw=raw.strip()
    if not DATE_RE.fullmatch(raw):
        return False,None
    if raw in ("Today","今天"):
        return True,today
    if raw in ("Yesterday","昨天","昨日"):
        return True,today-timedelta(days=1)
    m=re.match(r"^(\d{4})[年/.-](\d{1,2})[月/.-](\d{1,2})",raw)
    if m:
        try:return True,date(*map(int,m.groups()))
        except ValueError:return True,None
    for fmt in ("%B %d, %Y","%b %d, %Y","%a, %B %d, %Y","%A, %B %d, %Y"):
        try:return True,datetime.strptime(raw,fmt).date()
        except ValueError:pass
    return True,None

def photo_sender(raw):
    from accessible_line.parsing import media_kind
    if media_kind(raw)!="photo":
        return None,False
    match=re.fullmatch(r"(?:(?P<sender>.+), )?(?:Photos|照片)(?:, .+)?",raw)
    if not match:
        return None,False
    return match.group("sender"),True

@dataclass(frozen=True)
class PhotoQuery:
    start: date
    end: date
    sender: str | None
    today: date
    preview: bool=False
    thumbnail_fallback: bool=False
    @classmethod
    def create(cls,start,end,sender=None,today=None,preview=False,thumbnail_fallback=False):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",start) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",end):
            raise ValueError("Use YYYY-MM-DD dates")
        a,b=date.fromisoformat(start),date.fromisoformat(end)
        today=today or date.today()
        if a>b or b>today or (b-a).days>366:
            raise ValueError("Invalid or overlong date range")
        if sender is not None and (not sender.strip() or len(sender)>150):
            raise ValueError("Invalid exact sender")
        if preview and sender is None:raise ValueError("Preview requires exact sender")
        if thumbnail_fallback and not preview:raise ValueError("Thumbnail fallback requires preview consent")
        return cls(a,b,sender,today,bool(preview),bool(thumbnail_fallback))

def filtered_photo_rows(lst,client,query):
    """Attach only verified date/sender context to eligible photo rows.

    All names remain temporary in the UIA worker. Only matching photo metadata
    and hashed visible anchors enter the session state; no message text escapes.
    """
    bounds=tuple(lst.rect())
    visible=[]; anchors=[]; nearest=None; current=None; previous=None
    preview_rows=[];row_keys=set();ambiguous_keys=set()
    dates=[]; unresolved=False; unavailable=0; unknown=0; last_bottom=None
    last_top=None
    for node in lst.children():
        if node.control_type not in ("Text","Image"):
            continue
        rect=tuple(node.rect())
        name=node.name.strip()
        if last_top is not None and rect[1]<last_top-2:
            raise ValueError("Message order not verified")
        last_top=rect[1]; last_bottom=rect[3]
        shown=overlaps(bounds,rect)
        if shown:
            anchors.append((hashlib.sha256(name.encode("utf-8")).digest(),rect))
        is_date,parsed=separator_date(name,query.today)
        if is_date:
            if parsed is not None and previous is not None and parsed<previous:
                raise ValueError("Chronological order not verified")
            current=parsed
            if parsed is not None:previous=parsed
            if shown and current is not None:dates.append(current)
            continue
        if shown and current is not None:dates.append(current)
        sender,is_photo=photo_sender(name)
        if not is_photo:continue
        # Known out-of-scope dates or senders cannot affect this query's coverage.
        if current is not None and not query.start<=current<=query.end:continue
        if query.sender is not None and sender is not None and sender!=query.sender:continue
        if current is None or (query.sender is not None and sender is None):
            if shown:
                unknown+=1;unresolved=True
            continue
        l,t,r,b=rect
        if query.preview:
            key=(hashlib.sha256(name.encode("utf-8")).digest(),current.isoformat(),r-l,b-t)
            if key in row_keys:ambiguous_keys.add(key)
            row_keys.add(key)
            if shown:
                clip=(max(l,bounds[0],client[0]),max(t,bounds[1],client[1]),
                    min(r,bounds[2],client[2]),min(b,bounds[3],client[3]))
                if min(clip[2]-clip[0],clip[3]-clip[1])>0:
                    preview_rows.append((key,rect,clip,current.isoformat(),sender))
            if t<bounds[1] and bounds[1]-t<=max(600,bounds[3]-bounds[1]):
                dist=bounds[1]-t
                nearest=dist if nearest is None else min(nearest,dist)
            continue
        if shown and (b-t>bounds[3]-bounds[1] or r-l>bounds[2]-bounds[0]):
            unavailable+=1
        if t<bounds[1] and 48<=b-t<=bounds[3]-bounds[1]:
            dist=bounds[1]-t
            if dist<=max(600,bounds[3]-bounds[1]):
                nearest=dist if nearest is None else min(nearest,dist)
        if not contains(bounds,rect) or not contains(client,rect):
            continue
        if not (48<=r-l<=MAX_SIDE*2 and 48<=b-t<=MAX_SIDE*2 and (r-l)*(b-t)<=MAX_PIXELS):
            unavailable+=1
            continue
        if any(overlaps(rect,old[0]) for old in visible):
            raise ValueError("Ambiguous photo rows")
        visible.append((rect,current.isoformat(),sender))
    visible.sort(key=lambda x:(x[0][1],x[0][0]))
    # Reaching a strictly older verified row is sufficient only with chronological dates.
    crossed=bool(dates and min(dates)<query.start)
    latest=last_bottom is not None and last_bottom<=bounds[3]+2
    details=(tuple(visible),crossed,latest,unknown,unavailable,unresolved)
    if query.preview:
        preview_rows=tuple(row for row in preview_rows if row[0] not in ambiguous_keys)
        details=((),crossed,latest,unknown,unavailable,unresolved or bool(ambiguous_keys),preview_rows)
        return [row[2] for row in preview_rows],tuple(anchors),nearest,details
    return [x[0] for x in visible],tuple(anchors),nearest,details

def image_fingerprint(encoded):
    """Exact crop digest plus compact non-image perceptual descriptors."""
    from PIL import Image
    raw=base64.b64decode(encoded,validate=True)
    exact=hashlib.sha256(raw).digest()
    with Image.open(io.BytesIO(raw)) as im:
        rgb=im.convert("RGB");w,h=rgb.size
        center=rgb.crop((int(w*.18),int(h*.12),int(w*.86),int(h*.78)))
        if min(center.size)<8:return exact,None
        gray=center.convert("L").resize((9,8),Image.Resampling.LANCZOS)
        px=gray.get_flattened_data() if hasattr(gray,"get_flattened_data") else list(gray.getdata())
        dhash=sum(1<<(y*8+x) for y in range(8) for x in range(8) if px[y*9+x]>px[y*9+x+1])
        hist=center.resize((32,32)).histogram()
        bins=tuple(sum(hist[i:i+32]) for i in range(0,len(hist),32))
        ratio=round(center.width/center.height,2)
    return exact,(ratio,dhash,bins)

def possible_same_photo(a,b):
    if a[0]==b[0]:return True
    if a[1] is None or b[1] is None:return False
    ar,ah,av=a[1];br,bh,bv=b[1]
    return (abs(ar-br)<=0.03*max(ar,br) and (ah^bh).bit_count()<=3
            and sum(abs(x-y) for x,y in zip(av,bv))<=120)

@dataclass
class PhotoSearchSession:
    name: str
    group: bool
    query: PhotoQuery
    check: object
    token: str=field(default_factory=lambda:secrets.token_urlsafe(24))
    initial: object=None
    current: object=None
    input_tick: int | None=None
    history: list=field(default_factory=list)
    seen: list=field(default_factory=list)
    processed: set=field(default_factory=set)
    delta: int | None=None
    rounds: int=0
    no_progress: int=0
    notches: int=0
    count: int=0
    duplicates: int=0
    possible_duplicates: int=0
    unavailable: int=0
    unknown: int=0
    reported_pages: set=field(default_factory=set)
    phase: str="searching"
    reason: str="batch_limit"
    restored: bool | None=None
    latest: bool=False
    uncertain: bool=False
    coverage: object=None
    stitch: object=None
    touched: float=field(default_factory=time.monotonic)

def session_identity(st):
    return st[:3]+(st[4],)

def session_position(a,b):
    return a==b or (session_identity(a)==session_identity(b) and viewport_offset(a,b) in (-2,-1,0,1,2))

def session_batch(session,snapshot_fn,grab,wheel,guard,settle,active,search_active,batch_size=3,cancel=False):
    """A bounded batch. Search state spans calls, with no UI work between calls."""
    guard()
    now=snapshot_fn()
    guard()
    if session.initial is None:
        session.initial=session.current=now
        session.latest=now[7][2]
    elif session_identity(now)!=session_identity(session.initial) or not session_position(session.current,now):
        raise ValueError("Viewport changed between batches")
    session.current=now
    def stable():
        guard()
        out=snapshot_fn()
        guard()
        if session_identity(out)!=session_identity(session.initial):
            raise ValueError("Target window changed")
        return out
    images=[]; meta=[]
    if session.query.preview and session.coverage is None:
        session.coverage=AlbumCoverage()
    if cancel:
        session.phase="restoring";session.reason="cancelled"
    batch_rounds=0
    while session.phase=="searching" and search_active():
        st=session.current
        matches,crossed,_,unknown,unavailable,unresolved=st[7][:6]
        candidates=[(rect,day,sender,None,None) for rect,day,sender in matches]
        if session.query.preview:
            for row_key,full,clip,day,sender,layout in st[7][6]:
                ids=session.coverage.observe(row_key,layout,clip[0]-full[0],clip[1]-full[1])
                if layout:
                    for idx,(l,t,r,b) in zip(ids,layout[0]):
                        if not session.coverage.is_read(row_key,idx):
                            candidates.append(((l+clip[0],t+clip[1],r+clip[0],b+clip[1]),day,sender,row_key,idx))
        page_key=hashlib.sha256(repr(st[5]).encode()).digest()
        if page_key not in session.reported_pages:
            session.reported_pages.add(page_key)
            session.unknown+=unknown;session.unavailable+=unavailable
            session.uncertain|=unresolved
        for rect,day,sender,row_key,idx in reversed(candidates):
            if len(images)>=batch_size or not search_active():break
            key=(rect,day,sender)
            if key in session.processed:continue
            guard()
            try:data=grab(st,rect)
            except UnavailablePhoto:data=None
            if stable()!=st:raise ValueError("Photo layout changed")
            session.processed.add(key)
            if data is None:
                if not session.query.preview:session.unavailable+=1
                continue
            if session.query.preview:session.coverage.mark_read(row_key,idx)
            fp=image_fingerprint(data)
            if any(fp[0]==old[0] for old in session.seen):
                session.duplicates+=1;continue
            similar=next((i+1 for i,old in enumerate(session.seen) if possible_same_photo(fp,old)),None)
            if similar is not None:session.possible_duplicates+=1
            session.seen.append(fp);session.count+=1
            images.append(data);meta.append({"date":day,"sender":sender,"photo_number":session.count,
                "possible_duplicate_of":similar})
            if session.count>=MAX_SESSION_PHOTOS:
                session.phase="restoring";session.reason="session_photo_limit";break
        if session.phase!="searching":break
        if len(images)>=batch_size or not search_active():break
        if crossed:
            session.phase="restoring";session.reason="date_range_crossed";break
        if session.rounds>=MAX_SESSION_ROUNDS:
            session.phase="restoring";session.reason="session_scroll_limit";break
        if batch_rounds>=8:break
        stride=1
        if session.delta:
            height=st[4][3]-st[4][1]
            stride=min(4,max(1,int((height-80)/session.delta)))
            if st[6] is not None:stride=min(stride,max(1,int(st[6]/session.delta)-1))
        if session.query.preview and st[7][6]:stride=1
        guard()
        wheel(st,stride)
        session.history.append(stride);session.rounds+=1;session.notches+=stride;batch_rounds+=1
        settle()
        after=stable()
        session.current=after
        if after[5]==st[5] and after[3]==st[3]:
            session.history.pop()
            session.no_progress+=1
            if session.no_progress>=2:
                session.phase="restoring";session.reason="no_viewport_change";break
            # One more attempt permits LINE to load an older page asynchronously.
            continue
        session.no_progress=0
        d=viewport_offset(st,after)
        if stride==1 and d is not None and d>0:session.delta=d
        session.processed.clear()
    # Only once searching has finished or the caller explicitly cancels.
    if session.phase=="restoring":
        while active():
            st=session.current
            if session_position(session.initial,st):
                session.restored=True;session.phase="done";break
            if not session.history:
                session.restored=False;session.phase="done";break
            stride=session.history[-1]
            guard();wheel(st,-stride);settle()
            session.current=stable()
            session.history.pop()
    guard()
    session.touched=time.monotonic()
    coverage=session.coverage.counts() if session.coverage is not None else {}
    complete=(session.phase=="done" and session.restored is True and session.reason=="date_range_crossed" and session.latest
              and session.unknown==0 and session.unavailable==0 and not session.uncertain
              and coverage.get("incomplete_messages",0)==0)
    reason=session.reason if session.phase!="searching" else ("photo_batch_limit" if len(images)>=batch_size else "search_time_or_round_limit")
    return {"session_id":session.token,"phase":session.phase,"reason":reason,
        "count":len(images),"total_unique":session.count,"duplicates_skipped":session.duplicates,"possible_duplicates":session.possible_duplicates,
        "unavailable_candidates":session.unavailable,"unknown_metadata_candidates":session.unknown,
        "rounds":session.rounds,"wheel_notches":session.notches,"position_restored":session.restored,
        "complete_verified":complete,"date_boundary_reached":session.reason=="date_range_crossed","started_at_latest":session.latest,
        "photos":meta,"order":"newer_to_older","more":session.phase!="done",**coverage},images

def run_photo_batch(session,batch_size=3,cancel=False):
    from accessible_line.worker import UiaWorker
    from accessible_line.line_ui import InputGuard,LiveDesktop
    from accessible_line.postinput import LivePoster
    from accessible_line.winapi import line_top_windows
    from PIL import ImageGrab
    cancelled=threading.Event()
    def perform():
        import ctypes,win32gui
        u=ctypes.windll.user32
        u.SetThreadDpiAwarenessContext.argtypes=[ctypes.c_void_p]
        u.SetThreadDpiAwarenessContext.restype=ctypes.c_void_p
        prev=u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if not prev:raise ValueError("DPI context unavailable")
        try:
            desktop=LiveDesktop();poster=LivePoster();idle=InputGuard(desktop,lambda:True)
            if session.input_tick is not None and desktop.last_input()!=session.input_tick:
                raise ValueError("User interacted between batches")
            idle.begin(wait=2.5,always=True)
            if session.input_tick is None:session.input_tick=desktop.last_input()
            deadline=time.monotonic()+44; search_deadline=time.monotonic()+20; restore_deadline=time.monotonic()+39
            def alive():return not cancelled.is_set() and time.monotonic()<deadline
            def active():return alive() and time.monotonic()<restore_deadline
            def guard():
                if not alive():raise ValueError("Batch deadline")
                session.check();idle.check_always()
                if desktop.last_input()!=session.input_tick:raise ValueError("User input")
            if session.query.preview and session.stitch is None:
                session.stitch=RowStitch()
            def state():
                guard()
                return snapshot(session.name,session.group,True,session.query,session.stitch,
                    session.phase=="searching" and not cancel)
            def wheel(st,direction):
                guard()
                hwnd,pid,client,_,bounds,*_=st
                if session.group:
                    if (win32gui.GetWindowText(hwnd)!=session.name or window_bounds(hwnd)!=client or
                        not any(w.hwnd==hwnd and w.pid==pid and w.visible and not w.iconic for w in line_top_windows())):
                        raise ValueError("Target group changed")
                elif state()!=st:raise ValueError("Target chat changed")
                x=(bounds[0]+bounds[2])//2;y=(bounds[1]+bounds[3])//2
                for _ in range(abs(direction)):
                    guard();foreground_uncovered(hwnd,[(x,y,x+1,y+1)])
                    poster.wheel(hwnd,x,y,1 if direction>0 else -1)
            def grab(st,rect):
                guard()
                hwnd,_,client,*_=st
                if session.query.preview:
                    if state()!=st:raise ValueError("Preview tile layout changed")
                    def cleanup_guard():
                        idle.check_always()
                        if desktop.last_input()!=session.input_tick:raise ValueError("User input")
                    verified=[]
                    for key,full,clip,day,sender,layout in st[7][6]:
                        if not layout:continue
                        for i,(l,t,r,b) in enumerate(layout[0]):
                            if (l+full[0],t+full[1],r+full[0],b+full[1])==rect and contains(clip,rect):
                                verified.append((key,i))
                    if len(verified)!=1:raise ValueError("Ambiguous stitched tile")
                    key,i=verified[0]
                    try:
                        for preview_attempt in range(2):
                            try:
                                data=capture_preview(hwnd,session.name,rect,guard,cleanup_guard,
                                    lambda:state()==st,lambda image:session.stitch.verify_tile(key,i,image))
                                return data,"preview"
                            except UnavailablePhoto as exc:
                                # A native click may be ignored while the viewer is
                                # initializing. Retry only that case, or a transient
                                # thumb mismatch, once and within the time budget.
                                if (preview_attempt or str(exc) not in ("Photo preview not opened","Current thumbnail differs from stitched tile")
                                    or time.monotonic()+5>=restore_deadline):raise
                                guard();time.sleep(.35)
                                if state()!=st:raise ValueError("Preview retry tile changed")
                                foreground_uncovered(hwnd,[rect])
                    except UnavailablePhoto:
                        if not session.query.thumbnail_fallback:raise
                        # Never bypass a safety error.
                        for attempt in range(3):
                            guard()
                            try:
                                if state()!=st:raise ValueError("Fallback tile layout changed")
                                foreground_uncovered(hwnd,[rect])
                                break
                            except ValueError as exc:
                                if str(exc)!="Photo area is obscured" or attempt==2:raise
                                time.sleep(.45)
                        with ImageGrab.grab(bbox=rect,all_screens=True) as thumb:
                            guard()
                            if state()!=st:raise ValueError("Fallback tile layout changed")
                            foreground_uncovered(hwnd,[rect])
                            if not session.stitch.verify_tile(key,i,thumb):
                                raise UnavailablePhoto("Fallback thumbnail differs from stitched tile")
                            return encode_crop(thumb),"thumbnail"
                foreground_uncovered(hwnd,[rect])
                with ImageGrab.grab(window=hwnd) as img:
                    with crop_client(img,client,rect) as crop:return encode_crop(crop)
            runner=stitched_session_batch if session.query.preview else session_batch
            return runner(session,state,grab,wheel,guard,lambda:time.sleep(.45),active,
                lambda:alive() and time.monotonic()<search_deadline,batch_size,cancel)
        finally:u.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev))
    worker=UiaWorker()
    try:return worker.call(perform,timeout=49)
    finally:cancelled.set();worker.close()

# Cross-viewport row stitching. All pixels are temporary and memory-only.
class RowStitch:
    """Assemble one verified UIA message at its own row-local coordinates.

    An overlap must agree before new pixels join a partial row. The completed
    canvas is discarded immediately after layout detection; subsequent passes
    keep only geometry and success flags.
    """
    MAX_BYTES=16*1024*1024

    def __init__(self):
        self.rows={};self.bytes=0

    def register(self,key,full):
        w,h=full[2]-full[0],full[3]-full[1]
        if key not in self.rows:
            self.rows[key]={"size":(w,h),"canvas":None,"covered":bytearray(h) if 0<h<=1600 else bytearray(),
                "layout":None,"read":set(),"qualities":{},"attempts":{},"signatures":(),
                "invalid":not (140<=w<=1600 and 80<=h<=1600)}
        elif self.rows[key]["size"]!=(w,h):
            self.reject(key)

    def needs_pixels(self,key):
        row=self.rows[key]
        return not row["invalid"] and row["layout"] is None

    def release(self,row):
        canvas=row["canvas"]
        if canvas is not None:
            self.bytes-=canvas.width*canvas.height*3
            canvas.close();row["canvas"]=None
        row["covered"]=bytearray()

    def reject(self,key):
        row=self.rows[key];row["invalid"]=True;row["layout"]=None;row["signatures"]=()
        self.release(row)

    def add(self,key,full,clip,image):
        from PIL import Image,ImageChops,ImageStat
        row=self.rows[key]
        if not self.needs_pixels(key):return
        w,h=row["size"]
        x,y=clip[0]-full[0],clip[1]-full[1]
        cw,ch=clip[2]-clip[0],clip[3]-clip[1]
        if x!=0 or cw!=w or y<0 or y+ch>h or image.size!=(cw,ch):
            self.reject(key);return
        canvas=row["canvas"];covered=row["covered"]
        if canvas is None:
            size=w*h*3
            if self.bytes+size>self.MAX_BYTES:
                self.reject(key);return
            canvas=Image.new("RGB",(w,h));row["canvas"]=canvas;self.bytes+=size
        with image.convert("RGB") as rgb:
            overlap=[j for j in range(y,y+ch) if covered[j]]
            if any(covered) and not all(covered[y:y+ch]) and len(overlap)<6:
                # A gap means the next viewport must overlap an existing strip.
                # Do not assemble disconnected fragments with an uncertain identity.
                return
            for a,b in _runs(overlap):
                if b-a<6:continue
                region=(int(w*.15),a,int(w*.90),b)
                with canvas.crop(region) as previous, rgb.crop((region[0],a-y,region[2],b-y)) as incoming:
                    diff=ImageChops.difference(previous,incoming)
                    if sum(ImageStat.Stat(diff).mean)/3>12:
                        self.reject(key);return
            for a,b in _runs([j for j in range(y,y+ch) if not covered[j]]):
                with rgb.crop((0,a-y,w,b-y)) as stripe:canvas.paste(stripe,(0,a))
                covered[a:b]=b"\x01"*(b-a)
        if all(covered):
            layout=detect_layout(canvas)
            if not layout:self.reject(key);return
            row["layout"]=layout
            signatures=[]
            for box in layout[0]:
                with canvas.crop(box) as tile:signatures.append((self.signature(tile),self.core_signature(tile)))
            row["signatures"]=tuple(signatures);self.release(row)

    def layout(self,key):
        row=self.rows.get(key)
        return row["layout"] if row and not row["invalid"] else None

    def finish(self):
        for key,row in self.rows.items():
            if not row["layout"]:self.reject(key)

    @staticmethod
    def signature(image):
        from PIL import Image
        with image.convert("RGB").resize((8,8),Image.Resampling.BILINEAR) as thumb:
            return tuple(thumb.tobytes())

    @staticmethod
    def core_signature(image,dx=0,dy=0):
        # Ignore rounded corners, seams and transient edge overlays. The
        # small translation is bounded inside the *same* verified tile.
        from PIL import Image
        w,h=image.size
        x,y=round(w*.16),round(h*.16)
        with image.crop((x+dx,y+dy,w-x+dx,h-y+dy)) as core:
            with core.convert("RGB").resize((12,12),Image.Resampling.BILINEAR) as sampled:
                return tuple(sampled.tobytes())

    @staticmethod
    def signature_distance(a,b):
        return sum(abs(x-y) for x,y in zip(a,b))/len(a)

    def verify_tile(self,key,index,image):
        row=self.rows[key]
        current=self.signature(image);expected,core=row["signatures"][index]
        distance=self.signature_distance
        if distance(current,expected)<=10:return True
        # Relocate only within the exact UIA row and cell. Require a strong,
        # unique match to the stored core; never replace the reference with
        # an unverified later frame or search an adjacent cell.
        if distance(current,expected)>30:return False
        w,h=image.size;dx,dy=max(1,round(w*.025)),max(1,round(h*.025))
        if max(max(core[c::3])-min(core[c::3]) for c in range(3))<35:return False
        for x,y in ((0,0),(-dx,0),(dx,0),(0,-dy),(0,dy),(-dx,-dy),(dx,dy),(-dx,dy),(dx,-dy)):
            candidate=self.core_signature(image,x,y)
            score=distance(candidate,core)
            if score>8:continue
            if any(distance(candidate,other[1])<score+4 for i,other in enumerate(row["signatures"]) if i!=index):
                continue
            return True
        return False

    def can_attempt(self,key,index):
        return self.rows[key]["attempts"].get(index,0)<3

    def mark_attempt(self,key,index):
        attempts=self.rows[key]["attempts"];attempts[index]=attempts.get(index,0)+1

    def mark_read(self,key,index,quality="preview"):
        if quality not in ("preview","thumbnail"):raise ValueError("Invalid photo quality")
        self.rows[key]["read"].add(index)
        self.rows[key]["qualities"][index]=quality

    def is_read(self,key,index):
        return index in self.rows[key]["read"]

    def counts(self):
        totals=[len(row["layout"][0]) if row["layout"] and not row["invalid"] else None
                for row in self.rows.values()]
        return {"photo_messages":len(totals),"tiles_detected":sum(n or 0 for n in totals),
            "tiles_read":sum(len(row["read"]) for row in self.rows.values()),
            "preview_tiles_read":sum(list(row["qualities"].values()).count("preview") for row in self.rows.values()),
            "thumbnail_tiles_read":sum(list(row["qualities"].values()).count("thumbnail") for row in self.rows.values()),
            "incomplete_messages":sum(n is None or len(row["read"])!=n for n,row in zip(totals,self.rows.values()))}

def stitched_session_batch(session,snapshot_fn,grab,wheel,guard,settle,active,search_active,batch_size=3,cancel=False):
    """First discover/stitch every row, then read verified cells on the reverse pass."""
    guard();now=snapshot_fn();guard()
    if session.initial is None:
        session.initial=session.current=now;session.latest=now[7][2]
    elif session_identity(now)!=session_identity(session.initial) or not session_position(session.current,now):
        raise ValueError("Viewport changed between batches")
    session.current=now
    stitch=session.stitch
    if stitch is None:raise ValueError("Missing stitch session")
    def stable():
        for i in range(3):
            guard()
            try:out=snapshot_fn()
            except ValueError as e:
                if str(e)!="Photo area is obscured" or i==2:raise
                # A recently closed native preview can briefly leave an overlay.
                # Recheck only, never click or scroll until the obstruction is gone.
                settle();continue
            guard()
            if session_identity(out)!=session_identity(session.initial):raise ValueError("Target window changed")
            return out
        raise ValueError("Photo area is obscured")
    def restore_step():
        st=session.current
        if session_position(session.initial,st):
            session.restored=True;session.phase="done";return
        if not session.history:
            session.restored=False;session.phase="done";return
        stride=session.history[-1]
        guard();wheel(st,-stride);settle()
        session.current=stable();session.history.pop();session.processed.clear()
    images=[];meta=[];batch_rounds=0
    if cancel:
        stitch.finish();session.phase="restoring";session.reason="cancelled"
    while session.phase=="searching" and search_active():
        st=session.current;_,crossed,_,unknown,unavailable,unresolved=st[7][:6]
        page_key=hashlib.sha256(repr(st[5]).encode()).digest()
        if page_key not in session.reported_pages:
            session.reported_pages.add(page_key);session.unknown+=unknown
            session.unavailable+=unavailable;session.uncertain|=unresolved
        if crossed:
            stitch.finish();session.phase="reading";session.reason="date_range_crossed";break
        if session.rounds>=MAX_SESSION_ROUNDS:
            stitch.finish();session.phase="restoring";session.reason="session_scroll_limit";break
        if batch_rounds>=8:break
        stride=1
        if session.delta:
            stride=min(4,max(1,int((st[4][3]-st[4][1]-80)/session.delta)))
            if st[6] is not None:stride=min(stride,max(1,int(st[6]/session.delta)-1))
        if st[7][6]:stride=1
        guard();wheel(st,stride);session.history.append(stride)
        session.rounds+=1;session.notches+=stride;batch_rounds+=1
        settle();after=stable();session.current=after
        if after[5]==st[5] and after[3]==st[3]:
            session.history.pop();session.no_progress+=1
            if session.no_progress>=2:
                stitch.finish();session.phase="restoring";session.reason="no_viewport_change";break
        else:
            session.no_progress=0
            d=viewport_offset(st,after)
            if stride==1 and d is not None and d>0:session.delta=d
    while session.phase=="reading" and search_active():
        st=session.current
        for key,full,clip,day,sender,layout in reversed(st[7][6]):
            if not layout:continue
            for idx,(l,t,r,b) in reversed(list(enumerate(layout[0]))):
                if len(images)>=batch_size or not search_active():break
                rect=(l+full[0],t+full[1],r+full[0],b+full[1])
                if stitch.is_read(key,idx) or not stitch.can_attempt(key,idx) or not contains(clip,rect):continue
                attempt=(key,idx,rect)
                if attempt in session.processed:continue
                guard()
                try:data=grab(st,rect)
                except UnavailablePhoto:data=None
                if stable()!=st:raise ValueError("Photo layout changed")
                session.processed.add(attempt);stitch.mark_attempt(key,idx)
                if data is None:continue
                data,quality=data if isinstance(data,tuple) else (data,"preview")
                if quality=="thumbnail" and not session.query.thumbnail_fallback:
                    raise ValueError("Thumbnail fallback not authorized")
                stitch.mark_read(key,idx,quality)
                fp=image_fingerprint(data)
                if any(fp[0]==old[0] for old in session.seen):
                    session.duplicates+=1;continue
                similar=next((i+1 for i,old in enumerate(session.seen) if possible_same_photo(fp,old)),None)
                if similar is not None:session.possible_duplicates+=1
                session.seen.append(fp);session.count+=1
                images.append(data);meta.append({"date":day,"sender":sender,"photo_number":session.count,
                    "possible_duplicate_of":similar,"quality":quality,"preview_verified":quality=="preview"})
                if session.count>=MAX_SESSION_PHOTOS:
                    session.phase="restoring";session.reason="session_photo_limit";break
            if session.phase!="reading" or len(images)>=batch_size or not search_active():break
        if session.phase!="reading" or len(images)>=batch_size or not search_active():break
        if stitch.counts()["incomplete_messages"]==0:
            session.phase="restoring";break
        restore_step()
    if session.phase=="restoring":
        while active() and session.phase=="restoring":restore_step()
    guard();session.touched=time.monotonic()
    coverage=stitch.counts()
    coverage_verified=(session.phase=="done" and session.restored is True and session.reason=="date_range_crossed"
              and session.latest and session.unknown==0 and session.unavailable==0 and not session.uncertain
              and coverage["incomplete_messages"]==0)
    complete=coverage_verified and coverage["thumbnail_tiles_read"]==0
    reason=session.reason if session.phase in ("restoring","done") else (
        "photo_batch_limit" if len(images)>=batch_size else "stitch_or_read_batch_limit")
    return {"session_id":session.token,"phase":session.phase,"reason":reason,"count":len(images),
        "total_unique":session.count,"duplicates_skipped":session.duplicates,"possible_duplicates":session.possible_duplicates,
        "unavailable_candidates":session.unavailable,"unknown_metadata_candidates":session.unknown,
        "rounds":session.rounds,"wheel_notches":session.notches,"position_restored":session.restored,
        "complete_verified":complete,"coverage_verified":coverage_verified,
        "date_boundary_reached":session.reason=="date_range_crossed",
        "started_at_latest":session.latest,"photos":meta,"order":"newer_to_older" if session.phase=="searching" else "older_to_newer",
        "more":session.phase!="done",**coverage},images

# Conservative image geometry and cross-viewport album coverage.
def _distance(a,b):
    return max(abs(x-y) for x,y in zip(a,b))

def _runs(values, gap=0):
    if not values:
        return []
    out=[];first=last=values[0]
    for v in values[1:]:
        if v-last>gap+1:
            out.append((first,last+1));first=v
        last=v
    out.append((first,last+1))
    return out

def _seam(pixel, coords, background):
    points=[pixel[x,y] for x,y in coords]
    if not points:return False
    color,count=Counter(points).most_common(1)[0]
    # A uniform neutral separator (including black in the dark theme) is likely
    # a UI gutter, not an edge internal to a photograph.
    return (max(color)-min(color)<=12 and count>=len(points)*.62 and
            (_distance(color,background)<=25 or max(color)<=40))

def detect_tiles(image):
    """Locate complete image tiles; reject an incomplete or irregular row."""
    layout=detect_layout(image)
    return () if not layout else layout[0]

def detect_layout(image,clip_top=False,clip_bottom=False):
    """Return (tiles, top_edge, bottom_edge, columns, cell_width).

    All boxes and edges are local to the visible crop. A missing edge means
    that the album continues outside the viewport. Only cells bounded by
    observed gutters or photo edges are accepted; never click partial cells.
    """
    im=image.convert("RGB");w,h=im.size
    if not (140<=w<=1600 and 80<=h<=1600):return ()
    px=im.load()
    edge=[px[x,y] for x in range(int(w*.93),w) for y in range(5,h-5,2)]
    bg,count=Counter(edge).most_common(1)[0]
    if count<len(edge)*.6:return ()
    spans={}
    left=int(w*.11);right=int(w*.91)
    for y in range(3,h-3):
        xs=[x for x in range(left,right) if _distance(px[x,y],bg)>22]
        if not xs:continue
        a,b=xs[0],xs[-1]+1
        if b-a>=w*.30 and len(xs)>=(b-a)*.70:
            spans[y]=(a,b)
    # Dark portions of a photo can temporarily resemble the chat background.
    # Bridge only small vertical interruptions; the alignment, grid gutters,
    # per-cell dimensions and preview match still have to verify independently.
    bands=[(a,b) for a,b in _runs(sorted(spans),gap=10) if b-a>=65]
    if len(bands)!=1:return ()
    top,bottom=bands[0]
    top_known=top>=8
    bottom_known=bottom<=h-7
    if (not top_known and not clip_top) or (not bottom_known and not clip_bottom):return None
    if not top_known and not bottom_known:return None
    middle=[spans[y] for y in range(top+3,bottom-3) if y in spans]
    if not middle:return ()
    x0=int(median([a for a,b in middle]));x1=int(median([b for a,b in middle]))
    width=x1-x0;height=bottom-top
    if width<75 or height<65 or x0<left or x1>=right:return ()
    aligned=sum(abs(a-x0)<=5 and abs(b-x1)<=5 for a,b in middle)
    if aligned<len(middle)*.82:return ()
    cx=(x0+x1)//2
    vertical=next((x for x in range(cx-3,cx+4)
        if _seam(px,[(x,y) for y in range(top+4,bottom-4,2)],bg)),None)
    if vertical is None:
        if not top_known or not bottom_known or height>width*1.50:return None
        return (((x0+3,top+3,x1-3,bottom-3),),top,bottom,1,width)
    side=width/2
    def horizontal(y0):
        return next((y for y in range(max(top+2,y0-5),min(bottom-2,y0+6))
            if _seam(px,[(x,y) for x in range(x0+4,x1-4,2)],bg)),None)
    if top_known and bottom_known:
        rows=round(height/side)
        if not 1<=rows<=8 or abs(height-rows*side)>max(7,side*.10):return None
        ys=[top]
        for i in range(1,rows):
            found=horizontal(round(top+i*height/rows))
            if found is None:return None
            ys.append(found)
        ys.append(bottom)
    else:
        edge=top if top_known else bottom
        direction=1 if top_known else -1
        ys=[edge]
        for i in range(1,9):
            expected=round(edge+direction*i*side)
            if expected<top+6 or expected>bottom-6:break
            found=horizontal(expected)
            if found is None:return None
            ys.append(found)
        ys.sort()
    boxes=[]
    for a,b in zip(ys,ys[1:]):
        if abs((b-a)-side)>max(8,side*.12):return None
        for l,r in ((x0,vertical),(vertical,x1)):
            if min(r-l,b-a)<55:return None
            boxes.append((l+3,a+3,r-3,b-3))
    if not boxes:return None
    return tuple(boxes),top if top_known else None,bottom if bottom_known else None,2,side

class AlbumCoverage:
    """Track only geometry and success flags, never retain photographs."""
    def __init__(self):
        self.rows={}

    def observe(self,key,layout,dx,dy):
        row=self.rows.setdefault(key,{"top":None,"bottom":None,"columns":None,
            "side":None,"cells":[],"read":set(),"invalid":False})
        if not layout:return ()
        boxes,top,bottom,columns,side=layout
        if row["columns"] is not None and (columns!=row["columns"] or abs(side-row["side"])>5):
            row["invalid"]=True;return ()
        row["columns"]=columns;row["side"]=side
        for attr,edge in (("top",top),("bottom",bottom)):
            if edge is None:continue
            edge+=dy
            if row[attr] is not None and abs(row[attr]-edge)>7:
                row["invalid"]=True;return ()
            row[attr]=edge
        ids=[]
        for l,t,r,b in boxes:
            center=((l+r)/2+dx,(t+b)/2+dy)
            matches=[i for i,old in enumerate(row["cells"]) if
                abs(old[0]-center[0])<=7 and abs(old[1]-center[1])<=7]
            if len(matches)>1:row["invalid"]=True;return ()
            if matches:idx=matches[0]
            else:idx=len(row["cells"]);row["cells"].append(center)
            ids.append(idx)
        return tuple(ids)

    def mark_read(self,key,index):
        self.rows[key]["read"].add(index)

    def is_read(self,key,index):
        return index in self.rows[key]["read"]

    def expected(self,row):
        if row["invalid"] or row["top"] is None or row["bottom"] is None:return None
        if row["columns"]==1:return 1
        if row["columns"]!=2 or not row["side"]:return None
        height=row["bottom"]-row["top"]
        n=round(height/row["side"])
        if not 1<=n<=8 or abs(height-n*row["side"])>max(9,row["side"]*.12):return None
        # Ensure every inferred row contains exactly two distinct detected columns.
        for i in range(n):
            y=row["top"]+(i+.5)*height/n
            xs=[x for x,cy in row["cells"] if abs(cy-y)<=max(8,row["side"]*.12)]
            if len(xs)!=2 or abs(abs(xs[0]-xs[1])-row["side"])>8:return None
        return n*2

    def counts(self):
        expected=[self.expected(row) for row in self.rows.values()]
        return {"photo_messages":len(expected),"tiles_detected":sum(len(row["cells"]) for row in self.rows.values()),
            "tiles_read":sum(len(row["read"]) for row in self.rows.values()),
            "incomplete_messages":sum(n is None or len(row["read"])!=n or len(row["cells"])!=n
                for row,n in zip(self.rows.values(),expected))}

def preview_matches_thumbnail(thumb, preview):
    """Reject unrelated media: compare a centered cover crop with the thumbnail.

    Comparison tolerates JPEG/resampling and minor borders, but not unrelated
    photos. This is only a second gate after row and viewer identity checks.
    """
    from PIL import Image,ImageOps,ImageChops,ImageStat
    from math import sqrt
    t=thumb.convert("RGB");p=preview.convert("RGB")
    if min(t.size+p.size)<48:return False
    def sample(img):
        return img.resize((24,24),Image.Resampling.BILINEAR)
    a=sample(t)
    if max(hi-lo for lo,hi in a.getextrema())<30:return False
    a_inner=a.crop((3,3,21,21))
    def pixels(img):
        gray=img.convert("L")
        return list(gray.get_flattened_data() if hasattr(gray,"get_flattened_data") else gray.getdata())
    aa=pixels(a_inner)
    def gradients(v):
        return ([v[y*18+x+1]-v[y*18+x] for y in range(18) for x in range(17)]
            +[v[(y+1)*18+x]-v[y*18+x] for y in range(17) for x in range(18)])
    ga=gradients(aa)
    def correlation(x,y):
        mx=sum(x)/len(x);my=sum(y)/len(y)
        xx=[i-mx for i in x];yy=[i-my for i in y]
        denom=sqrt(sum(i*i for i in xx)*sum(i*i for i in yy))
        return sum(i*j for i,j in zip(xx,yy))/denom if denom else 0
    def compares(b):
        inner=b.crop((3,3,21,21))
        diff=ImageChops.difference(a_inner,inner)
        raw=sum(ImageStat.Stat(diff).mean)/3
        if raw<=15:return True
        if raw>22:return False
        # Permit small differences from thumbnail masks, lighting and resampling
        # only if the luminance structures and gradients are independently strong.
        core=sum(ImageStat.Stat(diff.crop((2,2,16,16))).mean)/3
        if core>15:return False
        bb=pixels(inner)
        return correlation(aa,bb)>=.97 and correlation(ga,gradients(bb))>=.91
    centers=((.5,.5),(.5,.45),(.5,.55),(.45,.5),(.55,.5),
             (.5,.4),(.5,.6),(.4,.5),(.6,.5))
    for inset in (0,.02,.05,.08):
        w,h=p.size
        q=p.crop((int(w*inset),int(h*inset),w-int(w*inset),h-int(h*inset)))
        for center in centers:
            fitted=ImageOps.fit(q,t.size,method=Image.Resampling.BILINEAR,centering=center)
            if compares(sample(fitted)):return True
            # LINE's rounded cell is inset after cover-cropping; correct in that
            # coordinate space rather than assuming equal margins on the source.
            fw,fh=fitted.size
            for zoom in (.025,.05,.075):
                mx,my=round(fw*zoom),round(fh*zoom)
                for ox,oy in ((0,0),(-1,0),(1,0),(0,-1),(0,1)):
                    dx,dy=ox*min(2,mx),oy*min(2,my)
                    cropped=fitted.crop((mx+dx,my+dy,fw-mx+dx,fh-my+dy))
                    if compares(sample(cropped)):return True
    return False

# Strict, opt-in native LINE media viewer integration.
def _exe(hwnd):
    import win32api, win32process
    process=win32api.OpenProcess(0x1000,False,win32process.GetWindowThreadProcessId(hwnd)[1])
    try:return Path(win32process.GetModuleFileNameEx(process,0)).resolve()
    finally:process.Close()

def is_line_viewer_path(executable,chat_exe):
    """Accept only the observed LINE installation layout or sibling viewer."""
    import re
    if executable.name.casefold()!="linemediaplayer.exe" or chat_exe.name.casefold()!="line.exe":return False
    if executable.parent==chat_exe.parent:return True
    if tuple(x.casefold() for x in chat_exe.parts[-3:])!=("bin","current","line.exe"):return False
    root=chat_exe.parent.parent.parent
    if root.name.casefold()!="line":return False
    try:parts=executable.relative_to(root).parts
    except ValueError:return False
    return (len(parts)==5 and tuple(x.casefold() for x in parts[:3])==("data","plugin","linemediaplayer")
        and re.fullmatch(r"\d+\.\d+\.\d+\.\d+",parts[3]) is not None
        and parts[4].casefold()=="linemediaplayer.exe")

def _viewer_identity(hwnd,chat_exe,title):
    import win32gui,uiautomation as auto,pywintypes
    if not hwnd or not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindowText(hwnd)!=title:
        return None
    try:
        executable=_exe(hwnd)
        if not is_line_viewer_path(executable,chat_exe):return None
        root=auto.ControlFromHandle(hwnd)
        return root if root.ClassName=="MediaViewerWindow" else None
    except (OSError,RuntimeError,pywintypes.error):
        return None

def wait_for_line_viewer(desk,chat_hwnd,chat_exe,title,guard,timeout=3.0):
    """Wait for Qt focus transitions without acting on an unidentified HWND."""
    import win32gui,pywintypes
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        guard();hwnd=desk.foreground_window()
        if hwnd and hwnd!=chat_hwnd and win32gui.IsWindow(hwnd):
            try:
                executable=_exe(hwnd)
            except pywintypes.error as exc:
                # GetForegroundWindow/GetWindowThreadProcessId can race the
                # destruction of Qt's temporary window. No click/capture/close
                # until a subsequently valid identity is verified.
                if exc.winerror!=87 and win32gui.IsWindow(hwnd) and desk.foreground_window()==hwnd:
                    raise
            else:
                if executable!=chat_exe and not is_line_viewer_path(executable,chat_exe):
                    raise ValueError("Unexpected foreground window")
                root=_viewer_identity(hwnd,chat_exe,title)
                if root is not None:return hwnd,root
        time.sleep(.10)
    return None,None

def _render_region(root,hwnd):
    queue=[(root,0)];found=[]
    while queue:
        item,depth=queue.pop()
        if item.ClassName=="VideoRenderPanelWidget":
            found.append(item);continue
        if depth<8:
            queue.extend((child,depth+1) for child in item.GetChildren())
        if len(queue)>200:raise ValueError("Ambiguous media viewer tree")
    if len(found)!=1:raise ValueError("Ambiguous media render area")
    q=found[0].BoundingRectangle
    rect=(q.left,q.top,q.right,q.bottom)
    if not contains(window_bounds(hwnd),rect) or min(rect[2]-rect[0],rect[3]-rect[1])<96:
        raise ValueError("Invalid media render area")
    return rect

def visible_preview_crop(image,thumbnail):
    """Infer black letterboxing without reading the viewer's other photos."""
    im=image.convert("RGB");w,h=im.size
    px=im.load()
    def lit(samples):return sum(max(p)>35 for p in samples)>=len(samples)*.3
    ys=[y for y in range(h) if lit([px[x,y] for x in range(w//3,2*w//3,3)])]
    xs=[x for x in range(w) if lit([px[x,y] for y in range(h//3,2*h//3,3)])]
    candidates=[]
    # The native media render panel may include the dark title strip and
    # floating toolbar. Identify the observed uniform, tinted title band
    # before estimating letterboxing from middle rows (away from controls).
    # A candidate still has to pass the original image comparison.
    def content_strip(pixels,x,rows):
        return bool(rows) and sum(max(pixels[x,y])>12 for y in rows)>=len(rows)*.30
    tint=px[w//8,min(2,h-1)]
    if 12<=max(tint)<=100 and max(tint)-min(tint)>=6:
        top=0
        columns=list(range(max(2,w//20),w//4,4))+list(range(3*w//4,w-w//20,4))
        for y in range(min(h//6,48)):
            if not columns or sum(max(abs(a-b) for a,b in zip(px[x,y],tint))<=12 for x in columns)<len(columns)*.80:break
            top=y+1
        if 8<=top<=min(h//6,48):
            middle=range(max(top+8,h*3//10),h*55//100,3)
            # Ignore the outer 2 pixels of the window frame and any icons
            # above/below this strip. Only accept near-symmetric side bars.
            seen=[x for x in range(2,w-2) if content_strip(px,x,middle)]
            if seen:
                l,r=min(seen),max(seen)+1
                if abs(l-(w-r))<=max(8,w*.07) and min(r-l,h-top)>=96:
                    candidates.append((l,top,r,h))
            plain=(2,top,w-2,h)
            if min(plain[2]-plain[0],plain[3]-plain[1])>=96 and plain not in candidates:candidates.append(plain)
    if xs and ys:
        box=(min(xs),min(ys),max(xs)+1,max(ys)+1)
        if min(box[2]-box[0],box[3]-box[1])>=96 and box not in candidates:candidates.append(box)
    # The bright-content estimate can trim dark image edges. Preserve them
    # using a second, conservative near-black letterbox estimate.
    def content(samples):return sum(max(p)>8 for p in samples)>=len(samples)*.15
    ys=[y for y in range(h) if content([px[x,y] for x in range(w//3,2*w//3,3)])]
    xs=[x for x in range(w) if content([px[x,y] for y in range(h//3,2*h//3,3)])]
    if xs and ys:
        box=(min(xs),min(ys),max(xs)+1,max(ys)+1)
        if min(box[2]-box[0],box[3]-box[1])>=96 and box not in candidates:candidates.append(box)
    if (0,0,w,h) not in candidates:candidates.append((0,0,w,h))
    for box in candidates:
        crop=im.crop(box)
        if preview_matches_thumbnail(thumbnail,crop):return crop
        crop.close()
    return None

def capture_preview(chat_hwnd,title,tile,guard,cleanup_guard,verify_tile=lambda:True,verify_image=lambda image:True):
    """Return a JPEG from a matched preview, or fail without further navigation."""
    import win32gui,win32con
    from PIL import ImageGrab
    from accessible_line.line_ui import LiveDesktop
    from accessible_line.postinput import LivePoster
    desk=LiveDesktop()
    guard()
    if desk.foreground_window()!=chat_hwnd or win32gui.GetWindowText(chat_hwnd)!=title:
        raise ValueError("Chat changed before preview")
    chat_exe=_exe(chat_hwnd)
    if chat_exe.name.casefold()!="line.exe":raise ValueError("Invalid chat executable")
    existing=[]
    def remember(hwnd,_):
        if win32gui.IsWindowVisible(hwnd) and _viewer_identity(hwnd,chat_exe,title) is not None:existing.append(hwnd)
        return True
    win32gui.EnumWindows(remember,None)
    if existing:raise ValueError("Close existing group preview before searching")
    foreground_uncovered(chat_hwnd,[tile])
    viewer=None
    with ImageGrab.grab(bbox=tile,all_screens=True) as thumbnail:
        guard()
        if not verify_tile():raise ValueError("Preview tile changed before click")
        if not verify_image(thumbnail):raise UnavailablePhoto("Current thumbnail differs from stitched tile")
        foreground_uncovered(chat_hwnd,[tile])
        l,t,r,b=tile
        try:
            LivePoster().click(chat_hwnd,(l+r)//2,(t+b)//2)
            viewer,root=wait_for_line_viewer(desk,chat_hwnd,chat_exe,title,guard)
            if viewer is None:raise UnavailablePhoto("Photo preview not opened")
            rect=_render_region(root,viewer)
            # Wait briefly for the already-selected thumbnail's preview; no other input.
            last_frame=None
            for _ in range(5):
                guard();foreground_uncovered(viewer,[rect])
                with ImageGrab.grab(bbox=rect,all_screens=True) as frame:
                    # Exact identical frames cannot produce a different match.
                    # Keep only the digest; wait for actual rendering changes.
                    digest=hashlib.sha256(frame.tobytes()).digest()
                    if digest!=last_frame:
                        last_frame=digest
                        crop=visible_preview_crop(frame,thumbnail)
                        if crop is not None:
                            with crop:return encode_crop(crop)
                time.sleep(.25)
            raise UnavailablePhoto("Preview does not match selected thumbnail")
        finally:
            if viewer is None:
                candidate=desk.foreground_window()
                if candidate!=chat_hwnd:
                    # A late-opening viewer can appear just after the initial
                    # timeout. Recheck identity only; never force focus.
                    viewer,_=wait_for_line_viewer(desk,chat_hwnd,chat_exe,title,cleanup_guard,.8)
            if viewer is not None:
                cleanup_guard()
                if desk.foreground_window()!=viewer or _viewer_identity(viewer,chat_exe,title) is None:
                    raise ValueError("Preview identity changed; no close attempted")
                win32gui.PostMessage(viewer,win32con.WM_CLOSE,0,0)
                for _ in range(25):
                    cleanup_guard()
                    if (not win32gui.IsWindow(viewer) or not win32gui.IsWindowVisible(viewer)) and desk.foreground_window()==chat_hwnd:break
                    time.sleep(.10)
                if (win32gui.IsWindow(viewer) and win32gui.IsWindowVisible(viewer)) or desk.foreground_window()!=chat_hwnd:
                    raise ValueError("Could not verify return to the original chat")
