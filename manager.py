"""Desktop worker. One private stdin/stdout channel, no web listener."""
import ctypes
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import threading
import uuid
import shlex
from pathlib import Path

import fronts
import guardian
import vps

EDGE = Path(os.environ["LOCALAPPDATA"]) / "Microsoft/Edge/User Data"
HOME = Path(os.environ["LOCALAPPDATA"]) / "EdgeTunnel"
HIDDEN = subprocess.CREATE_NO_WINDOW
PRIMARY = "singapore"
running = {}
logs = []
tests = {}


def log(msg):
    logs.insert(0, time.strftime("%H:%M:%S  ") + msg)
    del logs[60:]


def atomic(path, data, original=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        if original is not None and path.read_bytes() != original:
            raise ValueError("文件已被其他程序修改，请刷新后重试")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def catalog():
    return json.loads(vps.CATALOG.read_bytes()) if vps.CATALOG.exists() else {}


def profiles():
    if not (EDGE / "Local State").exists():
        return {}
    cache = json.loads((EDGE / "Local State").read_bytes())["profile"]["info_cache"]
    return {d: info.get("name") or d for d, info in cache.items()
            if re.fullmatch(r"Default|Profile [0-9]+", d) and (EDGE / d / "Preferences").is_file()}


def endpoint(n):
    return ("http" if n["protocol"] == "http" else "socks5") + "://127.0.0.1:" + str(n["port"])


def route(pref, nodes):
    proxy = pref.get("proxy", {})
    if proxy.get("mode", "system") == "system":
        return "system"
    if proxy.get("mode") == "fixed_servers":
        for k, n in nodes.items():
            if proxy.get("server") == endpoint(n):
                return k
    return "other"


def locked(folder):
    history = folder / "History"
    if not history.exists():
        return False
    fn = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    fn.restype = ctypes.c_void_p
    h = fn(str(history), 0x80000000, 0, None, 3, 0, None)
    if h == ctypes.c_void_p(-1).value:
        return True
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(h))
    return False


def listening(port):
    import socket
    table = ctypes.WinDLL("iphlpapi").GetTcpTable
    size = ctypes.c_ulong()
    table(None, ctypes.byref(size), 0)
    buf = ctypes.create_string_buffer(size.value + 4096)
    size.value = len(buf)
    if table(buf, ctypes.byref(size), 0):
        raise OSError("无法读取监听列表")
    import struct
    for i in range(struct.unpack_from("<I", buf)[0]):
        state, addr, value = struct.unpack_from("<III", buf, 4+20*i)
        if state == 2 and addr == 0x0100007f and socket.ntohs(value & 65535) == port:
            return True
    return False


def measure(n):
    vps.validate(n)
    start=time.monotonic()
    args=vps.command(vps.proxy_arguments(n),vps.TRACE)
    try:
        r=subprocess.run(args,capture_output=True,creationflags=HIDDEN,timeout=33)
        trace=dict(line.split("=",1) for line in r.stdout.decode(errors="replace").splitlines() if "=" in line)
        actual=str(ipaddress.ip_address(trace.get("ip"))) if not r.returncode else None
    except (OSError,ValueError,subprocess.TimeoutExpired):
        actual=None
    ms=round((time.monotonic()-start)*1000)
    if not actual:
        return "failed",None,ms
    return ("ok" if actual==str(ipaddress.ip_address(n["expected_ip"])) else "mismatch"),actual,ms


def node_label(k):
    return tests.get(k,{}).get("node",{}).get("location","隧道")


def alert(k,msg):
    text=node_label(k)+" · "+msg
    log(text)
    print("ALERT "+text,file=sys.stderr,flush=True)


def observe(k,n,live,now):
    s=tests.get(k)
    if not s or s["node"]!=n:
        s=tests[k]=dict(node=n.copy(),since=None,miss=0,failures=0,due=0,checking=False,
                        phase="idle",alarm=None,stamp=0)
    if live:
        if s["since"] is None:
            s.update(since=now,phase="waiting",due=0,failures=0)
        s["miss"]=0
    elif s["since"] is not None:
        s["miss"]+=1
        if s["miss"]>=2:
            s.update(since=None,phase="down",stamp=s["stamp"]+1,checking=False,healthy=None)
            if not s["alarm"]:
                alert(k,"本地隧道已停止监听")
            s["alarm"]="down"
    return s


def record(k,s,result):
    phase,actual,ms=result
    if k==PRIMARY and phase=="ok" and s.get("phase")!="ok":
        log("主隧道出口验证成功 · "+str(ms)+" ms")
    if phase!="ok":
        s["healthy"]=None
    elif s.get("healthy") is None or time.time()-s.get("at",0)>120:
        s["healthy"]=time.monotonic()
    failures=s["failures"]+1 if phase=="failed" else 0
    if failures==1:
        phase="retry"
    s.update(phase=phase,actual=actual,ms=ms,at=time.time(),failures=failures,
             due=time.monotonic()+(15 if phase=="retry" else 60),checking=False,stamp=s["stamp"]+1)
    if phase=="ok":
        if s["alarm"]:
            log(node_label(k)+" 出口验证恢复正常")
        s["alarm"]=None
    elif phase in ("failed","mismatch") and phase!=s["alarm"]:
        alert(k,"出口 IP 与预期不符" if phase=="mismatch" else "连续两次无法验证出口，请检查网络")
        s["alarm"]=phase


def check(k,n):
    result=measure(n)
    phase,actual,ms=result
    if k!="_draft":
        record(k,observe(k,n,True,time.monotonic()),result)
    if phase=="failed":
        raise ValueError("无法通过该端口访问 ChatGPT，请检查隧道")
    if phase=="mismatch":
        raise ValueError(f"实际出口 {actual} 与预期不符，已阻止分配")
    return f"出口验证通过 · {actual} · {ms} ms"


slots=threading.BoundedSemaphore(2)


def background(k,s,stamp):
    try:
        result=measure(s["node"])
        with guard:
            if (tests.get(k) is s and s["stamp"]==stamp and not ending.is_set()
                    and listening(s["node"]["port"]) and catalog().get(k)==s["node"]):
                record(k,s,result)
    except (ValueError,OSError,KeyError) as exc:
        with guard:
            log(node_label(k)+" 检测异常："+str(exc))
    finally:
        with guard:
            if s["stamp"]==stamp:
                s["checking"]=False
        slots.release()


def scan():
    nodes=catalog()
    for k in set(tests)-nodes.keys():
        del tests[k]
    now=time.monotonic()
    for k,n in nodes.items():
        if k==PRIMARY and guardian.PAUSE.exists():
            tests.pop(k,None)
            continue
        if k==PRIMARY and fronts.read("settings.json",{}).get("revision")!=fronts.read("front-status.json",{}).get("revision"):
            tests.pop(k,None)
            continue
        live=listening(n["port"])
        s=observe(k,n,live,now)
        if live and not s["checking"] and now>=s["due"] and slots.acquire(False):
            s["checking"]=True
            threading.Thread(target=background,args=(k,s,s["stamp"]),daemon=True).start()


def assign(d, name, key, previous, nodes):
    if profiles().get(d) != name or not name:
        raise ValueError("配置已变化，请刷新")
    folder = EDGE / d
    path = folder / "Preferences"
    if folder.is_junction() or folder.is_symlink() or path.is_symlink():
        raise ValueError("不支持重定向的配置")
    raw = path.read_bytes()
    prefs = json.loads(raw)
    if route(prefs, nodes) != previous:
        raise ValueError("代理已变化，请刷新")
    if prefs.get("profile", {}).get("exit_type") == "Crashed" or locked(folder):
        raise ValueError("此配置仍在使用或未正常退出。请先正常退出对应 Edge 窗口再应用。")
    if key == "system":
        new = {"mode":"system"}
    else:
        check(key, nodes[key])
        new = {"mode":"fixed_servers", "server":endpoint(nodes[key]), "bypass_list":""}
    backup = HOME / "backups"
    backup.mkdir(parents=True, exist_ok=True)
    with (backup / f"{d}-{time.time_ns()}.json").open("x", encoding="utf-8") as f:
        json.dump({"folder":d, "had_proxy":"proxy" in prefs, "proxy":prefs.get("proxy")}, f)
    prefs["proxy"] = new
    if locked(folder):
        raise ValueError("Edge 已打开，未写入")
    atomic(path, json.dumps(prefs, separators=(",", ":")).encode(), raw)
    return f"{d} 已更新，下次打开生效。请检测出口确认。"


def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2)+"\n").encode()


def commit(changes):
    written = []
    try:
        for path, before, after in changes:
            if path.name == "Preferences" and locked(path.parent):
                raise ValueError("Edge 已重新打开，取消更新")
            if before is None and path.exists():
                raise ValueError("文件已变化")
            atomic(path, after, before)
            written.append((path,before,after))
    except Exception as err:
        failed = []
        for path,before,after in reversed(written):
            try:
                if before is None:
                    if path.read_bytes()!=after:
                        raise ValueError()
                    path.unlink()
                else:
                    atomic(path,before,after)
            except (OSError,ValueError):
                failed.append(str(path))
        if failed:
            raise ValueError("需手动检查回退文件："+"、".join(failed)) from err
        raise


def aliases():
    path=Path.home()/".ssh"/"config"
    hosts={}
    current=[]
    if not path.is_file():
        return hosts
    for line in path.read_text(encoding="utf-8-sig",errors="replace").splitlines():
        match=re.match(r"^\s*(HostName|Host|Match)(?:\s*=\s*|\s+)(.*)$",line,re.I)
        if not match:
            continue
        try:
            values=shlex.split(match[2],comments=True)
        except ValueError:
            current=[]
            continue
        tag=match[1].lower()
        if tag=="hostname":
            for name in current:
                if values and not hosts[name]:
                    hosts[name]=values[0]
        else:
            current=[v for v in values if re.fullmatch(r"[\w][\w.:-]*",v)] if tag=="host" else []
            for name in current:
                hosts.setdefault(name,"")
    return hosts


def resolve(host,user=None,port=None):
    if not re.fullmatch(r"[\w][\w.:-]*",host):
        raise ValueError("SSH 主机名无效")
    args = [str(vps.SYSTEM/"OpenSSH/ssh.exe"),"-G"]
    if user:
        args += ["-l",user]
    if port:
        args += ["-p",str(port)]
    result = subprocess.run([*args,host],capture_output=True,timeout=8,creationflags=HIDDEN)
    pairs=[line.split(" ",1) for line in result.stdout.decode(errors="replace").splitlines() if " " in line]
    fields=dict(pairs)
    fields["identities"]=list(dict.fromkeys(Path(value).name for key,value in pairs
                                            if key=="identityfile" and value.lower()!="none"))
    if result.returncode or not fields.get("hostname"):
        raise ValueError("无法解析 SSH 配置")
    return fields


def ssh_config(n, key):
    fields=resolve(n["host"],n["username"],n.get("ssh_port"))
    port=int(fields["port"])
    host=fields["hostname"]
    return dict(ssh_host=n["host"],ssh_user=n["username"],identity=key,
                ssh_port=port,ssh_ip=host,expected_ip=n["expected_ip"],local_port=n["port"],
                ssh_host_key=fields.get("hostkeyalias") or (host if port==22 else f"[{host}]:{port}"))


def verify(n, config):
    if config is None:
        return check("_draft",n)
    port = fronts.free_port()
    try:
        with fronts.tunnel(config,port):
            return check("_draft",dict(n,port=port))
    except OSError as exc:
        raise ValueError("测试隧道失败，请检查端口、主机指纹和密钥") from exc
    finally:
        tests.pop("_draft",None)


def save(k, data, editing, probe=False, migrate=False, remove=False):
    raw = vps.CATALOG.read_bytes() if vps.CATALOG.exists() else None
    nodes = json.loads(raw) if raw is not None else {}
    old = nodes.get(k)
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,38}", k) or k in (*vps.RESERVED,"other","constructor"):
        raise ValueError("请使用非保留的英文小写编号，可含数字和短横线")
    if k==PRIMARY and (not old or remove or data.get("protocol")!="ssh"):
        raise ValueError("主节点必须保留为 SSH")
    if bool(old)!=editing or k in running:
        raise ValueError("编号已占用或节点运行中，请先停止")
    n = None
    key = ""
    if not remove:
        n = {s:str(data[s]).strip() for s in ("protocol","location","expected_ip")}
        n["port"] = int(data["port"])
        if n["protocol"]=="ssh":
            n.update(host=data["host"].strip(), username=data["username"].strip())
            if data.get("ssh_port"):
                n["ssh_port"]=int(data["ssh_port"])
            key=data.get("identity","").strip()
            if key:
                if not re.match(r"^[A-Za-z]:[\\/]",key) or key.lower().endswith(".pub") or not Path(key).is_file():
                    raise ValueError("请选择本机 SSH 私钥文件")
                n["key_ref"]=k
        vps.validate(n)
        if any(a!=k and b["port"]==n["port"] for a,b in nodes.items()):
            raise ValueError("本地端口已分配")
        if n["protocol"]=="ssh" and (not old or old["port"]!=n["port"]):
            import socket
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                sock.bind(("127.0.0.1",n["port"]))
    if old and k!=PRIMARY and old["protocol"]=="ssh" and listening(old["port"]):
        raise ValueError("旧端口仍在监听，请先停止该隧道")
    changes=[]
    backups={}
    if old and not probe:
        for d in profiles():
            path=EDGE/d/"Preferences"
            before=path.read_bytes()
            prefs=json.loads(before)
            if route(prefs,nodes)!=k:
                continue
            if remove or not migrate:
                raise ValueError("已有绑定，请先解除绑定或勾选同步")
            if path.parent.is_junction() or path.parent.is_symlink() or path.is_symlink() or locked(path.parent) or prefs.get("profile",{}).get("exit_type")=="Crashed":
                raise ValueError("请先正常退出关联的 Edge 配置："+d)
            if endpoint(old)!=endpoint(n):
                backups[d]=prefs["proxy"].copy()
                prefs["proxy"]["server"]=endpoint(n)
                changes.append((path,before,json.dumps(prefs,separators=(",",":")).encode()))
    config=ssh_config(n,key) if n and n["protocol"]=="ssh" else None
    if config and data.get("server") and config["ssh_ip"].lower()!=data["server"].strip().lower():
        raise ValueError("SSH 目标地址已变化，请重新选择配置")
    if config and not probe:
        for other,item in nodes.items():
            if other==k or item["protocol"]!="ssh" or item["username"]!=n["username"]:
                continue
            try:
                target=ssh_config(item,"")
            except (OSError,ValueError,subprocess.TimeoutExpired):
                continue
            if (target["ssh_ip"].lower(),target["ssh_port"])==(config["ssh_ip"].lower(),config["ssh_port"]):
                raise ValueError("服务器、用户名与 SSH 端口重复，已有节点："+item["location"])
    if k==PRIMARY:
        ipaddress.IPv4Address(config["ssh_ip"])
        ipaddress.IPv4Address(config["expected_ip"])
        config["revision"]=str(time.time_ns())
        for name,values in [("settings.json",config),("fronts.json",{x:config[x] for x in ("ssh_ip","ssh_port","ssh_host_key")})]:
            path=fronts.ROOT/name
            before=path.read_bytes()
            changes.append((path,before,encode({**json.loads(before),**values})))
    if n:
        result=verify(n,config)
        if probe:
            return {"probe":result}
        nodes[k]=n
    else:
        del nodes[k]
    if key or (old and old.get("key_ref")):
        before=vps.KEYS.read_bytes() if vps.KEYS.exists() else None
        keys=json.loads(before or b"{}")
        keys.pop(k,None)
        if key:
            keys[k]=key
        changes.append((vps.KEYS,before,encode(keys)))
    changes.append((vps.CATALOG,raw,encode(nodes)))
    backup=HOME/"backups"/str(time.time_ns())
    backup.mkdir(parents=True)
    for path,before,_ in changes:
        if before is not None and path.name!="Preferences":
            (backup/path.name).write_bytes(before)
    (backup/"proxies.json").write_bytes(encode(backups))
    commit(changes)
    tests.pop(k,None)
    if k==PRIMARY:
        return "主节点已验证并保存。请注销并重新登录 Windows 后再使用关联配置。"
    return "节点已删除" if remove else "已验证并保存。SSH 节点需点击连接后再使用。"


def launch(n):
    vps.validate(n)
    return subprocess.Popen([str(vps.SYSTEM/"OpenSSH/ssh.exe"),"-NTx","-o","BatchMode=yes",
        "-o","StrictHostKeyChecking=yes","-o","ForwardAgent=no","-o","ExitOnForwardFailure=yes",
        "-o","ConnectTimeout=8","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=3",
        *vps.ssh_options(n),"-l",n["username"],"-D","127.0.0.1:"+str(n["port"]),n["host"]],
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=HIDDEN)


guard = threading.RLock()
ending = threading.Event()
next_guardian = 0


def ensure_guardian():
    global next_guardian
    if time.monotonic()<next_guardian or guardian.PAUSE.exists() or guardian.active():
        return
    if PRIMARY not in catalog() or not (fronts.ROOT/"fronts.json").exists():
        return
    next_guardian=time.monotonic()+15
    guardian.spawn(Path(guardian.__file__))
    log("正在启动主隧道守护")


def maintain():
    while not ending.wait(3):
        with guard:
            for k,(proc,started,count,node) in list(running.items()):
                try:
                    if proc.poll() is not None:
                        if count >= 3 or listening(node["port"]) or catalog().get(k)!=node:
                            del running[k]
                            if tests.get(k,{}).get("since") is None and not tests.get(k,{}).get("alarm"):
                                observe(k,node,False,time.monotonic()).update(phase="startFailed")
                                alert(k,"SSH 启动失败，请检查认证和端口")
                            log(node["location"]+" 已停止，请检查节点设置、端口和 SSH 认证")
                        elif time.monotonic()-started > 15:
                            running[k] = launch(node),time.monotonic(),count+1,node
                            log(node["location"]+" 正在重连")
                    elif count and time.monotonic()-started>60 and listening(node["port"]):
                        running[k] = proc,started,0,node
                except (OSError,ValueError) as exc:
                    log(str(exc))
            try:
                ensure_guardian()
                scan()
            except (OSError,ValueError,KeyError) as exc:
                log("检测状态读取失败："+str(exc))


def status():
    nodes = catalog()
    rows = []
    for d,name in profiles().items():
        try:
            folder = EDGE/d
            prefs = json.loads((folder/"Preferences").read_bytes())
            rows.append(dict(folder=d,name=name,key=route(prefs,nodes),busy=locked(folder)))
        except (OSError,ValueError):
            log(d+" 暂时无法读取")
    for k,n in nodes.items():
        s=tests.get(k)
        if s and s.get("node")==n:
            n["health"]={field:s.get(field) for field in ("phase","actual","ms","at","checking")}
            if s["since"] is not None:
                n["health"]["seconds"]=int(time.monotonic()-s["since"])
            if s.get("healthy") is not None and time.time()-s["at"]<=120:
                n["health"]["healthySeconds"]=int(time.monotonic()-s["healthy"])
        n["identity"]=vps.identity(n)
        n["live"] = listening(n["port"])
        n["owned"] = k in running
    front = fronts.read("front-status.json",{})
    if PRIMARY in nodes:
        nodes[PRIMARY].update(paused=guardian.PAUSE.exists(),guarded=guardian.active())
    if PRIMARY in nodes and fronts.read("settings.json",{}).get("revision")!=front.get("revision"):
        nodes[PRIMARY].update(pending=True,live=False)
        front={}
    fresh = time.time()-front.get("at",0)<100 and nodes.get(PRIMARY,{}).get("live")
    return dict(nodes=nodes,profiles=rows,logs=logs,history=guardian.recent() if PRIMARY in nodes else [],front=front if fresh else {},
                preferred=fronts.selection()[0],choices=fronts.read("fronts.json",{}).get("fronts",[]))


def action(req):
    global next_guardian
    op = req["op"]
    k = req.get("key","")
    nodes = catalog()
    if op=="state":
        return ""
    if op=="resolve":
        name=req["alias"]
        if name not in aliases() and not any(n.get("host")==name for n in nodes.values()):
            raise ValueError("配置已变化，请重新打开编辑窗口")
        info=resolve(name)
        return {"resolved":dict(host=name,server=info["hostname"],username=info["user"],port=info["port"],
                                identities=info["identities"])}
    if op in ("free","editor"):
        port=fronts.free_port()
        while any(n["port"]==port for n in nodes.values()):
            port=fronts.free_port()
        if op=="editor":
            return {"editor":dict(key=k,aliases=aliases(),port=port)}
        return {"free":port}
    if op in ("save","probe","remove"):
        if op!="remove" and not req.get("editing",True):
            k="node-"+uuid.uuid4().hex
        return save(k,req.get("data",{}),req.get("editing",True),op=="probe",req.get("migrate",False),op=="remove")
    if k==PRIMARY and PRIMARY in nodes and op in ("stop","start"):
        tests.pop(k,None)
        if op=="stop":
            guardian.PAUSE.touch()
            return "正在停止主隧道，自动恢复已暂停。点击连接可恢复。"
        fronts.settings()
        guardian.PAUSE.unlink(missing_ok=True)
        next_guardian=0
        ensure_guardian()
        return "已启用主隧道自动恢复"
    if (k==PRIMARY or op=="front") and fronts.read("settings.json",{}).get("revision")!=fronts.read("front-status.json",{}).get("revision") and op!="start":
        raise ValueError("主节点正在等待新配置启动")
    if op=="front":
        if k not in ["direct","auto",*fronts.settings()["fronts"]]:
            raise ValueError("未知线路")
        fronts.write("front-selection.json",{"preferred":k,"revision":time.time_ns()})
        return "已更新首选线路，等待后台确认"
    if op=="apply":
        return assign(req["folder"],req["name"],k,req["previous"],nodes)
    if op=="browser":
        if req["folder"] not in profiles():
            raise ValueError("未知配置")
        vps.edge_check(req["folder"],nodes.get(k))
        return "请查看 Edge 检测页"
    n=nodes[k]
    if op=="check":
        return check(k,n)
    if op=="start" and not listening(n["port"]) and k not in running:
        tests.pop(k,None)
        if n["protocol"]=="ssh":
            running[k]=launch(n),time.monotonic(),0,n
        else:
            raise ValueError("请在对应代理客户端启动端口")
        return "已请求启动，等待端口就绪"
    if op=="stop" and k in running:
        proc=running[k][0]
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=3)
        running.pop(k)
        tests.pop(k,None)
        return "已停止该隧道"
    raise ValueError("状态已变更，请刷新")


if __name__=="__main__":
    from contextlib import redirect_stdout
    if "--check" not in sys.argv:
        threading.Thread(target=maintain,daemon=True).start()
    try:
        for line in sys.stdin.buffer:
            try:
                with guard, redirect_stdout(sys.stderr):
                    note=action(json.loads(line))
                    if isinstance(note,dict):
                        reply=note
                    else:
                        if note:
                            log(note)
                        reply=dict(state=status(),note=note)
            except Exception as err:
                log(str(err))
                reply=dict(error=str(err))
            print(json.dumps(reply),flush=True)
    finally:
        ending.set()
        with guard:
            for proc,_,_,_ in running.values():
                if proc.poll() is None:
                    proc.terminate()
