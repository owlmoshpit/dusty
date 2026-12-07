// dusty relay status page. Reads the relay's /api/status, whose shape is
// contracts/relay/api-status.example.json (the relay's tests and this site's tests
// both check against that file):
//   {"v": 1, "at": ..., "networks": [{"name": "alpha", "state": "online", "radio": "up",
//     "last_seen": ..., "since": ..., "bridges": [...], "counts": {"up": 3, ...}}], ...}
// A missing or odd field shows as a blank; other fields are ignored. It only ever
// writes text into the page (no HTML from the server).
(function () {
  "use strict";
  var root = document.getElementById("status");
  if (!root || !window.fetch) return;
  var endpoint = root.getAttribute("data-endpoint") || "/api/status";
  var msg = document.getElementById("status-msg");
  var summary = document.getElementById("status-summary");
  var wrap = document.getElementById("status-table-wrap");
  var head = document.getElementById("status-head");
  var body = document.getElementById("status-body");
  var updated = document.getElementById("status-updated");

  function isObj(v) { return v !== null && typeof v === "object" && !Array.isArray(v); }
  function num(v) { return typeof v === "number" && isFinite(v) ? v : null; }

  function readNetwork(n) {
    var counts = {};
    if (isObj(n.counts)) {
      Object.keys(n.counts).forEach(function (k) {
        if (num(n.counts[k]) !== null) counts[k] = n.counts[k];
      });
    }
    return {
      name: typeof n.name === "string" ? n.name : "?",
      state: n.state === "online" || n.state === "offline" ? n.state : "unknown",
      radio: typeof n.radio === "string" ? n.radio : "",
      since: num(n.since),
      counts: counts
    };
  }

  function readStatus(data) {
    var nets = isObj(data) && Array.isArray(data.networks) ? data.networks : [];
    var out = nets.filter(isObj).map(readNetwork);
    out.sort(function (a, b) { return a.name < b.name ? -1 : a.name > b.name ? 1 : 0; });
    return out;
  }

  function ago(ts) {
    if (!ts) return "";
    var s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 90) return "just now";
    if (s < 5400) return Math.round(s / 60) + " min ago";
    if (s < 129600) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " days ago";
  }

  function label(k) { return k.replace(/_/g, " "); }

  function cell(tag, text, cls) {
    var el = document.createElement(tag);
    el.textContent = text;
    if (cls) el.className = cls;
    if (tag === "th") el.setAttribute("scope", "col");
    return el;
  }

  function render(nets) {
    var keys = [];
    nets.forEach(function (n) {
      Object.keys(n.counts).forEach(function (k) { if (keys.indexOf(k) < 0) keys.push(k); });
    });
    while (head.children.length > 3) head.removeChild(head.lastChild);
    keys.forEach(function (k) { head.appendChild(cell("th", label(k), "num")); });
    body.textContent = "";
    var online = 0;
    nets.forEach(function (n) {
      var tr = document.createElement("tr");
      tr.appendChild(cell("td", n.name));
      if (n.state === "online") online += 1;
      var state = cell("td", "", "");
      var text = n.state + (n.state === "online" && n.radio && n.radio !== "up" ? " (radio " + n.radio + ")" : "");
      state.appendChild(cell("span", text, "pill " + (n.state === "online" ? "on" : n.state === "offline" ? "off" : "unknown")));
      tr.appendChild(state);
      tr.appendChild(cell("td", ago(n.since)));
      keys.forEach(function (k) {
        tr.appendChild(cell("td", k in n.counts ? String(n.counts[k]) : "", "num"));
      });
      body.appendChild(tr);
    });
    summary.textContent = nets.length === 0
      ? "No networks have connected to this relay yet."
      : online + " of " + nets.length + " network" + (nets.length === 1 ? "" : "s") + " online.";
    summary.hidden = false;
    wrap.hidden = nets.length === 0;
    msg.hidden = true;
    updated.textContent = "Updated " + new Date().toLocaleTimeString() + ". Refreshes every 30 seconds.";
    updated.hidden = false;
  }

  function unavailable(reason) {
    msg.textContent = "The relay's status service isn't reachable from this page (" + reason +
      "). That is expected on a local preview, or on a copy of the site without a relay.";
    msg.hidden = false;
    summary.hidden = true;
    wrap.hidden = true;
  }

  function load() {
    fetch(endpoint, { headers: { Accept: "application/json" }, cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) { render(readStatus(data)); })
      .catch(function (e) { unavailable(e && e.message ? e.message : "no answer"); });
  }

  load();
  setInterval(load, 30000);
})();
