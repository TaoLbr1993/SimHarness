// The server supplies the local policy IDs and the same cap it validates on submission.
const policies = JSON.parse(document.getElementById("policiesJSON").textContent);
const recommended = {
  "lab-brake-wave": ["native", "balanced", "idm", "defensive", "smooth", "preview"],
  "lab-merge": ["native", "yield_merge", "balanced", "defensive", "merge_assist"],
  "lab-signal": ["native", "balanced", "swift", "smooth", "preview", "queue"],
};

function policyPicker(settings) {
  const scene = settings.scene;
  const choices = ["native", ...policies.choices];
  if (scene === "lab-merge") choices.splice(1, 0, "yield_merge");
  const list = $("checks");
  list.innerHTML = choices
    .map(
      (key) =>
        '<label class="check" style="' + colorFor(key) + '">' +
        '<input type="checkbox" name="driver" value="' + key + '">' +
        dot(key) + "<small>" + escapeText(t(key + "_description")) + "</small></label>",
    )
    .join("");
  const boxes = [...list.querySelectorAll("input")];
  const recommendedSet = recommended[scene];
  const classic = preset(scene).drivers;
  function update() {
    const active = boxes.filter((box) => box.checked).map((box) => box.value);
    const full = active.length >= policies.limit;
    for (const box of boxes) {
      box.disabled = box.value === "native" || (full && !box.checked);
      box.parentElement.classList.toggle("checked", box.checked);
      box.parentElement.classList.toggle("unavailable", !box.checked && box.disabled);
    }
    const sameSet = (group) =>
      group.length === active.length && group.every((key) => active.includes(key));
    classToggle($("recommended"), sameSet(recommendedSet));
    classToggle($("classic"), sameSet(classic));
    $("policyCount").textContent = active.length + " / " + policies.limit;
    $("selectionNote").textContent = t(full ? "atLimit" : "nativePinned", { n: policies.limit });
    $("invalid").textContent = "";
  }
  function select(group) {
    for (const box of boxes) box.checked = box.value === "native" || group.includes(box.value);
    update();
  }
  $("recommended").textContent = t(scene + "_pack");
  $("recommended").onclick = () => select(recommendedSet);
  $("classic").onclick = () => select(classic);
  $("clearDrivers").onclick = () => select([]);
  list.onchange = update;
  select(settings.drivers);
}
