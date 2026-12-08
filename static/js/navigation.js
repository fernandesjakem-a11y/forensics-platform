/** Translate URL fragments into workspace views and restore links when browser history changes. */

import { artifactSourceSearch, cancelArtifactRequests, openArtifacts } from "./artifacts.js";
import { loadWorkspace, stopWorkspacePolling } from "./dashboard.js";
import { evidenceSearch } from "./evidence.js";
import { findingSearch, loadFindings } from "./findings.js";
import { loadPins, pinSearch } from "./pins.js";
import { openRegistration } from "./registration.js";
import {
    applyTimelineParams,
    cancelTimelineRequests,
    loadTimeline,
    showEventDetails,
    timelinePage,
    timelineParams,
    timelineSearch,
} from "./timeline.js";
import {
    cancelFileRequests,
    imageFileSearch,
    imageFilesPanel,
    openEvidenceLocation,
} from "./viewer.js";

const names = {
    dashboard: "Dashboard",
    evidence: "Evidence",
    timeline: "Timeline",
    artifacts: "Artifacts",
    pins: "Pins",
    analysis: "Findings",
    reports: "Reports",
};
export let currentView;

// Deep links can await evidence or artifact data. A newer navigation invalidates that work.
export let viewRevision = 0;

export function writeLocation(view, params, replace = false, state = null) {
    const hash = `#${view}${params.size ? "?" + params : ""}`;
    if (location.hash !== hash) {
        if (replace) history.replaceState(state, "", hash);
        else history.pushState(state, "", hash);
    }
}

export function showView(view, { evidenceId, fileId, fileLabel, eventId, artifact, timeline, writeHistory = true } = {}) {
    if (!Object.hasOwn(names, view)) return;
    const changed = currentView && currentView !== view;
    const revision = ++viewRevision;
    currentView = view;
    document.querySelectorAll(".view").forEach(section =>
        section.classList.toggle("active", section.id === view));
    document.querySelectorAll(".nav-item").forEach(button => {
        const active = button.dataset.view === view;
        button.classList.toggle("active", active);
        if (active) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
    });
    document.getElementById("current-view").textContent = names[view];
    document.title = `${names[view]} · Forensics Platform`;
    if (changed) {
        window.scrollTo(0, 0);
        document.getElementById("workspace-content").focus({ preventScroll: true });
    }
    let page = 1;
    let params = new URLSearchParams();
    if (view === "timeline") {
        if (timeline || evidenceId || eventId) {
            applyTimelineParams(timeline || new URLSearchParams(evidenceId ? { evidence: evidenceId } : {}));
            const requestedPage = Number(timeline?.get("page"));
            if (Number.isSafeInteger(requestedPage) && requestedPage > 0) page = requestedPage;
        } else {
            page = timelinePage;
        }
        params = timelineParams(page, eventId);
    } else {
        if (evidenceId) params.set("evidence", evidenceId);
        if (fileId) params.set("file", fileId);
        if (artifact) {
            params.set("source", artifact.eventId);
            if (artifact.line) {
                params.set("line", artifact.line);
                params.set("sha256", artifact.sha256);
            }
        }
    }
    if (writeHistory) writeLocation(view, params, false, fileLabel ? { fileLabel } : null);

    if (view === "dashboard") loadWorkspace();
    else {
        stopWorkspacePolling();
    }
    if (view === "evidence") openEvidenceLocation(evidenceId, fileId, fileLabel, revision);
    else {
        cancelFileRequests();
    }
    if (view === "timeline") {
        loadTimeline(page, false, eventId);
        if (eventId) showEventDetails(eventId, false);
    } else {
        cancelTimelineRequests();
    }
    cancelArtifactRequests();
    if (view === "artifacts") openArtifacts(evidenceId, artifact, revision);
    if (view === "pins") loadPins();
    if (view === "analysis") loadFindings(false);
    if (view === "reports") loadFindings(true);
}

export function restoreView() {
    const [view, query] = location.hash.slice(1).split("?", 2);
    const params = new URLSearchParams(query);
    const event = params.get("event");
    const file = params.get("file");
    const source = params.get("source");
    showView(Object.hasOwn(names, view) ? view : "dashboard", {
        evidenceId: params.get("evidence"),
        fileId: file && /^\d+$/.test(file) ? file : null,
        fileLabel: history.state?.fileLabel,
        timeline: view === "timeline" ? params : null,
        eventId: event && /^\d+$/.test(event) ? event : null,
        artifact: source && /^\d+$/.test(source) ? {
            eventId: source, line: Number(params.get("line") || 0), sha256: params.get("sha256"),
        } : null,
        writeHistory: false,
    });
}

for (const button of document.querySelectorAll("[data-view]")) {
    button.addEventListener("click", () => showView(button.dataset.view));
}
for (const button of document.querySelectorAll("[data-go]")) {
    button.addEventListener("click", () => {
        const view = button.dataset.go;
        const options = view === "timeline" ? { timeline: new URLSearchParams() } : {};
        showView(view, options);
        if (button.hasAttribute("data-open-registration")) openRegistration();
    });
}

document.getElementById("print-report").addEventListener("click", () => window.print());
document.querySelector(".skip-link").addEventListener("click", event => {
    event.preventDefault();
    document.getElementById("workspace-content").focus();
});
document.addEventListener("keydown", event => {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey ||
        event.target.closest("input, textarea, select, [contenteditable]")) return;
    const search = {
        evidence: imageFilesPanel.hidden ? evidenceSearch : imageFileSearch,
        timeline: timelineSearch, artifacts: artifactSourceSearch, pins: pinSearch, analysis: findingSearch,
    }[currentView];
    if (search) {
        event.preventDefault();
        search.focus();
    }
});
