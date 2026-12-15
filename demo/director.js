// Director page logic (demo/director.html). Driven by demo/record_demo.py through window.director.*.
// All text goes through textContent; no HTML from the recorder or the server is ever parsed.
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const MAX_LINES = 120;
  const stick = () => { const t = $("term"); t.scrollTop = t.scrollHeight; };
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  };
  const show = (v) => (v === null || v === undefined ? "–" : String(v));
  let beats = [];

  window.director = {
    load(url, termTitle) { $("dash").src = url; $("termTitle").textContent = termTitle; },
    chips(list) {                      // [{text, kind: "mock"|"qnx"|""}]
      const c = $("chips");
      c.replaceChildren();
      for (const it of list) {
        const s = el("span", "chip " + (it.kind || ""), it.text);
        s.title = it.text;
        c.append(s, document.createTextNode(" "));
      }
    },
    disclaimer(text) { $("disc").textContent = text || ""; },
    segment(n, total, title) {
      const s = $("seg");
      s.replaceChildren(el("b", null, n + " / " + total), document.createTextNode(" · " + title));
    },
    caption(kicker, text, sub) { $("capK").textContent = kicker; $("capT").textContent = text; $("capS").textContent = sub || ""; },
    timeline(list) {                   // [{id, title, status: "todo"|"now"|"done"|"drop"}]
      beats = list;
      const tl = $("tl");
      tl.replaceChildren();
      for (const b of list) tl.append(el("div", "b " + (b.status === "todo" ? "" : b.status), b.title));
    },
    beatStatus(id, status) {
      const i = beats.findIndex((b) => b.id === id);
      if (i < 0) return;
      beats[i].status = status;
      this.timeline(beats);
    },
    live(d) {
      const st = show(d.state);
      $("lvState").textContent = st;
      $("lvState").className = "v st-" + st.replace(/\s+/g, "-");
      $("lvRole").textContent = show(d.role);
      $("lvRole").className = "v role-" + show(d.role);
      $("lvRaw").textContent = show(d.raw_viol);
      $("lvProt").textContent = show(d.prot_viol);
      $("lvProt").className = "v " + (d.prot_viol ? "bad" : "ok");
      $("lvPid").textContent = show(d.primary_pid) + " · " + show(d.shadow_pid);
      $("lvFo").textContent = show(d.failovers) + " · " + show(d.crc);
      $("liveH").textContent = "Live from this take · sim t " + show(d.sim_t) + " s";
    },
    injected(names) {
      const c = $("injChip");
      if (names && names.length) { c.textContent = "INJECTED: " + names.join(", "); c.classList.add("on"); }
      else { c.textContent = ""; c.classList.remove("on"); }
    },
    line(text, cls) {
      const t = $("term");
      t.appendChild(el("span", cls, text + "\n"));
      while (t.childNodes.length > MAX_LINES) t.removeChild(t.firstChild);
      stick();
    },
    cmd(text, prompt) {
      const t = $("term");
      const row = el("span", null);
      row.append(el("span", prompt === "api" ? "papi" : "p", prompt === "api" ? "dashboard> " : prompt + " "),
                 el("span", "cmd", text + "\n"));
      t.appendChild(row);
      while (t.childNodes.length > MAX_LINES) t.removeChild(t.firstChild);
      stick();
    },
    out(text, cls) { for (const l of String(text).replace(/\s+$/, "").split("\n")) this.line(l, cls || "out"); },
    card(c) {                          // built in Python from the verdict (aegisdemo.cards.card_data)
      $("cardTitle").textContent = c.title;
      $("cardSum").textContent = c.summary;
      $("cardSum").className = "sum " + c.result;
      const tb = $("cardScore");
      tb.replaceChildren();
      const hr = el("tr");
      for (const h of c.score_head) hr.append(el("th", null, h));
      tb.append(hr);
      for (const r of c.score_rows) {
        const tr = el("tr");
        r.forEach((v, i) => tr.append(el("td", i ? "num" : null, v)));
        tb.append(tr);
      }
      const ul = $("cardGates");
      ul.replaceChildren();
      for (const g of c.gates) {
        const li = el("li", g.status);
        li.append(el("span", "m", g.mark), document.createTextNode(g.text));
        ul.append(li);
      }
      $("cardLabels").textContent = c.labels;
      $("cardProv").textContent = c.provenance;
      $("card").classList.add("on");
    },
    hideCard() { $("card").classList.remove("on"); },
  };
})();
