/** Edit source-backed findings, preserve unsaved work, and render approved reports. */

import { evidenceNames } from "./evidence.js";
import { showView } from "./navigation.js";
import { syncThreadSelection } from "./timeline.js";
import {
    actionGroup,
    aiProvider,
    deletionButton,
    filterList,
    noticeAction,
    requestJson,
    showNotice,
} from "./ui.js";

const findingForm = document.getElementById("finding-form");
const findingStatus = document.getElementById("finding-status");
const findingCitations = document.getElementById("finding-citations");
const generateFinding = document.getElementById("generate-finding");
export let selectedCitations = [];
let editingFinding;
// Save responses may arrive after the examiner switches drafts. Only update the originating editor.
let editorRevision = 0;
let draftModel;
let findingGeneration;

let editorBaseline = "";
function editorState() {
    return JSON.stringify([Object.fromEntries(new FormData(findingForm)), selectedCitations.map(citationKey)]);
}
function canReplaceEditor() {
    return editorState() === editorBaseline || window.confirm("Discard the unsaved changes to this finding?");
}
editorBaseline = editorState();
const findingDraftKey = "forensics.unsavedFinding";

function rememberFindingEditor() {
    const fields = Object.fromEntries(new FormData(findingForm));
    try {
        if (editingFinding || selectedCitations.length || Object.values(fields).some(Boolean)) {
            sessionStorage.setItem(findingDraftKey, JSON.stringify({
                ...fields, editingFinding, draftModel, selectedCitations, editorBaseline,
            }));
        } else {
            sessionStorage.removeItem(findingDraftKey);
        }
    } catch {
        // Storage may be disabled. The editor remains usable in memory.
    }
}

export function restoreFindingEditor() {
    let saved;
    try {
        saved = JSON.parse(sessionStorage.getItem(findingDraftKey));
    } catch {
        return;
    }
    if (!saved || !Array.isArray(saved.selectedCitations)) return;
    editorBaseline = saved.editorBaseline ?? editorBaseline;
    editingFinding = saved.editingFinding;
    draftModel = saved.draftModel;
    selectedCitations = saved.selectedCitations;
    for (const field of ["title", "observation", "hypothesis"]) {
        findingForm.elements[field].value = saved[field] || "";
    }
    document.getElementById("finding-editor-title").textContent = editingFinding ? "Edit draft" : "New finding";
    generateFinding.disabled = Boolean(editingFinding);
    findingStatus.textContent = "Unsaved work restored from this tab.";
    renderFindingCitations();
}

findingForm.addEventListener("input", rememberFindingEditor);

function citationKey({ kind, id }) {
    return `${kind}/${id}`;
}

function updateCitationButton(button, selected) {
    button.setAttribute("aria-pressed", String(selected));
    button.title = selected ? "Remove citation from Findings" : "Add citation to Findings";
}

function removeCitation(source) {
    const index = selectedCitations.indexOf(source);
    if (index === -1) return;
    selectedCitations.splice(index, 1);
    renderFindingCitations();
    showNotice("Citation removed.");
}

export function citeButton(kind, id, label, evidenceId, origin = null) {
    const button = document.createElement("button");
    const source = { kind, id, label, evidenceId, origin };
    button.type = "button";
    button.className = "citation-action";
    button.textContent = "Cite";
    button.dataset.citationKey = citationKey(source);
    button.setAttribute("aria-label", label ? `Cite ${label}` : `Cite event ${id}`);
    updateCitationButton(button, selectedCitations.some(item => citationKey(item) === button.dataset.citationKey));
    button.addEventListener("click", () => {
        const existing = selectedCitations.find(item => citationKey(item) === button.dataset.citationKey);
        if (existing) {
            removeCitation(existing);
            return;
        }
        if (selectedCitations.length >= 12) {
            showNotice("A finding can cite up to 12 sources. Remove one to add another.", "warning");
            return;
        }
        const citation = { ...source };
        selectedCitations.push(citation);
        renderFindingCitations();
        showNotice("Citation added to Findings.", "success", {
            label: "Remove",
            run: () => {
                if (document.activeElement === noticeAction && button.closest(".view.active")) button.focus();
                removeCitation(citation);
            },
        });
    });
    return button;
}

export function renderFindingCitations() {
    syncThreadSelection();
    findingCitations.replaceChildren();
    const count = document.getElementById("citation-count");
    count.textContent = selectedCitations.length;
    count.hidden = selectedCitations.length === 0;
    const selected = new Set(selectedCitations.map(citationKey));
    document.querySelectorAll("[data-citation-key]").forEach(button =>
        updateCitationButton(button, selected.has(button.dataset.citationKey)));
    rememberFindingEditor();
    for (const source of selectedCitations) {
        findingCitations.appendChild(renderCitation(source, () => removeCitation(source)));
    }
}

function citationFromRecord(record) {
    return {
        kind: record.kind,
        id: record.kind === "evidence" ? record.evidence_id : record.event_id,
        label: record.label,
        evidenceId: record.evidence_id,
        evidenceName: record.evidence_name,
        origin: record.origin,
    };
}

function renderCitation(source, removeCitationAction) {
    const type = source.kind === "evidence" ? "Registered evidence" :
        source.kind === "image_file" ? "File inside an image" :
        source.origin === "artifact" ? "Artifact record" : "Timeline event";
    const ref = source.kind === "evidence" ? `Evidence #${String(source.id).slice(0, 8)}` : `Event #${source.id}`;
    const evidenceName = source.evidenceName || evidenceNames.get(source.evidenceId);
    const item = document.createElement("li");
    item.className = "citation-item";
    const info = document.createElement("div");
    info.className = "citation-info";
    const meta = document.createElement("div");
    meta.className = "citation-meta";
    const badge = document.createElement("span");
    badge.className = "citation-type";
    badge.textContent = type;
    const reference = document.createElement("span");
    reference.className = "muted";
    reference.textContent = ref;
    meta.append(badge, reference);
    const name = document.createElement("strong");
    name.textContent = source.label || ref;
    info.append(meta, name);
    if (source.kind !== "evidence" && (evidenceName || !source.evidenceId)) {
        const evidence = document.createElement("small");
        evidence.className = "muted";
        evidence.textContent = evidenceName ? `Evidence: ${evidenceName}` : "Unlinked event";
        info.appendChild(evidence);
    }
    const open = document.createElement("button");
    open.type = "button";
    open.className = "citation-open";
    open.textContent = "Open source";
    open.setAttribute("aria-label", `Open ${type.toLowerCase()}: ${name.textContent}, ${ref}`);
    open.addEventListener("click", () =>
        openFindingCitation(source).catch(error => showNotice(error.message, "error")));
    const actions = actionGroup(open);
    actions.classList.add("citation-actions");
    if (removeCitationAction) {
        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "Remove";
        remove.setAttribute("aria-label", `Remove citation: ${name.textContent}, ${ref}`);
        remove.addEventListener("click", removeCitationAction);
        actions.appendChild(remove);
    }
    item.append(info, actions);
    return item;
}

function setFindingEditor(finding) {
    editorRevision++;
    findingGeneration?.abort();
    findingForm.reset();
    editingFinding = finding?.id;
    draftModel = finding?.model;
    selectedCitations = (finding?.citations || []).map(citationFromRecord);
    for (const field of ["title", "observation", "hypothesis"]) {
        findingForm.elements[field].value = finding?.[field] || "";
    }
    document.getElementById("finding-editor-title").textContent = finding ? "Edit draft" : "New finding";
    editorBaseline = editorState();
    generateFinding.disabled = Boolean(finding);
    findingStatus.textContent = "";
    renderFindingCitations();
}

async function openFindingCitation(source) {
    if (source.kind === "event") {
        if (source.origin === "artifact") {
            showView("artifacts", { evidenceId: source.evidenceId, artifact: { eventId: source.id } });
        } else {
            showView("timeline", { evidenceId: source.evidenceId, eventId: source.id });
        }
        return;
    }
    showView("evidence", source.kind === "image_file"
        ? { evidenceId: source.evidenceId, fileId: source.id, fileLabel: source.label }
        : { evidenceId: source.id });
}

function renderSavedFinding(finding, approvedOnly) {
    const article = document.createElement("article");
    article.className = "saved-finding";
    const title = document.createElement("h3");
    title.textContent = finding.title;
    article.appendChild(title);
    const metadata = document.createElement("p");
    metadata.className = "muted";
    metadata.textContent = [
        finding.approved_at ? `Approved ${new Date(finding.approved_at).toLocaleString()}` : "Draft",
        finding.model && `Drafted with ${finding.model}`,
    ].filter(Boolean).join(" · ");
    article.appendChild(metadata);
    for (const [label, value] of [["Observation", finding.observation], ["Hypothesis", finding.hypothesis]]) {
        if (!value) continue;
        const heading = document.createElement("strong");
        heading.textContent = label;
        const body = document.createElement("p");
        body.textContent = value;
        article.append(heading, body);
    }
    const sources = document.createElement("ul");
    sources.className = "citation-list";
    for (const citation of finding.citations) {
        sources.appendChild(renderCitation(citationFromRecord(citation)));
    }
    article.appendChild(sources);
    const findingActions = actionGroup();
    if (!approvedOnly && !finding.approved_at) {
        const edit = document.createElement("button");
        edit.textContent = "Edit draft";
        edit.addEventListener("click", () => {
            if (!canReplaceEditor()) return;
            setFindingEditor(finding);
            findingForm.elements.title.focus();
        });
        const approve = document.createElement("button");
        approve.textContent = "Approve saved draft";
        approve.addEventListener("click", async () => {
            if (editingFinding === finding.id && editorState() !== editorBaseline) {
                showNotice("Save your changes before approving this draft.", "warning");
                return;
            }
            approve.disabled = true;
            try {
                await requestJson(`/api/findings/${finding.id}/approve`, { method: "POST" });
                if (editingFinding === finding.id) setFindingEditor();
                await loadFindings(false);
                showNotice("Finding approved and added to Reports.");
            } catch (error) {
                findingStatus.textContent = error.message;
                approve.disabled = false;
            }
        });
        findingActions.append(edit, approve);
    }
    if (!approvedOnly) {
        findingActions.appendChild(deletionButton(
            "Delete finding",
            `Delete “${finding.title}” and its citations?${finding.approved_at ? " It will also be removed from Reports." : ""} This cannot be undone in the app.`,
            async () => {
                await requestJson(`/api/findings/${encodeURIComponent(finding.id)}`, {
                    method: "DELETE",
                });
                if (editingFinding === finding.id) setFindingEditor();
                await loadFindings(false);
                showNotice("Finding deleted.");
            },
            message => { findingStatus.textContent = message; },
        ));
    }
    if (findingActions.childElementCount) article.appendChild(findingActions);
    return article;
}

export const findingSearch = document.getElementById("finding-search");
document.getElementById("jump-saved-findings").addEventListener("click", () => {
    findingSearch.focus({ preventScroll: true });
    findingSearch.closest("article").scrollIntoView({ block: "start" });
});

function filterFindings() {
    filterList(document.getElementById("saved-findings"), findingSearch,
        document.getElementById("finding-search-status"), "findings");
}
findingSearch.addEventListener("input", filterFindings);

export async function loadFindings(approvedOnly) {
    const container = document.getElementById(approvedOnly ? "report-findings" : "saved-findings");
    try {
        const result = await requestJson(approvedOnly ? "/api/findings?approved=1" : "/api/findings");
        if (!approvedOnly) generateFinding.hidden = !result.model;
        else document.getElementById("print-report").disabled = !result.findings.length;
        container.replaceChildren(...result.findings.map(finding => renderSavedFinding(finding, approvedOnly)));
        if (!approvedOnly) filterFindings();
        if (!result.findings.length) {
            container.textContent = approvedOnly ? "No approved findings." : "No saved findings.";
        }
    } catch (error) {
        container.textContent = error.message;
    }
}

findingForm.addEventListener("submit", async event => {
    event.preventDefault();
    const submit = findingForm.querySelector('[type="submit"]');
    if (submit.disabled) return;
    const revision = editorRevision;
    const submitted = editorState();
    submit.disabled = true;
    findingStatus.textContent = "Saving draft…";
    try {
        const fields = Object.fromEntries(new FormData(findingForm));
        const saved = await requestJson(editingFinding ? `/api/findings/${editingFinding}` : "/api/findings", {
            method: editingFinding ? "PUT" : "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...fields, citations: selectedCitations, model: draftModel }),
        });
        if (revision === editorRevision && editorState() !== submitted) {
            editingFinding = saved.id;
            editorBaseline = submitted;
            document.getElementById("finding-editor-title").textContent = "Edit draft";
            generateFinding.disabled = true;
            findingStatus.textContent = "Draft saved. Your newer edits are ready to save.";
            rememberFindingEditor();
        } else if (revision === editorRevision) {
            setFindingEditor();
        }
        showNotice("Draft saved.");
        await loadFindings(false);
    } catch (error) {
        findingStatus.textContent = error.message;
    } finally {
        submit.disabled = false;
    }
});

document.getElementById("clear-finding").addEventListener("click", () => { if (canReplaceEditor()) setFindingEditor(); });
generateFinding.addEventListener("click", async () => {
    findingGeneration?.abort();
    const generation = new AbortController();
    findingGeneration = generation;
    const initialState = editorState();
    const selected = { provider: aiProvider, citations: selectedCitations };
    const payload = JSON.stringify(selected);
    generateFinding.disabled = true;
    findingStatus.textContent = "Drafting from selected records…";
    try {
        const result = await requestJson("/api/findings/ai-draft", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: payload,
            signal: generation.signal,
        });
        if (generation.signal.aborted) return;
        if (initialState !== editorState()) {
            findingStatus.textContent = "The draft changed while the model was running. Your changes were kept.";
            return;
        }
        for (const field of ["title", "observation", "hypothesis"]) {
            findingForm.elements[field].value = result[field];
        }
        draftModel = result.model;
        rememberFindingEditor();
        findingStatus.textContent = "Review the draft against its sources before saving.";
    } catch (error) {
        if (!generation.signal.aborted) findingStatus.textContent = error.message;
    } finally {
        if (!generation.signal.aborted) generateFinding.disabled = false;
    }
});

export function removeEvidenceCitations(evidenceId) {
    selectedCitations = selectedCitations.filter(item =>
        (item.kind !== "evidence" || item.id !== evidenceId) && item.evidenceId !== evidenceId);
    renderFindingCitations();
}
