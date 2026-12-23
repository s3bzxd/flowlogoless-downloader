const $ = id => document.getElementById(id);
addEventListener("pywebviewready", async () => {
  const r = await pywebview.api.update();
  if (r.ok) {
    $("bar").className = "done"; $("msg").textContent = "Updated. Opening the app…";
    setTimeout(() => pywebview.api.finish(), 1200);
    return;
  }
  $("bar").style.visibility = "hidden"; $("msg").className = "err"; $("msg").textContent = r.text;
  $("go").textContent = "Close"; $("go").disabled = false; $("go").onclick = () => pywebview.api.close();
});
