const parameters = new URLSearchParams(location.hash.slice(1));
const expected = parameters.get("expected");
document.querySelector("#profile").textContent = parameters.get("profile") || "当前 Edge 配置文件";
document.querySelector("#expected").textContent = expected || "仅查看实际出口";

function showIP(element, value) {
  if (typeof value !== "string" || !/^[\d.a-f:]+$/i.test(value) || !/[.:]/.test(value)) {
    element.textContent = "检测站没有返回有效的出口 IP。";
    return;
  }
  element.textContent = expected
    ? `${value}（${value === expected ? "与 VPS 出口一致" : "与 VPS 出口不一致"}）`
    : value;
}

const observed = document.querySelector("#observed");
fetch("https://api64.ipify.org?format=json", {
  cache: "no-store",
  credentials: "omit",
  signal: AbortSignal.timeout(12000)
}).then(response => {
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}).then(data => showIP(observed, data.ip)).catch(error => {
  observed.textContent = error.name === "TimeoutError" ? "12 秒内未响应。" : "查询失败。";
});

const ping0 = document.querySelector("#ping0");
const frame = document.createElement("iframe");
frame.hidden = true;
frame.setAttribute("sandbox", "allow-scripts");
frame.srcdoc = `<meta name="referrer" content="no-referrer">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' https://ping0.cc/geo/jsonp/">
  <script>
    function edgeVpsCheck(ip) {
      parent.postMessage({type: "edge-vps-ping0", ip}, "*");
    }
    function failed() {
      parent.postMessage({type: "edge-vps-ping0"}, "*");
    }
  </script>
  <script src="https://ping0.cc/geo/jsonp/edgeVpsCheck" onerror="failed()"></script>`;

function finish() {
  clearTimeout(timer);
  window.removeEventListener("message", receive);
  frame.remove();
}

function receive(event) {
  if (event.source !== frame.contentWindow || event.origin !== "null" ||
      event.data?.type !== "edge-vps-ping0") return;
  if (event.data.ip) showIP(ping0, event.data.ip);
  else ping0.textContent = "查询接口加载失败。";
  finish();
}

const timer = setTimeout(() => {
  ping0.textContent = "12 秒内未收到查询结果。";
  finish();
}, 12000);
window.addEventListener("message", receive);
document.body.append(frame);
