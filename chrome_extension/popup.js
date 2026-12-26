const baseUrlEl = document.getElementById("baseUrl");
const accountUidEl = document.getElementById("accountUid");
const apiTokenEl = document.getElementById("apiToken");
const statusEl = document.getElementById("status");
const autoBtn = document.getElementById("autoBtn");
const stopBtn = document.getElementById("stopBtn");
const cardEl = document.getElementById("currentCard");
const titleEl = document.getElementById("itemTitle");
const metaEl = document.getElementById("itemMeta");
const msgEl = document.getElementById("itemMsg");

let queue = [];
let lockedVtuEmail = "";

function cleanBase(url) {
  return (url || "https://vtu-portal-fbkp.onrender.com").trim().replace(/\/+$/, "");
}

function authHeaders(apiToken, accountUid, json = false, vtuEmail = "") {
  const h = {
    Authorization: `Bearer ${apiToken}`,
    "X-Account-ID": (accountUid || "").trim().toUpperCase(),
  };
  if (vtuEmail) h["X-VTU-Email"] = vtuEmail.trim().toLowerCase();
  if (json) h["Content-Type"] = "application/json";
  return h;
}

function renderCurrent() {
  if (!queue.length) {
    cardEl.style.display = "none";
    autoBtn.style.display = "none";
    return;
  }
  const item = queue[0];
  titleEl.textContent = item.title;
  metaEl.textContent = `${item.company} · ${item.internship_type}${item.stipend ? " · ₹" + item.stipend : ""} (${queue.length} left)`;
  msgEl.textContent = item.message || "(No tailored message)";
  cardEl.style.display = "block";
  autoBtn.textContent = `Auto-Apply All (${queue.length}) in Logged-In Tab`;
  autoBtn.style.display = "block";
}

async function refreshAutoStatus() {
  const { autoRun } = await chrome.storage.local.get(["autoRun"]);
  if (!autoRun) return;
  if (autoRun.running) {
    autoBtn.style.display = "none";
    stopBtn.style.display = "block";
    statusEl.textContent = `Auto-Applying (${autoRun.done}/${autoRun.total}) · Applied: ${autoRun.applied} · Skipped: ${autoRun.skipped}\n${autoRun.lastNote || ""}`;
  } else {
    stopBtn.style.display = "none";
    if (queue.length) autoBtn.style.display = "block";
    if (autoRun.lastNote && Date.now() - (autoRun.updatedAt || 0) < 60000) {
      statusEl.textContent = autoRun.lastNote;
    }
  }
}

async function loadQueue() {
  const baseUrl = cleanBase(baseUrlEl.value);
  const accountUid = accountUidEl.value.trim().toUpperCase();
  const apiToken = apiTokenEl.value.trim();
  if (!accountUid || !apiToken) {
    statusEl.textContent = "Paste both your Unique Account ID and API Token from Extension Setup.";
    return;
  }
  await chrome.storage.local.set({ baseUrl, accountUid, apiToken });
  statusEl.textContent = "Verifying account & loading your queue...";
  try {
    const res = await fetch(`${baseUrl}/api/me/queue`, {
      headers: authHeaders(apiToken, accountUid),
    });
    const data = await res.json();
    if (!res.ok) {
      statusEl.textContent = data.error || `Error HTTP ${res.status}`;
      queue = [];
      renderCurrent();
      return;
    }
    queue = data.queue || [];
    lockedVtuEmail = (data.vtu_email || "").trim().toLowerCase();
    const dept = data.department || "your department";
    statusEl.textContent = queue.length
      ? `Verified ${data.account_uid} (${dept}) — ${queue.length} Ready to Apply match(es).`
      : `Verified ${data.account_uid} (${dept}) — no Ready to Apply roles right now. Run Check & Apply on your dashboard.`;
    renderCurrent();
    await refreshAutoStatus();
  } catch (err) {
    statusEl.textContent = `Could not reach portal: ${err.message}`;
  }
}

async function markCurrent(newStatus) {
  if (!queue.length) return;
  const item = queue[0];
  const { baseUrl, accountUid, apiToken } = await chrome.storage.local.get(["baseUrl", "accountUid", "apiToken"]);
  statusEl.textContent = `Marking as ${newStatus}...`;
  try {
    const res = await fetch(`${cleanBase(baseUrl)}/api/me/queue/${item.id}/mark`, {
      method: "POST",
      headers: authHeaders(apiToken, accountUid, true, lockedVtuEmail),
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

function mapVtuStatus(raw) {
  const s = String(raw || "").toLowerCase();
  if (s.includes("shortlist")) return "Shortlisted";
  if (s.includes("reject")) return "Rejected";
  if (s.includes("withdraw")) return "Withdrawn";
  if (s.includes("expir")) return "Expired";
  if (s.includes("scrutin")) return "Under Scrutiny";
  return "Applied";
}

async function syncAppliedList() {
  const baseUrl = cleanBase(baseUrlEl.value);
  const accountUid = accountUidEl.value.trim().toUpperCase();
  const apiToken = apiTokenEl.value.trim();
  if (!accountUid || !apiToken) {
    statusEl.textContent = "Enter your Unique Account ID and API Token first.";
    return;
  }
  await chrome.storage.local.set({ baseUrl, accountUid, apiToken });
  statusEl.textContent = "Reading your logged-in VTU applied list...";
  try {
    const collected = [];
    for (let page = 1; page <= 10; page++) {
      const vtuRes = await fetch(`https://vtuapi.internyet.in/api/v2/student/internship/applications?page=${page}`, {
        credentials: "include",
        headers: { Accept: "application/json" },
      });
      if (vtuRes.status === 401 || vtuRes.status === 403) {
        statusEl.textContent = "Please log in to https://vtu.internyet.in in Chrome first, then click Sync again.";
        return;
      }
      if (!vtuRes.ok) break;
      const payload = await vtuRes.json();
      const rows = Array.isArray(payload) ? payload : (payload.data || payload.applications || []);
      if (!rows.length) break;
      for (const r of rows) {
        const intern = r.internship || r;
        const title = (intern.name || intern.title || "").trim();
        const company = (typeof intern.company === "string" ? intern.company : (intern.company?.name || "")).trim();
        if (!title || !company) continue;
        collected.push({
          title,
          company,
          status: mapVtuStatus(r.status || r.application_status),
          internship_type: intern.internship_type || intern.type || "",
          stipend: String(intern.internship_stipend || intern.stipend || ""),
          applied_date: String(r.created_at || r.applied_at || "").slice(0, 10),
        });
      }
      const hasMore = payload?.meta?.pagination?.has_more;
      if (!hasMore) break;
    }
    if (!collected.length) {
      statusEl.textContent = "No applied internships found on your VTU session (ensure you are logged in).";
      return;
    }
    statusEl.textContent = `Syncing ${collected.length} application(s) to your dashboard...`;
    let detectedVtu = lockedVtuEmail;
    try {
      const tabs = await chrome.tabs.query({ url: "https://vtu.internyet.in/*" });
      if (tabs.length) {
        const emailRes = await chrome.tabs.sendMessage(tabs[0].id, { type: "GET_VTU_EMAIL" });
        if (emailRes?.email) detectedVtu = emailRes.email.trim().toLowerCase();
      }
    } catch (_) {}
    const syncRes = await fetch(`${baseUrl}/api/me/sync-applied`, {
      method: "POST",
      headers: authHeaders(apiToken, accountUid, true, detectedVtu),
      body: JSON.stringify({ applications: collected }),
    });
    const syncData = await syncRes.json().catch(() => ({}));
    if (!syncRes.ok) {
      statusEl.textContent = syncData.error || `Sync failed (HTTP ${syncRes.status})`;
      return;
    }
    statusEl.textContent = `✓ Synced ${syncData.synced || collected.length} application(s) to your dashboard!`;
  } catch (err) {
    statusEl.textContent = `Sync error: ${err.message}`;
  }
}

document.getElementById("loadBtn").addEventListener("click", loadQueue);
document.getElementById("syncBtn").addEventListener("click", syncAppliedList);

autoBtn.addEventListener("click", async () => {
  if (!queue.length) return;
  const baseUrl = cleanBase(baseUrlEl.value);
  const accountUid = accountUidEl.value.trim().toUpperCase();
  const apiToken = apiTokenEl.value.trim();
  await chrome.runtime.sendMessage({
    type: "START_AUTO_APPLY",
    payload: { baseUrl, accountUid, apiToken, lockedVtuEmail, queue },
  });
  autoBtn.style.display = "none";
  stopBtn.style.display = "block";
  statusEl.textContent = `Started Auto-Apply for ${queue.length} internships in your logged-in VTU tab...`;
});

stopBtn.addEventListener("click", async () => {
  await chrome.runtime.sendMessage({ type: "STOP_AUTO_APPLY" });
  stopBtn.style.display = "none";
  statusEl.textContent = "Stopping after current item...";
});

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

setInterval(refreshAutoStatus, 1500);

chrome.storage.local.get(["baseUrl", "accountUid", "apiToken"]).then((cfg) => {
  baseUrlEl.value = cfg.baseUrl || "https://vtu-portal-fbkp.onrender.com";
  accountUidEl.value = cfg.accountUid || "";
  apiTokenEl.value = cfg.apiToken || "";
  if (cfg.accountUid && cfg.apiToken) loadQueue();
  else refreshAutoStatus();
});
