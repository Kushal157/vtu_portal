/* Runs inside the user's OWN logged-in vtu.internyet.in tab.
 * Never touches login credentials or CAPTCHAs; stops immediately if not logged in or rate-limited. */
(function () {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function setNativeValue(el, value) {
    const proto = Object.getPrototypeOf(el);
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, value);
    else el.value = value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function showBanner(text) {
    const old = document.getElementById("vtu-helper-banner");
    if (old) old.remove();
    const div = document.createElement("div");
    div.id = "vtu-helper-banner";
    div.textContent = text;
    Object.assign(div.style, {
      position: "fixed",
      bottom: "16px",
      right: "16px",
      zIndex: "999999",
      background: "#164f43",
      color: "#fff",
      padding: "10px 14px",
      borderRadius: "10px",
      fontSize: "13px",
      fontFamily: "system-ui, sans-serif",
      boxShadow: "0 4px 16px rgba(0,0,0,0.22)",
    });
    document.body.appendChild(div);
    setTimeout(() => div.remove(), 6000);
  }

  function pageText() {
    return (document.body?.innerText || "").toLowerCase();
  }

  function detectVtuEmail() {
    const emailRe = /[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}/gi;
    const vtuRe = /[a-z0-9._%+-]+@vtu\.ac\.in/i;
    for (const store of [window.localStorage, window.sessionStorage]) {
      try {
        for (let i = 0; i < store.length; i++) {
          const k = store.key(i) || "";
          const v = store.getItem(k) || "";
          const vtuMatch = v.match(vtuRe);
          if (vtuMatch) return vtuMatch[0].toLowerCase();
          if (/user|auth|student|profile|session/i.test(k)) {
            const anyMatch = v.match(emailRe);
            if (anyMatch) return anyMatch[0].toLowerCase();
          }
        }
      } catch (_) {}
    }
    const domVtu = (document.body?.innerText || "").match(vtuRe);
    return domVtu ? domVtu[0].toLowerCase() : "";
  }

  function findButton(labels) {
    const buttons = Array.from(document.querySelectorAll("button, a[role='button']"));
    for (const label of labels) {
      const match = buttons.find((b) => {
        if (b.disabled || b.offsetParent === null) return false;
        const txt = (b.innerText || b.textContent || "").trim().toLowerCase();
        return txt === label || txt.includes(label);
      });
      if (match) return match;
    }
    return null;
  }

  async function waitForSelector(selector, timeoutMs = 6000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      const el = document.querySelector(selector);
      if (el && el.offsetParent !== null && !el.disabled) return el;
      await sleep(200);
    }
    return null;
  }

  function classifyOutcome(txt) {
    if (txt.includes("under scrutiny") || txt.includes("temporarily restricted")) {
      return { status: "Under Scrutiny", note: "Company is under scrutiny (403) — skipped." };
    }
    if (txt.includes("maximum limit") || txt.includes("limit reached") || txt.includes("company full")) {
      return { status: "Company Full", note: "Company reached max application limit." };
    }
    if (txt.includes("deadline") && (txt.includes("passed") || txt.includes("expired") || txt.includes("closed"))) {
      return { status: "Deadline Passed", note: "Application deadline passed." };
    }
    if (txt.includes("too many requests") || txt.includes("rate limit")) {
      return { status: "RATE_LIMITED", note: "Rate-limited by VTU — pausing safely." };
    }
    if (txt.includes("already applied") || txt.includes("application submitted") || txt.includes("successfully applied") || txt.includes("applied successfully")) {
      return { status: "Applied", note: "Submitted cleanly in your browser!" };
    }
    return null;
  }

  async function runPageApply(message) {
    // Wait briefly for client-side route data to render
    for (let i = 0; i < 15; i++) {
      const t = pageText();
      if (t.length > 150) break;
      await sleep(300);
    }

    if (location.pathname.includes("/login") || location.pathname.includes("/signin")) {
      return { status: "NOT_LOGGED_IN", note: "Please log in to vtu.internyet.in in Chrome first." };
    }

    const initialTxt = pageText();
    if (initialTxt.includes("sign in to your account") || initialTxt.includes("student login")) {
      return { status: "NOT_LOGGED_IN", note: "Please log in to vtu.internyet.in in Chrome first." };
    }

    const preCheck = classifyOutcome(initialTxt);
    if (preCheck) {
      showBanner(`VTU Helper: ${preCheck.status}`);
      return preCheck;
    }

    // Check if an "Applied" badge/disabled button is already present
    const disabledApplied = Array.from(document.querySelectorAll("button")).find((b) => {
      const txt = (b.innerText || "").trim().toLowerCase();
      return b.disabled && (txt.includes("applied") || txt.includes("closed"));
    });
    if (disabledApplied) {
      const txt = (disabledApplied.innerText || "").toLowerCase();
      if (txt.includes("applied")) return { status: "Applied", note: "Already applied." };
      return { status: "Company Full", note: "Applications closed on VTU." };
    }

    // Click primary Apply button to open modal
    const applyBtn = findButton(["apply now", "apply for internship", "apply"]);
    if (!applyBtn) {
      return { status: "Error", note: "No active Apply button found on this page." };
    }
    applyBtn.click();

    const area = await waitForSelector(
      'textarea[name*="message" i], textarea[placeholder*="message" i], textarea[placeholder*="recruiter" i], textarea',
      6000
    );
    if (!area) {
      const afterClick = classifyOutcome(pageText());
      if (afterClick) return afterClick;
      return { status: "Error", note: "Could not find recruiter message box after clicking Apply." };
    }

    setNativeValue(area, message || "I am excited to apply for this internship and contribute with my project and coursework experience.");
    await sleep(300);

    // Click modal Submit button
    const modal = area.closest('[role="dialog"], form, .modal') || document;
    const modalBtns = Array.from(modal.querySelectorAll("button[type='submit'], button"));
    const submitBtn = modalBtns.find((b) => {
      if (b.disabled || b.offsetParent === null) return false;
      const txt = (b.innerText || b.textContent || "").trim().toLowerCase();
      return txt.includes("submit") || txt.includes("send application") || txt === "apply" || txt === "confirm";
    });
    if (!submitBtn) {
      return { status: "Error", note: "Found message box but no Submit button." };
    }
    submitBtn.click();
    showBanner("Submitting application...");

    // Watch for toast / status update for up to 7 seconds
    for (let i = 0; i < 14; i++) {
      await sleep(500);
      const outcome = classifyOutcome(pageText());
      if (outcome) {
        showBanner(`✓ ${outcome.status}`);
        return outcome;
      }
      const nowDisabled = Array.from(document.querySelectorAll("button")).find(
        (b) => b.disabled && (b.innerText || "").toLowerCase().includes("applied")
      );
      if (nowDisabled) {
        showBanner("✓ Applied");
        return { status: "Applied", note: "Submitted cleanly in your browser!" };
      }
    }

    return { status: "Error", note: "Submitted click sent, but no confirmation banner detected." };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === "GET_VTU_EMAIL") {
      sendResponse({ email: detectVtuEmail() });
      return true;
    }
    if (msg?.type === "RUN_PAGE_APPLY") {
      const expected = (msg.expectedVtuEmail || "").trim().toLowerCase();
      const detected = detectVtuEmail();
      if (expected && detected && expected !== detected) {
        sendResponse({
          status: "VTU_EMAIL_MISMATCH",
          note: `VTU account mismatch: logged in as ${detected}, but this ₹99 license is locked to ${expected}.`,
        });
        return true;
      }
      runPageApply(msg.message).then(sendResponse);
      return true;
    }
  });

  // Backward-compatible prefill when user clicks "Open Next & Pre-fill" manually
  let filled = false;
  async function tryPrefill() {
    if (filled) return;
    const { pendingPrefill } = await chrome.storage.local.get(["pendingPrefill"]);
    if (!pendingPrefill || !pendingPrefill.message) return;
    if (Date.now() - (pendingPrefill.ts || 0) > 10 * 60 * 1000) return;

    const area = document.querySelector(
      'textarea[name*="message" i], textarea[placeholder*="message" i], textarea[placeholder*="recruiter" i], textarea'
    );
    if (!area || area.disabled || area.readOnly) return;
    if (area.value && area.value.trim().length > 10) return;

    setNativeValue(area, pendingPrefill.message);
    filled = true;
    showBanner("✓ Tailored message pre-filled — review & click Submit!");
  }

  const observer = new MutationObserver(() => {
    tryPrefill();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });
  setTimeout(tryPrefill, 800);
})();
