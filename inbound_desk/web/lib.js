// Small DOM and formatting helpers. Text always goes through text nodes, so lead data cannot become markup.
export function h(tag, props = {}, ...children) {
  const svg = ["svg", "g", "rect", "path", "line", "text"].includes(tag);
  const node = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "style") Object.assign(node.style, value);
    else if (key === "value") node.value = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(3).filter(child => child !== null && child !== undefined && child !== false));
  return node;
}

class ApiError extends Error {
  constructor(status, code) { super(code); this.status = status; this.code = code; }
}

export async function api(path, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method, credentials: "same-origin",
      headers: { "X-Console-Request": "1", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch { throw new ApiError(0, "unreachable"); }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, data.detail || "request_failed");
  return data;
}

export const number = value => Number(value).toLocaleString("en-GB");
export const percent = (part, whole) => whole ? `${Math.round(100 * part / whole)}%` : "0%";
const UTC = { timeZone: "UTC" };
export const dateTime = value => new Date(value).toLocaleString("en-GB",
  { ...UTC, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
export const clock = value => new Date(value).toLocaleString("en-GB",
  { ...UTC, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" });
export const day = value => new Date(value + "T00:00:00Z").toLocaleDateString("en-GB", { ...UTC, day: "numeric", month: "short" });
export function ago(value) {
  const elapsed = Math.max(0, (Date.now() - new Date(value)) / 1000);
  if (elapsed < 60) return `${Math.floor(elapsed)}s ago`;
  if (elapsed < 3600) return `${Math.floor(elapsed / 60)}m ago`;
  if (elapsed < 172800) return `${Math.floor(elapsed / 3600)}h ago`;
  return `${Math.floor(elapsed / 86400)}d ago`;
}

let toastTimer;
export function toast(message) {
  const node = document.getElementById("toast");
  node.textContent = message;
  node.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.remove("show"), 4500);
}
