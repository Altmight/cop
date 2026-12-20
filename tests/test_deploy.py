import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import deploy
import modes
from turns import turn
from store import Refused, Store


class Deployment(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home=Path(tmp.name)
        state=home/'state'
        self.path=home/'host.js'
        self.path.write_bytes(b'original')
        self.raw={'command':'mock'}
        self.config=home/'mcp.json'
        self.config.write_text(json.dumps({'mcpServers':{'dsh-baton':self.raw,'another':{'key':'keep-private'}}}))
        self.plugin=home/'plugin/scripts/file.py'
        mocked=patch.multiple(deploy,DATA=state,STATE=state/'installation.json',DEST=home/'plugin',
                              PAUSED=state/'paused',MCP=self.config,HOST=self.path)
        mocked.start()
        self.addCleanup(mocked.stop)

    def test_restore_after_reinstall(self):
        deploy.install({self.path:b'extended'})
        deploy.install({self.plugin:b'new'},True)
        deploy.install({self.plugin:b'updated'},True)
        self.assertNotIn('keep-private',deploy.read(deploy.STATE))
        cfg=json.loads(self.config.read_text())
        self.assertTrue(cfg['mcpServers']['dsh-baton']['disabled'])
        cfg['mcpServers']['another']={'changed':True}
        self.config.write_text(json.dumps(cfg))
        deploy.rollback()
        self.assertEqual(self.path.read_bytes(),b'original')
        self.assertFalse(self.plugin.exists())
        self.assertEqual(json.loads(self.config.read_text())['mcpServers'],
                         {'dsh-baton':self.raw,'another':{'changed':True}})

    def test_preserve_external_changes(self):
        deploy.install({self.path:b'extended'})
        self.path.write_bytes(b'outside')
        with self.assertRaises(Refused):deploy.rollback()
        self.assertEqual(self.path.read_bytes(),b'outside')

    def test_remove_discovery_files_and_restore_originals(self):
        deploy.install({self.path:b'old COP rules',self.plugin:b'old MCP config'},True)
        for _ in range(2):
            deploy.install({self.path:None,self.plugin:None},True)
            self.assertFalse(self.path.exists())
            self.assertFalse(self.plugin.exists())
        self.plugin.write_bytes(b'external')
        with self.assertRaises(Refused):
            deploy.install({self.plugin:None},True)
        self.plugin.unlink()
        deploy.rollback()
        self.assertEqual(self.path.read_bytes(),b'original')
        self.assertFalse(self.plugin.exists())

    def test_pause_before_restore(self):
        deploy.install({self.path:b'extended'})
        s=Store(deploy.DATA)
        try:
            args=dict(cwd='work',task='abc',mode='investigate',rev=1,attempt=1)
            modes.invoke(s,turn(deploy.DATA.parent,'a','/cop-dsh 调查'))
            s.reserve('a',args,'baseline')
            with self.assertRaises(Refused):deploy.rollback()
            self.assertTrue(deploy.PAUSED.is_file())
            with self.assertRaises(Refused):s.reserve('b',args,'baseline')
            self.assertEqual(self.path.read_bytes(),b'extended')
        finally:
            s.db.close()
