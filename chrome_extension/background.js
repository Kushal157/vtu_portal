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

async function markOnPortal(baseUrl, accountUid, apiToken, appId, status) {
  try {
    await fetch(`${baseUrl}/api/me/queue/${appId}/mark`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${apiToken}`,
        "X-Account-ID": accountUid,
      },
      body: JSON.stringify({ status }),
    });
  } catch (_) {}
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

async function sendApplyCommand(tabId, message) {
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      return await chrome.tabs.sendMessage(tabId, { type: "RUN_PAGE_APPLY", message });
    } catch (_) {
      await sleep(700);
    }
  }
  return { status: "Error", note: "Extension content script did not respond on tab." };
}

async function runQueue({ baseUrl, accountUid, apiToken, queue }) {
  stopRequested = false;
  let done = 0;
  let applied = 0;
  let skipped = 0;

  await setState({
    running: true,
    total: queue.length,
    done: 0,
    applied: 0,
    skipped: 0,
    currentTitle: queue[0]?.title || "",
    lastNote: "Starting auto-apply in your logged-in VTU tab...",
  });

  const tabId = await getOrCreateVtuTab();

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

    const res = await sendApplyCommand(tabId, item.message || "");
    const st = res?.status || "Error";

    if (st === "NOT_LOGGED_IN" || st === "RATE_LIMITED") {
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
      await markOnPortal(baseUrl, accountUid, apiToken, item.id, portalStatus);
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
