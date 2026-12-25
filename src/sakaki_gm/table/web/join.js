"use strict";

(() => {
  const button = document.getElementById("join");
  const problem = document.getElementById("problem");
  const again = document.getElementById("again");
  const token = location.pathname.split("/").filter(Boolean).pop() || "";

  button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = "Joining…";
    problem.textContent = "";
    let text;
    try {
      const answer = await fetch("/api/join", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
        redirect: "manual",
      });
      if (answer.ok) {
        location.replace("/");
        return;
      }
      if (answer.type === "opaqueredirect") {
        text = "Your sign-in has run out. Reload this page to sign in again. Your link still works.";
      } else if (answer.status < 500) {
        text = "This link does not work any more. Each link can be used once, and a newer one "
          + "replaces it. Ask your Game Master for a new link.";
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
  });
})();
