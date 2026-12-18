"""Manage local Edge proxy endpoints and check their public exits."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlencode, urlsplit


CATALOG = Path(__file__).resolve().parent / "edge" / "nodes.json"
SYSTEM = Path(os.environ["SystemRoot"]) / "System32"
TRACE = "https://chatgpt.com/cdn-cgi/trace"
PROTOCOLS = ("ssh", "socks5", "http")
RESERVED = ("direct", "system")
KEYS = Path(os.environ["LOCALAPPDATA"]) / "EdgeTunnel/ssh-keys.json"


def identity(node):
    if not node.get("key_ref"):
        return ""
    return json.loads(KEYS.read_bytes())[node["key_ref"]]


def ssh_options(node):
    args = ["-p", str(node["ssh_port"])] if node.get("ssh_port") else []
    key = identity(node)
    if key:
        args.extend(["-i", key, "-o", "IdentitiesOnly=yes"])
    return args


def validate(node):
    protocol = node["protocol"]
    if protocol not in PROTOCOLS:
        raise ValueError(f"unsupported protocol: {protocol}")
    if protocol == "ssh":
        if not 1 <= node.get("ssh_port",22) <= 65535:
            raise ValueError("SSH 端口必须在 1–65535 之间")
        user = node.get("username", "")
        if not user:
            raise ValueError("missing SSH username; set --username")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
            raise ValueError("invalid SSH username")
        if not re.fullmatch(r"[\w][\w.:-]*", node.get("host", "")):
            raise ValueError("invalid SSH host or OpenSSH alias")
    elif node.get("username") or node.get("host"):
        raise ValueError("configure authentication in the local SOCKS5 or HTTP client")
    if not 1 <= node["port"] <= 65535:
        raise ValueError("local port must be 1–65535")
    if not node["location"].strip():
        raise ValueError("location is required")
    ipaddress.ip_address(node["expected_ip"])
    return node


def command(scheme, target):
    return [
        str(SYSTEM / "curl.exe"), "--silent", "--show-error", "--fail", *scheme,
        "--connect-timeout", "8", "--max-time", "30", "--", target,
    ]


def proxy_arguments(node):
    if node is None:
        return ["--noproxy", "*"]
    scheme = "http" if node["protocol"] == "http" else "socks5h"
    return ["--noproxy", "none.invalid", "--proxy", f"{scheme}://127.0.0.1:{node['port']}"]


def check(node):
    result = subprocess.run(command(proxy_arguments(node), TRACE), capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "exit check failed")
    trace = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    observed = ipaddress.ip_address(trace.get("ip", ""))
    if node and observed != ipaddress.ip_address(node["expected_ip"]):
        raise ValueError(f"observed {observed}; expected {node['expected_ip']}")
    print(f"OK  {observed} ({trace.get('loc', '?')} / {trace.get('colo', '?')})")
    return 0


def edge_check(profile, node):
    root = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Edge" / "User Data"
    data = json.loads((root / "Local State").read_text(encoding="utf-8-sig"))
    profiles = [(folder, entry.get("name") or folder)
                for folder, entry in data["profile"]["info_cache"].items()
                if re.fullmatch(r"Default|Profile [0-9]+", folder)
                and (root / folder / "Preferences").is_file()]
    if not profiles:
        raise ValueError("no Edge profiles found")
    if profile:
        target = profile.strip().casefold()
        matches = [(folder, name) for folder, name in profiles
                   if target in (folder.casefold(), name.casefold())]
        if not matches:
            matches = [(folder, name) for folder, name in profiles if name.casefold().startswith(target)]
        if len(matches) != 1:
            raise ValueError("profile name is ambiguous or unknown; use the menu or profile folder")
        folder, name = matches[0]
    else:
        for index, (folder, name) in enumerate(profiles, 1):
            print(f"{index}. {name} ({folder})")
        choice = int(input("Select Edge profile number: "))
        if not 1 <= choice <= len(profiles):
            raise ValueError("invalid profile number")
        folder, name = profiles[choice - 1]
    candidates = [
        Path(os.environ[key]) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA") if key in os.environ
    ]
    edge = next((path for path in candidates if path.is_file()), None)
    if edge is None:
        raise ValueError("Microsoft Edge executable not found")
    page = CATALOG.parent.parent / "edge-check.html"
    expected = node["expected_ip"] if node else ""
    params = urlencode({"profile": f"{name} ({folder})", "expected": expected})
    subprocess.Popen([str(edge), f"--profile-directory={folder}", "--new-window",
                      f"{page.as_uri()}#{params}"])
    print(f"Opened the check in {name} ({folder}). Read the results in Edge.")
    return 0


def connect(node):
    if node["protocol"] != "ssh":
        return check(node)
    try:
        with socket.create_connection(("127.0.0.1", node["port"]), timeout=1):
            listening = True
    except OSError:
        listening = False
    if listening:
        print("Local port already listening; verifying its exit.")
        return check(node)
    print("Starting SSH in this window. Leave it open while using the node.", flush=True)
    args = [
        str(SYSTEM / "OpenSSH" / "ssh.exe"), "-N", "-T", "-x",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=8",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
        "-o", "ForwardAgent=no", "-l", node["username"],
        *ssh_options(node), "-D", f"127.0.0.1:{node['port']}", node["host"],
    ]
    return subprocess.call(args)


def save_node(options, catalog):
    if options.node in RESERVED or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", options.node):
        raise ValueError("use a node ID made of lowercase letters, numbers and hyphens")
    if not options.replace and options.node in catalog:
        raise ValueError("node already exists; use --replace to update it")
    if any(node["port"] == options.port for key, node in catalog.items() if key != options.node):
        raise ValueError("local port already belongs to another node")
    record = {
        "location": options.location, "protocol": options.protocol,
        "port": options.port, "expected_ip": options.expected_ip,
    }
    if options.host:
        record["host"] = options.host
    if options.username:
        record["username"] = options.username
    catalog[options.node] = validate(record)
    with tempfile.NamedTemporaryFile(dir=CATALOG.parent, delete=False, mode="w", encoding="utf-8") as file:
        temporary = Path(file.name)
        file.write(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
    try:
        temporary.replace(CATALOG)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Saved {options.node} in {CATALOG}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="list configured locations")
    start = sub.add_parser("connect", help="start or reuse a local proxy")
    start.add_argument("node")
    probe = sub.add_parser("check", help="check the observed IP for a node, or use direct")
    probe.add_argument("node", nargs="?", default="singapore")
    browser = sub.add_parser("edge-check", help="check the exit from an existing Edge profile")
    browser.add_argument("profile", nargs="?", help="Edge profile name or folder")
    browser.add_argument("--node", default="singapore", help="node whose expected IP to compare")
    front = sub.add_parser("front", help="manage the Singapore tunnel's Yuetong front nodes")
    front.add_argument("options", nargs=argparse.REMAINDER, help="list, status, test, or select")
    fetch = sub.add_parser("fetch", help="request a URL via a node, or use direct")
    fetch.add_argument("node")
    fetch.add_argument("url")
    save = sub.add_parser("add", help="add a location to the shared catalog")
    save.add_argument("node")
    save.add_argument("--location", required=True)
    save.add_argument("--protocol", choices=PROTOCOLS, required=True)
    save.add_argument("--port", type=int, required=True)
    save.add_argument("--expected-ip", required=True)
    save.add_argument("--host")
    save.add_argument("--username")
    save.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "front":
            from fronts import cli
            return cli(args.options)
        catalog = json.loads(CATALOG.read_text(encoding="utf-8-sig")) if CATALOG.exists() else {}
        if args.action == "list":
            for key, node in catalog.items():
                print(f"{key}  {node['location']}  {node['protocol']}  {node['expected_ip']}")
            return 0
        if args.action == "add":
            return save_node(args, catalog)
        node = None if args.node == "direct" else validate(catalog[args.node])
        if args.action == "edge-check":
            return edge_check(args.profile, node)
        if args.action == "connect":
            if not node:
                raise ValueError("direct does not require a tunnel")
            return connect(node)
        if args.action == "check":
            return check(node)
        if urlsplit(args.url).scheme not in ("http", "https"):
            raise ValueError("only HTTP and HTTPS URLs are supported")
        return subprocess.call(command(proxy_arguments(node), args.url))
    except (EOFError, KeyError, OSError, ValueError) as error:
        print(f"ERROR  {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
