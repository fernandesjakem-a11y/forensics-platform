/** Submit uploaded files and ordered local image segments, then refresh the evidence inventory. */

import { refreshEvidenceInventory } from "./evidence.js";
import { formatSize, readApiJson, showNotice } from "./ui.js";

const registerButton = document.getElementById("register-button");
const fileInput = document.getElementById("evidence-file");
const selection = document.getElementById("selection");

export function openRegistration() {
    const registration = document.getElementById("evidence-registration");
    registration.open = true;
    fileInput.focus({ preventScroll: true });
    registration.scrollIntoView({ block: "nearest" });
}

function updateUploadSelection() {
    const file = fileInput.files[0];
    const tooLarge = file && file.size > 100 * 1024 * 1024;
    registerButton.disabled = !file || tooLarge;
    selection.textContent = tooLarge ? `${file.name} exceeds the 100 MiB upload limit.` :
        file ? `${file.name} · ${formatSize(file.size)}` : "No file selected.";
}
fileInput.addEventListener("change", updateUploadSelection);
updateUploadSelection();

registerButton.addEventListener("click", async () => {
    const file = fileInput.files[0];

    if (!file) {
        selection.textContent = "Please select a file first.";
        return;
    }

    const formData = new FormData();
    formData.append("file", file);

    fileInput.disabled = true;
    registerButton.disabled = true;
    selection.textContent = "Uploading and registering evidence...";

    try {
        const response = await fetch("/api/evidence", {
            method: "POST",
            body: formData
        });

        const result = await readApiJson(response);

        if (!response.ok) {
            throw new Error(result.error || "Registration failed.");
        }

        selection.textContent =
            `Registered: ${result.filename} | SHA-256: ${result.sha256}`;
        showNotice("Evidence registered.");

        fileInput.value = "";
        refreshEvidenceInventory().catch(console.error);

    } catch (error) {
        selection.textContent = `Error: ${error.message}`;
    } finally {
        fileInput.disabled = false;
        registerButton.disabled = !fileInput.files.length;
    }
});

const localImageForm = document.getElementById("local-image-form");
localImageForm.addEventListener("submit", async event => {
    event.preventDefault();
    const pathsInput = document.getElementById("local-image-paths");
    const status = document.getElementById("local-image-status");
    const button = localImageForm.querySelector("button");
    const paths = pathsInput.value.split(/\r?\n/).map(path => path.trim()).filter(Boolean);
    button.disabled = true;
    status.textContent = "Calculating image hashes…";
    try {
        const response = await fetch("/api/evidence/local-image", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ paths }),
        });
        const result = await readApiJson(response);
        if (!response.ok) {
            throw new Error(result.error || "Could not register the local image.");
        }
        status.textContent = `Registered ${result.image_parts} image part(s). SHA-256: ${result.sha256}`;
        showNotice("Local image registered.");
        localImageForm.reset();
        refreshEvidenceInventory().catch(console.error);
    } catch (error) {
        status.textContent = error.message;
    } finally {
        button.disabled = false;
    }
});
