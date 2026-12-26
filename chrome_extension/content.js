/* Pre-fills the recruiter message textarea with the user's tailored message from VTU Apply Portal.
 * Never clicks Submit automatically and never touches login credentials or Turnstile. */
(function () {
  function setNativeValue(el, value) {
    const proto = Object.getPrototypeOf(el);
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, value);
    else el.value = value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function showBanner(text) {
    if (document.getElementById("vtu-helper-banner")) return;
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
    setTimeout(() => div.remove(), 7000);
  }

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
