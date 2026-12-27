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