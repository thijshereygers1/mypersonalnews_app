(() => {
  const scope = document.body.dataset.scrollScope;
  if (!scope) return;
  const key = "newsletter-form-position";

  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || "null");
    sessionStorage.removeItem(key);
    if (saved && saved.scope === scope) {
      document.querySelectorAll("details[data-position-key]").forEach(details => {
        if (saved.open.includes(details.dataset.positionKey)) details.open = true;
      });
      requestAnimationFrame(() => {
        const anchor = saved.anchor && document.getElementById(saved.anchor);
        const maxOffset = anchor ? Math.max(0, anchor.offsetHeight - window.innerHeight / 2) : 0;
        const position = anchor
          ? anchor.getBoundingClientRect().top + window.scrollY + Math.min(saved.offset, maxOffset)
          : saved.y;
        window.scrollTo(0, Math.max(0, position));
      });
    }
  } catch (error) {
    console.warn("Could not restore form position.", error);
  }

  document.addEventListener("submit", event => {
    const form = event.target;
    if (event.defaultPrevented || !(form instanceof HTMLFormElement) ||
        form.method.toLowerCase() !== "post" || form.target === "_blank") return;
    const action = new URL(form.action, location.href);
    if (action.origin !== location.origin) return;
    const anchor = form.closest("section[id]");
    const open = [...document.querySelectorAll("details[data-position-key][open]")]
      .map(details => details.dataset.positionKey);
    try {
      sessionStorage.setItem(key, JSON.stringify({
        scope, open, y: window.scrollY, anchor: anchor?.id,
        offset: anchor ? -anchor.getBoundingClientRect().top : 0
      }));
    } catch (error) {
      console.warn("Could not save form position.", error);
    }
  });
})();
