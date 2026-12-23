
const $ = id => document.getElementById(id);
let done = false;
const lock = on => ["dir","browse","desk","boot","go"].forEach(id => $(id).disabled = on);
addEventListener("pywebviewready", async () => { $("dir").value = await pywebview.api.start_dir(); });
$("browse").onclick = async () => { const d = await pywebview.api.browse(); if (d) $("dir").value = d; };
$("go").onclick = async () => {
  if (done) return pywebview.api.finish($("open").checked);
  lock(true); $("bar").style.visibility = "visible"; $("msg").className = ""; $("msg").textContent = "Installing…";
  const r = await pywebview.api.install($("dir").value, $("desk").checked, $("boot").checked);
  if (r.ok) { done = true; setTimeout(() => document.body.classList.add("done"), 300); $("bar").className = "done"; $("msg").textContent = "Installed."; $("go").textContent = "Finish"; $("go").disabled = false; }
  else { lock(false); $("bar").style.visibility = "hidden"; $("msg").className = "err"; $("msg").textContent = r.text; }
};
