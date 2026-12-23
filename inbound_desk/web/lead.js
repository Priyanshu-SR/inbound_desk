// Lead vocabulary and the detail panel shared by the Leads and Review views.
import { h, api, ago, clock, dateTime, number, toast } from "./lib.js";

export const TONES = { "Job offer": "job", "Paid project": "project", "Networking": "networking", "Manual Review": "review", "Disqualified": "neutral" };
export const STATUS = {
  queued: ["Queued", "idle"], processing: ["Processing", "info"], retry_wait: ["Retry scheduled", "warning"],
  completed: ["Completed", "good"], failed: ["Failed", "critical"], reviewed: ["Category changed", "info"],
  alerted: ["Alert sent", "info"], alert_failed: ["Alert not sent", "warning"],
};
export const REASONS = {
  matched_phrases: "Matched phrases in the message",
  mixed_signals: "Mentions both a job and a project",
  possible_pitch: "Reads like a sales pitch",
  no_match: "No clear phrases found",
};
const LOOKUPS = {
  personal_email: "Not looked up, because this is a personal email address",
  self_employed: "Not looked up, because they are self employed",
  not_found: "Apollo has no match for this email domain",
  budget_used: "Not looked up, because the Apollo limit is used up",
  unavailable: "Apollo did not answer",
  off: "Apollo is switched off",
};
const ERRORS = {
  hubspot_rejected: "HubSpot refused this contact's details. The lead is safe here. Check the email address, then retry.",
  hubspot_access_denied: "HubSpot rejected the access token. Update it, then retry.",
  hubspot_retries_exhausted: "HubSpot did not respond after several attempts. Retry when it is available.",
  hubspot_rate_limited: "HubSpot was limiting requests. Retry in a few minutes.",
  hubspot_invalid_response: "HubSpot sent an answer the worker could not read. Retry in a few minutes.",
  lease_expired: "The worker stopped before finishing this lead. Check that it is running, then retry.",
  internal_error: "The worker hit an unexpected error. Check its log for this lead ID.",
  invalid_job_payload: "This lead was saved in an older format and cannot be processed.",
};
const CHANNELS = { email: "by email", slack: "by Slack" };
const DETAILS = { ...CHANNELS, sync_review: "sending the new category to HubSpot", manual_retry: "retry requested" };
export const errorText = code => ERRORS[code] || `Processing stopped with code ${code}.`;

export const categoryChip = category => h("span", { class: "chip" }, h("i", { class: `dot bg-${TONES[category] || "faint"}` }), category || "Not sorted yet");
export function statusChip(status) {
  const [label, tone] = STATUS[status] || [status, "idle"];
  return h("span", { class: `status ${tone}` }, h("i", { "aria-hidden": "true" }), label);
}

// Marks the matched phrases inside the message without building HTML from it.
function highlighted(message, signals = []) {
  const parts = [], ranges = signals.map(signal => [message.indexOf(signal), signal.length])
    .filter(([start]) => start >= 0).sort((a, b) => a[0] - b[0]);
  let position = 0;
  for (const [start, length] of ranges) {
    if (start < position) continue;
    parts.push(message.slice(position, start), h("mark", {}, message.slice(start, start + length)));
    position = start + length;
  }
  return [...parts, message.slice(position)];
}

const facts = pairs => h("dl", { class: "facts" }, pairs.filter(Boolean).map(([term, value]) => h("div", {}, h("dt", {}, term), h("dd", {}, value))));

function reviewForm(job, onChange) {
  const note = h("textarea", { id: "review-note", rows: 2, maxlength: 500 });
  const buttons = Object.keys(TONES).filter(category => category !== "Manual Review" && category !== job.category).map(category =>
    h("button", { type: "button", class: "button", onclick: async () => {
      buttons.forEach(button => { button.disabled = true; });
      try {
        await api(`/v1/jobs/${job.job_id}/review`, { method: "POST", body: { category, expected_category: job.category, note: note.value } });
        toast(`${job.lead.name} moved to ${category}`);
        await onChange(true);
      } catch (error) {
        toast(error.code === "review_conflict" ? "This lead changed in the meantime. Showing the latest version." : "The category was not saved. Try again.");
        await onChange(false);
        buttons.forEach(button => { button.disabled = false; });
      }
    } }, h("i", { class: `dot bg-${TONES[category]}` }), category));
  return h("section", { class: "decide" },
    h("h3", {}, job.category === "Manual Review" ? "Choose a category" : "Change the category"),
    h("label", { for: "review-note" }, "Note (optional)"), note, h("div", { class: "button-row" }, buttons));
}

export function leadDetail(job, { onChange }) {
  const { lead, decision, hubspot, alert } = job, company = decision?.company;
  const retry = h("button", { type: "button", class: "button primary", onclick: async () => {
    retry.disabled = true;
    try { await api(`/v1/jobs/${job.job_id}/retry`, { method: "POST" }); toast("Retry queued"); } catch { toast("The retry was not queued. Refresh and try again."); }
    await onChange(false);
  } }, "Retry lead");
  return h("article", { class: "lead" },
    h("header", { class: "lead-head" },
      h("h2", { tabindex: -1 }, lead.name),
      h("p", { class: "muted" }, lead.company),
      h("p", {}, h("a", { href: `mailto:${encodeURIComponent(lead.email)}` }, lead.email)),
      h("div", { class: "chips" }, categoryChip(job.category), statusChip(job.status))),
    job.error_code ? h("div", { class: "notice critical" }, h("p", {}, errorText(job.error_code)), retry) : null,
    alert && !alert.channel && !job.review ? h("div", { class: "notice critical" }, h("p", {}, `No alert was sent for this lead (${alert.failed.join(", ")}).`)) : null,
    job.review ? h("div", { class: "notice" }, h("p", {}, `You changed this from ${job.review.from} to ${job.review.category}, ${ago(job.review.at)}.`),
      job.review.note ? h("p", { class: "muted" }, job.review.note) : null) : null,
    h("section", {}, h("h3", {}, "Message"), h("blockquote", {}, highlighted(lead.message, decision?.signals))),
    job.status === "completed" ? reviewForm(job, onChange) : null,
    decision ? h("section", {}, h("h3", {}, "Why it was sorted this way"),
      h("p", { class: "reason" }, `${decision.category}: ${(REASONS[decision.reason_code] || decision.reason_code).toLowerCase()}.`)) : null,
    decision ? h("section", {}, h("h3", {}, "Company"), company ? facts([
      ["Name", company.name || "Unknown"], ["Industry", company.industry || "Unknown"],
      ["Employees", company.employees ? number(company.employees) : "Unknown"],
    ]) : h("p", { class: "muted" }, `${LOOKUPS[decision.lookup] || "No company details"}.`)) : null,
    h("section", {}, h("h3", {}, "History"), h("ol", { class: "timeline" }, job.history.map(event => {
      const [label, tone] = STATUS[event.state] || [event.state, "idle"];
      return h("li", { class: tone }, h("i", { "aria-hidden": "true" }),
        h("span", {}, h("b", {}, label), event.detail ? ` ${DETAILS[event.detail] || event.detail}` : "", event.actor === "owner" ? h("small", {}, " by you") : null),
        h("time", { datetime: event.recorded_at }, clock(event.recorded_at)));
    })), h("p", { class: "muted small" }, `Received ${dateTime(job.received_at)} UTC. Attempt ${job.attempt_count} of ${job.attempt_limit}. `,
      hubspot ? `HubSpot contact ${hubspot.contact_id}${hubspot.simulated ? " (simulated)" : ""}. ` : "Not in HubSpot. ",
      alert?.channel ? `Alert sent ${CHANNELS[alert.channel]}${alert.simulated ? " (simulated)" : ""}${alert.failed.length ? `, because email failed (${alert.failed.join(", ")})` : ""}. ` : null, `Lead ID ${job.job_id}`)));
}
