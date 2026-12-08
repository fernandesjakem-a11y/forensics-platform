/** Refresh workspace totals and poll job status while extraction is active. */

import { evidenceSearch, filterEvidenceRows } from "./evidence.js";
import { currentView, showView } from "./navigation.js";
import { createCell, requestJson } from "./ui.js";
import { inventoryPanel } from "./viewer.js";

const overviewStatus = document.getElementById("overview-status");
const overviewJobs = document.getElementById("overview-jobs");
const overviewJobList = document.getElementById("overview-job-list");
const refreshWorkspace = document.getElementById("refresh-workspace");
let overviewRequest;
let overviewTimer;

export async function loadWorkspace() {
    overviewRequest?.abort();
    clearTimeout(overviewTimer);
    const request = new AbortController();
    overviewRequest = request;
    refreshWorkspace.disabled = true;
    try {
        const result = await requestJson("/api/workspace", { signal: request.signal });
        if (request.signal.aborted) return;
        const { counts, jobs } = result;
        for (const [id, key] of [
            ["stat-files", "evidence"], ["overview-events", "events"],
            ["overview-drafts", "drafts"], ["overview-approved", "approved"],
        ]) {
            document.getElementById(id).textContent = counts[key].toLocaleString();
        }
        document.getElementById("overview-active-jobs").textContent = counts.active_jobs
            ? `${counts.active_jobs} queued or running` : "";
        overviewStatus.hidden = jobs.length > 0;
        overviewStatus.textContent = jobs.length ? "" : "No Plaso jobs yet.";
        overviewJobList.hidden = jobs.length === 0;
        overviewJobs.replaceChildren();
        for (const job of jobs) {
            const row = document.createElement("tr");
            row.setAttribute("role", "row");
            createCell(row, job.filename).className = "job-source";
            const statusCell = createCell(row, "");
            const status = document.createElement("span");
            status.className = "job-state";
            status.dataset.state = job.status;
            status.textContent = job.status;
            statusCell.appendChild(status);
            if (job.error) {
                const detail = document.createElement("small");
                detail.textContent = job.error;
                statusCell.appendChild(detail);
            } else if (job.events_inserted != null) {
                const detail = document.createElement("small");
                detail.textContent = `${job.events_inserted.toLocaleString()} events imported`;
                statusCell.appendChild(detail);
            }
            const submitted = createCell(row, "");
            const date = document.createElement("time");
            date.dateTime = job.started_at;
            date.textContent = new Date(job.started_at).toLocaleString([], {
                dateStyle: "medium", timeStyle: "short",
            });
            submitted.appendChild(date);
            const action = createCell(row, "");
            for (const cell of row.cells) cell.setAttribute("role", "cell");
            const button = document.createElement("button");
            button.textContent = job.status === "completed" ? "Open timeline" : "Open evidence";
            button.addEventListener("click", () => {
                if (job.status === "completed") {
                    showView("timeline", { evidenceId: job.evidence_id });
                } else {
                    showView("evidence");
                    evidenceSearch.value = job.filename;
                    filterEvidenceRows();
                    inventoryPanel.scrollIntoView({ block: "nearest" });
                }
            });
            action.appendChild(button);
            overviewJobs.appendChild(row);
        }
        if (counts.active_jobs && currentView === "dashboard") {
            overviewTimer = setTimeout(loadWorkspace, 5000);
        }
    } catch (error) {
        if (!request.signal.aborted) {
            overviewStatus.hidden = false;
            overviewStatus.textContent = `Could not refresh the overview. ${error.message}`;
        }
    } finally {
        if (!request.signal.aborted) refreshWorkspace.disabled = false;
    }
}

refreshWorkspace.addEventListener("click", loadWorkspace);

export function stopWorkspacePolling() {
    clearTimeout(overviewTimer);
    overviewRequest?.abort();
}
