// Sign-in and first-run workspace setup.
(async () => {
  const next = () => location.replace("/app" + (location.hash || ""));
  try { await api("/api/me"); return next(); } catch { /* not signed in */ }

  const status = await api("/api/auth/status").catch(() => ({ setup_required: false }));
  if (status.setup_required) {
    if (location.pathname !== "/setup") history.replaceState(null, "", "/setup");
    $("login").hidden = true; $("setup").hidden = false;
    $("mode-label").textContent = "First-time setup";
    $("mode-title").textContent = "Create your workspace.";
    $("mode-sub").textContent = "This creates the owner account. You can invite your team afterwards.";
    $("token-field").hidden = !status.setup_token_required;
    $("s-name").focus();
  } else {
    if (location.pathname === "/setup") history.replaceState(null, "", "/login");
    $("email").focus();
  }

  $("login").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("err").textContent = "";
    $("submit").disabled = true;
    try {
      await api("/api/auth/login", { method: "POST", body: JSON.stringify({ email: $("email").value.trim(), password: $("password").value }) });
      next();
    } catch (ex) { $("err").textContent = ex.status === 429 ? "Too many attempts. Please wait a minute." : ex.message; }
    finally { $("submit").disabled = false; }
  });

  $("setup").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("s-err").textContent = "";
    if ($("s-password").value.length < 10) { $("s-err").textContent = "Use at least 10 characters for the password."; return; }
    $("s-submit").disabled = true;
    try {
      await api("/api/auth/setup", { method: "POST", body: JSON.stringify({
        name: $("s-name").value.trim(), email: $("s-email").value.trim(), password: $("s-password").value,
        setup_token: $("s-token").value.trim(), demo_data: $("s-demo").checked }) });
      next();
    } catch (ex) { $("s-err").textContent = ex.message; }
    finally { $("s-submit").disabled = false; }
  });
})();
