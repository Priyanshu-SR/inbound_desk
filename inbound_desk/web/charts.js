// Dependency-free charts. Marks are at most 24px wide with 2px gaps, and every chart has a table view.
import { h, number, percent, day } from "./lib.js";

export const CATEGORIES = [
  { key: "job_offer", label: "Job offer", tone: "job" },
  { key: "paid_project", label: "Paid project", tone: "project" },
  { key: "networking", label: "Networking", tone: "networking" },
  { key: "manual_review", label: "Manual Review", tone: "review" },
  { key: "disqualified", label: "Disqualified", tone: "neutral" },
  { key: "unsorted", label: "Not sorted yet", tone: "faint" },
];

const tooltip = () => document.getElementById("tooltip");
function showTooltip(target, title, rows) {
  const box = tooltip();
  box.replaceChildren(h("div", { class: "tooltip-title" }, title), ...rows.map(([label, value, tone]) =>
    h("div", { class: "tooltip-row" }, h("i", { class: `key ${tone || ""}` }), h("strong", {}, value), h("span", {}, label))));
  box.hidden = false;
  const mark = target.getBoundingClientRect(), size = box.getBoundingClientRect();
  const left = Math.min(Math.max(8, mark.left + mark.width / 2 - size.width / 2), innerWidth - size.width - 8);
  const above = mark.top - size.height - 8;
  box.style.left = `${left}px`;
  box.style.top = `${above > 8 ? above : mark.bottom + 8}px`;
}
export const hideTooltip = () => { tooltip().hidden = true; };
const hover = (title, rows) => ({
  tabindex: 0, role: "img", "aria-label": `${title}: ${rows.map(([label, value]) => `${label} ${value}`).join(", ")}`,
  onpointerenter: event => showTooltip(event.currentTarget, title, rows), onpointerleave: hideTooltip,
  onfocus: event => showTooltip(event.currentTarget, title, rows), onblur: hideTooltip,
});

function niceMax(value) {
  if (value <= 24) return Math.max(4, Math.ceil(value / 4) * 4);
  const unit = 10 ** Math.floor(Math.log10(value));
  return [1, 1.2, 1.6, 2, 2.4, 3.2, 4, 6, 8, 10].map(step => Math.round(step * unit)).find(step => step >= value && step % 4 === 0);
}

// Rounded top corners only, square on the baseline.
const column = (x, y, width, height, round) => {
  const r = round ? Math.min(4, width / 2, height) : 0;
  return `M${x},${y + height}V${y + r}Q${x},${y} ${x + r},${y}H${x + width - r}Q${x + width},${y} ${x + width},${y + r}V${y + height}Z`;
};

// Charts draw at real pixel size and redraw when the card changes width.
function responsive(draw, height) {
  const holder = h("div", { class: "plot", style: { height: `${height}px` } });
  let last = 0;
  new ResizeObserver(([entry]) => {
    const width = Math.floor(entry.contentRect.width);
    if (width && width !== last) { last = width; holder.replaceChildren(draw(width, height)); }
  }).observe(holder);
  return holder;
}

function frame(width, height, max, margin) {
  const plotHeight = height - margin.top - margin.bottom;
  const y = value => margin.top + plotHeight * (1 - value / max);
  const grid = [0, .25, .5, .75, 1].map(step => h("g", {},
    h("line", { class: step ? "grid" : "axis", x1: margin.left, x2: width - margin.right, y1: y(max * step), y2: y(max * step) }),
    h("text", { class: "tick", x: margin.left - 8, y: y(max * step) + 4, "text-anchor": "end" }, number(max * step))));
  return { y, grid, plotHeight };
}

export function dailyCategories(rows) {
  const series = CATEGORIES.filter(category => rows.some(row => row[category.key]));
  const total = row => CATEGORIES.reduce((sum, category) => sum + row[category.key], 0);
  const max = niceMax(Math.max(...rows.map(total)));
  const margin = { top: 10, right: 4, bottom: 26, left: 34 };
  const plot = responsive((width, height) => {
    const { y, grid, plotHeight } = frame(width, height, max, margin);
    const slot = (width - margin.left - margin.right) / rows.length;
    const bar = Math.min(24, Math.max(2, slot * .68));
    const every = Math.ceil(rows.length / Math.max(2, Math.floor((width - margin.left) / 72)));
    const marks = rows.map((row, index) => {
      const left = margin.left + index * slot, x = left + (slot - bar) / 2;
      const present = series.filter(category => row[category.key]);
      let base = 0;
      const segments = present.map((category, place) => {
        const top = y(base + row[category.key]), bottom = y(base) - (place ? 2 : 0);
        base += row[category.key];
        return h("path", { class: `fill ${category.tone}`, d: column(x, top, bar, Math.max(1, bottom - top), place === present.length - 1) });
      });
      const details = present.map(category => [category.label, number(row[category.key]), category.tone]).reverse();
      return h("g", { class: "mark", ...hover(`${day(row.day)}, ${number(total(row))} ${total(row) === 1 ? "lead" : "leads"}`, details) },
        h("rect", { class: "hit", x: left, y: margin.top, width: slot, height: plotHeight }), segments,
        index % every === 0 ? h("text", { class: "tick", x: left + slot / 2, y: height - 6, "text-anchor": "middle" }, day(row.day)) : null);
    });
    return h("svg", { width, height }, grid, marks);
  }, 260);
  const table = dataTable(["Day (UTC)", ...series.map(category => category.label), "Total"],
    [...rows].reverse().map(row => [day(row.day), ...series.map(category => number(row[category.key])), number(total(row))]));
  return { plot: h("div", {}, legend(series), plot), table };
}

export function rankedBars(rows, { whole, heading }) {
  const max = Math.max(1, ...rows.map(row => row.value));
  const plot = h("div", { class: "ranked" }, rows.map(row =>
    h("div", { class: "ranked-row", ...hover(row.label, [[`of ${number(whole)} leads`, percent(row.value, whole), row.tone]]) },
      h("span", { class: "ranked-label" }, row.label),
      h("span", { class: "ranked-track" },
        h("i", { class: `ranked-bar bg-${row.tone}`, style: { width: `${row.value ? Math.max(1, 100 * row.value / max) : 0}%` } }),
        h("b", {}, number(row.value))))));
  return { plot, table: dataTable([heading, "Leads", "Share"], rows.map(row => [row.label, number(row.value), percent(row.value, whole)])) };
}

const legend = series => h("ul", { class: "legend" }, series.map(category => h("li", {}, h("i", { class: `swatch bg-${category.tone}` }), category.label)));

function dataTable(headings, rows) {
  return h("div", { class: "table-scroll chart-table" }, h("table", {},
    h("thead", {}, h("tr", {}, headings.map((heading, index) => h("th", { scope: "col", class: index ? "num" : null }, heading)))),
    h("tbody", {}, rows.map(row => h("tr", {}, row.map((cell, index) => h("td", { class: index ? "num" : null }, cell)))))));
}
