import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import manager as m


class Manager(unittest.TestCase):
    def setUp(self):
        health=patch.object(m,"tests",{})
        health.start()
        self.addCleanup(health.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.p=root/"Default"/"Preferences"
        self.p.parent.mkdir()
        self.p.write_text('{"another":{"keep":true}}')
        (root/"Local State").write_text('{"profile":{"info_cache":{"Default":{"name":"Demo"}}}}')
        self.c=root/"nodes.json"
        self.c.write_text("{}")
        for obj,key,value in [(m,"EDGE",root),(m,"HOME",root),(m.vps,"CATALOG",self.c),
                              (m,"locked",lambda _:False),(m,"listening",lambda _:False)]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        self.n=dict(location="Demo",protocol="ssh",port=17899,host="test-host",
                    username="tester",expected_ip="192.0.2.1")
        for obj,key,value in [(m.fronts,"ROOT",root),(m.vps,"KEYS",root/"keys.json")]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        for func,value in [("verify","OK"),("ssh_config",{"ssh_ip":"192.0.2.1","expected_ip":"192.0.2.1","ssh_host_key":"example","ssh_port":22})]:
            p=patch.object(m,func,return_value=value)
            p.start()
            self.addCleanup(p.stop)
        m.save("demo",self.n,False)

    def test_migration(self):
        with patch.object(m,"check"):
            m.assign("Default","Demo","demo","system",m.catalog())
        before=self.p.read_bytes()
        new=dict(self.n,port=17900)
        real=m.atomic
        def fail(path,*args):
            if path==self.c:
                raise OSError()
            real(path,*args)
        with patch.object(m,"atomic",fail),self.assertRaises(OSError):
            m.save("demo",new,True,migrate=True)
        self.assertEqual(before,self.p.read_bytes())
        m.save("demo",new,True,migrate=True)
        self.assertEqual(json.loads(self.p.read_bytes())["proxy"]["server"],m.endpoint(new))
        with self.assertRaises(ValueError):
            m.action(dict(op="remove",key="demo"))

    def test_primary(self):
        self.c.write_bytes(m.encode({"singapore":self.n}))
        for name in ("fronts.json","settings.json"):
            (self.c.parent/name).write_text("{}")
        m.save("singapore",self.n,True)
        self.assertTrue(m.status()["nodes"]["singapore"]["pending"])
        with self.assertRaises(ValueError):
            m.action(dict(op="remove",key="singapore"))

    def test_private(self):
        key=self.c.parent/"testkey"
        key.touch()
        m.save("demo",dict(self.n,identity=str(key),ssh_port="2201"),True)
        self.assertNotIn("testkey",self.c.read_text())
        self.assertIn(str(key),m.vps.ssh_options(m.catalog()["demo"]))
        m.action(dict(op="remove",key="demo"))
        self.assertFalse(m.catalog())

    def test_first_use(self):
        self.c.unlink()
        (self.c.parent/"Local State").unlink()
        self.assertEqual(m.status()["nodes"],{})
        self.assertEqual(m.status()["profiles"],[])
        m.action(dict(op="save",editing=False,data=self.n))
        self.assertEqual(list(m.catalog().values()),[self.n])

    def test_edit(self):
        m.save("demo",dict(self.n,host="test2"),True)
        self.assertEqual(m.catalog()["demo"]["host"],"test2")
        for k in ["other","singapore","bad id"]:
            with self.assertRaises(ValueError):
                m.save(k,self.n,False)

    def test_aliases(self):
        folder=self.c.parent/".ssh"
        folder.mkdir()
        config=folder/"config"
        config.write_text("Host * !skip\nHost one demo(1)\n HostName 192.0.2.5\nHost one\nHost *.example\n",encoding="utf-8")
        with patch.object(Path,"home",return_value=self.c.parent):
            self.assertEqual(m.aliases(),{"one":"192.0.2.5"})
            config.write_text("Host two\n")
            self.assertEqual(m.aliases(),{"two":""})

    @patch.object(m.subprocess,"run")
    def test_identity_hints(self,run):
        run.return_value.returncode=0
        run.return_value.stdout=b"hostname example\nidentityfile C:/test keys/key_a\nidentityfile ~/.ssh/key_b\nidentityfile none\n"
        self.assertEqual(m.resolve("demo")["identities"],["key_a","key_b"])

    def test_generated_key(self):
        req=dict(op="save",editing=False,data=dict(self.n,port=17902,username="another"))
        m.action(req)
        generated=next(k for k in m.catalog() if k!="demo")
        self.assertRegex(generated,r"^node-[0-9a-f]{32}$")
        with self.assertRaisesRegex(ValueError,"重复"):
            m.action(dict(req,data=dict(self.n,port=17903)))

    def test_safe_switch(self):
        with patch.object(m,"check",return_value="verified"):
            m.assign("Default","Demo","demo","system",m.catalog())
        self.assertTrue(json.loads(self.p.read_bytes())["another"]["keep"])
        self.assertEqual(m.route(json.loads(self.p.read_bytes()),m.catalog()),"demo")
        with self.assertRaises(ValueError):
            m.save("demo",dict(self.n,port=17900),True)
        m.assign("Default","Demo","system","demo",m.catalog())
        self.assertEqual(json.loads(self.p.read_bytes())["proxy"]["mode"],"system")

    def test_live_or_wrong_ip(self):
        before=self.p.read_bytes()
        with patch.object(m,"locked",return_value=True),self.assertRaises(ValueError):
            m.assign("Default","Demo","demo","system",m.catalog())
        with patch.object(m.subprocess,"run") as proc,self.assertRaises(ValueError):
            proc.return_value.returncode=0
            proc.return_value.stdout=b"ip=192.0.2.2"
            m.assign("Default","Demo","demo","system",m.catalog())
        self.assertEqual(before,self.p.read_bytes())

    def test_stale_file(self):
        with self.assertRaises(ValueError):
            m.atomic(self.p,b"{}",b"changed")
        self.assertTrue(json.loads(self.p.read_bytes())["another"]["keep"])

    def test_external_process(self):
        with self.assertRaises(ValueError):
            m.action({"op":"stop","key":"demo"})

    @patch.object(m,"alert")
    def test_alerts(self,alert):
        s=m.observe("demo",self.n,True,1)
        m.record("demo",s,("failed",None,33))
        self.assertEqual(s["phase"],"retry")
        alert.assert_not_called()
        for _ in range(3):
            m.record("demo",s,("failed",None,30))
        alert.assert_called_once()
        m.record("demo",s,("ok",self.n["expected_ip"],11))
        self.assertIsNotNone(s["healthy"])
        m.record("demo",s,("mismatch","192.0.2.2",12))
        self.assertIsNone(s["healthy"])
        self.assertEqual(alert.call_count,2)
        self.assertEqual(m.status()["nodes"]["demo"]["health"]["actual"],"192.0.2.2")

    @patch.object(m,"alert")
    def test_listener(self,alert):
        s=m.observe("demo",self.n,True,1)
        m.observe("demo",self.n,False,4)
        alert.assert_not_called()
        m.observe("demo",self.n,False,7)
        m.observe("demo",self.n,False,10)
        alert.assert_called_once()
        self.assertIsNone(s["since"])
        self.assertEqual(m.observe("demo",self.n,True,13)["since"],13)

    @patch.object(m,"measure",return_value=("ok","192.0.2.1",20))
    def test_old_probe(self,measure):
        s=m.observe("demo",self.n,True,1)
        m.observe("demo",dict(self.n,port=17900),True,2)
        m.slots.acquire()
        m.background("demo",s,0)
        self.assertEqual(m.tests["demo"]["phase"],"waiting")

    @patch.object(m,"alert")
    def test_intentional_stop(self,alert):
        with patch.object(m,"running",{"demo":(unittest.mock.Mock(),1,0,self.n)}):
            m.observe("demo",self.n,True,1)
            m.action({"op":"stop","key":"demo"})
            m.scan()
            m.scan()
        alert.assert_not_called()

    def test_injection(self):
        with self.assertRaises(ValueError):
            m.save("demo",dict(self.n,host="-oProxyCommand"),True)
        with self.assertRaises(ValueError):
            m.assign("../","Demo","system","system",m.catalog())
