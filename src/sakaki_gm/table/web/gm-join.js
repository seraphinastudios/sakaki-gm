"use strict";
const button = document.getElementById("open");
const problem = document.getElementById("problem");
button.addEventListener("click", async () => {
  button.disabled = true;
  problem.textContent = "";
  try {
    const answer = await fetch("/api/gm/join", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ secret: location.pathname.split("/").pop() }),
    });
    if (answer.ok) { location.replace("/gm"); return; }
    problem.textContent = (await answer.json()).error;
  } catch {
    problem.textContent = "The table does not answer. Is the server running?";
  }
  button.disabled = false;
});
