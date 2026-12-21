"""Yuetong front nodes for the private Singapore SSH tunnel."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import ctypes
import json
import os
from pathlib import Path
import re
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
import subprocess
import tempfile
import guardian
import sys
from threading import Thread
import time


ROOT = Path(os.environ["LOCALAPPDATA"]) / "GptWeeklyLax"
CLASH = Path(os.environ["APPDATA"]) / "io.github.clash-verge-rev.clash-verge-rev"
SYSTEM = Path(os.environ["SystemRoot"]) / "System32"
HIDDEN = subprocess.CREATE_NO_WINDOW
TRACE = "https://chatgpt.com/cdn-cgi/trace"


def read(name, default=None):
    path = ROOT / name
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def settings():
    user = read("settings.json")
    fronts = read("fronts.json")
    if user is None or fronts is None:
        raise ValueError("The Singapore front-node settings have not been installed.")
    return {**user, **fronts}


def write(name, value):
    with tempfile.NamedTemporaryFile(dir=ROOT, delete=False, mode="w", encoding="utf-8") as file:
        temporary = Path(file.name)
        json.dump(value, file, ensure_ascii=False, indent=2)
    try:
        temporary.replace(ROOT / name)
    finally:
        temporary.unlink(missing_ok=True)


def subscription(ids):
    index = (CLASH / "profiles.yaml").read_text(encoding="utf-8-sig")
    records = re.split(r"(?m)^- uid:\s*", index)
    files = []
    for record in records:
        label = re.search(r"(?m)^  name:\s*(.+)$", record)
        filename = re.search(r"(?m)^  file:[ \t]*([\w.-]+\.yaml)$", record)
        if label and filename and re.search(r"Yue\.to|悦通", label[1], re.I):
            files.append(CLASH / "profiles" / filename[1])
    if len(files) != 1:
        raise ValueError("Expected one local Yuetong subscription.")
    rows = {}
    document = files[0].read_text(encoding="utf-8-sig")
    sections = re.split(r"(?m)^proxies:[ \t]*\n", document, maxsplit=1)
    if len(sections) != 2:
        raise ValueError("Yuetong subscription has no inline proxy list.")
    source = re.split(r"(?m)^[\w-]+:", sections[1], maxsplit=1)[0]
    for line in source.splitlines():
        sid = re.search(r"\bserver_id:\s*(\d+)(?=[, }])", line)
        name = re.search(r'\bname:\s*("(?:[^"\\]|\\.)*")', line)
        protocol = re.search(r"\btype:\s*(vless|anytls|hysteria2)(?=[, }])", line)
        if not (sid and name and protocol and sid[1] in ids):
            continue
        label = re.sub(r"\\U[0-9a-fA-F]{8}", "", name[1]).strip('"')
        label = re.sub(r"\s+", " ", label).removeprefix("悦 · ").strip()
        if not label.startswith(("台湾", "香港")):
            continue
        normalized = line[:name.start(1)] + '"yue-' + sid[1] + '"' + line[name.end(1):]
        rows[sid[1]] = (label, protocol[1], normalized.strip())
    return rows


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_port(process, port, seconds):
    deadline = time.monotonic() + seconds
    while process.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.25):
                return True
        except OSError:
            time.sleep(.2)
    return False


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def core(binary, candidates):
    if not candidates:
        yield {}
        return
    ports = {}
    while len(ports) < len(candidates):
        port = free_port()
        if port not in ports.values():
            ports[list(candidates)[len(ports)]] = port
    listeners = [{"name": f"socks-{sid}", "type": "socks", "listen": "127.0.0.1",
                  "port": port, "proxy": f"yue-{sid}", "udp": False}
                 for sid, port in ports.items()]
    with tempfile.TemporaryDirectory(prefix="lax-yue-front-") as folder:
        path = Path(folder) / "mihomo.yaml"
        lines = [
            "mode: rule", "log-level: silent", "ipv6: false",
            "listeners: " + json.dumps(listeners),
            "rules:", "  - MATCH,REJECT", "proxies:",
        ]
        lines.extend("  " + row[2] for row in candidates.values())
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        child = subprocess.Popen([binary, "-d", folder, "-f", str(path)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=HIDDEN)
        try:
            if not wait_port(child, next(iter(ports.values())), 40):
                raise OSError("The isolated Mihomo instance did not start.")
            yield ports
        finally:
            stop(child)


def receive(conn, size):
    data = b""
    while len(data) < size:
        part = conn.recv(size - len(data))
        if not part:
            raise OSError("SOCKS connection closed.")
        data += part
    return data


def relay(source, destination):
    try:
        while block := source.recv(65536):
            destination.sendall(block)
    except OSError:
        pass
    finally:
        try:
            destination.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def bridge(listener, front_port, ssh_ip, ssh_port):
    try:
        local, _ = listener.accept()
        with local, socket.create_connection(("127.0.0.1", front_port), timeout=10) as remote:
            remote.sendall(b"\x05\x01\x00")
            if receive(remote, 2) != b"\x05\x00":
                return
            request = b"\x05\x01\x00\x01" + socket.inet_aton(ssh_ip) + ssh_port.to_bytes(2, "big")
            remote.sendall(request)
            reply = receive(remote, 4)
            if reply[:2] != b"\x05\x00":
                return
            length = {1: 4, 4: 16}.get(reply[3])
            if length is None:
                length = receive(remote, 1)[0]
            receive(remote, length + 2)
            remote.settimeout(None)
            Thread(target=relay, args=(local, remote), daemon=True).start()
            relay(remote, local)
    except OSError:
        pass


@contextmanager
def tunnel(config, port, front_port=None):
    options = [
        SYSTEM / "OpenSSH" / "ssh.exe", "-T", "-N", "-x",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
        "-o", "ForwardAgent=no", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
        "-D", f"127.0.0.1:{port}",
    ]
    if config.get("ssh_user"):
        options += ["-l", config["ssh_user"]]
    if config.get("identity"):
        options += ["-i", config["identity"], "-o", "IdentitiesOnly=yes"]
    if not front_port and config.get("ssh_port"):
        options += ["-p", str(config["ssh_port"])]
    with socket.socket() as listener:
        if front_port:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(15)
            Thread(target=bridge, args=(listener, front_port, config["ssh_ip"], config["ssh_port"]),
                   daemon=True).start()
            options += ["-o", "HostName=127.0.0.1", "-o", f"HostKeyAlias={config['ssh_host_key']}",
                        "-p", str(listener.getsockname()[1])]
        child = subprocess.Popen([*options, config["ssh_host"]], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=HIDDEN)
        try:
            if not wait_port(child, port, 14):
                if "--worker" in sys.argv:
                    guardian.logger("tunnel").warning("SSH 转发启动失败 exit=%s",child.poll())
                raise OSError("SSH forwarding did not start.")
            yield child
        finally:
            stop(child)


def fetch(port, url, timeout, *options):
    return subprocess.run(
        [SYSTEM / "curl.exe", "-sS", "--fail", "--compressed", "--noproxy", "none.invalid",
         "--proxy", f"socks5h://127.0.0.1:{port}", "--connect-timeout", str(timeout),
         "--max-time", str(timeout), *options, url],
        capture_output=True, text=True, creationflags=HIDDEN,
    )


def probe(config, port):
    started = time.monotonic()
    result = fetch(port, TRACE, config.get("probe_timeout", 8))
    if result.returncode:
        raise OSError(f"ChatGPT trace failed (curl {result.returncode}).")
    match = re.search(r"(?m)^ip=([0-9.]+)$", result.stdout)
    if not match or match[1] != config["expected_ip"]:
        raise OSError("Unexpected public exit IP.")
    return round(time.monotonic() - started, 2)


def test(config, ids):
    requested = [sid for sid in ids if sid != "direct"]
    candidates = subscription(requested) if requested else {}
    with core(config["mihomo"], candidates) as ports:
        def trial(sid):
            start = time.monotonic()
            if sid != "direct" and sid not in ports:
                return sid, "not in the current Yuetong subscription"
            try:
                endpoint = free_port()
                with tunnel(config, endpoint, ports.get(sid)):
                    trace_seconds = probe(config, endpoint)
                    before = time.monotonic()
                    homepage = fetch(endpoint, "https://chatgpt.com/", 15)
                    homepage_seconds = round(time.monotonic() - before, 2)
                if homepage.returncode or not homepage.stdout:
                    return sid, f"exit OK, homepage failed (curl {homepage.returncode})"
                return sid, f"OK | setup+trace {round(before-start, 2)}s | trace {trace_seconds}s | homepage {homepage_seconds}s"
            except OSError as error:
                return sid, str(error)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(trial, ids))
        for sid, result in results:
            print(sid, *(candidates[sid][:2] if sid in candidates else ()), result, flush=True)
        return int(any(not result.startswith("OK") for _, result in results))


def selection():
    settings = read("front-selection.json", {})
    return settings.get("preferred", "auto"), settings.get("revision", 0)


class BrowserProxy(ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    backend = None


class BrowserConnection(BaseRequestHandler):
    def handle(self):
        port = self.server.backend
        if port is None:
            return
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as ssh:
                ssh.settimeout(None)
                outgoing = Thread(target=relay, args=(self.request, ssh), daemon=True)
                outgoing.start()
                relay(ssh, self.request)
                outgoing.join()
        except OSError:
            pass


class Route:
    def __init__(self, config, front_port):
        self.config = config
        self.front_port = front_port
        self.port = None
        self.child = None
        self.stack = ExitStack()

    def sample(self):
        try:
            if self.child is None or self.child.poll() is not None:
                if self.child is not None:
                    guardian.logger("tunnel").warning("SSH 退出 exit=%s", self.child.returncode)
                self.stack.close()
                self.child = None
                self.port = free_port()
                with ExitStack() as pending:
                    child = pending.enter_context(tunnel(self.config, self.port, self.front_port))
                    probe(self.config, self.port)
                    self.stack = pending.pop_all()
                    self.child = child
            answer = fetch(self.port, "https://chatgpt.com/", self.config.get("probe_timeout", 8),
                           "--head", "-o", os.devnull, "-w", "%{http_code} %{time_starttransfer}")
            fields = answer.stdout.split()
            if answer.returncode or len(fields) != 2 or fields[0] != "200":
                raise OSError(f"ChatGPT homepage check: HTTP {fields[0] if fields else '000'}, curl {answer.returncode}.")
            return {"latency_ms": round(float(fields[1]) * 1000)}
        except (OSError, ValueError) as error:
            guardian.logger("tunnel").warning("线路检测失败 %s", guardian.diagnostic(error))
            return {"error": str(error)}


def choose_route(measured, active, preferred, streak, margin_ms):
    """Change after two consecutive clear wins, or immediately if the path fails."""
    good = {sid: result["latency_ms"] for sid, result in measured.items() if "latency_ms" in result}
    if preferred in good:
        return preferred, (None, 0)
    if not good:
        return active, (None, 0)
    fastest = min(good, key=good.get)
    if active not in good:
        return fastest, (None, 0)
    improvement = good[active] - good[fastest]
    if fastest == active or improvement < max(margin_ms, good[active] * .2):
        return active, (None, 0)
    count = streak[1] + 1 if streak[0] == fastest else 1
    if count >= 2:
        return fastest, (None, 0)
    return active, (fastest, count)


def monitor(config, ports, candidates):
    nodes = [sid for sid in config["fronts"] if sid in ports] + ["direct"]
    routes = {sid: Route(config, ports.get(sid)) for sid in nodes}
    interval = config.get("interval", 30)
    margin = config.get("switch_margin_ms", 350)
    active = None
    streak = (None, 0)
    requested = None
    measured = {}
    sampled_at = None

    def publish(phase, preferred):
        if getattr(publish,"last",None)!=(phase,active):
            guardian.logger("tunnel").info("线路状态 %s route=%s",phase,active)
            publish.last=(phase,active)
        label = candidates[active][0] if active in candidates else "主节点直连" if active else None
        write("front-status.json", {
            "revision": config.get("revision"),
            "phase": phase, "active": active, "label": label, "preferred": preferred,
            "measurements": measured, "interval_seconds": interval, "sampled_at": sampled_at,
            "at": time.time(),
        })

    with BrowserProxy(("127.0.0.1", config["local_port"]), BrowserConnection) as listener:
        Thread(target=listener.serve_forever, daemon=True).start()
        try:
            with ThreadPoolExecutor(max_workers=len(routes)) as pool:
                next_round = 0
                running = {}
                while not guardian.PAUSE.exists():
                    now = time.monotonic()
                    wanted = selection()
                    if not running and now >= next_round:
                        running = {sid: pool.submit(route.sample) for sid, route in routes.items()}
                        next_round = now + interval
                        if not measured:
                            publish("measuring", wanted[0])
                    finished = bool(running) and all(job.done() for job in running.values())
                    if finished:
                        measured = {sid: job.result() for sid, job in running.items()}
                        sampled_at = time.time()
                        running = {}
                        active, streak = choose_route(measured, active, wanted[0], streak, margin)
                    elif wanted != requested and measured:
                        active, streak = choose_route(measured, active, wanted[0], (None, 0), margin)
                    if finished or wanted != requested:
                        requested = wanted
                        listener.backend = routes[active].port if active else None
                        if measured:
                            if not active:
                                phase = "failed"
                            else:
                                phase = "ready" if "latency_ms" in measured[active] else "degraded"
                            publish(phase, wanted[0])
                    time.sleep(.25)
        finally:
            listener.shutdown()
            for route in routes.values():
                route.stack.close()


def service(config):
    guardian.supervise()


def worker(config):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    mutex = kernel.CreateMutexW(None, False, r"Local\GptWeeklyLaxTunnel")
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if ctypes.get_last_error() == 183:
            raise SystemExit(23)
        with ExitStack() as stack:
            try:
                candidates = subscription(config["fronts"])
                ports = stack.enter_context(core(config["mihomo"], candidates))
            except (OSError, ValueError) as exc:
                guardian.logger("tunnel").warning("前置初始化失败，使用直连 %s",guardian.diagnostic(exc))
                candidates, ports = {}, {}
            monitor(config, ports, candidates)
    finally:
        kernel.CloseHandle(mutex)


def cli(arguments):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    sub.add_parser("status")
    test_parser = sub.add_parser("test")
    test_parser.add_argument("node", nargs="*", help="front ID or direct")
    pick = sub.add_parser("select")
    pick.add_argument("node", help="front ID, auto, or direct")
    args = parser.parse_args(arguments)
    config = settings()
    valid = [*config["fronts"], "direct"]
    if args.action == "list":
        print("auto: 按排序自动选择并接续")
        rows = subscription(config["fronts"])
        for sid in config["fronts"]:
            print(sid, *rows[sid][:2] if sid in rows else ("当前订阅缺失",))
        print("direct: 主节点直连")
    elif args.action == "status":
        report = read("front-status.json")
        if not report:
            raise ValueError("No status has been written by the tunnel service.")
        for key in ("at", "sampled_at"):
            if report.get(key):
                report[key] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(report[key]))
        print(json.dumps(report, ensure_ascii=False))
    elif args.action == "select":
        if args.node not in ["auto", *valid]:
            raise ValueError("Unknown front ID. Run front list.")
        write("front-selection.json", {"preferred": args.node, "revision": time.time_ns()})
        print(f"Preferred front: {args.node}. Run front status to check the active path.")
    else:
        if any(sid not in valid for sid in args.node):
            raise ValueError("Unknown front ID. Run front list.")
        return test(config, args.node or valid)
    return 0


if __name__ == "__main__":
    if "--worker" in sys.argv:
        try:
            if not guardian.PAUSE.exists():
                guardian.contain_children()
                worker(settings())
        except Exception as exc:
            guardian.logger("tunnel").error("后台异常 %s",guardian.diagnostic(exc))
            raise
    else:
        guardian.supervise()
