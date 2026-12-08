/** Save event and artifact bookmarks, track pending edits, and restore examiner notes. */

import { currentView, showView } from "./navigation.js";
import { actionGroup, filterList, requestJson, showNotice } from "./ui.js";

const pinCount = document.getElementById("pin-count");
const pinsStatus = document.getElementById("pins-status");
const pinnedItems = document.getElementById("pinned-items");

export const pinSearch = document.getElementById("pin-search");

const pinKeys = new Set();
const pendingPins = new Set();
const unsavedPinNotes = new Map();
let pinRefresh;

// A refresh started before a pin edit can finish afterward. Drop that stale response.
let pinRevision = 0;

function pinKey(kind, eventId, line) {
    return `${kind}/${eventId}/${line}`;
}

function updatePinButton(button) {
    const pinned = pinKeys.has(button.dataset.pinKey);
    button.textContent = pinned ? "Pinned" : "Pin";
    button.setAttribute("aria-pressed", String(pinned));
    button.title = pinned ? "Remove pin" : "Save to Pins";
    button.disabled = pendingPins.has(button.dataset.pinKey);
}

function updatePinControls() {
    document.querySelectorAll("[data-pin-key]").forEach(updatePinButton);
    document.querySelectorAll("[data-pin-delete]").forEach(button => {
        button.disabled = pendingPins.has(button.dataset.pinDelete);
    });
    pinCount.textContent = pinKeys.size;
    pinCount.hidden = pinKeys.size === 0;
}

const pinDialog = document.getElementById("pin-dialog");
const pinDialogForm = document.getElementById("pin-dialog-form");
const pinDialogSource = document.getElementById("pin-dialog-source");
const pinDialogNote = document.getElementById("pin-dialog-note");
const pinDialogStatus = document.getElementById("pin-dialog-status");
const pinDialogCancel = document.getElementById("pin-dialog-cancel");
const pinDialogSave = document.getElementById("pin-dialog-save");
let newPin;

async function removePin(key) {
    if (pendingPins.has(key)) return;
    if (!window.confirm("Delete this pin and its note?")) return;
    pendingPins.add(key);
    updatePinControls();
    try {
        await requestJson(`/api/pins/${key}`, { method: "DELETE" });
        pinRevision += 1;
        pinKeys.delete(key);
        unsavedPinNotes.delete(key);
        showNotice("Pin deleted.");
        if (currentView === "pins") await loadPins();
    } catch (error) {
        showNotice(error.message, "error");
    } finally {
        pendingPins.delete(key);
        updatePinControls();
    }
}

export function pinButton(kind, eventId, line = 0, sha256 = null, label = "") {
    const key = pinKey(kind, eventId, line);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "pin-action";
    button.dataset.pinKey = key;
    updatePinButton(button);
    button.addEventListener("click", async () => {
        await pinRefresh;
        if (pendingPins.has(key) || pinDialog.open) return;
        if (pinKeys.has(key)) {
            await removePin(key);
            return;
        }
        newPin = { key, sha256 };
        pinDialogForm.reset();
        pinDialogStatus.hidden = true;
        pinDialogSource.textContent = label || (line ? `Artifact line ${line}` : `Event #${eventId}`);
        pinDialog.showModal();
    });
    return button;
}

pinDialogCancel.addEventListener("click", () => pinDialog.close());
pinDialog.addEventListener("cancel", event => {
    if (pinDialogSave.disabled) event.preventDefault();
});
pinDialog.addEventListener("close", () => { newPin = undefined; });
pinDialogForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!newPin || pinDialogSave.disabled) return;
    const { key, sha256 } = newPin;
    const note = pinDialogNote.value;
    pinDialogSave.disabled = true;
    pinDialogCancel.disabled = true;
    pinDialogNote.readOnly = true;
    pinDialogStatus.hidden = true;
    pendingPins.add(key);
    updatePinControls();
    try {
        await requestJson(`/api/pins/${key}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ note, sha256 }),
        });
        pinRevision += 1;
        pinKeys.add(key);
        pinDialog.close();
        showNotice(note.trim() ? "Pin and note saved." : "Pin saved.");
    } catch (error) {
        pinDialogStatus.hidden = false;
        pinDialogStatus.textContent = error.message;
    } finally {
        pendingPins.delete(key);
        pinDialogSave.disabled = false;
        pinDialogCancel.disabled = false;
        pinDialogNote.readOnly = false;
        updatePinControls();
    }
});

function renderPin(pin) {
    const key = pinKey(pin.kind, pin.event_id, pin.line);
    const item = document.createElement("li");
    const header = document.createElement("div");
    header.className = "pin-item-header";
    const title = document.createElement("h2");
    title.textContent = pin.label;
    const meta = document.createElement("p");
    meta.className = "muted";
    meta.textContent = [
        pin.kind === "artifact" ? "Artifact" : "Timeline event",
        pin.evidence_name || "Unlinked evidence",
        pin.source_path,
        pin.line ? `Line ${pin.line}` : `Event #${pin.event_id}`,
    ].filter(Boolean).join(" · ");
    const open = document.createElement("button");
    open.textContent = pin.kind === "artifact" ? "Open artifact" : "Open event";
    open.addEventListener("click", () => {
        if (pin.kind === "event") {
            showView("timeline", { evidenceId: pin.evidence_id, eventId: pin.event_id });
        } else {
            showView("artifacts", {
                evidenceId: pin.evidence_id,
                artifact: { eventId: pin.event_id, line: pin.line, sha256: pin.sha256 },
            });
        }
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "delete-action";
    remove.textContent = "Delete pin";
    remove.dataset.pinDelete = key;
    remove.addEventListener("click", () => removePin(key));
    header.append(title, actionGroup(open, remove));
    item.append(header, meta);

    const noteForm = document.createElement("form");
    noteForm.className = "pin-note";
    const label = document.createElement("label");
    const note = document.createElement("textarea");
    note.rows = 2;
    note.maxLength = 4000;
    note.value = unsavedPinNotes.get(key) ?? pin.note;
    note.placeholder = "Why did you pin this?";
    label.append("Note", note);
    const save = document.createElement("button");
    save.type = "submit";
    save.textContent = "Save note";
    save.disabled = note.value === pin.note;
    note.addEventListener("input", () => {
        save.disabled = note.value === pin.note;
        if (save.disabled) unsavedPinNotes.delete(key);
        else unsavedPinNotes.set(key, note.value);
    });
    noteForm.append(label, actionGroup(save));
    noteForm.addEventListener("submit", async event => {
        event.preventDefault();
        const text = note.value;
        save.disabled = true;
        try {
            const result = await requestJson(`/api/pins/${key}`, {
                method: "PATCH", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ note: text }),
            });
            pin.note = result.note;
            if (unsavedPinNotes.get(key) === result.note) unsavedPinNotes.delete(key);
            showNotice("Note saved.");
        } catch (error) {
            showNotice(error.message, "error");
        } finally {
            save.disabled = note.value === pin.note;
        }
    });
    item.appendChild(noteForm);
    return item;
}

export async function loadPins() {
    const revision = pinRevision;
    const full = currentView === "pins";
    const refresh = requestJson(full ? "/api/pins" : "/api/pins?keys=1").then(items => {
        if (revision !== pinRevision || pinRefresh !== refresh) return;
        pinKeys.clear();
        for (const pin of items) {
            const key = pinKey(pin.kind, pin.event_id, pin.line);
            pinKeys.add(key);
        }
        if (full && currentView === "pins") {
            pinnedItems.replaceChildren(...items.map(renderPin));
            filterPins();
        }
        updatePinControls();
    }).catch(error => {
        if (currentView === "pins") pinsStatus.textContent = error.message;
    });
    pinRefresh = refresh;
    await refresh;
}

function filterPins() {
    filterList(pinnedItems, pinSearch, pinsStatus, "pins");
    if (!pinnedItems.childElementCount) pinsStatus.textContent = "No pins yet. Use Pin on a timeline event or artifact.";
}
pinSearch.addEventListener("input", filterPins);
