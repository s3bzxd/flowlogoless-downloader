
const $ = id => document.getElementById(id);
let done = false;
$("go").onclick = async () => {
  if (done) return pywebview.api.finish();
  $("go").disabled = $("wipe").disabled = true; $("bar").style.visibility = "visible"; $("msg").className = ""; $("msg").textContent = "Removing…";
  const r = await pywebview.api.uninstall($("wipe").checked);
  $("go").disabled = false;
  if (r.ok) { done = true; document.body.classList.add("done"); $("bar").className = "done"; $("msg").textContent = "Thanks for trying it."; $("go").textContent = "Close"; }
  else { $("wipe").disabled = false; $("bar").style.visibility = "hidden"; $("msg").className = "err"; $("msg").textContent = r.text; }
};
