/** Search a snapshot of the timeline, inspect raw events, and compare selected records. */

import { evidenceNames } from "./evidence.js";
import { citeButton, selectedCitations } from "./findings.js";
import { currentView, showView, writeLocation } from "./navigation.js";
import { pinButton } from "./pins.js";
import {
    actionGroup,
    aiProvider,
    createCell,
    readApiJson,
    requestJson,
    showNotice,
} from "./ui.js";

const timelineBody = document.getElementById("timeline-table-body");
export const timelineSearch = document.getElementById("timeline-search");
const timelineFilter = document.getElementById("timeline-filter");
export const timelineEvidence = document.getElementById("timeline-evidence");
const timelineFrom = document.getElementById("timeline-from");
const timelineThrough = document.getElementById("timeline-through");
const timelineStatus = document.getElementById("timeline-status");
const previousPage = document.getElementById("timeline-previous");
const nextPage = document.getElementById("timeline-next");
const detailPanel = document.getElementById("event-details-panel");
const details = document.getElementById("event-details");

const timelineOrder = document.getElementById("timeline-order");
const activityChart = document.getElementById("timeline-activity-chart");
const activityStatus = document.getElementById("timeline-activity-status");
const activityStart = document.getElementById("timeline-activity-start");
const activityEnd = document.getElementById("timeline-activity-end");
const clearTimelineDates = document.getElementById("clear-timeline-dates");
const eventFields = document.getElementById("event-details-fields");
const eventFieldsTab = document.getElementById("event-details-fields-tab");
const eventRawTab = document.getElementById("event-details-raw-tab");
const eventInspectorStatus = document.getElementById("event-inspector-status");
const copyEventLink = document.getElementById("copy-event-link");
let eventPermalink;
let selectedEventId;

export let timelinePage = 1;
let snapshot;
let timelineRequest;
let detailRequest;
let searchTimer;

function selectEventFields(showFields) {
    eventFields.hidden = !showFields;
    details.hidden = showFields;
    eventFieldsTab.setAttribute("aria-pressed", String(showFields));
    eventRawTab.setAttribute("aria-pressed", String(!showFields));
}

function closeDetails() {
    selectedEventId = undefined;
    detailRequest?.abort();
    detailPanel.hidden = true;
    copyEventLink.disabled = true;
    eventPermalink = undefined;
    timelineBody.querySelector(".is-selected")?.classList.remove("is-selected");
}

export async function showEventDetails(id, writeHistory = true) {
    closeDetails();
    selectedEventId = String(id);
    if (writeHistory) writeLocation("timeline", timelineParams(timelinePage, id));
    const request = new AbortController();
    detailRequest = request;
    detailPanel.hidden = false;
    eventFields.replaceChildren();
    details.textContent = "";
    eventInspectorStatus.textContent = "Loading event details…";
    selectEventFields(true);
    timelineBody.querySelector(`[data-event-id="${id}"]`)?.classList.add("is-selected");
    const params = new URLSearchParams({ event: id });
    if (timelineEvidence.value) params.set("evidence", timelineEvidence.value);
    const permalink = new URL(location.href);
    permalink.hash = `timeline?${params}`;
    if (window.matchMedia("(max-width: 1050px)").matches) {
        detailPanel.scrollIntoView({ block: "nearest" });
    }
    try {
        const response = await fetch(`/api/events/${id}`, { signal: request.signal });
        const event = await readApiJson(response);
        if (request.signal.aborted) return;
        if (!response.ok) throw new Error(event.error || "Could not retrieve event metadata.");
        details.textContent = JSON.stringify(event, null, 2);
        for (const [key, value] of Object.entries(event)) {
            const label = document.createElement("dt");
            label.textContent = key;
            const field = document.createElement("dd");
            field.textContent = typeof value === "string" ? value : JSON.stringify(value);
            eventFields.append(label, field);
        }
        eventPermalink = permalink.href;
        copyEventLink.disabled = false;
        eventInspectorStatus.textContent = `Event #${id}`;
    } catch (error) {
        if (!request.signal.aborted) eventInspectorStatus.textContent = error.message;
    }
}

copyEventLink.addEventListener("click", async () => {
    const link = eventPermalink;
    if (!link) return;
    try {
        await navigator.clipboard.writeText(link);
        showNotice("Event link copied.");
    } catch {
        window.prompt("Copy this event link:", link);
    }
});

eventFieldsTab.addEventListener("click", () => selectEventFields(true));
eventRawTab.addEventListener("click", () => selectEventFields(false));

function refreshOptions(select, label, options) {
    const selected = select.value;
    select.replaceChildren(new Option(label, ""));
    for (const option of options) {
        select.add(new Option(option.label, option.value));
    }
    if (options.some(option => option.value === selected)) {
        select.value = selected;
    }
}

function renderTimelineActivity(buckets) {
    activityChart.replaceChildren();
    activityStart.textContent = buckets[0]?.from ?? "";
    activityEnd.textContent = buckets.at(-1)?.through ?? "";
    activityStatus.textContent = buckets.length
        ? "Select a bar to filter by its UTC date range."
        : "No dated events match these filters.";
    const max = Math.max(1, ...buckets.map(bucket => bucket.count));
    for (const bucket of buckets) {
        const bar = document.createElement("button");
        bar.type = "button";
        const range = bucket.from === bucket.through ? bucket.from : `${bucket.from} through ${bucket.through}`;
        bar.title = `${range} · ${bucket.count.toLocaleString()} events`;
        bar.setAttribute("aria-label", bar.title);
        bar.style.setProperty("--bar-height", `${100 * bucket.count / max}%`);
        bar.disabled = bucket.count === 0;
        bar.addEventListener("click", () => {
            timelineFrom.value = bucket.from;
            timelineThrough.value = bucket.through;
            loadTimeline();
        });
        activityChart.appendChild(bar);
    }
}

function renderTimeline(result) {
    timelineBody.replaceChildren();
    const { events, matching, page, pages, limit, total } = result;
    threadPageEvents = events.slice(0, 12).map(event => ({
        id: event.id, evidenceId: event.evidence_id, label: event.description,
    }));
    syncThreadSelection();
    document.getElementById("stat-events").textContent = total.toLocaleString();
    document.getElementById("stat-visible-events").textContent = matching.toLocaleString();
    clearTimelineDates.hidden = !timelineFrom.value && !timelineThrough.value;
    if (result.activity) renderTimelineActivity(result.activity);
    document.getElementById("timeline-page").textContent = `Page ${page} of ${pages}`;
    previousPage.disabled = page <= 1;
    nextPage.disabled = page >= pages;

    if (events.length === 0) {
        timelineStatus.textContent = "No matching events.";
        return;
    }

    const first = (page - 1) * limit + 1;
    timelineStatus.textContent = `Showing ${first}–${first + events.length - 1} of ${matching} matching events.`;
    for (const event of events) {
        const row = document.createElement("tr");
        row.dataset.eventId = event.id;
        row.classList.toggle("is-selected", String(event.id) === selectedEventId);
        createCell(row, event.timestamp_utc ?? "—");
        const eventCell = createCell(row, "");
        const message = document.createElement("div");
        message.className = "timeline-message";
        message.textContent = event.description || "Event without a message";
        const source = document.createElement("small");
        source.textContent = [event.event_type, event.parser, event.source_file].filter(Boolean).join(" · ");
        eventCell.append(message, source);

        const actionCell = document.createElement("td");
        const button = document.createElement("button");
        button.textContent = "Details";
        button.addEventListener("click", () => showEventDetails(event.id));
        actionCell.appendChild(actionGroup(
            button, pinButton("event", event.id, 0, null, event.description),
            citeButton("event", event.id, event.source_file || event.event_type, event.evidence_id),
        ));
        row.appendChild(actionCell);
        timelineBody.appendChild(row);
    }
    document.dispatchEvent(new Event("timeline-rendered"));
}

const timelineFilters = [
    ["q", timelineSearch], ["evidence", timelineEvidence], ["type", timelineFilter],
    ["from", timelineFrom], ["through", timelineThrough], ["order", timelineOrder],
];

export function timelineParams(page, eventId) {
    const params = new URLSearchParams();
    for (const [key, input] of timelineFilters) {
        if (input.value && !(key === "order" && input.value === "oldest")) params.set(key, input.value);
    }
    if (page > 1) params.set("page", page);
    if (eventId) params.set("event", eventId);
    return params;
}

export function applyTimelineParams(params) {
    for (const [key, input] of timelineFilters) {
        let value = params.get(key) || "";
        if (key === "order") value = value === "newest" ? "newest" : "oldest";
        if (value && input instanceof HTMLSelectElement &&
            !Array.from(input.options).some(option => option.value === value)) {
            input.add(new Option(evidenceNames.get(value) || value, value));
        }
        input.value = value;
    }
}

export async function loadTimeline(page = 1, useSnapshot = false, eventId) {
    if (currentView !== "timeline") return;
    writeLocation("timeline", timelineParams(page, eventId), true);
    clearTimeout(searchTimer);
    timelineRequest?.abort();
    const request = new AbortController();
    timelineRequest = request;
    threadPageEvents = [];
    syncThreadSelection();
    closeDetails();
    timelineBody.replaceChildren();
    previousPage.disabled = true;
    nextPage.disabled = true;
    timelineStatus.textContent = "Loading timeline events…";
    if (!useSnapshot) {
        activityChart.replaceChildren();
        activityStart.textContent = "";
        activityEnd.textContent = "";
        activityStatus.textContent = "Loading activity…";
    }
    const params = new URLSearchParams({
        page,
        order: timelineOrder.value,
        activity: useSnapshot ? "0" : "1",
        q: timelineSearch.value,
        type: timelineFilter.value,
        evidence_id: timelineEvidence.value,
        from: timelineFrom.value,
        through: timelineThrough.value,
    });
    // A direct event link opens the page containing that event and its neighbors.
    if (eventId && page === 1 && !useSnapshot) params.set("locate", eventId);
    // Reuse the upper event ID while paging, so a background import cannot shift these results.
    if (useSnapshot && snapshot !== undefined) {
        params.set("snapshot", snapshot);
    }

    try {
        const response = await fetch(`/api/timeline?${params}`, { signal: request.signal });
        const result = await readApiJson(response);
        if (request.signal.aborted) return;
        if (!response.ok) {
            throw new Error(result.error || "Could not load timeline events.");
        }
        timelinePage = result.page;
        snapshot = result.snapshot;
        refreshOptions(timelineFilter, "All event types",
            result.event_types.map(type => ({ value: type, label: type })));
        refreshOptions(timelineEvidence, "All evidence",
            result.evidence.map(evidence => ({ value: evidence.id, label: evidence.filename })));
        writeLocation("timeline", timelineParams(result.page, selectedEventId), true);
        renderTimeline(result);
    } catch (error) {
        if (!request.signal.aborted) {
            timelineBody.replaceChildren();
            activityStatus.textContent = "Activity unavailable.";
            document.getElementById("stat-visible-events").textContent = "—";
            document.getElementById("timeline-page").textContent = "";
            timelineStatus.textContent = error.message;
        }
    }
}

timelineSearch.addEventListener("input", () => {
    clearTimeout(searchTimer);
    timelineRequest?.abort();
    previousPage.disabled = true;
    nextPage.disabled = true;
    searchTimer = setTimeout(loadTimeline, 250);
});
for (const filter of [timelineFilter, timelineEvidence, timelineFrom, timelineThrough, timelineOrder]) {
    filter.addEventListener("change", () => loadTimeline());
}
previousPage.addEventListener("click", () => loadTimeline(timelinePage - 1, true));
nextPage.addEventListener("click", () => loadTimeline(timelinePage + 1, true));
document.getElementById("refresh-timeline").addEventListener("click", () => loadTimeline());
document.getElementById("close-event-details").addEventListener("click", () => {
    const row = timelineBody.querySelector(".is-selected");
    closeDetails();
    writeLocation("timeline", timelineParams(timelinePage), true);
    (row?.querySelector("button") || timelineSearch).focus();
});

clearTimelineDates.addEventListener("click", () => {
    timelineFrom.value = "";
    timelineThrough.value = "";
    loadTimeline();
});

const savedTimelineSelect = document.getElementById("timeline-saved-select");
const savedTimelineStatus = document.getElementById("timeline-saved-status");
const removeTimelineSearch = document.getElementById("remove-timeline-search");
const savedTimelineKey = "forensics.timeline.searches";
const timelineInputs = [timelineSearch, timelineEvidence, timelineFilter, timelineFrom, timelineThrough, timelineOrder];

function savedTimelineSearches() {
    try {
        const saved = JSON.parse(localStorage.getItem(savedTimelineKey) || "[]");
        return Array.isArray(saved) ? saved.filter(entry => typeof entry?.name === "string" &&
            Array.isArray(entry.values) && entry.values.every(value => typeof value === "string")) : [];
    } catch {
        return [];
    }
}

function updateSavedSearches(searches, selected = "") {
    localStorage.setItem(savedTimelineKey, JSON.stringify(searches));
    renderSavedSearches(selected);
}

function renderSavedSearches(selected = "") {
    savedTimelineSelect.replaceChildren(new Option("Choose a search", ""));
    for (const search of savedTimelineSearches()) {
        savedTimelineSelect.add(new Option(search.name, search.name));
    }
    savedTimelineSelect.value = selected;
    removeTimelineSearch.disabled = !savedTimelineSelect.value;
}

document.getElementById("save-timeline-search").addEventListener("click", () => {
    const name = window.prompt("Name this saved search:")?.trim();
    if (!name) return;
    const searches = savedTimelineSearches();
    if (name.length > 80 || searches.some(search => search.name === name)) {
        showNotice("Use a unique search name of up to 80 characters.", "warning");
        return;
    }
    try {
        updateSavedSearches([...searches, {
            name, values: timelineInputs.map(input => input.value),
        }], name);
        savedTimelineStatus.textContent = "";
        showNotice("Search saved in this browser.");
    } catch {
        showNotice("Could not save the search in this browser.", "error");
    }
});

savedTimelineSelect.addEventListener("change", () => {
    const search = savedTimelineSearches().find(entry => entry.name === savedTimelineSelect.value);
    removeTimelineSearch.disabled = !search;
    if (!search) return;
    for (const [index, input] of timelineInputs.entries()) {
        const value = search.values[index] || "";
        if (value && input instanceof HTMLSelectElement &&
            !Array.from(input.options).some(option => option.value === value)) {
            input.add(new Option(value, value));
        }
        input.value = value;
    }
    savedTimelineStatus.textContent = `Loaded ${search.name}.`;
    loadTimeline();
});

removeTimelineSearch.addEventListener("click", () => {
    const name = savedTimelineSelect.value;
    if (!name || !window.confirm(`Remove saved search “${name}”?`)) return;
    try {
        updateSavedSearches(savedTimelineSearches().filter(search => search.name !== name));
        savedTimelineStatus.textContent = "";
        showNotice("Saved search removed.");
    } catch {
        showNotice("Could not remove the saved search.", "error");
    }
});

renderSavedSearches();

let threadPageEvents = [];
const threadScope = document.getElementById("thread-scope");

const threadSources = document.getElementById("thread-sources");
const compareEvents = document.getElementById("compare-events");
const threadStatus = document.getElementById("thread-status");
const threadResults = document.getElementById("thread-results");
let threadSelection;
let threadRequest;

function threadEventLink(source) {
    const link = document.createElement("a");
    const params = new URLSearchParams({ event: source.id });
    if (source.evidenceId) params.set("evidence", source.evidenceId);
    link.href = `#timeline?${params}`;
    link.textContent = `Event #${source.id}`;
    link.title = source.label || link.textContent;
    link.addEventListener("click", event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey ||
            (timelineEvidence.value && timelineEvidence.value !== source.evidenceId)) return;
        event.preventDefault();
        showEventDetails(source.id);
        detailPanel.scrollIntoView({ block: "nearest" });
    });
    return link;
}

function threadEvents() {
    return threadScope.value === "page" ? threadPageEvents : selectedCitations.filter(source => source.kind === "event");
}
threadScope.addEventListener("change", syncThreadSelection);

export function syncThreadSelection() {
    const events = threadEvents();
    const selection = JSON.stringify(events.map(source => source.id));
    if (threadSelection === selection) return;
    threadSelection = selection;
    threadRequest?.abort();
    threadSources.replaceChildren(...events.map(threadEventLink));
    threadResults.replaceChildren();
    compareEvents.disabled = events.length < 2;
    threadStatus.textContent = events.length < 2 ? `${events.length} of 2 required events selected.` :
        `${events.length} events selected.`;
}

compareEvents.addEventListener("click", async () => {
    const events = threadEvents();
    const request = new AbortController();
    threadRequest = request;
    compareEvents.disabled = true;
    threadResults.replaceChildren();
    threadStatus.textContent = aiProvider === "openai" ? "Comparing selected events with OpenAI…" : "Comparing selected events with local Ollama…";
    try {
        const result = await requestJson("/api/timeline/ai-threads", {
            method: "POST", signal: request.signal, headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ provider: aiProvider, citations: events.map(({ id }) => ({ kind: "event", id })) }),
        });
        if (request.signal.aborted) return;
        threadStatus.textContent = result.threads.length ? `Suggested leads from ${result.model}. Review the supporting events.` :
            "The model found no supported connection in these records.";
        for (const [index, thread] of result.threads.entries()) {
            const article = document.createElement("article");
            const title = document.createElement("h3");
            title.textContent = `Possible connection ${index + 1}`;
            article.append(title);
            for (const [key, label] of [["observation", "Observed"], ["hypothesis", "Possible explanation"], ["next_check", "Next check"]]) {
                const heading = document.createElement("strong");
                heading.textContent = label;
                const paragraph = document.createElement("p");
                paragraph.textContent = thread[key];
                article.append(heading, paragraph);
            }
            article.append(actionGroup(...thread.event_ids.map(id => threadEventLink(events.find(source => source.id === id)))));
            threadResults.append(article);
        }
    } catch (error) {
        if (!request.signal.aborted) threadStatus.textContent = error.message;
    } finally {
        if (!request.signal.aborted) compareEvents.disabled = false;
    }
});

document.getElementById("clear-timeline-filters").addEventListener("click", () => {
    showView("timeline", { timeline: new URLSearchParams() });
});

export function cancelTimelineRequests() {
    clearTimeout(searchTimer);
    timelineRequest?.abort();
    detailRequest?.abort();
}
