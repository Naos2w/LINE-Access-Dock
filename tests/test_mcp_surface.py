"""Offline MCP integration checks; never touch a running LINE session."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


class ReadOnlyMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_read_only_tool_surface(self):
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            script = temp / "readonly_server.py"
            shutil.copyfile(ROOT / "readonly_server.py", script)
            shutil.copyfile(ROOT / "photo_reader.py", temp / "photo_reader.py")
            shutil.copyfile(ROOT / "readonly-config.example.json", temp / "readonly-config.json")
            params = StdioServerParameters(command=sys.executable, args=[str(script)])
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                self.assertEqual(names, {"get_status", "list_allowed_chats", "read_messages", "list_visible_photos", "read_photos", "scan_photos"})
                result = await session.call_tool("read_messages", {"chat_name": "TEST_NOT_ALLOWED", "limit": 1})
                self.assertTrue(result.is_error)
                for name,args in (
                    ("list_visible_photos",{"chat_name":"TEST_NOT_ALLOWED"}),
                    ("scan_photos",{"chat_name":"TEST_NOT_ALLOWED","confirm_content":True,"confirm_scroll":True}),
                    ("scan_photos",{"chat_name":"TEST_NOT_ALLOWED","confirm_content":True}),
                    ("read_photos",{"chat_name":"TEST_NOT_ALLOWED","indices":[1],"confirm_content":True}),
                    ("read_photos",{"chat_name":"TEST_NOT_ALLOWED","indices":[1]}),
                ):
                    self.assertTrue((await session.call_tool(name,args)).is_error)
                for name in ("send_message", "update_settings", "set_chat_permission", "schedule_message"):
                    result = await session.call_tool(name, {})
                    self.assertTrue(result.is_error)


    async def test_photo_image_content_transport(self):
        import hashlib,json
        from mcp.types import ImageContent
        with tempfile.TemporaryDirectory() as folder:
            temp=Path(folder)
            for name in ("readonly_server.py","photo_reader.py"):
                shutil.copyfile(ROOT/name,temp/name)
            cfg=json.loads((ROOT/"readonly-config.example.json").read_text(encoding="utf-8"))
            cfg["chats"]=[{"name":"TEST_PHOTO","read":True,"send":False,"group":False}]
            raw=json.dumps(cfg).encode()
            (temp/"readonly-config.json").write_bytes(raw)
            (temp/"photo-permissions.json").write_text(json.dumps({"policy_sha256":hashlib.sha256(raw).hexdigest(),"chats":["TEST_PHOTO"]}))
            fixture=temp/"fixture.py"
            fixture.write_text(
                "import readonly_server as r, photo_reader as p\n"
                "from PIL import Image,ImageDraw\n"
                "def fake(name,group,indices,check,metadata_only):\n"
                "    check()\n"
                "    img=Image.new('RGB',(100,100),'red')\n"
                "    ImageDraw.Draw(img).rectangle((5,5,50,50),fill='blue')\n"
                "    return 1,[] if metadata_only else [p.encode_crop(img)]\n"
                "p.capture=fake\n"
                "def fake_scan(name,group,max_photos,max_scrolls,check):\n"
                "    _,images=fake(name,group,[1],check,False)\n"
                "    return {'count':1,'scrolls':1,'position_restored':True},images\n"
                "p.scan=fake_scan\n"
                "r.mcp.run()\n",encoding="utf-8")
            params=StdioServerParameters(command=sys.executable,args=[str(fixture)])
            async with stdio_client(params) as (read,write), ClientSession(read,write) as session:
                await session.initialize()
                listed=await session.call_tool("list_visible_photos",{"chat_name":"TEST_PHOTO"})
                self.assertFalse(listed.is_error)
                result=await session.call_tool("read_photos",{"chat_name":"TEST_PHOTO","indices":[1],"confirm_content":True})
                self.assertFalse(result.is_error)
                images=[x for x in result.content if isinstance(x,ImageContent)]
                self.assertEqual(len(images),1)
                self.assertEqual(images[0].mime_type,"image/jpeg")
                self.assertGreater(len(images[0].data),100)
                denied=await session.call_tool("scan_photos",{"chat_name":"TEST_PHOTO","confirm_content":True})
                self.assertTrue(denied.is_error)
                result=await session.call_tool("scan_photos",{"chat_name":"TEST_PHOTO","confirm_content":True,"confirm_scroll":True})
                self.assertFalse(result.is_error)
                self.assertEqual(len([x for x in result.content if isinstance(x,ImageContent)]),1)

if __name__ == "__main__":
    unittest.main()
