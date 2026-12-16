const get = (id) => document.getElementById(id);
const controls = [...document.querySelectorAll("button")];
const decisions = [...document.querySelectorAll("[data-decision]")];
let review;

function show(stage) {
  const steps = { intake: 0, review: 1, published: 2, rejected: 1 };
  document.querySelectorAll(".steps li").forEach((step, index) => {
    if (steps[stage] === index) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  });
  for (const id of Object.keys(steps)) get(id).hidden = id !== stage;
  get(stage).querySelector("h2").focus();
}

function display(result) {
  if (result.outcome === "pending") {
    review = result;
    get("version").textContent = `Draft version ${result.version}`;
    get("correction").hidden = result.version === 1;
    get("price").textContent = `₹${result.price}`;
    get("hours").textContent = result.hours;
    get("story").textContent = result.claims.map((claim) => claim.text).join(" ");
    get("claims").replaceChildren(...result.claims.flatMap((claim) => {
      const term = document.createElement("dt");
      const evidence = document.createElement("dd");
      const quote = document.createElement("q");
      term.textContent = claim.text;
      quote.textContent = claim.evidence;
      evidence.append(quote);
      return [term, evidence];
    }));
    show("review");
  } else if (result.outcome === "published") {
    get("listing-link").href = result.path;
    get("audit-link").href = `${result.path}/audit`;
    show("published");
  } else if (result.outcome === "rejected") {
    show("rejected");
  }
}

async function post(path, json) {
  controls.forEach((button) => { button.disabled = true; });
  get("error").hidden = true;
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(json),
    });
    const result = await response.json();
    if (!response.ok) throw Error(typeof result.detail === "string" ? result.detail : "Please try again.");
    display(result);
  } catch (error) {
    get("error").textContent = `${error.message} Reload the demo to start a fresh draft.`;
    get("error").hidden = false;
  } finally {
    controls.forEach((button) => { button.disabled = false; });
    decisions.find((button) => button.dataset.decision === "edit").hidden = review?.version > 1;
  }
}

const draftButton = get("draft");
draftButton.addEventListener("click", () => {
  post(`/demo/draft?product=${encodeURIComponent(draftButton.dataset.product)}`);
});
for (const button of decisions) {
  button.addEventListener("click", () => post("/demo/decision", { token: review.buttons[button.dataset.decision] }));
}
for (const button of document.querySelectorAll("[data-reset]")) {
  button.addEventListener("click", () => {
    review = undefined;
    get("error").hidden = true;
    show("intake");
  });
}
