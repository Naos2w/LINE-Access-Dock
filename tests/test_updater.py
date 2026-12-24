"""Offline test fixtures: no network, processes, or live LINE policy."""
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import updater


class UpdateTests(unittest.TestCase):
    def payload(self, version="0.1.2"):
        files = {n: b"fixture" for n in updater.FILES}
        files["VERSION"] = version.encode()
        return files

    def archive(self, data):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n, value in data.items():
                z.writestr(n, value)
        raw = buf.getvalue()
        return raw, hashlib.sha256(raw).hexdigest()

    def test_release_metadata(self):
        tag = "v0.1.2"
        name = f"LINE-Access-Dock-{tag}-windows-x64.zip"
        url = f"https://github.com/{updater.REPO}/releases/download/{tag}/{name}"
        release = {"tag_name":tag,"draft":False,"prerelease":False,"assets":[
            {"name":name,"browser_download_url":url,"digest":"sha256:"+"a"*64,"size":1024}]}
        self.assertEqual(updater.release_info(release,"0.1.1"),("0.1.2","a"*64,url))
        self.assertIsNone(updater.release_info(release,"0.1.2"))
        release["assets"][0]["browser_download_url"]="https://example.com/untrusted.zip"
        with self.assertRaises(ValueError):
            updater.release_info(release,"0.1.1")

    def test_package_rejects_tamper_and_private_path(self):
        data=self.payload()
        raw,digest=self.archive(data)
        self.assertEqual(updater.package_files(raw,"0.1.2",digest),data)
        with self.assertRaises(ValueError):
            updater.package_files(raw,"0.1.2","0"*64)
        for bad in ("readonly-config.json","../escape.py","access-manager-backups/private.json"):
            raw,digest=self.archive(dict(data,**{bad:b"bad"}))
            with self.assertRaises(ValueError):
                updater.package_files(raw,"0.1.2",digest)

    def test_apply_preserves_data_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            old=self.payload("0.1.1")
            new=self.payload()
            new["access_dock.py"]=b"new"
            for n,value in old.items():
                p=root/n
                p.parent.mkdir(exist_ok=True)
                p.write_bytes(value)
            config=root/"readonly-config.json"
            config.write_bytes(b"synthetic authorization")
            backup=root/"access-manager-backups"
            backup.mkdir()
            (backup/"fixture.json").write_bytes(b"synthetic backup")
            real_replace=updater.os.replace
            def fail_version(src,dst):
                if Path(dst).name=="VERSION":
                    raise OSError("synthetic failure")
                return real_replace(src,dst)
            with patch.object(updater.os,"replace",side_effect=fail_version):
                with self.assertRaises(OSError):
                    updater.apply_files(root,new)
            self.assertEqual((root/"access_dock.py").read_bytes(),old["access_dock.py"])
            updater.apply_files(root,new)
            self.assertEqual((root/"VERSION").read_bytes(),b"0.1.2")
            self.assertEqual(config.read_bytes(),b"synthetic authorization")
            self.assertEqual((backup/"fixture.json").read_bytes(),b"synthetic backup")
            changed=dict(new,**{"requirements.txt":b"changed"})
            with self.assertRaises(ValueError):
                updater.apply_files(root,changed)
            (root/".git").mkdir()
            with self.assertRaises(ValueError):
                updater.apply_files(root,new)

    def test_owned_processes(self):
        root=Path(r"C:\test\Dock")
        rows=[
            {"ProcessId":1,"ExecutablePath":str(root/"LineDockWatcher.exe"),"CommandLine":""},
            {"ProcessId":2,"ExecutablePath":"python.exe","CommandLine":str(root/"readonly_server.py")},
            {"ProcessId":3,"ExecutablePath":"LINE.exe","CommandLine":"LINE.exe"},
        ]
        self.assertEqual(updater.owned(root,rows),([1],[2]))