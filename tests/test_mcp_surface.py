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
            shutil.copyfile(ROOT / "readonly-config.example.json", temp / "readonly-config.json")
            params = StdioServerParameters(command=sys.executable, args=[str(script)])
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                self.assertEqual(names, {"get_status", "list_allowed_chats", "read_messages"})
                result = await session.call_tool("read_messages", {"chat_name": "TEST_NOT_ALLOWED", "limit": 1})
                self.assertTrue(result.is_error)
                for name in ("send_message", "update_settings", "set_chat_permission", "schedule_message"):
                    result = await session.call_tool(name, {})
                    self.assertTrue(result.is_error)


if __name__ == "__main__":
    unittest.main()
