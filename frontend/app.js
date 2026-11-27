const API = (window.APP_CONFIG && window.APP_CONFIG.apiBase) || "/api";

document.querySelectorAll(".grid6").forEach((el) => {
  const months = el.dataset.months.split(",");
  const values = el.dataset.values.split(",");
  months.forEach((m, i) => {
    const name = el.dataset.prefix + m;
    el.insertAdjacentHTML("beforeend",
      `<label>${name}<input type="number" name="${name}" value="${values[i]}"></label>`);
  });
});

fetch(`${API}/v1/model`).then((r) => r.json()).then((info) => {
  const c = info.champion;
  document.getElementById("model").textContent =
    `модель: ${c.version} (${c.sha256}) · AUC ${c.metrics.roc_auc ?? "–"} · окружение: ${info.environment}`;
}).catch(() => { document.getElementById("model").textContent = "модель: API недоступен"; });

document.getElementById("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const data = new FormData(e.target);
  const clientId = data.get("client_id");
  data.delete("client_id");
  const features = Object.fromEntries([...data.entries()].map(([k, v]) => [k, Number(v)]));
  const err = document.getElementById("error");
  err.hidden = true;
  try {
    const r = await fetch(`${API}/v1/predict`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client_id: clientId, features }),
    });
    const body = await r.json();
    if (!r.ok) throw new Error(JSON.stringify(body.detail ?? body));
    document.getElementById("prob").textContent = `${(body.probability * 100).toFixed(1)}%`;
    const d = document.getElementById("decision");
    d.textContent = body.decision === "approve" ? "Одобрить" : "Отказать";
    d.className = `badge ${body.decision}`;
    document.getElementById("band").textContent = body.risk_band;
    document.getElementById("thr").textContent = body.threshold;
    document.getElementById("ver").textContent = `${body.model_version} (${body.variant}${body.cached ? ", cache" : ""})`;
    document.getElementById("rid").textContent = body.request_id;
    document.getElementById("result").hidden = false;
  } catch (ex) {
    err.textContent = `Ошибка: ${ex.message}`;
    err.hidden = false;
  }
});
