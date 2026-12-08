/** Shared JSON requests, safe text rendering, list controls, and workspace notifications. */

export async function readApiJson(response) {
    const contentType = response.headers.get("content-type") || "";
    if (!contentType.toLowerCase().includes("application/json")) {
        throw new Error(`The server returned an unexpected response (HTTP ${response.status}). Refresh the page and try again.`);
    }
    return response.json();
}

export async function requestJson(url, options) {
    const response = await fetch(url, options);
    const result = await readApiJson(response);
    if (!response.ok) throw new Error(result.error || "The workspace request failed.");
    return result;
}

export function formatSize(bytes) {
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    const index = Math.min(units.length - 1, Math.floor(Math.log(Math.max(1, bytes)) / Math.log(1024)));
    return `${(bytes / 1024 ** index).toLocaleString(undefined, { maximumFractionDigits: 1 })} ${units[index]}`;
}

export function createCell(row, value) {
    const cell = document.createElement("td");
    cell.textContent = value;
    row.appendChild(cell);
    return cell;
}

export function actionGroup(...buttons) {
    const group = document.createElement("div");
    group.className = "action-group";
    group.append(...buttons);
    return group;
}

export function deletionButton(label, message, remove, onError) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "delete-action";
    button.textContent = label;
    button.addEventListener("click", async () => {
        if (!window.confirm(message)) return;
        button.disabled = true;
        try {
            await remove();
        } catch (error) {
            onError(error.message);
        } finally {
            button.disabled = false;
        }
    });
    return button;
}

export function filterList(container, input, status, noun) {
    const query = input.value.trim().toLowerCase();
    let count = 0;
    for (const item of container.children) {
        const note = item.querySelector("textarea")?.value || "";
        item.hidden = Boolean(query && !(item.textContent + " " + note).toLowerCase().includes(query));
        if (!item.hidden) count++;
    }
    status.textContent = query ? `${count} matching ${noun}` : "";
}

const appNotice = document.getElementById("app-notice");
const noticeMessage = document.getElementById("app-notice-message");
export const noticeAction = document.getElementById("app-notice-action");

let noticeTimer;

function dismissNotice() {
    if (appNotice.matches(":hover, :focus-within")) {
        noticeTimer = setTimeout(dismissNotice, 1000);
        return;
    }
    appNotice.classList.remove("is-visible");
    noticeMessage.textContent = "";
    noticeAction.hidden = true;
    noticeAction.onclick = null;
}

export function showNotice(message, tone = "success", action) {
    clearTimeout(noticeTimer);
    appNotice.dataset.tone = tone;
    noticeMessage.textContent = message;
    noticeAction.hidden = !action;
    noticeAction.textContent = action?.label || "";
    noticeAction.onclick = action?.run || null;
    appNotice.classList.add("is-visible");
    noticeTimer = setTimeout(dismissNotice, action ? 8000 : 5000);
}

export const aiProvider = document.body.dataset.aiProvider === "openai" ? "openai" : "ollama";
