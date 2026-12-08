/** Browse imported artifact sources or resolve a pin to its original event or sidecar line. */

import { inventoryError, inventoryReady, refreshEvidenceInventory } from "./evidence.js";
import { citeButton } from "./findings.js";
import { showView, viewRevision } from "./navigation.js";
import { pinButton } from "./pins.js";
import { actionGroup, createCell, readApiJson } from "./ui.js";

const artifactEvidence = document.getElementById("artifact-evidence");
export const artifactSourceSearch = document.getElementById("artifact-source-search");
const artifactSource = document.getElementById("artifact-source");
const artifactSearch = document.getElementById("artifact-search");
const artifactStatus = document.getElementById("artifact-status");
const artifactProvenance = document.getElementById("artifact-provenance");
const artifactRows = document.getElementById("artifact-rows");
const artifactSourceEvents = document.getElementById("artifact-source-events");
const artifactPrevious = document.getElementById("artifact-prev");
const artifactNext = document.getElementById("artifact-next");
const artifactPageLabel = document.getElementById("artifact-page");
let artifactSourceRequest;
let artifactTimer;
let artifactRecordTimer;
let artifactEvidenceLoaded = false;
let moreArtifactSources = false;
let artifactPage = 1;
let artifactRequest;
let pinnedArtifact;
const pinnedArtifactActions = document.getElementById("pinned-artifact-actions");

function artifactEventButton(id, label) {
    const button = document.createElement("button");
    button.textContent = label;
    button.addEventListener("click", () => {
        showView("timeline", { evidenceId: artifactEvidence.value, eventId: id });
    });
    return button;
}

function renderArtifacts(result) {
    artifactPage = result.page;
    artifactStatus.textContent = (pinnedArtifact ? "Selected record" : `${result.total} matching records`) +
        (moreArtifactSources ? " · Showing the first 100 sources. Search by path to find more." : "");
    artifactPageLabel.textContent = `Page ${result.page} of ${result.pages}`;
    artifactPrevious.disabled = result.page <= 1;
    artifactNext.disabled = result.page >= result.pages;
    artifactRows.replaceChildren();

    for (const record of result.records) {
        const row = document.createElement("tr");
        createCell(row, record.name ?? "—");
        const fields = createCell(row, "");
        const pre = document.createElement("pre");
        pre.className = "event-json";
        pre.textContent = JSON.stringify(record.fields, null, 2);
        if (record.summary) {
            const summary = document.createElement("div");
            summary.textContent = record.summary;
            fields.appendChild(summary);
            const disclosure = document.createElement("details");
            disclosure.className = "secondary-tools";
            const label = document.createElement("summary");
            label.textContent = "Parsed fields";
            disclosure.append(label, pre);
            fields.append(disclosure);
        } else {
            fields.append(pre);
        }
        const reference = createCell(row, record.line ? `Line ${record.line}` : (record.timestamp ?? "—"));
        if (record.parser) {
            const parser = document.createElement("div");
            parser.textContent = record.parser;
            reference.appendChild(parser);
        }
        if (record.event_id) {
            reference.appendChild(actionGroup(
                artifactEventButton(record.event_id, `Event #${record.event_id}`),
                pinButton("artifact", record.event_id, 0, null, record.name),
                citeButton("event", record.event_id, record.name, artifactEvidence.value, "artifact"),
            ));
        } else if (record.line && result.sha256) {
            reference.appendChild(actionGroup(
                pinButton("artifact", artifactSource.value, record.line, result.sha256, record.name),
            ));
        }
        artifactRows.appendChild(row);
    }
}

export async function openArtifacts(evidenceId, artifact, revision) {
    pinnedArtifact = artifact;
    pinnedArtifactActions.hidden = !artifact;
    try {
        const items = await (inventoryReady || refreshEvidenceInventory());
        if (revision !== viewRevision) return;
        if (!items) throw new Error(inventoryError || "Could not load evidence.");
        const selected = artifactEvidence.value;
        artifactEvidence.replaceChildren(new Option("Unlinked events", ""));
        for (const item of items) {
            artifactEvidence.add(new Option(item.filename, item.id));
        }
        if (evidenceId || artifact) {
            artifactSourceSearch.value = "";
            artifactSearch.value = "";
        }
        if (artifact || evidenceId != null) {
            artifactEvidence.value = evidenceId || "";
        } else if (artifactEvidenceLoaded) {
            artifactEvidence.value = selected;
        } else {
            // Start with a source that has a job when the user opens Artifacts without a deep link.
            artifactEvidence.value = items.find(item => item.latest_job_id)?.id ?? items[0]?.id ?? "";
        }
        artifactEvidenceLoaded = true;
        await loadArtifactSources();
    } catch (error) {
        artifactStatus.textContent = error.message;
    }
}

async function loadArtifactSources() {
    cancelArtifactRequests();
    const request = new AbortController();
    artifactSourceRequest = request;
    const selected = artifactSource.value;
    artifactSource.replaceChildren();
    clearArtifactResults();
    artifactStatus.textContent = "Loading sources…";
    try {
        const params = new URLSearchParams({
            evidence_id: artifactEvidence.value,
            q: artifactSourceSearch.value,
        });
        const response = await fetch(`/api/artifacts?${params}`, { signal: request.signal });
        const result = await readApiJson(response);
        if (request.signal.aborted) return;
        if (!response.ok) throw new Error(result.error || "Could not load artifact sources.");
        moreArtifactSources = result.more;
        for (const source of result.sources) {
            artifactSource.add(new Option(
                `${source.path ?? "Source path unavailable"} (${source.count})`, source.id));
        }
        if (pinnedArtifact) {
            const id = String(pinnedArtifact.eventId);
            if (!result.sources.some(source => String(source.id) === id)) {
                artifactSource.add(new Option(`Selected source · #${id}`, id));
            }
            artifactSource.value = id;
        } else if (!result.sources.length) {
            artifactStatus.textContent = "No imported sources match this selection.";
            return;
        } else if (result.sources.some(source => String(source.id) === selected)) {
            artifactSource.value = selected;
        }
        await loadArtifacts();
    } catch (error) {
        if (!request.signal.aborted) artifactStatus.textContent = error.message;
    }
}

function clearArtifactResults() {
    artifactRows.replaceChildren();
    artifactSourceEvents.replaceChildren();
    artifactProvenance.hidden = true;
    artifactPageLabel.textContent = "";
    artifactPrevious.disabled = true;
    artifactNext.disabled = true;
}

async function loadArtifacts(page = 1) {
    artifactRequest?.abort();
    if (!artifactSource.value) return;
    const request = new AbortController();
    artifactRequest = request;
    clearArtifactResults();
    artifactStatus.textContent = "Loading artifacts…";
    try {
        const params = new URLSearchParams({
            evidence_id: artifactEvidence.value,
            q: pinnedArtifact ? "" : artifactSearch.value,
            page,
        });
        if (pinnedArtifact) {
            params.set("exact", "1");
            if (pinnedArtifact.line) {
                params.set("line", pinnedArtifact.line);
                params.set("sha256", pinnedArtifact.sha256);
            }
        }
        const response = await fetch(`/api/artifacts/${artifactSource.value}?${params}`, {
            signal: request.signal,
        });
        const source = await readApiJson(response);
        if (request.signal.aborted) return;
        if (!response.ok) throw new Error(source.error || "Could not load artifact source.");
        artifactProvenance.textContent = [
            `Source: ${source.volume_path ?? "Path unavailable"}`,
            source.path && `Hash-matched extracted copy: ${source.path}`,
            source.sha256 && `SHA-256: ${source.sha256}`,
            `Parser: ${source.parser}${source.parser_version ? " " + source.parser_version : ""}`,
        ].filter(Boolean).join("\n");
        artifactProvenance.hidden = false;
        for (const eventId of source.source_event_ids) {
            artifactSourceEvents.appendChild(actionGroup(
                artifactEventButton(eventId, `Source event #${eventId}`),
                citeButton("event", eventId, source.volume_path, artifactEvidence.value),
            ));
        }
        renderArtifacts(source);
    } catch (error) {
        if (!request.signal.aborted) artifactStatus.textContent = error.message;
    }
}

function clearPinnedArtifact() {
    pinnedArtifact = null;
    pinnedArtifactActions.hidden = true;
}

document.getElementById("show-full-artifact-source").addEventListener("click", () => {
    clearPinnedArtifact();
    loadArtifacts();
});
document.getElementById("clear-artifact-filters").addEventListener("click", () => {
    clearTimeout(artifactTimer);
    clearPinnedArtifact();
    artifactSourceSearch.value = "";
    artifactSearch.value = "";
    loadArtifactSources();
});
artifactEvidence.addEventListener("change", () => {
    clearPinnedArtifact();
    loadArtifactSources();
});
artifactSourceSearch.addEventListener("input", () => {
    clearTimeout(artifactTimer);
    clearPinnedArtifact();
    artifactSourceRequest?.abort();
    artifactRequest?.abort();
    artifactTimer = setTimeout(loadArtifactSources, 250);
});
artifactSource.addEventListener("change", () => {
    clearPinnedArtifact();
    loadArtifacts();
});
artifactSearch.addEventListener("input", () => {
    clearTimeout(artifactRecordTimer);
    artifactRequest?.abort();
    clearPinnedArtifact();
    artifactRecordTimer = setTimeout(loadArtifacts, 250);
});
artifactPrevious.addEventListener("click", () => loadArtifacts(artifactPage - 1));
artifactNext.addEventListener("click", () => loadArtifacts(artifactPage + 1));

export function invalidateArtifactEvidence(evidenceId) {
    if (artifactEvidence.value === evidenceId) artifactEvidenceLoaded = false;
}

export function cancelArtifactRequests() {
    clearTimeout(artifactTimer);
    clearTimeout(artifactRecordTimer);
    artifactSourceRequest?.abort();
    artifactRequest?.abort();
}
