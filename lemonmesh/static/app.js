"use strict";
// Read-only status view. All values are rendered with textContent, never parsed as HTML.
(function () {
  const $ = (id) => document.getElementById(id);
  // ?refresh=<seconds> (0.5..10) for presentations and screen recordings; default 2 s.
  const requested = parseFloat(new URLSearchParams(location.search).get("refresh"));
  const REFRESH_MS = Number.isFinite(requested) ? Math.min(10, Math.max(0.5, requested)) * 1000 : 2000;
  let key = "";
  try { key = sessionStorage.getItem("lemonmesh-key") || ""; } catch (e) { /* storage may be blocked */ }
  let paused = false, lastOk = 0, timer = null;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  const gb = (b) => (b / 1024 ** 3).toFixed(1) + " GB";
  const plural = (n, one, many) => n + " " + (n === 1 ? one : many);

  async function get(path) {
    const headers = key ? { Authorization: "Bearer " + key } : {};
    const response = await fetch(path, { headers, cache: "no-store" });
    if (response.status === 401) throw Object.assign(new Error("locked"), { locked: true });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
  }

  function verdict(lamp, headline, reason) {
    $("lamp").className = "lamp " + lamp;
    $("headline").textContent = headline;
    $("reason").textContent = reason || "";
  }

  function nodeProblem(n) {
    if (n.health_error === "no_ready_model")
      return n.name + " is up, but none of its configured models is loaded. Load it in Lemonade.";
    if (!n.healthy) return n.name + " did not answer its health check.";
    return null;
  }

  function summarise(s) {
    const nodes = s.nodes, q = s.queue;
    const ready = nodes.filter((n) => n.healthy && (n.ready_models || []).length);
    const running = nodes.reduce((a, n) => a + n.inflight, 0);
    const slots = ready.reduce((a, n) => a + n.max_inflight, 0);
    if (!ready.length) {
      const reasons = nodes.map(nodeProblem).filter(Boolean);
      return verdict("fault", "Not accepting requests.", reasons.join(" ") || "No node has a ready model.");
    }
    const lowMemory = q.min_free_memory_bytes > 0 && q.available_memory_bytes !== null &&
      q.available_memory_bytes < q.min_free_memory_bytes;
    if (lowMemory)
      return verdict("hold", "Holding new requests until memory frees up.",
        "Free RAM is " + gb(q.available_memory_bytes) + "; new work starts above " + gb(q.min_free_memory_bytes) + ".");
    const down = nodes.filter((n) => !ready.includes(n)).map(nodeProblem).filter(Boolean);
    const detail = running + " of " + plural(slots, "slot", "slots") + " busy on " + plural(ready.length, "ready node", "ready nodes") + ". ";
    if (q.depth)
      return verdict("hold", "Busy: " + plural(q.depth, "request", "requests") + " waiting.",
        detail + "Oldest has waited " + q.oldest_wait_seconds.toFixed(1) + " s of " + q.timeout_seconds + " s. " + down.join(" "));
    return verdict("ok", running ? "Accepting requests." : "Idle and ready.",
      detail + "Nothing waiting. " + down.join(" "));
  }

  function slotRow(container, total, filled, cls, cap) {
    container.replaceChildren();
    const shown = Math.min(total, cap);
    for (let i = 0; i < shown; i++) container.append(el("span", null, "slot" + (i < filled ? " " + cls : "")));
    container.setAttribute("aria-label", filled + " of " + total + " in use");
    return total - shown;
  }

  function renderFlow(s) {
    const q = s.queue;
    const hidden = slotRow($("queue-slots"), q.capacity, q.depth, "wait", 24);
    $("queue-note").textContent = q.capacity === 0 ? "Waiting is off: extra requests get 429."
      : q.depth + " of " + q.capacity + " places taken" + (hidden ? " (" + hidden + " more not drawn)" : "") + ".";
    const lanes = $("node-lanes");
    lanes.replaceChildren();
    for (const n of s.nodes) {
      const ready = n.healthy && (n.ready_models || []).length;
      const lane = el("div", null, "lane" + (ready ? "" : " down"));
      const title = el("h2", n.name);
      title.append(el("small", !ready ? "not ready" : (n.standby ? "standby, " : "") + n.inflight + " / " + n.max_inflight + " running"));
      const slots = el("div", null, "slots");
      slotRow(slots, n.max_inflight, n.inflight, "on", 16);
      lane.append(title, slots);
      lanes.append(lane);
    }
  }

  function renderNodes(s) {
    const body = $("node-rows");
    body.replaceChildren();
    for (const n of s.nodes) {
      const ready = n.healthy && (n.ready_models || []).length;
      const tr = el("tr");
      const state = ready ? ["Ready", "ok"] : n.healthy ? ["Model not loaded", "hold"] : ["Unreachable", "fault"];
      const windows = Object.entries(n.context_windows || {}).map(([m, w]) => m + ": " + w + " tokens");
      if (n.standby && ready) state[0] = "Standby";
      tr.append(el("td", n.name, "name"), el("td", state[0], "state " + state[1]),
        el("td", (n.ready_models || []).map((m) => (n.devices || {})[m] ? m + " on " + n.devices[m] : m).join(", ") || "None"),
        el("td", n.inflight + " / " + n.max_inflight, "n"), el("td", n.completed, "n"),
        el("td", n.failures, "n"), el("td", n.rejected, "n"),
        el("td", windows.join(", ") || "Not seen yet", windows.length ? "" : "quiet"),
        el("td", n.speed && n.speed.tokens_per_second ? "≈ " + Math.round(n.speed.tokens_per_second) + " tok/s"
                 : "Not measured yet", "n" + (n.speed && n.speed.tokens_per_second ? "" : " quiet")));
      body.append(tr);
    }
  }

  function facts(id, rows) {
    const dl = $(id);
    dl.replaceChildren();
    for (const [label, value, hot] of rows) dl.append(el("dt", label), el("dd", value, hot ? "hot" : ""));
  }

  function renderMemory(s) {
    const q = s.queue, mem = (s.hardware || {}).memory;
    const gauge = $("mem-gauge");
    if (!mem) { gauge.hidden = true; $("mem-note").textContent = "Memory reading is unavailable on this system."; return; }
    gauge.hidden = false;
    $("mem-fill").style.width = (100 * mem.available_bytes / mem.total_bytes).toFixed(1) + "%";
    const guard = $("mem-guard");
    guard.hidden = !q.min_free_memory_bytes;
    guard.style.left = (100 * q.min_free_memory_bytes / mem.total_bytes).toFixed(1) + "%";
    gauge.classList.toggle("low", q.min_free_memory_bytes > 0 && mem.available_bytes < q.min_free_memory_bytes);
    $("mem-note").textContent = gb(mem.available_bytes) + " free of " + gb(mem.total_bytes) + ". " +
      (q.min_free_memory_bytes ? "New work on local nodes pauses below " + gb(q.min_free_memory_bytes) + "."
                               : "The memory guard is off.");
  }

  function render(s) {
    summarise(s);
    renderFlow(s);
    renderNodes(s);
    renderMemory(s);
    const r = s.rejections || {}, q = s.queue, l = s.lifecycle, u = s.uploads || {};
    facts("rejections", [
      ["Too long for every node (stopped early)", r.context_length_exceeded_preflight || 0, r.context_length_exceeded_preflight],
      ["Too long for the node it reached", r.context_length_exceeded || 0, r.context_length_exceeded],
      ["Queue full (429)", q.queue_full, q.queue_full],
      ["Waited too long (504)", q.timed_out, q.timed_out],
      ["Other request errors", r.other_client_error || 0],
      ["Backend errors", r.upstream_error || 0, r.upstream_error],
      ["Errors inside a stream", r.stream_error_event || 0, r.stream_error_event],
      ["Connection limit reached", s.connections.rejected, s.connections.rejected]]);
    facts("queue-facts", [
      ["Queued", q.queued_total], ["Started after waiting", q.admitted_from_queue],
      ["Client left while waiting", q.cancelled], ["Held for memory", q.memory_deferred],
      ["Longest wait", q.wait_seconds_max.toFixed(2) + " s"],
      ["Waited while a node was busy", q.busy_not_ready_waits || 0],
      ["Open connections", s.connections.active + " / " + s.connections.limit]]);
    facts("routing", [
      ["Sent to the node that finishes first", q.route_fastest || 0],
      ["Slower node took part of a backlog", q.route_slow_node_helps || 0],
      ["Held briefly for a faster node", q.held_for_faster_node || 0],
      ["Sent while nodes were still being measured", q.route_least_loaded || 0],
      ["Long prompts measured by tokenizer", (s.context_routing || {}).tokenizer || 0]]);
    facts("lifecycle", [
      ["Could not connect", l.connect_timeout, l.connect_timeout], ["No first token", l.first_token_timeout, l.first_token_timeout],
      ["Stream went quiet", l.idle_timeout, l.idle_timeout], ["Total time limit", l.total_timeout, l.total_timeout],
      ["Client disconnected", l.client_disconnected], ["Slow upload", (u.header_timeout || 0) + (u.body_timeout || 0)]]);
  }

  async function tick() {
    if (paused) return;
    try {
      render(await get("/mesh/status"));
      lastOk = Date.now();
      $("keyform").hidden = true;
    } catch (error) {
      if (error.locked) {
        $("keyform").hidden = false;
        verdict("hold", "Locked: an API key is required.", "Enter the key below to see live status.");
      } else {
        verdict("fault", "The gateway is not responding.",
          "Check that python -m lemonmesh serve is still running. Showing the last known values.");
      }
    }
    updatedLabel();
  }

  function updatedLabel() {
    if (paused) { $("updated").textContent = "Paused"; return; }
    if (!lastOk) { $("updated").textContent = ""; return; }
    const age = Math.round((Date.now() - lastOk) / 1000);
    $("updated").textContent = age < 2 ? "Updated just now" : "Updated " + age + " s ago";
  }

  $("pause").addEventListener("click", () => {
    paused = !paused;
    $("pause").textContent = paused ? "Resume updates" : "Pause updates";
    if (!paused) tick();
    updatedLabel();
  });
  $("keyform").addEventListener("submit", (event) => {
    event.preventDefault();
    key = $("key").value.trim();
    try { sessionStorage.setItem("lemonmesh-key", key); } catch (e) { /* tab-only fallback */ }
    get("/health").then((h) => { $("version").textContent = "v" + h.version; }).catch(() => {});
    tick();
  });

  get("/health").then((h) => { $("version").textContent = "v" + h.version; }).catch(() => {});
  tick();
  timer = setInterval(tick, REFRESH_MS);
  setInterval(updatedLabel, 1000);
})();
