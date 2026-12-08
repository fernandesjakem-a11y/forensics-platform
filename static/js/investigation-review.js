/** Keep the assistant and visible timeline markers in sync with the server's review. */

import { showView } from "./navigation.js";
import { requestJson } from "./ui.js";

const panel = document.getElementById("investigation-review");
const summary = panel.querySelector("summary");
const activity = document.getElementById("review-activity");
const count = document.getElementById("review-count");
const model = document.getElementById("review-model");
const highlight = document.getElementById("review-highlight");
const list = document.getElementById("review-leads");
const all = document.getElementById("review-all");
const paging = document.getElementById("review-paging");
const previous = document.getElementById("review-prev");
const next = document.getElementById("review-next");
let page = 1;
let anchor;
let request;
let timer;
let lastContents;

function textElement(tag, text, className) {
    const element = document.createElement(tag);
    element.textContent = text;
    if (className) element.className = className;
    return element;
}

function eventLink(event) {
    const link = document.createElement("a");
    const params = new URLSearchParams({ event: event.id });
    if (event.evidence_id) params.set("evidence", event.evidence_id);
    link.href = `#timeline?${params}`;
    link.textContent = `Event #${event.id}`;
    link.addEventListener("click", click => {
        if (click.ctrlKey || click.metaKey || click.shiftKey || click.altKey) return;
        click.preventDefault();
        panel.open = false;
        showView("timeline", { evidenceId: event.evidence_id, eventId: event.id });
        const inspector = document.getElementById("event-inspector-title");
        inspector.tabIndex = -1;
        inspector.focus();
    });
    return link;
}

function leadCard(lead) {
    const card = document.createElement("article");
    card.className = "review-lead";
    card.dataset.priority = lead.priority;
    card.append(textElement("small", `${lead.priority === "critical" ? "Critical moment" : "Review point"} · ${lead.origin}`),
        textElement("h3", lead.title), textElement("p", lead.observation));
    if (lead.hypothesis) card.append(textElement("p", `Possible explanation · ${lead.hypothesis}`));
    const check = document.createElement("p");
    check.append(textElement("strong", "Next check "), document.createTextNode(lead.next_check));
    card.append(check);
    const crumbs = document.createElement("ol");
    crumbs.className = "review-crumbs";
    crumbs.setAttribute("aria-label", "Source events in chronological order");
    for (const event of lead.events) {
        const item = document.createElement("li");
        const role = event.id === lead.anchor_id ? "Marked event" :
            lead.origin === "Local rule" ? "Nearby in time" : "Cited event";
        item.append(eventLink(event), textElement("span", [role, event.timestamp_utc, event.filename]
            .filter(Boolean).join(" · ")), textElement("small", event.description || event.event_type || ""));
        crumbs.append(item);
    }
    card.append(textElement("strong", "Event trail"), crumbs);
    return card;
}

function renderMarkers(rows, markers) {
    const byId = new Map(markers.map(marker => [String(marker.anchor_id), marker]));
    for (const row of rows) {
        const marker = byId.get(row.dataset.eventId);
        let button = row.querySelector(".review-marker");
        if (!marker) {
            button?.remove();
            continue;
        }
        if (!button) {
            button = document.createElement("button");
            button.type = "button";
            button.className = "review-marker";
            button.addEventListener("click", () => {
                anchor = row.dataset.eventId;
                panel.open = true;
                summary.focus();
                panel.scrollIntoView({ block: "start" });
                refresh();
            });
            row.querySelector(".timeline-message").after(button);
        }
        button.dataset.priority = marker.priority;
        button.textContent = marker.priority === "critical" ? "Critical moment" : "Review point";
        button.setAttribute("aria-label", `Open lead for event #${row.dataset.eventId}: ${marker.title}`);
        button.title = marker.title;
    }
}

async function refresh() {
    clearTimeout(timer);
    request?.abort();
    if (document.hidden) return;
    const active = new AbortController();
    request = active;
    const rows = document.querySelectorAll("#timeline.view.active tr[data-event-id]");
    const params = new URLSearchParams({ page });
    if (anchor) params.set("anchor", anchor);
    for (const row of rows) params.append("event", row.dataset.eventId);
    try {
        const result = await requestJson(`/api/investigation-review?${params}`, { signal: active.signal });
        if (active.signal.aborted) return;
        const reviewing = result.model_phase === "reviewing";
        const modelActivity = {
            reviewing: "AI reviewing events",
            disabled: "Local rules active",
            retrying: "AI retrying · local rules active",
        };
        activity.textContent = !result.has_events ? "Waiting for timeline events" :
            result.rules_pending ? "Scanning timeline" : modelActivity[result.model_phase] || "Monitoring timeline";
        panel.dataset.active = String(reviewing || result.rules_pending);
        const leadCount = `${result.total.toLocaleString()} ${result.total === 1 ? "lead" : "leads"}`;
        if (count.textContent !== leadCount) count.textContent = leadCount;
        const first = result.leads[0];
        highlight.hidden = !first;
        if (first) {
            const label = first.priority === "critical" ? "Critical moment" : "Review point";
            highlight.textContent = `${label} · ${first.title}`;
        }
        const coverage = result.model_cursor
            ? ` Sampled imports through event #${result.model_cursor}.${result.model_pending ? " More events are queued." : ""}`
            : "";
        model.textContent = (result.model_status || "Starting model review…") + coverage +
            (result.skipped_batches ? ` · ${result.skipped_batches} model batches returned invalid suggestions.` : "");
        renderMarkers(rows, result.markers);
        const contents = JSON.stringify([anchor, result.leads]);
        if (contents !== lastContents) {
            list.replaceChildren(...result.leads.map(leadCard));
            if (!result.leads.length) {
                list.append(textElement("p", anchor ? "The source for this lead is no longer available." :
                    "Leads will appear here when a reviewer identifies a moment to investigate.", "muted"));
            }
            lastContents = contents;
        }
        page = result.page;
        all.hidden = !anchor;
        paging.hidden = Boolean(anchor) || result.pages <= 1;
        previous.disabled = page <= 1;
        next.disabled = page >= result.pages;
        document.getElementById("review-page").textContent = `Page ${page} of ${result.pages}`;
    } catch (error) {
        if (!active.signal.aborted) {
            activity.textContent = "Review status unavailable";
            model.textContent = error.message;
        }
    } finally {
        if (!active.signal.aborted) timer = setTimeout(refresh, 7000);
    }
}

export function startInvestigationReview() {
    all.addEventListener("click", () => { anchor = undefined; page = 1; refresh(); });
    previous.addEventListener("click", () => { page--; refresh(); });
    next.addEventListener("click", () => { page++; refresh(); });
    document.addEventListener("timeline-rendered", refresh);
    document.addEventListener("visibilitychange", refresh);
    refresh();
}
