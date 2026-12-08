/** Render registered sources and track verification, deletion, and per-source Plaso jobs. */

import { invalidateArtifactEvidence } from "./artifacts.js";
import {
    citeButton,
    removeEvidenceCitations,
    renderFindingCitations,
    selectedCitations,
} from "./findings.js";
import { currentView, showView } from "./navigation.js";
import { loadPins } from "./pins.js";
import { loadTimeline, timelineEvidence } from "./timeline.js";
import {
    actionGroup,
    createCell,
    deletionButton,
    formatSize,
    readApiJson,
    requestJson,
    showNotice,
} from "./ui.js";
import { activeSourceId, previewEvidenceId, sourceTreeItems } from "./viewer.js";

const evidenceTable = document.getElementById("evidence-table-body");
const refreshButton = document.getElementById("refresh-evidence");
export const evidenceSearch = document.getElementById("evidence-search");
const evidenceInventoryStatus = document.getElementById("evidence-inventory-status");
export let inventoryError;
let inventoryRequest;
export let inventoryReady;
export const evidenceNames = new Map();

export function filterEvidenceRows() {
    const query = evidenceSearch.value.trim().toLowerCase();
    const rows = evidenceTable.querySelectorAll("tr[data-search]");
    let count = 0;
    for (const row of rows) {
        row.hidden = !row.dataset.search.includes(query);
        if (!row.hidden) count += 1;
    }
    evidenceInventoryStatus.textContent = inventoryError ||
        (query ? `${count} of ${rows.length} evidence items` : "");
}

evidenceSearch.addEventListener("input", filterEvidenceRows);

function renderDataSources(records) {
    sourceTreeItems.replaceChildren();
    for (const [label, items] of [
        ["Disk images", records.filter(item => item.image_parts)],
        ["Files", records.filter(item => !item.image_parts)],
    ]) {
        if (!items.length) continue;
        const group = document.createElement("details");
        group.open = true;
        const summary = document.createElement("summary");
        summary.textContent = label;
        group.appendChild(summary);
        for (const evidence of items) {
            const button = document.createElement("button");
            button.textContent = evidence.filename;
            button.dataset.evidenceId = evidence.id;
            button.setAttribute("aria-pressed", String(activeSourceId === evidence.id));
            button.addEventListener("click", () => showView("evidence", { evidenceId: evidence.id }));
            group.appendChild(button);
        }
        sourceTreeItems.appendChild(group);
    }
}

function evidenceDeleteButton(evidence) {
    return deletionButton(
        "Delete evidence",
        `Remove “${evidence.filename}” from the workspace? Its timeline events, artifact entries, integrity checks, and job history will be removed. Evidence files and Plaso outputs will stay on disk. This cannot be undone in the app.`,
        async () => {
            evidenceInventoryStatus.textContent = `Deleting ${evidence.filename}…`;
            const result = await requestJson(`/api/evidence/${encodeURIComponent(evidence.id)}`, {
                method: "DELETE",
            });
            if (activeSourceId === evidence.id || previewEvidenceId === evidence.id) {
                showView("evidence");
            }
            removeEvidenceCitations(evidence.id);
            if (timelineEvidence.value === evidence.id) timelineEvidence.value = "";
            invalidateArtifactEvidence(evidence.id);
            await refreshEvidenceInventory();
            await loadPins();
            showNotice("Evidence removed from the workspace.");
            if (currentView === "evidence") {
                evidenceInventoryStatus.textContent =
                    `Deleted ${evidence.filename} and ${result.events_removed.toLocaleString()} timeline events.`;
            }
        },
        message => { evidenceInventoryStatus.textContent = message; },
    );
}

export function refreshEvidenceInventory() {
    inventoryRequest?.abort();
    inventoryRequest = new AbortController();
    inventoryReady = loadEvidenceInventory(inventoryRequest);
    return inventoryReady;
}

async function loadEvidenceInventory(request) {
    let records;
    refreshButton.disabled = true;
    try {
        const response = await fetch("/api/evidence", { signal: request.signal });
        records = await readApiJson(response);
        if (request.signal.aborted) return;
        if (!response.ok) throw new Error(records.error || "Could not load evidence.");
        inventoryError = null;
    } catch (error) {
        if (request.signal.aborted) return;
        inventoryReady = null;
        inventoryError = `Could not load evidence. ${error.message}`;
        const status = document.getElementById("recent-source-status");
        status.hidden = false;
        status.textContent = inventoryError;
        filterEvidenceRows();
        return;
    } finally {
        if (!request.signal.aborted) refreshButton.disabled = false;
    }
    evidenceNames.clear();
    for (const record of records) evidenceNames.set(record.id, record.filename);
    if (selectedCitations.length) renderFindingCitations();
    document.getElementById("stat-files").textContent = records.length;
    evidenceTable.replaceChildren();
    renderDataSources(records);
    const recent = document.getElementById("recent-sources");
    const status = document.getElementById("recent-source-status");
    recent.replaceChildren();
    status.hidden = records.length > 0;
    status.textContent = records.length ? "" : "Use Add evidence to register your first source.";
    for (const evidence of records.slice(0, 5)) {
        const item = document.createElement("li");
        const open = document.createElement("button");
        open.type = "button";
        const title = document.createElement("strong");
        title.textContent = evidence.filename;
        const info = document.createElement("small");
        info.textContent = [evidence.image_parts ? "Disk image" : "File", formatSize(evidence.size_bytes)].join(" · ");
        const action = document.createElement("span");
        action.textContent = evidence.image_parts ? "Browse files →" : "View contents →";
        open.append(title, info, action);
        open.addEventListener("click", () => showView("evidence", { evidenceId: evidence.id }));
        item.append(open);
        recent.append(item);
    }

    if (records.length === 0) {
        const row = document.createElement("tr");
        const cell = createCell(row, "No evidence registered.");
        cell.colSpan = 5;
        evidenceTable.appendChild(row);
        filterEvidenceRows();
        return records;
    }

    for (const evidence of records) appendEvidenceRow(evidence);
    filterEvidenceRows();
    return records;
}

function appendEvidenceRow(evidence) {
    const row = document.createElement("tr");
    row.dataset.search = `${evidence.filename} ${evidence.sha256}`.toLowerCase();

    const filenameCell = createCell(row, evidence.image_parts > 1
        ? `${evidence.filename} (${evidence.image_parts} parts)`
        : evidence.filename);
    const hashDetails = document.createElement("details");
    hashDetails.className = "evidence-hash";
    const hashLabel = document.createElement("summary");
    hashLabel.textContent = "SHA-256";
    const hash = document.createElement("code");
    hash.textContent = evidence.sha256;
    hashDetails.append(hashLabel, hash);
    filenameCell.appendChild(hashDetails);

    createCell(row, formatSize(evidence.size_bytes));
    createCell(row, new Date(evidence.registered_at).toLocaleString());

    const integrityLabels = {verified: "Verified", modified: "Modified", missing: "Missing"};
    const statusCell = createCell(row, integrityLabels[evidence.integrity_status] ?? "Not checked");
    const actionCell = document.createElement("td");

    const openButton = document.createElement("button");
    openButton.textContent = evidence.image_parts ? "Browse files" : "View contents";
    openButton.addEventListener("click", () => showView("evidence", { evidenceId: evidence.id }));
    actionCell.appendChild(actionGroup(
        openButton, verificationButton(evidence.id, statusCell), citeButton("evidence", evidence.id, evidence.filename),
    ));
    const management = document.createElement("details");
    management.className = "secondary-tools";
    const label = document.createElement("summary");
    label.textContent = "Manage evidence";
    const tools = actionGroup(evidenceDeleteButton(evidence));
    management.append(label, tools);
    actionCell.appendChild(management);

    row.appendChild(actionCell);
    evidenceTable.appendChild(row);
    if (evidence.processable) addProcessingControls(evidence, row, tools, actionCell);
}

function verificationButton(evidenceId, statusCell) {
    const verifyButton = document.createElement("button");
    verifyButton.textContent = "Verify Integrity";

    verifyButton.addEventListener("click", async () => {
        verifyButton.disabled = true;
        statusCell.textContent = "Checking...";

        try {
            const response = await fetch(
                `/api/evidence/${encodeURIComponent(evidenceId)}/verify`,
                { method: "POST" }
            );

            const result = await readApiJson(response);

            if (result.status === "missing") {
                statusCell.textContent = result.error || "Missing";
                showNotice("The evidence file is missing.", "warning");
            } else if (!response.ok) {
                throw new Error(result.error || "Verification failed.");
            } else {
                statusCell.textContent = result.verified
                    ? "Verified"
                    : result.error || "Modified";
                showNotice(result.verified ? "Evidence integrity verified." : "Evidence has changed.",
                    result.verified ? "success" : "warning");
            }

        } catch (error) {
            statusCell.textContent = "Error";
            showNotice(error.message, "error");
        } finally {
            verifyButton.disabled = false;
        }
    });
    return verifyButton;
}

function addProcessingControls(evidence, row, tools, actionCell) {
    const processButton = document.createElement("button");
    processButton.textContent = "Process with Plaso";

    const processingStatus = document.createElement("div");
    processingStatus.className = "processing-status";

    async function watchJob(jobId) {
        processButton.disabled = true;
        processingStatus.classList.remove("processing-success", "processing-error");
        try {
            // Rebuilding the inventory detaches its old rows and ends their polling loops.
            while (row.isConnected) {
                let response;
                try {
                    response = await fetch(`/api/plaso-jobs/${encodeURIComponent(jobId)}`, {
                        cache: "no-store",
                        signal: AbortSignal.timeout(10000),
                    });
                } catch (error) {
                    if (!(error instanceof TypeError) && error.name !== "TimeoutError") {
                        throw error;
                    }
                }
                if (!response || response.status >= 500) {
                    processingStatus.textContent =
                        `Can't reach job status. Retrying… Job ID: ${jobId}`;
                    await new Promise(resolve => setTimeout(resolve, 3000));
                    continue;
                }
                const job = await readApiJson(response);
                if (!response.ok) {
                    throw new Error(job.error || "Could not retrieve Plaso job.");
                }
                if (job.status === "failed") {
                    throw new Error(`Failed: ${job.error || "Plaso processing failed."} Job ID: ${jobId}`);
                }
                if (job.status === "completed") {
                    processingStatus.textContent = completedJobText(job.events_inserted);
                    processingStatus.classList.add("processing-success");
                    if (currentView === "timeline") await loadTimeline();
                    return;
                }
                processingStatus.textContent = job.status === "queued"
                    ? "Queued for Plaso worker…"
                    : "Processing with Plaso…";
                await new Promise(resolve => setTimeout(resolve, 1500));
            }
        } catch (error) {
            processingStatus.textContent = error.message;
            processingStatus.classList.add("processing-error");
        } finally {
            processButton.disabled = false;
        }
    }

    processButton.addEventListener("click", async () => {
        processButton.disabled = true;
        processingStatus.textContent = "Submitting Plaso job…";
        try {
            const response = await fetch(
                `/api/evidence/${encodeURIComponent(evidence.id)}/process`,
                { method: "POST" }
            );
            const result = await readApiJson(response);
            if (!response.ok) {
                throw new Error(result.error || "Could not submit Plaso job.");
            }
            await watchJob(result.job_id);
        } catch (error) {
            processingStatus.textContent = `Could not update processing status: ${error.message}`;
            processingStatus.classList.add("processing-error");
        } finally {
            processButton.disabled = false;
        }
    });

    tools.prepend(processButton);
    actionCell.appendChild(processingStatus);
    if (["queued", "running"].includes(evidence.latest_job_status)) {
        watchJob(evidence.latest_job_id);
    } else if (evidence.latest_job_status === "failed") {
        processingStatus.textContent = evidence.job_error || "Plaso processing failed.";
        processingStatus.classList.add("processing-error");
    } else if (evidence.latest_job_status === "completed") {
        processingStatus.textContent = completedJobText(evidence.events_inserted);
        processingStatus.classList.add("processing-success");
    }
}

function completedJobText(count) {
    return count == null ? "Processing completed." : `Completed · ${count.toLocaleString()} events imported`;
}

refreshButton.addEventListener("click", () => {
    refreshEvidenceInventory().catch(console.error);
});
