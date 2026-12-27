import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image,ImageDraw
import photo_reader as p

class Node:
    def __init__(self,name="",kind="Text",rect=(0,0,100,100),children=()):
        self.name=name
        self.control_type=kind
        self._rect=rect
        self._children=children
    def rect(self): return self._rect
    def children(self): return list(self._children)

class Photos(unittest.TestCase):
    def test_default_denied_and_policy_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=root/"readonly-config.json"
            config.write_bytes(b"test policy")
            raw=config.read_bytes()
            self.assertEqual(p.photo_names(root,raw,["a"]),set())
            p.save_permissions(root,raw,["a","b"])
            self.assertEqual(p.photo_names(root,raw,["a"]),{"a"})
            config.write_bytes(b"changed")
            self.assertEqual(p.photo_names(root,config.read_bytes(),["a","b"]),set())
            with self.assertRaises(ValueError):
                p.save_permissions(root,raw,["a"])

    def test_visible_bounds_only(self):
        nodes=[Node("Photos, messageImage_1.jpg",rect=(100,100,250,220)),
               Node("Alice, Photos",rect=(100,250,260,400)),
               Node("Alice, Photos",rect=(100,450,260,600)),
               Node("Alice, hello",rect=(100,50,250,140))]
        panel=Node(children=nodes,rect=(80,80,400,500))
        with patch("accessible_line.line_ui._message_list",return_value=panel):
            self.assertEqual(p.photo_rects(panel,(0,0,500,500)),[(100,100,250,220),(100,250,260,400)])

    def test_ambiguous_overlapping_controls(self):
        panel=Node(children=[Node("Photos",rect=(100,100,250,250)),Node("Alice, Photos",rect=(150,150,270,260))],rect=(0,0,400,400))
        with patch("accessible_line.line_ui._message_list",return_value=panel):
            with self.assertRaises(ValueError):p.photo_rects(panel,(0,0,400,400))

    def test_image_bytes_and_blank_rejection(self):
        import base64,io
        img=Image.new("RGB",(100,100),"red")
        with self.assertRaises(ValueError):p.encode_crop(img)
        ImageDraw.Draw(img).rectangle((5,5,50,50),fill="blue")
        buf=base64.b64decode(p.encode_crop(img))
        with Image.open(io.BytesIO(buf)) as returned:
            self.assertEqual(returned.size,(100,100))
            self.assertEqual(returned.format,"JPEG")
    def test_client_relative_crop(self):
        img=Image.new("RGB",(180,140),"red")
        ImageDraw.Draw(img).rectangle((10,10,70,70),fill="blue")
        with p.crop_client(img,(108,131,288,271),(113,136,203,226)) as crop:
            self.assertEqual(crop.size,(90,90))
            self.assertEqual(crop.getpixel((30,30)),(0,0,255))
            self.assertEqual(crop.getpixel((85,85)),(255,0,0))
        with self.assertRaises(ValueError):
            p.crop_client(img,(0,0,181,140),(0,0,90,90))
    def test_inline_photo_permission_staging_and_apply(self):
        from access_dock import Dock
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            raw=b"fixture policy"
            (root/"readonly-config.json").write_bytes(raw)
            dock=Dock.__new__(Dock)
            dock.modal=False; dock.pending={}; dock.intents={}; dock.commit_requested=False
            dock.active_kind=None; dock.restore_data=None; dock.current=None
            dock.status=MagicMock(); dock.store=MagicMock()
            dock.store.load.return_value=({"chats":[{"name":"TEST_PHOTO","read":True}]},raw)
            with patch("access_dock.ROOT",root):
                dock.photo_permissions()
                self.assertTrue(dock.photo_mode)
                self.assertFalse(dock.modal)
                self.assertEqual(dock.photo_pending,set())
                self.assertFalse((root/p.POLICY).exists())
                dock.photo_pending.add("TEST_PHOTO")
                dock.commit()
                self.assertFalse(dock.photo_mode)
                self.assertEqual(p.photo_names(root,raw,["TEST_PHOTO"]),{"TEST_PHOTO"})
                dock.photo_permissions()
                dock.photo_pending.clear()
                dock.leave_photo_permissions()
                self.assertEqual(p.photo_names(root,raw,["TEST_PHOTO"]),{"TEST_PHOTO"})
    def test_scan_bounded_deduplicates_and_restores(self):
        pos=[0]
        rect=(2,2,60,60)
        def state():
            return (1,2,(0,0,100,100),[rect],(0,0,100,100),((b"row",(0,pos[0],100,pos[0]+50)),))
        calls=[]
        def wheel(current,direction):
            self.assertEqual(current,state())
            calls.append(direction)
            pos[0]=max(0,min(3,pos[0]+direction))
        meta,images=p.scan_pages(state,lambda st,r: "older" if pos[0]>=2 else "first",
            wheel,lambda:None,max_photos=2,max_scrolls=3,settle=lambda:None,active=lambda:True)
        self.assertEqual(images,["first","older"])
        self.assertEqual(calls,[1,1,-1,-1])
        self.assertTrue(meta["position_restored"])
        self.assertEqual(meta["scrolls"],2)

    def test_scan_never_scrolls_after_user_interaction(self):
        pos=[0]
        def state():
            return (1,2,(0,0,100,100),[],(0,0,100,100),((b"row",(0,pos[0],100,pos[0]+50)),))
        def guard():
            if pos[0]: raise ValueError("user input")
        def wheel(st,direction):
            self.assertEqual(direction,1)
            pos[0]+=1
        with self.assertRaises(ValueError):
            p.scan_pages(state,lambda *_:None,wheel,guard,max_photos=1,max_scrolls=2,
                settle=lambda:None,active=lambda:True)
        self.assertEqual(pos[0],1)

    def test_scan_zero_images_and_no_movement(self):
        state=lambda:(1,2,(0,0,100,100),[],(0,0,100,100),((b"row",(0,0,100,50)),))
        calls=[]
        meta,images=p.scan_pages(state,lambda *_:None,lambda _,d:calls.append(d),lambda:None,
            max_photos=3,max_scrolls=8,settle=lambda:None,active=lambda:True)
        self.assertEqual(calls,[1])
        self.assertEqual(images,[])
        self.assertEqual(meta["stop_reason"],"no_viewport_change")
        self.assertTrue(meta["position_restored"])

    def test_viewport_offset_requires_multiple_unique_anchors(self):
        a=(1,2,(0,0,100,100),[],(0,0,100,100),((b"a",(0,0,50,30)),(b"b",(0,40,50,70))))
        b=a[:5]+(((b"a",(0,91,50,121)),(b"b",(0,131,50,161))),)
        self.assertEqual(p.viewport_offset(a,b),91)
        self.assertIsNone(p.viewport_offset(a,b[:5]+((b[5][0],),)))

    def test_placeholder_is_not_a_photo(self):
        img=Image.new("RGB",(368,146),(43,43,43))
        d=ImageDraw.Draw(img)
        d.rounded_rectangle((65,25,142,102),radius=15,fill=(80,80,80))
        d.rectangle((89,49,117,77),fill=(125,125,125))
        d.polygon([(92,73),(101,61),(115,73)],fill=(95,95,95))
        self.assertTrue(p.looks_like_placeholder(img))
        with self.assertRaises(p.UnavailablePhoto):p.encode_crop(img)
        img=Image.new("RGB",(300,180),(43,43,43))
        d=ImageDraw.Draw(img)
        d.rectangle((55,10,245,170),fill=(98,98,98))
        for y in range(10,170,5):
            d.line((55,y,245,y),fill=(90+y%51,100+y%37,75+y%42),width=3)
        self.assertFalse(p.looks_like_placeholder(img))

    def test_search_budget_leaves_time_for_restoration(self):
        pos=[0]
        def state():
            return (1,2,(0,0,100,100),[],(0,0,100,100),((b"a",(0,pos[0]*91,50,pos[0]*91+20)),))
        def wheel(st,direction):
            self.assertEqual(st,state())
            pos[0]+=direction
        meta,images=p.scan_pages(state,lambda *_:None,wheel,lambda:None,max_photos=1,max_scrolls=8,
            settle=lambda:None,active=lambda:True,search_active=lambda:pos[0]<2)
        self.assertEqual(meta["scrolls"],2)
        self.assertTrue(meta["position_restored"])
        self.assertEqual(meta["stop_reason"],"search_time_limit")
        self.assertEqual(pos[0],0)
        self.assertEqual(images,[])

    def test_adaptive_scroll_rounds_restore_recorded_strides(self):
        pos=[0]
        calls=[]
        def state():
            y=pos[0]*91
            rects=((10,30,100,180),) if pos[0]>=8 else []
            near=max(1,800-y) if y>=300 and y<800 else None
            return (1,2,(0,0,500,475),rects,(0,0,500,475),
                ((b"a",(0,y,50,y+20)),(b"b",(0,y+40,50,y+70))),near)
        def wheel(st,direction):
            self.assertEqual(st,state())
            self.assertLessEqual(abs(direction),4)
            calls.append(direction)
            pos[0]+=direction
        meta,images=p.scan_pages(state,lambda *_:"older",wheel,lambda:None,max_photos=1,
            max_scrolls=8,settle=lambda:None,active=lambda:True)
        self.assertEqual(images,["older"])
        self.assertTrue(meta["position_restored"])
        self.assertEqual(pos[0],0)
        self.assertGreater(max(calls),1)
        self.assertLessEqual(meta["wheel_notches"],32)

    def test_date_and_sender_filter_exact_and_unknown(self):
        from datetime import date
        q=p.PhotoQuery.create("2026-12-22","2026-12-23","TEST_SENDER",today=date(2026,12,27))
        nodes=[Node("2026年12月21日",rect=(0,0,100,10)),
            Node("TEST_SENDER, Photos, 2:00 PM",rect=(0,10,100,70)),
            Node("2026年12月22日",rect=(0,70,100,80)),
            Node("TEST_SENDER, Photos, 2:10 PM",rect=(0,80,100,140)),
            Node("OTHER, Photos, 2:10 PM",rect=(0,140,100,200)),
            Node("Photos, 2:10 PM",rect=(0,200,100,260)),
            Node("2026年12月24日",rect=(0,260,100,270)),
            Node("TEST_SENDER, Photos, 2:10 PM",rect=(0,270,100,330))]
        lst=Node(children=nodes,rect=(0,0,200,400))
        rects,_,_,details=p.filtered_photo_rows(lst,(0,0,200,400),q)
        self.assertEqual(rects,[(0,80,100,140)])
        self.assertEqual(details[0],(((0,80,100,140),"2026-12-22","TEST_SENDER"),))
        self.assertTrue(details[1]);self.assertEqual(details[3],1)
        self.assertEqual(p.separator_date("12月22日",q.today),(True,None))
        self.assertEqual(p.separator_date("今天",q.today),(True,date(2026,12,27)))
        self.assertRaises(ValueError,p.PhotoQuery.create,"2026-12-24","2026-12-22")
        self.assertEqual(p.photo_sender("TEST_SENDER, 照片, 下午 2:10"),("TEST_SENDER",True))

    def test_photo_session_batches_and_dedup_restore_only_after_completion(self):
        from datetime import date
        q=p.PhotoQuery.create("2026-12-22","2026-12-23",today=date(2026,12,27))
        session=p.PhotoSearchSession("fixture",True,q,lambda:None)
        pos=[0];calls=[];data=[]
        for color in ("red","blue"):
            img=Image.new("RGB",(100,100),color)
            ImageDraw.Draw(img).rectangle((1,1,40,40),fill="white")
            data.append(p.encode_crop(img))
        rect=(5,10,100,100)
        def state():
            matches=((rect,"2026-12-22","fixture"),) if pos[0]<3 else ()
            return (1,2,(0,0,200,400),[x[0] for x in matches],(0,0,200,400),
                ((b"anchor",(0,pos[0]*91,50,pos[0]*91+20)),),None,(matches,pos[0]>=3,pos[0]==0,0,0,False))
        def wheel(st,direction):
            self.assertEqual(st,state());calls.append(direction);pos[0]+=direction
        def grab(st,r):return data[0 if pos[0]<2 else 1]
        def run(cancel=False):
            return p.session_batch(session,state,grab,wheel,lambda:None,lambda:None,
                lambda:True,lambda:True,1,cancel)
        m,images=run()
        self.assertEqual(len(images),1);self.assertEqual(m["phase"],"searching")
        self.assertIsNone(m["position_restored"]);self.assertEqual(calls,[])
        m,images=run()
        self.assertEqual(len(images),1);self.assertEqual(pos[0],2)
        self.assertEqual(m["duplicates_skipped"],1);self.assertIsNone(m["position_restored"])
        self.assertTrue(all(v>0 for v in calls))
        m,images=run()
        self.assertEqual(m["phase"],"done");self.assertTrue(m["position_restored"])
        self.assertEqual(pos[0],0);self.assertEqual(m["total_unique"],2)
        self.assertTrue(m["date_boundary_reached"])

    def test_session_cancel_and_changed_position(self):
        from datetime import date
        q=p.PhotoQuery.create("2026-12-22","2026-12-22",today=date(2026,12,27))
        session=p.PhotoSearchSession("fixture",True,q,lambda:None)
        pos=[0];calls=[]
        def state():return (1,2,(0,0,200,400),[],(0,0,200,400),((b"a",(0,pos[0]*91,30,pos[0]*91+20)),),None,((),False,pos[0]==0,0,0,False))
        def wheel(st,d):
            calls.append(d);pos[0]+=d
        m,_=p.session_batch(session,state,lambda *_:None,wheel,lambda:None,lambda:None,lambda:True,lambda:pos[0]<2)
        self.assertEqual(pos[0],2);self.assertEqual(m["phase"],"searching")
        m,_=p.session_batch(session,state,lambda *_:None,wheel,lambda:None,lambda:None,lambda:True,lambda:True,cancel=True)
        self.assertEqual(m["reason"],"cancelled");self.assertTrue(m["position_restored"]);self.assertEqual(pos[0],0)
        session=p.PhotoSearchSession("fixture",True,q,lambda:None)
        p.session_batch(session,state,lambda *_:None,wheel,lambda:None,lambda:None,lambda:True,lambda:pos[0]<2)
        pos[0]+=1
        with self.assertRaises(ValueError):
            p.session_batch(session,state,lambda *_:None,wheel,lambda:None,lambda:None,lambda:True,lambda:True)
