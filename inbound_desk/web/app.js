// Console shell: session, hash routing, polling and the four views.
import { h, api, ago, dateTime, number, percent, toast } from "./lib.js";
import { CATEGORIES, dailyCategories, rankedBars, hideTooltip } from "./charts.js";
import { REASONS, STATUS, TONES, categoryChip, errorText, leadDetail, statusChip } from "./lead.js";

const app = document.getElementById("app");
const POLL_MS = 5000;
const VIEWS = { overview: ["Overview", overview], review: ["Review", review], leads: ["Leads", leads], system: ["System", system] };
let session = null, active = null, timer = null, generation = 0;

// Routing keeps filters and the open lead in the URL, so views can be shared and the back button works.
function location_() {
  const [name, query] = location.hash.replace(/^#\/?/, "").split("?");
  return { name: VIEWS[name] ? name : "overview", params: new URLSearchParams(query) };
}
function href(name, params = {}) {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value)).toString();
  return `#/${name}${query ? `?${query}` : ""}`;
}
const navigate = (name, params) => { location.hash = href(name, params); };
const replace = (name, params) => { history.replaceState(null, "", href(name, params)); };

// Redraw a region only when its data changed, which protects focus, selection and half-written notes.
function region(node, draw) {
  let previous;
  return data => {
    const next = JSON.stringify(data);
    if (next === previous) return;
    previous = next;
    hideTooltip();
    node.replaceChildren(...[draw(data)].flat().filter(Boolean));
  };
}

function theme(value) {
  if (value) localStorage.setItem("theme", value);
  const saved = value || localStorage.getItem("theme");
  if (saved) document.documentElement.dataset.theme = saved;
  return saved || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
}

function signIn(message) {
  clearTimeout(timer);
  generation += 1;
  session = active = null;
  document.title = "Sign in · Inbound Desk";
  const error = h("p", { class: "form-error", role: "alert" }, message || "");
  const password = h("input", { id: "password", type: "password", autocomplete: "current-password", required: true });
  const button = h("button", { class: "button primary", type: "submit" }, "Sign in");
  app.replaceChildren(h("main", { class: "sign-in" }, h("form", { onsubmit: async event => {
    event.preventDefault();
    button.disabled = true;
    error.textContent = "";
    try { await api("/v1/session", { method: "POST", body: { password: password.value } }); await load(); }
    catch (failure) {
      error.textContent = failure.status === 401 ? "That password is not correct. Try again."
        : failure.status === 429 ? "Too many wrong passwords. Wait a minute, then try again." : "The API is not reachable. Check that it is running.";
      button.disabled = false;
    }
  } }, brand(), h("h1", {}, "Sign in"), h("label", { for: "password" }, "Password"), password, error, button)));
  password.focus();
}

const brand = () => h("div", { class: "brand" }, h("img", { src: "/assets/icon.svg", alt: "", width: 26, height: 26 }), "Inbound Desk");

function start() {
  const themeButton = h("button", { type: "button", class: "link", onclick: () => { theme(theme() === "dark" ? "light" : "dark"); label(); } });
  const label = () => { themeButton.textContent = theme() === "dark" ? "Light theme" : "Dark theme"; };
  label();
  app.replaceChildren(h("div", { class: "shell" },
    h("aside", { class: "rail" }, brand(),
      h("nav", { "aria-label": "Main" }, Object.entries(VIEWS).map(([name, [title]]) =>
        h("a", { href: href(name), "data-view": name }, title, name === "review" ? h("span", { class: "count", id: "review-count" }) : null))),
      h("div", { class: "rail-foot" }, themeButton, h("button", { type: "button", class: "link", onclick: async () => { await api("/v1/session", { method: "DELETE" }).catch(() => {}); signIn(); } }, "Sign out"))),
    h("div", { class: "content" },
      session.demo ? h("div", { class: "demo-bar" }, h("p", {}, h("b", {}, "Made-up data."), " The people and companies are fictional. Apollo, HubSpot and alerts are simulated."),
        h("button", { type: "button", class: "button small", onclick: sendTestLead }, "Send test lead")) : null,
      h("div", { class: "offline", id: "offline", role: "alert", hidden: true }),
      h("main", { id: "view", tabindex: -1 }))));
  mount();
}

async function sendTestLead(event) {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const job = await api("/v1/demo/leads", { method: "POST" });
    toast("Test lead queued");
    navigate("leads", { job: job.job_id });
  } catch { toast("The test lead was not created. Try again."); }
  button.disabled = false;
}

function mount() {
  if (!session) return;
  const { name, params } = location_();
  document.querySelectorAll("nav a").forEach(link => {
    if (link.dataset.view === name) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  });
  // Same view, new parameters: let the view update itself instead of rebuilding.
  if (active?.name === name && active.update?.(params)) return poll();
  const [title, view] = VIEWS[name];
  document.title = `${title} · Inbound Desk`;
  const root = document.getElementById("view");
  root.replaceChildren();
  active = { name, ...view(root, params) };
  poll();
}

async function poll() {
  clearTimeout(timer);
  const run = ++generation;
  const view = active;
  let next = POLL_MS;
  try {
    next = await view.refresh() || POLL_MS;
    if (run === generation) offline("");
  } catch (error) {
    if (run !== generation) return;
    if (error.status === 401) return signIn("Your session ended. Sign in again.");
    if (!(error.status >= 0)) throw error;
    offline("Cannot reach the API. Showing the last loaded data and trying again.");
  }
  if (run === generation && !document.hidden) timer = setTimeout(poll, next);
}
function offline(message) {
  const node = document.getElementById("offline");
  if (node) { node.textContent = message; node.hidden = !message; }
}
function setBacklog(count) {
  const node = document.getElementById("review-count");
  if (node) node.textContent = count ? number(count) : "";
}

const heading = (title, ...extra) => h("header", { class: "page-head" }, h("h1", {}, title), extra);
const empty = (title, text) => h("div", { class: "empty" }, h("b", {}, title), h("p", {}, text));

function card(title, subtitle, { plot, table }, wide) {
  const button = h("button", { type: "button", class: "link", "aria-pressed": "false", onclick: () => {
    const show = table.hidden;
    table.hidden = !show; plot.hidden = show;
    button.textContent = show ? "Show chart" : "Show table";
    button.setAttribute("aria-pressed", String(show));
  } }, "Show table");
  table.hidden = true;
  return h("section", { class: `card${wide ? " wide" : ""}` }, h("header", {}, h("div", {}, h("h2", {}, title), h("p", { class: "muted" }, subtitle)), button), plot, table);
}

// Overview

function overview(root, params) {
  let days = ["7", "30", "90"].includes(params.get("days")) ? params.get("days") : "30";
  const body = h("div", {});
  const ranges = ["7", "30", "90"].map(value => h("button", { type: "button", "aria-pressed": String(value === days), onclick: event => {
    days = value;
    ranges.forEach(button => button.setAttribute("aria-pressed", String(button === event.currentTarget)));
    replace("overview", { days });
    body.classList.add("loading");
    poll();
  } }, `${value} days`));
  root.append(heading("Overview", h("div", { class: "segmented", role: "group", "aria-label": "Time range" }, ranges)), body);
  const draw = region(body, data => {
    const { current, previous, waiting } = data;
    if (!current.received && !previous.received) return empty("No leads yet", "Leads appear here as soon as someone sends the contact form.");
    const change = previous.received ? Math.round(100 * (current.received - previous.received) / previous.received) : null;
    const tile = (label, value, note) => h("div", { class: "tile" }, h("span", {}, label), h("strong", {}, value), h("small", {}, note));
    return [
      h("section", { class: "tiles", "aria-label": "Key figures" },
        tile("Leads received", number(current.received), change === null ? `No leads in the previous ${data.days} days` : `${change >= 0 ? "+" : ""}${change}% on the previous ${data.days} days`),
        tile("Job offers", number(current.job_offer), `${number(previous.job_offer)} in the previous ${data.days} days`),
        tile("Paid projects", number(current.paid_project), `${number(previous.paid_project)} in the previous ${data.days} days`),
        tile("Sorted automatically", percent(current.automatic, current.decided), `${number(current.automatic)} of ${number(current.decided)} leads`),
        h("a", { class: "tile", href: href("review") }, h("span", {}, "Waiting for review"), h("strong", {}, number(waiting.leads)), h("small", {}, waiting.oldest ? `Oldest arrived ${ago(waiting.oldest)}` : "Nothing to review"))),
      h("section", { class: "cards" },
        card("Leads by category", "Current category, by day received", dailyCategories(data.daily), true),
        card("Category totals", "What people write to you about", rankedBars(
          CATEGORIES.filter(({ key }) => key !== "unsorted").map(({ key, label, tone }) => ({ label, tone, value: current[key] })),
          { whole: current.received, heading: "Category" })),
        card("Why leads needed you", "Reason the rules asked for a review", data.review_reasons.length
          ? rankedBars(data.review_reasons.map(row => ({ label: REASONS[row.reason] || row.reason, value: row.leads, tone: "review" })), { whole: current.received, heading: "Reason" })
          : { plot: h("p", { class: "muted" }, "No lead needed a review in this period."), table: h("div", {}) })),
    ];
  });
  return { async refresh() {
    const requested = days;
    const data = await api(`/v1/analytics?days=${requested}`);
    if (requested !== days) return;
    setBacklog(data.waiting.leads);
    body.classList.remove("loading");
    draw(data);
  } };
}

// Leads

function leads(root, params) {
  let filters, cursors = [""], page = null, selected, opener = null;
  const read = next => { filters = { category: next.get("category") || "", status: next.get("status") || "", search: next.get("search") || "" }; selected = next.get("job") || ""; };
  read(params);
  const apply = change => { Object.assign(filters, change); cursors = [""]; replace("leads", { ...filters, job: selected }); body.classList.add("loading"); poll(); };
  const select = (label, key, options) => h("label", {}, h("span", {}, label), h("select", { onchange: event => apply({ [key]: event.target.value }) },
    h("option", { value: "" }, "All"), options.map(([value, text]) => h("option", { value, selected: filters[key] === value }, text))));
  let typing;
  const search = h("input", { type: "search", value: filters.search, maxlength: 100, placeholder: "Name, email or company", oninput: event => {
    clearTimeout(typing);
    typing = setTimeout(() => apply({ search: event.target.value.trim() }), 250);
  } });
  const body = h("div", {}), drawer = h("aside", { class: "drawer", "aria-label": "Lead details", hidden: true });
  const statuses = ["queued", "processing", "retry_wait", "completed", "failed"].map(key => [key, STATUS[key][0]]);
  root.append(heading("Leads"), h("div", { class: "filters" }, h("label", {}, h("span", {}, "Search"), search),
    select("Category", "category", Object.keys(TONES).map(name => [name, name])), select("Status", "status", statuses)), body, drawer);

  const open = (jobId, from) => { opener = from; selected = jobId; navigate("leads", { ...filters, job: jobId }); };
  const close = () => { selected = ""; replace("leads", filters); drawer.hidden = true; shown = ""; opener?.isConnected && opener.focus(); };
  const onKey = event => {
    if (!drawer.isConnected) document.removeEventListener("keydown", onKey);
    else if (event.key === "Escape" && !drawer.hidden) close();
  };
  document.addEventListener("keydown", onKey);
  const drawTable = region(body, data => data.items.length ? [
    h("div", { class: "table-scroll" }, h("table", { class: "leads-table" },
      h("thead", {}, h("tr", {}, ["Person", "Category", "Message", "Status", "Received (UTC)"].map(title => h("th", { scope: "col" }, title)))),
      h("tbody", {}, data.items.map(row => h("tr", { onclick: event => open(row.job_id, event.currentTarget.querySelector("button")) },
        h("td", {}, h("button", { type: "button", class: "row-link" }, row.name), h("small", {}, row.company)),
        h("td", { class: "nowrap" }, categoryChip(row.category), row.reviewed ? h("small", {}, "Set by you") : null),
        h("td", { class: "preview" }, row.preview), h("td", {}, statusChip(row.status)),
        h("td", { class: "nowrap" }, dateTime(row.received_at))))))),
    h("div", { class: "pager" }, h("span", { class: "muted" }, `Page ${cursors.length}`),
      h("button", { type: "button", class: "button small", disabled: cursors.length === 1, onclick: () => { cursors.pop(); poll(); } }, "Newer"),
      h("button", { type: "button", class: "button small", disabled: !data.next_cursor, onclick: () => { cursors.push(page.next_cursor); poll(); } }, "Older")),
  ] : filters.category || filters.status || filters.search ? empty("No matching leads", "Change or clear a filter to see more.")
    : empty("No leads yet", "Leads appear here as soon as someone sends the contact form."));
  let shown = "";
  const content = h("div", {});
  const drawLead = region(content, job => leadDetail(job, { onChange: () => poll() }));
  drawer.append(h("button", { type: "button", class: "button small close", onclick: close }, "Close"), content);

  return {
    update(next) {
      if (Object.entries(filters).some(([key, value]) => (next.get(key) || "") !== value)) return false;
      read(next);
      if (!selected) { drawer.hidden = true; shown = ""; }
      return true;
    },
    async refresh() {
      const query = new URLSearchParams(Object.entries({ ...filters, cursor: cursors.at(-1), limit: "20" }).filter(([, value]) => value));
      const requested = selected;
      const [list, job] = await Promise.all([api(`/v1/jobs?${query}`),
        requested ? api(`/v1/jobs/${requested}`).catch(error => { if ([404, 422].includes(error.status)) return null; throw error; }) : null]);
      body.classList.remove("loading");
      page = list;
      drawTable({ ...list, page: cursors.length });
      if (requested && requested === selected) {
        if (!job) { toast("That lead is not in this source."); close(); return; }
        drawLead(job);
        drawer.hidden = false;
        if (shown !== requested) { shown = requested; drawer.scrollTop = 0; content.querySelector("h2")?.focus(); }
      }
      const moving = job && !["completed", "failed"].includes(job.status);
      return moving ? 1000 : POLL_MS;
    },
  };
}

// Review

function review(root, params) {
  let selected = params.get("job") || "";
  const count = h("p", { class: "muted" }), list = h("div", { class: "queue" }), detail = h("div", { class: "review-detail" });
  root.append(heading("Review", count), h("div", { class: "review-layout" }, list, detail));
  const drawList = region(list, ({ items, selected: current }) => items.length ? h("ul", {}, items.map(row =>
    h("li", {}, h("button", { type: "button", "aria-current": row.job_id === current ? "true" : null, onclick: () => navigate("review", { job: row.job_id }) },
      h("b", {}, row.name), h("span", {}, REASONS[row.reason_code] || row.reason_code), h("small", {}, dateTime(row.received_at)))))) : null);
  const drawDetail = region(detail, job => job ? leadDetail(job, { onChange: async saved => {
    if (saved) { selected = ""; replace("review"); }
    await poll();
  } }) : empty("Nothing to review", "Leads wait here when the message is unclear."));
  return {
    update(next) { selected = next.get("job") || ""; return true; },
    async refresh() {
      const { items, next_cursor: more } = await api("/v1/jobs?category=Manual%20Review&status=completed&limit=100");
      const target = selected && items.some(row => row.job_id === selected) ? selected : items[0]?.job_id || "";
      const job = target ? await api(`/v1/jobs/${target}`) : null;
      setBacklog(items.length);
      count.textContent = items.length ? `${items.length}${more ? "+" : ""} waiting, newest first` : "";
      drawList({ items, selected: target });
      drawDetail(job);
    },
  };
}

// System

function system(root) {
  const body = h("div", {});
  root.append(heading("System"), body);
  const integration = { off: "Off", simulated: "Simulated", apollo: "Apollo", hubspot: "HubSpot", email: "Email", slack: "Slack" };
  const row = (label, value) => h("div", {}, h("dt", {}, label), h("dd", {}, value));
  const draw = region(body, data => {
    const online = data.workers.filter(worker => worker.online), worker = online[0] || data.workers[0];
    const using = worker?.integrations || {};
    return h("section", { class: "cards" },
      h("section", { class: "card" }, h("h2", {}, "Worker"), online.length ? null : h("div", { class: "notice critical" }, h("p", {}, "No worker is online. New leads are stored safely and wait until one starts.")),
        data.missed_alerts ? h("div", { class: "notice critical" }, h("p", {}, `${number(data.missed_alerts)} ${data.missed_alerts === 1 ? "lead" : "leads"} from the last 30 days arrived without an alert. Check Review and Leads.`)) : null,
        worker ? h("dl", { class: "facts" }, row("Online", `${online.length}`), row("Last heartbeat", online.length ? "Within 90 seconds" : `${dateTime(worker.last_seen)} UTC`),
          row("Running since", `${dateTime(worker.started_at)} UTC`), row("Company lookup", integration[using.lookup] || "Unknown"),
          row("Contacts saved to", integration[using.crm] || "Unknown"),
          row("Alerts", using.alerts?.map(name => integration[name]).join(", then ") || "Off"),
          using.lookup === "apollo" ? row("Apollo lookups used", number(data.apollo_requests)) : null) : null),
      h("section", { class: "card" }, h("h2", {}, "Queue"), h("dl", { class: "facts" }, ["queued", "processing", "retry_wait", "failed"].map(key => row(STATUS[key][0], number(data.queue[key])))),
        data.failures.length ? [h("h3", {}, "Failures"), h("ul", { class: "failures" }, data.failures.map(failure => h("li", {}, h("p", {}, errorText(failure.error_code)),
          h("small", {}, `${number(failure.leads)} ${failure.leads === 1 ? "lead" : "leads"}, code ${failure.error_code}`)))), h("a", { href: href("leads", { status: "failed" }) }, "Open failed leads")] : null),
      h("section", { class: "card wide" }, h("h2", {}, "How messages are sorted"),
        h("p", { class: "muted" }, `Fixed rules (${data.rules.version}) look for ${data.rules.phrases} phrases in the message. Only the message decides the category.`),
        h("div", { class: "table-scroll" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Category"), h("th", { scope: "col" }, "When"))),
          h("tbody", {}, [["Job offer", "Hiring, a role, a recruiter or an interview"], ["Paid project", "Freelance or contract work, rates, quotes or a budget"],
            ["Networking", "Connecting, advice, talks or collaboration, with no offer of work"],
            ["Manual Review", "Nothing matched, both a job and a project matched, or it reads like a sales pitch"],
            ["Disqualified", "Only when you choose it"]].map(([category, when]) => h("tr", {}, h("td", { class: "nowrap" }, categoryChip(category)), h("td", {}, when))))))));
  });
  return { async refresh() {
    const data = await api("/v1/system");
    // Heartbeats change constantly. Only a change of state should redraw the page.
    data.workers.forEach(worker => { if (worker.online) delete worker.last_seen; });
    draw(data);
  } };
}

addEventListener("hashchange", mount);
document.addEventListener("visibilitychange", () => { if (!document.hidden && session && active) poll(); });

async function load() {
  const who = await api("/v1/session");
  if (!who.signed_in) return signIn();
  session = who;
  start();
}

async function boot() {
  theme();
  try { await load(); }
  catch (error) { signIn(error.status === 401 ? "" : "The API is not reachable. Check that it is running."); }
}
boot();
