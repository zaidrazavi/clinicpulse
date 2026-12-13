// Public clinic site: content from clinic settings (edited by the team in /app), a real enquiry form,
// and the motion system: GSAP ScrollTrigger reveals, smooth scrolling, pinned card stack, word scrub.
(() => {
  // "Reduce motion" users get a soft version (short fades, no smooth-scroll, no tilts); ?motion=full forces everything.
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches && !/[?&]motion=full/.test(location.search);
  const hasGsap = typeof window.gsap !== "undefined" && typeof window.ScrollTrigger !== "undefined";
  const ARROW = '<svg class="btn__arrow" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M2 8h11M9 4l4 4-4 4"/></svg>';
  const COLORS = ["c-blue", "c-brown", "c-violet", "c-green"];
  // Treatment photos (generated for this site). Each card gets the best match, never the same photo twice.
  const PHOTOS = [[/implant/i, "dental"], [/whiten/i, "whitening"], [/invisalign|aligner|brace|ortho/i, "aligners"],
    [/botox|filler|facial|hydra|peel|inject/i, "aesthetics"], [/laser|hair/i, "laser"], [/acne|skin|scar|derma/i, "skin"],
    [/consult/i, "clinic"]];
  const POOL = ["dental", "whitening", "aligners", "aesthetics", "laser", "skin", "clinic"];
  function pickPhotos(names) {
    const used = new Set();
    return names.map((n) => {
      const want = (PHOTOS.find(([re]) => re.test(n)) || [])[1];
      const p = want && !used.has(want) ? want : POOL.find((x) => !used.has(x)) || want || "clinic";
      used.add(p);
      return `/static/img/photos/${p}.webp`;
    });
  }
  const BLURBS = [
    [/implant/i, "A permanent, natural-looking replacement for a missing tooth."],
    [/whiten/i, "A brighter smile in one visit, with care for sensitive teeth."],
    [/invisalign|aligner|brace/i, "Clear aligners that straighten teeth quietly, on your schedule."],
    [/botox|filler/i, "Subtle, natural results. We'll always tell you honestly what's needed."],
    [/laser|hair/i, "Long-lasting smoothness with a plan matched to your skin type."],
    [/acne|skin|scar/i, "A treatment plan for breakouts, scarring and uneven texture."],
    [/consult/i, "Not sure where to start? Talk it through with us first."],
  ];
  const blurb = (name) => (BLURBS.find(([re]) => re.test(name)) || [, "Ask us about price, number of sessions and downtime."])[1];

  // ---------- pill buttons with rolling label ----------
  document.querySelectorAll("[data-roll]").forEach((b) => {
    const t = b.dataset.roll;
    b.textContent = "";
    const roll = el("span", { class: "btn__roll" }, el("span", { text: t }), el("span", { text: t, "aria-hidden": "true" }));
    b.append(el("span", { class: "btn__overflow" }, roll));
    if (!("noarrow" in b.dataset)) b.insertAdjacentHTML("beforeend", ARROW); // static markup, no user data
  });

  // ---------- header: collapse utility bar, hide on scroll down ----------
  const header = $("header");
  const setUtil = () => header.style.setProperty("--util-h", `${$("util").offsetHeight}px`);
  setUtil(); addEventListener("resize", setUtil);
  let lastY = 0;
  addEventListener("scroll", () => {
    const y = scrollY;
    header.classList.toggle("is-scrolled", y > 10);
    header.classList.toggle("is-hidden", y > 600 && y > lastY + 4);
    if (y < lastY - 4) header.classList.remove("is-hidden");
    lastY = y;
  }, { passive: true });

  // ---------- rotating hero word (1.8s, like a slow breath) ----------
  const WORDS = ["skin.", "smile.", "body.", "confidence.", "routine.", "glow."];
  let wi = 0;
  const rot = $("rot");
  setInterval(() => {
    wi = (wi + 1) % WORDS.length;
    rot.textContent = WORDS[wi];
    rot.classList.remove("__enter"); void rot.offsetWidth; rot.classList.add("__enter");
  }, 1800);

  $("year").textContent = new Date().getFullYear();

  // ---------- FAQ dropdowns (height tween) ----------
  document.querySelectorAll(".faq__item").forEach((item) => {
    const q = item.querySelector(".faq__q"), a = item.querySelector(".faq__a");
    q.addEventListener("click", () => {
      const open = !item.classList.contains("is-open");
      item.classList.toggle("is-open", open);
      q.setAttribute("aria-expanded", String(open));
      if (hasGsap) gsap.to(a, { height: open ? "auto" : 0, duration: 0.3, ease: "power2.out", onComplete: () => ScrollTrigger.refresh() });
      else a.style.height = open ? "auto" : "0";
    });
  });

  // ---------- clinic content from settings ----------
  function renderClinic(c) {
    document.querySelectorAll('[data-clinic="name"]').forEach((n) => (n.textContent = c.name));
    document.querySelectorAll('[data-clinic="city"]').forEach((n) => (n.textContent = c.city));
    document.title = c.name;
    const services = c.services.filter((x) => !/^general consultation$/i.test(x));
    const list = services.length ? services : c.services;
    $("most-asked").textContent = list[0] || "Consultation";

    const sel = $("f-treatment");
    sel.replaceChildren(el("option", { value: "", text: "Not sure yet" }), ...c.services.map((x) => el("option", { value: x, text: x })));

    const track = $("marquee");
    const items = [...list, ...list].map((x) => el("div", { class: "marquee__item", text: x }));
    track.replaceChildren(...items);

    const cards = $("cards");
    cards.style.setProperty("--cols", list.length % 3 === 0 && list.length % 4 !== 0 ? 3 : 4);
    const photos = pickPhotos(list);
    cards.replaceChildren(...list.map((name, i) => {
      const color = COLORS[i % 4];
      const link = el("a", { class: "card__link", href: "#enquire", text: "Ask about this →",
        onclick: (e) => { e.preventDefault(); sel.value = name; goTo("#enquire"); setTimeout(() => $("f-name").focus({ preventScroll: true }), 700); } });
      return el("article", { class: `card ${color}`, "data-anim": i % 2 ? "cardRight" : "cardLeft" },
        el("div", { class: "card__media" }, el("img", { src: photos[i], alt: "", loading: "lazy", decoding: "async", width: "900", height: "900" }),
          el("span", { class: "card__num", text: String(i + 1).padStart(2, "0") })),
        el("div", { class: "card__body" }, el("h3", { text: name }), el("p", { text: blurb(name) }), link));
    }));
  }

  // ---------- enquiry form ----------
  const form = $("form"), err = $("f-err"), submit = $("f-submit");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    err.textContent = "";
    const name = $("f-name").value.trim(), email = $("f-email").value.trim(), phone = $("f-phone").value.trim();
    let message = $("f-message").value.trim();
    const treatment = $("f-treatment").value;
    if (!name) return fail("Please tell us your name.", "f-name");
    if (!email && !phone) return fail("Please add an email or phone number so we can reply.", "f-email");
    if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return fail("That email doesn't look right.", "f-email");
    if (message.length < 3) return fail("Please write a short message.", "f-message");
    if (!$("f-consent").checked) return fail("Please tick the box so we're allowed to contact you.", "f-consent");
    if (treatment) message = `Interested in: ${treatment}.\n${message}`;
    submit.disabled = true;
    try {
      const r = await api("/api/public/enquiries", { method: "POST",
        body: JSON.stringify({ name, email: email || null, phone: phone || null, message, source: "website" }) });
      showThanks(r, name);
    } catch (ex) {
      fail(ex.status === 429 ? "You've sent a few messages in a row. Please wait a minute." : "Sorry, that didn't go through. Please try again.");
    } finally { submit.disabled = false; }
  });
  function fail(msg, id) { err.textContent = msg; if (id) $(id).focus(); }
  function showThanks(r, name) {
    form.hidden = true;
    const t = $("thanks");
    t.hidden = false;
    t.classList.toggle("is-urgent", r.urgent);
    $("t-title").textContent = r.urgent ? `We've got your message, ${name.split(" ")[0]}.` : `Thank you, ${name.split(" ")[0]}.`;
    $("t-msg").textContent = r.message;
    $("t-ref").textContent = `Reference ${r.ref}`;
    if (hasGsap) gsap.from(t.children, { opacity: 0, y: 24, duration: 0.5, stagger: 0.08, ease: "power2.out" });
    window.ScrollTrigger?.refresh();
  }
  $("t-again").addEventListener("click", () => {
    form.reset(); form.hidden = false; $("thanks").hidden = true; $("f-name").focus();
  });

  // ---------- smooth scroll + anchor links ----------
  let smoother = null;
  function goTo(hash) {
    const target = document.querySelector(hash);
    if (!target) return;
    if (smoother) smoother.scrollTo(target, true, "top 90px");
    else target.scrollIntoView({ behavior: reduced ? "auto" : "smooth" });
  }
  document.addEventListener("click", (e) => {
    const a = e.target.closest('a[href^="#"]');
    if (!a || a.getAttribute("href").length < 2 || e.defaultPrevented) return;
    e.preventDefault();
    goTo(a.getAttribute("href"));
  });

  // ---------- motion ----------
  function animate() {
    if (!hasGsap) return;
    gsap.registerPlugin(ScrollTrigger);
    if (!reduced && window.ScrollSmoother && matchMedia("(min-width: 992px) and (hover: hover)").matches) {
      gsap.registerPlugin(ScrollSmoother);
      smoother = ScrollSmoother.create({ wrapper: "#smooth-wrapper", content: "#smooth-content", smooth: 1.1, effects: false, normalizeScroll: false });
    }
    const mm = gsap.matchMedia();
    mm.add({ desktop: "(min-width: 480px)", mobile: "(max-width: 479px)" }, (ctx) => {
      const m = ctx.conditions.mobile || reduced; // soft = mobile-sized distances
      const tilt = reduced ? 0 : 1;
      gsap.utils.toArray('[data-anim="slideUp"]').forEach((n) =>
        gsap.from(n, { opacity: 0, y: m ? 30 : 100, duration: 0.5, ease: "power2.out", scrollTrigger: { trigger: n, start: "top 95%" } }));
      gsap.utils.toArray('[data-anim="cardLeft"]').forEach((n) =>
        gsap.from(n, { opacity: 0, x: -20, y: 10, rotate: m ? 0 : -4 * tilt, duration: 0.5, ease: "power2.out", scrollTrigger: { trigger: n, start: "top 85%" } }));
      gsap.utils.toArray('[data-anim="cardRight"]').forEach((n) =>
        gsap.from(n, { opacity: 0, x: 20, rotate: m ? 0 : 4 * tilt, duration: 0.8, ease: "power2.out", scrollTrigger: { trigger: n, start: "top 85%" } }));
      gsap.utils.toArray('[data-anim="scaleUp"]').forEach((n) =>
        gsap.from(n, { opacity: 0, scale: m ? 0.9 : 0.8, duration: 0.8, ease: "power2.out", scrollTrigger: { trigger: n, start: "top 90%" } }));
      if (!reduced) gsap.utils.toArray('[data-anim="imgScale"]').forEach((n) =>
        gsap.fromTo(n, { scale: 1.15 }, { scale: 1, ease: "none", scrollTrigger: { trigger: n.parentElement, start: "top 85%", end: "bottom top", scrub: true } }));
    });

    // word-by-word scrubbed statement
    const st = $("statement");
    const words = st.textContent.trim().split(/\s+/);
    st.replaceChildren(...words.flatMap((w, i) => [el("span", { class: "w", text: w }), i < words.length - 1 ? " " : ""]));
    gsap.fromTo(st.querySelectorAll(".w"), { opacity: 0.25 }, { opacity: 1, stagger: 0.1, ease: "none",
      scrollTrigger: { trigger: st, start: "top 80%", end: "bottom 45%", scrub: true } });

    // pinned card stack (desktop)
    mm.add("(min-width: 992px)", () => {
      const cards = gsap.utils.toArray(".stack__card");
      const bars = gsap.utils.toArray("#progress i");
      gsap.set(cards.slice(1), { yPercent: 110 });
      bars.forEach((b, i) => b.style.setProperty("--p", i === 0 ? 1 : 0));
      const tl = gsap.timeline({ scrollTrigger: { trigger: "#stack", start: "top top", end: "+=2000", pin: true, scrub: 0.6,
        onUpdate: (self) => bars.forEach((b, i) => b.style.setProperty("--p", self.progress >= i / cards.length ? 1 : 0)) } });
      cards.slice(1).forEach((c, i) => {
        tl.to(cards[i], { scale: 0.94, opacity: 0.6, duration: 0.6, ease: "power2.out" }, i)
          .to(c, { yPercent: 0, duration: 0.6, ease: "power2.out" }, i);
      });
      tl.to({}, { duration: 0.4 });
      return () => bars.forEach((b) => b.style.removeProperty("--p"));
    });
    ScrollTrigger.refresh();
  }

  api("/api/public/clinic").then(renderClinic).catch(() => {}).finally(animate);
})();
