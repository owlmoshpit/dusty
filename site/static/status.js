// dusty relay status page. Reads the relay's /api/status and shows which networks
// are online and their message counts. It accepts a few shapes, because the relay
// (a separate, private service) may add fields over time:
//   {"networks": [{"name": "alpha", "state": "online", "at": 1765100000, "up": 3, ...}]}
//   {"networks": {"alpha": {"state": "online", ...}}}
//   {"networks": {"alpha": {"status": {"state": "online", "at": ...}, "counts": {...}}}}
// It only ever writes text into the page (no HTML from the server).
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
  var TIME_KEYS = ["at", "since", "last_seen", "last_change", "updated", "updated_at", "changed_at"];
  var NESTED = ["counts", "count", "messages", "stats", "counters"];

  function isObj(v) { return v !== null && typeof v === "object" && !Array.isArray(v); }

  function flatten(name, raw) {
    var n = { name: name, state: "", at: null, counts: {} };
    var src = isObj(raw) ? raw : { state: raw };
    var status = isObj(src.status) ? src.status : null;
    n.state = String((status && status.state) || src.state ||
      (typeof src.status === "string" ? src.status : "") ||
      (src.online === true ? "online" : src.online === false ? "offline" : "unknown"));
    if (status && status.radio) n.radio = String(status.radio);
    else if (typeof src.radio === "string") n.radio = src.radio;
    TIME_KEYS.forEach(function (k) {
      var v = (status && status[k]) || src[k];
      if (n.at === null && typeof v === "number" && v > 0) n.at = v;
    });
    function take(obj) {
      Object.keys(obj).forEach(function (k) {
        if (typeof obj[k] === "number" && TIME_KEYS.indexOf(k) < 0 && k !== "v") n.counts[k] = obj[k];
      });
    }
    take(src);
    NESTED.forEach(function (k) { if (isObj(src[k])) take(src[k]); });
    return n;
  }

  function normalise(data) {
    var nets = isObj(data) && "networks" in data ? data.networks : data;
    var out = [];
    if (Array.isArray(nets)) {
      nets.forEach(function (n) {
        if (isObj(n)) out.push(flatten(String(n.name || n.network || n.id || "?"), n));
      });
    } else if (isObj(nets)) {
      Object.keys(nets).forEach(function (k) {
        if (isObj(nets[k]) || typeof nets[k] === "string") out.push(flatten(k, nets[k]));
      });
    }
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
      var st = n.state.toLowerCase();
      if (st === "online") online += 1;
      var state = cell("td", "", "");
      var pill = cell("span", n.state + (n.radio && n.radio !== "up" && st === "online" ? " (radio " + n.radio + ")" : ""),
        "pill " + (st === "online" ? "on" : st === "offline" ? "off" : "unknown"));
      state.appendChild(pill);
      tr.appendChild(state);
      tr.appendChild(cell("td", ago(n.at)));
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
      .then(function (data) { render(normalise(data)); })
      .catch(function (e) { unavailable(e && e.message ? e.message : "no answer"); });
  }

  load();
  setInterval(load, 30000);
})();
