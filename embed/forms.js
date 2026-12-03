// The Notift forms script. Served from the site's own domain at /_notift/embed/forms.js.
//
// Source: infra/build/embed/forms.js in notift-hosting. Job 2 of build-and-publish.yml copies it
// into every site image, over anything the customer build put at that path. The dashboard cannot
// change this file. What platform-01 can still answer on the customer origin is bounded at the edge
// instead: only a POST that asks for JSON reaches it, answered as inert JSON (render_live_route in
// infra/runtime/lib/common.sh).
//
// The site only loads the script:
//   <script src="/_notift/embed/forms.js" defer></script>
// The public Turnstile site key comes from the platform (decision 108, migration 027), the first time a
// visitor focuses a form: a POST of exactly _notift=sitekey to the form's own path, through the same
// edge route as a submission. Traefik sets the module, so a site only ever gets its own key, and a
// switch of widget is a change in the database, not in every site. A data-sitekey on the tag is
// ignored. Marker for the runtime image check: notift:sitekey-from-platform
// A new version of this file reaches a site with its next build, and goes through staging first.
(() => {
  const validKey = value => typeof value === "string" && /^[0-9A-Za-z_-]{8,64}$/.test(value);
  // One request per tab and hour at most: the key is kept in sessionStorage of this origin. Storage may be blocked;
  // then the script asks again on the next page.
  const CACHE = "notift-forms-sitekey";
  const cached = () => { try { const v = JSON.parse(sessionStorage.getItem(CACHE) || "null"); return v && validKey(v.k) && Date.now() - v.t < 3600000 ? v.k : null; } catch { return null; } };
  const remember = k => { try { sessionStorage.setItem(CACHE, JSON.stringify({ k, t: Date.now() })); } catch { /* storage blocked */ } };
  const forget = () => { try { sessionStorage.removeItem(CACHE); } catch { /* storage blocked */ } };
  let keyRequest;
  const siteKey = action => keyRequest || (keyRequest = (async () => {
    const known = cached(); if (known) return known;
    const reply = await fetch(action, { method: "POST", body: new URLSearchParams({ _notift: "sitekey" }), headers: { Accept: "application/json" }, credentials: "same-origin" });
    const body = await reply.json().catch(() => null);
    if (!reply.ok || !body || body.ok !== true || !validKey(body.sitekey)) throw new Error("sitekey");
    remember(body.sitekey); return body.sitekey;
  })().catch(error => { keyRequest = undefined; throw error; }));
  const path = /^\/_notift\/forms\/[a-z0-9-]{1,40}$/;
  const redirect = value => typeof value === "string" && value.length <= 200 && /^\/(?!\/)/.test(value) && !value.includes("\\") && !/[\u0000-\u001f\u007f]/.test(value) ? value : null;
  const show = (form, name, success) => {
    // Like Webflow: show the block itself, without an anchor in the address bar. Otherwise a reload
    // or a shared link shows the message again.
    const done = document.getElementById(name + "-verzonden");
    const failed = document.getElementById(name + "-mislukt");
    const target = success ? done : failed;
    if (done) done.style.display = "none";
    if (failed) failed.style.display = "none";
    if (target) {
      target.style.display = "block";
      if (success) form.style.display = "none";
      return;
    }
    let message = form.nextElementSibling;
    if (!message || !message.matches("[data-notift-form-message]")) {
      message = document.createElement("p"); message.dataset.notiftFormMessage = ""; message.setAttribute("role", "status"); form.after(message);
    }
    message.textContent = success ? "Bedankt, je bericht is verstuurd." : "Versturen is niet gelukt. Probeer het opnieuw, of neem op een andere manier contact op.";
  };
  const forms = [...document.forms].filter(form => path.test(new URL(form.action, location.href).pathname));
  if (!forms.length || window.__notiftFormsLoaded) return;
  window.__notiftFormsLoaded = true;
  let api;
  const loadApi = () => { if (!api) { api = document.createElement("script"); api.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit"; api.async = true; api.defer = true; document.head.append(api); } return api; };
  forms.forEach(form => {
    const name = new URL(form.action, location.href).pathname.split("/").pop();
    const submit = form.querySelector('[type="submit"]'); if (!submit) return;
    const honeypot = document.createElement("input"); honeypot.name = "website"; honeypot.tabIndex = -1; honeypot.autocomplete = "off"; honeypot.setAttribute("aria-hidden", "true"); honeypot.style.cssText = "position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden"; form.append(honeypot);
    const box = document.createElement("div"); submit.before(box); submit.disabled = true;
    let widget;
    let timer;
    let started = false;
    const fail = () => { show(form, name, false); submit.disabled = false; if (widget !== undefined && window.turnstile) window.turnstile.reset(widget); };
    const render = key => { if (!window.turnstile) return setTimeout(() => render(key), 50); widget = window.turnstile.render(box, { sitekey: key, appearance: "interaction-only", callback: () => { clearTimeout(timer); submit.disabled = false; }, "expired-callback": () => { submit.disabled = true; }, "error-callback": () => { forget(); } }); };
    // The key and the widget start when a visitor first focuses this form, so a page view alone sends nothing
    // to the platform and costs nothing in the rate limit of the forms route.
    const start = () => {
      if (started) return; started = true;
      timer = setTimeout(fail, 15000);
      siteKey(form.action).then(key => { const script = loadApi(); if (window.turnstile) render(key); else script.addEventListener("load", () => render(key)); }).catch(() => { clearTimeout(timer); fail(); started = false; });
    };
    form.addEventListener("focusin", start);
    form.addEventListener("pointerdown", start);
    form.addEventListener("submit", async event => { event.preventDefault(); submit.disabled = true; try { const reply = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json" }, credentials: "same-origin" }); const body = await reply.json().catch(() => null); if (!reply.ok || !body || body.ok !== true) return fail(); const to = redirect(new FormData(form).get("_redirect")); if (to) location.assign(to); else { form.reset(); show(form, name, true); if (widget !== undefined && window.turnstile) window.turnstile.reset(widget); } } catch { fail(); } });
  });
})();
