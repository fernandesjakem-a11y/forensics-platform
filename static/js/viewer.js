/** Browse indexed image files and display verified text, hex, image, or PDF previews. */

import { inventoryError, inventoryReady, refreshEvidenceInventory } from "./evidence.js";
import { citeButton } from "./findings.js";
import { showView, viewRevision } from "./navigation.js";
import { actionGroup, createCell, formatSize, readApiJson, showNotice } from "./ui.js";

const evidencePreview = document.getElementById("evidence-preview");
const previewTitle = document.getElementById("evidence-preview-title");
const previewStatus = document.getElementById("evidence-preview-status");
const previewText = document.getElementById("evidence-preview-text");
const previewPdf = document.getElementById("evidence-preview-pdf");
const previewImage = document.getElementById("evidence-preview-image");
const previewImageFrame = document.getElementById("evidence-preview-image-frame");
const previewZoomControl = document.getElementById("evidence-preview-zoom-control");
const previewZoom = document.getElementById("evidence-preview-zoom");
const closePreview = document.getElementById("close-evidence-preview");
const previewTimelineButton = document.getElementById("preview-open-timeline");
const previewArtifactsButton = document.getElementById("preview-open-artifacts");
export let previewEvidenceId;
let previewRequest;
let previewMediaUrl;

// Blob URLs keep the downloaded bytes alive until the viewer releases them.
function clearMediaPreview() {
    if (previewMediaUrl) {
        URL.revokeObjectURL(previewMediaUrl);
        previewMediaUrl = undefined;
    }
    previewPdf.removeAttribute("href");
    previewPdf.hidden = true;
    previewImage.removeAttribute("src");
    previewImage.hidden = true;
    previewImageFrame.hidden = true;
    previewZoomControl.hidden = true;
    previewZoom.value = "fit";
    previewImage.style.width = "";
    delete previewImage.dataset.zoomed;
}

previewImage.addEventListener("error", () => {
    if (!previewImage.hidden) {
        previewImage.hidden = true;
        previewImageFrame.hidden = true;
        previewZoomControl.hidden = true;
        previewStatus.hidden = false;
        previewStatus.textContent = "The browser could not render this image.";
    }
});

previewZoom.addEventListener("change", () => {
    if (!previewImage.naturalWidth) return;
    const zoom = previewZoom.value;
    if (zoom === "fit") {
        delete previewImage.dataset.zoomed;
        previewImage.style.width = "";
    } else {
        previewImage.dataset.zoomed = "true";
        previewImage.style.width = `${previewImage.naturalWidth * Number(zoom)}px`;
    }
});

function clearEvidencePreview() {
    selectedFileId = undefined;
    previewRequest?.abort();
    clearMediaPreview();
    previewText.textContent = "";
    previewText.hidden = true;
    previewStatus.hidden = true;
    previewTitle.textContent = "Select a file to inspect.";
    closePreview.hidden = true;
    previewTimelineButton.hidden = true;
    previewArtifactsButton.hidden = true;
    previewEvidenceId = undefined;
    imageFilesRows.querySelector('.file-preview[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
}

closePreview.addEventListener("click", () =>
    showView("evidence", selectedFileId && selectedImage ? { evidenceId: selectedImage.id } : {}));

async function openEvidencePreview(evidence, url = `/api/evidence/${encodeURIComponent(evidence.id)}/content`) {
    previewRequest?.abort();
    clearMediaPreview();
    const request = new AbortController();
    previewRequest = request;
    previewTitle.textContent = evidence.filename;
    previewText.textContent = "";
    previewText.hidden = true;
    previewStatus.textContent = "Reading and verifying file…";
    previewStatus.hidden = false;
    closePreview.hidden = false;
    previewEvidenceId = evidence.id;
    previewTimelineButton.hidden = !previewEvidenceId;
    previewArtifactsButton.hidden = !previewEvidenceId;
    if (evidencePreview.getBoundingClientRect().bottom > window.innerHeight) {
        evidencePreview.scrollIntoView({ block: "nearest" });
    }
    try {
        const response = await fetch(url, {
            signal: request.signal,
            cache: "no-store",
        });
        const mime = response.headers.get("content-type") || "";
        const imageVerified = response.headers.get("X-Evidence-Verification") === "image";
        const verification = imageVerified ? "Verified against the registered disk image." : "File SHA-256 verified.";
        if (response.ok && (mime === "application/pdf" || mime.startsWith("image/"))) {
            const media = await response.blob();
            if (request.signal.aborted) return;
            previewMediaUrl = URL.createObjectURL(media);
            if (mime === "application/pdf") {
                previewPdf.href = previewMediaUrl;
                previewPdf.hidden = false;
            } else {
                previewImage.src = previewMediaUrl;
                previewImage.hidden = false;
                previewImageFrame.hidden = false;
                previewZoomControl.hidden = false;
            }
            previewStatus.textContent = verification;
            previewStatus.hidden = !verification;
            return;
        }
        const result = await readApiJson(response);
        if (request.signal.aborted) return;
        if (!response.ok) throw new Error(result.error || "Could not preview the file.");
        if (result.hex !== undefined) {
            const bytes = result.hex.match(/../g) || [];
            const lines = [];
            for (let offset = 0; offset < bytes.length; offset += 16) {
                const row = bytes.slice(offset, offset + 16);
                const ascii = row.map(byte => {
                    const code = parseInt(byte, 16);
                    return code >= 32 && code <= 126 ? String.fromCharCode(code) : ".";
                }).join("");
                lines.push(`${offset.toString(16).padStart(8, "0")}  ${row.join(" ").padEnd(47)}  ${ascii}`);
            }
            previewText.textContent = lines.join("\n");
            previewText.hidden = false;
            previewStatus.textContent = [
                `Hex preview · ${bytes.length.toLocaleString()} of ${result.size.toLocaleString()} bytes`,
                verification,
            ].filter(Boolean).join(" · ");
            return;
        }
        previewText.textContent = result.content;
        previewText.hidden = result.content.length === 0;
        previewStatus.textContent = [
            result.truncated ? `First 1 MiB of ${formatSize(result.size)} shown.` :
                result.content.length ? "" : "This file is empty.", verification,
        ].filter(Boolean).join(" ");
        previewStatus.hidden = !previewStatus.textContent;
    } catch (error) {
        if (!request.signal.aborted) previewStatus.textContent = error.message;
    }
}

export const imageFilesPanel = document.getElementById("image-files-panel");
const imageFilesTitle = document.getElementById("image-files-title");
export const imageFileSearch = document.getElementById("image-file-search");
const imageFilesStatus = document.getElementById("image-files-status");
const imageFilesRows = document.getElementById("image-files-rows");
const imageFilesPrev = document.getElementById("image-files-prev");
const imageFilesNext = document.getElementById("image-files-next");
let selectedImage;
let selectedFileId;
let imageFilesPage = 1;
let imageFilesRequest;
let imageSearchTimer;

async function loadImageFiles(page = 1) {
    imageFilesRequest?.abort();
    if (imageFilesPanel.hidden) return;
    const request = new AbortController();
    imageFilesRequest = request;
    const url = `/api/evidence/${encodeURIComponent(selectedImage.id)}/files`;
    const params = new URLSearchParams({ page, q: imageFileSearch.value });
    imageFilesRows.replaceChildren();
    imageFilesPrev.disabled = true;
    imageFilesNext.disabled = true;
    imageFilesStatus.textContent = "Loading image files…";
    try {
        const response = await fetch(`${url}?${params}`, { signal: request.signal });
        const result = await readApiJson(response);
        if (request.signal.aborted) return;
        if (!response.ok) throw new Error(result.error || "Could not list image files.");
        imageFilesPage = page;
        imageFilesPrev.disabled = page === 1;
        imageFilesNext.disabled = !result.has_next;
        imageFilesStatus.textContent = result.files.length
            ? `Page ${page}`
            : "No indexed files match. Run Plaso first if this image has not been processed.";
        for (const file of result.files) {
            const row = document.createElement("tr");
            createCell(row, file.path);
            createCell(row, file.size == null ? "—" : `${file.size.toLocaleString()} bytes`);
            const action = createCell(row, "");
            const preview = document.createElement("button");
            preview.textContent = "View contents";
            preview.className = "file-preview";
            preview.dataset.fileId = file.id;
            preview.setAttribute("aria-pressed", String(String(file.id) === selectedFileId));
            preview.addEventListener("click", () =>
                showView("evidence", { evidenceId: selectedImage.id, fileId: file.id, fileLabel: file.path }));
            action.appendChild(actionGroup(
                preview, citeButton("image_file", file.id, file.path, selectedImage.id),
            ));
            imageFilesRows.appendChild(row);
        }
    } catch (error) {
        if (!request.signal.aborted) imageFilesStatus.textContent = error.message;
    }
}

export const inventoryPanel = document.getElementById("evidence-inventory");
export const sourceTreeItems = document.getElementById("source-tree-items");
export let activeSourceId;

function selectSource(evidenceId) {
    activeSourceId = evidenceId;
    sourceTreeItems.querySelectorAll("button").forEach(button => {
        button.setAttribute("aria-pressed", String(button.dataset.evidenceId === evidenceId));
    });
}

function openImageFiles(evidence) {
    clearEvidencePreview();
    selectSource(evidence.id);
    inventoryPanel.hidden = true;
    document.getElementById("evidence-registration").open = false;
    clearTimeout(imageSearchTimer);
    selectedImage = evidence;
    imageFileSearch.value = "";
    imageFilesTitle.textContent = `Files in ${evidence.filename}`;
    imageFilesPanel.hidden = false;
    loadImageFiles();
    imageFilesPanel.scrollIntoView({ block: "start" });
}

function returnToInventory() {
    imageFilesRequest?.abort();
    clearTimeout(imageSearchTimer);
    imageFilesPanel.hidden = true;
    inventoryPanel.hidden = false;
    selectSource(undefined);
    clearEvidencePreview();
}

document.getElementById("close-image-files").addEventListener("click", () => showView("evidence"));
imageFileSearch.addEventListener("input", () => {
    imageFilesRequest?.abort();
    clearTimeout(imageSearchTimer);
    imageSearchTimer = setTimeout(loadImageFiles, 250);
});
imageFilesPrev.addEventListener("click", () => loadImageFiles(imageFilesPage - 1));
imageFilesNext.addEventListener("click", () => loadImageFiles(imageFilesPage + 1));

export async function openEvidenceLocation(evidenceId, fileId, fileLabel, revision) {
    if (!evidenceId) {
        returnToInventory();
        return;
    }
    const records = await (inventoryReady || refreshEvidenceInventory());
    if (revision !== viewRevision) return;
    const evidence = records?.find(item => item.id === evidenceId);
    if (!evidence) {
        returnToInventory();
        showNotice(inventoryError || "This evidence is no longer in the workspace.", "error");
        return;
    }
    if (evidence.image_parts) {
        if (imageFilesPanel.hidden || selectedImage?.id !== evidenceId) openImageFiles(evidence);
        else if (!fileId) { clearEvidencePreview(); loadImageFiles(imageFilesPage); }
        if (fileId) {
            selectedFileId = String(fileId);
            imageFilesRows.querySelectorAll(".file-preview").forEach(button =>
                button.setAttribute("aria-pressed", String(button.dataset.fileId === selectedFileId)));
            await openEvidencePreview({ id: evidenceId, filename: fileLabel || `Indexed file #${fileId}` },
                `/api/evidence/${encodeURIComponent(evidenceId)}/files/${fileId}/content`);
        }
    } else {
        returnToInventory();
        selectSource(evidenceId);
        await openEvidencePreview(evidence);
    }
}

document.getElementById("image-open-timeline").addEventListener("click", () =>
    showView("timeline", { evidenceId: selectedImage.id }));
document.getElementById("image-open-artifacts").addEventListener("click", () =>
    showView("artifacts", { evidenceId: selectedImage.id }));
previewTimelineButton.addEventListener("click", () =>
    showView("timeline", { evidenceId: previewEvidenceId }));
previewArtifactsButton.addEventListener("click", () =>
    showView("artifacts", { evidenceId: previewEvidenceId }));

export function cancelFileRequests() {
    imageFilesRequest?.abort();
    previewRequest?.abort();
}
