/* MV3 Service Worker: runs the user's Ready-to-Apply queue inside their own logged-in vtu.internyet.in tab. */
let stopRequested = false;

async function setState(patch) {
  const { autoRun = {} } = await chrome.storage.local.get(["autoRun"]);
  const next = { ...autoRun, ...patch, updatedAt: Date.now() };
  await chrome.storage.local.set({ autoRun: next });
  return next;
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function waitForTabLoad(tabId, timeoutMs = 20000) {
  return new Promise((resolve) => {
    let done = false;
    const timer = setTimeout(() => {
      if (!done) {
        done = true;
        chrome.tabs.onUpdated.removeListener(listener);
        resolve();
      }
    }, timeoutMs);
    function listener(id, info) {
      if (id === tabId && info.status === "complete" && !done) {
        done = true;
        clearTimeout(timer);
        chrome.tabs.onUpdated.removeListener(listener);
        resolve();
      }
    }
    chrome.tabs.onUpdated.addListener(listener);
  });
}

async function markOnPortal(baseUrl, accountUid, apiToken, vtuEmail, appId, status) {
  try {
    const headers = {
      "Content-Type": "application/json",
      Authorization: `Bearer ${apiToken}`,
      "X-Account-ID": accountUid,
    };
    if (vtuEmail) headers["X-VTU-Email"] = vtuEmail;
    const res = await fetch(`${baseUrl}/api/me/queue/${appId}/mark`, {
      method: "POST",
      headers,
      body: JSON.stringify({ status }),
    });
    return res.ok;
  } catch (_) {
    return false;
  }
}

async function getOrCreateVtuTab() {
  const tabs = await chrome.tabs.query({ url: "https://vtu.internyet.in/*" });
  if (tabs.length) {
    await chrome.tabs.update(tabs[0].id, { active: true });
    return tabs[0].id;
  }
  const tab = await chrome.tabs.create({ url: "https://vtu.internyet.in/internships", active: true });
  await waitForTabLoad(tab.id);
  return tab.id;
}

async function detectTabVtuEmail(tabId) {
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const res = await chrome.tabs.sendMessage(tabId, { type: "GET_VTU_EMAIL" });
      if (res?.email) return String(res.email).trim().toLowerCase();
    } catch (_) {}
    await sleep(500);
  }
  return "";
}

async function sendApplyCommand(tabId, message, expectedVtuEmail) {
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      return await chrome.tabs.sendMessage(tabId, { type: "RUN_PAGE_APPLY", message, expectedVtuEmail });
    } catch (_) {
      await sleep(700);
    }
  }
  return { status: "Error", note: "Extension content script did not respond on tab." };
}

async function runQueue({ baseUrl, accountUid, apiToken, lockedVtuEmail, queue }) {
  stopRequested = false;
  let done = 0;
  let applied = 0;
  let skipped = 0;
  const expectedVtu = (lockedVtuEmail || "").trim().toLowerCase();

  await setState({
    running: true,
    total: queue.length,
    done: 0,
    applied: 0,
    skipped: 0,
    currentTitle: queue[0]?.title || "",
    lastNote: "Verifying your logged-in VTU account...",
  });

  const tabId = await getOrCreateVtuTab();
  const activeVtuEmail = await detectTabVtuEmail(tabId);
  if (expectedVtu && activeVtuEmail && activeVtuEmail !== expectedVtu) {
    await setState({
      running: false,
      lastNote: `Stopped: Chrome is logged into ${activeVtuEmail}, but this ₹99 license is locked to ${expectedVtu}.`,
    });
    return;
  }
  const verifiedVtuEmail = activeVtuEmail || expectedVtu;

  for (const item of queue) {
    if (stopRequested) {
      await setState({ running: false, lastNote: `Stopped by user (${applied} applied, ${skipped} skipped).` });
      return;
    }

    await setState({
      currentTitle: `${item.title} (${item.company})`,
      lastNote: `Opening ${item.title}...`,
    });

    await chrome.tabs.update(tabId, { url: item.url });
    await waitForTabLoad(tabId);
    await sleep(1100);

    const res = await sendApplyCommand(tabId, item.message || "", verifiedVtuEmail);
    const st = res?.status || "Error";

    if (st === "NOT_LOGGED_IN" || st === "RATE_LIMITED" || st === "VTU_EMAIL_MISMATCH") {
      await setState({ running: false, lastNote: res.note || "Stopped — please check your VTU session." });
      return;
    }

    const portalStatus =
      st === "Applied" ? "Applied"
      : st === "Under Scrutiny" ? "Under Scrutiny"
      : st === "Company Full" ? "Company Full"
      : st === "Deadline Passed" ? "Deadline Passed"
      : null;

    if (portalStatus) {
      await markOnPortal(baseUrl, accountUid, apiToken, verifiedVtuEmail, item.id, portalStatus);
      if (portalStatus === "Applied") applied++;
      else skipped++;
    } else {
      skipped++;
    }

    done++;
    await setState({
      done,
      applied,
      skipped,
      lastNote: `${item.title}: ${portalStatus || st} — ${res?.note || ""}`,
    });

    await sleep(1600);
  }

  await setState({
    running: false,
    currentTitle: "",
    lastNote: `Finished! ${applied} applied, ${skipped} skipped/closed out of ${queue.length}.`,
  });
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "START_AUTO_APPLY") {
    runQueue(msg.payload);
    sendResponse({ ok: true });
  } else if (msg?.type === "STOP_AUTO_APPLY") {
    stopRequested = true;
    sendResponse({ ok: true });
  }
  return true;
});
