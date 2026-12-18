const route = document.querySelector("#route");
const apply = document.querySelector("#apply");
const status = document.querySelector("#status");
const nodes = new Map();

function endpoint(node) {
  if (node.protocol === "ssh" && !node.username?.trim()) {
    throw new Error("请先在节点清单中配置 SSH 用户名。");
  }
  const scheme = {ssh: "socks5", socks5: "socks5", http: "http"}[node.protocol];
  if (!["socks5", "http"].includes(scheme) || !Number.isInteger(node.port) ||
      node.port < 1 || node.port > 65535) {
    throw new Error("节点协议或本机端口无效。");
  }
  return {scheme, host: "127.0.0.1", port: node.port};
}

function readProxy() {
  return chrome.proxy.settings.get({incognito: false});
}

async function initialize() {
  const response = await fetch("nodes.json", {cache: "no-store"});
  if (!response.ok) throw new Error("无法读取节点清单。");
  const catalog = await response.json();
  route.add(new Option("使用 Windows 系统代理", "system"));
  for (const [id, node] of Object.entries(catalog)) {
    nodes.set(id, node);
    route.add(new Option(node.location, id));
  }
  const current = await readProxy();
  if (!["controllable_by_this_extension", "controlled_by_this_extension"].includes(current.levelOfControl)) {
    throw new Error("代理由其他扩展或管理员策略控制。");
  }
  const server = current.value.rules?.singleProxy;
  const match = [...nodes].find(([, node]) => {
    try {
      const target = endpoint(node);
      return server?.scheme === target.scheme && server.host === target.host && server.port === target.port;
    } catch {
      return false;
    }
  });
  if (match && current.value.mode === "fixed_servers") {
    route.value = match[0];
    status.textContent = `当前代理：${match[1].location}。预期出口 ${match[1].expected_ip}。`;
  } else {
    status.textContent = current.value.mode === "system"
      ? "当前使用 Windows 系统代理。"
      : "当前代理不在节点清单中。选好后点「应用」。";
  }
  route.disabled = false;
  apply.disabled = false;
}

apply.addEventListener("click", async () => {
  apply.disabled = true;
  try {
    const id = route.value;
    const value = id === "system" ? {mode: "system"} : {
      mode: "fixed_servers",
      rules: {singleProxy: endpoint(nodes.get(id))}
    };
    await chrome.proxy.settings.set({value, scope: "regular"});
    const current = await readProxy();
    if (current.levelOfControl !== "controlled_by_this_extension" ||
        current.value.mode !== value.mode ||
        (value.rules && current.value.rules?.singleProxy?.port !== value.rules.singleProxy.port)) {
      throw new Error("Edge 没有应用预期的代理设置。");
    }
    status.textContent = id === "system"
      ? "已切回 Windows 系统代理。"
      : `已选择 ${nodes.get(id).location}。预期出口 ${nodes.get(id).expected_ip}。`;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    apply.disabled = false;
  }
});

document.querySelector("#verify").addEventListener("click", () => {
  chrome.tabs.create({url: "https://chatgpt.com/cdn-cgi/trace"});
});

initialize().catch(error => { status.textContent = error.message; });
