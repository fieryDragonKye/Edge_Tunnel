import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import guardian as g
import manager as m


class Recovery(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        for key,value in (("ROOT",root),("PAUSE",root/"primary.paused"),
                          ("LOCK",rf"Local\EdgeTest{os.getpid()}")):
            self.enterContext(patch.object(g,key,value))
        self.addCleanup(self.close_logs)

    def close_logs(self):
        for name in ("guardian","tunnel"):
            log=g.logger(name)
            for handler in list(log.handlers):
                handler.close()
                log.removeHandler(handler)

    def test_crash_and_pause(self):
        attempts=[]
        def launch(*args):
            attempts.append(time.monotonic())
            if len(attempts)>1:
                g.PAUSE.touch()
            return subprocess.Popen([sys.executable,"-B","-c","import sys;sys.exit(17)"],
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        with patch.object(g,"active",return_value=False),patch.object(g,"spawn",launch):
            g.supervise()
            g.supervise()
        self.assertEqual(len(attempts),2)
        self.assertGreaterEqual(attempts[1]-attempts[0],5)
        self.assertTrue(any("exit=17" in line for line in g.recent()))
        self.assertEqual([g.delay(i) for i in range(6)],[5,15,30,60,60,60])

    def test_stop_resume(self):
        with patch.object(m,"catalog",return_value={m.PRIMARY:{}}),patch.object(m.fronts,"settings"),patch.object(m,"ensure_guardian") as start:
            m.action(dict(op="stop",key=m.PRIMARY))
            self.assertTrue(g.PAUSE.exists())
            start.assert_not_called()
            m.action(dict(op="start",key=m.PRIMARY))
            self.assertFalse(g.PAUSE.exists())
            start.assert_called_once()

    def test_rotation(self):
        log=g.logger("tunnel")
        for i in range(2000):
            log.info("x"*1000)
        files=list(g.ROOT.glob("tunnel.log*"))
        self.assertEqual(len(files),3)
        self.assertLessEqual(sum(p.stat().st_size for p in files),3*512*1024)
        try:
            raise ValueError("secret")
        except ValueError as err:
            self.assertNotIn("secret",g.diagnostic(err))
