"use strict";

(() => {
  const button = document.getElementById("join");
  const problem = document.getElementById("problem");
  const again = document.getElementById("again");
  const typed = document.getElementById("code");
  const naming = document.getElementById("naming");
  const named = document.getElementById("name");
  let nameless = true;  // only an invitation for everybody asks for a name
  // A second tap must not become a second player.
  const request = [...crypto.getRandomValues(new Uint8Array(12))].map((n) => n.toString(16).padStart(2, "0")).join("");
  const linked = location.pathname.split("/")[2] || "";
  if (!linked) {
    document.getElementById("typing").hidden = false;
    document.getElementById("linked").hidden = true;
    document.title = "Type your code";
  }

  const join = async () => {
    const token = linked || typed.value.trim();
    if (!token) { typed.focus(); return; }
    if (button.disabled) return;
    const name = !nameless && named.value.trim();
    if (name === "") { named.focus(); return; }
    button.disabled = true;
    button.textContent = "Joining…";
    problem.textContent = "";
    let text;
    try {
      const answer = await fetch("/api/join", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(name ? { token, name, request } : { token }),
        redirect: "manual",
      });
      if (answer.ok) {
        location.replace("/");
        return;
      }
      if (answer.type === "opaqueredirect") {
        text = "Your sign-in has run out. Reload this page to sign in again. Your code still works.";
      } else if (nameless && answer.status === 400 && (await answer.json()).name) {
        text = "";
        nameless = false;
        naming.hidden = false;
      } else if (name && answer.status < 500) {
        text = (await answer.json()).error;
      } else if (answer.status < 500) {
        text = (linked ? "This link does not work." : "This code does not work.")
          + " Each one can be used once, a newer one replaces it, and it only counts while its "
          + "campaign is being played. Ask your Game Master for a new one.";
        again.hidden = false;
      } else {
        text = "The table could not let you in just now. Try again in a moment.";
      }
    } catch {
      text = "The table cannot be reached. Check your connection, then try again.";
    }
    problem.textContent = text;
    button.disabled = false;
    button.textContent = "Join";
    if (!nameless) named.focus();
  };
  button.addEventListener("click", join);
  for (const input of [typed, named]) {
    input.addEventListener("keydown", (event) => { if (event.key === "Enter") join(); });
  }
})();
