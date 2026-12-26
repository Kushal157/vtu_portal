const baseUrlEl = document.getElementById("baseUrl");
const apiTokenEl = document.getElementById("apiToken");
const statusEl = document.getElementById("status");
const cardEl = document.getElementById("currentCard");
const titleEl = document.getElementById("itemTitle");
const metaEl = document.getElementById("itemMeta");
const msgEl = document.getElementById("itemMsg");

let queue = [];

function cleanBase(url) {
  return (url || "https://vtu-portal-fbkp.onrender.com").trim().replace(/\/+$/, "");
}

function renderCurrent() {
  if (!queue.length) {
    cardEl.style.display = "none";
    return;
  }
  const item = queue[0];
  titleEl.textContent = item.title;
  metaEl.textContent = `${item.company} · ${item.internship_type}${item.stipend ? " · ₹" + item.stipend : ""} (${queue.length} left)`;
  msgEl.textContent = item.message || "(No tailored message)";
  cardEl.style.display = "block";
}

async function loadQueue() {
  const baseUrl = cleanBase(baseUrlEl.value);
  const apiToken = apiTokenEl.value.trim();
  if (!apiToken) {
    statusEl.textContent = "Paste your Extension API Token from Settings first.";
    return;
  }
  await chrome.storage.local.set({ baseUrl, apiToken });
  statusEl.textContent = "Loading your Ready to Apply queue...";
  try {
    const res = await fetch(`${baseUrl}/api/me/queue`, {
      headers: { Authorization: `Bearer ${apiToken}` },
    });
    const data = await res.json();
    if (!res.ok) {
      statusEl.textContent = data.error || `Error HTTP ${res.status}`;
      queue = [];
      renderCurrent();
      return;
    }
    queue = data.queue || [];
    statusEl.textContent = queue.length
      ? `Loaded ${queue.length} Ready to Apply match(es).`
      : "No Ready to Apply roles right now. Run a check on your dashboard.";
    renderCurrent();
  } catch (err) {
    statusEl.textContent = `Could not reach portal: ${err.message}`;
  }
}

async function markCurrent(newStatus) {
  if (!queue.length) return;
  const item = queue[0];
  const { baseUrl, apiToken } = await chrome.storage.local.get(["baseUrl", "apiToken"]);
  statusEl.textContent = `Marking as ${newStatus}...`;
  try {
    const res = await fetch(`${cleanBase(baseUrl)}/api/me/queue/${item.id}/mark`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${apiToken}`,
      },
      body: JSON.stringify({ status: newStatus }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      statusEl.textContent = data.error || `Failed (HTTP ${res.status})`;
      return;
    }
    queue.shift();
    statusEl.textContent = `Saved "${item.title}" as ${newStatus}.`;
    renderCurrent();
  } catch (err) {
    statusEl.textContent = `Error: ${err.message}`;
  }
}

document.getElementById("loadBtn").addEventListener("click", loadQueue);
document.getElementById("openBtn").addEventListener("click", async () => {
  if (!queue.length) return;
  const item = queue[0];
  await chrome.storage.local.set({
    pendingPrefill: {
      url: item.url,
      message: item.message || "",
      title: item.title,
      ts: Date.now(),
    },
  });
  chrome.tabs.create({ url: item.url });
  statusEl.textContent = "Opened! Click Apply on VTU — message will pre-fill automatically.";
});
document.getElementById("appliedBtn").addEventListener("click", () => markCurrent("Applied"));
document.getElementById("skipBtn").addEventListener("click", () => markCurrent("Skipped"));

chrome.storage.local.get(["baseUrl", "apiToken"]).then((cfg) => {
  baseUrlEl.value = cfg.baseUrl || "https://vtu-portal-fbkp.onrender.com";
  apiTokenEl.value = cfg.apiToken || "";
  if (cfg.apiToken) loadQueue();
});
